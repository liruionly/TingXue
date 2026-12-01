# -*- coding: utf-8 -*-
r"""Windows 原生两个小动作：**鼠标穿透** 与 **强制置顶**（桌面歌词窗用）。

为什么单独放一个模块：这里只有两个**无状态**动作（穿透 / 置顶），
与窗口控制器的生命周期解耦；混在一起会让两边都难读。

关键结论来自本仓已有的实测（`tests/_probe_overlay_clickthrough.py`，别重复试）：
  · 只加 `WS_EX_LAYERED`（分层 + 逐像素 alpha）：面板可点、空白处穿透到别的进程；
  · **再加 `WS_EX_TRANSPARENT` = 整窗全穿透**（官方文档：窗口形状被忽略、鼠标事件全交给
    下层窗口）——是"全有或全无"，不能用来做"部分区域穿透"。
  桌面歌词的**锁定态要的恰恰是"整窗全穿透"**，所以这条限制在这里不构成问题。

坑（别再踩一遍）：
  · 64 位下 `WPARAM/LPARAM` 是指针宽度；`SetWindowLongPtrW` 必须显式设
    `restype/argtypes`，否则返回值被当 32 位截断 → HWND 被改坏；
  · ctypes 的 `c_void_p` 直接 `int()` 会走**字符串解析**并抛 `ValueError`，
    统一从 `winId()` 拿 `int` 再包 `wintypes.HWND`。
"""
import ctypes
import sys
from ctypes import wintypes

_IS_WIN = sys.platform.startswith("win")

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020

HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010


def available() -> bool:
    """本平台能不能用（非 Windows 一律降级为 no-op）。"""
    return _IS_WIN


def _user32():
    return ctypes.windll.user32


def _hwnd_of(widget) -> int:
    """QWidget → HWND（**裸 int**）。拿不到返回 0。

    ⚠ 只做一次转换：`int(widget.winId())`。**别再包一层 `wintypes.HWND` 然后又
    `int()` 它** —— `c_void_p` 的 `int()` 会走字符串解析，实测直接抛
    `ValueError: invalid literal for int() with base 10: b'\\x02\\x00...'`。
    """
    try:
        return int(widget.winId())
    except Exception:  # noqa: BLE001
        return 0


def _ex_style(hwnd: int) -> int:
    u = _user32()
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    return int(u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))


def _set_ex_style(hwnd: int, value: int) -> None:
    u = _user32()
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ctypes.c_ssize_t(int(value)))


def set_click_through(widget, on: bool) -> bool:
    """整窗鼠标穿透（桌面歌词的**锁定**态）。

    实现 = `WS_EX_LAYERED`（分层，保证逐像素 alpha 与正常透明窗口）**±**
    `WS_EX_TRANSPARENT`（穿透开关）。关闭穿透时**保留** `WS_EX_LAYERED`
    （去掉它会让透明窗口的 alpha 失效、边框变黑）。
    """
    if not _IS_WIN:
        return False
    hwnd = _hwnd_of(widget)
    if not hwnd:
        return False
    try:
        cur = _ex_style(hwnd)
        new = cur | WS_EX_LAYERED
        if on:
            new |= WS_EX_TRANSPARENT
        else:
            new &= ~WS_EX_TRANSPARENT
        if new != cur:
            _set_ex_style(hwnd, new)
        return True
    except Exception:  # noqa: BLE001
        return False


def set_topmost(widget, on: bool = True) -> bool:
    """原生置顶：`SetWindowPos(HWND_TOPMOST/NOTOPMOST, SWP_NOMOVE|NOSIZE|NOACTIVATE)`。

    比 `Qt.WindowStaysOnTopHint` 更"硬"：Qt 那个只是创建时带 `WS_EX_TOPMOST`，
    被别的置顶窗或全屏程序顶下去之后不会自己回来；这个可以随时重设（见 `beat_topmost`）。
    """
    if not _IS_WIN:
        return False
    hwnd = _hwnd_of(widget)
    if not hwnd:
        return False
    try:
        u = _user32()
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u.SetWindowPos.restype = wintypes.BOOL
        u.SetWindowPos(hwnd, HWND_TOPMOST if on else HWND_NOTOPMOST,
                       0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        return True
    except Exception:  # noqa: BLE001
        return False


def beat_topmost(widget) -> bool:
    """"心跳"式重申置顶（桌面歌词窗按定时器调）。

    为什么需要它（洛雪同款做法）：Windows 只保证"置顶窗在**非**置顶窗之上"，
    一旦有别的置顶窗出现，或者视频/游戏切到独占全屏，我们的窗会被压下去；
    定期重申一次就能自己爬回来。用 `SWP_NOACTIVATE`，**不会**把焦点抢走。
    """
    return set_topmost(widget, True)
