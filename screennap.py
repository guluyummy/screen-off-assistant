# -*- coding: utf-8 -*-
"""
熄屏助手 (ScreenNap)
- 立即关闭笔记本屏幕（背光熄灭），系统与后台程序继续运行
- 熄屏期间临时申请「系统保持唤醒」，防止电源计划把电脑送入睡眠
- 熄屏期间持续自检会话是否被系统锁上，并在日志里如实记录
- 检测到鼠标/键盘操作（即你回来了）后立刻解除，回到原桌面
"""

import ctypes
import ctypes.wintypes as wt
import atexit
import json
import os
import subprocess
import sys
import time
import threading
import traceback
import math
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox

from PIL import Image, ImageDraw, ImageFilter, ImageTk

try:
    from icon_data import ICON_B64
except Exception:
    ICON_B64 = None

APP_NAME = "熄屏助手"
APP_VER = "2.5.1"
# 窗口设计尺寸：宽 400、高 = 400 / 0.618 ≈ 647（竖版黄金比例，宽:高 = 0.618）
WIN_W = 400
PHI_W = 0.618

# ---------------------------------------------------------------- Win32 相关
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SMTO_ABORTIFHUNG = 0x0002

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

_user32.SendMessageTimeoutW.argtypes = [
    wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
_user32.SendMessageTimeoutW.restype = wt.LPARAM
_user32.GetLastInputInfo.argtypes = [ctypes.c_void_p]
_user32.GetLastInputInfo.restype = wt.BOOL
_user32.OpenInputDesktop.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_user32.OpenInputDesktop.restype = wt.HANDLE
_user32.GetUserObjectInformationW.argtypes = [
    wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD,
    ctypes.POINTER(wt.DWORD)]
_user32.CloseDesktop.argtypes = [wt.HANDLE]
_kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
_kernel32.SetThreadExecutionState.restype = ctypes.c_uint


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def last_input_tick():
    """返回最后一次键鼠输入的 tick 计数，用于判断用户是否回来了。"""
    li = LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(li)):
        return 0
    return int(li.dwTime)


def session_desktop_name():
    """当前接收输入的桌面名。Default = 已登录未锁定；其余多为锁定/登录界面。"""
    try:
        h = _user32.OpenInputDesktop(0, False, 0x0001 | 0x0100)
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(256)
        need = wt.DWORD(0)
        ok = _user32.GetUserObjectInformationW(
            h, 2, buf, ctypes.sizeof(buf), ctypes.byref(need))
        _user32.CloseDesktop(h)
        return buf.value if ok else ""
    except Exception:
        return ""


def session_locked():
    name = session_desktop_name()
    return bool(name) and name.lower() != "default"


# ------------------------------------------------------------ 现代待机 / 登录策略
_NO_WINDOW = 0x08000000
FIX_RESULT = os.path.join(os.environ.get("TEMP", "."), "screennap_fix.json")


def _run(cmd, timeout=20):
    """执行命令，返回 (rc, 输出文本)。"""
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           startupinfo=si, creationflags=_NO_WINDOW)
        msg = (r.stderr or r.stdout or b"").decode("mbcs", "replace").strip()
        return r.returncode, msg
    except Exception as e:
        return -1, repr(e)


def is_modern_standby():
    """本机是否使用现代待机（S0 低电量待机）。"""
    rc, txt = _run(["powercfg", "/a"], timeout=10)
    return "S0" in txt


def _screensaver_key():
    import winreg
    return winreg, winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop"


def get_screensaver_secure():
    try:
        winreg, hive, path = _screensaver_key()
        with winreg.OpenKey(hive, path) as k:
            return winreg.QueryValueEx(k, "ScreenSaverIsSecure")[0]
    except Exception:
        return None


def set_screensaver_secure(value):
    """关闭/恢复「在恢复时显示登录屏幕」，不需要管理员。"""
    try:
        import winreg
        path = r"Control Panel\Desktop"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "ScreenSaverIsSecure", 0, winreg.REG_SZ,
                              str(value))
        return True
    except Exception:
        return False


# ------------------------------------------------------------ 随包驱动
def resource_dir():
    """打包后是解包临时目录，开发时是脚本目录。"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(base, "vdd_bundle")
    return d if os.path.isdir(d) else os.path.dirname(os.path.abspath(__file__))


def driver_files_ok(path=None):
    d = path or resource_dir()
    return all(os.path.exists(os.path.join(d, f)) for f in
               ("devcon.exe", "MttVDD.inf", "MttVDD.dll", "mttvdd.cat"))


def run_driver_job(action, driver_dir=None):
    """提权进程入口：安装 / 卸载虚拟显示驱动。"""
    d = driver_dir or resource_dir()
    steps = []
    ok = False
    if action == "install":
        if not driver_files_ok(d):
            steps.append({"cmd": "check", "rc": -1, "msg": "随包驱动文件缺失"})
        else:
            rc, msg = _run([os.path.join(d, "devcon.exe"), "install",
                            os.path.join(d, "MttVDD.inf"), r"Root\MttVDD"],
                           timeout=120)
            steps.append({"cmd": "devcon install", "rc": rc, "msg": msg})
            ok = rc == 0
    else:
        rc, msg = _run([os.path.join(d, "devcon.exe"), "remove",
                        r"Root\MttVDD"], timeout=120)
        steps.append({"cmd": "devcon remove", "rc": rc, "msg": msg})
        ok = rc == 0
    try:
        with open(FIX_RESULT, "w", encoding="utf-8") as fh:
            json.dump({"job": action, "ok": ok, "steps": steps}, fh,
                      ensure_ascii=False)
    except Exception:
        pass
    return 0 if ok else 1


def run_privileged_job(job):
    setting = "0" if job == "fix" else "1"
    steps = []
    ok = True
    for cmd in (
        ["powercfg", "/setacvalueindex", "SCHEME_CURRENT", "SUB_NONE",
         "CONSOLELOCK", setting],
        ["powercfg", "/setdcvalueindex", "SCHEME_CURRENT", "SUB_NONE",
         "CONSOLELOCK", setting],
        ["powercfg", "/setactive", "SCHEME_CURRENT"],
    ):
        rc, msg = _run(cmd)
        steps.append({"cmd": " ".join(cmd[1:]), "rc": rc, "msg": msg})
        if rc != 0:
            ok = False
    try:
        with open(FIX_RESULT, "w", encoding="utf-8") as fh:
            json.dump({"job": job, "ok": ok, "steps": steps}, fh,
                      ensure_ascii=False)
    except Exception:
        pass
    return 0 if ok else 1


# ---------------------------------------------------------------- 屏幕亮度
def _ps(cmd, timeout=10):
    """跑一段 PowerShell，返回输出文本（失败返回 None）。"""
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, timeout=timeout, startupinfo=si,
            creationflags=_NO_WINDOW)
        if r.returncode != 0:
            return None
        return r.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return None


def read_brightness():
    out = _ps("(Get-CimInstance -Namespace root/WMI "
              "-ClassName WmiMonitorBrightness).CurrentBrightness")
    try:
        return int(str(out).split()[0])
    except Exception:
        return None


def set_brightness(value):
    cmd = ("Get-CimInstance -Namespace root/WMI "
           "-ClassName WmiMonitorBrightnessMethods | ForEach-Object { "
           f"Invoke-CimMethod -InputObject $_ -MethodName WmiSetBrightness "
           f"-Arguments @{{Timeout=1; Brightness={int(value)}}} }} | Out-Null")
    return _ps(cmd) is not None


# 记录压暗前的亮度，任何退出路径都还原，避免留下黑屏
_DIM = {"prev": None}


def _restore_dim_on_exit():
    prev = _DIM["prev"]
    if prev is not None:
        _DIM["prev"] = None
        try:
            set_brightness(prev)
        except Exception:
            pass


atexit.register(_restore_dim_on_exit)

# 隐私屏状态：任何退出路径都必须把物理屏恢复回来
_PRIV = {"on": False}


def _restore_privacy_on_exit():
    if _PRIV["on"]:
        _PRIV["on"] = False
        try:
            privacy_restore()
        except Exception:
            pass


atexit.register(_restore_privacy_on_exit)


# ---------------------------------------------------------------- 显示拓扑
# 通过 SetDisplayConfig 切换拓扑：只应用、不写数据库，重启必回原状
SDC_APPLY = 0x80
TOPO_INTERNAL = 0x1
TOPO_EXTEND = 0x4
TOPO_EXTERNAL = 0x8


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("DeviceName", wt.WCHAR * 32),
                ("DeviceString", wt.WCHAR * 128), ("StateFlags", wt.DWORD),
                ("DeviceID", wt.WCHAR * 128), ("DeviceKey", wt.WCHAR * 128)]


_user32.EnumDisplayDevicesW.argtypes = [
    wt.LPCWSTR, wt.DWORD, ctypes.POINTER(_DISPLAY_DEVICEW), wt.DWORD]
_user32.SetDisplayConfig.argtypes = [
    wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD]
_user32.SetDisplayConfig.restype = ctypes.c_long


def list_displays(only_active=False):
    out = []
    i = 0
    while True:
        d = _DISPLAY_DEVICEW()
        d.cb = ctypes.sizeof(d)
        if not _user32.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
            break
        if (not only_active) or (d.StateFlags & 0x1):
            out.append((d.DeviceName, d.DeviceString, d.DeviceID,
                        bool(d.StateFlags & 0x1)))
        i += 1
    return out


def _is_virtual(name, devid):
    """只认本程序随包的 VDD（Root\\MttVDD）。

    不能只看名字里的 "Virtual"——GameViewer / ToDesk / 向日葵 等软件
    也会注册名为 "XXX Virtual Display Adapter" 的适配器，但它们只认
    自己客户端的指令，切拓扑时挂不上，会造成误判。
    """
    return "mttvdd" in (devid or "").lower()


def vdd_installed():
    """随包虚拟显示驱动是否已安装。"""
    return any(_is_virtual(s, i) for _, s, i, _a in list_displays())


def physical_active():
    return any(not _is_virtual(s, i) for _, s, i, _a in list_displays(True))


def set_topology(flag):
    try:
        return int(_user32.SetDisplayConfig(0, None, 0, None,
                                            SDC_APPLY | flag))
    except Exception:
        return -1


def privacy_switch_to_virtual():
    """把桌面输出切到虚拟屏、关掉物理屏。返回是否成功。"""
    set_topology(TOPO_EXTEND)       # 先把虚拟屏挂上
    time.sleep(0.7)
    rc = set_topology(TOPO_EXTERNAL)  # 只留外部（虚拟）屏
    time.sleep(0.6)
    return rc == 0 and not physical_active()


def privacy_restore():
    """恢复物理屏、撤掉虚拟屏。"""
    rc = set_topology(TOPO_INTERNAL)
    time.sleep(0.4)
    return rc == 0 and physical_active()


class Keeper:
    """在独立线程里持有电源请求，直到主动释放。
    keep_display=True 时同时持有点亮请求——这是本机「后台不被挂起」的关键：
    显示一灭，Windows 就进连接待机（CPU 停摆、网络断、进程被冻结）。
    """

    def __init__(self):
        self._event = threading.Event()
        self._thread = None
        self.active = False
        self.flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED

    def start(self, keep_display=False):
        if self.active:
            return
        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        if keep_display:
            flags |= ES_DISPLAY_REQUIRED
        self.flags = flags
        self._event.clear()
        self.active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            while True:
                _kernel32.SetThreadExecutionState(ctypes.c_uint(self.flags))
                if self._event.wait(1.0):
                    break
        finally:
            _kernel32.SetThreadExecutionState(ctypes.c_uint(ES_CONTINUOUS))

    def stop(self):
        if not self.active:
            return
        self.active = False
        self._event.set()


# ---------------------------------------------------------------- 配置持久化
def _cfg_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "ScreenNap")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return os.path.join(d, "config.json")


def load_cfg():
    try:
        with open(_cfg_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(data):
    try:
        with open(_cfg_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


# ---------------------------------------------------------------- 外观参数
# 墨蓝底 + 白按钮：白色圆形主开关与图标里的白月亮呼应，其余全部退到背景里。
BG = "#0B1C33"
PANEL = "#102846"
PANEL_HI = "#17365E"
LINE = "#284C7A"
FG = "#F3F7FF"
MUTED = "#96B0D2"
ACCENT = "#FFFFFF"
ACCENT_HI = "#EAF3FF"
ACCENT_LO = "#C9DCF6"
INK = "#0C2444"
BLUE = "#5B96F2"
BLUE_DEEP = "#2E60B8"
BLUE_LIGHT = "#8FBEFF"
OK = "#8FD9BE"
WARN = "#F4C97E"
LOG_BG = "#08162A"
LOG_FG = "#B6C9E2"
# 兼容旧引用
CARD = PANEL
CARD2 = PANEL_HI

HOLD_CHOICES = [
    ("15 分钟", 15),
    ("30 分钟", 30),
    ("60 分钟", 60),
    ("120 分钟", 120),
    ("300 分钟", 300),
    ("直到我回来", 0),
    ("不干预（只熄屏）", -1),
]


def _rgb(hexstr):
    h = hexstr.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _mix(c1, c2, t):
    return tuple(int(round(c1[i] + (c2[i] - c1[i]) * t)) for i in range(3))


# ---------------------------------------------------------------- 抗锯齿图形（Pillow 超采样）
def _ring_box(cx, cy, r, w):
    """以 r 为圆心半径、w 为线宽的外接方框（Pillow 描边向内收，故外扩 w/2）。"""
    o = r + w / 2.0
    return [cx - o, cy - o, cx + o, cy + o]


def _draw_power(d, cx, cy, r, w, color, ss=1):
    """电源符号：上方留缺口的圆环 + 竖杠，全部圆头收尾。"""
    col = _rgb(color)
    iw = max(1, int(round(w)))
    bbox = _ring_box(cx, cy, r, w)
    # 缺口在正上方（240°~300°），分两段画避免部分版本 arc 不环绕
    d.arc(bbox, 300, 360, fill=col, width=iw)
    d.arc(bbox, 0, 240, fill=col, width=iw)
    for ang in (300, 240):
        a = math.radians(ang)
        ex = cx + r * math.cos(a)
        ey = cy + r * math.sin(a)
        d.ellipse([ex - w / 2, ey - w / 2, ex + w / 2, ey + w / 2], fill=col)
    top, bot = cy - r, cy - r * 0.08
    d.line([(cx, top), (cx, bot)], fill=col, width=iw)
    for yy in (top, bot):
        d.ellipse([cx - w / 2, yy - w / 2, cx + w / 2, yy + w / 2], fill=col)


def _dial_ss(S):
    """超采样倍数：小尺寸 3x；约 2x DPI（S≥200）起用 2x，配 LANCZOS 边缘几乎无差。"""
    return 3 if S < 200 else 2


def _gradient_strip(width, height, top, bot):
    """竖向渐变：只生成 1px 宽的柱再横向拉伸，比逐行画整幅快得多。"""
    col = Image.new("RGB", (1, height))
    px = col.load()
    span = max(1, height - 1)
    for i in range(height):
        px[0, i] = _mix(top, bot, i / span)
    return col.resize((width, height), Image.NEAREST)


def _dial_super(S, state, hover=False, down=False, focus=False):
    """在超采样分辨率下绘制圆钮底图（未缩小），S 为最终物理像素。"""
    ss = _dial_ss(S)
    N = max(1, int(round(S))) * ss
    U = N / 158.0
    cx = cy = N / 2.0
    r_knob, r_ring, r_focus = 57.0 * U, 65.0 * U, 70.5 * U
    bg = _rgb(BG)

    if state == "idle":
        # 冷光晕很软：四分之一分辨率做模糊再放大，肉眼无差却省掉整幅高斯模糊
        gN = max(24, N // 4)
        gU = gN / 158.0
        gcx = gcy = gN / 2.0
        alpha = (54 if hover else (38 if down else 26)) / 255.0
        gcol = _mix(bg, (86, 146, 242), alpha)
        glow = Image.new("RGB", (gN, gN), bg)
        rr = (57.0 + 5.0) * gU
        ImageDraw.Draw(glow).ellipse(
            [gcx - rr, gcy - rr, gcx + rr, gcy + rr], fill=gcol)
        glow = glow.filter(ImageFilter.GaussianBlur(5.2 * gU))
        img = glow.resize((N, N), Image.BILINEAR)
    else:
        img = Image.new("RGB", (N, N), bg)

    d = ImageDraw.Draw(img)

    if state == "idle":
        hot = hover or down
        ring_col = BLUE_LIGHT if hot else "#274B78"
        rw = max(1.0, (1.8 if hot else 1.4) * U)
        d.ellipse(_ring_box(cx, cy, r_ring, rw), outline=_rgb(ring_col),
                  width=max(1, int(round(rw))))
    elif state == "countdown":
        rw = max(2.0, 4.0 * U)
        d.ellipse(_ring_box(cx, cy, r_ring, rw), outline=_rgb("#234A78"),
                  width=max(1, int(round(rw))))
    else:                              # off
        rw = max(1.0, 1.4 * U)
        d.ellipse(_ring_box(cx, cy, r_ring, rw), outline=_rgb(LINE),
                  width=max(1, int(round(rw))))

    # 圆面
    if state == "idle":
        if down:
            top, bot = (228, 239, 252), (192, 211, 238)
        elif hover:
            top, bot = (255, 255, 255), (226, 237, 252)
        else:
            top, bot = (252, 254, 255), (223, 234, 249)
        y0 = int(math.floor(cy - r_knob))
        y1 = int(math.ceil(cy + r_knob)) + 1
        span = max(1, y1 - y0)
        strip = _gradient_strip(N, span, top, bot)
        mask = Image.new("L", (N, span), 0)
        ImageDraw.Draw(mask).ellipse(
            [cx - r_knob, cy - r_knob - y0, cx + r_knob, cy + r_knob - y0],
            fill=255)
        img.paste(strip, (0, y0), mask)
        d = ImageDraw.Draw(img)
        # 极细的边缘过渡，避免白面与墨蓝直接碰撞显得生硬
        rim_w = max(1.0, 1.0 * U)
        d.ellipse(_ring_box(cx, cy, r_knob - rim_w * 0.4, rim_w),
                  outline=_rgb("#D7E5F8"), width=max(1, int(round(rim_w))))
        _draw_power(d, cx, cy - 9.5 * U, 22.5 * U, 5.4 * U, INK)
    elif state == "countdown":
        d.ellipse([cx - r_knob, cy - r_knob, cx + r_knob, cy + r_knob],
                  fill=_rgb(PANEL_HI), outline=_rgb("#2E5587"),
                  width=max(1, int(round(1.2 * U))))
    else:
        d.ellipse([cx - r_knob, cy - r_knob, cx + r_knob, cy + r_knob],
                  fill=_rgb("#0F2745"), outline=_rgb(LINE),
                  width=max(1, int(round(1.2 * U))))
        _draw_power(d, cx, cy - 9.5 * U, 22.0 * U, 4.8 * U, MUTED)

    if focus:
        fw = max(1.0, 1.7 * U)
        d.ellipse(_ring_box(cx, cy, r_focus, fw), outline=_rgb(BLUE_LIGHT),
                  width=max(1, int(round(fw))))
    return img


def _draw_ring_arc(d, N, frac, focus=False):
    """在超采样底图上画倒计时圆环（白色弧 + 圆头端点）。"""
    U = N / 158.0
    cx = cy = N / 2.0
    r_ring, r_focus = 65.0 * U, 70.5 * U
    rw = max(2.0, 4.0 * U)
    a0 = 270.0
    a1 = 270.0 + 360.0 * max(0.0, min(1.0, frac))
    col = _rgb(FG)
    d.arc(_ring_box(cx, cy, r_ring, rw), a0, a1, fill=col,
          width=max(2, int(round(rw))))
    for ang in (a0, a1):
        ar = math.radians(ang)
        px_ = cx + r_ring * math.cos(ar)
        py_ = cy + r_ring * math.sin(ar)
        d.ellipse([px_ - rw / 2, py_ - rw / 2, px_ + rw / 2, py_ + rw / 2],
                  fill=col)
    if focus:
        fw = max(1.0, 1.7 * U)
        d.ellipse(_ring_box(cx, cy, r_focus, fw), outline=_rgb(BLUE_LIGHT),
                  width=max(1, int(round(fw))))


def _dial_count_base(S):
    """倒计时静态底图（超采样分辨率，含圆面与灰色轨道环），一次渲染反复复用。"""
    return _dial_super(S, "countdown")


def _dial_count_frame(S, base, frac, focus=False):
    """倒计时单帧：复制静态底图 → 只画圆环 → 缩小。"""
    img = base.copy()
    _draw_ring_arc(ImageDraw.Draw(img), img.size[0], frac, focus)
    if img.size != (S, S):
        img = img.resize((S, S), Image.LANCZOS)
    return img


def _dial_image(S, state, hover=False, down=False, focus=False, frac=1.0):
    """渲染圆形主开关整图（不含文字）。S 为最终物理像素，按 158 设计网格等比缩放。"""
    img = _dial_super(S, state, hover, down, focus)
    if state == "countdown":
        _draw_ring_arc(ImageDraw.Draw(img), img.size[0], frac, focus)
    if img.size != (S, S):
        img = img.resize((S, S), Image.LANCZOS)
    return img


UI_SS = 4      # 小控件圆角的超采样倍数


def _aa_round(W, H, fn, bg=BG, ss=UI_SS):
    """小控件超采样绘制：圆角、箭头等在 ss 倍画布上画完再 LANCZOS 缩回，边缘平滑。"""
    img = Image.new("RGB", (W * ss, H * ss), _rgb(bg))
    fn(ImageDraw.Draw(img), W * ss, H * ss)
    return img.resize((W, H), Image.LANCZOS)


def _seg_image(W, H, s, x0, x1, has_active, focus):
    """分段按钮底图：4px 圆角扁平，选中段为白色圆角块。"""
    def draw(d, Wn, Hn):
        S = s * UI_SS
        r = max(1.0, 4.0 * S)
        d.rounded_rectangle([0, 0, Wn - 1, Hn - 1], radius=r,
                            fill=_rgb(PANEL), outline=_rgb(LINE),
                            width=max(1, int(round(1.0 * S))))
        if has_active:
            pad = max(1.0, 2.0 * S)
            d.rounded_rectangle([x0 * UI_SS + pad, pad,
                                 x1 * UI_SS - pad, Hn - 1 - pad],
                                radius=max(1.0, 3.0 * S), fill=_rgb(ACCENT))
        if focus:
            d.rounded_rectangle([0, 0, Wn - 1, Hn - 1], radius=r,
                                outline=_rgb(BLUE_LIGHT),
                                width=max(1, int(round(1.2 * S))))
    return _aa_round(W, H, draw)


def _dd_image(W, H, s, focus=False, opened=False, hover=False):
    """下拉框底图：4px 圆角扁平 + 抗锯齿 V 形小箭头。"""
    def draw(d, Wn, Hn):
        S = s * UI_SS
        r = max(1.0, 4.0 * S)
        if opened:
            edge, fill = BLUE_LIGHT, PANEL_HI
        elif focus:
            edge, fill = BLUE_LIGHT, PANEL
        elif hover:
            edge, fill = "#3E6BA6", PANEL
        else:
            edge, fill = LINE, PANEL
        d.rounded_rectangle([0, 0, Wn - 1, Hn - 1], radius=r,
                            fill=_rgb(fill), outline=_rgb(edge),
                            width=max(1, int(round(1.0 * S))))
        ax = Wn - 16.0 * S
        ay = Hn / 2.0 + 0.3 * S
        aw, ah = 4.0 * S, 2.1 * S
        lw = max(1, int(round(1.5 * S)))
        col = _rgb(BLUE_LIGHT if (opened or focus) else MUTED)
        d.line([(ax - aw, ay - ah), (ax, ay + ah)], fill=col, width=lw)
        d.line([(ax + aw, ay - ah), (ax, ay + ah)], fill=col, width=lw)
    return _aa_round(W, H, draw)


def _menu_image(W, H, s, hover_row, pad_y, item_h):
    """下拉菜单浮层底图：4px 圆角面板 + 悬停行的圆角高亮。"""
    def draw(d, Wn, Hn):
        S = s * UI_SS
        r = max(1.0, 4.0 * S)
        d.rounded_rectangle([0, 0, Wn - 1, Hn - 1], radius=r,
                            fill=_rgb(PANEL), outline=_rgb(LINE),
                            width=max(1, int(round(1.0 * S))))
        if hover_row is not None:
            y0 = (pad_y + hover_row * item_h - 1) * UI_SS
            y1 = (pad_y + (hover_row + 1) * item_h + 1) * UI_SS
            pad = max(1.0, 3.0 * S)
            d.rounded_rectangle([pad, y0, Wn - 1 - pad, y1],
                                radius=max(1.0, 3.0 * S), fill=_rgb(PANEL_HI))
    return _aa_round(W, H, draw)


def _toggle_image(W, H, on, focus=False, s=1.0):
    """扁平小号滑块开关：4px 微圆角，开启为暗一档的钢蓝，纯色无发光/渐变。"""
    def draw(d, Wn, Hn):
        S = s * UI_SS
        r = max(1.0, 4.0 * S)
        if on:
            d.rounded_rectangle([0, 0, Wn - 1, Hn - 1], radius=r,
                                fill=_rgb("#3A6AA8"))
        else:
            d.rounded_rectangle([0, 0, Wn - 1, Hn - 1], radius=r,
                                fill=_rgb(PANEL_HI), outline=_rgb(LINE),
                                width=max(1, int(round(1.0 * S))))
        kh = Hn - 6.0 * S
        kx = (Wn - 3.0 * S - kh) if on else 3.0 * S
        ky = 3.0 * S
        d.rounded_rectangle([kx, ky, kx + kh, ky + kh],
                            radius=max(1.0, 3.0 * S),
                            fill=(255, 255, 255) if on else _rgb("#B9CCE6"))
        if focus:
            d.rounded_rectangle([0, 0, Wn - 1, Hn - 1], radius=r,
                                outline=_rgb(BLUE_LIGHT),
                                width=max(1, int(round(1.4 * S))))
    return _aa_round(W, H, draw)


class PowerDial(tk.Canvas):
    """圆形主开关：Pillow 超采样底图 + 原生文字，无锯齿。倒计时逐帧平滑收环。"""

    def __init__(self, parent, size, scale, font_body, font_disp, command=None):
        super().__init__(parent, width=size, height=size, bg=BG, bd=0,
                         highlightthickness=0, takefocus=1, cursor="hand2")
        self.S = size
        self.s = scale
        self.k = size / 158.0        # 圆钮内文字/位置随圆钮尺寸等比缩放
        self.font_body = font_body
        self.font_disp = font_disp
        self.command = command
        self.state = "idle"
        self.count = 3
        self.progress = 1.0
        self._hover = False
        self._down = False
        self._focus = False
        self._photos = {}
        self._count_base = None
        self._frame_photo = None
        self.bind("<Button-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<FocusIn>", self._focus_in)
        self.bind("<FocusOut>", self._focus_out)
        self.bind("<Return>", lambda e: self._fire())
        self.bind("<space>", lambda e: self._fire())
        c = size / 2.0
        self._img_item = self.create_image(c, c)
        self._main_item = self.create_text(
            c, c, text="", font=(font_body, -self._p(13.5), "bold"))
        self._sub_item = self.create_text(
            c, c, text="", font=(font_body, -self._p(9.5), "normal"))
        self._draw()

    def _p(self, v):
        return max(1, int(round(v * self.k)))

    def set_state(self, state, count=None, progress=None):
        if state != "countdown":
            self._count_base = None      # 退出倒计时就释放底图与帧缓存
            self._frame_photo = None
        self.state = state
        if count is not None:
            self.count = max(1, int(count))
        if progress is not None:
            self.progress = max(0.0, min(1.0, float(progress)))
        elif state == "countdown" and count is not None:
            self.progress = max(0.0, min(1.0, self.count / 3.0))
        elif state != "countdown":
            self.progress = 1.0
        self._down = False
        self.configure(cursor="arrow" if state == "off" else "hand2")
        self._draw()

    def set_progress(self, progress, count=None):
        """逐帧更新倒计时圆环（progress: 剩余比例 1.0 → 0.0）。"""
        p = max(0.0, min(1.0, float(progress)))
        c = None if count is None else max(1, int(count))
        if abs(p - self.progress) < 1e-4 and (c is None or c == self.count):
            return
        self.progress = p
        if c is not None:
            self.count = c
        if self.state == "countdown":
            self._draw()

    def _inside(self, e):
        r = self.S * 0.48
        c = self.S / 2.0
        return (e.x - c) ** 2 + (e.y - c) ** 2 <= r * r

    def _fire(self):
        if self.state != "off" and self.command:
            self.command()
        return "break"

    def _press(self, e):
        self.focus_set()
        if self.state != "off" and self._inside(e):
            self._down = True
            self._draw()

    def _release(self, e):
        was = self._down
        self._down = False
        self._draw()
        if was and self._inside(e):
            self._fire()

    def _enter(self, _e):
        self._hover = True
        self._draw()

    def _leave(self, _e):
        self._hover = False
        self._down = False
        self._draw()

    def _focus_in(self, _e):
        self._focus = True
        self._draw()

    def _focus_out(self, _e):
        self._focus = False
        self._draw()

    def _photo(self):
        if self.state == "countdown":
            # 60fps 逐帧只重画圆环，并复用同一个 Tk 图像对象，避免每帧新建/销毁
            if self._count_base is None:
                self._count_base = _dial_count_base(self.S)
            im = _dial_count_frame(self.S, self._count_base,
                                   self.progress, self._focus)
            if self._frame_photo is None:
                self._frame_photo = ImageTk.PhotoImage(im)
            else:
                self._frame_photo.paste(im)
            return self._frame_photo
        key = (self.state, self._hover, self._down, self._focus)
        ph = self._photos.get(key)
        if ph is None:
            im = _dial_image(self.S, self.state, self._hover, self._down,
                             self._focus)
            if len(self._photos) >= 8:
                self._photos.clear()
            ph = ImageTk.PhotoImage(im)
            self._photos[key] = ph
        return ph

    def _draw(self):
        c = self.S / 2.0
        self.itemconfigure(self._img_item, image=self._photo())
        if self.state == "idle":
            self.itemconfigure(self._main_item, text="熄屏", fill=INK,
                               font=(self.font_body, -self._p(13.5), "bold"),
                               state="normal")
            self.coords(self._main_item, c, c + self._p(28))
            self.itemconfigure(self._sub_item, state="hidden")
        elif self.state == "countdown":
            self.itemconfigure(self._main_item, text=str(self.count), fill=FG,
                               font=(self.font_disp, -self._p(44), "bold"),
                               state="normal")
            self.coords(self._main_item, c, c - self._p(7))
            self.itemconfigure(self._sub_item, text="点击取消", fill=MUTED,
                               font=(self.font_body, -self._p(9.5), "normal"),
                               state="normal")
            self.coords(self._sub_item, c, c + self._p(30))
        else:
            self.itemconfigure(self._main_item, text="熄屏中", fill=MUTED,
                               font=(self.font_body, -self._p(10), "normal"),
                               state="normal")
            self.coords(self._main_item, c, c + self._p(26))
            self.itemconfigure(self._sub_item, state="hidden")


class ToggleSwitch(tk.Canvas):
    """扁平小号滑块开关（32×18 设计尺寸，4px 微圆角，钢蓝纯色）。"""

    def __init__(self, parent, scale, variable, command=None):
        self.s = scale
        W = max(1, int(round(32 * scale)))
        H = max(1, int(round(18 * scale)))
        super().__init__(parent, width=W, height=H, bg=BG, bd=0,
                         highlightthickness=0, takefocus=1, cursor="hand2")
        self.W, self.H = W, H
        self.var = variable
        self.command = command
        self._focus = False
        self._photos = {}
        self._photo = None
        self.bind("<Button-1>", self._click)
        self.bind("<Return>", self._key)
        self.bind("<space>", self._key)
        self.bind("<FocusIn>", self._fin)
        self.bind("<FocusOut>", self._fout)
        self._img_item = self.create_image(W / 2.0, H / 2.0)
        self._draw()

    def flip(self):
        self.var.set(not bool(self.var.get()))
        self._draw()
        if self.command:
            self.command()

    def _click(self, _e):
        self.focus_set()
        self.flip()
        return "break"

    def _key(self, _e):
        self.flip()
        return "break"

    def _fin(self, _e):
        self._focus = True
        self._draw()

    def _fout(self, _e):
        self._focus = False
        self._draw()

    def _draw(self):
        key = (bool(self.var.get()), self._focus)
        ph = self._photos.get(key)
        if ph is None:
            im = _toggle_image(self.W, self.H, key[0], key[1], self.s)
            if len(self._photos) >= 4:
                self._photos.clear()
            ph = ImageTk.PhotoImage(im)
            self._photos[key] = ph
        self._photo = ph
        self.itemconfigure(self._img_item, image=ph)


class Segmented(tk.Canvas):
    """两段式扁平圆角分段按钮：Pillow 超采样圆角底图 + 原生抗锯齿文字。"""

    def __init__(self, parent, scale, font_body, options, value, command=None):
        self.s = scale
        self.options = list(options)
        self.command = command
        px = lambda v: max(1, int(round(v * scale)))
        self.H = px(26)
        self.font = (font_body, -px(9.3), "bold")
        f = tkfont.Font(font=self.font)
        self.x = [0]
        for _val, txt in self.options:
            self.x.append(self.x[-1] + f.measure(txt) + 2 * px(11))
        self.W = self.x[-1]
        super().__init__(parent, width=self.W, height=self.H, bg=BG, bd=0,
                         highlightthickness=0, takefocus=1, cursor="hand2")
        self.active = None
        for i, (val, _t) in enumerate(self.options):
            if val == value:
                self.active = i
        self._hover = None
        self._focus = False
        self._photo = None
        self._img_item = self.create_image(0, 0, anchor="nw")
        self._texts = []
        for i, (_val, txt) in enumerate(self.options):
            cx = (self.x[i] + self.x[i + 1]) / 2.0
            self._texts.append(self.create_text(cx, self.H / 2.0, text=txt,
                                                font=self.font))
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", self._leave)
        self.bind("<FocusIn>", self._fin)
        self.bind("<FocusOut>", self._fout)
        self.bind("<Left>", lambda e: self._step(-1))
        self.bind("<Right>", lambda e: self._step(1))
        self._paint()

    def _hit(self, x):
        for i in range(len(self.options)):
            if self.x[i] <= x < self.x[i + 1]:
                return i
        return None

    def set_active(self, value):
        idx = None
        for i, (val, _t) in enumerate(self.options):
            if val == value:
                idx = i
        if idx != self.active:
            self.active = idx
            self._paint()

    def _select(self, i):
        self.active = i
        self._paint()
        if self.command:
            self.command(self.options[i][0])

    def _step(self, d):
        if self.active is None:
            return "break"
        self._select((self.active + d) % len(self.options))
        return "break"

    def _click(self, e):
        self.focus_set()
        i = self._hit(e.x)
        if i is not None and i != self.active:
            self._select(i)
        return "break"

    def _motion(self, e):
        i = self._hit(e.x)
        if i != self._hover:
            self._hover = i
            self._paint()

    def _leave(self, _e):
        if self._hover is not None:
            self._hover = None
            self._paint()

    def _fin(self, _e):
        self._focus = True
        self._paint()

    def _fout(self, _e):
        self._focus = False
        self._paint()

    def _paint(self):
        if self.active is not None:
            x0, x1 = self.x[self.active], self.x[self.active + 1]
        else:
            x0 = x1 = 0
        im = _seg_image(self.W, self.H, self.s, x0, x1,
                        self.active is not None, self._focus)
        if self._photo is None:
            self._photo = ImageTk.PhotoImage(im)
        else:
            self._photo.paste(im)
        self.itemconfigure(self._img_item, image=self._photo)
        for i, it in enumerate(self._texts):
            if i == self.active:
                col = INK
            elif i == self._hover:
                col = FG
            else:
                col = MUTED
            self.itemconfigure(it, fill=col)


class Dropdown(tk.Canvas):
    """扁平圆角下拉框：自绘 4px 圆角输入条，选项在窗口内浮层展开（同宽、左右对齐）。"""

    def __init__(self, parent, root, scale, font_body, options, value,
                 command=None):
        self.root = root
        self.s = scale
        self.options = list(options)
        self.command = command
        self.value = value if value in self.options else self.options[0]
        px = lambda v: max(1, int(round(v * scale)))
        self.H = px(26)
        self.font = (font_body, -px(9.5), "normal")
        f = tkfont.Font(font=self.font)
        tw = max(f.measure(t) for t in self.options) if self.options else 0
        self.W = tw + px(12) + px(10) + px(10) + px(11)
        super().__init__(parent, width=self.W, height=self.H, bg=BG, bd=0,
                         highlightthickness=0, takefocus=1, cursor="hand2")
        self._pad_x = px(12)
        self._focus = False
        self._hover = False
        self._open = False
        self._popup = None
        self._pop_photo = None
        self._photo = None
        self._img_item = self.create_image(0, 0, anchor="nw")
        self._text = self.create_text(self._pad_x, self.H / 2.0,
                                      text=self.value, font=self.font,
                                      fill=FG, anchor="w")
        self.bind("<Button-1>", lambda e: (self.focus_set(), self._toggle()))
        self.bind("<Return>", lambda e: self._toggle())
        self.bind("<space>", lambda e: self._toggle())
        self.bind("<Down>", lambda e: self._open_menu())
        self.bind("<Up>", lambda e: self._open_menu())
        self.bind("<MouseWheel>", lambda e: "break")
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<FocusIn>", self._fin)
        self.bind("<FocusOut>", self._fout)
        self._paint()

    # ---- 查询 / 赋值
    def set_value(self, value):
        if value in self.options and value != self.value:
            self.value = value
            self.itemconfigure(self._text, text=value)
            if self._open:
                self._paint_menu()

    def index(self):
        try:
            return self.options.index(self.value)
        except ValueError:
            return -1

    def destroy(self):
        self._close_menu()
        super().destroy()

    # ---- 外观
    def _set_hover(self, on):
        if self._hover != on and not self._open:
            self._hover = on
            self._paint()

    def _fin(self, _e):
        self._focus = True
        self._paint()

    def _fout(self, _e):
        self._focus = False
        self._paint()

    def _paint(self):
        im = _dd_image(self.W, self.H, self.s, self._focus, self._open,
                       self._hover)
        if self._photo is None:
            self._photo = ImageTk.PhotoImage(im)
        else:
            self._photo.paste(im)
        self.itemconfigure(self._img_item, image=self._photo)
        self.itemconfigure(self._text, text=self.value)

    # ---- 浮层菜单
    def _toggle(self):
        if self._open:
            self._close_menu()
        else:
            self._open_menu()
        return "break"

    def _open_menu(self):
        if self._open or not self.options:
            return
        self._open = True
        self._hover = False
        self._paint()
        px = lambda v: max(1, int(round(v * self.s)))
        n = len(self.options)
        self._item_h = px(27)
        self._pad_y = px(4)
        W = self.W
        Hm = n * self._item_h + 2 * self._pad_y
        rx = self.winfo_rootx() - self.root.winfo_rootx()
        ry = self.winfo_rooty() - self.root.winfo_rooty()
        y = ry + self.H + px(3)
        if y + Hm > self.root.winfo_height() - px(2):
            y = max(0, ry - Hm - px(3))
        pop = tk.Canvas(self.root, width=W, height=Hm, bg=BG, bd=0,
                        highlightthickness=0, cursor="hand2")
        pop.place(x=rx, y=y, width=W, height=Hm)
        try:
            pop.tk.call("raise", pop._w)
        except Exception:
            pass
        self._popup = pop
        self._hover_row = self.index()
        self._pop_photo = ImageTk.PhotoImage(
            _menu_image(W, Hm, self.s, self._hover_row,
                        self._pad_y, self._item_h))
        self._pop_item = pop.create_image(0, 0, anchor="nw",
                                          image=self._pop_photo)
        self._pop_texts = []
        for i, t in enumerate(self.options):
            cy = self._pad_y + i * self._item_h + self._item_h / 2.0
            self._pop_texts.append(pop.create_text(px(12), cy, text=t,
                                                   font=self.font, anchor="w"))
        self._paint_menu_texts()
        pop.bind("<Motion>", self._menu_motion)
        pop.bind("<Button-1>", self._menu_click)
        pop.bind("<Button-3>", lambda e: self._close_menu())
        pop.bind("<MouseWheel>", lambda e: "break")
        pop.bind("<Return>", self._menu_ok)
        pop.bind("<Escape>", lambda e: (self._close_menu(), "break"))
        pop.bind("<Up>", lambda e: self._menu_step(-1))
        pop.bind("<Down>", lambda e: self._menu_step(1))
        try:
            pop.grab_set()
        except Exception:
            pass
        try:
            pop.focus_set()
        except Exception:
            pass

    def _paint_menu(self):
        pop = self._popup
        if pop is None:
            return
        Hm = len(self.options) * self._item_h + 2 * self._pad_y
        im = _menu_image(self.W, Hm, self.s, self._hover_row,
                         self._pad_y, self._item_h)
        self._pop_photo.paste(im)
        self._paint_menu_texts()

    def _paint_menu_texts(self):
        sel = self.index()
        for i, it in enumerate(self._pop_texts):
            self._popup.itemconfigure(
                it, fill=BLUE_LIGHT if i == sel else FG)

    def _row_at(self, y):
        if y < self._pad_y:
            return None
        i = int((y - self._pad_y) // self._item_h)
        return i if 0 <= i < len(self.options) else None

    def _menu_motion(self, e):
        r = self._row_at(e.y)
        if r is not None and not (0 <= e.x < self.W):
            r = None
        if r != self._hover_row:
            self._hover_row = r
            self._paint_menu()

    def _menu_click(self, e):
        r = self._row_at(e.y)
        if r is not None and 0 <= e.x < self.W:
            self._menu_pick(r)
        else:
            self._close_menu()
        return "break"

    def _menu_ok(self, _e):
        if self._hover_row is not None:
            self._menu_pick(self._hover_row)
        else:
            self._close_menu()
        return "break"

    def _menu_step(self, d):
        if self._hover_row is None:
            i = 0 if d > 0 else len(self.options) - 1
        else:
            i = (self._hover_row + d) % len(self.options)
        self._hover_row = i
        self._paint_menu()
        return "break"

    def _menu_pick(self, i):
        val = self.options[i]
        changed = val != self.value
        self._close_menu()
        if changed:
            self.set_value(val)
            if self.command:
                self.command(i)

    def _close_menu(self):
        if not self._open:
            return
        self._open = False
        pop = self._popup
        self._popup = None
        self._pop_photo = None
        self._hover_row = None
        if pop is not None:
            try:
                pop.grab_release()
            except Exception:
                pass
            try:
                pop.destroy()
            except Exception:
                pass
        try:
            self.focus_set()
        except Exception:
            pass
        self._paint()


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.s = self._ui_scale()
        try:
            self._families = set(tkfont.families(self.root))
        except Exception:
            self._families = set()
        self.ff_body = self._pick_font(
            ("Noto Sans SC", "Microsoft YaHei UI", "Microsoft YaHei"),
            "Microsoft YaHei UI")
        self.ff_disp = self._pick_font(
            ("Bahnschrift", "Segoe UI", "Arial"), self.ff_body)
        self.keeper = Keeper()
        self.state = "idle"          # idle | countdown | off
        self.countdown_left = 0
        self.baseline = 0
        self.off_at = 0.0
        self._hold_sec = 3600
        self._hold_idx = 2
        self._job = None
        self._locked = False
        self._lock_at = 0.0
        self.overlay = None
        self._ov_job = None
        self._hi_res = False
        self.countdown_start = 0.0

        cfg = load_cfg()
        try:
            self._hold_idx = int(cfg.get("hold_idx", 2))
        except Exception:
            self._hold_idx = 2
        if not (0 <= self._hold_idx < len(HOLD_CHOICES)):
            self._hold_idx = 2
        mode = cfg.get("mode", "black")
        if mode not in ("black", "privacy"):
            mode = "black"
        self.has_vdd = vdd_installed()
        if mode == "privacy" and not self.has_vdd:
            mode = "black"
        self.mode = mode

        self._build_ui(minimize=bool(cfg.get("minimize", True)))
        self._apply_hold(self._hold_idx, log=False)
        self.root.after(900, self._log_env)

    def _log_env(self):
        try:
            # 上次异常退出可能把物理屏关着，启动时先恢复
            if not physical_active():
                self._log("正在恢复显示…")
                if privacy_restore():
                    self._log("显示已恢复")
        except Exception:
            pass

    # ---------------- 基础工具
    def _ui_scale(self):
        try:
            dpi = float(self.root.winfo_fpixels("1i"))
        except Exception:
            dpi = 96.0
        s = max(1.0, min(2.5, dpi / 96.0))
        # 竖版黄金比例窗口偏高：小屏 + 高缩放下按可用高度收一点，保证完整显示
        try:
            sh = float(self.root.winfo_screenheight())
            design_h = 520.0        # 内容最大高度估算（4 行日志态）
            avail = sh * 0.92 - 40.0 * s
            s = min(s, max(0.85, avail / design_h))
        except Exception:
            pass
        return s

    def px(self, v):
        return int(round(v * self.s))

    def _pick_font(self, candidates, fallback):
        fams = getattr(self, "_families", None)
        if not fams:
            return fallback
        for name in candidates:
            if name in fams:
                return name
        return fallback

    def f(self, size, bold=False, family=None):
        return (family or self.ff_body, -self.px(size),
                "bold" if bold else "normal")

    # ---------------- 界面
    def _build_ui(self, minimize=True):
        r = self.root
        r.title(APP_NAME)
        r.configure(bg=BG)
        r.resizable(False, False)
        if ICON_B64:
            try:
                self._icon_img = tk.PhotoImage(data=ICON_B64)
                r.iconphoto(True, self._icon_img)
            except Exception:
                pass
        pad = self.px(22)

        # 标题
        head = tk.Frame(r, bg=BG)
        head.pack(fill="x", padx=pad, pady=(self.px(24), 0))
        tk.Label(head, text=APP_NAME, bg=BG, fg=FG,
                 font=self.f(22, True)).pack(side="left")
        tk.Label(head, text="v" + APP_VER, bg=BG, fg=MUTED,
                 font=self.f(10.5, family=self.ff_disp)).pack(
            side="right", pady=(self.px(9), 0))

        # 主操作：固定布局框（宽 336、高 196 设计px，整框居中）。
        # 圆钮与状态文字列都用固定坐标，状态文案怎么变都不挪位：
        #   圆钮 x=0；状态列 x=196+12=208、固定列宽 128、左对齐、垂直居中于圆心。
        hero = tk.Frame(r, bg=BG)
        hero.pack(fill="x", padx=pad, pady=(self.px(12), self.px(4)))
        group = tk.Frame(hero, bg=BG, width=self.px(336),
                         height=self.px(196))
        group.pack()
        group.pack_propagate(False)
        self.btn = PowerDial(group, self.px(196), self.s, self.ff_body,
                             self.ff_disp, command=self.on_main_click)
        self.btn.place(x=0, y=0)
        self.status = tk.Label(group, text="待机中", bg=BG, fg=FG,
                               font=self.f(19, True), anchor="w",
                               justify="left", wraplength=self.px(128),
                               padx=0, pady=0, bd=0, highlightthickness=0)
        self.status.place(x=self.px(208), rely=0.5, anchor="w")

        # 设置区
        sec = tk.Frame(r, bg=BG)
        sec.pack(fill="x", padx=pad, pady=(self.px(10), 0))
        row_mode = tk.Frame(sec, bg=BG)
        row_mode.pack(fill="x")
        tk.Label(row_mode, text="熄屏方式", bg=BG, fg=FG,
                 font=self.f(10.5, True)).pack(side="left")
        self.mode_var = tk.StringVar(value=self.mode)
        self.seg = Segmented(row_mode, self.s, self.ff_body,
                             [("black", "遮屏保活"), ("privacy", "隐私屏")],
                             value=self.mode, command=self._on_seg_pick)
        self.seg.pack(side="right")

        hold_row = tk.Frame(sec, bg=BG)
        hold_row.pack(fill="x", pady=(self.px(20), 0))
        tk.Label(hold_row, text="保持系统不睡眠", bg=BG, fg=FG,
                 font=self.f(10.5, True)).pack(side="left")
        self.hold_dd = Dropdown(
            hold_row, self.root, self.s, self.ff_body,
            [c[0] for c in HOLD_CHOICES],
            value=HOLD_CHOICES[self._hold_idx][0],
            command=self.on_hold_pick)
        self.hold_dd.pack(side="right")

        self.minimize_var = tk.BooleanVar(value=minimize)
        min_row = tk.Frame(sec, bg=BG)
        min_row.pack(fill="x", pady=(self.px(18), 0))
        min_lbl = tk.Label(min_row, text="熄屏前最小化窗口", bg=BG, fg=FG,
                           font=self.f(10.5, True), anchor="w", cursor="hand2")
        min_lbl.pack(side="left")
        self.min_toggle = ToggleSwitch(min_row, self.s, self.minimize_var,
                                       command=self.on_minimize_toggle)
        self.min_toggle.pack(side="right")
        min_lbl.bind("<Button-1>", lambda e: self.min_toggle.flip())
        min_lbl.bind("<Enter>", lambda e: min_lbl.configure(fg=BLUE_LIGHT))
        min_lbl.bind("<Leave>", lambda e: min_lbl.configure(fg=FG))

        # 运行记录：高度随内容（空态=标题+一行占位；有日志时展开到 4 行）
        tray = tk.Frame(r, bg=LOG_BG)
        tray.pack(fill="x", pady=(self.px(14), 0))
        tk.Label(tray, text="运行记录", bg=LOG_BG, fg=MUTED,
                 font=self.f(8.5), anchor="w").pack(
            fill="x", padx=pad, pady=(self.px(8), 0))
        self.log = tk.Text(
            tray, bg=LOG_BG, fg=LOG_FG, bd=0, relief="flat",
            font=self.f(9), wrap="word", state="disabled",
            padx=pad, pady=self.px(4), height=1,
            insertbackground=FG, highlightthickness=0,
            selectbackground=PANEL_HI, selectforeground=FG,
        )
        self.log.pack(fill="x")
        self._log_has_text = False
        self._log_lines = 0
        self.log_empty = tk.Label(self.log, text="暂无记录", bg=LOG_BG,
                                  fg="#5B7799", font=self.f(9))
        self.log_empty.place(relx=0.5, rely=0.5, anchor="center")

        # 底部
        foot = tk.Frame(r, bg=BG)
        foot.pack(fill="x", padx=pad, pady=(self.px(12), self.px(10)))
        self._text_btn(foot, "使用说明", self.show_help).pack(side="left")
        self._text_btn(foot, "退出", self.on_close).pack(side="right")

        self._fit_window(center=True)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<Escape>", lambda e: self._cancel_countdown())
        for i, delay in enumerate((260, 600, 1100, 1800, 2600)):
            self.root.after(delay, lambda n=i: self._dark_titlebar(n))

    def _fit_window(self, center=False):
        """宽固定 400 设计像素，高跟随内容（不再强行凑 0.618 黄金比例留白）。"""
        try:
            r = self.root
            W = max(1, self.px(WIN_W))
            r.update_idletasks()
            H = max(1, int(r.winfo_reqheight()))
            r.geometry(f"{W}x{H}")
            if center:
                r.update_idletasks()
                x = (r.winfo_screenwidth() - W) // 2
                y = max(0, (r.winfo_screenheight() - H - self.px(32)) // 2)
                r.geometry(f"+{max(0, x)}+{y}")
        except Exception:
            pass

    def _text_btn(self, parent, text, command):
        b = tk.Button(parent, text=text, command=command, bg=BG, fg=MUTED,
                      activebackground=BG, activeforeground=FG, bd=0,
                      relief="flat", font=self.f(9.5), cursor="hand2",
                      highlightthickness=1, highlightbackground=BG,
                      highlightcolor=BLUE_LIGHT, padx=0, pady=0, takefocus=1)
        b.bind("<Enter>", lambda e: b.configure(fg=FG))
        b.bind("<Leave>", lambda e: b.configure(fg=MUTED))
        return b

    def _paint_segments(self):
        self.seg.set_active(self.mode_var.get())

    def _on_seg_pick(self, val):
        if self.mode_var.get() == val:
            return
        self.mode_var.set(val)
        self.on_mode_change()

    def _dark_titlebar(self, attempt=0):
        """Windows 10/11 深色标题栏（值不变时系统不重绘，需 0→1 强制刷新）。"""
        hwnd = 0
        try:
            hwnd = int(self.root.wm_frame(), 16)
        except Exception:
            hwnd = 0
        if not hwnd:
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            dwm = ctypes.WinDLL("dwmapi")
            dwm.DwmSetWindowAttribute.argtypes = [
                ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD]
            for val in (0, 1):
                v = ctypes.c_int(val)
                dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                                          wt.DWORD(20),
                                          ctypes.byref(v),
                                          ctypes.sizeof(v))
            # Win11：标题栏底色与文字色跟墨蓝主题一致（Win10 不支持则忽略）
            for attr, color in ((35, 0x00331C0B), (36, 0x00FFF7F3)):
                cv = wt.DWORD(color)
                try:
                    dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),
                                              wt.DWORD(attr),
                                              ctypes.byref(cv),
                                              ctypes.sizeof(cv))
                except Exception:
                    pass
            user32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0,
                                0x0020 | 0x0002 | 0x0001 | 0x0004)
            user32.RedrawWindow(ctypes.c_void_p(hwnd), None, None,
                                0x0001 | 0x0100 | 0x0080 | 0x0400)
        except Exception:
            pass
        if attempt >= 4:
            return
        # 若标题栏仍未变深（系统尚未合成完窗口），稍后再刷一次
        if not self._titlebar_is_dark(hwnd):
            if attempt < 2:
                self.root.after(300, lambda: self._dark_titlebar(attempt + 1))

    @staticmethod
    def _titlebar_is_dark(hwnd):
        try:
            dwm = ctypes.WinDLL("dwmapi")
            v = ctypes.c_int(-1)
            dwm.DwmGetWindowAttribute.argtypes = [
                ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD]
            dwm.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), wt.DWORD(20),
                                      ctypes.byref(v), ctypes.sizeof(v))
            return v.value == 1
        except Exception:
            return True

    # ---------------- 日志 / 状态
    def _log(self, msg):
        if not self._log_has_text:
            self._log_has_text = True
            try:
                self.log_empty.place_forget()
            except Exception:
                pass
        ts = time.strftime("%H:%M:%S")
        self.log.configure(state="normal")
        # 行间换行用前缀插入，末尾不留空行，这样 height=行数 时行行可见
        if self._log_lines > 0:
            self.log.insert("end", "\n")
        self.log.insert("end", f"[{ts}] {msg}")
        self.log.see("end")
        self.log.configure(state="disabled")
        # 记录区随日志行数长高（1→4 行封顶，超出在框内滚动），窗口高度同步跟内容
        self._log_lines += 1
        try:
            want = max(1, min(4, self._log_lines))
            if int(float(self.log.cget("height"))) != want:
                self.log.configure(height=want)
                self._fit_window()
        except Exception:
            pass

    def _set_status(self, text, color=MUTED):
        self.status.configure(text=text, fg=color)

    # ---------------- 设置项
    def _apply_hold(self, idx, log=True):
        self._hold_idx = idx
        label, minutes = HOLD_CHOICES[idx]
        self._hold_sec = minutes * 60 if minutes > 0 else 0
        self._hold_minutes = minutes
        if hasattr(self, "hold_dd"):
            self.hold_dd.set_value(label)
        self._save()

    def on_hold_pick(self, idx):
        self._apply_hold(idx)

    def on_minimize_toggle(self):
        self._save()

    def _save(self):
        save_cfg({"hold_idx": self._hold_idx,
                  "minimize": bool(self.minimize_var.get()),
                  "mode": self.mode})

    # ---------------- 熄屏方式
    def on_mode_change(self):
        want = self.mode_var.get()
        if want == "privacy" and not vdd_installed():
            if not self._offer_install_driver():
                self.mode_var.set("black")
                want = "black"
            else:
                self.has_vdd = True
        self.mode = want
        self._save()
        self._paint_segments()

    # ---------------- 随包驱动：安装 / 卸载
    def _offer_install_driver(self):
        ans = messagebox.askyesno(
            APP_NAME + " · 隐私屏需要驱动",
            "「隐私屏」要把桌面输出切到虚拟屏，才能关掉物理屏。\n\n"
            "需要安装随包的虚拟显示驱动（开源 Virtual Display Driver，\n"
            "MIT 协议，已数字签名，用户态驱动）：\n"
            "  · 约 1MB，装在系统显示适配器里\n"
            "  · 随时可卸载（本程序支持一键卸载）\n\n"
            "现在安装吗？（会弹一次管理员确认）")
        if not ans:
            return False
        return self._run_driver_action("install")

    def _run_driver_action(self, action):
        if os.path.exists(FIX_RESULT):
            try:
                os.remove(FIX_RESULT)
            except Exception:
                pass
        exe = sys.executable
        drv = resource_dir()
        if getattr(sys, "frozen", False):
            params = f'--{action}-vdd "{drv}"'
        else:
            params = f'"{os.path.abspath(__file__)}" --{action}-vdd "{drv}"'
        try:
            rc = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", exe, params, None, 1)
        except Exception as e:
            self._log("提权失败：" + repr(e))
            return False
        if rc <= 32:
            self._log("未获得管理员授权，操作取消")
            return False
        self._log("正在" + ("安装" if action == "install" else "卸载")
                  + "虚拟显示驱动（请稍候）…")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if os.path.exists(FIX_RESULT):
                time.sleep(0.5)
                break
            self.root.update_idletasks()
            time.sleep(0.3)
        data = {}
        try:
            with open(FIX_RESULT, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            pass
        ok = bool(data.get("ok"))
        if ok:
            self._log("驱动" + ("安装成功" if action == "install" else "已卸载"))
        else:
            self._log("驱动操作失败：")
            for s in data.get("steps", []):
                self._log(f"  {s.get('cmd')} rc={s.get('rc')} "
                          f"{str(s.get('msg', ''))[:120]}")
        return ok

    # ---------------- 黑幕遮罩
    def _show_overlay(self):
        if self.overlay is not None:
            return
        try:
            ov = tk.Toplevel(self.root)
            ov.overrideredirect(True)
            ov.configure(bg="#000000", cursor="none")
            try:
                ov.attributes("-topmost", True)
            except Exception:
                pass
            u = ctypes.windll.user32
            x, y = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
            w, h = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
            if w <= 0 or h <= 0:
                x = y = 0
                w, h = ov.winfo_screenwidth(), ov.winfo_screenheight()
            ov.geometry(f"{w}x{h}+{x}+{y}")
            ov.update_idletasks()
            ov.lift()
            self.overlay = ov
            self._hold_overlay()
        except Exception:
            self.overlay = None

    def _hold_overlay(self):
        if self.overlay is None:
            return
        try:
            self.overlay.attributes("-topmost", True)
            self.overlay.lift()
        except Exception:
            pass
        self._ov_job = self.root.after(1000, self._hold_overlay)

    def _destroy_overlay(self):
        if self._ov_job:
            try:
                self.root.after_cancel(self._ov_job)
            except Exception:
                pass
            self._ov_job = None
        if self.overlay is not None:
            try:
                self.overlay.destroy()
            except Exception:
                pass
            self.overlay = None

    # ---------------- 背光
    def _dim_screen(self):
        if _DIM["prev"] is None:
            _DIM["prev"] = read_brightness()
        if _DIM["prev"] is None:
            self._log("读不到亮度，仅用黑幕（背光不变）")
            return
        if set_brightness(0):
            self._log(f"背光已从 {_DIM['prev']}% 压到 0")
        else:
            self._log("背光调节未成功，仅用黑幕")

    def _restore_brightness(self):
        prev = _DIM["prev"]
        if prev is None:
            return
        _DIM["prev"] = None
        set_brightness(prev)

    # ---------------- 主流程
    def _set_timer_res(self, on):
        """倒计时期间临时把系统定时器提到 1ms，让逐帧动画更稳。"""
        if getattr(self, "_hi_res", False) == on:
            return
        self._hi_res = on
        try:
            winmm = ctypes.windll.winmm
            if on:
                winmm.timeBeginPeriod(1)
            else:
                winmm.timeEndPeriod(1)
        except Exception:
            pass

    def on_main_click(self):
        if self.state == "countdown":
            self._cancel_countdown()
            return
        if self.state == "off":
            return
        self.state = "countdown"
        self.countdown_start = time.perf_counter()   # 高精度时钟（QPC），别用 15.6ms 粒度的 monotonic
        self.countdown_left = 3
        self._set_timer_res(True)
        self.btn.set_state("countdown", 3, progress=1.0)
        self._set_status("3 秒后熄屏", WARN)
        self._job = self.root.after(16, self._countdown_frame)

    def _countdown_frame(self):
        if self.state != "countdown":
            return
        started = time.perf_counter()
        elapsed = started - self.countdown_start
        remaining = 1.0 - elapsed / 3.0
        if remaining <= 0.0:
            self._job = None
            self._set_timer_res(False)
            self._do_off()
            return
        count = max(1, int(math.ceil(remaining * 3.0 - 1e-9)))
        if count != self.countdown_left:
            self.countdown_left = count
            self._set_status(f"{count} 秒后熄屏", WARN)
        self.btn.set_progress(remaining, count)
        # 立刻把这一帧画到屏上再计时：把「重绘耗时」也算进本帧开销，
        # 否则等待会偏长，帧间隔被拉到 20ms 左右。
        try:
            self.root.update_idletasks()
        except Exception:
            pass
        spent_ms = (time.perf_counter() - started) * 1000.0
        delay = max(1, min(16, int(round(16.7 - spent_ms))))
        self._job = self.root.after(delay, self._countdown_frame)

    def _cancel_countdown(self):
        if self.state != "countdown":
            return
        self._set_timer_res(False)
        if self._job:
            try:
                self.root.after_cancel(self._job)
            except Exception:
                pass
            self._job = None
        self.state = "idle"
        self.btn.set_state("idle")
        self._set_status("已取消", MUTED)

    def _do_off(self):
        self.state = "off"
        self.off_at = time.monotonic()
        self._locked = False
        self._lock_at = time.monotonic()

        minutes = getattr(self, "_hold_minutes", 60)
        if minutes == -1:
            self._log("未锁定睡眠（按电源计划）")
        else:
            self.keeper.start(keep_display=True)
            if minutes == 0:
                self._log("已保持唤醒：直到回来")
            else:
                self._log(f"已保持唤醒：{minutes} 分钟")

        if self.mode == "privacy":
            self._log("切换到隐私屏…")
            try:
                self.root.update_idletasks()
            except Exception:
                pass
            if privacy_switch_to_virtual():
                _PRIV["on"] = True
                self._log("物理屏已关闭（面板断电）")
                self._set_status("物理屏已关闭", OK)
            else:
                _PRIV["on"] = False
                try:
                    privacy_restore()      # 先确认物理屏回来，再退化为遮屏
                except Exception:
                    pass
                self._log("切换失败，回退遮屏")
                self._show_overlay()
                self._dim_screen()
                self._set_status("已回退为遮屏", WARN)
        elif self.mode == "black":
            self._show_overlay()
            self._dim_screen()
            self._log("遮屏已就位")
            self._set_status("屏幕已遮蔽", OK)

        self.btn.set_state("off")
        self.root.after(900, self._arm_baseline)

    def _arm_baseline(self):
        self.baseline = last_input_tick()
        self.root.after(500, self._poll)

    def _poll(self):
        if self.state != "off":
            return
        now = time.monotonic()
        elapsed = now - self.off_at
        minutes = getattr(self, "_hold_minutes", 60)

        if self.keeper.active and minutes > 0 and elapsed >= minutes * 60:
            self.keeper.stop()
            self._log("保持时长已到，恢复正常节能")
            self._set_status("保持时长已到", WARN)

        # 每 2 秒核实一次会话是否被系统锁上
        if now - self._lock_at >= 2.0:
            self._lock_at = now
            if not self._locked and session_locked():
                self._locked = True
                self._log(f"会话被系统锁定（{session_desktop_name()}）")
                self._set_status("会话已被锁定", WARN)

        if last_input_tick() != self.baseline:
            self._wake(elapsed)
            return

        self.root.after(700, self._poll)

    def _wake(self, elapsed):
        self.keeper.stop()
        self.state = "idle"
        if _PRIV["on"] or not physical_active():
            _PRIV["on"] = False
            try:
                privacy_restore()
            except Exception:
                pass
        self._destroy_overlay()
        try:
            self.root.deiconify()
            self.root.lift()
        except Exception:
            pass
        if _DIM["prev"] is not None:
            threading.Thread(target=self._restore_brightness,
                             daemon=True).start()
        self.btn.set_state("idle")
        mins = int(elapsed // 60)
        secs = int(elapsed % 60)
        span = f"{mins} 分 {secs} 秒" if mins else f"{secs} 秒"
        self._log(f"已恢复（熄屏 {span}）")
        if self._locked:
            self._log("本次熄屏期间曾被迫锁屏")
            self._set_status("已恢复，曾被锁屏", WARN)
        else:
            self._set_status("欢迎回来", OK)

    def on_close(self):
        self._set_timer_res(False)
        try:
            self._destroy_overlay()
        except Exception:
            pass
        try:
            self._restore_brightness()
        except Exception:
            pass
        try:
            if _PRIV["on"]:
                _PRIV["on"] = False
                privacy_restore()
        except Exception:
            pass
        try:
            self.keeper.stop()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    # ---------------- 帮助
    def show_help(self):
        messagebox.showinfo(
            APP_NAME + " · 使用说明",
            "操作：\n"
            "· 点圆形「熄屏」按钮开始 3 秒倒计时（白色圆环随之收拢），\n"
            "  再点一下圆钮或按 Esc 可取消。倒计时结束后熄屏。\n"
            "· 熄屏后动一下鼠标、敲任意键即可恢复，背光自动还原。\n"
            "· 右下「运行记录」只保留操作日志，详细说明见 使用说明.txt。\n\n"
            "两种熄屏方式：\n"
            "① 遮屏保活（默认，免驱动、免管理员）\n"
            "   全屏纯黑，背光压到最暗，同时保持点亮请求。系统认为屏幕\n"
            "   仍在工作，所以后台全速运行、网络不断、不锁屏。\n"
            "   代价是背光没有完全断电。\n"
            "② 隐私屏（面板真正断电）\n"
            "   把桌面输出切到虚拟屏，再关掉物理屏，面板收不到信号而断电。\n"
            "   首次选择会提示安装随包的虚拟显示驱动（开源 Virtual Display\n"
            "   Driver，MIT，已数字签名，用户态驱动），需要一次管理员确认；\n"
            "   切换约 1~3 秒，屏幕会闪一下。可用 --uninstall-vdd 卸载。\n\n"
            "关于本机：\n"
            "· 现代待机（S0）机型屏幕一灭就会进入连接待机、冻结后台进程，\n"
            "  所以本程序不让系统认为屏幕熄灭。\n"
            "· 「保持系统不睡眠」会临时申请唤醒：选「直到我回来」则离开\n"
            "  多久都不休眠；到点或你回来后自动释放，不改系统设置。\n"
            "· 本程序不锁屏、也不改任何锁屏设置。\n\n"
            "注意：\n"
            "· 合盖仍按电源选项的「合盖动作」处理（默认睡眠）；要合盖继续\n"
            "  运行请改成「不采取任何操作」。\n"
            "· 退出或崩溃会自动恢复屏幕与显示配置，启动时也会自检。\n"
            "· 万一卡在黑屏：按 Win+P 选「仅电脑屏幕」，或直接重启\n"
            "  （显示拓扑不写入系统数据库，重启必定恢复）。",
        )

def _enable_dpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return True
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return True
    except Exception:
        return False


def selftest():
    """--selftest：只验证 Win32 调用链路，不真的熄屏。"""
    lines = []
    ok = True
    try:
        t1 = last_input_tick()
        time.sleep(0.05)
        lines.append(f"last_input_tick={t1}")
        lines.append(f"desktop={session_desktop_name()}")
        lines.append(f"locked={session_locked()}")
        k = Keeper()
        k.start()
        time.sleep(0.3)
        lines.append(f"keeper_active={k.active}")
        k.stop()
        time.sleep(0.2)
        lines.append(f"keeper_released={not k.active}")
        lines.append("selftest=PASS")
    except Exception as e:  # noqa
        ok = False
        lines.append("selftest=FAIL " + repr(e))
    path = os.path.join(os.environ.get("TEMP", "."), "screennap_selftest.log")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
    except Exception:
        pass
    sys.exit(0 if ok else 1)


def main():
    if "--selftest" in sys.argv:
        selftest()
        return
    if "--fix-lock" in sys.argv:
        sys.exit(run_privileged_job("fix"))
    if "--undo-lock" in sys.argv:
        sys.exit(run_privileged_job("undo"))
    for flag, act in (("--install-vdd", "install"),
                      ("--uninstall-vdd", "uninstall")):
        if flag in sys.argv:
            d = None
            i = sys.argv.index(flag)
            if len(sys.argv) > i + 1 and os.path.isdir(sys.argv[i + 1]):
                d = sys.argv[i + 1]
            sys.exit(run_driver_job(act, d))
    _enable_dpi()
    root = tk.Tk()

    def _cb_exc(exc, val, tb):
        msg = "".join(traceback.format_exception(exc, val, tb))
        try:
            messagebox.showerror(APP_NAME + " 出现异常", msg[-1500:])
        except Exception:
            pass

    root.report_callback_exception = _cb_exc
    try:
        App(root)
    except Exception:
        try:
            messagebox.showerror(APP_NAME + " 启动失败",
                                 traceback.format_exc()[-1500:])
        except Exception:
            pass
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
