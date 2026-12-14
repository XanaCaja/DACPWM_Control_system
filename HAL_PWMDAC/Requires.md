TIM8和ADC初始化后持续运行；进入RUN时允许短暂停止一次TIM8和ADC DMA，用于统一ADC DMA与DAC DMA的缓冲区起始边界。同步完成后，RUN期间不再单独停止ADC或TIM8。
DAC有软件设定直出和定时器触发DMA两种模式，进行切换时，需要保持DAC使能，停止或开启DMA，并更换DAC的触发源。

单片机工作流程：
上电进行初始化，BSP_init放在main函数中调用，结构体中的状态初始化为IDLE，随后等待点火指令。收到点火指令后进行点火，点火是一个固定流程、固定时间的状态，结束后进入Ready状态，等待开始运行命令，然后根据已经设定好的模式进入Run。

状态机有以下几种状态：
IDLE -> FIRING -> READY -> RUN
                         |- OPEN_LOOP
                         |- CLOSED_LOOP

点火和RUN都拒绝重复指令，Ready不允许重新点火，IDLE下DAC开启并输出DAC_MIN。

初始化时开启TIM8和ADC DMA，DAC采用软件设定直出。从Ready进入Run时，为了保证DAC的PWM周期与ADC DMA中断同步，要求每次进入RUN后都严格从确定的PWM边界开始，需要进行一次统一重同步：
1. 填充完整的DAC DMA双缓冲区
2. 暂停TIM8
3. 停止ADC DMA和DAC DMA
4. TIM8计数器清零
5. 清除TIM8、ADC DMA和DAC DMA标志
6. 将DAC触发源设置为TIM8 TRGO
7. 配置并启动ADC DMA
8. 配置并启动DAC DMA
9. 启动TIM8

ADC DMA和DAC DMA的缓冲区长度相同，每个缓冲区分为两个半区，每个半区100个点。ADC DMA和DAC DMA从各自缓冲区首地址同时重新开始，之后再启动TIM8。DAC由TIM8 Update触发，ADC由TIM8 CC1触发，ADC采样点位于两次DAC输出的中间。

Run状态下一共有两种模式，开环和闭环，都使用定时器触发DAC DMA。闭环时由闭环控制器给定占空比，开环时由命令给定占空比。闭环下不允许上位机修改高低电平和占空比，直接将收到的值丢掉即可；开环下允许实时修改高低电平和占空比。闭环下允许修改闭环参考值。

Run状态下接收停止命令后，回到Ready状态。停止时需要先停止DAC DMA请求，停止DAC DMA，保持DAC使能，将DAC触发源设置为无触发，最后写入Ready直流DAC值。TIM8和ADC DMA继续运行。

闭环控制时序：DAC DMA频率100kHz，占空比分辨率100，也就是PWM周期1kHz。ADC触发时机是两次DAC输出的中间，当ADC DMA半满或全满时，进行采样值处理和开环或闭环控制逻辑。

在ADC DMA半满或全满中断触发时，记录当前缓冲区序号。因为进入RUN时已经统一重同步，所以ADC完成的半区与DAC刚完成的半区编号一致，可以更新刚完成的DAC缓冲区。

开环和闭环使用同一个ADC DMA中断控制入口，在运行逻辑上判断当前控制模式。如果是开环，使用上位机给定的高低电平和占空比；如果是闭环，先运行闭环控制计算得到占空比。后面的DAC DMA缓冲区赋值逻辑保持一致。

上位机修改开环参数时只更新requested参数。ADC DMA回调进入后：
检查当前模式
    ↓
OPEN：使用上位机requested参数
CLOSED：运行PI，生成requested占空比
    ↓
将requested参数复制到active参数
    ↓
填充刚完成的DAC半区


文件和结构体逻辑：

全局数据只使用结构体管理。应用层只保留两个全局结构体实例：
1. sys0：管理系统状态机、控制模式、点火计时、通信参数和PI控制器
2. pwmdac0：管理PWM DAC的硬件模式、请求参数、实际参数、DMA缓冲区、ADC反馈和同步状态

STM32CubeMX生成的hdac、hadc1、htim8和DMA句柄保持原样，不合并到应用结构体中。

除sys0和pwmdac0外，不再新增独立的应用层全局变量。只在单个函数内部使用的数据定义为局部变量；必须跨函数保存的数据放入对应结构体。

sys0结构体需要修改为：

typedef enum
{
    SYSTEM_STATE_IDLE = 0U,
    SYSTEM_STATE_FIRING,
    SYSTEM_STATE_READY,
    SYSTEM_STATE_RUN_OPEN,
    SYSTEM_STATE_RUN_CLOSED
} SystemState_t;

typedef enum
{
    PWM_MODE_OPEN_LOOP = 0U,
    PWM_MODE_CLOSED_LOOP
} SysControlMode_t;

typedef struct
{
    uint16_t dac_high;
    uint16_t dac_low;
    uint16_t dac_constant;
    uint8_t duty;
    float Ib_ref;
    uint8_t run_request;
    uint8_t ignition_request;
} UartCmd_t;

typedef struct
{
    SystemState_t state;
    PwmControlMode_t control_mode;
    uint16_t ignition_tick_count;
    uint8_t initialized;
    PI_Controller_t IbCtrl;
    UartCmd_t command;
    UartRx_t uart_rx;
    uint8_t uart_tx_buffer[32];
    uint8_t uart_tx_busy;
} SysControl_t;

sys0只保存上层系统状态和控制算法数据，不保存DAC DMA缓冲区和DAC底层运行状态。

pwmdac0结构体需要修改为：

typedef enum
{
    PWM_DAC_MODE_DISABLED = 0U,
    PWM_DAC_MODE_CONSTANT,
    PWM_DAC_MODE_DMA
} PwmDacMode_t;

typedef struct
{
    uint16_t high;
    uint16_t low;
    uint8_t duty;
} PwmDacOutput_t;

typedef struct
{
    PwmDacMode_t mode;
    PwmDacOutput_t requested;
    PwmDacOutput_t active;
    uint16_t constant_code;
    uint16_t feedback_code;
    float Ib_meas;
    uint16_t dac_dma_buffer[2][PWM_PERIOD_SAMPLES];
    uint16_t adc_dma_buffer[2][CONTROL_BLOCK_SAMPLES];
} PWM_DAC_Struct;

pwmdac0只保存底层外设运行数据，不保存系统状态机和PI控制器。


需要完成的函数清单：

pwm_dac.c不需要过分拆分函数。只使用一次、逻辑简单、只包含少量HAL操作的内容，直接放进对应的初始化、启动或停止函数中。只有重复使用、需要单独调用或者有完整独立逻辑的函数才保留。

pwm_dac.c中保留的函数：
1. pwm_dac_init
   初始化pwmdac0，启动TIM8和ADC DMA，开启DAC并输出DAC_MIN，进入PWM_DAC_MODE_CONSTANT。
2. PWM_FillDacHalf
   填充指定DAC DMA半区，保留，改为使用pwmdac0.active参数和pwmdac0.dac_dma_buffer。因为PWMControl_Loop在task.c中调用该函数，所以取消static并在pwm_dac.h中声明。
3. ProcessADCBuffer
   计算指定ADC DMA半区的平均值，保留，结果写入pwmdac0.feedback_code和pwmdac0.Ib_meas。因为PWMControl_Loop在task.c中调用该函数，所以取消static并在pwm_dac.h中声明。
4. PWM_DAC_Apply_High_Low_Duty
   上层设置开环高低电平和占空比，保留，改为只写pwmdac0.requested。
5. dac_start_constant
   开启DAC软件直出，保留，更新pwmdac0.mode和constant_code。
6. dac_set_constant
   修改直出DAC值，保留。
7. dac_start_pwm
   从Ready进入Run，保留并按照统一重同步顺序重新实现。停止DMA、清标志、配置DAC触发源、启动ADC DMA、启动DAC DMA和启动TIM8的逻辑全部直接写在该函数中，不再拆分同步启动函数。
8. dac_stop_pwm
   从Run回到Ready，保留。停止DAC DMA请求、停止DMA、保持DAC使能、切换无触发模式和写入Ready直流值的逻辑全部直接写在该函数中，不再拆分停止函数。该函数不停止TIM8和ADC DMA。
9. HAL_ADC_ConvHalfCpltCallback
   ADC DMA前半区完成入口，保留，调用PWMControl_Loop(0U)。
10. HAL_ADC_ConvCpltCallback
   ADC DMA后半区完成入口，保留，调用PWMControl_Loop(1U)。

pwm_dac.c中不再单独保留的函数：
1. DAC_ConfigureConstantMode
   内容直接放入pwm_dac_start_constant和pwm_dac_stop_to_ready。
2. DAC_ConfigureDmaMode
   内容直接放入pwm_dac_start。
3. DAC_StopDma_KeepEnabled
   内容直接放入pwm_dac_stop_to_ready。
4. PWM_DAC_ResetRuntime
   不新增，状态清零直接放入pwm_dac_init。
5. PWM_DAC_StopAndClearDma
   不新增，内容直接放入pwm_dac_start。
6. PWM_DAC_StartSynchronizedDma
   不新增，内容直接放入pwm_dac_start。
7. PWM_DAC_ApplyRequestedOutput
   不新增，requested复制到active和限幅直接放入PWMControl_Loop。
8. pwm_dac_get_feedback和pwm_dac_get_status
   不需要保留，其他模块直接读取全局结构体pwmdac0中的只读状态。

task.c中现有且保留的上层函数：
1. BSP_init
   初始化sys0和pwmdac0，启动TIM8和ADC DMA，设置IDLE状态和DAC_MIN直出。
2. Task_StartIgnition
   检查IDLE状态并开始固定点火流程。
3. Task_ProcessIgnition
   在中频任务中完成点火计时，结束后进入Ready并设置Ready直出值。
4. Medium_Frequency_Task
   处理点火计时、通信解析和系统状态转换，不进行底层DMA缓冲区操作。
5. IbControl_Step
   执行一次闭环PI计算，根据pwmdac0.Ib_meas生成pwmdac0.requested.duty。
6. PWMControl_Loop
   ADC DMA 1kHz控制入口，处理ADC数据，根据开环或闭环模式更新requested参数，再更新active参数并填充对应DAC半区。

task.c中需要新增或补全的上层函数：
1. Task_EnterRun
   只允许Ready进入，根据sys0.control_mode调用pwm_dac_start，完成后进入RUN_OPEN或RUN_CLOSED。
2. Task_ExitRun
   只允许RUN_OPEN或RUN_CLOSED退出，调用pwm_dac_stop_to_ready，完成后进入Ready。

task.c中不再新增以下函数：
1. Task_ProcessCommand
   不新增，状态和指令权限判断直接放在现有的Motor_UART_Command_Process中。
2. Task_ApplyOpenLoopCommand
   不新增，开环参数直接通过PWM_DAC_Apply_High_Low_Duty写入pwmdac0.requested。
3. Task_ClosedLoopStep
   不新增，闭环计算继续使用现有的IbControl_Step。


现有代码需要删除或合并的数据：
1. 删除独立的buffer_index，不放入结构体，ADC回调直接把0U或1U作为函数参数传递。
2. 删除独立的adc_feedback_average，改为pwmdac0.feedback_code。
3. 删除独立的controller_preload_pending，改为sys0中的控制器状态，或者在进入闭环时直接完成PI预装载。
4. 删除独立的open_loop_update_pending，开环参数直接写入pwmdac0.requested，在ADC DMA控制入口统一应用。
5. 删除独立的requested_high_code、requested_low_code和requested_duty_percent，改为pwmdac0.requested。
6. 删除独立的active_high_code、active_low_code和active_duty_percent，改为pwmdac0.active。
7. 删除独立的active_control_mode，统一使用sys0.control_mode。
8. PI控制器只保留sys0.IbCtrl，不再保留独立的Ibcontroller。
9. 全工程统一使用pwmdac0，不再混用pwm0和pwm_dac_parameters。
10. PwmControlMode_t和SysControl_t不能重名，SysControl_t只用于系统控制结构体。
11. 删除comm.c中的uart_rx_context，统一使用sys0.uart_rx。
12. 删除comm.c中的独立uart_debug_buff和uart_tx_busy，分别改为sys0.uart_tx_buffer和sys0.uart_tx_busy。
13. comm.c中不再使用m_app，所有接收命令写入sys0.command，再由task.c处理状态和权限。
14. 删除dma_active，直接通过pwmdac0.mode是否为PWM_DAC_MODE_DMA判断DMA运行状态。
15. 不保留start_pending和stop_pending，当前需求中的启动和停止流程直接在pwm_dac_start和pwm_dac_stop_to_ready中完成。


头文件对外接口要求：
pwm_dac.h只公开pwmdac0和底层操作接口，不公开底层static函数和独立全局变量。
task.h只公开sys0、BSP_init、Medium_Frequency_Task和命令处理接口。
PI控制器函数继续放在pi_controller.c中，PI控制器实例只作为sys0.IbCtrl存在。



上位机通讯协议
P1=1:RUN开启P1=0：RUN关闭
P2=1:开始点火
P3=(float):pwmdac_low
P4=(float):pwmdac_high
P5=(float):pwmdac_duty
P6=(float):dac_constant
P7=(float):Ibref



