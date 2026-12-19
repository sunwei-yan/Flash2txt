# -*- coding: utf-8 -*-
"""
============================================================================
 flash_notepad.py —— Flash 记事本 PC 上位机（浅色紫主题 · 扁平紧凑布局 v1.5）
============================================================================

【功能】
把下位机(STM32 + SST25VF016B Flash)当成一个"网络硬盘"，通过串口连接后提供
类似记事本的界面：写字→保存写进 Flash；打开→读回 Flash 内容。断电不丢失。

【本版改进 v1.5】
  1) 进度条改为"扇区占用率"：Flash 按 4KB 扇区分配，存 1 字节也占 1 个扇区。
     旧版按字节算，存 123 字节仅 0.4%，进度条不到 1 像素看起来"没变化"；
     现在占用 1 个扇区就显示 12.5%，肉眼立刻可见（字节精确值仍在数字区显示）。
  2) 串口智能排序：自动识别 CH340/CH341/CP210x/FTDI/PL2303 等 USB-TTL 芯片，
     排在列表最前面；蓝牙/虚拟串口沉底。默认选中第一个（通常是 CH340 板子）。
     下拉框直接显示芯片名，如 "COM6  [CH340]"，一眼认出哪个是开发板。

【v1.4 界面重做（保留）】
  1) 更扁更小：窗口 1000x600（最小 840x500），布局从 7 行压到 5 行；
     操作按钮整合进记事本工具条，手动命令整合进监视工具条。
  2) 浅色紫主题：整体浅紫底 + 紫色标题栏，紫色为主色调。
  3) 按钮浅紫：普通按钮浅紫底深紫字，主按钮（连接/保存/自动检测）实心紫。
  4) 内容区浅色：记事本 / 串口监视框用米白 / 白，配深色文字，清爽易读。

【保留的可靠性设计（v1.3）】
  - 串口自动检测：一键扫描 COM 口找出会回 "OK PONG" 的下位机并连接；
  - 选错串口绝不卡死：连接/检测全在后台线程；读操作有硬性总时长/字节上限；
  - drain_startup 硬上限 2 秒 + 8KB；probe_port 单口固定短超时必关闭。

【依赖】Python 3.x + pyserial（pip install pyserial）；界面用自带 tkinter。

【通信协议】（115200 8N1，每行以 \n 结尾）
  P -> OK PONG                  I -> OK CAP=2097152 SEC=4096
  E <addr> -> OK                W <addr> <hex> -> OK <n>
  R <addr> <len> -> OK <hex>

【Flash 文件格式】TXT1(4B) + 长度(4B 小端) + UTF-8 正文；记事本区 = 前 32KB。
============================================================================
"""

import re
import time
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext

import serial            # pyserial：串口通信库
import serial.tools.list_ports  # 用于枚举电脑上的 COM 口


# ============================================================================
# 第一部分：协议与 Flash 访问的底层封装（不含界面）—— 本版未改动
# ============================================================================

MAGIC = b"TXT1"          # 文件魔数，4 字节
HEADER_SIZE = 8          # 文件头大小：4 字节魔数 + 4 字节长度
SECTOR_SIZE = 4096       # Flash 扇区大小 4KB
NOTE_SECTORS = 8         # 记事本占用 8 个扇区 = 32KB
NOTE_CAPACITY = NOTE_SECTORS * SECTOR_SIZE        # 32768 字节
TEXT_MAX = NOTE_CAPACITY - HEADER_SIZE            # 正文最大 32760 字节
CHUNK = 256              # 单条 W/R 命令的块大小（必须 < 下位机的 340）

# 芯片标识（来自 JEDEC ID）
CHIP_NAME_BY_ID = {
    "BF 25 41": "SST25VF016B",   # 本板实际焊接的芯片，16 Mbit = 2 MB
    "EF 40 17": "W25Q64",        # 常见 W25Q64（若换芯片可识别）
}


# ---- 串口芯片识别与排序：把 USB-TTL 芯片（CH340 等）排在最前面 ----
# 每个元素：(显示标签, 关键字列表)。按 VID/PID + 描述文本匹配，命中即打标签。
# 常见 USB-TTL 的 VID:PID：CH340=1A86:7523 / CP210x=10C4:EA60 / FTDI=0403:6001 / PL2303=067B:2303
USBTTL_CHIPS = [
    ("CH340",  ("1a86:7523", "1a86:5512", "ch340", "ch341", "wch.cn")),
    ("CP210x", ("10c4:",     "cp210", "silicon labs")),
    ("FTDI",   ("0403:",     "ftdi", "ft232", "ft2232")),
    ("PL2303", ("067b:",     "pl2303", "prolific")),
    ("USB-TTL",("usb-serial", "usb serial", "usb2.0-serial", "usb to uart")),
]
# 蓝牙/虚拟串口关键字：这些排到最后（电脑上往往一堆蓝牙串口，最干扰选择）
LOW_PRIORITY_KEYS = ("bluetooth", "蓝牙", "bthenum", "standard serial over bluetooth")


def identify_chip(port):
    """识别一个串口的 USB-TTL 芯片类型，返回 (优先级, 标签)。

    优先级数字越小越靠前：0=CH340(最常见开发板) … 5=其它USB转串口 … 9=蓝牙/虚拟。
    返回标签用于下拉框显示，如 "COM6  [CH340]"。
    """
    # 把描述、厂商、VID:PID、硬件 ID 拼成小写字符串统一匹配
    desc = (port.description or "").lower()
    manuf = (port.manufacturer or "").lower()
    hwid = (port.hwid or "").lower()
    vp = ""
    if port.vid is not None and port.pid is not None:
        vp = "%04x:%04x" % (port.vid, port.pid)
    blob = " ".join((desc, manuf, hwid, vp))

    # 蓝牙/虚拟串口 → 最低优先级
    if any(k in blob for k in LOW_PRIORITY_KEYS):
        return 9, "蓝牙"

    # 逐个匹配 USB-TTL 芯片；CH340 命中优先级 0，依次递增
    for pri, (label, keys) in enumerate(USBTTL_CHIPS):
        if any(k in blob for k in keys):
            return pri, label

    # 其它 USB 串口（能识别到 VID/PID 的多为某种 USB 转串口）
    if vp and "0000:0000" not in vp:
        return 6, "USB串口"
    return 8, ""


def sorted_ports():
    """返回按优先级排序的串口列表：[ (device, 显示文本), ... ]。

    CH340 等 USB-TTL 在最前，蓝牙沉底；同优先级按 COM 号数字升序。
    显示文本形如 "COM6  [CH340]"，方便在下拉框一眼认出开发板。
    """
    items = []
    for p in serial.tools.list_ports.comports():
        pri, label = identify_chip(p)
        disp = "%s  [%s]" % (p.device, label) if label else p.device
        # 排序键：优先级 + COM 号数字（保证 COM3 排在 COM10 前）
        m = re.search(r"(\d+)", p.device)
        num = int(m.group(1)) if m else 9999
        items.append(((pri, num), p.device, disp))
    items.sort(key=lambda x: x[0])
    return [(dev, disp) for _, dev, disp in items]


class FlashClient:
    """封装和下位机的串口通信：发命令、读响应、读/写/擦 Flash。

    trace 回调：trace(direction, data)，direction 为 TX/RX/ERR，data 为原始字节
    或错误文本。每次收发都会调用它，供"串口监视面板"显示。
    """

    def __init__(self, ser, trace=None):
        self.ser = ser
        self.trace = trace
        self.startup_text = ""  # 缓存开机信息文本，供 chip_id() 解析 JEDEC ID

    def _trace(self, direction, data):
        if self.trace:
            try:
                self.trace(direction, data)
            except Exception:
                pass

    def drain_startup(self, wait=0.8):
        """读取下位机开机主动打印的信息（欢迎语/JEDEC ID/Ready）。

        【防卡死关键】旧实现里"每收到数据就把 end 延后 0.25 秒"，若选错串口
        接到一个持续发数据的设备，会无限循环卡死。本版加两道硬上限：
          - hard_end：无论如何最多 2 秒，绝对不受数据到达影响；
          - 8KB 字节上限：异常设备刷屏时提前退出。
        """
        old_timeout = self.ser.timeout
        self.ser.timeout = 0.12
        start = time.time()
        soft_end = start + wait       # 软目标：收全几行就够
        hard_end = start + 2.0        # 硬上限：绝不超过 2 秒
        buf = b""
        try:
            while time.time() < soft_end and time.time() < hard_end:
                d = self.ser.read(256)
                if d:
                    buf += d
                    soft_end = time.time() + 0.25   # 收到数据后想多收几行…
                    if len(buf) > 8192:             # …但被硬上限和字节上限兜住
                        break
        finally:
            self.ser.timeout = old_timeout
        if buf:
            self.startup_text = buf.decode("ascii", errors="ignore")
            self._trace("RX", buf)
        return buf

    @staticmethod
    def probe_port(port, baud, timeout=0.8):
        """【串口自动检测】快速探测某个 COM 口是否连接了下位机。

        返回 (ok, detail_bytes)：ok=True 表示该口回过 "OK PONG"。
        探测流程：打开串口(关 DTR/RTS) → 等 0.25s 复位 → 发 P → 限时读响应。
        无论成功失败都必定关闭串口，且每个口最多耗时约 timeout + 0.25 秒。
        """
        s = None
        try:
            s = serial.Serial(port, baud, timeout=0.15)
            s.dtr = False
            s.rts = False
            time.sleep(0.25)                    # 等STM32因开串口而复位、重新打印
            s.reset_input_buffer()
            s.write(b"P\n")
            s.flush()
            deadline = time.time() + timeout
            buf = b""
            while time.time() < deadline:       # 固定 deadline，不因数据延长
                d = s.read(128)
                if d:
                    buf += d
                    if b"OK PONG" in buf:
                        return True, buf
                    if len(buf) > 1024:
                        break
            return False, buf
        except Exception as e:
            return False, str(e).encode("utf-8", errors="ignore")
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass

    def _cmd(self, cmd, timeout=3.0):
        """发送一条命令并返回一行响应文本；发出的命令和读到的行都推给监视面板。"""
        self.ser.reset_input_buffer()
        payload = (cmd + "\n").encode("ascii")
        self._trace("TX", payload)
        self.ser.write(payload)
        self.ser.flush()
        deadline = time.time() + timeout
        got = b""
        while time.time() < deadline:
            line = self.ser.readline()
            if not line:
                continue
            got += line
            self._trace("RX", line)
            text = line.decode("ascii", errors="ignore").strip()
            if text:
                return text
        detail = "等待下位机响应超时：" + cmd
        if got:
            detail += "（实际收到 %d 字节：%s）" % (len(got), got.hex(" ").upper())
        else:
            detail += "（一个字节都没收到 → TX/RX 或复位问题）"
        self._trace("ERR", detail)
        raise TimeoutError(detail)

    def raw_cmd(self, cmd, timeout=3.0):
        """手动调试用：发送任意原始命令，原样读一行返回。"""
        self.ser.reset_input_buffer()
        payload = (cmd.rstrip("\r\n") + "\n").encode("ascii", errors="ignore")
        self._trace("TX", payload)
        self.ser.write(payload)
        self.ser.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self.ser.readline()
            if not line:
                continue
            self._trace("RX", line)
            return line.decode("ascii", errors="replace").rstrip("\r\n")
        self._trace("ERR", "手动命令超时：" + cmd)
        return None

    def ping(self, timeout=1.5):
        """握手：返回 True 表示下位机在线且协议正常（超时比普通命令短）。"""
        return self._cmd("P", timeout=timeout) == "OK PONG"

    def info(self):
        """读取芯片信息，返回 (容量字节, 扇区大小)。"""
        resp = self._cmd("I")
        parts = dict(p.split("=", 1) for p in resp.split()[1:] if "=" in p)
        return int(parts["CAP"]), int(parts["SEC"])

    def erase(self, addr):
        resp = self._cmd("E %06X" % addr)
        if not resp.startswith("OK"):
            raise RuntimeError("擦除失败：" + resp)

    def read(self, addr, length):
        resp = self._cmd("R %06X %d" % (addr, length))
        if not resp.startswith("OK "):
            raise RuntimeError("读取失败：" + resp)
        return bytes.fromhex(resp[3:].strip())

    def write(self, addr, data):
        resp = self._cmd("W %06X %s" % (addr, data.hex().upper()))
        if not resp.startswith("OK"):
            raise RuntimeError("写入失败：" + resp)
        return int(resp.split()[1])

    # ---- 面向"记事本"的高层操作 ----
    def open_notes(self):
        header = self.read(0, HEADER_SIZE)
        if header[:4] != MAGIC:
            raise ValueError("Flash 里没有记事本数据（魔数不符），可能未保存过或已清空。")
        length = int.from_bytes(header[4:8], "little")
        if length == 0:
            return ""
        if length > TEXT_MAX:
            raise ValueError("文件头里的长度异常（%d 字节），数据可能已损坏。" % length)
        chunks, addr, remain = [], HEADER_SIZE, length
        while remain > 0:
            n = min(CHUNK, remain)
            chunks.append(self.read(addr, n))
            addr += n
            remain -= n
        return b"".join(chunks).decode("utf-8")

    def save_notes(self, text, progress=None):
        data = text.encode("utf-8")
        if len(data) > TEXT_MAX:
            raise ValueError("文本太大（%d 字节），超过记事本容量 %d 字节。" % (len(data), TEXT_MAX))
        total = HEADER_SIZE + len(data)
        sectors = (total + SECTOR_SIZE - 1) // SECTOR_SIZE
        for s in range(sectors):
            self.erase(s * SECTOR_SIZE)
            if progress:
                progress("擦除扇区 %d/%d ..." % (s + 1, sectors))
        blob = MAGIC + len(data).to_bytes(4, "little") + data
        written, addr = 0, 0
        while written < len(blob):
            n = min(CHUNK, len(blob) - written)
            self.write(addr, blob[written:written + n])
            addr += n
            written += n
            if progress:
                progress("写入 %d/%d 字节 ..." % (written, len(blob)))

    def clear_notes(self, progress=None):
        for s in range(NOTE_SECTORS):
            self.erase(s * SECTOR_SIZE)
            if progress:
                progress("擦除扇区 %d/%d ..." % (s + 1, NOTE_SECTORS))

    def storage_info(self):
        """内存检测：读文件头算已用/剩余空间；只读取不改 Flash，不抛异常。"""
        header = self.read(0, HEADER_SIZE)
        if header[:4] != MAGIC:
            return {"has_data": False, "text_len": 0, "used": 0,
                    "free": TEXT_MAX, "used_sectors": 0, "ratio": 0.0,
                    "sector_ratio": 0.0}
        text_len = int.from_bytes(header[4:8], "little")
        if text_len > TEXT_MAX:
            text_len = TEXT_MAX
        used = HEADER_SIZE + text_len
        used_sectors = (used + SECTOR_SIZE - 1) // SECTOR_SIZE
        return {"has_data": True, "text_len": text_len, "used": used,
                "free": TEXT_MAX - text_len, "used_sectors": used_sectors,
                "ratio": used / NOTE_CAPACITY,                       # 字节口径（精确数字）
                "sector_ratio": used_sectors / NOTE_SECTORS}         # 扇区口径（进度条用）

    def chip_id(self):
        """从开机文本正则提取 JEDEC ID，如 'BF 25 41'；解析不到返回空串。"""
        m = re.search(r"JEDEC ID:\s*([0-9A-Fa-f]{2}\s+[0-9A-Fa-f]{2}\s+[0-9A-Fa-f]{2})",
                      self.startup_text or "")
        if not m:
            return ""
        return " ".join(p.upper() for p in m.group(1).split())


# ============================================================================
# 第二部分：图形界面（tkinter）—— 浅色紫主题 · 扁平紧凑
# ============================================================================

# ---- 配色：浅紫底 + 紫色主题 + 米白内容区 ----
C_BG       = "#f3edf9"   # 主背景（很浅的紫）
C_HEADER   = "#7c3aed"   # 标题栏（中紫，配白字）
C_HEADER_T = "#ffffff"   # 标题栏主文字（白）
C_HEADER_S = "#e9d5ff"   # 标题栏副文字（浅紫白）
C_PANEL    = "#faf7fd"   # 面板背景（紫白）
C_CONTENT  = "#fffdf7"   # 内容显示框（米白）—— 记事本 / 监视
C_CONTENT2 = "#ffffff"   # 内容显示框（纯白，备用）
C_BORDER   = "#d8c6ec"   # 边框（淡紫）
C_PURPLE   = "#9d4edd"   # 主紫（强调 / 主按钮 / 进度条）
C_PURPLE_L = "#e6d4f7"   # 浅紫（普通按钮底）
C_PURPLE_M = "#d8a7ff"   # 中浅紫（普通按钮 hover / 选中）
C_PURPLE_D = "#6b21a8"   # 深紫（按钮文字 / 按下 / 标题小标）
C_TEXT     = "#3d2c4f"   # 主文字（深紫灰）
C_TEXT2    = "#6b5a7d"   # 次要文字
C_TEXT3    = "#8b7a9c"   # 弱文字 / 时间戳
C_TX       = "#2563eb"   # TX 蓝（适配浅底）
C_RX       = "#16a34a"   # RX 绿
C_ERR      = "#dc2626"   # ERR 红
C_OK       = "#15803d"   # 成功绿
C_WARN     = "#d97706"   # 警告黄

FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"


class NotepadApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Flash Notepad  ·  浅色紫主题")
        # 更扁更小的窗口：1000x600，最小 840x500，居中且不超屏
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w = min(1000, int(sw * 0.90))
        h = min(600, int(sh * 0.88))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))
        self.root.minsize(840, 500)
        self.root.configure(bg=C_BG)

        self.ser = None
        self.client = None
        self.msg_queue = queue.Queue()
        self.connecting = False     # 连接中标志（主线程读写）
        self.scanning = False       # 自动检测中标志
        self._port_map = {}         # 串口显示文本 → 真实 device（由 _refresh_ports 填充）

        self._setup_style()
        self._build_ui()
        self._refresh_ports()
        self._poll_queue()

    # ---- 主题样式 ----
    def _setup_style(self):
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except Exception:
            pass

        st.configure(".", background=C_PANEL, foreground=C_TEXT,
                     fieldbackground=C_CONTENT, troughcolor=C_PURPLE_L,
                     bordercolor=C_BORDER, lightcolor=C_BORDER, darkcolor=C_BORDER,
                     insertcolor=C_PURPLE, font=(FONT_UI, 9))

        st.configure("TFrame", background=C_PANEL)
        st.configure("Header.TFrame", background=C_HEADER)
        st.configure("Status.TFrame", background=C_BG)
        st.configure("TLabel", background=C_PANEL, foreground=C_TEXT)

        # 标题栏文字（紫底白字）
        st.configure("Title.TLabel", background=C_HEADER, foreground=C_HEADER_T,
                     font=(FONT_UI, 13, "bold"))
        st.configure("TitleMark.TLabel", background=C_HEADER, foreground=C_HEADER_S,
                     font=(FONT_UI, 15, "bold"))
        st.configure("SubTitle.TLabel", background=C_HEADER, foreground=C_HEADER_S,
                     font=(FONT_UI, 9))
        st.configure("Version.TLabel", background=C_HEADER, foreground=C_HEADER_S,
                     font=(FONT_MONO, 8))

        # 面板内文字
        st.configure("Section.TLabel", background=C_PANEL, foreground=C_PURPLE_D,
                     font=(FONT_UI, 9, "bold"))
        st.configure("Dim.TLabel", background=C_PANEL, foreground=C_TEXT3,
                     font=(FONT_UI, 8))
        st.configure("Field.TLabel", background=C_PANEL, foreground=C_TEXT2,
                     font=(FONT_UI, 9))
        st.configure("Val.TLabel", background=C_PANEL, foreground=C_TEXT,
                     font=(FONT_MONO, 9))
        st.configure("Metric.TLabel", background=C_PANEL, foreground=C_PURPLE_D,
                     font=(FONT_MONO, 11, "bold"))
        st.configure("MetricKey.TLabel", background=C_PANEL, foreground=C_TEXT3,
                     font=(FONT_UI, 8))

        # 状态栏文字（浅底深字）
        st.configure("Status.TLabel", background=C_BG, foreground=C_TEXT2,
                     font=(FONT_UI, 8))
        st.configure("StatusOn.TLabel", background=C_BG, foreground=C_OK,
                     font=(FONT_UI, 8, "bold"))
        st.configure("StatusOff.TLabel", background=C_BG, foreground=C_TEXT3,
                     font=(FONT_UI, 8, "bold"))
        st.configure("StatusBusy.TLabel", background=C_BG, foreground=C_WARN,
                     font=(FONT_UI, 8, "bold"))

        # 普通按钮：浅紫底 + 深紫字
        st.configure("TButton", background=C_PURPLE_L, foreground=C_PURPLE_D,
                     bordercolor=C_PURPLE_M, relief="flat", padding=(8, 4),
                     font=(FONT_UI, 9))
        st.map("TButton",
               background=[("active", C_PURPLE_M), ("disabled", "#efe9f5")],
               foreground=[("disabled", "#b5a5c4")])
        # 主按钮（连接 / 保存 / 自动检测）：实心紫 + 白字
        st.configure("Accent.TButton", background=C_PURPLE, foreground="#ffffff",
                     bordercolor=C_PURPLE_D, relief="flat", padding=(8, 4),
                     font=(FONT_UI, 9, "bold"))
        st.map("Accent.TButton",
               background=[("active", C_PURPLE_D), ("disabled", "#cbb8dd")],
               foreground=[("disabled", "#f3ecf9")])

        st.configure("TEntry", fieldbackground=C_CONTENT, foreground=C_TEXT,
                     insertcolor=C_PURPLE, bordercolor=C_BORDER, relief="flat")
        st.configure("TCombobox", fieldbackground=C_CONTENT, background=C_CONTENT,
                     foreground=C_TEXT, arrowcolor=C_PURPLE, bordercolor=C_BORDER,
                     selectbackground=C_PURPLE_M, selectforeground=C_PURPLE_D)
        st.configure("TCheckbutton", background=C_PANEL, foreground=C_TEXT2,
                     indicatorcolor=C_CONTENT, indicatorforeground=C_PURPLE,
                     font=(FONT_UI, 8))
        st.map("TCheckbutton", background=[("active", C_PANEL)])

        st.configure("TLabelframe", background=C_PANEL, bordercolor=C_BORDER,
                     relief="groove")
        st.configure("TLabelframe.Label", background=C_PANEL, foreground=C_PURPLE_D,
                     font=(FONT_UI, 9, "bold"))
        st.configure("TSeparator", background=C_BORDER)
        st.configure("TPanedwindow", background=C_BG)

        st.configure("ok.Horizontal.TProgressbar", troughcolor=C_PURPLE_L,
                     background=C_PURPLE, bordercolor=C_BORDER, thickness=10)
        st.configure("warn.Horizontal.TProgressbar", troughcolor=C_PURPLE_L,
                     background=C_WARN, bordercolor=C_BORDER, thickness=10)
        st.configure("full.Horizontal.TProgressbar", troughcolor=C_PURPLE_L,
                     background=C_ERR, bordercolor=C_BORDER, thickness=10)

    def _set_textbox(self, widget):
        """内容显示框：米白底 + 深色字（记事本 / 监视共用）。"""
        widget.configure(bg=C_CONTENT, fg=C_TEXT, insertbackground=C_PURPLE,
                         selectbackground=C_PURPLE_M, selectforeground=C_PURPLE_D,
                         relief="flat", borderwidth=1, padx=8, pady=6)

    # ---- 界面搭建：5 行紧凑 grid，只有工作区(行2)弹性伸缩 ----
    def _build_ui(self):
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        # ===== 行0：标题栏（矮）=====
        header = ttk.Frame(root, style="Header.TFrame")
        header.grid(row=0, column=0, sticky="ew")
        ttk.Label(header, text="◆", style="TitleMark.TLabel").pack(side="left", padx=(14, 6), pady=5)
        ttk.Label(header, text="FLASH NOTEPAD", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text="   串口记事本 · 数据监视 · 容量检测",
                  style="SubTitle.TLabel").pack(side="left", pady=(3, 0))
        ttk.Label(header, text="UI v1.5", style="Version.TLabel").pack(side="right", padx=14)

        # ===== 行1：工具栏（串口配置）=====
        top = ttk.Frame(root, padding=(12, 6, 12, 2))
        top.grid(row=1, column=0, sticky="ew")
        ttk.Label(top, text="串口", style="Field.TLabel").pack(side="left")
        self.port_var = tk.StringVar()
        self.port_combo = ttk.Combobox(top, textvariable=self.port_var, width=16)
        self.port_combo.pack(side="left", padx=(6, 6))
        self.btn_refresh = ttk.Button(top, text="刷新", command=self._refresh_ports, width=6)
        self.btn_refresh.pack(side="left", padx=2)
        self.btn_auto = ttk.Button(top, text="◈ 自动检测", command=self._auto_detect,
                                   style="Accent.TButton", width=11)
        self.btn_auto.pack(side="left", padx=2)
        ttk.Label(top, text="  波特率", style="Field.TLabel").pack(side="left")
        self.baud_var = tk.StringVar(value="115200")
        ttk.Combobox(top, textvariable=self.baud_var, width=8,
                     values=["9600", "19200", "38400", "57600", "115200"]).pack(side="left", padx=(6, 6))
        self.btn_connect = ttk.Button(top, text="连接", command=self._toggle_connect,
                                      style="Accent.TButton", width=9)
        self.btn_connect.pack(side="left", padx=2)
        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=8)
        self.lbl_status = ttk.Label(top, text="● 未连接", style="StatusOff.TLabel")
        self.lbl_status.pack(side="left")

        # ===== 行2：工作区（左记事本 + 右监视，弹性）=====
        main = ttk.Frame(root, padding=(10, 4))
        main.grid(row=2, column=0, sticky="nsew")
        main.rowconfigure(0, weight=1)
        main.columnconfigure(0, weight=3)
        main.columnconfigure(1, weight=2)
        paned = ttk.PanedWindow(main, orient="horizontal")
        paned.grid(row=0, column=0, sticky="nsew")

        # --- 左：记事本（工具条含 新建/打开/保存/清空）---
        left = ttk.Frame(paned)
        lbar = ttk.Frame(left)
        lbar.pack(fill="x", pady=(0, 3))
        ttk.Label(lbar, text="◈ 记事本", style="Section.TLabel").pack(side="left")
        ttk.Button(lbar, text="新建", command=self._on_new, width=6).pack(side="right", padx=2)
        self.btn_open = ttk.Button(lbar, text="打开", command=self._on_open, width=6)
        self.btn_open.pack(side="right", padx=2)
        self.btn_save = ttk.Button(lbar, text="保存", command=self._on_save,
                                   style="Accent.TButton", width=6)
        self.btn_save.pack(side="right", padx=2)
        self.btn_clear = ttk.Button(lbar, text="清空", command=self._on_clear, width=6)
        self.btn_clear.pack(side="right", padx=2)
        self.text = scrolledtext.ScrolledText(left, wrap=tk.WORD, font=(FONT_MONO, 11))
        self._set_textbox(self.text)
        self.text.pack(fill="both", expand=True)
        paned.add(left, weight=3)

        # --- 右：监视（工具条含 显示模式/清空 + 手动命令）---
        right = ttk.Frame(paned)
        mtool = ttk.Frame(right)
        mtool.pack(fill="x", pady=(0, 3))
        ttk.Label(mtool, text="◈ 串口监视", style="Section.TLabel").pack(side="left")
        self.monitor_mode = tk.StringVar(value="文本")
        ttk.Combobox(mtool, textvariable=self.monitor_mode, state="readonly", width=8,
                     values=["文本", "HEX", "文本+HEX"]).pack(side="left", padx=(8, 6))
        self.autoscroll_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(mtool, text="滚动", variable=self.autoscroll_var).pack(side="left")
        ttk.Button(mtool, text="清空", command=self._clear_monitor, width=6).pack(side="right")

        cmdbar = ttk.Frame(right)
        cmdbar.pack(fill="x", pady=(0, 3))
        self.manual_var = tk.StringVar()
        self.manual_entry = ttk.Entry(cmdbar, textvariable=self.manual_var)
        self.manual_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.manual_entry.bind("<Return>", lambda e: self._on_manual_send())
        self.btn_manual = ttk.Button(cmdbar, text="发送", command=self._on_manual_send, width=7)
        self.btn_manual.pack(side="right")

        self.monitor = scrolledtext.ScrolledText(right, wrap=tk.WORD, font=(FONT_MONO, 9))
        self._set_textbox(self.monitor)
        self.monitor.pack(fill="both", expand=True)
        self.monitor.tag_config("tx",  foreground=C_TX)
        self.monitor.tag_config("rx",  foreground=C_RX)
        self.monitor.tag_config("err", foreground=C_ERR)
        self.monitor.tag_config("ts",  foreground=C_TEXT3)
        self.monitor.insert("1.0",
                            "提示：连接后这里显示所有串口收发数据。\n"
                            "TX蓝=上位机发出   RX绿=下位机回传   ERR红=超时/错误。\n"
                            "串口已智能排序：CH340 等 USB-TTL 在最前，蓝牙沉底。\n"
                            "点【◈ 自动检测】按此顺序找下位机并自动连接。\n"
                            "————————————————————————————————————————\n")
        paned.add(right, weight=2)

        # ===== 行3：Flash 信息 / 容量检测（横向紧凑）=====
        info_box = ttk.LabelFrame(root, text=" Flash 信息 / 容量检测 ", padding=(10, 4))
        info_box.grid(row=3, column=0, sticky="ew", padx=12, pady=(4, 2))

        basic = ttk.Frame(info_box)
        basic.pack(side="left", padx=(4, 14), pady=2)
        self.info_vars = {}
        rows = [("芯片型号", "model", "—"), ("JEDEC ID", "jedec", "—"),
                ("总容量", "cap", "—"), ("扇区大小", "sector", "—"),
                ("固件版本", "fw", "—")]
        for i, (label, key, default) in enumerate(rows):
            cell = ttk.Frame(basic)
            cell.grid(row=0, column=i, sticky="w", padx=(0, 14))
            ttk.Label(cell, text=label, style="Field.TLabel").pack(anchor="w")
            var = tk.StringVar(value=default)
            ttk.Label(cell, textvariable=var, style="Val.TLabel").pack(anchor="w")
            self.info_vars[key] = var

        ttk.Separator(info_box, orient="vertical").pack(side="left", fill="y", padx=4)

        store = ttk.Frame(info_box)
        store.pack(side="left", fill="both", expand=True, padx=(14, 4), pady=2)
        head = ttk.Frame(store)
        head.pack(fill="x")
        ttk.Label(head, text="◈ 记事本存储区（前 %d KB）· 进度条按扇区占用" % (NOTE_CAPACITY // 1024),
                  style="Section.TLabel").pack(side="left")
        ttk.Button(head, text="重新检测", command=self._refresh_info, width=9).pack(side="right")
        self.usage_var = tk.DoubleVar(value=0.0)
        self.usage_bar = ttk.Progressbar(store, variable=self.usage_var, maximum=100.0,
                                         mode="determinate", length=220,
                                         style="ok.Horizontal.TProgressbar")
        self.usage_bar.pack(fill="x", pady=(3, 2))
        nums = ttk.Frame(store)
        nums.pack(fill="x")
        self.store_vars = {}
        cells = [("已用字节", "used", "0 B"), ("剩余可存", "free", "%d B" % TEXT_MAX),
                 ("字节占用率", "ratio", "0.0%"), ("占用扇区", "sectors", "0 / %d" % NOTE_SECTORS)]
        for i, (label, key, default) in enumerate(cells):
            cell = ttk.Frame(nums)
            cell.grid(row=0, column=i, sticky="w", padx=(0, 24))
            ttk.Label(cell, text=label, style="MetricKey.TLabel").pack(anchor="w")
            var = tk.StringVar(value=default)
            ttk.Label(cell, textvariable=var, style="Metric.TLabel").pack(anchor="w")
            self.store_vars[key] = var
        self.lbl_store_status = ttk.Label(store, text="未连接 · 连接后可检测剩余空间",
                                          style="Dim.TLabel")
        self.lbl_store_status.pack(anchor="w", pady=(2, 0))
        self.lbl_info = ttk.Label(info_box, text="就绪", style="Dim.TLabel")
        self.lbl_info.pack(side="right", anchor="se", padx=(8, 2))

        # ===== 行4：状态栏（浅紫底）=====
        status = ttk.Frame(root, style="Status.TFrame", padding=(12, 3))
        status.grid(row=4, column=0, sticky="ew")
        self.sb_msg = ttk.Label(status, text="● 就绪", style="Status.TLabel")
        self.sb_msg.pack(side="left")
        ttk.Separator(status, orient="vertical").pack(side="left", fill="y", padx=8)
        self.sb_chip = ttk.Label(status, text="芯片: —", style="Status.TLabel")
        self.sb_chip.pack(side="left", padx=(0, 14))
        self.sb_fw = ttk.Label(status, text="固件: —", style="Status.TLabel")
        self.sb_fw.pack(side="left", padx=(0, 14))
        self.sb_cap = ttk.Label(status, text="容量: —", style="Status.TLabel")
        self.sb_cap.pack(side="left")
        self.sb_time = ttk.Label(status, text="", style="Status.TLabel")
        self.sb_time.pack(side="right")

        self._set_busy(True)
        self.btn_manual.configure(state="disabled")

    # ---- 状态栏辅助 ----
    def _sb(self, msg, color="normal"):
        """更新状态栏主消息与颜色。color: normal/ok/off/busy/err。"""
        style = {"normal": "Status.TLabel", "ok": "StatusOn.TLabel",
                 "off": "StatusOff.TLabel", "busy": "StatusBusy.TLabel",
                 "err": "StatusBusy.TLabel"}.get(color, "Status.TLabel")
        self.sb_msg.configure(text=msg, style=style)

    def _refresh_ports(self):
        """刷新串口列表：USB-TTL 芯片（CH340 等）排最前，蓝牙沉底。

        下拉框显示带芯片标签的文本（如 "COM6  [CH340]"），但真正连接时
        用 _port_device() 解析回纯 device（COM6），保证 pyserial 能打开。
        """
        items = sorted_ports()                       # [(device, 显示文本), ...]
        self._port_map = {disp: dev for dev, disp in items}   # 显示文本 → 真实 device
        displays = [disp for _, disp in items]
        self.port_combo["values"] = displays
        old = self.port_var.get()
        # 若当前选中的仍在列表里则保留；否则默认选中第一个（通常是 CH340）
        if displays:
            if old not in displays:
                self.port_var.set(displays[0])
        else:
            self.port_var.set("")

    def _port_device(self):
        """把下拉框的显示文本解析成 pyserial 可用的 device 名（如 COM6）。"""
        text = self.port_var.get().strip()
        if not text:
            return ""
        # 优先查映射表；兼容旧格式（纯 device 名）与自动检测 set 进来的纯 device
        return self._port_map.get(text, text.split()[0] if text else "")

    # ---- 串口监视面板 ----
    def _on_trace(self, direction, data):
        self.msg_queue.put(("trace", direction, data))

    @staticmethod
    def _format_text(raw):
        out = []
        for b in raw:
            if b == 0x0D:      out.append("<CR>")
            elif b == 0x0A:    out.append("\n")
            elif b == 0x09:    out.append("<TAB>")
            elif 0x20 <= b <= 0x7E: out.append(chr(b))
            else:              out.append("<0x%02X>" % b)
        return "".join(out)

    def _append_monitor(self, direction, data):
        mode = self.monitor_mode.get()
        if isinstance(data, str):
            body = data          # 错误文本直接显示，绝不 hex 转义
        else:
            raw = bytes(data)
            if mode == "HEX":
                body = raw.hex(" ").upper()
            elif mode == "文本+HEX":
                body = self._format_text(raw).rstrip("\n") + "\n    HEX: " + raw.hex(" ").upper()
            else:
                body = self._format_text(raw).rstrip("\n")
            if not body:
                body = "(空)"
        label = {"TX": "TX >>", "RX": "RX <<", "ERR": "ERR !!"}.get(direction, direction)
        tag = {"TX": "tx", "RX": "rx", "ERR": "err"}.get(direction, "")
        self.monitor.insert(tk.END, "[%s] " % time.strftime("%H:%M:%S"), "ts")
        self.monitor.insert(tk.END, "%s " % label, tag)
        self.monitor.insert(tk.END, body + "\n", tag)
        try:
            total_lines = int(self.monitor.index("end-1c").split(".")[0])
            if total_lines > 500:
                self.monitor.delete("1.0", "%d.0" % (total_lines - 400))
        except Exception:
            pass
        if self.autoscroll_var.get():
            self.monitor.see(tk.END)

    def _clear_monitor(self):
        self.monitor.delete("1.0", tk.END)

    # ---- Flash 信息 / 存储检测 ----
    def _refresh_info(self):
        if not self.client or not self.ser or not self.ser.is_open:
            messagebox.showwarning("提示", "请先连接串口。")
            return
        self.lbl_store_status.configure(text="检测中…", style="Dim.TLabel")
        def worker():
            try:
                cap, sec = self.client.info()
                jedec = self.client.chip_id()
                st = self.client.storage_info()
                self.msg_queue.put(("info", "", (cap, sec, jedec, st)))
            except Exception as e:
                self.msg_queue.put(("info_error", "", str(e)))
        threading.Thread(target=worker, daemon=True).start()

    def _apply_info(self, cap, sec, jedec, st):
        model = CHIP_NAME_BY_ID.get(jedec, "未知芯片")
        self.info_vars["model"].set(model)
        self.info_vars["jedec"].set(jedec or "未读到")
        self.info_vars["cap"].set("%d KB" % (cap // 1024))
        self.info_vars["sector"].set("%d B" % sec)
        self.info_vars["fw"].set("CLI v1.2")

        used, free = st["used"], st["free"]
        byte_ratio = st["ratio"] * 100.0                       # 字节口径（精确）
        sector_ratio = st.get("sector_ratio", st["ratio"]) * 100.0  # 扇区口径（进度条）
        self.store_vars["used"].set("%d B" % used)
        self.store_vars["free"].set("%d B" % free)
        self.store_vars["ratio"].set("%.1f%%" % byte_ratio)
        self.store_vars["sectors"].set("%d / %d" % (st["used_sectors"], NOTE_SECTORS))
        # 进度条按"扇区占用率"：存 1 字节也占 1 个 4KB 扇区 → 至少 12.5%，肉眼可见
        self.usage_var.set(sector_ratio)
        if sector_ratio >= 90:
            self.usage_bar.configure(style="full.Horizontal.TProgressbar")
        elif sector_ratio >= 50:
            self.usage_bar.configure(style="warn.Horizontal.TProgressbar")
        else:
            self.usage_bar.configure(style="ok.Horizontal.TProgressbar")

        if st["has_data"]:
            self.lbl_store_status.configure(
                text="● 有效数据 · 正文 %d B · 已占 %d 扇区(%.0f%%) · 还可再存 %d B"
                     % (st["text_len"], st["used_sectors"], sector_ratio, free),
                foreground=C_OK)
        else:
            self.lbl_store_status.configure(
                text="○ 空 / 无有效数据 · 最多可存 %d B 正文" % free,
                foreground=C_TEXT3)

        # 状态栏同步
        self.sb_chip.configure(text="芯片: " + model)
        self.sb_fw.configure(text="固件: CLI v1.2")
        self.sb_cap.configure(text="容量: %d KB / 记事本 %d KB" % (cap // 1024, NOTE_CAPACITY // 1024))

    # ---- 连接 / 断开（后台线程，绝不卡 UI）----
    def _toggle_connect(self):
        if self.ser and self.ser.is_open:
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        port = self._port_device()
        if not port:
            messagebox.showwarning("提示", "请先选择串口，或点【自动检测】。")
            return
        if self.connecting or self.scanning:
            return
        self.connecting = True
        self.btn_connect.configure(state="disabled", text="连接中…")
        self.lbl_status.configure(text="● 连接中…", style="StatusBusy.TLabel")
        self._sb("正在连接 " + port + " …", "busy")
        baud = int(self.baud_var.get())

        def worker():
            s = None
            try:
                s = serial.Serial(port, baud, timeout=2)
                s.dtr = False
                s.rts = False
                time.sleep(0.3)
                client = FlashClient(s, trace=self._on_trace)
                startup = client.drain_startup()   # 硬上限 2 秒，不会卡
                if client.ping():
                    self.msg_queue.put(("connect_ok", port, s, client))
                    return
                # ping 失败：给精准诊断
                if startup:
                    detail = "能看到开机信息，但发 P 无回应——请确认烧的是 CLI v1.2 固件。"
                else:
                    detail = ("完全没读到下位机输出——检查 TX/RX 接线、COM 口、"
                              "是否烧了 CLI 固件；并先关闭其它占用该串口的程序。")
                s.close()
                self.msg_queue.put(("connect_fail", port, detail))
            except Exception as e:
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
                self.msg_queue.put(("connect_fail", port, str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _auto_detect(self):
        """自动检测：先按芯片优先级排序（CH340 等 USB-TTL 在最前），
        再按此顺序探测，找出会回 OK PONG 的下位机并自动连接。

        这样即便电脑有一堆蓝牙串口，也会优先探测 CH340 开发板，又快又准。
        """
        if self.connecting or self.scanning:
            return
        if self.ser and self.ser.is_open:
            messagebox.showwarning("提示", "请先断开当前连接，再自动检测。")
            return
        self.scanning = True
        self.btn_auto.configure(state="disabled", text="检测中…")
        self.btn_connect.configure(state="disabled")
        baud = int(self.baud_var.get())

        def worker():
            items = sorted_ports()                       # [(device, 显示文本), ...] 已按优先级排序
            if not items:
                self.msg_queue.put(("scan_done", None))
                return
            self.msg_queue.put(("scan_progress",
                                "发现 %d 个串口（USB-TTL 优先），逐一探测…" % len(items)))
            found = None
            for i, (dev, disp) in enumerate(items):
                self.msg_queue.put(("scan_progress", "探测 %d/%d：%s" % (i + 1, len(items), disp)))
                ok, _ = FlashClient.probe_port(dev, baud)
                if ok:
                    found = dev
                    break
            self.msg_queue.put(("scan_done", found))

        threading.Thread(target=worker, daemon=True).start()

    def _disconnect(self):
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None
        self.client = None
        self.btn_connect.configure(state="normal", text="连接")
        self.lbl_status.configure(text="● 未连接", style="StatusOff.TLabel")
        self.btn_manual.configure(state="disabled")
        self._set_busy(True)
        self._sb("● 已断开", "off")
        for var in self.info_vars.values():
            var.set("—")
        for var in self.store_vars.values():
            var.set("—")
        self.usage_var.set(0.0)
        self.usage_bar.configure(style="ok.Horizontal.TProgressbar")
        self.lbl_store_status.configure(text="未连接 · 连接后可检测剩余空间", style="Dim.TLabel")
        self.sb_chip.configure(text="芯片: —")
        self.sb_fw.configure(text="固件: —")
        self.sb_cap.configure(text="容量: —")

    # ---- 手动命令 ----
    def _on_manual_send(self):
        if not self.ser or not self.ser.is_open or not self.client:
            messagebox.showwarning("提示", "请先连接串口。")
            return
        cmd = self.manual_var.get().strip()
        if not cmd:
            return
        self.btn_manual.configure(state="disabled")
        def worker():
            try:
                resp = self.client.raw_cmd(cmd)
                if resp is None:
                    self.msg_queue.put(("progress", "", "手动命令无响应：" + cmd))
                else:
                    self.msg_queue.put(("progress", "", "手动命令响应：" + resp))
            except Exception as e:
                self.msg_queue.put(("trace", "ERR", str(e)))
            finally:
                self.msg_queue.put(("manual_done", "", None))
        threading.Thread(target=worker, daemon=True).start()

    # ---- 记事本操作 ----
    def _on_open(self):
        self._run_worker("打开", self.client.open_notes)

    def _on_save(self):
        text = self.text.get("1.0", tk.END)
        self._run_worker("保存", lambda: self.client.save_notes(text, self._progress))

    def _on_clear(self):
        if not messagebox.askyesno("确认", "确定要清空 Flash 里的记事本吗？此操作不可撤销。"):
            return
        self._run_worker("清空", self.client.clear_notes)

    def _on_new(self):
        self.text.delete("1.0", tk.END)

    def _run_worker(self, name, fn):
        self._set_busy(True)
        self.lbl_info.configure(text=name + "中...")
        def worker():
            try:
                result = fn()
                self.msg_queue.put(("done", name, result))
            except Exception as e:
                self.msg_queue.put(("error", name, str(e)))
                self.msg_queue.put(("trace", "ERR", name + "失败：" + str(e)))
        threading.Thread(target=worker, daemon=True).start()

    def _progress(self, msg):
        self.msg_queue.put(("progress", "", msg))

    def _poll_queue(self):
        try:
            while True:
                msg = self.msg_queue.get_nowait()
                kind = msg[0]
                if kind == "progress":
                    self.lbl_info.configure(text=msg[2])
                elif kind == "trace":
                    self._append_monitor(msg[1], msg[2])
                elif kind == "manual_done":
                    self.btn_manual.configure(state="normal")
                elif kind == "info":
                    self._apply_info(*msg[2])
                elif kind == "info_error":
                    self.lbl_store_status.configure(text="检测失败：" + msg[2], foreground=C_ERR)
                elif kind == "connect_ok":
                    port, s, client = msg[1], msg[2], msg[3]
                    self.ser, self.client = s, client
                    self.connecting = False
                    self.btn_connect.configure(state="normal", text="断开")
                    self.lbl_status.configure(text="● 已连接 " + port, style="StatusOn.TLabel")
                    self._sb("● 已连接 " + port + " @ " + self.baud_var.get(), "ok")
                    self.btn_manual.configure(state="normal")
                    self._set_busy(False)
                    self._refresh_info()
                elif kind == "connect_fail":
                    port, detail = msg[1], msg[2]
                    self.connecting = False
                    self.btn_connect.configure(state="normal", text="连接")
                    self.lbl_status.configure(text="● 未连接", style="StatusOff.TLabel")
                    self._sb("● 连接失败：" + port, "err")
                    messagebox.showerror("连接失败", detail)
                elif kind == "scan_progress":
                    self._sb("◈ " + msg[1], "busy")
                elif kind == "scan_done":
                    found = msg[1]
                    self.scanning = False
                    self.btn_auto.configure(state="normal", text="◈ 自动检测")
                    self.btn_connect.configure(state="normal")
                    if found:
                        # 优先用带芯片标签的显示文本回填下拉框；找不到映射就用纯 device
                        disp = found
                        for d, dev in self._port_map.items():
                            if dev == found:
                                disp = d
                                break
                        self.port_var.set(disp)
                        self._sb("◈ 找到下位机：" + found + "，正在连接…", "ok")
                        self._connect()
                    else:
                        self._sb("◈ 未找到下位机，请检查接线/固件/波特率", "err")
                        messagebox.showinfo(
                            "自动检测",
                            "没有找到下位机。\n请检查：\n"
                            "  1) USB-TTL 的 TX→PA10、RX→PA9，且共地；\n"
                            "  2) 已烧录 CLI 固件；\n"
                            "  3) 波特率 115200；\n"
                            "  4) 关闭其它占用串口的程序。")
                elif kind == "done":
                    name, payload = msg[1], msg[2]
                    if name == "打开":
                        self.text.delete("1.0", tk.END)
                        self.text.insert("1.0", payload)
                        self.lbl_info.configure(text="已读取 %d 字符" % len(payload))
                    else:
                        self.lbl_info.configure(text=name + "成功")
                    if name in ("保存", "清空"):
                        self._refresh_info()
                    self._set_busy(False)
                elif kind == "error":
                    name, payload = msg[1], msg[2]
                    messagebox.showerror(name + "失败", payload)
                    self.lbl_info.configure(text=name + "失败")
                    self._set_busy(False)
        except queue.Empty:
            pass
        # 状态栏时钟每秒刷新
        self.sb_time.configure(text=time.strftime("%Y-%m-%d  %H:%M:%S"))
        self.root.after(100, self._poll_queue)

    def _set_busy(self, busy):
        state = "disabled" if busy else "normal"
        for b in (self.btn_open, self.btn_save, self.btn_clear):
            b.configure(state=state)


if __name__ == "__main__":
    root = tk.Tk()
    app = NotepadApp(root)
    root.mainloop()
