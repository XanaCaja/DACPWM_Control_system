#ifndef UART_COMM_FUNC_H
#define UART_COMM_FUNC_H

#include "usart.h"
#include <stdint.h>

#define UART_BUFFER_SIZE    256U

/**
 * @brief 串口DMA接收缓冲及解析状态
 */
typedef struct
{
    uint8_t buffer[UART_BUFFER_SIZE];
    volatile uint16_t read_index;
    volatile uint16_t write_index;
    volatile uint8_t overflow;
} UartRx_t;

void Motor_Load_UART_Tx_Buff(void);
void Motor_UART_Rx_Push(const uint8_t *data, uint16_t size);
void Motor_UART_Rx_Data_Decoding(void);

#endif /* UART_COMM_FUNC_H */
