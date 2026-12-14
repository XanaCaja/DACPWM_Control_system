"""独立于协议解析的有界原始串口数据显示窗口。"""

import threading
from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QPlainTextEdit, QApplication


class RawDataBuffer:
    """后台只追加字节，界面定时取出，不为每次串口读取排队界面事件。"""

    def __init__(self, capacity=65536):
        self.capacity = capacity
        self.data = bytearray()
        self.total = 0
        self.trimmed = 0
        self.lock = threading.Lock()

    def feed(self, data):
        with self.lock:
            self.total += len(data)
            self.data.extend(data)
            excess = max(0, len(self.data) - self.capacity)
            if excess:
                del self.data[:excess]
                self.trimmed += excess

    def take(self, maximum=8192):
        with self.lock:
            offset = self.total - len(self.data)
            chunk = bytes(self.data[:maximum])
            del self.data[:len(chunk)]
            return offset, chunk

    def snapshot(self):
        with self.lock:
            return self.total, len(self.data), self.trimmed

    def clear(self):
        with self.lock:
            self.data.clear()
            self.trimmed = 0


class RawMonitor(QWidget):
    """按原始字节流显示十六进制；暂停或隐藏不影响串口接收。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.buffer = RawDataBuffer()
        self.demo = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 3, 5, 3)
        toolbar = QHBoxLayout()
        self.status = QLabel("尚未连接 · HEX显示，行首为接收字节偏移")
        toolbar.addWidget(self.status, 1)
        self.pause = QPushButton("暂停原始显示")
        self.pause.setCheckable(True)
        self.pause.toggled.connect(self._pause_changed)
        clear = QPushButton("清空")
        clear.clicked.connect(self.clear)
        copy = QPushButton("复制")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.text.toPlainText()))
        for button in (self.pause, clear, copy):
            toolbar.addWidget(button)
        layout.addLayout(toolbar)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(QFont("Consolas", 9))
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setMaximumBlockCount(400)
        self.text.setPlaceholderText("等待原始串口字节；即使协议解析失败，也会在这里显示。")
        layout.addWidget(self.text)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def set_buffer(self, buffer, demo=False):
        self.buffer = buffer
        self.demo = demo
        self.text.clear()
        self.pause.setChecked(False)
        self.refresh()

    def _pause_changed(self, checked):
        self.pause.setText("恢复原始显示" if checked else "暂停原始显示")

    def clear(self):
        self.buffer.clear()
        self.text.clear()
        self.refresh()

    def refresh(self):
        if not self.isVisible():
            return
        if not self.pause.isChecked():
            offset, chunk = self.buffer.take()
            if chunk:
                scroll = self.text.verticalScrollBar()
                follow_bottom = scroll.value() >= scroll.maximum() - 2
                old_value = scroll.value()
                lines = [f"{offset + index:08X}  {chunk[index:index + 16].hex(' ').upper()}"
                         for index in range(0, len(chunk), 16)]
                self.text.appendPlainText("\n".join(lines))
                scroll.setValue(scroll.maximum() if follow_bottom else old_value)
        total, pending, trimmed = self.buffer.snapshot()
        source = "模拟字节" if self.demo else "原始接收"
        self.status.setText(f"{source} {total:,} 字节 · 待显示 {pending:,} · 显示缓存截断 {trimmed:,} · HEX / 偏移")
