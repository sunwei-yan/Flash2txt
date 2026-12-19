/**
 ******************************************************************************
 * @file           : f2t_port.h
 * @brief          : flash2txt 移植层接口定义（★换板子时重点看这个文件）
 *
 * ============================================================================
 * 【一、这个文件的作用 —— 库与硬件之间的"插座"】
 * ----------------------------------------------------------------------------
 * flash2txt 的库核心（flash2txt.c / f2t_flash.c）不直接操作任何具体外设，
 * 而是调用下面声明的 5 个 F2T_Port_xxx 函数。这些函数就像"插座"，由移植文件
 * f2t_port.c 插上具体实现。这样库核心与 MCU 型号、引脚、HAL/标准库完全解耦。
 *
 * 换板子时要做的，就是在新工程里重新实现这 5 个函数（可复制 src/f2t_port.c
 * 模板再改），而库核心一个字都不用动。
 *
 * ============================================================================
 * 【二、5 个必须实现的接口函数】
 * ----------------------------------------------------------------------------
 *   F2T_Port_SPI_Xfer    SPI 全双工收发 1 字节（Flash 通信的字节管道）
 *   F2T_Port_CS_Low      拉低 Flash 片选（选中芯片）
 *   F2T_Port_CS_High     拉高 Flash 片选（释放芯片）
 *   F2T_Port_GetChar     从命令串口非阻塞取 1 字节
 *   F2T_Port_Printf      格式化输出（printf 重定向到命令串口）
 *
 * ============================================================================
 * 【三、可配置常量 —— 按你的 Flash 芯片和记事本规划修改】
 * ----------------------------------------------------------------------------
 *   容量 / 扇区大小 / 芯片名 / 缓冲区大小 等。默认值针对 SST25VF016B。
 *   如果换了不同容量芯片，改这里的宏即可（上位机 I 命令会读到新值）。
 ******************************************************************************
 */

#ifndef __F2T_PORT_H
#define __F2T_PORT_H

#include <stdint.h>
#include <stdarg.h>      /* 供 F2T_Port_Printf 的可变参数实现使用 */

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 可配置常量（按实际芯片 / 需求修改）
 * ============================================================================ */

/** Flash 总容量（字节）。SST25VF016B = 16Mbit = 2MB = 2097152 字节 */
#ifndef F2T_FLASH_CAPACITY
#define F2T_FLASH_CAPACITY   2097152UL
#endif

/** Flash 扇区大小（字节）。SST25VF016B 为 4KB 扇区 */
#ifndef F2T_SECTOR_SIZE
#define F2T_SECTOR_SIZE      4096
#endif

/** 芯片型号名（开机信息和 I 命令可用，纯字符串） */
#ifndef F2T_CHIP_NAME
#define F2T_CHIP_NAME        "SST25VF016B"
#endif

/** 单行命令接收缓冲大小。要能装下最长的 W 命令：
 *  "W " + 6位地址 + 1空格 + 340字节*2个hex字符 ≈ 688，留余量取 700 */
#ifndef F2T_CMD_BUF_SIZE
#define F2T_CMD_BUF_SIZE     700
#endif

/** 单条 W/R 命令最多处理的字节数。上位机分块大小必须 ≤ 此值 */
#ifndef F2T_DATA_MAX
#define F2T_DATA_MAX         340
#endif

/* ============================================================================
 * 必须实现的硬件接口函数（在 f2t_port.c 中实现）
 * ============================================================================ */

/**
 * @brief  SPI 全双工收发 1 字节
 * @param  byte 要通过 MOSI 发出的字节
 * @retval 本次收发期间从 MISO 收到的字节
 * @note   SPI 是全双工：发 1 字节的同时必收 1 字节。读 Flash 时传哑字节 0xFF，
 *         返回值就是要读的数据。模板实现：HAL_SPI_TransmitReceive。
 */
uint8_t F2T_Port_SPI_Xfer(uint8_t byte);

/**
 * @brief  拉低 Flash 片选 CS（选中芯片，开始一次 SPI 事务）
 * @note   模板实现：HAL_GPIO_WritePin(CS_GPIO, CS_PIN, GPIO_PIN_RESET)
 */
void F2T_Port_CS_Low(void);

/**
 * @brief  拉高 Flash 片选 CS（释放芯片，结束一次 SPI 事务）
 * @note   模板实现：HAL_GPIO_WritePin(CS_GPIO, CS_PIN, GPIO_PIN_SET)
 */
void F2T_Port_CS_High(void);

/**
 * @brief  从命令串口非阻塞取 1 个字符
 * @param  ch 输出参数：读到的字符存入此处
 * @retval 1 = 成功读到 1 字节；0 = 暂时没有数据
 * @note   【必须非阻塞或极短超时】。F2T_Poll 会高频调用它，若阻塞太久会拖慢
 *         主循环。模板实现：HAL_UART_Receive(&huart, ch, 1, 2) == HAL_OK。
 */
int F2T_Port_GetChar(uint8_t *ch);

/**
 * @brief  格式化输出到命令串口（库的所有回应都经由此函数发出）
 * @param  fmt 格式字符串，用法与 printf 相同
 * @note   模板实现：vsnprintf 到缓冲区后逐字节从串口发出，或直接转发给
 *         已重定向的 printf/vprintf。AC5 + MicroLIB 下 vprintf 可用。
 */
void F2T_Port_Printf(const char *fmt, ...);

#ifdef __cplusplus
}
#endif

#endif /* __F2T_PORT_H */
