"""有界的连续字节流 JustFloat 解析器。"""

import struct
import numpy as np


class FrameParser:
    """同时检查帧长、帧尾、有限值和配置范围。"""

    def __init__(self, config):
        protocol = config["protocol"]
        self.channels = protocol["channels"]
        self.tail = bytes.fromhex(protocol["tail_hex"])
        self.unpack = struct.Struct(protocol["byte_order"] + str(len(self.channels)) + "f")
        self.size = self.unpack.size + len(self.tail)
        self.buffer = bytearray()
        self.invalid_bytes = 0
        self.received_bytes = 0
        self.valid_frames = 0
        self.rejected_frames = 0
        self.last_error = ""
        self.sample = bytearray()
        self.tail_probe = b""
        self.last_tail_position = None
        self.tail_spacings = []
        self.tail_count = 0
        self.state_index = [item["key"] for item in self.channels].index(protocol["state_field"])
        self.states = {int(key) for key in config["states"]}

    def feed(self, data):
        """提取所有有效帧，保留不完整的尾部。"""
        # 独立统计原始字节和帧尾，格式不匹配时仍能看到通信证据。
        self.sample.extend(data[:max(0, 64 - len(self.sample))])
        probe = self.tail_probe + data
        base = self.received_bytes - len(self.tail_probe)
        position = probe.find(self.tail)
        while position >= 0:
            absolute = base + position
            if self.last_tail_position is not None:
                self.tail_spacings.append(absolute - self.last_tail_position)
                self.tail_spacings = self.tail_spacings[-8:]
            self.last_tail_position = absolute
            self.tail_count += 1
            position = probe.find(self.tail, position + len(self.tail))
        self.tail_probe = probe[-(len(self.tail) - 1):]
        self.received_bytes += len(data)
        self.buffer.extend(data)
        frames = []
        while len(self.buffer) >= self.size:
            if self.buffer[self.unpack.size:self.size] != self.tail:
                position = self.buffer.find(self.tail, self.unpack.size)
                skip = max(1, position - self.unpack.size) if position >= 0 else len(self.buffer) - self.size + 1
                del self.buffer[:skip]
                self.invalid_bytes += skip
                continue
            values = self.unpack.unpack_from(self.buffer)
            reason = ""
            for value, channel in zip(values, self.channels):
                if not np.isfinite(value):
                    reason = f"{channel['key']}={value} 不是有限数值"
                    break
                if not channel["min"] - 1e-5 <= value <= channel["max"] + 1e-5:
                    reason = f"{channel['key']}={value:.9g} 超出接收范围 [{channel['min']}, {channel['max']}]"
                    break
            state = values[self.state_index]
            if not reason and (not state.is_integer() or int(state) not in self.states):
                reason = f"状态值 {state:.9g} 不在已配置状态中"
            if not reason:
                frames.append(values)
                self.valid_frames += 1
                del self.buffer[:self.size]
            else:
                self.last_error = reason
                self.rejected_frames += 1
                del self.buffer[0]
                self.invalid_bytes += 1
        return np.asarray(frames, dtype=np.float32).reshape(-1, len(self.channels))

    def diagnostics(self):
        """返回有界诊断快照，不缓存全部串口原始数据。"""
        return dict(received_bytes=self.received_bytes, valid_frames=self.valid_frames,
                    invalid_bytes=self.invalid_bytes, rejected_frames=self.rejected_frames,
                    tail_count=self.tail_count, tail_spacings=list(self.tail_spacings),
                    last_error=self.last_error, sample_hex=self.sample.hex(" "), expected_size=self.size)
