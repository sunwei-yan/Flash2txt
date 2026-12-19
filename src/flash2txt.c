/**
 ******************************************************************************
 * @file           : flash2txt.c
 * @brief          : flash2txt 库核心 —— 串口命令解析器（P/I/E/W/R）
 *
 * ============================================================================
 * 【设计思路】下位机只做"透明的 Flash 读写器"，不关心文件格式。
 * PC 上位机发文本命令（以 '\n' 结尾），本模块解析后调用 Flash 驱动执行，
 * 再用 F2T_Port_Printf（已重定向到命令串口）回文本结果。文件格式和交互逻辑
 * 全在 PC 端，以后改界面不用动单片机。
 *
 * 【命令表】addr 用十六进制（如 000000），len 用十进制，数据用 hex 编码：
 *   P                  -> OK PONG                       握手
 *   I                  -> OK CAP=... SEC=...            芯片信息
 *   E <addr>           -> OK                            擦除 addr 所在扇区
 *   W <addr> <hex>     -> OK <n>                        从 addr 写 n 字节
 *   R <addr> <len>     -> OK <hex>                      从 addr 读 len 字节
 *   其它               -> ERR ...                       错误
 *
 * 【为什么用 hex 编码传数据】串口是文本通道，直接发二进制会遇到 0x0A(\n)、
 * 0x00 等控制字符被误当命令边界。转 hex（每字节 2 字符）后全是可打印 ASCII，
 * 绝对可靠，代价是数据量翻倍（对记事本完全可接受）。
 *
 * 【单字符 P/I 立即响应】很多串口助手发送时不带回车（没有"发送新行"选项），
 * 导致纯字母命令永远攒在缓冲区不执行。收到单个 P/p 或 I/i 立即执行，无需回车；
 * 带参数的 E/W/R 仍需 '\n' 结尾（上位机发送时会自动带）。
 *
 * 【与本库其它文件的耦合】只调用 f2t_flash.h 的驱动 API 和 f2t_port.h 的接口，
 * 不 include main.h、不引用 printf/huart1，因此可移植。
 * ============================================================================
 */

#include "flash2txt.h"
#include "f2t_flash.h"
#include "f2t_port.h"

#include <string.h>      /* strlen / strcmp */
#include <stdio.h>       /* sscanf 声明在这里（不是 stdlib.h） */
#include <stdlib.h>      /* 通用工具，保留以备扩展 */

/** 单个 hex 字符转数值 '0'-'F' -> 0~15，非法返回 -1 */
static int hex2val(char c)
{
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

/* 接收缓冲：逐字节攒起来的当前命令行 */
static char     g_rxbuf[F2T_CMD_BUF_SIZE];
static uint16_t g_rxlen = 0;        /* 当前已收到的字符数 */

/**
 * @brief  解析并执行一条完整命令
 * @param  line 以 '\0' 结尾的命令字符串（不含换行符）
 * @details 用 sscanf 按空格拆出命令字和参数。擦除/写入前都先调用
 *          F2T_Flash_WriteStatusReg(0x00) 清 BP 写保护位——因为 SST 芯片可能
 *          在重新上电后恢复写保护，每次操作前解锁最稳妥。
 *
 *          ★注意 sscanf 返回值 = 成功解析的项数★：E 命令解析 2 项(cmd,addr)
 *          应判断 ==2；W 命令 3 项(cmd,addr,hex) 判断 ==3；R 命令 3 项判断 ==3。
 *          早期版本把 E 判成 ==1、W 判成 ==2，导致擦除/写入永远报 ERR——
 *          这是踩过的坑，改代码时务必保持正确。
 */
void F2T_ProcessCommand(char *line)
{
  char cmd[8], hexbuf[F2T_CMD_BUF_SIZE - 20];
  unsigned int addr;
  int len, n, i, hi, lo;
  uint8_t buf[F2T_DATA_MAX];

  /* 去掉行尾可能残留的 \r / \n */
  len = (int)strlen(line);
  while (len > 0 && (line[len-1] == '\r' || line[len-1] == '\n'))
    line[--len] = '\0';
  if (len == 0) return;   /* 空行忽略 */

  cmd[0] = '\0';
  sscanf(line, "%7s", cmd);   /* 取第一个 token 作为命令字 */

  /* ---- P：握手，用于 PC 检测板子是否在线 ---- */
  if (strcmp(cmd, "P") == 0)
  {
    F2T_Port_Printf("OK PONG\r\n");
  }
  /* ---- I：芯片信息，PC 据此知道容量和扇区大小 ---- */
  else if (strcmp(cmd, "I") == 0)
  {
    F2T_Port_Printf("OK CAP=%lu SEC=%d\r\n", F2T_FLASH_CAPACITY, F2T_SECTOR_SIZE);
  }
  /* ---- E：擦除 addr 所在扇区 ---- */
  else if (strcmp(cmd, "E") == 0)
  {
    if (sscanf(line, "%7s %x", cmd, &addr) == 2)   /* 成功解析 2 项 */
    {
      F2T_Flash_WriteStatusReg(0x00);   /* 确保写保护已解除 */
      F2T_Flash_SectorErase(addr);
      F2T_Port_Printf("OK\r\n");
    }
    else F2T_Port_Printf("ERR addr\r\n");
  }
  /* ---- W：从 addr 写入 hex 编码的数据 ---- */
  else if (strcmp(cmd, "W") == 0)
  {
    hexbuf[0] = '\0';
    if (sscanf(line, "%7s %x %679s", cmd, &addr, hexbuf) == 3)   /* 成功解析 3 项 */
    {
      n = (int)strlen(hexbuf) / 2;             /* 2 个 hex 字符 = 1 字节 */
      if (strlen(hexbuf) % 2 != 0) { F2T_Port_Printf("ERR hexlen\r\n"); return; }
      if (n > F2T_DATA_MAX)        { F2T_Port_Printf("ERR tooLong\r\n"); return; }
      /* hex 字符串 -> 字节数组 */
      for (i = 0; i < n; i++)
      {
        hi = hex2val(hexbuf[2*i]);
        lo = hex2val(hexbuf[2*i+1]);
        if (hi < 0 || lo < 0) { F2T_Port_Printf("ERR hex\r\n"); return; }
        buf[i] = (uint8_t)((hi << 4) | lo);
      }
      F2T_Flash_WriteStatusReg(0x00);
      F2T_Flash_Write(addr, buf, (uint16_t)n);
      F2T_Port_Printf("OK %d\r\n", n);
    }
    else F2T_Port_Printf("ERR write\r\n");
  }
  /* ---- R：从 addr 读 len 字节，以 hex 回传 ---- */
  else if (strcmp(cmd, "R") == 0)
  {
    if (sscanf(line, "%7s %x %d", cmd, &addr, &len) == 3)   /* 成功解析 3 项 */
    {
      if (len <= 0 || len > F2T_DATA_MAX) { F2T_Port_Printf("ERR len\r\n"); return; }
      F2T_Flash_Read(addr, buf, (uint16_t)len);
      F2T_Port_Printf("OK ");
      for (i = 0; i < len; i++) F2T_Port_Printf("%02X", buf[i]);  /* 字节 -> 大写 hex */
      F2T_Port_Printf("\r\n");
    }
    else F2T_Port_Printf("ERR read\r\n");
  }
  else
  {
    F2T_Port_Printf("ERR unknown\r\n");
  }
}

/**
 * @brief  初始化库：打印欢迎横幅和 JEDEC ID，清空接收缓冲
 * @note   必须在串口/SPI/GPIO 初始化后调用。JEDEC ID 用于开机自检——
 *         上位机连上串口后看到 "BF 25 41" 即确认芯片和 SPI 通信正常。
 */
void F2T_Init(void)
{
  uint8_t id[3];
  g_rxlen = 0;

  F2T_Port_Printf("\r\n===== Flash Notepad CLI %s =====\r\n", F2T_VERSION);
  F2T_Flash_ReadJedecID(id);
  F2T_Port_Printf("JEDEC ID: %02X %02X %02X\r\n", id[0], id[1], id[2]);
  F2T_Port_Printf("Chip: %s  Cap: %lu B  Sector: %d B\r\n",
                  F2T_CHIP_NAME, F2T_FLASH_CAPACITY, F2T_SECTOR_SIZE);
  F2T_Port_Printf("Ready. Send P to ping.\r\n");
}

/**
 * @brief  轮询处理串口命令：从串口取字符，攒够一行就解析执行
 * @details 通过 F2T_Port_GetChar 非阻塞取字符（模板里 2ms 超时），每轮取 1 字节：
 *            - '\n'：一行结束，交给 F2T_ProcessCommand 处理并清空缓冲；
 *            - '\r'：忽略（兼容 \r\n 结尾）；
 *            - 单个 P/p/I/i 且缓冲为空：立即执行（小写转大写），不要求回车；
 *            - 其它：塞进 g_rxbuf 攒着，等 '\n' 结束（E/W/R 带参数命令）。
 *
 *          为什么单字符 P/I 要立即执行：早期只认 '\n' 结尾，用户用普通串口助手
 *          发一个不带回车的 'P' 时，字符一直攒在缓冲区永不执行，表现为"发 P 没
 *          反应"。现在特判解决，兼容各类串口助手。
 */
void F2T_Poll(void)
{
  uint8_t ch;
  if (F2T_Port_GetChar(&ch) == 1)
  {
    if (ch == '\n')
    {
      g_rxbuf[g_rxlen] = '\0';
      if (g_rxlen > 0) F2T_ProcessCommand(g_rxbuf);
      g_rxlen = 0;
    }
    else if (ch == '\r')
    {
      /* 忽略回车符，等换行符 */
    }
    else if (g_rxlen == 0 && (ch == 'P' || ch == 'p' || ch == 'I' || ch == 'i'))
    {
      /* 单字符命令 P/I：立即执行，兼容不发送回车的串口助手 */
      char one[2];
      one[0] = (ch >= 'a' && ch <= 'z') ? (char)(ch - 'a' + 'A') : (char)ch;
      one[1] = '\0';
      F2T_ProcessCommand(one);
      /* g_rxlen 保持 0，不累积 */
    }
    else
    {
      if (g_rxlen < F2T_CMD_BUF_SIZE - 1)
        g_rxbuf[g_rxlen++] = (char)ch;
      else
        g_rxlen = 0;   /* 超长，丢弃这一行重新攒 */
    }
  }
}
