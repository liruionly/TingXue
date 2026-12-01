# -*- coding: utf-8 -*-
r"""**结论性实验**（不是回归测试）：全屏透明覆盖层能否做到"空白处穿透、面板处可点"。

**手动运行**（会真实占用鼠标数秒）：
    python tests\_probe_overlay_clickthrough.py

背景：用户提出"把单窗口做成全屏全透明可穿透的，子控件就能任意移动"。
这个想法是否成立取决于一条官方规则的细节，实测结论记录了架构决策的依据，
所以留档在此；将来如果要做 Rainmeter 那种"桌面模式"，可以直接从这里接着做。

实测结论（本机 Windows + PySide6）：
  · 方案 A（只做分层 / per-pixel alpha，**不加** WS_EX_TRANSPARENT）：
    面板可点 ✅、空白处穿透到别的进程 ✅ —— **这就是正确做法**。
  · 方案 B（再加 WS_EX_TRANSPARENT，即"整窗穿透"）：
    面板点不到 ❌ —— 官方文档说该样式会让"窗口形状被忽略、鼠标事件全部传给下方窗口"，
    所以它是全有或全无，不能用来做"部分区域穿透"。

于是最终选了另一条路（保持真实窗口语义）：单窗口宿主 + 面板"分离/停靠"，
见 `ui_main_shell.py`。
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import Qt, QTimer, QPoint
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication, QLabel, QPushButton, QVBoxLayout, QWidget,
)

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "_probe_overlay_helper.py")
LOG = os.path.join(HERE, "_overlay_helper.log")

u32 = ctypes.windll.user32
u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


u32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
M_MOVE, M_DOWN, M_UP = 0x0001, 0x0002, 0x0004


def send_mouse(flags):
    return u32.SendInput(1, ctypes.byref(
        INPUT(type=0, u=_U(mi=MOUSEINPUT(0, 0, 0, flags, 0, None)))),
        ctypes.sizeof(INPUT))


def click_at(x, y):
    u32.SetCursorPos(x, y)
    time.sleep(0.15)
    send_mouse(M_DOWN)
    time.sleep(0.05)
    send_mouse(M_UP)
    time.sleep(0.30)


def ex_style(hwnd):
    return int(u32.GetWindowLongPtrW(int(hwnd), GWL_EXSTYLE))


# ---------------------------------------------------------------- 覆盖层 + 面板
class Panel(QWidget):
    """"面板"：不透明、可交互的子控件（自由摆放在覆盖层里）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.n = 0
        self.setStyleSheet("background:#ffffff; border:2px solid #1a73e8;")
        lay = QVBoxLayout(self)
        self.lbl = QLabel("面板（子控件）\n点击计数：0")
        self.lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.lbl)
        self.btn = QPushButton("按钮")
        self.btn.clicked.connect(self._on_btn)
        lay.addWidget(self.btn)

    def _bump(self, who):
        self.n += 1
        self.lbl.setText(f"面板（子控件）\n点击计数：{self.n}（{who}）")

    def _on_btn(self):
        self._bump("按钮")

    def mousePressEvent(self, e):
        self._bump("面板")


class Overlay(QWidget):
    """全屏、全透明、无边框的覆盖层（唯一顶层窗口，子控件在里面任意摆放）"""

    def __init__(self, transparent_style):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window |
                            Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._want_transparent = transparent_style
        self.panel = Panel(self)
        self.panel.setGeometry(500, 360, 300, 200)
        self.hits = 0

    def showEvent(self, e):
        super().showEvent(e)
        hwnd = int(self.winId())
        st = ex_style(hwnd)
        if self._want_transparent:
            st |= WS_EX_TRANSPARENT
        u32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, st)
        self._ex = ex_style(hwnd)

    def mousePressEvent(self, e):
        self.hits += 1


def run_case(name, transparent_style, app):
    # 下层窗口（另一个进程）
    if os.path.exists(LOG):
        os.remove(LOG)
    helper = subprocess.Popen(
        [sys.executable, HELPER, "620", "620", "420", "300", LOG, "12"])
    t0 = time.time()
    ready = False
    while time.time() - t0 < 6:
        if os.path.exists(LOG) and "ready" in open(LOG, encoding="utf-8").read():
            ready = True
            break
        time.sleep(0.1)
    time.sleep(0.4)

    ov = Overlay(transparent_style)
    scr = app.primaryScreen().virtualGeometry()
    ov.setGeometry(scr)
    ov.show()
    for _ in range(12):
        app.processEvents()
        time.sleep(0.05)
    ov.raise_()
    for _ in range(10):
        app.processEvents()
        time.sleep(0.05)

    def helper_clicks():
        try:
            txt = open(LOG, encoding="utf-8").read()
        except Exception:  # noqa: BLE001
            return -1
        return sum(1 for line in txt.splitlines() if line.startswith("click"))

    # ① 点面板上的按钮
    c0 = ov.panel.n
    bp = ov.panel.btn
    center = bp.mapToGlobal(QPoint(bp.width() // 2, bp.height() // 2))
    click_at(center.x(), center.y())
    for _ in range(8):
        app.processEvents()
        time.sleep(0.03)
    panel_ok = ov.panel.n > c0

    # ② 点覆盖层空白处，下面的 helper 应当收到
    h0 = helper_clicks()
    click_at(700, 700)                  # helper 矩形 (620,620,420,300) 内、面板之外
    for _ in range(8):
        app.processEvents()
        time.sleep(0.03)
    h1 = helper_clicks()
    pass_ok = h1 > h0

    ex = getattr(ov, "_ex", 0)
    print(f"\n[{name}]", flush=True)
    print(f"    扩展样式 = 0x{ex:08X}"
          f"｜LAYERED={'是' if ex & WS_EX_LAYERED else '否'}"
          f"｜TRANSPARENT={'是' if ex & WS_EX_TRANSPARENT else '否'}", flush=True)
    print(f"    ① 点面板上的按钮 → 面板计数 {'+1（可点 ✅）' if panel_ok else '没变（点不到 ❌）'}"
          f"  面板={ov.panel.n}", flush=True)
    print(f"    ② 点空白处 → 下层进程计数 {h0} → {h1} "
          f"{'（穿透了 ✅）' if pass_ok else '（没穿透 ❌）'}"
          f"｜覆盖层自身收到 {ov.hits} 次", flush=True)

    ov.hide()
    ov.deleteLater()
    app.processEvents()
    try:
        helper.terminate()
    except Exception:  # noqa: BLE001
        pass
    time.sleep(0.5)
    return panel_ok, pass_ok, ex


def main():
    app = QApplication([])
    print("=" * 74, flush=True)
    print("全屏透明覆盖层实测：空白处穿透 vs 面板处可点", flush=True)
    print("=" * 74, flush=True)
    print(f"屏幕虚拟区域 = {app.primaryScreen().virtualGeometry()}"
          f"｜屏幕数 = {len(app.screens())}", flush=True)

    a = run_case("A. 只用 per-pixel alpha（不加 TRANSPARENT）", False, app)
    b = run_case("B. LAYERED + TRANSPARENT（整窗穿透）", True, app)

    print("\n" + "=" * 74, flush=True)
    print("结论", flush=True)
    print(f"  A 方案：面板可点 = {a[0]}｜空白穿透 = {a[1]}", flush=True)
    print(f"  B 方案：面板可点 = {b[0]}｜空白穿透 = {b[1]}", flush=True)
    print("=" * 74, flush=True)
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
