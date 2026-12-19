/**
 ******************************************************************************
 * @file           : f2t_flash.h
 * @brief          : flash2txt 的 SPI NOR Flash 驱动头文件
 *
 * ============================================================================
 * 【一、驱动面向的芯片】
 * ----------------------------------------------------------------------------
 * 本驱动面向 SST25VF016B（JEDEC ID = BF 25 41，16Mbit = 2MB，512 个 4KB 扇区）。
 *
 * 【历史遗留：为什么命令宏叫 SST_CMD_ 但函数叫 F2T_Flash_】
 * 原始项目曾误以为芯片是华邦 W25Q64，按页写方式一直写不进去。查 JEDEC ID 后
 * 确认是 SST25VF016B，两者对 0x02 命令的理解完全不同：
 *   · W25Q64      ：0x02 = 页编程，一条命令可连写最多 256 字节；
 *   · SST25VF016B ：0x02 = 字节编程，一条命令【只能写 1 字节】。
 * 所以本驱动用逐字节编程实现写入，命令宏用 SST_CMD_ 前缀明确芯片身份。
 *
 * ============================================================================
 * 【二、本头文件相比原始 w25q64.h 的改动（为了可移植）】
 * ----------------------------------------------------------------------------
 *   1) 不再 include "main.h"：只依赖 <stdint.h>，与具体 MCU 工程解耦；
 *   2) 删除了写死 PB12 的 CS 宏：片选操作改由 f2t_port.h 的 F2T_Port_CS_Low/High
 *      接口完成，换引脚只需改移植层；
 *   3) 函数前缀从 W25Q_ 改为 F2T_Flash_，语义更清晰。
 *
 * 详细的芯片背景、时序说明见各函数在 f2t_flash.c 中的注释。
 ******************************************************************************
 */

#ifndef __F2T_FLASH_H
#define __F2T_FLASH_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * SST25VF016B 命令码（Opcode）
 * 每条命令都是"先发 1 字节命令码，再按需跟地址/数据"的格式
 * ============================================================================ */
#define SST_CMD_JEDEC_ID     0x9F     /* 读 JEDEC ID，返回 3 字节 (BF 25 41) */
#define SST_CMD_WREN         0x06     /* 写使能：任何擦除/编程前必须先发，否则被拒 */
#define SST_CMD_WRDI         0x04     /* 写禁止 / 退出 AAI 连续编程模式 */
#define SST_CMD_RDSR         0x05     /* 读状态寄存器：bit0=WIP忙, bit1=WEL, bit2~4=BP保护 */
#define SST_CMD_EWSR         0x50     /* 使能写状态寄存器【SST特有】：WRSR 前必须先发 */
#define SST_CMD_WRSR         0x01     /* 写状态寄存器：跟 1 字节，用于清 BP 写保护位 */
#define SST_CMD_SECTOR_ERASE 0x20     /* 4KB 扇区擦除：跟 3 字节地址 */
#define SST_CMD_BYTE_PROG    0x02     /* 字节编程：跟 3 字节地址 + 1 字节数据（只写1字节） */
#define SST_CMD_AAI          0xAD     /* AAI 字编程：一次 2 字节、地址自动+2（本驱动未启用） */
#define SST_CMD_READ_DATA    0x03     /* 读数据：跟 3 字节起始地址，随后连续读出 */

/* ============================================================================
 * 对外 API 函数声明
 * ============================================================================ */

/** @brief 等待芯片内部写/擦除完成（轮询状态寄存器 WIP 位，直到忙位清零） */
void F2T_Flash_WaitBusy(void);

/** @brief 发送 WREN(0x06)，置位写使能位 WEL。所有写/擦除前必须先调用 */
void F2T_Flash_WriteEnable(void);

/** @brief 发送 WRDI(0x04)，禁止写入 / 退出 AAI 模式 */
void F2T_Flash_WriteDisable(void);

/**
 * @brief  写状态寄存器，清除 BP[2:0] 块写保护位（解锁整片 Flash）
 * @param  sr 要写入的值；传 0x00 表示清除所有写保护
 * @note   SST 专用流程：WREN -> EWSR(0x50) -> WRSR(0x01)+值 -> WaitBusy。
 *         上电后 BP 位默认为 1（整片保护），不解锁则擦除/写入全部无效。
 */
void F2T_Flash_WriteStatusReg(uint8_t sr);

/**
 * @brief  读取 3 字节 JEDEC ID，用于确认芯片型号
 * @param  id_buf 长度至少 3 的输出缓冲区，依次存入 BF、25、41
 */
void F2T_Flash_ReadJedecID(uint8_t *id_buf);

/**
 * @brief  擦除指定地址所在的 4KB 扇区（擦除后该扇区全为 0xFF）
 * @param  addr 扇区内任意地址
 * @note   NOR Flash 只能把 1 编程为 0，写入前必须先擦除把字节恢复成 0xFF
 */
void F2T_Flash_SectorErase(uint32_t addr);

/**
 * @brief  从 addr 开始写入 len 字节数据
 * @param  addr 起始地址（24 位）
 * @param  buf  待写入数据缓冲区
 * @param  len  写入字节数
 * @note   【关键实现】虽然原名叫 PageWrite，但内部是【逐字节 Byte-Program】：
 *         每个字节都单独走 WREN -> 0x02+地址+数据 -> WaitBusy。因为 SST25VF016B
 *         的 0x02 一次只能写 1 字节，不能像 W25Q64 那样连写。
 */
void F2T_Flash_Write(uint32_t addr, const uint8_t *buf, uint16_t len);

/**
 * @brief  从 addr 开始连续读取 len 字节数据
 * @param  addr 起始地址（24 位）
 * @param  buf  存放读出数据的缓冲区
 * @param  len  读取字节数
 * @note   流程：CS拉低 -> 0x03 + 3字节地址 -> 连续发 len 个 0xFF 换回数据 -> CS拉高
 */
void F2T_Flash_Read(uint32_t addr, uint8_t *buf, uint16_t len);

#ifdef __cplusplus
}
#endif

#endif /* __F2T_FLASH_H */
