#ifndef PWM_DAC_H
#define PWM_DAC_H

#include "adc.h"
#include "dac.h"
#include "main.h"
#include "tim.h"
#include <stdint.h>

#define PWM_FREQUENCY_HZ              10U /*默认频率*/
#define PWM_PERIOD_SAMPLES            100U

#define PWM_MINFREQ 10U
#define PWM_MAXFREQ 1000U

#define TIM8_COUNTER_FREQ (168000000U / 3U)

#define TIM2_TICK_FREQ 1000000U


#define DAC_MAX                  1250U		/*7.3W*/
#define DAC_MIN                  400U			/*0.6W*/
#define DAC_IGNITION             1000U  /* 点火DAC */
#define DAC_READY                900U  /* 点火后维持阶段 */

/**
 * @brief PWM控制模式
 */
typedef enum
{
    PWM_DAC_MODE_DISABLED = 0U,
    PWM_DAC_MODE_CONSTANT,
    PWM_DAC_MODE_DMA
} DACMode_t;

typedef struct
{
    uint16_t pwmFreq;
    uint16_t high;
    uint16_t low;
    uint8_t duty;
} PwmDacOutput_t;

/**
 * @brief 上位机设置的PWM和闭环参数
 */
typedef struct
{
    DACMode_t mode;
    PwmDacOutput_t request;
    uint16_t dacx;          /* 直出DAC码 */
    uint16_t adcx;         /* ADC采样码 */
    float Ib_meas;          /* 实际电流 */
} PWM_DAC_Struct;


extern volatile PWM_DAC_Struct pwmdac0;

uint8_t PWM_DAC_SetFrequency(uint16_t frequency_hz);
void pwm_dac_init(void);
void PWM_FillDacHalf(uint8_t buffer_index);
void ProcessADCBuffer(uint8_t buffer_index);
float PWM_DAC_Read_Ib_Raw(void);
void PWM_DAC_Apply_High_Low_Duty(uint16_t high_code, uint16_t low_code, uint8_t duty_percent);
void dac_start_constant(uint16_t dac_code);
void dac_set_constant(uint16_t dac_code);
uint8_t dac_start_pwm(void);
void dac_stop_pwm(uint16_t dacx);
uint8_t dac_clear_output(void);

#endif /* PWM_DAC_H */
