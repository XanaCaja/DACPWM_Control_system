#include "pwm_dac.h"
#include "appmath.h"

#define ADC_VOLTS_PER_MILLIAMP 1.0f
#define ADC_DMA_SAMPLE_COUNT (2U * PWM_PERIOD_SAMPLES)

extern void PWMControl_Loop(uint8_t buffer_index);

volatile PWM_DAC_Struct pwmdac0 =
{
    .request.high = 925U,
    .request.low = 800U,
    .request.duty = 50U,
    .request.pwmFreq = PWM_FREQUENCY_HZ,
    .mode = PWM_DAC_MODE_DISABLED
};

static volatile uint16_t dac_dma_buffer[2][PWM_PERIOD_SAMPLES];
static volatile uint16_t adc_dma_buffer[2][PWM_PERIOD_SAMPLES];


/**
 * @brief 填充一个完整的1kHz PWM周期
 * @param buffer_index DAC DMA半区编号
 */
void PWM_FillDacHalf(uint8_t buffer_index)
{
    uint8_t highcount;
    uint16_t high_code;
    uint16_t low_code;
    uint32_t i;

    highcount = pwmdac0.request.duty;
    high_code = pwmdac0.request.high;
    low_code = pwmdac0.request.low;

    for (i = 0U; i < PWM_PERIOD_SAMPLES; i++)
    {
        dac_dma_buffer[buffer_index][i] = (i < highcount) ? high_code : low_code;
    }
}


/* 外部接口，给赋值 */
void PWM_DAC_Apply_High_Low_Duty(uint16_t high_code, uint16_t low_code, uint8_t duty_percent)
{
    uint32_t primask;

    high_code = Value_Limit_U16(high_code, DAC_MIN, DAC_MAX);
    low_code = Value_Limit_U16(low_code, DAC_MIN, DAC_MAX);
    duty_percent = (uint8_t)Value_Limit_U16(duty_percent, 0U, 100U);

    primask = __get_PRIMASK();
    __disable_irq();
    pwmdac0.request.high = high_code;
    pwmdac0.request.low = low_code;
    pwmdac0.request.duty = duty_percent;
    __set_PRIMASK(primask);
}


/**
 * @brief 处理一个 PWM 周期的 Ib ADC 数据块
 * @param buffer_index ADC DMA半区编号
 */
void ProcessADCBuffer(uint8_t buffer_index)
{
    uint32_t sum = 0U;
    uint16_t feedback_code;
    uint32_t i;

    for (i = 0U; i < PWM_PERIOD_SAMPLES; i++)
    {
        sum += adc_dma_buffer[buffer_index][i];
    }

    feedback_code = (uint16_t)(sum / PWM_PERIOD_SAMPLES);
    pwmdac0.adcx = feedback_code;
    pwmdac0.Ib_meas = ((float)feedback_code / 4095.0f) * 3.3f / ADC_VOLTS_PER_MILLIAMP;
 
}

float PWM_DAC_Read_Ib_Raw(void)
{
    uint32_t remaining = __HAL_DMA_GET_COUNTER(hadc1.DMA_Handle);
    uint32_t sample_index;

    if (remaining > ADC_DMA_SAMPLE_COUNT)
    {
        return pwmdac0.Ib_meas;
    }
    sample_index = (remaining == ADC_DMA_SAMPLE_COUNT) ? ADC_DMA_SAMPLE_COUNT - 1U : ADC_DMA_SAMPLE_COUNT - remaining - 1U;
    return ((float)adc_dma_buffer[sample_index / PWM_PERIOD_SAMPLES][sample_index % PWM_PERIOD_SAMPLES] / 4095.0f) * 3.3f / ADC_VOLTS_PER_MILLIAMP;
}

/**
 * @brief 设置PWM频率并同步调整ADC采样时刻
 * @param frequency_hz PWM频率
 * @return 1表示设置成功，0表示参数超限
 */
uint8_t PWM_DAC_SetFrequency(uint16_t frequency_hz)
{
    uint32_t sample_frequency_hz;
    uint32_t tim8_period;
    uint32_t adc_delay_ticks;

    if ((frequency_hz < PWM_MINFREQ) || (frequency_hz > PWM_MAXFREQ))
    {
        return 0U;
    }

    sample_frequency_hz = frequency_hz * PWM_PERIOD_SAMPLES;/*计算PWMDAC单个数据的频率，也就是TIM8的触发频率*/

    tim8_period =(TIM8_COUNTER_FREQ + sample_frequency_hz / 2U) / sample_frequency_hz;/*计算分频系数*/

    adc_delay_ticks = (TIM2_TICK_FREQ + sample_frequency_hz) / (2U * sample_frequency_hz);/*计算延迟时间*/

    if (adc_delay_ticks < 1U)
    {
        adc_delay_ticks = 1U;
    }

    __HAL_TIM_SET_AUTORELOAD(&htim8, tim8_period - 1U);
    //__HAL_TIM_SET_COMPARE(&htim8, TIM_CHANNEL_1, tim8_period / 2U);
    __HAL_TIM_SET_COMPARE(&htim2, TIM_CHANNEL_1, adc_delay_ticks);

    pwmdac0.request.pwmFreq = frequency_hz;

    return 1U;
}


/**
 * @brief 初始化PWM DAC并启动ADC连续采样
 */
void pwm_dac_init(void)
{
    DAC_ChannelConfTypeDef channel_config = {0};

    pwmdac0.dacx = DAC_MIN;
    pwmdac0.adcx = 0U;
    pwmdac0.Ib_meas = 0.0f;


    channel_config.DAC_Trigger = DAC_TRIGGER_NONE;
    channel_config.DAC_OutputBuffer = DAC_OUTPUTBUFFER_ENABLE;
    HAL_DAC_ConfigChannel(&hdac, &channel_config, DAC_CHANNEL_1);
    HAL_DAC_Start(&hdac, DAC_CHANNEL_1);
    HAL_DAC_SetValue(&hdac, DAC_CHANNEL_1, DAC_ALIGN_12B_R, pwmdac0.dacx);
    HAL_ADC_Start_DMA(&hadc1, (uint32_t *)adc_dma_buffer, ADC_DMA_SAMPLE_COUNT);
	HAL_TIM_OC_Start(&htim2, TIM_CHANNEL_1);
    HAL_TIM_OC_Start(&htim8, TIM_CHANNEL_1);
    pwmdac0.mode = PWM_DAC_MODE_CONSTANT;
}

/**
 * @brief 启用DAC并进入无触发直流输出模式
 * @param dac_code DAC输出码
 */
void dac_start_constant(uint16_t dac_code)
{
    DAC_ChannelConfTypeDef channel_config = {0};

    dac_code = Value_Limit_U16(dac_code, DAC_MIN, DAC_MAX);

    channel_config.DAC_Trigger = DAC_TRIGGER_NONE;
    channel_config.DAC_OutputBuffer = DAC_OUTPUTBUFFER_ENABLE;
    (void)HAL_DAC_ConfigChannel(&hdac, &channel_config, DAC_CHANNEL_1);
    (void)HAL_DAC_Start(&hdac, DAC_CHANNEL_1);
    (void)HAL_DAC_SetValue(&hdac, DAC_CHANNEL_1, DAC_ALIGN_12B_R, dac_code);
    pwmdac0.dacx = dac_code;
    pwmdac0.mode = PWM_DAC_MODE_CONSTANT;
}

/**
 * @brief 修改已经启用的直流DAC输出
 * @param dac_code DAC输出码
 */
void dac_set_constant(uint16_t dac_code)
{
    dac_code = Value_Limit_U16(dac_code, DAC_MIN, DAC_MAX);
    (void)HAL_DAC_SetValue(&hdac, DAC_CHANNEL_1, DAC_ALIGN_12B_R, dac_code);
    pwmdac0.dacx = dac_code;
    pwmdac0.mode = PWM_DAC_MODE_CONSTANT;
}

/**
 * @brief 按当前设置模式启动1kHz PWM和ADC采集
 */
uint8_t dac_start_pwm(void)
{
    DAC_ChannelConfTypeDef channel_config = {0};
    uint16_t preload_code;

    pwmdac0.request.high = Value_Limit_U16(pwmdac0.request.high, DAC_MIN, DAC_MAX);
    pwmdac0.request.low = Value_Limit_U16(pwmdac0.request.low, DAC_MIN, DAC_MAX);
    pwmdac0.request.duty = (uint8_t)Value_Limit_U16(pwmdac0.request.duty, 0U, 100U);

    /* 停止当前采样链 */
    (void)HAL_TIM_OC_Stop(&htim8, TIM_CHANNEL_1);
    (void)HAL_ADC_Stop_DMA(&hadc1);
    CLEAR_BIT(hdac.Instance->CR, DAC_CR_DMAEN1);
    __HAL_DAC_DISABLE_IT(&hdac, DAC_IT_DMAUDR1);
    (void)HAL_DMA_Abort(hdac.DMA_Handle1);
    hdac.State = HAL_DAC_STATE_READY;

    /* 设置PWM频率 */
    if (PWM_DAC_SetFrequency(pwmdac0.request.pwmFreq) == 0U)
    {
        return 0U;
    }

    PWM_FillDacHalf(0U);
    PWM_FillDacHalf(1U);

    /* 预装载最后一个有效PWM点，再用TIM8更新事件同步DAC和ADC的首点。*/
    preload_code = dac_dma_buffer[1U][PWM_PERIOD_SAMPLES - 1U];
    channel_config.DAC_Trigger = DAC_TRIGGER_NONE;
    channel_config.DAC_OutputBuffer = DAC_OUTPUTBUFFER_ENABLE;
    (void)HAL_DAC_ConfigChannel(&hdac, &channel_config, DAC_CHANNEL_1);
    (void)HAL_DAC_SetValue(&hdac, DAC_CHANNEL_1, DAC_ALIGN_12B_R, preload_code);
    channel_config.DAC_Trigger = DAC_TRIGGER_T8_TRGO;
    (void)HAL_DAC_ConfigChannel(&hdac, &channel_config, DAC_CHANNEL_1);

    __HAL_TIM_SET_COUNTER(&htim8, 0U);
    __HAL_TIM_CLEAR_FLAG(&htim8, TIM_FLAG_UPDATE | TIM_FLAG_CC1);
    __HAL_TIM_CLEAR_FLAG(&htim2, TIM_FLAG_UPDATE | TIM_FLAG_CC1);

    adc_dma_buffer[1U][PWM_PERIOD_SAMPLES - 1U] = 0U;
    (void)HAL_ADC_Start_DMA(&hadc1, (uint32_t *)adc_dma_buffer, ADC_DMA_SAMPLE_COUNT);
    (void)HAL_DAC_Start_DMA(&hdac, DAC_CHANNEL_1, (uint32_t *)dac_dma_buffer, PWM_PERIOD_SAMPLES * 2U, DAC_ALIGN_12B_R);
    __HAL_DMA_DISABLE_IT(hdac.DMA_Handle1, DMA_IT_HT | DMA_IT_TC);
    /* 产生首次同步更新事件 */
    (void)HAL_TIM_GenerateEvent(&htim8, TIM_EVENTSOURCE_UPDATE);
    __HAL_TIM_CLEAR_FLAG(&htim8, TIM_FLAG_UPDATE);

    pwmdac0.mode = PWM_DAC_MODE_DMA;
    if(HAL_TIM_OC_Start(&htim8, TIM_CHANNEL_1)!= HAL_OK)
    {
        return 0U;
    }
    return 1U;
}



static uint8_t dac_stop_dma_and_set_constant(uint16_t dacx)
{
    DAC_ChannelConfTypeDef channel_config = {0};

    CLEAR_BIT(hdac.Instance->CR, DAC_CR_DMAEN1);
    __HAL_DAC_DISABLE_IT(&hdac, DAC_IT_DMAUDR1);
    (void)HAL_DMA_Abort(hdac.DMA_Handle1);
    hdac.State = HAL_DAC_STATE_READY;

    channel_config.DAC_Trigger = DAC_TRIGGER_NONE;
    channel_config.DAC_OutputBuffer = DAC_OUTPUTBUFFER_ENABLE;
    if (HAL_DAC_ConfigChannel(&hdac, &channel_config, DAC_CHANNEL_1) != HAL_OK || HAL_DAC_SetValue(&hdac, DAC_CHANNEL_1, DAC_ALIGN_12B_R, dacx) != HAL_OK)
    {
        return 0U;
    }

    pwmdac0.dacx = dacx;
    pwmdac0.mode = PWM_DAC_MODE_CONSTANT;
    return 1U;
}

/**
 * @brief 停止RUN并无缝切换到就绪直流输出
 * @param dacx 停止后维持的DAC码
 */
void dac_stop_pwm(uint16_t dacx)
{
    (void)dac_stop_dma_and_set_constant(Value_Limit_U16(dacx, DAC_MIN, DAC_MAX));
}

uint8_t dac_clear_output(void)
{
    return dac_stop_dma_and_set_constant(0U);
}

