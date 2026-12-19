/**
 ******************************************************************************
 * @file           : f2t_port.c
 * @brief          : flash2txt 移植层实现模板（STM32F103 + HAL 库示例）
 *
 * ============================================================================
 * ★★★ 这是整个库唯一需要你修改的文件 —— 换板子只看这里 ★★★
 * ============================================================================
 * 【本文件的作用】把 f2t_port.h 声明的 5 个接口函数，用你板子的具体外设实现：
 *   1) F2T_Port_SPI_Xfer  —— SPI 收发 1 字节
 *   2) F2T_Port_CS_Low/High —— Flash 片选
 *   3) F2T_Port_GetChar   —— 从命令串口收 1 字节（非阻塞）
 *   4) F2T_Port_Printf    —— 格式化输出到命令串口
 *
 * 【当前模板针对的硬件】（就是你已验证过的那块板子）
 *   MCU    : STM32F103C8T6
 *   Flash  : SST25VF016B，SPI2，CS=PB12
 *   SPI2   : SCK=PB13, MISO=PB14, MOSI=PB15, Mode3, 2MHz
 *   串口   : USART1，TX=PA9, RX=PA10, 115200-8N1（命令通道 + printf）
 *   句柄   : hspi2 / huart1 由你的 CubeMX 工程定义在 main.c
 *
 * 【如何移植到别的板子】只需改下面【用户配置区】的引脚/句柄，以及 5 个函数体：
 *   - 换 SPI 号：改 F2T_PORT_SPI_HANDLE 指向的句柄
 *   - 换 CS 引脚：改 F2T_PORT_CS_PORT / F2T_PORT_CS_PIN
 *   - 换命令串口：改 F2T_PORT_UART_HANDLE 指向的句柄
 *   - 不用 HAL 库：把 HAL_SPI_TransmitReceive / HAL_GPIO_WritePin /
 *     HAL_UART_Receive 换成你平台的等价函数即可（标准库、寄存器、Arduino 都行）
 * 库核心（flash2txt.c / f2t_flash.c）一个字都不用改。
 *
 * 【一个容易踩的坑】F2T_Port_GetChar 必须"非阻塞或极短超时"。因为 F2T_Poll
 * 放在 while(1) 里高频调用，若这里阻塞太久会拖慢主循环。模板用 2ms 超时。
 * ============================================================================
 */

#include "f2t_port.h"
#include <stdio.h>       /* vsnprintf 声明 */
#include "main.h"        /* 本移植层依赖 HAL：SPI_HandleTypeDef / UART_HandleTypeDef / GPIO */

/* ============================================================================
 * 【用户配置区】换板子时主要改这里
 * ============================================================================ */

/* 这两个句柄在你的 main.c 里由 CubeMX 生成（extern 声明后此处引用） */
extern SPI_HandleTypeDef  hspi2;
extern UART_HandleTypeDef huart1;

/* Flash 片选 CS 引脚：当前是 PB12 */
#define F2T_PORT_CS_PORT    GPIOB
#define F2T_PORT_CS_PIN     GPIO_PIN_12

/* 命令串口接收超时（毫秒）：越短主循环越流畅，但太短可能漏字节。2ms 经验值 */
#define F2T_PORT_RX_TIMEOUT  2

/* ============================================================================
 * 5 个接口函数实现
 * ============================================================================ */

/**
 * @brief  SPI 全双工收发 1 字节
 * 用 HAL 的阻塞式传输：把 byte 从 MOSI 发出，同时把 MISO 采到的字节返回。
 * 超时 100ms（115200 串口下 1 字节才 87us，100ms 绰绰有余）。
 */
uint8_t F2T_Port_SPI_Xfer(uint8_t byte)
{
  uint8_t ret = 0;
  HAL_SPI_TransmitReceive(&hspi2, &byte, &ret, 1, 100);
  return ret;
}

/** @brief 拉低 Flash 片选 CS（选中芯片，开始一次 SPI 事务） */
void F2T_Port_CS_Low(void)
{
  HAL_GPIO_WritePin(F2T_PORT_CS_PORT, F2T_PORT_CS_PIN, GPIO_PIN_RESET);
}

/** @brief 拉高 Flash 片选 CS（释放芯片，结束一次 SPI 事务） */
void F2T_Port_CS_High(void)
{
  HAL_GPIO_WritePin(F2T_PORT_CS_PORT, F2T_PORT_CS_PIN, GPIO_PIN_SET);
}

/**
 * @brief  从命令串口非阻塞取 1 个字符
 * @retval 1=读到 1 字节；0=暂时无数据
 * @note   用短超时（2ms）的 HAL_UART_Receive 实现"准非阻塞"。
 *         若你的平台有环形缓冲 + 中断接收，可改成从缓冲取，彻底零阻塞。
 */
int F2T_Port_GetChar(uint8_t *ch)
{
  return (HAL_UART_Receive(&huart1, ch, 1, F2T_PORT_RX_TIMEOUT) == HAL_OK) ? 1 : 0;
}

/**
 * @brief  格式化输出到命令串口
 * @note   这里用 vsnprintf 格式化到局部缓冲，再逐字节 HAL_UART_Transmit 发出。
 *         这样【不依赖 printf 重定向】，移植到任何平台只需替换发送那一行。
 *
 *         缓冲 700 字节的考虑：最长一次输出是 R 命令回传 340 字节 hex = 680 字符，
 *         加上 "OK " 前缀和 \r\n，700 足够。如果你的 F2T_DATA_MAX 更大，相应调大。
 *
 *         【AC5 + MicroLIB】vsnprintf 在 MicroLIB 下可用，无需额外配置。
 *         若编译报 vsnprintf 未定义，可改用 sprintf（把可变参数版本换成固定格式）。
 */
void F2T_Port_Printf(const char *fmt, ...)
{
  char buf[700];
  va_list ap;
  int n;

  va_start(ap, fmt);
  n = vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);

  if (n > 0)
  {
    /* 若格式化结果超过缓冲，按缓冲长度截断发送，避免越界 */
    uint32_t len = (n < (int)sizeof(buf)) ? (uint32_t)n : (uint32_t)sizeof(buf);
    HAL_UART_Transmit(&huart1, (uint8_t *)buf, len, 1000);
  }
}
