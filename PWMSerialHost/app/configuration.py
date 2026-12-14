"""读取并校验离线配置。"""

import json
import math
import struct
import sys
from pathlib import Path

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
COMMAND_LAYOUTS = {0: "i", 1: "i", 2: "i", 3: "ii", 4: "ffff", 5: "i", 6: "i", 7: "i", 8: "f", 9: "i"}
COMMAND_KEYS = {3: ("high", "low"), 4: ("Kp", "Ki", "Kd", "tau_f_ms"), 5: ("duty",),
                6: ("dacx",), 8: ("Ib_ref",), 9: ("pwmFreq",)}


def _apply_dac_limits(config):
    limits = config.get("dac_limits")
    if limits is None:
        return
    low, high = limits["min"], limits["max"]
    if type(low) is not int or type(high) is not int or not 0 <= low < high <= 4095:
        raise ValueError("dac_limits：需要 0～4095 内的整数，且下限小于上限")
    dac_keys = {"high", "low", "dacx"}
    for item in config["protocol"]["channels"]:
        if item["key"] in dac_keys:
            item.update(min=0 if item["key"] == "dacx" else low, max=high)
    for group in config["parameters"]:
        for field in group["fields"]:
            if field["key"] in dac_keys:
                field.update(min=low, max=high)


def _unique_object(pairs):
    """避免重复JSON字段被解析器静默覆盖。"""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON字段重复：{key}")
        result[key] = value
    return result


def load_config(path=None):
    """尽早报告配置错误，避免带错误协议连接设备。"""
    with open(path or ROOT / "config.json", encoding="utf-8") as stream:
        config = json.load(stream, object_pairs_hook=_unique_object)
    _apply_dac_limits(config)
    ib_refresh_ms = config.setdefault("display", {}).setdefault("ib_refresh_ms", 200)
    if type(ib_refresh_ms) is not int or ib_refresh_ms <= 0:
        raise ValueError("display.ib_refresh_ms：需要正整数")
    protocol = config["protocol"]
    channels = protocol["channels"]
    keys = [item["key"] for item in channels]
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("protocol.channels：通道不能为空或重名")
    if protocol["byte_order"] not in ("<", ">"):
        raise ValueError("protocol.byte_order：只能为 < 或 >")
    if len(bytes.fromhex(protocol["tail_hex"])) != 4:
        raise ValueError("protocol.tail_hex：需要四字节帧尾")
    if protocol["state_field"] not in keys:
        raise ValueError("protocol.state_field：通道不存在")
    for item in channels:
        if not math.isfinite(item["min"]) or not math.isfinite(item["max"]) or item["min"] > item["max"]:
            raise ValueError(f"通道 {item['key']}：范围无效")
    aliases = config["plot"].get("aliases", {})
    for key in config["plot"]["fields"]:
        if aliases.get(key, key) not in keys:
            raise ValueError(f"plot.fields：{key} 不在接收通道中")
    if len(config["plot"]["colors"]) < len(config["plot"]["fields"]):
        raise ValueError("plot.colors：颜色数量不足")
    commands = []
    for name, command in (("ignition", 2), ("mode", 7), ("run", 1)):
        control = config["controls"][name]
        if control["command"] != command:
            raise ValueError(f"controls.{name}：二进制协议固定为 P{command}")
        commands.append(control["command"])
        if len(control["labels"]) != 2:
            raise ValueError(f"controls.{name}：需要两个按钮标签")
    for group in config["parameters"]:
        commands.append(group["command"])
        if not group["fields"]:
            raise ValueError(f"参数组 {group['name']} 为空")
        if tuple(field["key"] for field in group["fields"]) != COMMAND_KEYS.get(group["command"]):
            raise ValueError(f"参数组 {group['name']}：命令编号或字段顺序与二进制协议不符")
        if group.get("constraint") not in (None, "descending"):
            raise ValueError(f"参数组 {group['name']}：未知约束")
        if group.get("constraint") and len(group["fields"]) != 2:
            raise ValueError("高低约束需要两个字段")
        for field in group["fields"]:
            if field["key"] not in keys:
                raise ValueError(f"参数 {field['key']}：没有回传通道")
            if not (0 <= field["min"] <= field["default"] <= field["max"]):
                raise ValueError(f"参数 {field['key']}：默认值或范围错误")
            if not 0 <= field["decimals"] <= 9 or field["step"] <= 0:
                raise ValueError(f"参数 {field['key']}：精度或步进错误")
    if any(not isinstance(number, int) or not 1 <= number <= 99 for number in commands) or len(set(commands)) != len(commands):
        raise ValueError("命令编号需为不重复的 1～99 整数")
    shutdown = config["controls"].setdefault("shutdown", {"command": 0})
    if type(shutdown["command"]) is not int or shutdown["command"] != 0:
        raise ValueError("熄火命令编号必须为 0")
    if config["timeout_seconds"] <= 0 or config["plot"]["window_seconds"] <= 0 or config["plot"]["refresh_ms"] < 20:
        raise ValueError("超时、时间窗口或刷新周期无效")
    if set(config["states"]) != {"0", "1", "2", "3", "4"}:
        raise ValueError("第一版状态映射需包含 0～4")
    return config


def format_command(number, values):
    layout = COMMAND_LAYOUTS.get(number)
    if layout is None or len(values) != len(layout):
        raise ValueError("未知命令或参数数量错误")
    if any(not math.isfinite(value) or value < 0 for value in values):
        raise ValueError("只能发送有限非负数值")
    if any(kind == "i" and (value != int(value) or value > 0x7fffffff) for kind, value in zip(layout, values)):
        raise ValueError("整数命令需要有效的 int32 参数")
    arguments = [int(value) if kind == "i" else value for kind, value in zip(layout, values)]
    try:
        payload = struct.pack("<" + layout, *arguments)
    except (OverflowError, struct.error) as error:
        raise ValueError("参数超出二进制表示范围") from error
    return f"P{number}=".encode("ascii") + payload + b"\n"


def decode_command(frame):
    if len(frame) < 4 or frame[0] != ord("P") or frame[2] != ord("=") or frame[-1] != 0x0A:
        raise ValueError("命令帧头或帧尾错误")
    number = frame[1] - ord("0")
    layout = COMMAND_LAYOUTS.get(number)
    if layout is None or len(frame) != 4 + 4 * len(layout):
        raise ValueError("命令编号或帧长错误")
    return number, struct.unpack_from("<" + layout, frame, 3)
