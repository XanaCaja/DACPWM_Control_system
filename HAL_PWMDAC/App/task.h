#ifndef TASK_H
#define TASK_H

#include "pwm_dac.h"
#include "pi_controller.h"
#include "comm.h"
#include "appmath.h"

#define IGNITION_WAIT_TICKS     100U
#define IGNITION_PULSE_TICKS    10U

/**
 * @brief 系统运行状态
 */
typedef enum
{
    SYSTEM_STATE_IDLE = 0U,
    SYSTEM_STATE_IGNITING,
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
    uint16_t pwmFreq;
    uint16_t dac_high;
    uint16_t dac_low;
    uint8_t duty;   /*占空比*/

    uint16_t dacx;  /*直出*/
    float Ib_ref;   /*参考电流*/

    uint8_t run_request; /*运行请求标志*/
    uint8_t ignition_request; /*停止请求标志*/
    uint8_t shutdown_request;
    uint8_t pwm_update_pending; /* 检查数据是否应该更新标志 */
    uint8_t pwm_freq_pending; /* PWM频率更新标志 */
    uint8_t dac_update_pending; /* DAC数据更新标志 */
} UartCmd_t;

/* 系统状态机内部数据 */
typedef struct
{
    SystemState_t state;    /* 状态机 */
    SysControlMode_t controlmode;   /* 开闭环控制模式 */
    uint16_t ignition_tick_count;   /* 点火等待计数 */
    uint8_t initialized;
    PI_Controller_t IbCtrl; /* 电流闭环PI控制器 */
    
    UartRx_t uart_rx;   /* UART接收缓冲区 */
    UartCmd_t uart_cmd; /* UART命令数据 */
    
} SysControl_t;


extern volatile SysControl_t sys0;


void BSP_init(void);
void Medium_Frequency_Task(void);
void Motor_UART_Command_Process(uint8_t parameter_id, float value);

#endif /* TASK_H */
