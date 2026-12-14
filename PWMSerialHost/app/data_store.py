"""磁盘原始数据和分层极值索引，避免整小时数据常驻内存。"""

import csv
import json
import threading
from datetime import datetime
from pathlib import Path
import numpy as np

from configuration import ROOT


class DataStore:
    """单写入者、多个只读查询；所有层均保存原始极值及其时间。"""

    def __init__(self, folder, channels):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.channels = channels
        self.keys = [item["key"] for item in channels]
        self.width = len(channels)
        self.dtype = np.dtype([("time", "<f8"), ("wall", "<f8"), ("values", "<f4", (self.width,))])
        self.summary_dtype = np.dtype([("tmin", "<f8", (self.width,)), ("vmin", "<f4", (self.width,)),
                                       ("tmax", "<f8", (self.width,)), ("vmax", "<f4", (self.width,))])
        self.raw_path = self.folder / "raw.bin"
        self.raw = open(self.raw_path, "wb")
        self.level_files = []
        self.pending = []
        self.level_counts = []
        self.count = 0
        self.first_time = 0.0
        self.last_time = 0.0
        self.closed = False
        self.lock = threading.Lock()

    @classmethod
    def open_existing(cls, folder, channels):
        """以只读方式恢复完整缓存，不打开任何覆盖写入句柄。"""
        store = cls.__new__(cls)
        store.folder = Path(folder)
        store.channels = channels
        store.keys = [item["key"] for item in channels]
        store.width = len(channels)
        store.dtype = np.dtype([("time", "<f8"), ("wall", "<f8"), ("values", "<f4", (store.width,))])
        store.summary_dtype = np.dtype([("tmin", "<f8", (store.width,)), ("vmin", "<f4", (store.width,)),
                                        ("tmax", "<f8", (store.width,)), ("vmax", "<f4", (store.width,))])
        store.raw_path = store.folder / "raw.bin"
        store.count = store.raw_path.stat().st_size // store.dtype.itemsize
        store.lock = threading.Lock()
        store.closed = True
        store.first_time = store.last_time = 0.0
        if store.count:
            store.first_time = float(store._read(store.raw_path, store.dtype, 0, 1)["time"][0])
            store.last_time = float(store._read(store.raw_path, store.dtype, store.count - 1, 1)["time"][0])
        return store

    def append(self, times, walls, values):
        """批量写入，原始帧及摘要完成刷新后再发布计数。"""
        if len(times) == 0:
            return
        rows = np.empty(len(times), dtype=self.dtype)
        rows["time"], rows["wall"], rows["values"] = times, walls, values
        self.raw.write(rows.tobytes())
        summary = np.empty(len(rows), dtype=self.summary_dtype)
        summary["vmin"] = summary["vmax"] = values
        summary["tmin"] = summary["tmax"] = np.asarray(times)[:, None]
        self._aggregate(0, summary)
        self.raw.flush()
        for stream in self.level_files:
            stream.flush()
        with self.lock:
            if self.count == 0:
                self.first_time = float(times[0])
            self.count += len(rows)
            self.last_time = float(times[-1])

    def _aggregate(self, level, rows):
        """每16个块合并一次，只有不足16块的余量留在内存。"""
        if level == len(self.pending):
            self.pending.append(np.empty(0, dtype=self.summary_dtype))
            self.level_files.append(open(self.folder / f"level_{level + 1}.bin", "wb"))
            self.level_counts.append(0)
        rows = np.concatenate((self.pending[level], rows))
        groups = len(rows) // 16
        self.pending[level] = rows[groups * 16:].copy()
        if groups == 0:
            return
        blocks = rows[:groups * 16].reshape(groups, 16)
        result = np.empty(groups, dtype=self.summary_dtype)
        for prefix, operation in (("min", np.argmin), ("max", np.argmax)):
            indices = operation(blocks["v" + prefix], axis=1)
            for kind in ("v", "t"):
                result[kind + prefix] = np.take_along_axis(blocks[kind + prefix], indices[:, None, :], axis=1)[:, 0, :]
        self.level_files[level].write(result.tobytes())
        self.level_counts[level] += groups
        self._aggregate(level + 1, result)

    def snapshot(self):
        with self.lock:
            return self.count, self.first_time, self.last_time

    def _read(self, path, dtype, start, count):
        if count <= 0:
            return np.empty(0, dtype=dtype)
        with open(path, "rb") as stream:
            stream.seek(start * dtype.itemsize)
            return np.fromfile(stream, dtype=dtype, count=count)

    def lower_bound(self, value, count):
        """二分读取时间索引，每次只读一个标量。"""
        lo, hi = 0, count
        with open(self.raw_path, "rb") as stream:
            while lo < hi:
                middle = (lo + hi) // 2
                stream.seek(middle * self.dtype.itemsize)
                time_value = np.fromfile(stream, dtype="<f8", count=1)[0]
                if time_value < value:
                    lo = middle + 1
                else:
                    hi = middle
        return lo

    def query(self, left, right, pixels=1500):
        """只查询视野内的分层块，边缘不足块部分读取原始点。"""
        count, _, _ = self.snapshot()
        if count == 0:
            return {}
        begin = self.lower_bound(left, count)
        end = self.lower_bound(right, count)
        if end < count:
            end += 1
        begin = max(0, begin - 1)
        block, level = 1, 0
        while (end - begin) / block > max(100, pixels) * 2:
            block *= 16
            level += 1
        if level == 0:
            rows = self._read(self.raw_path, self.dtype, begin, end - begin)
            return {key: (rows["time"], rows["values"][:, index]) for index, key in enumerate(self.keys)}
        first_block = (begin + block - 1) // block
        last_block = end // block
        edges = [self._read(self.raw_path, self.dtype, begin, min(end, first_block * block) - begin)]
        edge_start = max(begin, last_block * block, first_block * block)
        edges.append(self._read(self.raw_path, self.dtype, edge_start, end - edge_start))
        raw = np.concatenate(edges)
        summaries = self._read(self.folder / f"level_{level}.bin", self.summary_dtype,
                               first_block, max(0, last_block - first_block))
        output = {}
        for index, key in enumerate(self.keys):
            times = np.concatenate((raw["time"], summaries["tmin"][:, index], summaries["tmax"][:, index]))
            values = np.concatenate((raw["values"][:, index], summaries["vmin"][:, index], summaries["vmax"][:, index]))
            order = np.argsort(times, kind="stable")
            output[key] = (times[order], values[order])
        return output

    def nearest(self, time_value):
        count, _, _ = self.snapshot()
        if count == 0:
            return None
        index = self.lower_bound(time_value, count)
        start = max(0, min(index - 1, count - 1))
        rows = self._read(self.raw_path, self.dtype, start, min(2, count - start))
        return rows[np.argmin(np.abs(rows["time"] - time_value))]

    def close(self):
        if not self.closed:
            self.raw.close()
            for stream in self.level_files:
                stream.close()
            self.closed = True


class CsvRecorder:
    """CSV首行保存配置快照，后续为稳定列名和全部有效帧。"""

    def __init__(self, config, directory=None):
        self.config = config
        self.directory = Path(directory or ROOT / "data")
        self.stream = None
        self.path = None
        self.origin = None

    def write(self, times, walls, values):
        if len(times) == 0:
            return
        if self.stream is None:
            self.directory.mkdir(parents=True, exist_ok=True)
            stem = datetime.fromtimestamp(walls[0]).strftime("%Y%m%d_%H%M%S_%f")[:-3]
            sequence = 0
            while True:
                suffix = f"_{sequence}" if sequence else ""
                self.path = self.directory / f"{stem}{suffix}.csv"
                try:
                    self.stream = open(self.path, "x", encoding="utf-8-sig", newline="")
                    break
                except FileExistsError:
                    sequence += 1
            self.origin = float(times[0])
            metadata = {"format": "SerialHostCSV", "version": 1, "config": self.config}
            self.stream.write("# " + json.dumps(metadata, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.writer = csv.writer(self.stream)
            self.writer.writerow(["receive_time", "elapsed_seconds"] + [item["key"] for item in self.config["protocol"]["channels"]])
        self.writer.writerows([
            [datetime.fromtimestamp(float(wall)).isoformat(timespec="microseconds"), f"{float(time_value) - self.origin:.9f}"]
            + [format(float(value), ".9g") for value in row]
            for time_value, wall, row in zip(times, walls, values)
        ])
        self.stream.flush()

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None


def csv_metadata(path):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        line = stream.readline()
        if not line.startswith("# "):
            raise ValueError("仅支持本软件生成的CSV：缺少格式元数据")
        metadata = json.loads(line[2:])
        if metadata.get("format") != "SerialHostCSV" or metadata.get("version") != 1:
            raise ValueError("CSV版本或格式不支持")
        config = metadata["config"]
        keys = [item["key"] for item in config["protocol"]["channels"]]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("CSV通道定义错误")
        header = next(csv.reader(stream))
        if header != ["receive_time", "elapsed_seconds"] + keys:
            raise ValueError("CSV列名与元数据不一致")
        return config
