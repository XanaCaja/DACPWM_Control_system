"""协议、磁盘索引、CSV和界面流程验证；保留测试产物，不批量删除。"""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import csv
import json
import queue
import struct
import time
import unittest
from unittest.mock import patch
import uuid
from pathlib import Path
import numpy as np

from qt_environment import configure_qt_environment
configure_qt_environment()

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QSplitter
from configuration import ROOT, decode_command, load_config, format_command
from protocol import FrameParser
from data_store import DataStore, CsvRecorder, csv_metadata
from workers import HistoryWorker, StorageWorker, AcquisitionWorker
from raw_monitor import RawDataBuffer
from main import MainWindow


OUTPUT = ROOT / "data" / "cache" / ("validation_" + uuid.uuid4().hex[:8])
OUTPUT.mkdir(parents=True, exist_ok=True)


def valid_values(count):
    values = np.tile(np.array([1, 50, 925, 800, 100, 875, 2, 10, 5, 1.5, 1.125, 0.125, 50], dtype=np.float32), (count, 1))
    values[:, 0] = 1 + 0.1 * np.sin(np.arange(count) / 10)
    return values


def wait_until(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return bool(condition())


class FrameworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.config = load_config()

    def test_protocol_fragmentation_noise_and_invalid_frame(self):
        parser = FrameParser(self.config)
        values = valid_values(2)
        tail = bytes.fromhex(self.config["protocol"]["tail_hex"])
        frame = values[0].astype("<f4").tobytes() + tail
        bad = values[0].copy()
        bad[6] = 2.5
        stream = b"noise" + frame + bad.tobytes() + tail + frame + frame[:11]
        output = []
        for offset in range(0, len(stream), 7):
            output.extend(parser.feed(stream[offset:offset + 7]))
        self.assertEqual(len(output), 2)
        self.assertLess(len(parser.buffer), parser.size)
        result = parser.feed(frame[11:])
        self.assertEqual(len(result), 1)
        parser.feed(b"x" * 100000)
        self.assertLess(len(parser.buffer), parser.size)

    def test_command_format(self):
        self.assertEqual(format_command(self.config["controls"]["shutdown"]["command"], [1]), bytes.fromhex("50 30 3D 01 00 00 00 0A"))
        self.assertEqual(format_command(3, [925, 800]), bytes.fromhex("50 33 3D 9D 03 00 00 20 03 00 00 0A"))
        self.assertEqual(format_command(4, [0.125, 10, 0.0005, 50.5]), b"P4=" + struct.pack("<ffff", 0.125, 10, 0.0005, 50.5) + b"\n")
        command = format_command(9, [10])
        self.assertEqual(command, bytes.fromhex("50 39 3D 0A 00 00 00 0A"))
        self.assertEqual(decode_command(command), (9, (10,)))
        for invalid in (command[:-1], command[:-1] + b"\r", b"P9=10\n"):
            with self.assertRaises(ValueError):
                decode_command(invalid)
        with self.assertRaises(ValueError):
            format_command(8, [float("nan")])
        with self.assertRaises(ValueError):
            format_command(5, [50.5])

    def test_single_channel_ib_telemetry_and_target(self):
        values = valid_values(1)[0]
        values[0] = 1.25
        values[9] = 0.75
        frame = values.astype("<f4").tobytes() + bytes.fromhex(self.config["protocol"]["tail_hex"])
        self.assertEqual(len(frame), 56)
        decoded = FrameParser(self.config).feed(frame)
        self.assertEqual(decoded[:, [0, 9, 10]].tolist(), [[1.25, 0.75, 1.125]])
        values[0] = -1.25
        self.assertEqual(len(FrameParser(self.config).feed(values.astype("<f4").tobytes() + frame[-4:])), 0)
        self.assertEqual(format_command(8, [0.75]), b"P8=" + struct.pack("<f", 0.75) + b"\n")
        with self.assertRaises(ValueError):
            format_command(8, [-0.75])

    def test_raw_buffer_is_bounded_and_keeps_offsets(self):
        buffer = RawDataBuffer(capacity=64)
        buffer.feed(bytes(range(256)))
        self.assertEqual(buffer.snapshot(), (256, 64, 192))
        offset, chunk = buffer.take(32)
        self.assertEqual(offset, 192)
        self.assertEqual(chunk, bytes(range(192, 224)))
        self.assertEqual(buffer.snapshot(), (256, 32, 192))
        buffer.clear()
        self.assertEqual(buffer.snapshot(), (256, 0, 0))

    def test_raw_monitor_displays_unparsed_serial_bytes(self):
        raw = bytes.fromhex("00 00 20 41 00 80 d4 43 00 00 00 00 00 00 20 41 00 00 a0 40 00 00 c0 3f 00 00 80 7f")

        class FakePort:
            """仅返回半帧，验证显示不依赖解析成功。"""

            def __init__(self):
                self.data = raw

            @property
            def in_waiting(self):
                return len(self.data)

            def read(self, size):
                time.sleep(0.002)
                chunk, self.data = self.data[:size], self.data[size:]
                return chunk

            def close(self):
                pass

        batches = queue.Queue(maxsize=4)
        worker = AcquisitionWorker(self.config, {}, batches)
        window = MainWindow(self.config)
        window.show()
        self.assertTrue(window.raw_dock.isHidden())
        window.raw_button.click()
        window.raw_monitor.set_buffer(worker.raw_buffer)
        stats = []
        worker.statistics.connect(stats.append)
        try:
            with patch("workers.serial.Serial", return_value=FakePort()):
                worker.start()
                self.assertTrue(wait_until(lambda: worker.raw_buffer.snapshot()[0] == len(raw)))
                window.raw_monitor.refresh()
                text = window.raw_monitor.text.toPlainText()
                self.assertIn("00 00 20 41", text)
                self.assertIn("80 7F", text)
                window.raw_monitor.pause.setChecked(True)
                worker.raw_buffer.feed(b"\x12\x34")
                window.raw_monitor.refresh()
                self.assertEqual(window.raw_monitor.text.toPlainText(), text)
                window.raw_monitor.clear()
                self.assertEqual(window.raw_monitor.text.toPlainText(), "")
                worker.stop()
                self.assertTrue(wait_until(lambda: worker.isFinished()))
                QApplication.processEvents()
            self.assertEqual(stats[-1]["valid_frames"], 0)
            self.assertEqual(stats[-1]["received_bytes"], len(raw))
        finally:
            worker.stop()
            wait_until(lambda: worker.isFinished())
            window.close()

    def test_window_layout_is_restored_after_reopening(self):
        path = str(OUTPUT / "window_layout.ini")
        original = MainWindow(self.config, layout_settings=QSettings(path, QSettings.Format.IniFormat))
        original.resize(760, 520)
        original.show()
        original.tabs.setCurrentWidget(original.control_tab)
        QApplication.processEvents()
        original.control_splitter.setSizes([220, 320, 182])
        expected_sizes = original.control_splitter.sizes()
        expected_window_size = original.size()
        original.close()

        restored = MainWindow(self.config, layout_settings=QSettings(path, QSettings.Format.IniFormat))
        try:
            restored.show()
            restored.tabs.setCurrentWidget(restored.control_tab)
            QApplication.processEvents()
            self.assertEqual(restored.size(), expected_window_size)
            self.assertEqual(restored.control_splitter.sizes(), expected_sizes)
        finally:
            restored.close()

    def test_compact_tabs_keep_recording_and_telemetry_accessible(self):
        window = MainWindow(self.config)
        window.resize(760, 520)
        window.show()
        try:
            QApplication.processEvents()
            self.assertEqual((window.width(), window.height()), (760, 520))
            self.assertEqual([window.tabs.tabText(index) for index in range(window.tabs.count())], ["串口与日志", "控制与遥测"])
            self.assertTrue(window.raw_dock.isHidden())
            for widget in (window.connect_button, window.record_label, window.log, window.raw_button):
                self.assertTrue(widget.isVisible())
                self.assertTrue(window.rect().contains(widget.mapTo(window, widget.rect().bottomRight())))
            self.assertFalse(window.feedback_box.isVisible())
            window.tabs.setCurrentWidget(window.control_tab)
            QApplication.processEvents()
            self.assertFalse(window.log.isVisible())
            self.assertTrue(window.feedback_box.isVisible())
            for title, keys in (("PWM参数", ("pwmFreq", "high", "low", "duty")),
                                ("闭环参数", ("Ib_ref", "Kp", "Ki", "Kd", "tau_f_ms")), ("直流DAC", ("dacx",))):
                panel = window.inputs[keys[0]].parentWidget()
                self.assertEqual(panel.title(), title)
                self.assertTrue(all(window.inputs[key].parentWidget() is panel for key in keys))
            self.assertEqual(len(window.parameter_buttons), len(self.config["parameters"]))
            window.feedback_labels["Ib_meas"].setText("-3.300 mA")
            window.feedback_labels["Ib_ref"].setText("3.29999 mA")
            for label, _ in window.group_status.values():
                label.setText("回传值匹配（非ACK）")
            splitter = window.control_tab.widget().findChild(QSplitter)
            self.assertLessEqual(splitter.widget(0).width(), 200)
            self.assertLessEqual(splitter.widget(2).width(), 170)
            splitter.setSizes([0, window.width(), 0])
            QApplication.processEvents()
            self.assertEqual(splitter.widget(0).horizontalScrollBar().maximum(), 0)
            self.assertEqual(splitter.widget(2).horizontalScrollBar().maximum(), 0)
            for spin in window.inputs.values():
                self.assertGreaterEqual(spin.width(), spin.minimumSizeHint().width())
            self.assertTrue(wait_until(lambda: all(label.height() >= label.heightForWidth(label.width())
                                                   for label in window.feedback_labels.values())))
            plot_right = window.plot.mapTo(window, window.plot.rect().topRight()).x()
            feedback_left = window.feedback_box.mapTo(window, window.feedback_box.rect().topLeft()).x()
            self.assertGreater(feedback_left, plot_right)
            self.assertTrue(window.rect().contains(window.feedback_box.mapTo(window, window.feedback_box.rect().topRight())))
            window.control_tab.ensureWidgetVisible(window.view_status, 0, 0)
            viewport = window.control_tab.viewport()
            self.assertTrue(viewport.rect().contains(window.view_status.mapTo(viewport, window.view_status.rect().bottomLeft())))
            window.raw_button.click()
            self.assertIs(window.tabs.currentWidget(), window.connection_tab)
            self.assertTrue(window.raw_dock.isVisible())
        finally:
            window.close()

    def test_ib_readout_keeps_width_and_limits_display_refresh(self):
        window = MainWindow(self.config)
        try:
            label = window.feedback_labels["Ib_meas"]
            display_width = label.width()
            first, second, third = valid_values(3)
            first[0] = 0.98765
            second[0] = -0.000091
            second[9] = 0.5
            third[0] = -3.2998
            window._latest((0.0, 0.0, first, 10.0))
            self.assertEqual(label.text(), "+0.988 mA")
            window._latest((0.1, 0.0, second, 10.1))
            self.assertEqual(label.text(), "+0.988 mA")
            self.assertEqual(window.latest_values[0], second[0])
            self.assertEqual(window.feedback_labels["Ib_ref"].text(), "0.5 mA")
            window._latest((0.3, 0.0, third, 10.3))
            self.assertEqual(label.text(), "-3.300 mA")
            self.assertEqual(label.width(), display_width)
            self.assertGreaterEqual(display_width, label.fontMetrics().horizontalAdvance(label.text()))
        finally:
            window.close()

    def test_receive_diagnostics_distinguish_format_and_range_errors(self):
        parser = FrameParser(self.config)
        self.assertEqual(parser.diagnostics()["received_bytes"], 0)
        tail = bytes.fromhex(self.config["protocol"]["tail_hex"])
        values = valid_values(1)[0]
        old_frame = values[:9].tobytes() + tail
        parser.feed(old_frame * 4)
        stats = parser.diagnostics()
        self.assertEqual(stats["received_bytes"], 160)
        self.assertEqual(stats["valid_frames"], 0)
        self.assertEqual(stats["tail_count"], 4)
        self.assertEqual(stats["tail_spacings"], [40, 40, 40])
        parser = FrameParser(self.config)
        values[7] = 1200
        frame = values.tobytes() + tail
        parser.feed(frame[:42])
        parser.feed(frame[42:])
        stats = parser.diagnostics()
        self.assertEqual(stats["rejected_frames"], 1)
        self.assertIn("Kp=1200", stats["last_error"])
        self.assertEqual(stats["tail_count"], 1)
        self.assertLessEqual(len(parser.sample), 64)

    def test_dac_limits_are_loaded_for_inputs_and_telemetry(self):
        raw = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["dac_limits"], {"min": 400, "max": 1250})
        raw["dac_limits"] = {"min": 500, "max": 1200}
        path = OUTPUT / "dac_limits.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        config = load_config(path)
        window = MainWindow(config)
        try:
            for key in ("high", "low", "dacx"):
                self.assertEqual((window.inputs[key].minimum(), window.inputs[key].maximum()), (500, 1200))
            values = valid_values(1)[0]
            values[[2, 3, 5]] = [1200, 500, 0]
            tail = bytes.fromhex(config["protocol"]["tail_hex"])
            self.assertEqual(len(FrameParser(config).feed(values.astype("<f4").tobytes() + tail)), 1)
            values[3] = 499
            self.assertEqual(len(FrameParser(config).feed(values.astype("<f4").tobytes() + tail)), 0)
        finally:
            window.close()

    def test_invalid_configuration_is_rejected(self):
        duplicate = OUTPUT / "duplicate.json"
        duplicate.write_text('{"serial": {}, "serial": {}}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "重复"):
            load_config(duplicate)
        invalid = json.loads(json.dumps(self.config))
        invalid["plot"]["fields"] = ["missing"]
        path = OUTPUT / "invalid.json"
        path.write_text(json.dumps(invalid), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "不在接收通道"):
            load_config(path)

    def test_disk_failure_stops_recording_but_keeps_latest(self):
        batches = queue.Queue(maxsize=4)
        store = DataStore(OUTPUT / "write_failure", self.config["protocol"]["channels"])
        worker = StorageWorker(self.config, batches, store)
        latest, statuses = [], []
        worker.latest.connect(latest.append)
        worker.recording.connect(statuses.append)
        batches.put(("data", (np.array([0.0]), np.array([1700000000.0]), valid_values(1))))
        batches.put(None)
        with patch.object(CsvRecorder, "write", side_effect=OSError("模拟磁盘已满")):
            worker.start()
            self.assertTrue(wait_until(lambda: worker.isFinished()))
            QApplication.processEvents()
        self.assertTrue(any("记录已停止" in text for text in statuses))
        self.assertEqual(len(latest), 1)
        self.assertEqual(store.count, 1)

    def test_history_cancel_and_reject_foreign_csv(self):
        foreign = OUTPUT / "foreign.csv"
        foreign.write_text("time,value\n0,1\n", encoding="utf-8")
        failures = []
        worker = HistoryWorker(foreign)
        worker.failed.connect(failures.append)
        worker.start()
        self.assertTrue(wait_until(lambda: worker.isFinished()))
        QApplication.processEvents()
        self.assertTrue(failures)
        recorder = CsvRecorder(self.config, OUTPUT / "cancel")
        recorder.write(np.arange(10) / 1000, np.arange(10) / 1000 + 1700000000, valid_values(10))
        recorder.close()
        cancelled = HistoryWorker(recorder.path)
        loaded = []
        cancelled.loaded.connect(loaded.append)
        cancelled.cancel.set()
        cancelled.start()
        self.assertTrue(wait_until(lambda: cancelled.isFinished()))
        QApplication.processEvents()
        self.assertFalse(loaded)

    def test_multiresolution_extrema_and_exact_cursor(self):
        store = DataStore(OUTPUT / "extrema", self.config["protocol"]["channels"])
        count = 200003
        times = np.arange(count, dtype=np.float64) / 1000
        values = valid_values(count)
        values[71234, 0] = 3.2
        values[125003, 0] = 0.02
        for offset in range(0, count, 7777):
            end = min(count, offset + 7777)
            store.append(times[offset:end], times[offset:end] + 1700000000, values[offset:end])
        data = store.query(0, 201, 1000)["Ib_meas"]
        self.assertAlmostEqual(float(max(data[1])), 3.2, places=5)
        self.assertAlmostEqual(float(min(data[1])), 0.02, places=5)
        self.assertLess(len(data[0]), 12000)
        self.assertAlmostEqual(float(store.nearest(71.234)["values"][0]), 3.2, places=5)
        small = store.query(71.230, 71.240, 1000)["Ib_meas"]
        self.assertGreaterEqual(len(small[0]), 10)
        store.close()
        restored = DataStore.open_existing(store.folder, store.channels)
        self.assertEqual(restored.count, count)
        self.assertEqual(restored.nearest(200.002)["time"], times[-1])

    def test_csv_metadata_rebuild_and_history(self):
        recorder = CsvRecorder(self.config, OUTPUT / "csv")
        values = valid_values(11000)
        times = np.arange(len(values)) / 1000
        recorder.write(times, times + 1700000000, values)
        first = recorder.path
        recorder.close()
        second = CsvRecorder(self.config, OUTPUT / "csv")
        second.write(times[:5], times[:5] + 1700000000, values[:5])
        second.close()
        self.assertNotEqual(first, second.path)
        self.assertEqual(len(csv_metadata(first)["protocol"]["channels"]), 13)
        loaded, failures = [], []
        worker = HistoryWorker(first)
        worker.loaded.connect(loaded.append)
        worker.failed.connect(failures.append)
        worker.start()
        self.assertTrue(wait_until(lambda: worker.isFinished(), 15))
        QApplication.processEvents()
        self.assertFalse(failures, failures)
        self.assertEqual(loaded[0][0].count, len(values))
        self.assertAlmostEqual(float(loaded[0][0].nearest(0)["values"][9]), 1.5)
        # 再次打开应复用完整索引，当前配置的修改不影响旧文件。
        reused = []
        again = HistoryWorker(first)
        again.loaded.connect(reused.append)
        again.start()
        self.assertTrue(wait_until(lambda: again.isFinished()))
        QApplication.processEvents()
        self.assertEqual(reused[0][0].folder, loaded[0][0].folder)

    def test_auto_fits_visible_curves_and_new_data(self):
        store = DataStore(OUTPUT / "auto_fit", self.config["protocol"]["channels"])
        values = valid_values(100)
        values[50, 0] = 3.2
        times = np.arange(100, dtype=np.float64)
        store.append(times, times + 1700000000, values)
        window = MainWindow(self.config)
        window.timer.stop()
        window.store = store
        try:
            window.auto_button.click()
            self.assertTrue(window.auto_fit)
            x_range, y_range = window.plot.viewRange()
            self.assertLessEqual(x_range[0], 0)
            self.assertGreaterEqual(x_range[1], 99)
            self.assertGreater(y_range[1], 3.2)
            self.assertLess(y_range[0], 1)
            np.testing.assert_array_equal(window.curves["duty"].yData, values[:, 1])
            self.assertEqual(window.duty_view.viewRange()[1], [0, 100])
            window.checks["Ib_meas"].setChecked(False)
            window._tick()
            y_range = window.plot.viewRange()[1]
            self.assertLess(y_range[1], 2)
            self.assertLess(y_range[0], 1.5)
            self.assertGreater(y_range[1], 1.5)
            store.append(np.array([200.0]), np.array([1700000200.0]), valid_values(1))
            window.dirty = True
            window._tick()
            self.assertGreaterEqual(window.plot.viewRange()[0][1], 200)
            window._manual_range()
            self.assertFalse(window.auto_fit)
            self.assertFalse(window.auto_button.isChecked())
            window._follow()
            self.assertTrue(window.follow)
        finally:
            store.close()
            window.close()

    def test_pid_command_and_telemetry(self):
        worker = AcquisitionWorker(self.config, {}, queue.Queue())
        values = dict(state=0, Kp=0, Ki=0, Kd=0, tau_f_ms=50)
        group = next(group for group in self.config["parameters"] if group["command"] == 4)
        keys = ["Kp", "Ki", "Kd", "tau_f_ms"]
        self.assertEqual([field["key"] for field in group["fields"]], keys)
        expected = [0.125, 0.25, 0.00048828125, 75.5]
        worker._demo_command(format_command(4, expected), values, 0, 0, 0)
        self.assertEqual([values[key] for key in keys], expected)
        for command in (b"P4=1.000,2.000,3.000\n", format_command(4, [1, 2, 3, 0]), format_command(4, [1, 2, 3, 1000.5])):
            worker._demo_command(command, values, 0, 0, 0)
            self.assertEqual([values[key] for key in keys], expected)
        values["state"] = 4
        worker._demo_command(format_command(4, [1, 2, 3, 100]), values, 1, 0, 0)
        self.assertEqual([values[key] for key in keys], expected)
        parser = FrameParser(self.config)
        frame = valid_values(1)[0].astype("<f4").tobytes() + parser.tail
        self.assertEqual(parser.feed(frame)[0, -2:].tolist(), [0.125, 50])

    def test_stop_csv_saving_keeps_live_data_and_can_resume(self):
        window = MainWindow(self.config, demo=True)
        existing_files = set((ROOT / "data").glob("*.csv"))
        window.show()
        window._toggle_connection()
        try:
            new_files = lambda: set((ROOT / "data").glob("*.csv")) - existing_files
            self.assertTrue(wait_until(lambda: window.is_connected and window.stop_recording_button.isEnabled() and len(new_files()) == 1))
            recording = next(iter(new_files()))
            window.stop_recording_button.click()
            self.assertTrue(wait_until(lambda: "已中止保存 CSV" in window.record_label.text()))
            self.assertFalse(window.stop_recording_button.isEnabled())
            stopped_size = recording.stat().st_size
            stopped_count = window.store.count
            self.assertTrue(wait_until(lambda: window.store.count > stopped_count + 100))
            self.assertEqual(recording.stat().st_size, stopped_size)
            self.assertEqual(new_files(), {recording})
            window.rebuild_button.click()
            self.assertTrue(wait_until(lambda: len(new_files()) == 2))
            self.assertEqual(recording.stat().st_size, stopped_size)
        finally:
            if window.source:
                window._disconnect()
                wait_until(lambda: window.source is None)
            window.close()

    def test_gui_demo_request_feedback_record_and_history(self):
        window = MainWindow(self.config, demo=True)
        window.show()
        window._toggle_connection()
        try:
            self.assertTrue(wait_until(lambda: not window.first_frame and window.is_connected))
            window.tabs.setCurrentWidget(window.control_tab)
            self.assertFalse(window.shutdown_button.isEnabled())
            self.assertEqual(window.plot.getAxis("left").labelUnits, "mA")
            self.assertEqual(window.curves["Ib_meas"].name(), "Ib_meas")
            self.assertEqual(window.curves["Ib_ref"].name(), "Ib_set")
            self.assertEqual(set(window.checks), {"Ib_raw", "Ib_meas", "Ib_ref", "duty"})
            self.assertEqual(window.requests["mode"], None)
            window._toggle_control("ignition")
            self.assertTrue(wait_until(lambda: window.latest_values is not None and window.latest_values[6] == 2))
            self.assertTrue(window.shutdown_button.isEnabled())
            window._toggle_control("mode")
            self.assertTrue(wait_until(lambda: window.requests["mode"] is False))
            window._toggle_control("mode")
            self.assertTrue(wait_until(lambda: window.requests["mode"] is True))
            window._send_group(5)
            duty_group_index = next(index for index, group in enumerate(self.config["parameters"]) if group["command"] == 5)
            window.inputs["duty"].setValue(0)
            window._send_group(duty_group_index)
            self.assertTrue(wait_until(lambda: window.latest_values[1] == 0))
            window._toggle_control("run")
            self.assertTrue(wait_until(lambda: window.latest_values[6] == 4))
            self.assertEqual(window.latest_values[1], 50)
            self.assertFalse(window.shutdown_button.isEnabled())
            before = window.store.count
            window.pause_button.setChecked(True)
            self.assertTrue(wait_until(lambda: window.store.count > before + 100))
            old_files = set((ROOT / "data").glob("*.csv"))
            window.tabs.setCurrentWidget(window.connection_tab)
            window.rebuild_button.click()
            self.assertTrue(wait_until(lambda: len(set((ROOT / "data").glob("*.csv")) - old_files) > 0))
            window.tabs.setCurrentWidget(window.control_tab)
            window.pause_button.setChecked(False)
            window._toggle_control("run")
            self.assertTrue(wait_until(window.shutdown_button.isEnabled))
            window.shutdown_button.click()
            self.assertTrue(wait_until(lambda: window.latest_values[6] == 0 and window.latest_values[5] == 0))
            self.assertFalse(window.shutdown_button.isEnabled())
            self.assertFalse(window.requests["ignition"])
            self.assertIn("已回到空闲", window.shutdown_status.text())
            window._clear_plot()
            self.assertGreater(window.clear_time, 0)
            window._disconnect()
            self.assertTrue(wait_until(lambda: window.source is None))
            last_file = sorted((ROOT / "data").glob("*.csv"))[-1]
            window._load_history(str(last_file))
            self.assertTrue(wait_until(lambda: window.loader is None, 15))
            self.assertEqual(window.mode, "历史")
            self.assertFalse(window.is_connected)
            self.assertGreater(window.store.count, 0)
            window._return_live()
            self.assertEqual(window.mode, "实时")
            self.assertIsNone(window.source)
        finally:
            if window.source:
                window._disconnect()
                wait_until(lambda: window.source is None)
            window.close()


if __name__ == "__main__":
    print("测试产物保留在：", OUTPUT)
    unittest.main(verbosity=2)
