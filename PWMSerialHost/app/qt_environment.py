"""初始化 Qt 运行环境，避免 Anaconda 的同名动态库冲突。"""

import ctypes
import os
from pathlib import Path


_icu_library = None


def configure_qt_environment():
    """在导入 PySide6 或 pyqtgraph 之前加载 Windows ICU 库。"""
    global _icu_library
    if os.name == "nt" and _icu_library is None:
        library_path = Path(os.environ["SystemRoot"]) / "System32" / "icuuc.dll"
        _icu_library = ctypes.WinDLL(str(library_path))


def check_environment():
    """检查界面、曲线和串口组件，结果打印到命令行。"""
    configure_qt_environment()
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

    import numpy as np
    import pyqtgraph as pg
    import serial
    from PySide6.QtCore import qVersion
    from PySide6.QtWidgets import QApplication, QMainWindow
    from serial.tools import list_ports

    app = QApplication([])
    window = QMainWindow()
    plot = pg.PlotWidget()
    plot.plot(np.arange(10), np.arange(10))
    window.setCentralWidget(plot)
    app.processEvents()
    print(f"Qt 版本：{qVersion()}")
    print("界面和曲线组件：通过")

    with serial.serial_for_url("loop://", timeout=1) as port:
        data = b"SerialHost-check"
        port.write(data)
        if port.read(len(data)) != data:
            raise RuntimeError("串口软件回环检查失败")
    print("串口软件回环：通过")
    print("可用串口：", [port.device for port in list_ports.comports()])
    window.close()


if __name__ == "__main__":
    check_environment()
