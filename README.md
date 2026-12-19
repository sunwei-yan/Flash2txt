# flash2txt

一个把 SPI NOR Flash 变成"PC 可通过串口读写的文本存储器"的 STM32 下位机库。

配套 PC 上位机（`../PC上位机/flash_notepad.py`）可以像记事本一样在电脑上写字、保存到 Flash、断电重启后再读回。

---

## 1. 这个库是干什么的

### 一句话

**下位机只做透明的"Flash 读写器"，文件格式和界面交互全在 PC 端。**

```
PC 上位机（记事本 UI）  --串口文本命令-->  flash2txt 库  --SPI-->  Flash 芯片
                        <--文本结果------                <--数据---
```

### 它能做什么

- 通过串口远程擦除、写入、读取 Flash（协议 5 条命令，见第 4 节）
- 开机自动读 JEDEC ID 自检，确认芯片型号和 SPI 通信正常
- 支持单字符 `P`/`I` 免回车响应，兼容各种"发送新行"开关的串口助手
- 上位机可检测芯片信息、容量、记事本剩余空间

### 适用芯片

库当前针对 **SST25VF016B**（JEDEC ID `BF 25 41`，16 Mbit = 2 MB，512 个 4KB 扇区）。

> ⚠️ **重要历史教训**：这块板子的芯片曾被误认为华邦 W25Q64。两者对 `0x02` 命令的理解完全不同——W25Q64 是页编程（一次可写 256 字节），SST25VF016B 是**字节编程（一次只能写 1 字节）**。库里的驱动用逐字节编程，已实测验证。**如果你的芯片 JEDEC ID 不是 `BF 25 41`，需要先确认芯片型号和命令集**，不要直接套用。

### 为什么要做成库

原项目把 Flash 驱动、命令解析、printf 重定向、SPI/UART 句柄全揉在 `main.c`，换引脚或换板子要到处改。本库拆成三层，**移植只需改一个文件**（`f2t_port.c`）：

```
flash2txt.c    命令解析层  —— 纯逻辑，不碰硬件
    ↓ 调用
f2t_flash.c    Flash 驱动层 —— 纯逻辑，不碰具体句柄
    ↓ 调用 F2T_Port_xxx 接口
f2t_port.c     移植层       —— ★唯一要改的文件：SPI/CS/串口/printf
```

---

## 2. 目录结构

```
flash2txt/
├── README.md             本文档（介绍 + 移植教程）
├── inc/                  头文件（加入 Keil 的 Include Path）
│   ├── flash2txt.h       库主头文件：F2T_Init / F2T_Poll / F2T_ProcessCommand
│   ├── f2t_port.h        移植接口 + 可配置常量（换芯片容量改这里）
│   └── f2t_flash.h       Flash 驱动 API + SST 命令码
├── src/                  源文件（加入 Keil 工程编译）
│   ├── flash2txt.c       命令解析器（P/I/E/W/R）
│   ├── f2t_flash.c       Flash 驱动（擦/写/读/解锁）
│   └── f2t_port.c        ★移植层模板（换板子只改这个）
└── example/
    └── main.c            集成示例（展示库怎么接入工程）
```

---

## 3. 快速上手（用原项目验证过的方式）

如果你想先在**当前这个已验证的工程**里用库，最快路径：

1. 把 `inc/` 加入 Keil 的 Include Path（魔术棒 → C/C++ → Include Paths）
2. 把 `src/` 下 3 个 `.c` 加入工程编译（Add Existing Files to Group）
3. `f2t_port.c` 里的引脚/句柄已经按当前板子配好（SPI2/PB12/USART1），**无需改**
4. 把原 `main.c` 的 `main()` 改成示例 `example/main.c` 的结构：初始化后 `F2T_Init()`，主循环里 `F2T_Poll()`
5. 确认 Keil 勾了 **Use MicroLIB**（魔术棒 → Target → Use MicroLIB）
6. Rebuild → 烧录 → 复位，串口助手（115200, 8N1）应看到欢迎信息和 `JEDEC ID: BF 25 41`

---

## 4. 命令协议

文本行协议，波特率 **115200-8N1**，每条命令以 `\n` 结尾。

| 命令 | 响应 | 说明 |
|---|---|---|
| `P` | `OK PONG` | 握手，检测板子在线 |
| `I` | `OK CAP=2097152 SEC=4096` | 芯片信息（总容量 / 扇区大小） |
| `E <addr>` | `OK` | 擦除 addr 所在 4KB 扇区 |
| `W <addr> <hex>` | `OK <n>` | 从 addr 写 n 字节（数据用 hex 编码） |
| `R <addr> <len>` | `OK <hex>` | 从 addr 读 len 字节（回 hex） |
| 其它 | `ERR ...` | 错误 |

**约定：**
- `addr` 用十六进制，如 `000000`；`len` 用十进制
- 数据用 hex 编码（每字节 2 个 ASCII 字符），避免二进制控制字符干扰串口
- 单条 `W`/`R` 最多 `F2T_DATA_MAX`（默认 340）字节；上位机按 256 字节分块
- `P`/`I` 是单字符命令，**发一个字母立即响应，不需要回车**（兼容不带"发送新行"的串口助手）；`E`/`W`/`R` 带参数命令需要 `\n` 结尾

**Flash 里的文件格式由 PC 上位机定义，库不关心：**
```
偏移 0~3   : 魔数 "TXT1"
偏移 4~7   : 正文长度（uint32 小端）
偏移 8~... : UTF-8 正文
```
记事本固定占用 Flash 开头 8 个扇区 = 32 KB，正文上限 32760 字节。

---

## 5. 移植教程（换板子 / 换芯片）

### 总体思路

库核心（`flash2txt.c` / `f2t_flash.c`）与硬件完全解耦，**移植时不要改它们**。你只需要：

1. 在 `f2t_port.h` 配常量（容量、扇区、芯片名）
2. 在 `f2t_port.c` 实现 5 个接口函数
3. 在工程里正常初始化外设 + 调用 `F2T_Init` / `F2T_Poll`

### 第 1 步：配置芯片常量（`f2t_port.h`）

根据你的 Flash 芯片修改这几个宏：

```c
#define F2T_FLASH_CAPACITY   2097152UL   /* 总容量字节数，SST25VF016B=2MB */
#define F2T_SECTOR_SIZE      4096        /* 扇区大小字节数 */
#define F2T_CHIP_NAME        "SST25VF016B"
#define F2T_CMD_BUF_SIZE     700         /* 命令行缓冲，一般不用改 */
#define F2T_DATA_MAX         340         /* 单条W/R最大字节数，上位机要匹配 */
```

> 如果换了不同容量的芯片，改 `F2T_FLASH_CAPACITY` 和 `F2T_SECTOR_SIZE` 即可，`I` 命令会自动返回新值。

### 第 2 步：实现 5 个接口函数（`f2t_port.c`）

这是移植的核心。5 个函数的作用：

| 函数 | 作用 | 当前模板实现 |
|---|---|---|
| `F2T_Port_SPI_Xfer(byte)` | SPI 收发 1 字节 | `HAL_SPI_TransmitReceive(&hspi2, ...)` |
| `F2T_Port_CS_Low()` | 拉低片选 | `HAL_GPIO_WritePin(GPIOB, GPIO_PIN_12, RESET)` |
| `F2T_Port_CS_High()` | 拉高片选 | `HAL_GPIO_WritePin(GPIOB, GPIO_PIN_12, SET)` |
| `F2T_Port_GetChar(&ch)` | 非阻塞收 1 字节 | `HAL_UART_Receive(&huart1, ch, 1, 2)` |
| `F2T_Port_Printf(fmt, ...)` | 格式化输出 | `vsnprintf` + `HAL_UART_Transmit` |

**换 SPI 号**：把 `F2T_Port_SPI_Xfer` 里的 `hspi2` 改成你的句柄（如 `hspi1`）。
**换 CS 引脚**：改 `F2T_PORT_CS_PORT` / `F2T_PORT_CS_PIN` 两个宏。
**换命令串口**：把 `F2T_Port_GetChar` 和 `F2T_Port_Printf` 里的 `huart1` 改成你的句柄。
**不用 HAL 库**：把上面的 `HAL_xxx` 调用换成你平台（标准库 / 寄存器 / Arduino）的等价函数。

> ⚠️ **关键约束**：`F2T_Port_GetChar` 必须非阻塞或极短超时（模板用 2ms），因为 `F2T_Poll` 在 `while(1)` 里高频调用，阻塞太久会拖慢主循环。若你有中断接收 + 环形缓冲，改成从缓冲取数据更好。

### 第 3 步：初始化外设（你的 main.c）

像平常一样用 CubeMX 配置并初始化：
- **SPI**：主机、全双工、8 位、MSB 先发；**Mode 3**（CPOL=1, CPHA=1，本芯片也支持 Mode 0）；软件 NSS（CS 用普通 GPIO）
- **USART**：115200-8N1，收发使能
- **GPIO**：CS 引脚配成推挽输出（片选用）

> SPI 的 SCK/MISO/MOSI 引脚在 `HAL_SPI_MspInit` 里配置；CS 引脚在 `MX_GPIO_Init` 里配。

### 第 4 步：接入库（你的 main.c）

```c
#include "flash2txt.h"

int main(void) {
  HAL_Init();
  SystemClock_Config();
  MX_USART1_UART_Init();   // 按你的工程改名
  MX_GPIO_Init();
  MX_SPI2_Init();

  F2T_Init();              // ★初始化库：打印欢迎信息 + JEDEC ID

  while (1) {
    F2T_Poll();            // ★轮询命令
  }
}
```

就这么简单——main.c 里不需要任何 Flash 读写代码。

### 第 5 步：编译配置

- Keil 工程勾选 **Use MicroLIB**（魔术棒 → Target → Use MicroLIB）。模板的 `vsnprintf` 依赖它。
- 若用 AC6 编译器，`vsnprintf` 同样可用，无需 MicroLIB。
- 把 `inc/` 加进 Include Path，`src/*.c` 加进编译。

### 第 6 步：验证

1. Rebuild → 烧录 → 复位
2. 串口助手（115200, 8N1）应看到：
   ```
   ===== Flash Notepad CLI v1.2 =====
   JEDEC ID: BF 25 41
   Chip: SST25VF016B  Cap: 2097152 B  Sector: 4096 B
   Ready. Send P to ping.
   ```
3. 发 `P` 应回 `OK PONG`；发 `I` 应回 `OK CAP=2097152 SEC=4096`
4. 用 PC 上位机（`../PC上位机/flash_notepad.py`）连接，检测面板应显示正确的芯片信息和剩余空间

---

## 6. API 说明

| 函数 | 说明 |
|---|---|
| `void F2T_Init(void)` | 初始化库：打印欢迎信息、读 JEDEC ID、清空接收缓冲。**在串口/SPI 初始化后调用一次** |
| `void F2T_Poll(void)` | 轮询处理串口命令。**放在 while(1) 里反复调用**，内部非阻塞 |
| `void F2T_ProcessCommand(char *line)` | 直接处理一条命令字符串。高级用法（中断接收、单元测试）才用，一般不用 |

Flash 驱动 API 见 `inc/f2t_flash.h`（`F2T_Flash_Read` / `Write` / `SectorErase` / `WriteStatusReg` / `ReadJedecID` 等），可直接调用。

---

## 7. 常见问题

**Q：串口只看到欢迎信息，发 `P` 没反应？**
A：多半是命令串口的 TX/RX 接反了（USB-TTL 的 TX 接 STM32 的 PA10/RX，RX 接 PA9/TX），或 DTR/RTS 接了复位脚导致反复复位。上位机已处理 DTR/RTS；用其它串口工具时检查"发送新行"设置。本库 `P`/`I` 免回车，理论上发单个字母就该回。

**Q：`W`/`E` 报 `ERR addr` / `ERR write`？**
A：检查 `f2t_port.h` 的 `F2T_DATA_MAX` 是否 ≥ 上位机分块大小；确认命令以 `\n` 结尾。库里 `sscanf` 返回值判断已修正（E 判 2、W 判 3），不要改回旧值。

**Q：写入后读回全是 `FF`？**
A：① 先发 `I` 看容量是否正确；② 确认 JEDEC ID 是 `BF 25 41`——如果不是，芯片型号不对，驱动命令集可能不适用；③ 库在每次擦/写前都会 `F2T_Flash_WriteStatusReg(0x00)` 解锁 BP 写保护，若芯片硬件 WP 引脚被拉低会覆盖软件解锁，检查 WP/HOLD 引脚接法。

**Q：JEDEC ID 读到 `FF FF FF`？**
A：SPI 通信失败。检查 SPI2 的 SCK/MISO/MOSI 引脚、Mode 3、CS 引脚配置，以及芯片供电。

**Q：换芯片后怎么改？**
A：先读 JEDEC ID 确认型号 → 查数据手册确认命令集（尤其 `0x02` 是页编程还是字节编程）→ 改 `f2t_port.h` 容量常量 → 若命令集不同需改 `f2t_flash.c` 的命令码和写逻辑。

---

## 8. 许可与致谢

本库由项目排障实践整理而成，用于 STM32 + SPI NOR Flash 的串口记事本方案。驱动针对 SST25VF016B 的逐字节编程实现，是多次实验验证的结论。欢迎在此基础上扩展（如 AAI 快速写入、多芯片支持）。
