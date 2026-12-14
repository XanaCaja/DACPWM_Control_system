#ifndef PI_CONTROLLER_H
#define PI_CONTROLLER_H

#include <stdint.h>

/**
 * @brief 带测量微分滤波、输出限幅和抗积分饱和的 PID 控制器
 */
typedef struct
{
    float out_min;
    float out_max;
    float Kp;
    float Ki;
    float Kaw;
    float Ts;
    float last_error;
    float integral;
    float output;
    uint8_t saturated;
    float ref;
    float fbk;
    float Kd;
    float tau_f_ms;
    float last_feedback;
    float filtered_slope;
} PI_Controller_t;

void PI_Reset(PI_Controller_t *pi);
void PI_Update(PI_Controller_t *pi);
void PI_Preload(PI_Controller_t *pi, float desiredOutput);
void PI_TrackOutput(PI_Controller_t *pi, float appliedOutput);

#endif /* PI_CONTROLLER_H */
