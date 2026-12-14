#include "comm.h"
#include "task.h"
#include <string.h>

enum { UART_TELEMETRY_FIELDS = 13, UART_TELEMETRY_PAYLOAD_SIZE = UART_TELEMETRY_FIELDS * sizeof(float) };

uint8_t uart_debug_buff[UART_TELEMETRY_PAYLOAD_SIZE + 4U] = {
    [UART_TELEMETRY_PAYLOAD_SIZE + 2U] = 0x80U,
    [UART_TELEMETRY_PAYLOAD_SIZE + 3U] = 0x7FU
};

void Motor_Load_UART_Tx_Buff(void)
{
    float temp_f[UART_TELEMETRY_FIELDS];

    if (huart1.gState != HAL_UART_STATE_READY)
    {
        return;
    }

    temp_f[0] = pwmdac0.Ib_meas;
    temp_f[1] = (float)pwmdac0.request.duty;
    temp_f[2] = (float)pwmdac0.request.high;
    temp_f[3] = (float)pwmdac0.request.low;
    temp_f[4] = (float)pwmdac0.request.pwmFreq;
    temp_f[5] = (float)pwmdac0.dacx;
    temp_f[6] = (float)sys0.state;
    temp_f[7] = sys0.IbCtrl.Kp;
    temp_f[8] = sys0.IbCtrl.Ki;
    temp_f[9] = sys0.uart_cmd.Ib_ref;
    temp_f[10] = PWM_DAC_Read_Ib_Raw();
    temp_f[11] = sys0.IbCtrl.Kd;
    temp_f[12] = sys0.IbCtrl.tau_f_ms;
    memcpy(uart_debug_buff, temp_f, sizeof(temp_f));
    HAL_UART_Transmit_DMA(&huart1, uart_debug_buff, sizeof(uart_debug_buff));
}

enum { UART_FRAME_OVERHEAD = 4U, UART_VALUE_SIZE = 4U, UART_MAX_PAYLOAD = 16U };

static uint8_t uart_payload_size(uint8_t command)
{
    return (command == '4') ? UART_MAX_PAYLOAD : ((command == '3') ? 2U * UART_VALUE_SIZE : UART_VALUE_SIZE);
}

static int32_t uart_read_int(const uint8_t *data)
{
    int32_t value;

    memcpy(&value, data, sizeof(value));
    return value;
}

static float uart_read_float(const uint8_t *data)
{
    float value;

    memcpy(&value, data, sizeof(value));
    return value;
}

static void uart_apply_dac_pair(const uint8_t *data)
{
    int32_t high_code = uart_read_int(data);
    int32_t low_code = uart_read_int(data + UART_VALUE_SIZE);

    if ((sys0.state == SYSTEM_STATE_READY || sys0.state == SYSTEM_STATE_RUN_OPEN) && low_code >= (int32_t)DAC_MIN && high_code <= (int32_t)DAC_MAX && high_code > low_code)
    {
        sys0.uart_cmd.dac_high = (uint16_t)high_code;
        sys0.uart_cmd.dac_low = (uint16_t)low_code;
        sys0.uart_cmd.pwm_update_pending = 1U;
    }
}

static void uart_apply_pi_pair(float kp_value, float ki_value)
{
    sys0.IbCtrl.Kp = kp_value;
    sys0.IbCtrl.Ki = ki_value;
}

static void uart_apply_pid_gains(const uint8_t *data)
{
    float kp_value = uart_read_float(data);
    float ki_value = uart_read_float(data + UART_VALUE_SIZE);
    float kd_value = uart_read_float(data + 2U * UART_VALUE_SIZE);
    float tau_f_ms = uart_read_float(data + 3U * UART_VALUE_SIZE);

    if ((sys0.state == SYSTEM_STATE_IDLE || sys0.state == SYSTEM_STATE_READY) && kp_value >= 0.0f && kp_value <= 1000.0f && ki_value >= 0.0f && ki_value <= 1000.0f && kd_value >= 0.0f && kd_value <= 1000.0f && tau_f_ms >= 1.0f && tau_f_ms <= 1000.0f)
    {
        uart_apply_pi_pair(kp_value, ki_value);
        sys0.IbCtrl.Kd = kd_value;
        sys0.IbCtrl.tau_f_ms = tau_f_ms;
    }
}

static void uart_apply_mode(int32_t value)
{
    if ((sys0.state == SYSTEM_STATE_IDLE || sys0.state == SYSTEM_STATE_READY) && (value == 0 || value == 1))
    {
        sys0.controlmode = (value == 0) ? PWM_MODE_OPEN_LOOP : PWM_MODE_CLOSED_LOOP;
    }
}

static void uart_apply_current_reference(const uint8_t *data)
{
    float current_ref = uart_read_float(data);

    if (current_ref >= 0.0f && current_ref <= 3.3f)
    {
        sys0.uart_cmd.Ib_ref = current_ref;
    }
}

static void uart_apply_integer_command(uint8_t command, int32_t value)
{
    SystemState_t state = sys0.state;

    switch (command)
    {
        case '0':
            if (state == SYSTEM_STATE_READY && value == 1)
            {
                sys0.uart_cmd.shutdown_request = 1U;
            }
            break;
        case '1':
            if (state == SYSTEM_STATE_READY && value == 1)
            {
                sys0.uart_cmd.run_request = 1U;
            }
            else if ((state == SYSTEM_STATE_RUN_OPEN || state == SYSTEM_STATE_RUN_CLOSED) && value == 0)
            {
                sys0.uart_cmd.run_request = 0U;
            }
            break;
        case '2':
            if (value == 0 || value == 1)
            {
                sys0.uart_cmd.ignition_request = (uint8_t)value;
            }
            break;
        case '5':
            if ((state == SYSTEM_STATE_READY || state == SYSTEM_STATE_RUN_OPEN) && value >= 0 && value <= 100)
            {
                sys0.uart_cmd.duty = (uint8_t)value;
                sys0.uart_cmd.pwm_update_pending = 1U;
            }
            break;
        case '6':
            if (state == SYSTEM_STATE_READY && value >= (int32_t)DAC_MIN && value <= (int32_t)DAC_MAX)
            {
                sys0.uart_cmd.dacx = (uint16_t)value;
                sys0.uart_cmd.dac_update_pending = 1U;
            }
            break;
        case '7':
            uart_apply_mode(value);
            break;
        case '9':
            if ((state == SYSTEM_STATE_READY || state == SYSTEM_STATE_IDLE) && value >= (int32_t)PWM_MINFREQ && value <= (int32_t)PWM_MAXFREQ)
            {
                sys0.uart_cmd.pwmFreq = (uint16_t)value;
                sys0.uart_cmd.pwm_freq_pending = 1U;
            }
            break;
        default:
            break;
    }
}

static void uart_apply_command(uint8_t command, const uint8_t *data)
{
    switch (command)
    {
        case '3':
            uart_apply_dac_pair(data);
            break;
        case '4':
            uart_apply_pid_gains(data);
            break;
        case '8':
            uart_apply_current_reference(data);
            break;
        default:
            uart_apply_integer_command(command, uart_read_int(data));
            break;
    }
}

void Motor_UART_Rx_Push(const uint8_t *data, uint16_t size)
{
    uint16_t write_index = sys0.uart_rx.write_index;
    uint16_t available = (sys0.uart_rx.read_index + UART_BUFFER_SIZE - write_index - 1U) % UART_BUFFER_SIZE;
    uint16_t index;

    if (sys0.uart_rx.overflow != 0U || size > available)
    {
        sys0.uart_rx.overflow = 1U;
        return;
    }
    for (index = 0U; index < size; index++)
    {
        sys0.uart_rx.buffer[(write_index + index) % UART_BUFFER_SIZE] = data[index];
    }
    sys0.uart_rx.write_index = (write_index + size) % UART_BUFFER_SIZE;
}

void Motor_UART_Rx_Data_Decoding(void)
{
    uint16_t read_index = sys0.uart_rx.read_index;
    uint16_t available = (sys0.uart_rx.write_index + UART_BUFFER_SIZE - read_index) % UART_BUFFER_SIZE;
    uint8_t Frame_data[UART_MAX_PAYLOAD];
    uint8_t command;
    uint8_t payload_size;
    uint8_t frame_size;
    uint8_t index;

    if (sys0.uart_rx.overflow != 0U)
    {
        sys0.uart_rx.read_index = sys0.uart_rx.write_index;
        sys0.uart_rx.overflow = 0U;
        return;
    }
    while (available >= 3U)
    {
        command = sys0.uart_rx.buffer[(read_index + 1U) % UART_BUFFER_SIZE];
        if (sys0.uart_rx.buffer[read_index] == 'P' && command >= '0' && command <= '9' && sys0.uart_rx.buffer[(read_index + 2U) % UART_BUFFER_SIZE] == '=')
        {
            payload_size = uart_payload_size(command);
            frame_size = UART_FRAME_OVERHEAD + payload_size;
            if (available < frame_size)
            {
                break;
            }
            if (sys0.uart_rx.buffer[(read_index + frame_size - 1U) % UART_BUFFER_SIZE] == '\n')
            {
                for (index = 0U; index < payload_size; index++)
                {
                    Frame_data[index] = sys0.uart_rx.buffer[(read_index + 3U + index) % UART_BUFFER_SIZE];
                }
                sys0.uart_rx.read_index = (read_index + frame_size) % UART_BUFFER_SIZE;
                uart_apply_command(command, Frame_data);
                return;
            }
        }
        read_index = (read_index + 1U) % UART_BUFFER_SIZE;
        available--;
    }
    sys0.uart_rx.read_index = read_index;
}
