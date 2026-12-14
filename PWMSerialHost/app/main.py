"""串口上位机入口与桌面界面。"""

import argparse
import queue
import sys
import time
import uuid
from datetime import datetime

from qt_environment import configure_qt_environment

configure_qt_environment()

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QByteArray, QSettings, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QGroupBox, QLabel, QPushButton, QToolButton, QComboBox, QDoubleSpinBox, QCheckBox,
    QScrollArea, QSplitter, QPlainTextEdit, QFileDialog, QMessageBox, QProgressDialog, QDockWidget, QFrame, QTabWidget,
)
from serial.tools import list_ports

from configuration import ROOT, decode_command, load_config, format_command
from data_store import DataStore
from workers import AcquisitionWorker, StorageWorker, HistoryWorker
from raw_monitor import RawMonitor

class MainWindow(QMainWindow):
    """请求按钮与实际反馈独立，所有耗时采集和文件导入放在后台。"""

    def __init__(self, config, demo=False, layout_settings=None):
        super().__init__()
        if not QFontDatabase.families():
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
        QApplication.instance().setFont(QFont("Microsoft YaHei", 10))
        self.config, self.demo = config, demo
        self.layout_settings = layout_settings
        self.source = self.storage = self.loader = None
        self.store = None
        self.active_config = config
        self.mode = "实时"
        self.is_connected = False
        self.first_frame = True
        self.record_active = False
        self.record_stop_pending = False
        self.last_received = 0.0
        self.last_ib_display = 0.0
        self.connected_at = 0.0
        self.latest_values = None
        self.device_state = None
        self.stale = True
        self.shutdown_waiting = False
        self.follow = True
        self.auto_fit = False
        self.paused = False
        self.clear_time = 0.0
        self.dirty = True
        self.requests = {"ignition": False, "run": False, "mode": None}
        self.disconnect_callback = None
        self.closing = False
        self.pending_controls = set()
        self.last_diagnostic_log = 0.0
        self.raw_sample_logged = False
        self.setWindowTitle("串口实验上位机" + (" · 模拟设备" if demo else ""))
        self._build_ui()
        work_area = self.screen().availableGeometry()
        self.resize(min(1200, int(work_area.width() * 0.95)), min(760, int(work_area.height() * 0.92)))
        self._restore_layout()
        self._set_curves(config)
        self._refresh_ports()
        self._update_enabled()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(config["plot"]["refresh_ms"])

    def _build_ui(self):
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self.connection_tab = QWidget()
        self.control_tab = QScrollArea()
        self.control_tab.setFrameShape(QFrame.Shape.NoFrame)
        self.control_tab.setWidgetResizable(True)
        self._build_connection_tab()
        self._build_control_tab()
        self.tabs.addTab(self.connection_tab, "串口与日志")
        self.tabs.addTab(self.control_tab, "控制与遥测")
        self._build_raw_monitor()
        self.tabs.currentChanged.connect(self._tab_changed)
        self._update_control_labels()
        self._update_lamps(None)

    def _build_connection_tab(self):
        layout = QVBoxLayout(self.connection_tab)
        serial_box = QGroupBox("串口连接")
        serial_layout = QGridLayout(serial_box)
        self.port = QComboBox()
        self.port.setMinimumWidth(130)
        self.port.setEditable(True)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self._refresh_ports)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        self.baud.addItems(["9600", "115200", "460800", "921600"])
        self.baud.setCurrentText(str(self.config["serial"]["baudrate"]))
        self.bits = QComboBox()
        self.bits.addItems(["8", "7", "6", "5"])
        self.bits.setCurrentText(str(self.config["serial"]["bytesize"]))
        self.parity = QComboBox()
        self.parity.addItems(["N", "E", "O", "M", "S"])
        self.parity.setCurrentText(self.config["serial"]["parity"])
        self.stopbits = QComboBox()
        self.stopbits.addItems(["1", "1.5", "2"])
        self.stopbits.setCurrentText(str(self.config["serial"]["stopbits"]))
        self.flow = QComboBox()
        self.flow.addItems(["None", "RTS/CTS", "XON/XOFF"])
        self.flow.setCurrentText(self.config["serial"]["flowcontrol"])
        settings = (("端口", self.port), ("波特率", self.baud), ("数据位", self.bits),
                    ("校验", self.parity), ("停止位", self.stopbits), ("流控", self.flow))
        for column, (label, widget) in enumerate(settings):
            serial_layout.addWidget(QLabel(label), 0, column)
            serial_layout.addWidget(widget, 1, column)
        serial_layout.setColumnStretch(0, 1)
        serial_layout.addWidget(refresh, 1, len(settings))
        self.connect_button = QPushButton("连接")
        self.connect_button.clicked.connect(self._toggle_connection)
        serial_layout.addWidget(self.connect_button, 1, len(settings) + 1)
        layout.addWidget(serial_box)
        self.diagnostic_label = QLabel("接收诊断：未连接")
        self.diagnostic_label.setWordWrap(True)
        self.diagnostic_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.diagnostic_label)
        self.serial_settings = [self.port, self.baud, self.bits, self.parity, self.stopbits, self.flow, refresh]

        log_box = QGroupBox("通信日志")
        log_layout = QVBoxLayout(log_box)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(300)
        log_layout.addWidget(self.log)
        layout.addWidget(log_box, 1)

        record_row = QHBoxLayout()
        self.record_label = QLabel("记录：未开始")
        self.record_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.record_label.setWordWrap(True)
        self.rebuild_button = QPushButton("重建数据")
        self.rebuild_button.clicked.connect(self._rebuild)
        self.stop_recording_button = QPushButton("中止保存")
        self.stop_recording_button.clicked.connect(self._stop_recording)
        record_row.addWidget(self.record_label, 1)
        record_row.addWidget(self.stop_recording_button)
        record_row.addWidget(self.rebuild_button)
        layout.addLayout(record_row)

    def _build_control_tab(self):
        content = QWidget()
        self.control_tab.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(5)

        controls_box = QGroupBox("请求操作与设备反馈（请求切换不代表设备已执行）")
        controls_layout = QGridLayout(controls_box)
        self.control_buttons = {}
        for index, name in enumerate(("ignition", "mode", "run")):
            button = QPushButton()
            button.setMinimumHeight(30)
            button.clicked.connect(lambda checked=False, key=name: self._toggle_control(key))
            self.control_buttons[name] = button
            controls_layout.addWidget(button, 0, index * 2, 1, 2)
        self.shutdown_button = QPushButton("熄火")
        self.shutdown_button.setMinimumHeight(30)
        self.shutdown_button.clicked.connect(self._request_shutdown)
        controls_layout.addWidget(self.shutdown_button, 0, 6)
        self.shutdown_status = QLabel("仅设备就绪时可请求熄火")
        controls_layout.addWidget(self.shutdown_status, 1, 6)
        self.state_lamps = {}
        for index, (number, name) in enumerate(self.config["states"].items()):
            lamp = QLabel("● " + name)
            lamp.setAlignment(Qt.AlignmentFlag.AlignCenter)
            controls_layout.addWidget(lamp, 1, index)
            self.state_lamps[int(number)] = lamp
        self.mode_lamps = [QLabel("● 开环"), QLabel("● 闭环")]
        mode_layout = QHBoxLayout()
        for lamp in self.mode_lamps:
            mode_layout.addWidget(lamp)
        controls_layout.addLayout(mode_layout, 1, 5)
        controls_layout.addWidget(QLabel("运行中先停止 PWM，等设备回到就绪，再点熄火。清除点火请求不能熄火。"), 2, 0, 1, 7)
        layout.addWidget(controls_box)

        splitter = QSplitter()
        self.control_splitter = splitter
        splitter.setChildrenCollapsible(False)
        parameter_panel = QWidget()
        parameter_layout = QVBoxLayout(parameter_panel)
        parameter_layout.setContentsMargins(2, 2, 2, 2)
        self.inputs, self.group_status, self.parameter_buttons = {}, {}, []
        section_titles = {"pwmFreq": "PWM参数", "high": "PWM参数", "duty": "PWM参数",
                          "Ib_ref": "闭环参数", "Kp": "闭环参数"}
        sections = {}
        for index, group in enumerate(self.config["parameters"]):
            section = section_titles.get(group["fields"][0]["key"], index)
            if section not in sections:
                box = QGroupBox(section if isinstance(section, str) else group["name"])
                grid = QGridLayout(box)
                grid.setContentsMargins(5, 7, 5, 6)
                parameter_layout.addWidget(box)
                sections[section] = (grid, 0)
            grid, row = sections[section]
            for field in group["fields"]:
                spin = QDoubleSpinBox()
                spin.setDecimals(field["decimals"])
                spin.setRange(field["min"], field["max"])
                spin.setSingleStep(field["step"])
                spin.setValue(field["default"])
                spin.setKeyboardTracking(False)
                field_label = QLabel(field["name"])
                field_label.setWordWrap(True)
                grid.addWidget(field_label, row, 0)
                grid.addWidget(spin, row, 1)
                self.inputs[field["key"]] = spin
                row += 1
            button = QToolButton()
            button.setText("发送")
            button.setToolTip(f"发送{group['name']}")
            button.clicked.connect(lambda checked=False, number=index: self._send_group(number))
            self.parameter_buttons.append(button)
            status = QLabel("尚未发送")
            status.setWordWrap(True)
            self.group_status[index] = (status, None)
            grid.addWidget(button, row, 0)
            grid.addWidget(status, row, 1)
            grid.setRowMinimumHeight(row + 1, 4)
            sections[section] = (grid, row + 2)
        parameter_layout.addStretch()
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(parameter_panel)
        scroll.setMinimumWidth(max(170, parameter_panel.minimumSizeHint().width() + scroll.verticalScrollBar().sizeHint().width()))
        splitter.addWidget(scroll)

        plot_panel = QWidget()
        plot_layout = QVBoxLayout(plot_panel)
        plot_layout.setContentsMargins(5, 2, 5, 2)
        toolbar = QGridLayout()
        self.open_button = QPushButton("打开历史CSV")
        self.open_button.clicked.connect(self._open_history)
        self.return_button = QPushButton("返回实时")
        self.return_button.clicked.connect(self._return_live)
        self.overview_button = QPushButton("全览")
        self.overview_button.clicked.connect(self._overview)
        self.auto_button = QPushButton("Auto")
        self.auto_button.setCheckable(True)
        self.auto_button.setToolTip("自动适配全部可视历史和已勾选曲线的幅值；拖动或缩放退出自动适配")
        self.auto_button.clicked.connect(self._auto)
        self.follow_button = QPushButton("跟随最新")
        self.follow_button.clicked.connect(self._follow)
        self.pause_button = QPushButton("暂停显示")
        self.pause_button.setCheckable(True)
        self.pause_button.toggled.connect(self._pause)
        self.clear_button = QPushButton("清空曲线")
        self.clear_button.clicked.connect(self._clear_plot)
        for index, button in enumerate((self.open_button, self.return_button, self.follow_button, self.pause_button,
                                        self.overview_button, self.auto_button, self.clear_button)):
            toolbar.addWidget(button, index // 3, index % 3)
        plot_layout.addLayout(toolbar)
        self.curve_toggles = QHBoxLayout()
        plot_layout.addLayout(self.curve_toggles)
        range_layout = QGridLayout()
        self.window_seconds = QDoubleSpinBox()
        self.window_seconds.setRange(0.01, 864000)
        self.window_seconds.setValue(self.config["plot"]["window_seconds"])
        self.window_seconds.valueChanged.connect(lambda: self._follow() if self.follow else None)
        range_layout.addWidget(QLabel("跟随窗口 / 秒"), 0, 0)
        range_layout.addWidget(self.window_seconds, 0, 1)
        self.range_start, self.range_end = QDoubleSpinBox(), QDoubleSpinBox()
        for spin in (self.range_start, self.range_end):
            spin.setRange(0, 864000)
            spin.setDecimals(3)
        self.range_end.setValue(10)
        self.range_start.setToolTip("范围起点 / 秒")
        self.range_end.setToolTip("范围终点 / 秒")
        range_layout.addWidget(self.range_start, 1, 0)
        range_layout.addWidget(self.range_end, 1, 1)
        apply_range = QPushButton("应用范围")
        apply_range.setToolTip("应用横轴时间范围，单位为秒")
        apply_range.clicked.connect(self._apply_range)
        range_layout.addWidget(apply_range, 1, 2)
        plot_layout.addLayout(range_layout)
        self.plot = pg.PlotWidget(background="w")
        self.plot.setLabel("bottom", "相对时间", units="s")
        self.plot.getAxis("bottom").enableAutoSIPrefix(False)
        self.plot.getAxis("left").enableAutoSIPrefix(False)
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.addLegend()
        self.plot.setLabel("right", "占空比", units="%")
        duty_axis = self.plot.getAxis("right")
        duty_axis.enableAutoSIPrefix(False)
        self.duty_view = pg.ViewBox(enableMouse=False, enableMenu=False)
        self.plot.scene().addItem(self.duty_view)
        duty_axis.linkToView(self.duty_view)
        self.duty_view.setXLink(self.plot.getViewBox())
        self.duty_view.setYRange(0, 100, padding=0)
        self.plot.getViewBox().sigResized.connect(self._sync_duty_view)
        self.plot.getViewBox().sigRangeChangedManually.connect(self._manual_range)
        self.plot.getViewBox().sigXRangeChanged.connect(lambda: self._mark_dirty())
        self.plot.setXRange(0, 10, padding=0)
        self.plot.setMinimumHeight(180)
        plot_layout.addWidget(self.plot, 1)
        self.cursor = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#888888", style=Qt.PenStyle.DashLine))
        self.plot.addItem(self.cursor)
        self.mouse_proxy = pg.SignalProxy(self.plot.scene().sigMouseMoved, rateLimit=20, slot=self._mouse_moved)
        self.cursor_label = QLabel("移动鼠标读取原始数据")
        self.cursor_label.setWordWrap(True)
        plot_layout.addWidget(self.cursor_label)
        self.view_status = QLabel("实时模式 · 尚无数据")
        plot_layout.addWidget(self.view_status)
        splitter.addWidget(plot_panel)
        splitter.addWidget(self._build_telemetry_panel())
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([174, 580, 166])
        layout.addWidget(splitter, 1)

    def _build_telemetry_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self.feedback_box = QGroupBox("设备遥测")
        grid = QGridLayout(self.feedback_box)
        grid.setContentsMargins(5, 7, 5, 6)
        grid.setHorizontalSpacing(6)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.feedback_labels = {}
        for index, channel in enumerate(self.config["protocol"]["channels"]):
            name = QLabel(channel["name"])
            name.setWordWrap(True)
            grid.addWidget(name, index, 0)
            value = QLabel("—")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if channel["key"] in ("Ib_meas", "Ib_raw"):
                font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
                font.setPointSizeF(QApplication.font().pointSizeF())
                value.setFont(font)
                value.setFixedWidth(value.fontMetrics().horizontalAdvance(f"-3.300 {channel['unit']}".rstrip()) + 2)
                value.setToolTip(f"每 {self.config['display']['ib_refresh_ms']} ms 最多刷新一次；曲线和记录使用原始遥测。")
                grid.addWidget(value, index, 1, Qt.AlignmentFlag.AlignRight)
            else:
                value.setWordWrap(True)
                grid.addWidget(value, index, 1)
            self.feedback_labels[channel["key"]] = value
        layout.addWidget(self.feedback_box)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(panel)
        scroll.setMinimumWidth(166)
        return scroll

    def _build_raw_monitor(self):
        self.connection_label = QLabel("未连接")
        self.statusBar().addPermanentWidget(self.connection_label)
        self.raw_dock = QDockWidget("原始串口数据（接收字节流，不经过协议解析）", self)
        self.raw_dock.setObjectName("raw_serial_data")
        self.raw_monitor = RawMonitor()
        self.raw_dock.setWidget(self.raw_monitor)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.raw_dock)
        self.raw_dock.hide()
        self.raw_button = QPushButton("原始数据窗口")
        self.raw_button.clicked.connect(self._show_raw_monitor)
        self.statusBar().addPermanentWidget(self.raw_button)

    def _tab_changed(self, index):
        if self.tabs.widget(index) is self.control_tab and not self.raw_dock.isFloating():
            self.raw_dock.hide()

    def _message(self, message):
        self.log.appendPlainText(datetime.now().strftime("%H:%M:%S ") + message)

    def _show_raw_monitor(self):
        self.tabs.setCurrentWidget(self.connection_tab)
        was_hidden = self.raw_dock.isHidden()
        self.raw_dock.show()
        if was_hidden and not self.raw_dock.isFloating():
            self.resizeDocks([self.raw_dock], [120], Qt.Orientation.Vertical)
        self.raw_dock.raise_()

    def _refresh_ports(self):
        previous = self.port.currentText()
        self.port.clear()
        if self.demo:
            self.port.addItem("模拟设备")
        else:
            for port in list_ports.comports():
                self.port.addItem(port.device)
                self.port.setItemData(self.port.count() - 1, port.description, Qt.ItemDataRole.ToolTipRole)
        if previous:
            self.port.setCurrentText(previous)

    def _update_enabled(self):
        busy = self.source is not None
        loading = self.loader is not None
        self.connect_button.setEnabled(not loading and self.mode == "实时" and (not busy or self.is_connected))
        self.connect_button.setText("断开" if self.is_connected else ("连接中 / 收尾中" if busy else "连接"))
        for widget in self.serial_settings:
            widget.setEnabled(not busy and not loading and self.mode == "实时")
        for name, button in self.control_buttons.items():
            button.setEnabled(self.is_connected and name not in self.pending_controls)
        self.shutdown_button.setEnabled(self._can_shutdown())
        for button in self.parameter_buttons:
            button.setEnabled(self.is_connected)
        self.stop_recording_button.setEnabled(self.is_connected and self.record_active and not self.record_stop_pending)
        self.rebuild_button.setEnabled(self.is_connected and not self.first_frame and not self.record_stop_pending)
        self.open_button.setEnabled(not loading and (not busy or self.is_connected))
        self.return_button.setEnabled(self.mode == "历史" and not loading)
        for button in (self.follow_button, self.pause_button, self.clear_button):
            button.setEnabled(self.mode == "实时" and not loading)

    def _toggle_connection(self):
        if self.is_connected:
            self._disconnect()
            return
        try:
            if not self.demo and not self.port.currentText().strip():
                raise ValueError("请选择串口")
            settings = dict(port=self.port.currentText().strip(), baudrate=int(self.baud.currentText()),
                            bytesize=int(self.bits.currentText()), parity=self.parity.currentText(),
                            stopbits=float(self.stopbits.currentText()),
                            rtscts=self.flow.currentText() == "RTS/CTS", xonxoff=self.flow.currentText() == "XON/XOFF")
            if settings["baudrate"] <= 0:
                raise ValueError("波特率必须大于0")
            folder = ROOT / "data" / "cache" / ("live_" + uuid.uuid4().hex)
            self.store = DataStore(folder, self.config["protocol"]["channels"])
            self.active_config = self.config
            self._set_curves(self.config)
            batches = queue.Queue(maxsize=64)
            recording_config = dict(self.config, _source="demo" if self.demo else "serial")
            self.storage = StorageWorker(recording_config, batches, self.store)
            self.source = AcquisitionWorker(self.config, settings, batches, demo=self.demo)
            self.raw_monitor.set_buffer(self.source.raw_buffer, self.demo)
            self.source.connected.connect(self._connected)
            self.source.sent.connect(self._sent)
            self.source.message.connect(self._message)
            self.source.failure.connect(self._failure)
            self.source.statistics.connect(self._diagnostics)
            self.source.finished.connect(self._source_finished)
            self.storage.latest.connect(self._latest)
            self.storage.recording.connect(self._recording)
            self.storage.recording_stopped.connect(self._recording_stopped)
            self.storage.message.connect(self._message)
            self.storage.finished.connect(self._storage_finished)
            self.first_frame = True
            self.last_diagnostic_log = 0.0
            self.raw_sample_logged = False
            protocol = self.config["protocol"]
            channel_count = len(protocol["channels"])
            frame_size = channel_count * 4 + len(bytes.fromhex(protocol["tail_hex"]))
            self.diagnostic_label.setText(f"接收诊断：等待串口字节，预期{channel_count}通道、{frame_size}字节帧")
            self.feedback_box.setTitle("设备遥测 · 等待数据")
            self.latest_values = None
            self.device_state = None
            self.last_received = 0
            self.stale = True
            self.shutdown_waiting = False
            self.shutdown_status.setText("仅设备就绪时可请求熄火")
            self.clear_time = 0
            self.follow = True
            self._stop_auto()
            self.pause_button.setChecked(False)
            self.requests = {"ignition": False, "run": False, "mode": None}
            self.pending_controls.clear()
            self._update_control_labels()
            self._update_lamps(None)
            for label in self.feedback_labels.values():
                label.setText("—")
            for index, (label, _) in self.group_status.items():
                label.setText("尚未发送")
                self.group_status[index] = (label, None)
            self.record_label.setText("记录：等待首个有效帧")
            self.record_active = True
            self.record_stop_pending = False
            self.storage.start()
            self.source.start()
            self._update_enabled()
        except Exception as error:
            self._message(f"连接失败：{error}")

    def _connected(self):
        self.is_connected = True
        self.connected_at = time.monotonic()
        self.connection_label.setText("已连接 · 等待有效遥测" + (" · 模拟数据" if self.demo else ""))
        self._message("串口已连接" + ("（模拟设备，不连接硬件）" if self.demo else ""))
        if not self.demo:
            self._message(f"连接参数：{self.port.currentText()}，{self.baud.currentText()} bit/s，"
                          f"{self.bits.currentText()}{self.parity.currentText()}{self.stopbits.currentText()}，流控 {self.flow.currentText()}")
        self._update_enabled()

    def _disconnect(self, callback=None):
        self.disconnect_callback = callback
        self.is_connected = False
        if self.source:
            self.source.stop()
        self._update_enabled()

    def _source_finished(self):
        self.is_connected = False
        if self.shutdown_waiting:
            self.shutdown_waiting = False
            self.shutdown_status.setText("连接结束 · 未确认熄火")
        self._update_enabled()

    def _storage_finished(self):
        # 写入任务已经完成尾部落盘，再执行历史切换或退出。
        if self.source and not self.source.isFinished():
            QTimer.singleShot(20, self._storage_finished)
            return
        source, storage = self.source, self.storage
        self.source = self.storage = None
        if source:
            source.deleteLater()
        if storage:
            storage.deleteLater()
        self.is_connected = False
        self.stale = True
        self._update_lamps(None)
        self.connection_label.setText("未连接 · 最后数据已过期")
        self.feedback_box.setTitle("设备遥测 · 已过期")
        self.record_label.setText(self.record_label.text() + "（已结束）")
        self._message("通信已结束，设备未收到自动停止命令")
        self._update_enabled()
        callback, self.disconnect_callback = self.disconnect_callback, None
        if callback:
            callback()
        if self.closing:
            self.close()

    def _failure(self, message):
        self._message(message)
        self.connection_label.setText(message)

    def _diagnostics(self, stats):
        """把原始接收和有效遥测分开，显示拒帧的具体原因。"""
        text = (f"接收 {stats['received_bytes']:,} 字节 | 有效 {stats['valid_frames']:,} 帧 | "
                f"帧尾 {stats['tail_count']:,} 个 | 拒绝 {stats['rejected_frames']:,} 帧 | "
                f"预期 {stats['expected_size']} 字节/帧")
        problem = ""
        if stats["received_bytes"] == 0:
            problem = "尚未收到任何串口字节：检查COM口、下位机是否发送以及接线"
        elif stats["valid_frames"] == 0:
            if stats["last_error"]:
                problem = "解析拒绝：" + stats["last_error"]
            elif stats["tail_count"] == 0:
                problem = "收到字节但未发现帧尾00 00 80 7F：检查波特率、烧录版本和发送格式"
            else:
                problem = "已发现帧尾，但未组成有效帧：检查通道数、长度和字节序"
        elif stats["rejected_frames"]:
            problem = "部分帧被拒绝，最近原因：" + stats["last_error"]
        if stats["tail_spacings"]:
            text += " | 最近帧尾间距 " + ",".join(str(value) for value in stats["tail_spacings"][-4:])
        if problem:
            text += "\n" + problem
            if time.monotonic() - self.last_diagnostic_log >= 5:
                self._message(problem)
                self.last_diagnostic_log = time.monotonic()
        if stats["received_bytes"] and stats["valid_frames"] == 0 and not self.raw_sample_logged:
            self._message("原始接收前64字节：" + stats["sample_hex"])
            self.raw_sample_logged = True
        self.diagnostic_label.setText(text)

    def _recording(self, path):
        if self.record_stop_pending:
            return
        self.record_label.setText("记录：" + path)
        if path.startswith("记录已停止"):
            self.record_active = False
            self._update_enabled()
            self._message(path)
            QMessageBox.warning(self, "记录已停止", path + "\n接收与控制继续。处理后点击“重建数据”重试。")

    def _stop_recording(self):
        if self.storage and self.is_connected and self.record_active and not self.record_stop_pending:
            self.record_stop_pending = True
            self.record_label.setText("记录：正在中止保存…")
            self.storage.stop_recording.set()
            self._update_enabled()

    def _recording_stopped(self):
        self.record_active = False
        self.record_stop_pending = False
        self.record_label.setText("记录：已中止保存 CSV")
        self._message("已中止保存 CSV，串口接收和波形继续")
        self._update_enabled()

    def _latest(self, payload):
        elapsed, wall, values, stamp = payload
        if self.mode != "实时":
            return
        self.latest_values = values
        self.last_received = stamp
        mapping = dict(zip([item["key"] for item in self.config["protocol"]["channels"]], values))
        state = int(mapping[self.config["protocol"]["state_field"]])
        self.device_state = state
        refresh_ib = self.stale or stamp - self.last_ib_display >= self.config["display"]["ib_refresh_ms"] / 1000
        self.stale = False
        if self.shutdown_waiting and state == 0 and mapping["dacx"] == 0:
            self.shutdown_waiting = False
            self.shutdown_status.setText("遥测：已回到空闲 · DAC 为 0")
            self.requests["ignition"] = False
            self._update_control_labels()
        elif not self.shutdown_waiting and state != 0:
            self.shutdown_status.setText("仅设备就绪时可请求熄火")
        self.shutdown_button.setEnabled(self._can_shutdown())
        if self.first_frame:
            self.first_frame = False
            for key, spin in self.inputs.items():
                spin.setValue(float(mapping[key]))
            self.requests["run"] = state in (3, 4)
            self.requests["mode"] = (state == 4) if state in (3, 4) else None
            self._update_control_labels()
            self._update_enabled()
        for channel, value in zip(self.config["protocol"]["channels"], values):
            key = channel["key"]
            if key in ("Ib_meas", "Ib_raw"):
                if not refresh_ib:
                    continue
                self.last_ib_display = stamp
                displayed = f"{float(value):+.3f} {channel['unit']}".rstrip()
            else:
                displayed = f"{float(value):.6g} {channel['unit']}".rstrip()
            label = self.feedback_labels[key]
            if label.text() != displayed:
                label.setText(displayed)
        for index, (label, expected) in self.group_status.items():
            if expected:
                match = all(float(mapping[key]) == number for key, number in expected.items())
                label.setText("回传值匹配（非ACK）" if match else "已发送 · 回传尚未匹配")
        self.feedback_box.setTitle("设备遥测")
        self._update_lamps(state)
        self.connection_label.setText("遥测正常" + (" · 模拟数据" if self.demo else ""))
        self.dirty = True

    def _update_lamps(self, state):
        for number, label in self.state_lamps.items():
            label.setStyleSheet("color: #138a50; font-weight: bold;" if state == number else "color: #9ca3af;")
        for index, label in enumerate(self.mode_lamps):
            label.setStyleSheet("color: #1677ff; font-weight: bold;" if state == (3 + index) else "color: #9ca3af;")

    def _update_control_labels(self):
        for name, button in self.control_buttons.items():
            value = self.requests[name]
            labels = self.config["controls"][name]["labels"]
            if name == "mode":
                button.setText("模式未确认 · 点击请求开环" if value is None else ("已请求闭环 · 点击请求开环" if value else "已请求开环 · 点击请求闭环"))
            else:
                button.setText(labels[1] if value else labels[0])

    def _toggle_control(self, name):
        value = self.requests[name]
        target = False if name == "mode" and value is None else not bool(value)
        command = format_command(self.config["controls"][name]["command"], [int(target)])
        if self.source and self.is_connected:
            token = {"kind": "control", "name": name, "target": target}
            if self.source.send(token, command):
                self.pending_controls.add(name)
                self._update_enabled()

    def _can_shutdown(self):
        return (self.is_connected and self.mode == "实时" and not self.stale and self.device_state == 2
                and time.monotonic() - self.last_received <= self.config["timeout_seconds"]
                and "shutdown" not in self.pending_controls)

    def _request_shutdown(self):
        if self.source and self._can_shutdown():
            command = format_command(self.config["controls"]["shutdown"]["command"], [1])
            if self.source.send({"kind": "shutdown"}, command):
                self.pending_controls.add("shutdown")
                self.shutdown_waiting = True
                self.shutdown_status.setText("熄火请求待发送")
                self._update_enabled()

    def _send_group(self, index):
        group = self.config["parameters"][index]
        values = [self.inputs[field["key"]].value() for field in group["fields"]]
        if group.get("constraint") == "descending" and values[0] <= values[1]:
            QMessageBox.warning(self, "参数不合法", "高电平DAC必须大于低电平DAC")
            return
        try:
            command = format_command(group["command"], values)
            _, sent_values = decode_command(command)
            expected = dict(zip([field["key"] for field in group["fields"]], sent_values))
            if self.source and self.is_connected:
                self.source.send({"kind": "parameter", "index": index, "expected": expected}, command)
        except ValueError as error:
            QMessageBox.warning(self, "参数不合法", str(error))

    def _sent(self, token):
        if token["kind"] == "control":
            self.requests[token["name"]] = token["target"]
            self.pending_controls.discard(token["name"])
            self._update_control_labels()
            self._update_enabled()
        elif token["kind"] == "shutdown":
            self.pending_controls.discard("shutdown")
            if self.shutdown_waiting:
                self.shutdown_status.setText("熄火请求已发送 · 等待遥测")
            self._update_enabled()
        else:
            index = token["index"]
            label, _ = self.group_status[index]
            self.group_status[index] = (label, token["expected"])
            label.setText("已发送 · 等待回传匹配")

    def _rebuild(self):
        if self.storage and self.is_connected and not self.record_stop_pending:
            self.storage.rebuild.set()
            self.record_active = True
            self._update_enabled()
            self._message("已请求重建记录；下个数据批次开始新文件，曲线保持连续")

    def _sync_duty_view(self):
        current_view = self.plot.getViewBox()
        self.duty_view.setGeometry(current_view.sceneBoundingRect())
        self.duty_view.linkedViewChanged(current_view, self.duty_view.XAxis)

    def _set_duty_visible(self, visible):
        self.plot.plotItem.showAxis("right", visible)
        self._sync_duty_view()

    def _set_curves(self, config):
        if hasattr(self, "curves"):
            for key, curve in self.curves.items():
                if self.curve_sources[key] == "duty":
                    self.duty_view.removeItem(curve)
                else:
                    self.plot.removeItem(curve)
            self.plot.plotItem.legend.clear()
        while self.curve_toggles.count():
            widget = self.curve_toggles.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        self.curves = {}
        self.checks = {}
        self.curve_sources = {}
        aliases = config["plot"].get("aliases", {})
        channels = {item["key"]: item for item in config["protocol"]["channels"]}
        self.plot.setLabel("left", "电流", units=channels.get("Ib_meas", {}).get("unit", ""))
        plot_fields = list(zip(config["plot"]["fields"], config["plot"]["colors"]))
        if config is not self.config and not any(aliases.get(key, key) == "duty" for key, _ in plot_fields):
            plot_fields.extend((key, color) for key, color in zip(self.config["plot"]["fields"], self.config["plot"]["colors"]) if key == "duty")
        self._set_duty_visible(False)
        for key, color in plot_fields:
            source_key = aliases.get(key, key)
            if source_key not in channels:
                continue
            name = key if key in aliases else channels[source_key]["name"]
            pen = pg.mkPen(color, width=1.4)
            is_duty = source_key == "duty"
            if is_duty:
                curve = pg.PlotDataItem([], [], pen=pen, name=name)
                self.duty_view.addItem(curve)
                self.plot.plotItem.legend.addItem(curve, name)
            else:
                curve = self.plot.plot([], [], pen=pen, name=name)
            self.curves[key] = curve
            self.curve_sources[key] = source_key
            check = QCheckBox(name)
            show_initially = key not in aliases and key not in ("Is", "Ia")
            check.setChecked(show_initially)
            curve.setVisible(show_initially)
            check.toggled.connect(lambda shown, line=curve: line.setVisible(shown))
            check.toggled.connect(self._mark_dirty)
            if is_duty:
                check.toggled.connect(self._set_duty_visible)
                self._set_duty_visible(show_initially)
            self.checks[key] = check
            self.curve_toggles.addWidget(check)
        self.curve_toggles.addStretch()
        self.dirty = True

    def _mark_dirty(self, *args):
        self.dirty = True

    def _stop_auto(self):
        self.auto_fit = False
        self.auto_button.setChecked(False)

    def _auto(self, checked):
        """同时适配时间和可见曲线幅值，持续跟随新增数据范围。"""
        self.auto_fit = checked
        if checked:
            self.follow = False
        self.dirty = True
        self._tick(force=True)

    def _manual_range(self, *args):
        self._stop_auto()
        self.follow = False
        self.dirty = True

    def _follow(self):
        self._stop_auto()
        self.plot.enableAutoRange(axis="y", enable=True)
        self.follow = True
        self.dirty = True

    def _pause(self, checked):
        self.paused = checked
        self.pause_button.setText("恢复显示" if checked else "暂停显示")
        self.dirty = True

    def _overview(self):
        self._stop_auto()
        if self.store:
            count, first, last = self.store.snapshot()
            if count:
                self.follow = False
                self.plot.setXRange(max(first, self.clear_time), max(last, self.clear_time + 0.001), padding=0.01)
                self.dirty = True

    def _apply_range(self):
        left, right = self.range_start.value(), self.range_end.value()
        if right <= left:
            QMessageBox.warning(self, "时间范围", "结束时间必须大于开始时间")
            return
        self.follow = False
        self._stop_auto()
        self.plot.setXRange(left, right, padding=0)
        self.dirty = True

    def _clear_plot(self):
        if self.store:
            self.clear_time = self.store.snapshot()[2] + 1e-9
        for curve in self.curves.values():
            curve.setData([], [])
        self.dirty = True
        self._message("已清空实时可视历史，磁盘记录保留")

    def _tick(self, force=False):
        if self.is_connected:
            timeout = self.config["timeout_seconds"]
            received_at = self.source.last_received if self.source else self.last_received
            if time.monotonic() - (received_at or self.connected_at) > timeout:
                if not self.stale:
                    self.stale = True
                    self.shutdown_button.setEnabled(False)
                    self._message("遥测超时，最后数值已过期；端口可写时仍允许手动控制")
                self._update_lamps(None)
                self.feedback_box.setTitle("设备遥测 · 已过期")
                self.connection_label.setText("遥测超时 · 最后数值已过期")
        if not self.store or (self.paused and not force) or not self.dirty:
            return
        count, first, last = self.store.snapshot()
        if not count:
            return
        if self.auto_fit:
            left = max(first, self.clear_time)
            self.plot.setXRange(left, max(last, left + 0.001), padding=0.02)
        elif self.follow and self.mode == "实时":
            width = self.window_seconds.value()
            right = max(last, self.clear_time + 0.001)
            self.plot.setXRange(max(self.clear_time, right - width, 0), max(right, width), padding=0)
        left, right = self.plot.viewRange()[0]
        try:
            data = self.store.query(max(left, self.clear_time), right, max(300, self.plot.width())) if right >= self.clear_time else {}
            for key, curve in self.curves.items():
                times, values = data.get(self.curve_sources[key], (np.empty(0), np.empty(0)))
                keep = times >= self.clear_time
                curve.setData(times[keep], values[keep], connect="finite")
            if self.auto_fit:
                visible_values = []
                for key, curve in self.curves.items():
                    if self.curve_sources[key] != "duty" and self.checks[key].isChecked() and curve.yData is not None:
                        finite = curve.yData[np.isfinite(curve.yData)]
                        if len(finite):
                            visible_values.append((float(finite.min()), float(finite.max())))
                if visible_values:
                    low = min(bounds[0] for bounds in visible_values)
                    high = max(bounds[1] for bounds in visible_values)
                    margin = max((high - low) * 0.06, max(abs(low), abs(high)) * 0.01, 0.001)
                    self.plot.setYRange(low - margin, high + margin, padding=0)
            display_mode = "Auto 自动适配" if self.auto_fit else ("跟随最新" if self.follow else "自由查看")
            self.view_status.setText(f"{self.mode}模式 · {count:,} 帧 · 时长 {last - first:.3f} 秒 · " + display_mode)
        except Exception as error:
            self._message("波形读取失败：" + str(error))
        self.dirty = False

    def _mouse_moved(self, event):
        if not self.store or not self.plot.sceneBoundingRect().contains(event[0]):
            return
        position = self.plot.getViewBox().mapSceneToView(event[0])
        if position.x() < self.clear_time:
            return
        row = self.store.nearest(position.x())
        if row is None:
            return
        self.cursor.setPos(float(row["time"]))
        text = [f"时间 {float(row['time']):.6f} s", datetime.fromtimestamp(float(row["wall"])).strftime("%H:%M:%S.%f")[:-3]]
        for key, curve in self.curves.items():
            index = self.store.keys.index(self.curve_sources[key])
            unit = "%" if self.curve_sources[key] == "duty" else ""
            text.append(f"{curve.name()} = {float(row['values'][index]):.9g}{unit}")
        self.cursor_label.setText("原始记录：" + "   |   ".join(text))

    def _open_history(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开本软件CSV", str(ROOT / "data"), "数据文件 (*.csv)")
        if not path:
            return
        if self.source:
            answer = QMessageBox.question(self, "切换历史模式", "将断开串口并结束当前记录，设备可能继续运行。是否继续？")
            if answer != QMessageBox.StandardButton.Yes:
                return
            self._disconnect(lambda: self._load_history(path))
        else:
            self._load_history(path)

    def _load_history(self, path):
        self.loader = HistoryWorker(path)
        self.progress = QProgressDialog("正在建立历史数据索引…", "取消", 0, 100, self)
        self.progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress.setMinimumDuration(0)
        self.progress.canceled.connect(self.loader.cancel.set)
        self.loader.progress.connect(self.progress.setValue)
        self.loader.loaded.connect(self._history_loaded)
        self.loader.failed.connect(lambda message: self._message("历史文件读取失败：" + message))
        self.loader.finished.connect(self._history_finished)
        self.loader.start()
        self._update_enabled()

    def _history_loaded(self, payload):
        self.store, self.active_config, path = payload
        self.mode = "历史"
        self.follow = False
        self.clear_time = 0.0
        self.pause_button.setChecked(False)
        self._set_curves(self.active_config)
        self.record_label.setText("历史文件：" + path + "（只读）")
        self.connection_label.setText("历史模式 · 串口未连接")
        self.feedback_box.setTitle("设备遥测 · 历史模式")
        for label in self.feedback_labels.values():
            label.setText("—")
        self._update_lamps(None)
        self._overview()
        self._message("历史数据已加载：" + path)

    def _history_finished(self):
        self.progress.close()
        self.loader.deleteLater()
        self.loader = None
        self._update_enabled()
        if self.closing:
            self.close()

    def _return_live(self):
        self._stop_auto()
        self.mode = "实时"
        self.store = None
        self.clear_time = 0
        self.active_config = self.config
        self._set_curves(self.config)
        self.follow = True
        self.plot.setXRange(0, self.window_seconds.value(), padding=0)
        self.record_label.setText("记录：未开始")
        self.view_status.setText("实时模式 · 请手动连接")
        self.connection_label.setText("未连接")
        self._update_enabled()

    def _restore_layout(self):
        if self.layout_settings is None:
            return
        for key, restore in (("geometry", self.restoreGeometry), ("docks", self.restoreState),
                             ("control_splitter", self.control_splitter.restoreState)):
            saved = self.layout_settings.value(f"layout/{key}")
            if isinstance(saved, QByteArray):
                restore(saved)

    def _save_layout(self):
        if self.layout_settings is None:
            return
        self.layout_settings.setValue("layout/geometry", self.saveGeometry())
        self.layout_settings.setValue("layout/docks", self.saveState())
        self.layout_settings.setValue("layout/control_splitter", self.control_splitter.saveState())
        self.layout_settings.sync()

    def closeEvent(self, event):
        if self.source and not self.closing:
            answer = QMessageBox.question(self, "退出确认", "将断开通信并结束记录，设备可能继续运行。是否退出？")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if self.source:
            self.closing = True
            self._disconnect()
            event.ignore()
        elif self.loader:
            self.closing = True
            self.loader.cancel.set()
            event.ignore()
        else:
            self._save_layout()
            event.accept()


def main():
    parser = argparse.ArgumentParser(description="串口实验上位机")
    parser.add_argument("--demo", action="store_true", help="使用模拟设备，不连接硬件")
    parser.add_argument("--self-check", metavar="PATH", help="执行离线打包检查并将结果写入指定文件")
    arguments = parser.parse_args()
    app = QApplication(sys.argv)
    app.setFont(QFont("Microsoft YaHei", 10))
    pg.setConfigOptions(antialias=False)
    try:
        config = load_config()
        settings_name = "window_layout_demo.ini" if arguments.demo else "window_layout.ini"
        layout_settings = None if arguments.self_check else QSettings(str(ROOT / "data" / settings_name), QSettings.Format.IniFormat)
        window = MainWindow(config, demo=arguments.demo, layout_settings=layout_settings)
    except Exception as error:
        QMessageBox.critical(None, "启动失败", "请检查config.json：\n" + str(error))
        return 1
    if arguments.self_check:
        # 离线检查不打开串口，也不向设备发送任何命令。
        import json
        from pathlib import Path
        from protocol import FrameParser
        decoder = FrameParser(config)
        values = [float(item["min"]) for item in config["protocol"]["channels"]]
        payload = decoder.unpack.pack(*values) + decoder.tail
        frames = decoder.feed(payload)
        app.processEvents()
        result = {"ok": len(frames) == 1, "root": str(ROOT), "channels": len(values),
                  "frame_bytes": decoder.size, "serial_ports": [port.device for port in list_ports.comports()]}
        Path(arguments.self_check).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        window.close()
        return 0 if result["ok"] else 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
