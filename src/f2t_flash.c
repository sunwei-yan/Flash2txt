/**
 ******************************************************************************
 * @file           : f2t_flash.c
 * @brief          : flash2txt 的 SPI NOR Flash 驱动实现（面向 SST25VF016B）
 *
 * ============================================================================
 * 【通用通信模型】所有操作都遵循同一套路：
 *   1) CS 拉低（选中芯片，开启事务）  -> F2T_Port_CS_Low()
 *   2) 发 1 字节命令码
 *   3) 视命令需要发 3 字节地址 + 数据
 *   4) CS 拉高（结束事务）            -> F2T_Port_CS_High()
 * SPI 全双工：发一个字节的同时收到一个字节，读数据时发哑字节 0xFF 换回数据。
 *
 * 【为什么每条写/擦除后要等 Busy】
 * 擦除和编程不是瞬间完成的：CS 拉高后芯片进入内部忙状态（毫秒级），期间忽略
 * 一切新命令。所以每条写/擦命令后都必须轮询状态寄存器 WIP 位，等忙位清零。
 *
 * 【与本库其它文件的耦合】本文件通过 f2t_port.h 的 F2T_Port_SPI_Xfer / CS_Low /
 * CS_High 操作硬件，不 include main.h、不引用 hspi2，因此可移植。
 * ============================================================================
 */

#include "f2t_flash.h"   /* 命令码、API 声明 */
#include "f2t_port.h"    /* 硬件接口：F2T_Port_SPI_Xfer / CS_Low / CS_High */

/* 用简短的本地宏转接 port 接口，让下面代码接近原始驱动的写法、便于对照 */
#define SPI_SWAP(byte)   F2T_Port_SPI_Xfer(byte)
#define CS_LOW()         F2T_Port_CS_Low()
#define CS_HIGH()        F2T_Port_CS_High()

/**
 * @brief  写使能（Write Enable）
 * @details 发 WREN(0x06) 置位 WEL。NOR Flash 每次写入后 WEL 会自动清零，
 *          因此【每一次】擦除或编程前都必须重新发 WREN，否则芯片拒绝执行。
 *          WREN 本身只是"允许写"，并不真正写入数据。
 */
void F2T_Flash_WriteEnable(void)
{
  CS_LOW();
  SPI_SWAP(SST_CMD_WREN);
  CS_HIGH();
}

/**
 * @brief  写禁止 / 退出 AAI 连续编程模式
 * @details 发 WRDI(0x04) 清除 WEL。SST 上该命令还用于退出 AAI 模式。
 *          当前驱动用逐字节编程、未启用 AAI，保留此函数以备扩展。
 */
void F2T_Flash_WriteDisable(void)
{
  CS_LOW();
  SPI_SWAP(SST_CMD_WRDI);
  CS_HIGH();
  F2T_Flash_WaitBusy();
}

/**
 * @brief  等待芯片内部操作完成（轮询 WIP 忙位）
 * @details 循环读状态寄存器（RDSR=0x05 再读回 1 字节），检查 bit0：
 *          bit0=1（WIP=1）芯片忙，继续等；bit0=0 操作完成，退出。
 *          用 do-while（先读后判）能第一时间捕捉"忙变闲"的瞬间，不过度等待。
 *
 *          状态寄存器位定义（SST25VF016B）：
 *            bit0=WIP 忙标志；bit1=WEL 写使能；bit2~4=BP[2:0] 块写保护
 */
void F2T_Flash_WaitBusy(void)
{
  uint8_t sta;
  do
  {
    CS_LOW();
    SPI_SWAP(SST_CMD_RDSR);   /* 发读状态寄存器命令 */
    sta = SPI_SWAP(0xFF);     /* 发哑字节，读回状态寄存器值 */
    CS_HIGH();
  } while (sta & 0x01);      /* bit0(WIP)=1 就继续等 */
}

/**
 * @brief  写状态寄存器：清除 BP 写保护位，解锁整片 Flash（SST 专用流程）
 * @param  sr 要写入的值；0x00 表示 BP[2:0]=000，取消所有写保护
 * @details SST25VF016B 上电后 BP2/BP1/BP0 默认为 1（状态寄存器读到 0x1C），
 *          整片写保护，擦除/编程全部被忽略。普通 Flash 直接发 WRSR(0x01)+值
 *          即可，但 SST 要求在 WRSR 之前先发 EWSR(0x50)"允许写状态寄存器"。
 *
 *          完整时序：WREN -> EWSR -> WRSR+数据 -> CS拉高 -> WaitBusy
 *          （WREN/EWSR/WRSR 是三次独立 CS 事务，SST 数据手册规定顺序）
 */
void F2T_Flash_WriteStatusReg(uint8_t sr)
{
  F2T_Flash_WriteEnable();          /* 第1步：WREN */

  CS_LOW();                         /* 第2步：EWSR(0x50)，SST 特有 */
  SPI_SWAP(SST_CMD_EWSR);
  CS_HIGH();

  CS_LOW();                         /* 第3步：WRSR(0x01) + 数据字节 */
  SPI_SWAP(SST_CMD_WRSR);
  SPI_SWAP(sr);                     /* 传 0x00 清 BP 位，整片解锁 */
  CS_HIGH();

  F2T_Flash_WaitBusy();             /* 第4步：等写入完成 */
}

/**
 * @brief  读取 JEDEC ID，确认芯片真实型号
 * @param  id_buf 输出缓冲区，长度至少 3，依次存制造商ID/系列/型号
 * @details 时序：CS拉低 -> 0x9F -> 连续读 3 字节 -> CS拉高。
 *          本芯片应读出 BF 25 41。读 ID 是排查"芯片是不是标称型号"最直接的手段。
 */
void F2T_Flash_ReadJedecID(uint8_t *id_buf)
{
  CS_LOW();
  SPI_SWAP(SST_CMD_JEDEC_ID);
  id_buf[0] = SPI_SWAP(0xFF);   /* 制造商 BF(SST) */
  id_buf[1] = SPI_SWAP(0xFF);   /* 系列 25 */
  id_buf[2] = SPI_SWAP(0xFF);   /* 型号 41(SST25VF016B) */
  CS_HIGH();
}

/**
 * @brief  擦除指定地址所在的 4KB 扇区
 * @param  addr 扇区内任意地址（24 位，高字节在前发送）
 * @details NOR Flash 编程只能把 bit 从 1 变 0，不能反过来；写入前必须先把目标
 *          区域擦回全 1（0xFF）。擦除的最小单位是 4KB 扇区。
 *          时序：WREN -> CS拉低 -> 0x20+3字节地址 -> CS拉高 -> WaitBusy
 */
void F2T_Flash_SectorErase(uint32_t addr)
{
  F2T_Flash_WriteEnable();
  CS_LOW();
  SPI_SWAP(SST_CMD_SECTOR_ERASE);
  SPI_SWAP((addr >> 16) & 0xFF);   /* 地址高字节 A23~A16 */
  SPI_SWAP((addr >> 8)  & 0xFF);   /* 地址中字节 A15~A8 */
  SPI_SWAP(addr & 0xFF);           /* 地址低字节 A7~A0 */
  CS_HIGH();
  F2T_Flash_WaitBusy();            /* 擦除较慢，必须等完成 */
}

/**
 * @brief  从 addr 开始写入 len 字节数据（逐字节 Byte-Program）
 * @param  addr 起始地址（24 位）
 * @param  buf  待写入数据缓冲区
 * @param  len  写入字节数
 * @details ★这是整个驱动最关键的实现点★
 *          SST25VF016B 的 0x02 是 Byte-Program（单字节编程），一条命令只接受
 *          1 个数据字节，不支持 W25Q64 那种"0x02 + 连续 256 字节"的页写。
 *          早期按页写发 13 字节，SST 只编程第一个、丢弃其余，读回全 FF。
 *
 *          本实现对每个字节完整走一遍：
 *            WREN -> CS拉低 -> 0x02 + 3字节地址 + 1字节数据 -> CS拉高 -> WaitBusy
 *          然后 addr++ 处理下一个。每字节重新 WREN 是因为 WEL 写完自动清零；
 *          每字节等 Busy 是因为编程期间芯片忙、不接收新命令。
 *
 *          优点：可靠（用的是诊断验证成功的单字节编程路径）；
 *          缺点：较慢（每字节都有命令事务和忙等待开销）。写大量数据可改用
 *          AAI(0xAD，一次 2 字节、地址自动+2)提速，当前小数据用逐字节足够。
 */
void F2T_Flash_Write(uint32_t addr, const uint8_t *buf, uint16_t len)
{
  uint16_t i;
  for (i = 0; i < len; i++)
  {
    F2T_Flash_WriteEnable();        /* 每字节前都重新写使能 */

    CS_LOW();
    SPI_SWAP(SST_CMD_BYTE_PROG);    /* 0x02：SST 上是单字节编程 */
    SPI_SWAP((addr >> 16) & 0xFF);  /* 地址高字节 */
    SPI_SWAP((addr >> 8)  & 0xFF);  /* 地址中字节 */
    SPI_SWAP(addr & 0xFF);          /* 地址低字节 */
    SPI_SWAP(buf[i]);               /* 仅写 1 字节数据！ */
    CS_HIGH();

    F2T_Flash_WaitBusy();           /* 等这一字节编程完成 */
    addr++;                         /* 地址递增 */
  }
}

/**
 * @brief  从 addr 开始连续读取 len 字节数据
 * @param  addr 起始地址（24 位）
 * @param  buf  存放读出数据的缓冲区
 * @param  len  读取字节数
 * @details 时序：CS拉低 -> 0x03 + 3字节起始地址 -> 连续发 len 个哑字节 0xFF
 *          （每发一个就从 MISO 换回一个数据字节）-> CS拉高。
 *          读操作不需要 WREN（读永远允许），地址只发一次，芯片自动递增地址。
 */
void F2T_Flash_Read(uint32_t addr, uint8_t *buf, uint16_t len)
{
  uint16_t i;
  CS_LOW();
  SPI_SWAP(SST_CMD_READ_DATA);
  SPI_SWAP((addr >> 16) & 0xFF);    /* 起始地址高字节 */
  SPI_SWAP((addr >> 8)  & 0xFF);    /* 起始地址中字节 */
  SPI_SWAP(addr & 0xFF);            /* 起始地址低字节 */

  for (i = 0; i < len; i++)
  {
    buf[i] = SPI_SWAP(0xFF);        /* 发哑字节"换"回一个数据字节 */
  }
  CS_HIGH();
}
