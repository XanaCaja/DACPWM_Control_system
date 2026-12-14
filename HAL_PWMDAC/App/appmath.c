#include "appmath.h"

/**
 * @brief 对浮点数进行上下限约束
 * @param x 输入值
 * @param min 最小值
 * @param max 最大值
 * @return 限幅后的数值
 */
float Value_Limit_f(float x, float min, float max)
{
    if (x < min)
    {
        x = min;
    }
    else if (x > max)
    {
        x = max;
    }

    return x;
}

/**
 * @brief 对无符号16位整数进行上下限约束
 * @param x 输入值
 * @param min 最小值
 * @param max 最大值
 * @return 限幅后的数值
 */
uint16_t Value_Limit_U16(uint16_t x, uint16_t min, uint16_t max)
{
    if (x < min)
    {
        x = min;
    }
    else if (x > max)
    {
        x = max;
    }

    return x;
}
