#include "pi_controller.h"
#include "appmath.h"

/**
 * @brief 清零 PID 控制器动态状态
 * @param pi PI控制器实例
 */
void PI_Reset(PI_Controller_t *pi)
{
    pi->ref = 0.0f;
    pi->fbk = 0.0f;
    pi->last_error = 0.0f;
    pi->output = 0.0f;
    pi->integral = 0.0f;
    pi->saturated = 0U;
    pi->last_feedback = 0.0f;
    pi->filtered_slope = 0.0f;
}

static float PID_Update_Measurement_Derivative(PI_Controller_t *pi)
{
    float tau_f = pi->tau_f_ms * 0.001f;

    pi->filtered_slope = (tau_f * pi->filtered_slope + (pi->fbk - pi->last_feedback)) / (tau_f + pi->Ts);
    pi->last_feedback = pi->fbk;
    return -pi->Kd * pi->filtered_slope;
}

/**
 * @brief 根据当前设定值和反馈值更新一次 PID 输出
 * @param pi PI控制器实例
 */
void PI_Update(PI_Controller_t *pi)
{
    float error;
    float proportional;
    float integralNew;
    float outputBeforeLimit;
    float output;

    error = pi->ref - pi->fbk;
    proportional = pi->Kp * error;
    integralNew = pi->integral + pi->Ki * pi->Ts * error;
    outputBeforeLimit = proportional + integralNew + PID_Update_Measurement_Derivative(pi);
    output = Value_Limit_f(outputBeforeLimit, pi->out_min, pi->out_max);

    /**
     * @note 输出饱和且积分会加深饱和时暂停积分。
     */
    if ((outputBeforeLimit > pi->out_max) && (error > 0.0f))
    {
        integralNew = pi->integral;
    }
    else if ((outputBeforeLimit < pi->out_min) && (error < 0.0f))
    {
        integralNew = pi->integral;
    }

    pi->last_error = error;
    pi->integral = integralNew;
    pi->output = output;
    pi->saturated = (uint8_t)(output != outputBeforeLimit);
}

/**
 * @brief 根据期望初始输出预置积分项
 * @param pi PI控制器实例
 * @param desiredOutput 期望初始输出
 */
void PI_Preload(PI_Controller_t *pi, float desiredOutput)
{
    float error;

    error = pi->ref - pi->fbk;
    desiredOutput = Value_Limit_f(desiredOutput, pi->out_min, pi->out_max);
    pi->integral = desiredOutput - pi->Kp * error;
    pi->last_feedback = pi->fbk;
    pi->filtered_slope = 0.0f;
    pi->last_error = error;
    pi->output = desiredOutput;
    pi->saturated = 0U;
}
