#include "task.h"
#include "comm.h"

#define CLOSED_LOOP_START_DUTY 50U

typedef struct
{
    float b0;
    float a1;
    float a2;
} IbNotchCoefficients_t;

static const IbNotchCoefficients_t ib_notch_500hz = {0.969531253f, -1.568734520f, 0.939062506f};
static const IbNotchCoefficients_t ib_notch_1000hz = {0.984533709f, -1.872694398f, 0.969067417f};
static float ib_notch_state1;
static float ib_notch_state2;
static uint8_t uart_dma_rx_buffer[UART_BUFFER_SIZE];
static volatile uint8_t closed_loop_preload_pending;


volatile SysControl_t sys0 =
{
    .ignition_tick_count = 0U,
    .initialized = 0U,
    .state = SYSTEM_STATE_IDLE,
    .IbCtrl.out_min = 0.0f,
    .IbCtrl.out_max = 1.0f,
    .IbCtrl.Kp = 0.1f,
    .IbCtrl.Ki = 0.01f,
    .IbCtrl.Kd = 0.0f,
    .IbCtrl.tau_f_ms = 50.0f,
};


/**
 * @brief 开始点火流程
 */
static void Task_StartIgnition(void)
{
    HAL_GPIO_WritePin(GPIOF, GPIO_PIN_9, GPIO_PIN_SET);
    dac_start_constant(DAC_IGNITION);
    HAL_GPIO_WritePin(GPIOF, GPIO_PIN_9, GPIO_PIN_RESET);

    sys0.ignition_tick_count = IGNITION_WAIT_TICKS + IGNITION_PULSE_TICKS;
    sys0.state = SYSTEM_STATE_IGNITING;
}

/**
 * @brief 执行点火状态的1ms计数
 */
static void Task_ProcessIgnition(void)
{
    if (sys0.state != SYSTEM_STATE_IGNITING)
    {
        return;
    }

    if (sys0.ignition_tick_count > 0U)
    {
        sys0.ignition_tick_count--;
    }

    if (sys0.ignition_tick_count == IGNITION_PULSE_TICKS)
    {
        /* 先等待100ms，然后点火维持100ms */
        HAL_GPIO_WritePin(GPIOF, GPIO_PIN_9, GPIO_PIN_SET);
    }
    else if (sys0.ignition_tick_count == 0U)
    {
        /* 点火成功后，维持在dacx */
        sys0.uart_cmd.dacx = DAC_READY;
        dac_start_constant(sys0.uart_cmd.dacx);
        sys0.state = SYSTEM_STATE_READY;
        sys0.uart_cmd.ignition_request = 0U;
    }
}


static void Task_EnterRun(void)
{
    uint8_t duty_percent = (sys0.controlmode == PWM_MODE_CLOSED_LOOP) ? CLOSED_LOOP_START_DUTY : sys0.uart_cmd.duty;

    PWM_DAC_Apply_High_Low_Duty(sys0.uart_cmd.dac_high, sys0.uart_cmd.dac_low, duty_percent);
    sys0.uart_cmd.pwm_update_pending = 0U;
    closed_loop_preload_pending = 0U;
    if (sys0.controlmode == PWM_MODE_CLOSED_LOOP)
    {
        PI_Reset(&sys0.IbCtrl);
        closed_loop_preload_pending = 1U;
    }
    if(dac_start_pwm() == 0U)
    {
        /* 启动失败，回到READY状态 */
        sys0.state = SYSTEM_STATE_READY;
        return;
    }
    sys0.state = (sys0.controlmode == PWM_MODE_OPEN_LOOP) ?
                 SYSTEM_STATE_RUN_OPEN :
                 SYSTEM_STATE_RUN_CLOSED;
}

static void Task_ExitRun(void)
{
    dac_stop_pwm(pwmdac0.dacx);
    PI_Reset(&sys0.IbCtrl);
    sys0.state = SYSTEM_STATE_READY;
}

static void Task_Shutdown(void)
{
    HAL_GPIO_WritePin(GPIOF, GPIO_PIN_9, GPIO_PIN_RESET);
    sys0.uart_cmd.ignition_request = 0U;
    sys0.uart_cmd.run_request = 0U;
    sys0.uart_cmd.dac_update_pending = 0U;
    sys0.uart_cmd.pwm_update_pending = 0U;
    sys0.uart_cmd.pwm_freq_pending = 0U;

    if (dac_clear_output() != 0U)
    {
        sys0.uart_cmd.shutdown_request = 0U;
        sys0.state = SYSTEM_STATE_IDLE;
    }
}


static void Task_StartUartReceive(void)
{
    if (HAL_UARTEx_ReceiveToIdle_DMA(&huart1, uart_dma_rx_buffer, UART_BUFFER_SIZE - 1U) == HAL_OK)
    {
        __HAL_DMA_DISABLE_IT(huart1.hdmarx, DMA_IT_HT);
    }
}

/**
 * @brief 初始化板级应用
 */
void BSP_init(void)
{
    sys0.state = SYSTEM_STATE_IDLE;
    HAL_GPIO_WritePin(GPIOF, GPIO_PIN_9, GPIO_PIN_RESET);
    pwm_dac_init();

    sys0.uart_cmd.dac_high = pwmdac0.request.high;
    sys0.uart_cmd.dac_low = pwmdac0.request.low;
    sys0.uart_cmd.duty = pwmdac0.request.duty;
    sys0.uart_cmd.dacx = DAC_READY;
    sys0.uart_cmd.pwmFreq = pwmdac0.request.pwmFreq;
    sys0.IbCtrl.Ts = 1.0f / (float)sys0.uart_cmd.pwmFreq;
		
    Task_StartUartReceive();
    sys0.initialized = 1U;
}

/**
 * @brief 1kHz中频任务
 */
void Medium_Frequency_Task(void)
{
    if (sys0.initialized == 0U)
    {
        return;
    }
    
    Motor_UART_Rx_Data_Decoding();

    switch (sys0.state)
    {
        case SYSTEM_STATE_IDLE:
            if (sys0.uart_cmd.ignition_request != 0U)
            {
                Task_StartIgnition();
            }
            break;
        case SYSTEM_STATE_IGNITING:
            Task_ProcessIgnition();
            break;
        case SYSTEM_STATE_READY:
            if (sys0.uart_cmd.shutdown_request != 0U)
            {
                Task_Shutdown();
                break;
            }
            if(sys0.uart_cmd.dac_update_pending != 0U)
            {
                dac_set_constant(sys0.uart_cmd.dacx);
                sys0.uart_cmd.dac_update_pending = 0U;
            }
            if(sys0.uart_cmd.pwm_freq_pending != 0U)
            {
                pwmdac0.request.pwmFreq = Value_Limit_U16(sys0.uart_cmd.pwmFreq, PWM_MINFREQ, PWM_MAXFREQ);
                sys0.IbCtrl.Ts = 1.0f / (float)pwmdac0.request.pwmFreq;/* 更新控制器周期 */
                sys0.uart_cmd.pwm_freq_pending = 0U;
            }
            if (sys0.uart_cmd.pwm_update_pending != 0U)
            {
                PWM_DAC_Apply_High_Low_Duty(sys0.uart_cmd.dac_high, sys0.uart_cmd.dac_low, sys0.uart_cmd.duty);
                sys0.uart_cmd.pwm_update_pending = 0U;
            }
            if (sys0.uart_cmd.run_request != 0U)
            {
                Task_EnterRun();
            }
            break;

        case SYSTEM_STATE_RUN_OPEN:
            if (sys0.uart_cmd.run_request == 0U)
            {
                Task_ExitRun();
            }
            else if (sys0.uart_cmd.pwm_update_pending != 0U)
            {
                PWM_DAC_Apply_High_Low_Duty(sys0.uart_cmd.dac_high, sys0.uart_cmd.dac_low, sys0.uart_cmd.duty);
                sys0.uart_cmd.pwm_update_pending = 0U;
            }
            break;

        case SYSTEM_STATE_RUN_CLOSED:
            if (sys0.uart_cmd.run_request == 0U)
            {
                Task_ExitRun();
            }
            break;

        default:
            break;
    }

    Motor_Load_UART_Tx_Buff();
}

static float Task_Filter_Ib_Feedback(float feedback, uint16_t pwm_frequency, uint8_t preload)
{
    const IbNotchCoefficients_t *coefficients;
    float filtered_feedback;

    if (pwm_frequency == 500U)
    {
        coefficients = &ib_notch_500hz;
    }
    else if (pwm_frequency == 1000U)
    {
        coefficients = &ib_notch_1000hz;
    }
    else
    {
        return feedback;
    }
    if (preload != 0U)
    {
        ib_notch_state1 = (1.0f - coefficients->b0) * feedback;
        ib_notch_state2 = (coefficients->b0 - coefficients->a2) * feedback;
        return feedback;
    }

    filtered_feedback = coefficients->b0 * feedback + ib_notch_state1;
    ib_notch_state1 = coefficients->a1 * (feedback - filtered_feedback) + ib_notch_state2;
    ib_notch_state2 = coefficients->b0 * feedback - coefficients->a2 * filtered_feedback;
    return filtered_feedback;
}

/**
 * @brief 每个 PWM 周期执行一次闭环控制
 * @param feedback 周期平均反馈电流，单位 mA
 */
void IbControl_step(float feedback)
{
    sys0.IbCtrl.ref = sys0.uart_cmd.Ib_ref;
    sys0.IbCtrl.fbk = Task_Filter_Ib_Feedback(feedback, pwmdac0.request.pwmFreq, closed_loop_preload_pending);

    if (closed_loop_preload_pending != 0U)
    {
        PI_Preload(&sys0.IbCtrl, (float)CLOSED_LOOP_START_DUTY / 100.0f);
        closed_loop_preload_pending = 0U;
        return;
    }

    PI_Update(&sys0.IbCtrl);
    pwmdac0.request.duty = (uint8_t)(sys0.IbCtrl.output * 100.0f + 0.5f);
    pwmdac0.request.duty = (uint8_t)Value_Limit_U16(pwmdac0.request.duty, 0U, 100U);
}



/* ADC中断控制循环，作为主循环管理函数放在ADCDMA半满和全满中断 */
void PWMControl_Loop(uint8_t buffer_index)
{
    if(buffer_index >= 2U)
    {
        return;
    }
    ProcessADCBuffer(buffer_index);

    if(sys0.controlmode == PWM_MODE_CLOSED_LOOP && sys0.state == SYSTEM_STATE_RUN_CLOSED)
    {
        /* 如果是闭环模式 */
        IbControl_step(pwmdac0.Ib_meas);
    }
    if(sys0.state == SYSTEM_STATE_RUN_OPEN || sys0.state == SYSTEM_STATE_RUN_CLOSED)
    {
        /* 如果是运行状态，填充对应的DACDMA缓冲区 */
        PWM_FillDacHalf(buffer_index);
    }

}




void HAL_UARTEx_RxEventCallback(UART_HandleTypeDef *huart, uint16_t Size)
{
    if (huart != &huart1 || HAL_UARTEx_GetRxEventType(huart) == HAL_UART_RXEVENT_HT)
    {
        return;
    }

    if (Size > 0U && Size < UART_BUFFER_SIZE)
    {
        Motor_UART_Rx_Push(uart_dma_rx_buffer, Size);
    }

    Task_StartUartReceive();
}


void HAL_ADC_ConvHalfCpltCallback(ADC_HandleTypeDef *hadc)
{
    if ((hadc->Instance == ADC1))
    {
        PWMControl_Loop(0U); 
    }
}

void HAL_ADC_ConvCpltCallback(ADC_HandleTypeDef *hadc)
{
    if ((hadc->Instance == ADC1))
    {
        PWMControl_Loop(1U);
    }
}
