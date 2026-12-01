# -*- coding: utf-8 -*-
"""Windows 原生置顶（从已删除的多窗成组模块中抽出的唯一在用部分）。

用 `SetWindowPos` 而不是 `QWidget.setWindowFlag(WindowStaysOnTopHint)`：
Qt 改窗口标记会**销毁并重建** native 窗口（文档明确要求之后重新 show()），
对已经排好版的主壳来说代价大且会闪一下。`SetWindowPos` 只改 z 序带，不碰窗口本体。
"""
import ctypes
import sys
from ctypes import wintypes

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010

HWND_TOPMOST = -1
HWND_NOTOPMOST = -2

_IS_WIN = sys.platform.startswith("win")


def _user32():
    u = ctypes.windll.user32
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND,
                               ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    u.SetWindowPos.restype = wintypes.BOOL
    return u


def native_topmost(hwnd, on):
    """把窗口设为/取消"总在最前"。失败返回 False（非 Windows 也是 False）。"""
    if not _IS_WIN:
        return False
    try:
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        return bool(_user32().SetWindowPos(
            int(hwnd), HWND_TOPMOST if on else HWND_NOTOPMOST,
            0, 0, 0, 0, flags))
    except Exception:  # noqa: BLE001
        return False
