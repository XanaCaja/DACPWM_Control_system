# PWMDAC 嵌入式项目说明

> 文档用途：项目接手、首次构建、硬件联调与后续重构的统一入口。  
> 梳理日期：2026-10-19  
> 梳理对象：`C:\Users\Administrator\Desktop\HAL_PWMDAC`  
> 旁支参考：`C:\Users\Administrator\Desktop\HAL_PWMDAC_testFreq`  
> 说明：本文以实际源码、STM32CubeMX 配置、Keil 工程和最近一次构建记录为依据；`Requires.md` 仅作为历史设计意图参考。

---

## 1. 一页结论

这是一个基于 **STM32F407ZGT6** 的 PWM-DAC 控制项目。系统使用 DAC 输出高、低两个电平码，通过定时器触发和 DMA 循环搬运形成 100 点分辨率的低频 PWM 波形；ADC 在相邻 DAC 更新之间通过 PA5 采集 `Ib`，DMA 每累计 100 点执行一次控制计算。系统支持：

- 上电后的固定点火流程；
- Ready 状态下的直流 DAC 输出；
- 开环 PWM-DAC 输出；
- 基于 ADC 平均值的 PID 闭环占空比调节（默认关闭微分）；
- USART1 + DMA 与 VOFA+ 上位机通信；
- 10～1000 Hz 可变 PWM 频率，固定 100 点/周期。

当前主工程最近一次 Keil 重构建记录为 **0 Error、7 Warning**，已生成 AXF 和 HEX，但没有自动化测试、版本历史和可追溯发布标签。接手时最优先确认的是：

1. **PF9 点火时序和有效电平**：当前代码在点火完成后没有拉低 PF9，且注释中的 100 ms 与实际 10 ms 不一致。
2. **不要把 `Requires.md` 当成现状**：其中的数据结构、P3/P4 定义和若干函数名称与当前代码不一致。
3. **工程没有有效 Git 仓库**：两个项目中的 `.git` 都是空目录，无法追踪变更来源。
4. **所有业务逻辑都在中断上下文运行**：1 ms 状态机、命令解析和遥测发送位于 SysTick；ADC、UART、DMA 中断优先级配置也需要重新审视。
5. **串口接收使用独立环形缓冲**：支持跨 DMA 接收片段拼帧，每 1 ms 最多处理一条；溢出时丢弃待解析数据。

---

## 2. 项目边界与“主线”判断

桌面上存在两个高度相似的目录：

| 目录 | 定位判断 | 主要特征 |
|---|---|---|
| `HAL_PWMDAC` | 建议作为当前主线 | 包含开环、闭环 PI、VOFA+ 配置、需求草稿和最新构建产物 |
| `HAL_PWMDAC_testFreq` | 频率测试/裁剪实验副本 | 删除了闭环 PI、P7/P8 命令，遥测增加状态量，保留相同的 PWM-DAC 底层 |

主目录更完整、源码时间更新，也包含 2026-08-02 的最新 Keil 构建产物，因此本文以它为准。`HAL_PWMDAC_testFreq` 不是可合并的 Git 分支，只是文件级副本；不要在两个目录中同时开发。

建议接手后的第一项管理动作是：把 `HAL_PWMDAC` 导入一个真正的 Git 仓库，将 `HAL_PWMDAC_testFreq` 作为一次对照快照保留或单独归档，然后只维护一个主线。

---

## 3. 技术栈与硬件基线

### 3.1 MCU 与时钟

| 项目 | 当前配置 |
|---|---|
| MCU | STM32F407ZGT6，Cortex-M4F，LQFP144 |
| Flash | 1 MiB |
| SRAM | 128 KiB 主 SRAM + 64 KiB CCM（Keil 工程已声明 IRAM2） |
| 外部晶振 | HSE 8 MHz |
| SYSCLK / HCLK | 168 MHz |
| APB1 | 42 MHz，APB1 定时器时钟 84 MHz |
| APB2 | 84 MHz，APB2 定时器时钟 168 MHz |
| HAL 固件包 | STM32Cube FW_F4 V1.28.3 |
| CMSIS Pack | ARM::CMSIS 5.9.0 |
| 设备包 | Keil::STM32F4xx_DFP 3.1.1 |

### 3.2 工具链

| 项目 | 当前配置 |
|---|---|
| IDE | Keil µVision 5.39 |
| 编译器 | Arm Compiler 5.06 update 7 build 960 |
| 工程文件 | `MDK-ARM/HAL_test1.uvprojx` |
| CubeMX 文件 | `HAL_test1.ioc` |
| 调试器配置 | ST-LINK |
| 输出 | `MDK-ARM/HAL_test1/HAL_test1.axf`、`.hex`、`.map` |
| C 语言模式 | C99 |
| 全局优化 | Keil 配置值 `Optim=2` |

CubeMX 文件中同时存在 `CompilerLinker=GCC` 和 `TargetToolchain=MDK-ARM V5`，而实际工程明确使用 Arm Compiler 5。后续重新生成代码前，应先在 CubeMX 中统一工具链设置，避免生成结果漂移。

---

## 4. 目录结构

```text
HAL_PWMDAC/
├─ App/                         手写应用层
│  ├─ task.c/.h                 系统状态机、点火、运行切换、控制入口
│  ├─ pwm_dac.c/.h              DAC/ADC/TIM/DMA 数据通路与缓冲区
│  ├─ comm.c/.h                 UART 命令解析与 VOFA+ 遥测
│  ├─ pi_controller.c/.h        PI 控制器
│  └─ appmath.c/.h              数值限幅工具
├─ Src/                         CubeMX 生成的外设初始化与中断入口
│  ├─ main.c                    时钟、外设初始化、BSP_init；主循环为空
│  ├─ adc.c / dac.c / tim.c     ADC、DAC、TIM2、TIM8 配置
│  ├─ dma.c / usart.c / gpio.c  DMA、串口和 PF9 配置
│  ├─ stm32f4xx_it.c            SysTick、DMA、USART 中断处理
│  ├─ stm32f4xx_hal_msp.c       HAL MSP 初始化
│  ├─ system_stm32f4xx.c        CMSIS 系统文件
│  └─ timer.c                   仅含一个 include，未加入 Keil 工程，可视为残留文件
├─ Inc/                         CubeMX 生成的头文件
├─ Drivers/                     STM32 HAL、CMSIS 头文件与库
├─ MDK-ARM/
│  ├─ HAL_test1.uvprojx         Keil 主工程
│  ├─ startup_stm32f407xx.s     启动文件
│  ├─ DebugConfig/              芯片调试配置
│  └─ HAL_test1/                构建中间文件和最终固件
├─ HAL_test1.ioc                STM32CubeMX 外设配置源
├─ Requires.md                  历史需求/重构草稿，部分内容已过时
├─ PWMDAC.tab.json              VOFA+ DashBoard 页面
└─ vofa+.cmds.json              VOFA+ 命令组
```

目录体积较大的主要原因不是业务代码，而是 `Drivers/CMSIS/Lib/ARM` 下约 13 MiB/个的 CMSIS DSP 预编译库，以及 `MDK-ARM/HAL_test1` 中大量约 1 MiB/个的调试目标文件。业务源码 `App` 只有约 27 KiB。

### 4.1 哪些文件是“源”，哪些是“产物”

- 应长期维护：`App/`、`Inc/`、`Src/`、`HAL_test1.ioc`、`MDK-ARM/HAL_test1.uvprojx`、VOFA+ 配置和说明文档。
- 通常不应提交：`MDK-ARM/HAL_test1/` 下的 `.o`、`.d`、`.crf`、`.axf`、`.hex`、`.map`、`.htm` 等构建产物。
- CubeMX 再生成时重点保护：`App/` 不受 CubeMX 管理；`Src/`、`Inc/` 中只有 `USER CODE BEGIN/END` 区域可安全保留。
- `Src/timer.c` 未被 Keil 工程引用，可以在建立版本基线后单独确认是否删除；本次未改动原项目。

---

## 5. 软件架构

```mermaid
flowchart TD
    HOST[VOFA+ 上位机] -->|USART1 RX DMA<br/>Pn= + 二进制载荷 + LF| COMM[comm.c 命令解析]
    COMM --> SYS[sys0<br/>系统状态/命令/PI]
    SYSTICK[SysTick 1 ms] --> TASK[Medium_Frequency_Task]
    TASK --> COMM
    TASK --> FSM[IDLE/IGNITING/READY/RUN 状态机]
    FSM --> PWD[pwm_dac.c]
    SYS --> PWD
    T8[TIM8 更新事件] -->|TRGO| DAC[DAC1 PA4]
    T8 -->|ITR1 复位| T2[TIM2 中点延时]
    T2 -->|TRGO OC1| ADC[ADC1 PA5 Ib]
    PWD -->|DMA1 Stream5| DAC
    ADC -->|DMA2 Stream0<br/>100 点采样半区回调| CTRL[PWMControl_Loop]
    CTRL -->|开环参数或 PI 占空比| PWD
    TASK -->|13 个 float32 + JustFloat 帧尾| HOST
```

应用层目前有两个主要全局状态对象：

- `sys0`：系统状态、控制模式、点火计数、UART 接收和命令、PI 控制器；
- `pwmdac0`：DAC 模式、PWM 请求参数、直流 DAC 码、ADC 码和测量值。

但历史设计稿中“应用层只保留两个全局实例”的目标尚未完全实现：`comm.c` 仍有独立全局 `uart_debug_buff`，ADC/DAC 双缓冲区则是 `pwm_dac.c` 内的静态全局数组。

---

## 6. 启动与运行主链路

### 6.1 上电初始化

`main()` 的实际顺序：

1. `HAL_Init()`；
2. 配置 168 MHz 系统时钟；
3. 初始化 GPIO、DMA、ADC1、DAC、USART1/2/3、TIM8、TIM2；
4. 调用 `BSP_init()`；
5. 进入空的 `while (1)`。

`BSP_init()` 完成：

- 状态设为 `SYSTEM_STATE_IDLE`；
- PF9 拉低；
- `pwm_dac_init()` 将 DAC1 设为软件直出并输出 `DAC_MIN=425`；
- 启动 ADC DMA、TIM2 和 TIM8；
- 将默认 PWM 参数复制到 UART 命令结构；
- 计算 PI 采样周期 `Ts=1/PWM频率`；
- 启动 USART1 Receive-to-Idle DMA；
- 设置 `initialized=1`。

主循环不执行任何任务。状态机、命令处理和遥测完全依赖 SysTick 中断；采样和控制依赖 ADC DMA 回调。

### 6.2 SysTick 1 ms 任务

`SysTick_Handler()` 在 `HAL_IncTick()` 后直接调用 `Medium_Frequency_Task()`。该任务每 1 ms 执行：

1. 若尚未初始化则返回；
2. 解析一条待处理串口命令；
3. 根据状态机处理点火、参数更新、启动或停止；
4. 串口发送空闲时，组装并发起一次 56 字节 UART DMA 遥测发送；忙时跳过本次遥测。

这意味着每秒最多发起 1000 次遥测 DMA，理论数据量为 56 kB/s；USART1 为 921600 bit/s，带宽上可容纳，但发送返回值未处理。

---

## 7. 系统状态机

```mermaid
stateDiagram-v2
    [*] --> IDLE: 上电/BSP_init
    IDLE --> IGNITING: P2=1
    IGNITING --> READY: 110 个 1 ms tick 后
    READY --> IDLE: P0=1，禁用微波源且 DAC 归零
    READY --> RUN_OPEN: P1=1 且模式=0
    READY --> RUN_CLOSED: P1=1 且模式!=0
    RUN_OPEN --> READY: P1=0
    RUN_CLOSED --> READY: P1=0
```

| 状态 | 允许/执行的行为 |
|---|---|
| `IDLE` | 等待点火请求；PF9 为低，上电时 DAC 直出 425，熄火返回时 DAC 为 0 |
| `IGNITING` | 执行固定计时点火流程，忽略运行启动 |
| `READY` | 允许直流 DAC、PWM 参数、PWM 频率更新；允许进入 Run |
| `RUN_OPEN` | 上位机可实时改高、低电平码和占空比；ADC 仍持续采集 |
| `RUN_CLOSED` | 从 50% 占空比启动，首个周期平均电流用于预置 PID，之后更新占空比；运行中拒绝修改 PID 增益、高低电平和占空比 |

收到熄火请求后，先拉低 PF9 禁用微波源，再把 DAC 写为 0，不受正常 DAC 参数下限限制。写入成功后回到 `IDLE`；若写入失败，保持 PF9 为低，下一次 1 ms 任务重试，期间不允许启动 PWM。运行中需先停止 PWM 并回到 `READY`，再发送熄火命令。

### 7.1 当前点火代码的精确行为

当前实现不是简单的“PF9 拉高 10 ms”：

1. 进入点火时，PF9 拉高；
2. DAC 切到 `DAC_IGNITION=1000`；
3. PF9 立即拉低；
4. 计数 100 ms 后，PF9 再次拉高；
5. 再过 10 ms，DAC 改为 `DAC_READY=875` 并进入 `READY`；
6. 代码没有在第 5 步拉低 PF9。

注释写的是“点火维持 100 ms”，但宏 `IGNITION_PULSE_TICKS=10` 且任务周期为 1 ms，实际计时为 10 ms。该处必须结合原理图和示波器确认，不能仅按注释理解。

---

## 8. PWM-DAC 与 ADC 时序

### 8.1 PWM 生成方式

- 一个 PWM 周期固定为 **100 个 DAC 样点**；
- 占空比 0～100 直接等于前 N 个高电平样点数；
- 高、低电平码均被限制在 400～1250；
- DAC DMA 缓冲区为 `2 × 100` 个 `uint16_t`，循环模式；
- ADC DMA 缓冲区为 `2 × 100` 个 `uint16_t`，每半区 100 个 `Ib` 样点。

因此：

```text
DAC 样点频率 = PWM 频率 × 100
控制回调频率 = PWM 频率
占空比分辨率 = 1%
```

代码支持的 PWM 频率为 10～1000 Hz，对应 DAC/ADC 样点频率为 1 kHz～100 kHz。源码中多处“1 kHz PWM”注释是旧注释，并非当前固定频率。

### 8.2 定时器链路

| 外设 | 作用 | 关键配置 |
|---|---|---|
| TIM8 | 产生 DAC 样点节拍 | APB2 定时器 168 MHz，预分频 3，计数频率 56 MHz；Update 作为 TRGO |
| TIM2 | 产生 ADC 中点采样时刻 | 计数频率 1 MHz；由 TIM8 触发复位；OC1 作为 TRGO |
| DAC1 | PA4 输出 | TIM8 TRGO 触发，DMA 循环输出 |
| ADC1 | PA5/通道 5（Ib） | TIM2 TRGO 上升沿触发单路采样，12 位，56 周期采样时间 |

运行时重算：

```text
TIM8_ARR + 1 ≈ 56,000,000 / (PWM频率 × 100)
TIM2_CCR1   ≈ 1,000,000 / (2 × PWM频率 × 100)
```

PWM 运行时，TIM2 在相邻 DAC 更新点的中点附近触发一次 ADC 采样。

### 8.3 进入 Run 的同步过程

`dac_start_pwm()` 的实际步骤：

1. 限制高、低电平码与占空比；
2. 停 TIM8 OC、停 ADC DMA、关闭并中止 DAC DMA；
3. 按请求频率更新 TIM8 ARR 和 TIM2 CCR1；
4. 预填充两个 DAC 半区；
5. 先把最后一个有效样点写入 DAC；
6. 把 DAC 触发源切换为 TIM8 TRGO；
7. 清 TIM8/TIM2 计数和标志；
8. 启动 ADC DMA 和 DAC DMA；
9. 禁止 DAC DMA 的半满/全满中断；
10. 生成一次 TIM8 更新事件，再启动 TIM8；
11. 模式切到 `PWM_DAC_MODE_DMA`。

ADC DMA 每完成 100 点触发 `PWMControl_Loop(0/1)`：先计算当前半区的平均 `Ib`，再在闭环模式下处理反馈并运行 PID，最后重填对应的 DAC 半区。

### 8.4 退出 Run

`dac_stop_pwm()` 中止 DAC DMA、把 DAC 改回无触发直流模式并输出 `pwmdac0.dacx`。TIM8 和 ADC DMA 保持运行，符合历史需求中“Ready 状态持续采样”的设计意图。

---

## 9. 控制算法与测量定义

### 9.1 ADC 测量

每个控制周期对 PA5 的 100 个 ADC 码求整数平均：

```text
Ib_meas [mA] = 平均 ADC 码 / 4095 × 3.3 / (1 V/mA)
```

PA5 按 **1 V 对应 1 mA** 换算，`Ib_meas` 不再由两路相减得到。仍未在固件中实现：

- 零点偏置；
- ADC 参考电压实测校准；
- 滤波、异常值剔除或过流保护。

闭环设定值 `Ib_ref` 同样使用 mA。

### 9.2 PID 控制器

默认参数：

| 参数 | 默认值 |
|---|---:|
| `Kp` | 0.1 |
| `Ki` | 0.01 |
| `Kd` | 0（关闭微分） |
| 输出下限 | 0.0 |
| 输出上限 | 1.0 |
| `Ts` | `1 / PWM频率` |

闭环只在 PWM 为 500 Hz 或 1000 Hz 时，对周期平均电流做 50 Hz 二阶 IIR 陷波，再将结果供 PID 使用。两档分别使用各自的系数，设计 −3 dB 带宽为 5 Hz。首次闭环反馈用于初始化陷波和预置 PID，启动占空比仍为 50%。其他频率直接使用周期平均电流，开环不变；`Ib_meas` 和 `Ib_raw` 的遥测不经过陷波，帧格式不变。

微分只对 PID 的测量反馈做后向欧拉一阶滤波，时间常数默认 50 ms，可用 `P4` 在空闲或就绪时设置 1～1000 ms。滤波后的测量斜率在输出端乘以 `-Kd`，所以 `Kd=0` 时微分贡献为零。启动后的首个周期平均电流用来初始化上一拍反馈，微分状态从零开始。`Ts` 为 PWM 周期，不是遥测周期。PID 输出限幅后乘以 100 并四舍五入为占空比，继续使用原来的条件积分抗饱和。

注意：结构体中的 `Kaw` 当前未使用；头文件声明了 `PI_TrackOutput()`，但源码没有实现，当前因为无人调用所以仍能链接成功。

---

## 10. 外设、引脚和 DMA 映射

| 功能 | 外设/引脚 | DMA/中断 | 备注 |
|---|---|---|---|
| DAC 输出 | DAC1 / PA4 | DMA1 Stream5 Channel7，循环，半字 | 输出 PWM-DAC 或直流码 |
| ADC 反馈 | ADC1_IN5 / PA5（Ib） | DMA2 Stream0 Channel0，循环，半字 | TIM2 TRGO 触发 |
| 点火控制 | GPIOF / PF9 | 无 | 推挽输出，低速 |
| 上位机串口 | USART1 TX/RX / PA9、PA10 | TX：DMA2 S7 C4；RX：DMA2 S2 C4；USART1 IDLE IRQ | 921600，8N1 |
| 预留串口 2 | USART2 TX / PA2（PA3 也配置复用） | 无 DMA | 9600，仅 TX 模式，应用层未使用 |
| 预留串口 3 | USART3 TX / PB10（PB11 也配置复用） | 无 DMA | 9600，仅 TX 模式，应用层未使用 |
| 调试接口 | PA13、PA14 | SWD | SWDIO/SWCLK |

DMA1 Stream5、DMA2 Stream0/2/7 和 USART1 的 NVIC 抢占优先级均配置为 0。SysTick 通常由 HAL 设置为较低优先级，因此 ADC/UART/DMA 可能打断 1 ms 状态任务；需要用实际 Keil/NVIC 配置核对最终优先级。

---

## 11. 串口协议

### 11.1 物理层

- 端口：USART1；
- 波特率：921600；
- 格式：8 数据位、无校验、1 停止位；
- 接收：Receive-to-Idle DMA；
- 命令格式：ASCII `Pn=` + 固定长度小端二进制载荷 + `0x0A`；
- `P3` 为两个 `int32`，`P4` 为四个 `float32`，`P8` 为一个 `float32`，其余为一个 `int32`；
- 没有校验和、序号、确认帧和错误响应。

### 11.2 下行命令（以当前代码为准）

| 命令 | 含义 | 接受状态 | 处理方式 |
|---|---|---|---|
| `P0=1` | 请求熄火 | READY | PF9 拉低，DAC 归零后回到 IDLE |
| `P1=1` | 启动 Run | READY | 进入开环或闭环 Run |
| `P1=0` | 停止 Run | RUN_OPEN / RUN_CLOSED | 回到 READY |
| `P2=1` | 请求点火 | 实际仅 IDLE 会执行 | 进入 IGNITING |
| `P3=high,low` | PWM 高、低电平码 | READY / RUN_OPEN | 两个整数均为 400～1250 且 `high > low`，校验通过后一起更新 |
| `P4=Kp,Ki,Kd,tau_f_ms` | 电流 PID 增益和微分滤波时间常数 | IDLE / READY | 增益为 0～1000；时间常数为 1～1000 ms，全部校验通过后一起更新 |
| `P5=x` | 占空比 % | READY / RUN_OPEN | 超出 0～100 则拒绝 |
| `P6=x` | Ready 直流 DAC 码 | READY | 超出 400～1250 则拒绝 |
| `P7=0` | 选择开环 | IDLE / READY | 设置控制模式 |
| `P7=1` | 选择闭环 | IDLE / READY | 设置控制模式 |
| `P8=x` | 目标 Ib | 任意状态 | 写入 `Ib_ref`，范围 0～3.3 mA |
| `P9=x` | PWM 频率 Hz | IDLE / READY | 超出 10～1000 则拒绝；在 READY 应用 |

表中命令为参数含义示意，不是线上文本。数据无逗号、无填充，按命令编号确定长度，只在固定位置检查末尾的 LF。`P3` 整帧 12 字节，`P4` 20 字节，其余 8 字节。

旧 ASCII 文本下发不兼容；VOFA+ 如需下发须配置为对应的十六进制字节。

### 11.3 上行遥测

每个 1 ms 任务在串口发送空闲时发送 56 字节。字段顺序与 PWMSerialHost 一致，采用 13 个小端 `float32` 和 VOFA+ JustFloat 帧尾：

| float 序号 | 内容 |
|---:|---|
| 0 | `Ib_meas`，PA5 采样的平均电流，单位 mA |
| 1 | `duty`，PWM 占空比 % |
| 2 | `high`，PWM 高电平码 |
| 3 | `low`，PWM 低电平码 |
| 4 | `pwmFreq`，请求的 PWM 频率 Hz |
| 5 | `dacx`，最近的直流/停止保持码，熄火后为 0，不是瞬时 PWM 样点 |
| 6 | `state`，设备状态编码 0～4 |
| 7 | `Kp`，电流 PI 比例增益 |
| 8 | `Ki`，电流 PI 积分增益 |
| 9 | `Ib_ref`，目标 Ib，单位 mA |
| 10 | `Ib_raw`，发送前从 ADC DMA 循环缓冲读取的最近一个样点，单位 mA，不参与闭环 |
| 11 | `Kd`，电流 PID 微分增益 |
| 12 | `tau_f_ms`，微分滤波时间常数，单位 ms |
| 帧尾 | 4 字节 `00 00 80 7F` |

### 11.4 VOFA+ 配置现状

- `vofa+.cmds.json` 只定义 P1～P8，没有 P9 频率命令；
- `PWMDAC.tab.json` 有 Run、Fire、Mode 按钮和若干滑块；
- 高/低/DAC 滑块范围为 500～1600，而固件上限为 1150，1150 以上会被静默钳位；
- 页面内未提供与 P9 对应的频率控件；
- `PWMDAC.tab.json` 保存了原机器上的绝对路径 `D:/上位机/PWMDAC.tab.json`，迁移时不应依赖这个路径。

---

## 12. 关键常量与默认值

| 常量/参数 | 当前值 | 含义 |
|---|---:|---|
| `PWM_FREQUENCY_HZ` | 10 Hz | 默认 PWM 频率 |
| `PWM_MINFREQ` | 10 Hz | 最小频率 |
| `PWM_MAXFREQ` | 1000 Hz | 最大频率 |
| `PWM_PERIOD_SAMPLES` | 100 | 每周期样点数/占空比分辨率 |
| 默认高电平码 | 925 | 启动默认值 |
| 默认低电平码 | 800 | 启动默认值 |
| 默认占空比 | 50% | 启动默认值 |
| `DAC_MIN` | 425 | 注释标为约 0.8 W，尚无校准依据 |
| `DAC_MAX` | 1150 | 注释标为约 7 W，尚无校准依据 |
| `DAC_IGNITION` | 1000 | 点火阶段 DAC 码 |
| `DAC_READY` | 875 | 点火后/Ready 保持码 |
| `IGNITION_WAIT_TICKS` | 100 | 100 ms 等待 |
| `IGNITION_PULSE_TICKS` | 10 | 10 ms 计数；注释存在冲突 |
| UART RX 缓冲区 | 256 B | 实际 DMA 接收长度 255 B |

功率注释没有对应的标定表、转换公式或硬件版本信息。换板、换电源或修改模拟前端后，不应继续把 425/1150 直接视为固定功率边界。

---

## 13. 模块职责和主要接口

### `App/task.c`

- `BSP_init()`：应用层初始化；
- `Medium_Frequency_Task()`：1 ms 状态机和通信调度；
- `Task_StartIgnition()` / `Task_ProcessIgnition()`：点火流程；
- `Task_EnterRun()` / `Task_ExitRun()`：运行态切换；
- `IbControl_step()`：PI 计算；
- `PWMControl_Loop()`：ADC 半区完成后的控制入口；
- UART Idle 和 ADC DMA 完成回调也定义在本文件中。

### `App/pwm_dac.c`

- `pwm_dac_init()`：初始直流输出、启动采样链；
- `PWM_DAC_SetFrequency()`：同步更新 TIM8 与 TIM2；
- `PWM_FillDacHalf()`：填充 100 点 PWM 半区；
- `ProcessADCBuffer()`：100 点平均与电压换算；
- `dac_start_constant()` / `dac_set_constant()`：直流模式；
- `dac_start_pwm()` / `dac_stop_pwm()`：DMA PWM 模式进入/退出。

### `App/comm.c`

- `Motor_UART_Rx_Data_Decoding()`：解析 P0～P9；
- `Motor_Load_UART_Tx_Buff()`：构造 JustFloat 遥测帧；
- `my_strtof()`：轻量浮点解析；
- `split_string()`：查找 `=`。

### `App/pi_controller.c`

- `PI_Reset()`：清动态状态；
- `PI_Update()`：离散 PI 和条件积分抗饱和；
- `PI_Preload()`：用闭环启动后的首个周期平均电流预置积分，使 PI 输出与 50% 的启动占空比对齐。

### `App/appmath.c`

- 浮点和 `uint16_t` 限幅。

---

## 14. 构建、下载与上位机联调

### 14.1 Keil 构建

1. 用 Keil µVision 5.39 或兼容版本打开 `MDK-ARM/HAL_test1.uvprojx`；
2. 确认已安装 STM32F4xx DFP 3.1.1、CMSIS 5.9.0 和 Arm Compiler 5；
3. 选择目标 `HAL_test1`；
4. 执行 Rebuild；
5. 检查 `MDK-ARM/HAL_test1/HAL_test1.hex`；
6. 通过 ST-LINK 下载，并确认目标芯片为 STM32F407ZGTx。

最近一次可见重构建发生在 2026-08-02 22:33，结果：

```text
Code     15892 B
RO-data    456 B
RW-data    408 B
ZI-data   2664 B
Errors       0
Warnings     7
```

估算 Flash 占用约 16.8 KiB（约 1.6%），静态 RAM 占用约 3.0 KiB；资源不是当前瓶颈。7 个警告均与把 `volatile` 成员地址传给非 `volatile` 参数有关。

本次梳理没有在原工程目录重新生成构建产物；以上结论来自与当前源码时间相匹配的最近一次 Keil 构建记录。

### 14.2 VOFA+ 联调

1. 导入 `vofa+.cmds.json` 和 `PWMDAC.tab.json`；
2. 串口设为 921600、8N1；
3. 上行协议选择 JustFloat，按 11.3 节顺序配置 13 个通道；
4. 上电后先验证 DAC 初值和 PF9；
5. 发送 `P2=1` 点火；
6. 进入 READY 后设置 P3/P4/P5/P7/P8/P9；
7. 发送 `P1=1` 运行，`P1=0` 停止。

未确认硬件安全边界前，不要直接使用页面中 1600 的上限；固件虽然会限幅到 1150，但应先用示波器和受控负载验证。

---

## 15. 当前已知问题与接手风险

### P0：上电/硬件安全前必须确认

1. **点火 GPIO 可能保持有效**  
   `Task_ProcessIgnition()` 在点火结束时没有把 PF9 拉低。若 PF9 高电平表示持续点火，这可能造成硬件风险。

2. **点火时序注释与实现冲突**  
   注释称保持 100 ms，实际宏为 10 ms；开始点火时还存在一次“拉高后立即拉低”的极短脉冲。

3. **没有软件故障保护链**  
   未见过流、ADC 越界、DMA 错误、通信超时、看门狗或安全关断状态；`Error_Handler()` 也是空函数，HAL 初始化失败后可能继续执行。

4. **功率与 DAC 码的关系未经代码化标定**  
   425/1150 只有注释中的功率含义，没有硬件版本、测试条件和换算依据。

### P1：影响稳定性或可维护性

1. **UART RX 环形缓冲上限**  
   DMA 回调按 `Size` 写入环形缓冲，支持拆分和连续帧；缓冲满时丢弃积压数据，不做补发。

2. **无下行校验和**  
   按帧头、固定长度和帧尾识别命令，再校验状态及参数范围；链路损坏后可能重新同步，但不能保证检测所有误码。

3. **业务逻辑放在 SysTick ISR**  
   命令解析、状态机、HAL 配置切换和 UART DMA 发起都在中断中执行。中断嵌套和执行时间抖动会直接影响系统节拍。

4. **中断优先级全部为 0**  
   多个 DMA 和 USART1 同优先级，且可能高于 SysTick。需要明确实时性优先级，而不是全部使用默认最高优先级。

5. **遥测发送返回值被忽略**  
   `HAL_UART_Transmit_DMA()` 每 1 ms 调用一次，没有检查 `HAL_BUSY`/`HAL_ERROR`，也没有发送完成状态。

6. **状态和通信结构被整体声明为 `volatile`**  
   造成 7 个编译警告，并掩盖“哪些字段真正跨中断共享”的边界。应缩小 `volatile` 范围并设计明确的同步方式。

7. **运行启动失败会每 1 ms 重试**  
   `dac_start_pwm()` 失败后状态回到 READY，但 `run_request` 保持 1，导致下一 tick 再次尝试。

### P2：规范漂移与技术债

1. `Requires.md` 中 P3/P4 与代码相反，且缺少当前 P8/P9 的完整说明；
2. `Requires.md` 设想 `requested/active` 双参数和仅两个应用全局对象，当前未完全实现；
3. `PI_TrackOutput()` 和 `Motor_UART_Command_Process()` 只有声明、没有定义；
4. `Kaw` 字段未使用；
5. `pwm_dac.c` 手工 `extern` 声明 `PWMControl_Loop()`，模块边界存在循环依赖；
6. `Src/timer.c` 是未引用残留；
7. USART2/USART3 已初始化但应用层未使用；
8. 源码有乱码注释和缩进不一致；
9. VOFA+ 页面参数范围与固件限幅不一致，且缺少 P9；
10. `.git` 是空目录，没有提交历史、远端、分支、标签或 `.gitignore`；
11. 没有单元测试、台架测试脚本、CI、硬件版本说明、原理图链接或发布记录。

---

## 16. `HAL_PWMDAC_testFreq` 与主项目差异

试验副本不是“更高频版本”的完整替代品。相对主项目，它主要做了这些裁剪：

- 删除 `SysControlMode_t` 和 `SYSTEM_STATE_RUN_CLOSED`；
- 删除 PI 实例、参数初始化、预装载和闭环计算；
- 删除 P7（参考值）和 P8（模式）处理；
- Run 永远进入开环；
- 遥测字段改为 `Ib_meas、duty、high、low、pwmFreq、dacx、state`；
- `pwm_dac.c` 与主项目相同，频率设置底层并无实质差异；
- `.ioc` 只多了 TIM2 初始化顺序元数据；
- Keil 工程的编译器路径记录略有差异。

因此，若目标是继续完整产品开发，应从 `HAL_PWMDAC` 接手；若要复现实验结果，应先记录试验副本所对应的硬件、串口图和测试结论，再决定是否把其中的“状态遥测”合入主线。

---

## 17. 建议的接手顺序

### 第一阶段：冻结和复现基线

1. 将主项目完整复制到正式代码仓并创建首个基线提交；
2. 添加 Keil/CubeMX 构建产物忽略规则；
3. 保存当前 HEX、MAP 和构建日志并打 `baseline` 标签；
4. 在原硬件上复现 0 Error 构建；
5. 记录板卡版本、原理图版本、供电、负载、调试器和上位机版本。

### 第二阶段：安全验证

1. 不接功率负载，示波器测 PF9 和 PA4 的上电/点火/Ready 波形；
2. 确认 PF9 有效电平和真实点火持续时间；
3. 核对 DAC 425、875、1000、1150 对应的模拟电压和功率；
4. 验证通信中断或上位机掉线时输出是否保持安全；
5. 定义过流、通信超时、DMA 错误和初始化失败的安全状态。

### 第三阶段：协议和时序回归

1. 对 P1～P9 建立命令权限矩阵测试；
2. 验证 10、100、1000 Hz 下 PWM 周期、占空比和 ADC 中点采样；
3. 验证 0%、1%、50%、99%、100% 占空比；
4. 验证单双参数命令，评估连续下发时是否需要接收队列和按行组帧；
5. 让固件、`Requires.md` 和 VOFA+ 配置使用同一份协议定义。

### 第四阶段：结构改进

1. 将 SysTick 中的业务处理改为“中断只置标志，主循环执行任务”；
2. UART 使用双缓冲或消息队列，按 `Size` 复制完整帧后再重启接收；
3. 缩小 `volatile` 范围，消除全部构建警告；
4. 增加 UART TX 发送失败与跳帧统计；
5. 补齐错误处理、看门狗和安全停机状态；
6. 移除未使用接口、残留文件和无效外设；
7. 建立硬件在环回归测试记录。

---

## 18. 建议的最小验收清单

### 构建

- [ ] 全量重构建 0 Error；
- [ ] 警告数降到 0；
- [ ] HEX、MAP、版本号和源码提交可互相追溯；
- [ ] CubeMX 再生成后功能和工程配置不丢失。

### 上电与状态机

- [ ] 上电 DAC=425，PF9 为安全电平；
- [ ] 点火脉冲的延时、宽度和结束电平符合硬件要求；
- [ ] IDLE、IGNITING、READY、RUN_OPEN、RUN_CLOSED 转换正确；
- [ ] 重复点火、重复启动、非法状态命令不会改变输出；
- [ ] 停止 Run 后无毛刺回到 Ready DAC。

### PWM/ADC

- [ ] 10/100/1000 Hz 频率误差在要求内；
- [ ] 0～100% 占空比与 100 点波形一致；
- [ ] ADC 采样位于 DAC 更新中点；
- [ ] ADC 半满/全满回调与 DAC 半区不发生错位；
- [ ] 频率切换只在允许状态发生且无越界。

### 通信

- [ ] P1～P9 的有效值、边界值、非法值均有定义；
- [ ] 连发、粘包、超长帧、无 `=`、非数字帧不会破坏状态；
- [ ] RX DMA 不覆盖待解析数据；
- [ ] TX 忙时有明确策略；
- [ ] VOFA+ 的通道、范围和命令与固件一致。

### 闭环

- [ ] `Ib_meas` 完成电流单位标定；
- [ ] PI 的 Kp/Ki/Ts 和输出方向正确；
- [ ] 进入闭环无明显占空比跳变；
- [ ] 饱和与恢复行为可接受；
- [ ] 断传感器、满量程和噪声条件能安全退出。

---

## 19. 接手时建议向原开发者确认的问题

1. PF9 连接的具体器件、有效电平和点火标准时序是什么？
2. DAC 码 400～1250 与 0.8～7 W 的标定曲线和测试条件在哪里？
3. PA5 的 ADC 前端电路、传感器增益和电流单位是什么？
4. 为什么默认 PWM 频率改为 10 Hz，而多处注释仍写 1 kHz？
5. `HAL_PWMDAC_testFreq` 对应哪次实验，结论是什么？
6. 上位机是否还有未放入项目目录的 P9 页面或 VOFA+ 配置？
7. 闭环 PI 参数是否经过台架整定，稳定范围和负载条件是什么？
8. Run、点火、通信丢失和 ADC 异常时的安全输出应该是多少？
9. 是否存在原始 Git 仓库、原理图、BOM、测试记录和固件发布包？
10. USART2/USART3 计划连接什么设备，当前是否可以移除？

---

## 20. 维护约定建议

- 业务逻辑继续放在 `App/`，CubeMX 生成文件只在用户代码区修改；
- 协议号、参数范围和遥测通道集中到一份头文件或机器可读协议表；
- 所有状态转换必须由单一状态机负责，驱动层不直接改系统状态；
- ISR 只采集数据和发布事件，不做字符串解析、长流程 HAL 切换或周期遥测组帧；
- 每次固件发布记录：Git 提交、板卡版本、参数集、HEX 哈希、构建器版本和台架测试结果；
- 修改 PWM/ADC 同步链路时，必须同时检查 TIM8、TIM2、DAC DMA、ADC DMA 四者的启动顺序；
- 修改通信协议时，必须同步更新 VOFA+ 配置和本说明。

---

## 21. 当前基线的事实来源

| 事实 | 来源 |
|---|---|
| 芯片、时钟、引脚、外设 | `HAL_test1.ioc`、`Src/*.c` |
| 应用状态机和点火 | `App/task.c/.h` |
| PWM/ADC/DMA 时序 | `App/pwm_dac.c/.h`、`Src/tim.c`、`Src/adc.c`、`Src/dac.c` |
| 串口协议和遥测 | `App/comm.c`、`vofa+.cmds.json`、`PWMDAC.tab.json` |
| PI 算法 | `App/pi_controller.c/.h` |
| 工具链和目标文件 | `MDK-ARM/HAL_test1.uvprojx` |
| 最近构建结果 | `MDK-ARM/HAL_test1/HAL_test1.build_log.htm` |
| 历史设计意图 | `Requires.md`，不能替代当前源码 |

本文没有修改 `HAL_PWMDAC` 或 `HAL_PWMDAC_testFreq` 中的任何源码和工程文件。
