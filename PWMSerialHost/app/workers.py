"""串口、模拟设备、磁盘记录和历史加载后台任务。"""

import csv
import hashlib
import json
import queue
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
import numpy as np
import serial
from PySide6.QtCore import QThread, Signal

from configuration import ROOT, decode_command
from data_store import DataStore, CsvRecorder, csv_metadata
from protocol import FrameParser
from raw_monitor import RawDataBuffer


class AcquisitionWorker(QThread):
    """只负责收发和解析，以有界队列把批次交给磁盘任务。"""

    message = Signal(str)
    sent = Signal(object)
    connected = Signal()
    failure = Signal(str)
    statistics = Signal(object)

    def __init__(self, config, settings, batches, demo=False):
        super().__init__()
        self.config, self.settings, self.batches = config, settings, batches
        self.demo = demo
        self.commands = queue.Queue(maxsize=8)
        self.stop_event = threading.Event()
        self.overflow = False
        self.last_received = 0.0
        self.raw_buffer = RawDataBuffer()

    def send(self, token, data):
        try:
            self.commands.put_nowait((token, data))
        except queue.Full:
            self.message.emit("发送队列已满，本次命令未发送")
            return False
        return True

    def stop(self):
        self.stop_event.set()

    def run(self):
        port = None
        pending = []
        parser = FrameParser(self.config)
        try:
            if not self.demo:
                port = serial.Serial(**self.settings, timeout=0.01, write_timeout=0.5)
            self.connected.emit()
            start = time.monotonic()
            next_emit = start
            last_publish = start
            last_statistics = start
            demo_frames = 0
            pending = []
            last_time = 0.0
            values = {item["key"]: float(item.get("min", 0)) for item in self.config["protocol"]["channels"]}
            fields = {field["key"]: field for group in self.config["parameters"] for field in group["fields"]}
            values.update({key: field["default"] for key, field in fields.items()})
            values.update(state=0, dacx=fields["dacx"]["min"])
            mode, ignition_end = 0, 0.0
            while not self.stop_event.is_set():
                now = time.monotonic()
                try:
                    token, command = self.commands.get_nowait()
                except queue.Empty:
                    command = None
                if command is not None:
                    if port:
                        written = port.write(command)
                        if written != len(command):
                            raise OSError("串口命令未完整写入")
                    else:
                        mode, ignition_end = self._demo_command(command, values, mode, ignition_end, now)
                    self.sent.emit(token)
                    command_id, args = decode_command(command)
                    self.message.emit(f"已发送：P{command_id} " + "、".join(f"{value:.7g}" if isinstance(value, float) else str(value) for value in args))
                if port:
                    chunk = port.read(min(65536, max(1, port.in_waiting)))
                    self.raw_buffer.feed(chunk)
                    frames = parser.feed(chunk)
                else:
                    if ignition_end and now >= ignition_end:
                        values.update(state=2, dacx=fields["dacx"]["default"])
                        ignition_end = 0.0
                    amount = min(100, max(0, int((now - next_emit) * 1000)))
                    if amount:
                        next_emit += amount / 1000
                        values["Ib_meas"] = values["Ib_ref"] if values["state"] == 4 else (1.0 if values["state"] >= 2 else 0.0)
                        frames = np.array([[values[item["key"]] for item in self.config["protocol"]["channels"]]] * amount, dtype=np.float32)
                        frames[:, 0] += (0.01 * np.sin((np.arange(amount) / 1000 + now) * 15)) if values["state"] >= 2 else 0
                        np.clip(frames[:, 0], 0.0, 3.3, out=frames[:, 0])
                        if "Ib_raw" in values:
                            raw_index = next(index for index, channel in enumerate(parser.channels) if channel["key"] == "Ib_raw")
                            frames[:, raw_index] = frames[:, 0]
                            if values["state"] in (3, 4):
                                sample_times = next_emit - np.arange(amount, 0, -1) / 1000
                                fraction = values["duty"] / 100
                                high = (sample_times * values["pwmFreq"]) % 1.0 < fraction
                                frames[:, raw_index] = np.clip(frames[:, 0] + 0.4 * (high - fraction), 0.0, 3.3)
                    else:
                        frames = np.empty((0, len(parser.channels)), dtype=np.float32)
                    self.stop_event.wait(0.005)
                if len(frames):
                    if self.demo:
                        demo_frames += len(frames)
                        raw_frames = np.empty((len(frames), parser.size), dtype=np.uint8)
                        raw_frames[:, :parser.unpack.size] = frames.astype(self.config["protocol"]["byte_order"] + "f4").view(np.uint8).reshape(len(frames), -1)
                        raw_frames[:, parser.unpack.size:] = np.frombuffer(parser.tail, dtype=np.uint8)
                        self.raw_buffer.feed(raw_frames.tobytes())
                    self.last_received = time.monotonic()
                    wall = time.time()
                    elapsed = time.monotonic() - start
                    # 同一次读取中的帧采用接收批次时间，不伪造设备采样时间。
                    times = np.full(len(frames), max(last_time, elapsed), dtype=np.float64)
                    walls = np.full(len(frames), wall, dtype=np.float64)
                    last_time = elapsed
                    pending.append((times, walls, frames))
                if time.monotonic() - last_publish >= 0.04:
                    self._publish(pending)
                    pending = []
                    last_publish = time.monotonic()
                if time.monotonic() - last_statistics >= 1:
                    stats = parser.diagnostics()
                    if self.demo:
                        stats.update(received_bytes=demo_frames * parser.size, valid_frames=demo_frames, tail_count=demo_frames)
                    self.statistics.emit(stats)
                    last_statistics = time.monotonic()
            self._publish(pending)
            if parser.invalid_bytes:
                self.message.emit(f"本次丢弃无效字节：{parser.invalid_bytes}")
        except Exception as error:
            self.failure.emit(f"采集结束：{error}")
        finally:
            if not self.demo:
                self.statistics.emit(parser.diagnostics())
            if pending and not self.stop_event.is_set():
                self._publish(pending)
            if port:
                port.close()
            # 磁盘任务会持续排空队列，结束标记不得抢占尚未处理的数据。
            self.batches.put(None)

    def _publish(self, pending):
        if not pending:
            return
        batch = tuple(np.concatenate([item[index] for item in pending]) for index in range(3))
        try:
            self.batches.put_nowait(("data", batch))
        except queue.Full:
            if not self.overflow:
                self.overflow = True
                self.failure.emit("磁盘处理队列溢出，本批次丢失；记录将停止，接收与控制继续")
            self.batches.recording_failure.set()

    def _demo_command(self, command, values, mode, ignition_end, now):
        """模拟协议状态约束，仅用于不连接硬件的功能验证。"""
        try:
            command_id, args = decode_command(command)
        except ValueError:
            return mode, ignition_end
        controls = self.config["controls"]
        if command_id == controls["ignition"]["command"] and args[0] == 1 and values["state"] == 0:
            values["state"] = 1
            ignition_end = now + 0.11
        elif command_id == controls["shutdown"]["command"]:
            if args == (1,) and values["state"] == 2:
                values.update(state=0, dacx=0)
        elif command_id == controls["mode"]["command"] and values["state"] in (0, 2):
            mode = int(args[0])
        elif command_id == controls["run"]["command"]:
            if args[0] == 1 and values["state"] == 2:
                values["state"] = 4 if mode else 3
                if mode:
                    values["duty"] = 50
            elif args[0] == 0 and values["state"] in (3, 4):
                values["state"] = 2
        else:
            for group in self.config["parameters"]:
                if group["command"] != command_id:
                    continue
                keys = [field["key"] for field in group["fields"]]
                allowed = values["state"] == 2 or (keys == ["pwmFreq"] and values["state"] == 0)
                allowed |= values["state"] == 3 and keys in (["high", "low"], ["duty"])
                allowed |= keys == ["Ib_ref"] or (keys == ["Kp", "Ki", "Kd", "tau_f_ms"] and values["state"] == 0)
                if allowed and all(field["min"] <= value <= float(np.float32(field["max"])) for field, value in zip(group["fields"], args)) and (group.get("constraint") != "descending" or args[0] > args[1]):
                    values.update(zip(keys, args))
        return mode, ignition_end


class StorageWorker(QThread):
    """串行消费批次，发布最新帧；磁盘写入不阻塞串口线程。"""

    latest = Signal(object)
    recording = Signal(str)
    recording_stopped = Signal()
    message = Signal(str)

    def __init__(self, config, batches, store):
        super().__init__()
        self.config, self.batches, self.store = config, batches, store
        self.rebuild = threading.Event()
        self.stop_recording = threading.Event()
        self.record_enabled = True
        self.batches.recording_failure = threading.Event()

    def run(self):
        recorder = CsvRecorder(self.config)
        cache_enabled = True
        try:
            while True:
                if self.stop_recording.is_set():
                    self.rebuild.clear()
                    self.record_enabled = False
                    try:
                        recorder.close()
                    except OSError as error:
                        self.message.emit(f"记录关闭失败：{error}")
                    self.stop_recording.clear()
                    self.recording_stopped.emit()
                try:
                    item = self.batches.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    break
                _, (times, walls, values) = item
                if self.rebuild.is_set():
                    self.rebuild.clear()
                    try:
                        recorder.close()
                    except OSError as error:
                        self.message.emit(f"关闭旧记录失败：{error}")
                    recorder = CsvRecorder(self.config)
                    self.record_enabled = True
                    self.batches.recording_failure.clear()
                if self.batches.recording_failure.is_set() and self.record_enabled:
                    self.record_enabled = False
                    try:
                        recorder.close()
                    except OSError:
                        pass
                    self.recording.emit("记录已停止：队列溢出导致数据不完整，请检查后重建数据")
                if self.record_enabled and not self.stop_recording.is_set():
                    try:
                        old_path = recorder.path
                        recorder.write(times, walls, values)
                        if recorder.path != old_path:
                            self.recording.emit(str(recorder.path))
                    except Exception as error:
                        self.record_enabled = False
                        self.recording.emit("记录已停止：" + str(error))
                        try:
                            recorder.close()
                        except OSError:
                            pass
                if cache_enabled:
                    try:
                        self.store.append(times, walls, values)
                    except Exception as error:
                        cache_enabled = False
                        self.message.emit(f"波形磁盘缓存停止更新：{error}；接收和控制继续")
                self.latest.emit((times[-1], walls[-1], values[-1].copy(), time.monotonic()))
        finally:
            try:
                recorder.close()
            except OSError as error:
                self.message.emit(f"记录关闭失败：{error}")
            self.store.close()


class HistoryWorker(QThread):
    """分块读取软件CSV，并创建可复用磁盘索引。"""

    progress = Signal(int)
    loaded = Signal(object)
    failed = Signal(str)

    def __init__(self, path):
        super().__init__()
        self.path = Path(path)
        self.cancel = threading.Event()

    def run(self):
        store = None
        try:
            config = csv_metadata(self.path)
            stat = self.path.stat()
            identity = f"{self.path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"
            digest = hashlib.sha256(identity.encode()).hexdigest()[:24]
            cache_root = ROOT / "data" / "cache"
            manifest = cache_root / f"history_{digest}.json"
            if manifest.exists():
                saved = json.loads(manifest.read_text(encoding="utf-8"))
                store = DataStore.open_existing(cache_root / saved["folder"], config["protocol"]["channels"])
                if not self.cancel.is_set():
                    self.loaded.emit((store, config, str(self.path)))
                return
            folder = cache_root / f"history_{digest}_{uuid.uuid4().hex[:8]}"
            store = DataStore(folder, config["protocol"]["channels"])
            total_lines, last_time, chunk = 0, -1.0, []
            with open(self.path, encoding="utf-8-sig", newline="") as stream:
                stream.readline()
                stream.readline()
                reader = csv.reader(stream)
                for row in reader:
                    if self.cancel.is_set():
                        return
                    if len(row) != store.width + 2:
                        raise ValueError(f"数据行 {total_lines + 3} 列数错误")
                    elapsed = float(row[1])
                    wall = datetime.fromisoformat(row[0]).timestamp()
                    values = [float(value) for value in row[2:]]
                    if not np.isfinite([elapsed, wall] + values).all() or elapsed < last_time or elapsed < 0:
                        raise ValueError(f"数据行 {total_lines + 3} 包含无效数值或倒退时间")
                    last_time = elapsed
                    chunk.append([elapsed, wall] + values)
                    total_lines += 1
                    if len(chunk) >= 8192:
                        array = np.array(chunk, dtype=np.float64)
                        store.append(array[:, 0], array[:, 1], array[:, 2:].astype(np.float32))
                        chunk.clear()
                        # 文本缓冲器可能超前读取，进度只用于估计，不宣称精确解析百分比。
                        self.progress.emit(min(99, int(stream.buffer.tell() * 100 / max(stat.st_size, 1))))
                if chunk:
                    array = np.array(chunk, dtype=np.float64)
                    store.append(array[:, 0], array[:, 1], array[:, 2:].astype(np.float32))
            if store.count == 0:
                raise ValueError("文件没有有效数据")
            store.close()
            if self.cancel.is_set():
                return
            manifest.write_text(json.dumps({"folder": folder.name}, ensure_ascii=False), encoding="utf-8")
            self.progress.emit(100)
            self.loaded.emit((store, config, str(self.path)))
        except Exception as error:
            self.failed.emit(str(error))
        finally:
            if store:
                store.close()
