"""生成一小时模拟文件并测量索引、曲线和内存；产物保留，不自动删除。"""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import ctypes
from ctypes import wintypes
import json
import time
import uuid
import numpy as np

from qt_environment import configure_qt_environment
configure_qt_environment()

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from configuration import ROOT, load_config
from data_store import CsvRecorder, DataStore
from workers import HistoryWorker
from main import MainWindow


def process_memory():
    """返回当前与峰值工作集，单位MiB。"""
    class MemoryCounters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                                                "PagefileUsage", "PeakPagefileUsage")]
    result = MemoryCounters()
    result.cb = ctypes.sizeof(result)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(result), result.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return {"working_set_mib": round(result.WorkingSetSize / 2 ** 20, 2),
            "peak_working_set_mib": round(result.PeakWorkingSetSize / 2 ** 20, 2)}


def run():
    app = QApplication([])
    config = dict(load_config(), _source="benchmark")
    folder = ROOT / "data" / "cache" / ("performance_" + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    recorder = CsvRecorder(config, folder)
    begin = time.perf_counter()
    count = 3_600_000
    for offset in range(0, count, 30000):
        times = np.arange(offset, min(offset + 30000, count), dtype=np.float64) / 1000
        values = np.tile(np.array([1, 50, 925, 800, 100, 875, 4, 10, 5, 1.5, 1.125, 0.125, 50], dtype=np.float32), (len(times), 1))
        values[:, 0] = 1.5 + 0.3 * np.sin(times * 3)
        if offset <= 1234567 < offset + len(times):
            values[1234567 - offset, 0] = 3.2
        recorder.write(times, times + 1793000000, values)
    recorder.close()
    results = {"frames": count, "csv_path": str(recorder.path), "csv_mib": round(recorder.path.stat().st_size / 2 ** 20, 2),
               "generate_seconds": round(time.perf_counter() - begin, 3)}
    print("模拟CSV已生成", json.dumps(results, ensure_ascii=False), flush=True)
    worker = HistoryWorker(recorder.path)
    loaded, errors, heartbeat_gaps = [], [], []
    worker.loaded.connect(loaded.append)
    worker.failed.connect(errors.append)
    last = [time.perf_counter()]
    timer = QTimer()
    timer.setInterval(20)

    def pulse():
        now = time.perf_counter()
        heartbeat_gaps.append(now - last[0])
        last[0] = now

    timer.timeout.connect(pulse)
    timer.start()
    begin = time.perf_counter()
    worker.start()
    while not worker.isFinished():
        app.processEvents()
        time.sleep(0.002)
    app.processEvents()
    timer.stop()
    if errors or not loaded:
        raise RuntimeError(errors or "历史加载未完成")
    store = loaded[0][0]
    results["import_seconds"] = round(time.perf_counter() - begin, 3)
    results["import_ui_max_gap_ms"] = round(max(heartbeat_gaps, default=0) * 1000, 2)
    results.update(process_memory())
    window = MainWindow(config)
    window.show()
    window.timer.stop()
    window._history_loaded(loaded[0])
    app.processEvents()
    costs = []
    point_counts = []
    for width in (3600, 600, 60, 10, 1, 0.01):
        for position in np.linspace(0, max(0, 3599.999 - width), 10):
            begin = time.perf_counter()
            window.plot.setXRange(float(position), float(position + width), padding=0)
            window.dirty = True
            window._tick()
            app.processEvents()
            costs.append((time.perf_counter() - begin) * 1000)
            point_counts.append(len(window.curves["Ib_meas"].xData))
    results["view_update_median_ms"] = round(float(np.median(costs)), 2)
    results["view_update_p95_ms"] = round(float(np.percentile(costs, 95)), 2)
    results["view_update_max_ms"] = round(max(costs), 2)
    results["max_curve_points"] = max(point_counts)
    begin = time.perf_counter()
    row = store.nearest(1234.567)
    results["cursor_ms"] = round((time.perf_counter() - begin) * 1000, 3)
    assert abs(float(row["values"][0]) - 3.2) < 1e-5
    assert store.count == count
    full = store.query(0, 3600)["Ib_meas"]
    assert abs(float(max(full[1])) - 3.2) < 1e-5
    results["final_memory"] = process_memory()
    window._overview()
    window.dirty = True
    window._tick()
    app.processEvents()
    preview = folder / "hour_overview.png"
    window.grab().save(str(preview))
    window.close()
    print(json.dumps(results, ensure_ascii=False, indent=2), flush=True)
    print("界面预览：", preview, flush=True)


if __name__ == "__main__":
    run()
