"""隔离本机Python环境，检查已打包程序能否独立初始化。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import uuid


def verify(folder):
    folder = Path(folder).resolve()
    project = Path(__file__).resolve().parent
    check_folder = project.parent / "union_build"
    check_folder.mkdir(exist_ok=True)
    report = check_folder / f"portable_check_{uuid.uuid4().hex}.json"
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(("PYTHON", "CONDA", "QT_")) or key == "VIRTUAL_ENV":
            env.pop(key, None)
    system_root = os.environ["SystemRoot"]
    env["PATH"] = str(Path(system_root) / "System32") + os.pathsep + system_root
    env["QT_QPA_PLATFORM"] = "offscreen"
    result = subprocess.run([str(folder / "SerialHost.exe"), "--self-check", str(report)],
                            cwd=check_folder, env=env, timeout=45, capture_output=True)
    if result.returncode != 0 or not report.exists():
        raise RuntimeError(f"独立检查失败，退出码 {result.returncode}，输出 {result.stderr!r}")
    content = json.loads(report.read_text(encoding="utf-8"))
    if not content["ok"] or Path(content["root"]).resolve() != folder:
        raise RuntimeError(f"检查结果异常：{content}")
    size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    print(json.dumps(dict(content, folder_mib=round(size / 2 ** 20, 2)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    verify(sys.argv[1])
