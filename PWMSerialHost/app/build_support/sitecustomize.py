"""仅供打包子进程使用，避免Anaconda同名ICU库干扰Qt依赖分析。"""

import ctypes
import os

if os.name == "nt":
    _build_icu = ctypes.WinDLL(os.path.join(os.environ["SystemRoot"], "System32", "icuuc.dll"))
