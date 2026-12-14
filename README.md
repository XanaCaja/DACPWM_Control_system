# DACPWM Control System

STM32F407 PWM DAC 下位机和 Windows 串口上位机。请配套使用同一版本的源码和上位机。

## 免安装使用

从 [Releases](https://github.com/XanaCaja/DACPWM_Control_system/releases) 下载 Windows x64 压缩包，完整解压到可写目录，双击 SerialHost.exe。保留同目录的 _internal 和 config.json。串口驱动需单独安装。连接后自动记录数据，请留意磁盘空间。

## 源码运行与打包

在仓库根目录使用 Windows PowerShell 和 64 位 Python 3.13。

~~~powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r PWMSerialHost\app\requirements.txt
.\PWMSerialHost\start.bat
~~~

运行 PWMSerialHost/app/build_portable.ps1 生成免安装目录。用虚拟环境的 Python 执行 PWMSerialHost/app/verify_portable.py 并传入生成的 SerialHost 文件夹路径进行自检。

- [上位机说明](PWMSerialHost/README.md)
- [Keil 工程](HAL_PWMDAC/MDK-ARM/HAL_test1.uvprojx)
- [下位机项目说明](HAL_PWMDAC/PWMDAC项目说明.md)
- [状态流转图](HAL_PWMDAC/推力器状态流转图.md)

## 通信与版本

默认 921600 baud，8N1。下行采用 ASCII 命令头、固定长度小端二进制参数和 LF 结束符。上行每帧 56 字节，含 13 个 float32 和 4 字节帧尾。具体字段见 [配置](PWMSerialHost/config.json) 和 [解析代码](PWMSerialHost/app/protocol.py)。

v1.0.0 提供上下位机源码及 Windows 上位机。历史工程说明仅供参考，未包含旧版 VOFA+ 配置和实验数据。未进行实机联调。
