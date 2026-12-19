/**
 ******************************************************************************
 * @file           : main.c
 * @brief          : flash2txt 库集成示例（基于 STM32F103 + CubeMX HAL）
 *
 * ============================================================================
 * 【这个文件演示什么】
 * 把 flash2txt 库集成到一个工程有多简单——本质上只有 3 件事：
 *   1) 把库的 inc/ 加入头文件路径，把 src/ 下的 .c 加入编译；
 *   2) 像平常一样初始化串口、SPI、GPIO（CubeMX 生成的那些 MX_xxx_Init）；
 *   3) 调用 F2T_Init() 一次，然后在 while(1) 里不停调 F2T_Poll()。
 *
 * 你会发现：main.c 里【没有任何 Flash 读写代码、没有命令解析代码】——这些
 * 全在库里。换板子时本文件基本不动，只改 f2t_port.c 的引脚/句柄。
 *
 * 【注意】本文件是一个"示例骨架"，MX_xxx_Init / SystemClock_Config 等函数
 * 由你的 CubeMX 工程提供（原项目的 main.c 里就有完整实现）。如果你是直接在
 * 现有项目里用库，把原 main.c 的 USER CODE 区换成下面这种结构即可。
 * ============================================================================
 */

#include "main.h"          /* 你的工程主头（HAL 库 + 外设函数声明） */
#include "flash2txt.h"     /* ★flash2txt 库对外 API */

/* CubeMX 生成的初始化函数声明（你的工程里已有） */
void SystemClock_Config(void);
static void MX_GPIO_Init(void);
static void MX_USART1_UART_Init(void);
static void MX_SPI2_Init(void);

/* 外设句柄（CubeMX 在 main.c 定义，f2t_port.c 会 extern 引用） */
SPI_HandleTypeDef  hspi2;
UART_HandleTypeDef huart1;

int main(void)
{
  /* ---- 第1步：常规初始化（和你原来的工程完全一样）---- */
  HAL_Init();                  /* HAL 库 + SysTick 1ms 时基 */
  SystemClock_Config();        /* 系统时钟 */
  MX_USART1_UART_Init();       /* USART1：115200-8N1，命令通道 */
  MX_GPIO_Init();              /* GPIO：含 Flash 片选 CS=PB12 */
  MX_SPI2_Init();              /* SPI2：Mode3, 2MHz，驱动 Flash */

  /* ---- 第2步：初始化 flash2txt 库（打印欢迎信息 + JEDEC ID）---- */
  F2T_Init();

  /* ---- 第3步：主循环只做一件事——轮询串口命令 ---- */
  while (1)
  {
    F2T_Poll();                /* 内部 2ms 超时，不会卡死 */
  }
}

/* ============================================================================
 * 【printf 说明 —— 二选一】
 * 库的 f2t_port.c 用 vsnprintf + HAL_UART_Transmit 输出，【不依赖 printf 重定向】。
 * 所以即使你没重定向 printf，库也能正常工作。
 *
 * 但如果你还想自己在别处用 printf 调试，可以按老办法重定向 fputc（AC5+MicroLIB）：
 *
 *   #include <stdio.h>
 *   int fputc(int ch, FILE *f) {
 *     HAL_UART_Transmit(&huart1, (uint8_t *)&ch, 1, 100);
 *     return ch;
 *   }
 *
 * 并且 Keil 工程要勾选 Use MicroLIB（魔术棒 -> Target -> Use MicroLIB），
 * 否则 AC5 下 printf 走 semihosting，fputc 不会被调用、程序还会卡死。
 *
 * 【务必注意】打开 PC 上位机的串口会触发 STM32 复位；若用 USB-TTL 模块，
 * 其 DTR/RTS 接到了复位脚会导致反复复位——上位机已处理（打开后关闭 DTR/RTS），
 * 若用其它串口工具遇到"发命令没反应"，先检查这两个信号。
 * ============================================================================
 */

/* 错误处理：HAL 初始化失败会跳这里，保持原样即可 */
void Error_Handler(void)
{
  __disable_irq();
  while (1) { }
}
