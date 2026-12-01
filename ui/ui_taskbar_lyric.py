# -*- coding: utf-8 -*-
"""任务栏歌词（2026-11-21 用户）：贴在任务栏里的单行歌词覆盖层。

为什么单独做一个窗口：
  · Windows 没有"往任务栏里写字"的公开接口，Deskband 在 Win11 已被移除；
  · 可行做法就是一个**无边框 + 置顶 + 点击穿透 + 不进任务栏**的透明小窗，
    按 `SHAppBarMessage(ABM_GETTASKBARPOS)` 给出的任务栏矩形贴上去；
  · 只画文字、不画底，任务栏图标仍然可见；文字颜色按任务栏实际深浅自动取白/黑，
    不描边；固定显示 14 个汉字宽度，超长时在本句唱过一半后向左滚动一次。

跟随规则：
  · 任务栏在下方/上方 → 水平居中；左/右竖排任务栏暂不显示；
  · 开启自动隐藏时，鼠标不在任务栏边缘就隐藏；
  · 前台窗口全屏（游戏/视频）时自动隐藏；
  · 每 500ms 重新量一次，分辨率/DPI/任务栏位置变了也能跟上。
"""
import atexit
import ctypes
import threading
import time
import weakref
from ctypes import wintypes

from PySide6.QtCore import (
    QElapsedTimer, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath,
)
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QToolButton, QWidget,
)

try:
    import lyrics as _lyrics
except ImportError:  # pragma: no cover
    from core import lyrics as _lyrics

try:
    from utils import music_icon_path
except ImportError:  # pragma: no cover
    music_icon_path = None

try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme

_ABM_GETSTATE = 4
_ABM_GETTASKBARPOS = 5
_ABS_AUTOHIDE = 0x00000001
_ABE_LEFT, _ABE_TOP, _ABE_RIGHT, _ABE_BOTTOM = 0, 1, 2, 3
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_MONITOR_DEFAULTTONEAREST = 2
_VK_LBUTTON = 0x01
# 2026-11-30（用户）：点任务栏时任务栏会把自己顶到 topmost 最前，覆盖层被盖住
# 直到 500ms 的跟随定时器再顶回来 —— 表现为歌词/控件闪一下。这里挂一个
# 前台窗口事件钩子，任务栏一被激活就立刻（并在 200ms 内反复）把覆盖层顶回去。
_EVENT_SYSTEM_FOREGROUND = 0x0003
_WINEVENT_OUTOFCONTEXT = 0x0000
_WINEVENT_SKIPOWNPROCESS = 0x0002
_RAISE_BURST_TIMES = 12          # 25ms × 12 ≈ 300ms，盖住任务栏的置顶动画
_RAISE_BURST_MS = 25
# 任务栏播放控件：三枚 28px 按钮 + 间距；歌词右边紧贴它（不留间隙）
_CTRL_W = 96
_CTRL_RIGHT_GAP = 6      # 控件右边缘到托盘区的距离

_user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
_shell32 = ctypes.windll.shell32 if hasattr(ctypes, "windll") else None
_gdi32 = ctypes.windll.gdi32 if hasattr(ctypes, "windll") else None
_HWND_TOPMOST_PTR = ctypes.c_void_p(-1)
_WIN_EVENT_PROC = ctypes.WINFUNCTYPE(
    None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
    wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)

# 64 位下必须显式声明 HWND 参数类型，否则 ctypes 会把 64 位句柄截成 32 位
if _user32 is not None:
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowW.restype = wintypes.HWND
    _user32.FindWindowExW.argtypes = [
        wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowExW.restype = wintypes.HWND
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.GetDoubleClickTime.restype = wintypes.UINT
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.MonitorFromWindow.restype = wintypes.HANDLE
    _user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    _user32.SetWindowPos.restype = wintypes.BOOL
    # 2026-11-30：前台窗口事件钩子（回调类型见下方 `_WIN_EVENT_PROC`）
    _user32.SetWinEventHook.argtypes = [
        wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
        _WIN_EVENT_PROC, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
    _user32.SetWinEventHook.restype = wintypes.HANDLE
    _user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
    _user32.UnhookWinEvent.restype = wintypes.BOOL
    # 2026-11-26：任务栏颜色采样走屏幕 DC（物理像素，不受 DPI 影响）
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
if _gdi32 is not None:
    _gdi32.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.GetPixel.restype = wintypes.DWORD
if _shell32 is not None:
    _shell32.SHAppBarMessage.argtypes = [wintypes.DWORD, ctypes.c_void_p]
    _shell32.SHAppBarMessage.restype = ctypes.c_ulonglong


class _APPBARDATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uCallbackMessage", wintypes.UINT),
        ("uEdge", wintypes.UINT),
        ("rc", wintypes.RECT),
        ("lParam", wintypes.LPARAM),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _taskbar_rect():
    """任务栏的**物理像素**矩形与贴边方向；拿不到返回 (None, 0)。"""
    try:
        abd = _APPBARDATA()
        abd.cbSize = ctypes.sizeof(_APPBARDATA)
        if not _shell32.SHAppBarMessage(_ABM_GETTASKBARPOS, ctypes.byref(abd)):
            return None, 0
        r = abd.rc
        return (r.left, r.top, r.right - r.left, r.bottom - r.top), int(abd.uEdge)
    except Exception:  # noqa: BLE001
        return None, 0


def _taskbar_autohide():
    try:
        abd = _APPBARDATA()
        abd.cbSize = ctypes.sizeof(_APPBARDATA)
        state = _shell32.SHAppBarMessage(_ABM_GETSTATE, ctypes.byref(abd))
        return bool(int(state) & _ABS_AUTOHIDE)
    except Exception:  # noqa: BLE001
        return False


def _foreground_fullscreen():
    """前台窗口是否铺满它所在的显示器（桌面/任务栏本身不算）。"""
    if _user32 is None:
        return False
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return False
        buf = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, buf, 256)
        if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd",
                         "Shell_SecondaryTrayWnd"):
            return False
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        mon = _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
        if not mon:
            return False
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not _user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return False
        m = mi.rcMonitor
        return (rect.left <= m.left + 2 and rect.top <= m.top + 2
                and rect.right >= m.right - 2 and rect.bottom >= m.bottom - 2)
    except Exception:  # noqa: BLE001
        return False


def _tray_left_physical():
    """托盘区（含"显示隐藏的图标"）左边界，物理像素；拿不到返回 None。"""
    if _user32 is None:
        return None
    try:
        tray = _user32.FindWindowW("Shell_TrayWnd", None)
        if not tray:
            return None
        notify = _user32.FindWindowExW(tray, 0, "TrayNotifyWnd", None)
        if not notify:
            return None
        r = wintypes.RECT()
        if not _user32.GetWindowRect(notify, ctypes.byref(r)):
            return None
        return int(r.left)
    except Exception:  # noqa: BLE001
        return None


def _system_taskbar_dark():
    """Windows「系统模式」下任务栏是否为深色；读不到返回 None。

    这是采样失败时的兜底：SystemUsesLightTheme=0 → 深色任务栏（白字）。
    注意它只是系统主题，不代表任务栏实际颜色（强调色/透明效果可能不同），
    所以优先用屏幕采样，读不到再用这个。
    """
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            value, _typ = winreg.QueryValueEx(k, "SystemUsesLightTheme")
        return int(value) == 0
    except Exception:  # noqa: BLE001
        return None


def _taskbar_dark_by_pixels(raw):
    """采样任务栏左侧像素，平均亮度 <128 判为深色；失败返回 None。

    `raw` 是物理像素矩形（`_taskbar_rect()` 的返回值）。
    取左侧 20% 宽度、垂直 25%~75% 区域，避开顶部强调色线条和任务栏图标边缘，
    也避开右侧的歌词/控件窗口。
    """
    if raw is None or _user32 is None or _gdi32 is None:
        return None
    try:
        x, y, w, h = [int(v) for v in raw]
        hdc = _user32.GetDC(0)
        if not hdc:
            return None
        try:
            sw = min(220, max(60, int(w * 0.2)))
            y0 = y + max(2, int(h * 0.25))
            y1 = y + max(4, min(h - 2, int(h * 0.75)))
            step_y = max(1, (y1 - y0) // 2)
            step_x = max(1, sw // 10)
            total = 0.0
            n = 0
            for yy in range(y0, y1 + 1, step_y):
                for xx in range(x + 8, x + 8 + sw, step_x):
                    v = int(_gdi32.GetPixel(hdc, xx, yy))
                    if v == 0xFFFFFFFF:
                        continue
                    r = v & 0xFF
                    g = (v >> 8) & 0xFF
                    b = (v >> 16) & 0xFF
                    total += 0.299 * r + 0.587 * g + 0.114 * b
                    n += 1
            if n <= 0:
                return None
            return (total / n) < 128.0
        finally:
            _user32.ReleaseDC(0, hdc)
    except Exception:  # noqa: BLE001
        return None


class _TaskbarColorSampler(QObject):
    """后台采样任务栏深浅；歌词窗与播放控件窗共用这一份实现。

    采样必须离开主线程：`GetDC(0)` + `GetPixel` 取屏幕 DC 要经 DWM 合成，
    单次要几十毫秒，在主线程里就是肉眼可见的周期性卡顿。结果通过信号回到
    UI 线程；窗口销毁后 emit 会抛 RuntimeError，直接吞掉即可。
    """

    sampled = Signal(object)      # True=深色 / False=浅色 / None=采样失败
    _done = Signal(object)

    def __init__(self, interval_ms=10000, force_interval_ms=1500, parent=None):
        super().__init__(parent)
        self._interval = max(1000, int(interval_ms))
        self._force_interval = max(0, int(force_interval_ms))
        self._clock = QElapsedTimer()
        self._clock.start()
        self._busy = False
        self._busy_ts = 0.0
        self._gen = 0                 # AUD-144：采样批次号，只接受最新一批的结果
        self._done.connect(self._on_done)

    def maybe_sample(self, raw=None, force=False):
        """按节流发起一次后台采样；`force` 只放宽到 force_interval_ms。"""
        if self._busy and time.monotonic() - self._busy_ts < 5.0:
            return
        wait = self._force_interval if force else self._interval
        if self._clock.elapsed() < wait:
            return
        self._clock.restart()
        self._busy = True
        self._busy_ts = time.monotonic()
        self._gen += 1
        gen = self._gen
        rect = tuple(int(v) for v in raw) if raw else None

        def _run():
            try:
                dark = _taskbar_dark_by_pixels(rect)
            except Exception:  # noqa: BLE001
                dark = None
            try:
                self._done.emit((gen, dark))
            except RuntimeError:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _on_done(self, payload):
        # AUD-144：超时后又起了一条线程时，旧线程晚到的结果必须丢掉，
        # 否则会用更早的采样覆盖新结果（任务栏切换深浅色时闪回旧色）。
        try:
            gen, dark = payload
        except Exception:  # noqa: BLE001
            gen, dark = None, payload
        if gen is not None and gen != self._gen:
            return
        self._busy = False
        self.sampled.emit(dark)


def _cursor_near_edge(edge):
    """任务栏自动隐藏时，只有鼠标贴近屏幕边缘才显示歌词/控件。"""
    try:
        scr = QApplication.primaryScreen()
        if scr is None:
            return True
        g = scr.geometry()
        p = QCursor.pos()
        if edge == _ABE_BOTTOM:
            return p.y() >= g.bottom() - 3
        return p.y() <= g.top() + 3
    except Exception:  # noqa: BLE001
        return True


def _raise_topmost(widget):
    """任务栏也是置顶层；定期把自己再顶到最上面（不激活、不改变尺寸）。"""
    if _user32 is None:
        return
    try:
        hwnd = int(widget.winId())
        _user32.SetWindowPos(wintypes.HWND(hwnd), _HWND_TOPMOST_PTR,
                             0, 0, 0, 0,
                             _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)
    except Exception:  # noqa: BLE001
        pass


# 2026-11-30（用户）：任务栏激活后立即把歌词窗/控件窗重新顶回 topmost。
# 覆盖层是 `Qt.Tool + 点击穿透`，收不到"被任务栏盖住"的消息，只能靠全局事件：
# 用 `SetWinEventHook(EVENT_SYSTEM_FOREGROUND)` 监听前台切换，任务栏一激活就
# 立刻顶一次，并在 300ms 内每 25ms 再顶一次，压住任务栏自己的置顶动画。
_overlay_refs = []
_raise_timer = None
_raise_burst_left = 0
_fg_hook = None
_fg_proc = None


def _raise_visible_overlays():
    """把所有仍存活的覆盖层重新顶到 topmost；全屏前台时不动（避免盖住游戏）。"""
    if _foreground_fullscreen():
        return
    alive = []
    for ref in _overlay_refs:
        w = ref()
        if w is None:
            continue
        alive.append(ref)
        try:
            if w.isVisible():
                _raise_topmost(w)
        except Exception:  # noqa: BLE001
            pass
    _overlay_refs[:] = alive


def _tick_raise_burst():
    global _raise_burst_left
    _raise_visible_overlays()
    _raise_burst_left -= 1
    if _raise_burst_left <= 0 and _raise_timer is not None:
        _raise_timer.stop()


def _schedule_overlay_raise():
    """前台切换（通常是点了任务栏）后：立即顶一次 + 短时间连续补顶。"""
    global _raise_burst_left
    if QApplication.instance() is None:
        return
    _raise_visible_overlays()
    if _raise_timer is None:
        return
    _raise_burst_left = _RAISE_BURST_TIMES
    if not _raise_timer.isActive():
        _raise_timer.start()


def _on_foreground_event(_hook, _event, _hwnd, _obj, _child, _thread, _ts):
    try:
        _schedule_overlay_raise()
    except Exception:  # noqa: BLE001
        pass


def _ensure_raise_timer():
    global _raise_timer
    if _raise_timer is not None:
        return
    _raise_timer = QTimer()             # 无父对象：模块级存活到进程退出
    _raise_timer.setInterval(_RAISE_BURST_MS)
    _raise_timer.timeout.connect(_tick_raise_burst)


def _install_foreground_hook():
    global _fg_hook, _fg_proc
    if _fg_hook is not None or _user32 is None:
        return
    try:
        _fg_proc = _WIN_EVENT_PROC(_on_foreground_event)
        _fg_hook = _user32.SetWinEventHook(
            _EVENT_SYSTEM_FOREGROUND, _EVENT_SYSTEM_FOREGROUND,
            0, _fg_proc, 0, 0,
            _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNPROCESS)
        if not _fg_hook:
            _fg_hook = None
    except Exception:  # noqa: BLE001
        _fg_hook = None


def _register_overlay(widget):
    """覆盖层窗口建好后登记：前台切换时统一补顶。"""
    _overlay_refs.append(weakref.ref(widget))
    _ensure_raise_timer()
    _install_foreground_hook()


def _unhook_foreground():
    global _fg_hook
    if _fg_hook is not None and _user32 is not None:
        try:
            _user32.UnhookWinEvent(_fg_hook)
        except Exception:  # noqa: BLE001
            pass
        _fg_hook = None


atexit.register(_unhook_foreground)


class TaskbarLyricWindow(QWidget):
    """任务栏歌词覆盖层（只显示当前一句，不做逐字填充）。"""

    # 2026-11-23（用户）：在歌词区域双击 → 恢复/前置主界面。
    # 窗口是点击穿透的，收不到 mouseDoubleClickEvent，所以用全局轮询观察。
    restore_requested = Signal()

    def __init__(self, dark=False, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowTransparentForInput
            | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.NoFocus)
        self._dark = bool(dark)
        # 2026-11-26（用户）：文字颜色跟**任务栏实际颜色**走，不再跟应用主题。
        # 先读系统模式兜底，之后由 `_TaskbarColorSampler` 后台每隔 10 秒修正。
        initial = _system_taskbar_dark()
        self._taskbar_dark = bool(dark) if initial is None else bool(initial)
        self._sampler = _TaskbarColorSampler(parent=self)
        self._sampler.sampled.connect(self._on_theme_sampled)
        self._enabled = False
        self._gate = None             # 2026-11-22（用户）：三态模式回调（最小化时/始终）
        self._lines = []
        self._pos = 0
        self._idx = -1
        self._playing = False
        self._char_map = {}
        self._pc = None
        self._est = 0
        self._pos_ts = 0
        self._clock = QElapsedTimer()
        self._clock.start()
        # 2026-11-26（用户）：固定宽度（14 个汉字）+ 过长时本句过半向左滚动一次。
        self._view_w = 0.0
        self._text_w = 0.0
        self._max_scroll = 0.0
        self._scroll = 0.0
        self._scroll_from = 0.0
        self._scroll_to = 0.0
        self._scroll_dur = 800        # 2026-11-27（用户）：滚动动画 800ms
        self._scroll_clock = QElapsedTimer()
        self._scroll_clock.start()
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(33)
        self._scroll_timer.timeout.connect(self._tick_scroll)
        self._accent = QColor("#4FC3F7")
        self._font = QFont("微软雅黑", 11, QFont.Bold)
        # 文本宽度缓存：key=(整句, 字号)，避免 paintEvent 每帧测量/切前缀
        self._metrics_key = None
        self._char_acc = [0.0]
        self._text_w = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._follow)
        self._timer.start()
        # 2026-11-22（用户）：逐字填充 30fps 补间（引擎位置通常只有 ~10Hz，直接用会一顿一顿）
        self._tween = QTimer(self)
        self._tween.setInterval(33)
        self._tween.timeout.connect(self._tick_fill)
        # 2026-11-23（用户）：双击歌词恢复主界面。窗口本身点击穿透（不能拦截
        # 单击，否则会挡住任务栏图标），这里只"观察"光标处左键的按下沿。
        self._prev_lbtn = False
        self._last_click_ts = 0
        self._last_click_pos = QPoint()
        self._click_timer = QTimer(self)
        self._click_timer.setInterval(30)
        self._click_timer.timeout.connect(self._poll_taskbar_double_click)
        # 2026-11-30（用户）：点任务栏后立即补顶，避免被任务栏盖住闪一下
        _register_overlay(self)

    # ---------------------------------------------------------------- 外部
    def set_enabled(self, on):
        self._enabled = bool(on)
        if self._enabled:
            # 功能开启才起节拍；关闭时全部停掉，别让常驻空转（AUD-143）
            self._timer.start()
            self._tween.start()
            self._click_timer.start()
            self._follow()
        else:
            self._timer.stop()
            self._tween.stop()
            self._click_timer.stop()
            self.hide()

    def set_gate(self, fn):
        """三态模式的外部判定：返回 False 时隐藏（如"只在最小化时显示"）。"""
        self._gate = fn

    def set_theme(self, dark):
        self._dark = bool(dark)
        try:
            self._accent = QColor(_theme.runtime_accent(self._dark))
        except Exception:  # noqa: BLE001
            self._accent = QColor("#4FC3F7")
        self.update()

    def set_lyric(self, lines):
        self._lines = list(lines or [])
        self._idx = _lyrics.index_at(self._lines, self._pos) if self._lines else -1
        try:
            self._pc = _lyrics.per_char_ms(self._lines) if self._lines else None
        except Exception:  # noqa: BLE001
            self._pc = None
        self._reset_scroll()
        self._follow()

    def set_char_times(self, chars):
        """2026-11-22（用户）：逐字歌词（`.lrc` 里的 `[wx:]`）→ 任务栏做逐字填充。"""
        cmap = {}
        for item in list(chars or []):
            try:
                ms, text, segs = item[0], item[1], item[2]
                cmap[(int(ms), str(text))] = segs
            except Exception:  # noqa: BLE001
                continue
        self._char_map = cmap
        self.update()

    def set_position(self, pos_ms):
        try:
            pos = int(pos_ms or 0)
        except Exception:  # noqa: BLE001
            pos = 0
        self._pos = pos
        self._est = pos
        self._pos_ts = self._clock.elapsed()
        idx = _lyrics.index_at(self._lines, pos) if self._lines else -1
        if idx != self._idx:
            self._idx = idx
            self._reset_scroll()
            self._follow()
        elif self.isVisible():
            self._update_scroll_target()
            self.update()

    def set_playing(self, playing):
        self._playing = bool(playing)
        if self._playing:
            self._pos_ts = self._clock.elapsed()
        self.update()

    def _tick_fill(self):
        """30fps 把播放位置外推到当前时刻，逐字填充才顺滑。"""
        if not self._playing or not self._enabled or not self.isVisible():
            return
        try:
            self._est = self._pos + max(0, self._clock.elapsed() - self._pos_ts)
        except Exception:  # noqa: BLE001
            self._est = self._pos
        self._update_scroll_target()
        if self._scroll_timer.isActive():
            return          # 滚动动画自己会重绘，避免同一帧刷两次
        self.update()

    def _poll_taskbar_double_click(self):
        """30ms 轮询：只**观察**光标在歌词区域内时的左键按下沿，不拦截输入。"""
        if _user32 is None or not self.isVisible():
            self._prev_lbtn = False
            self._last_click_ts = 0
            return
        try:
            down = bool(_user32.GetAsyncKeyState(_VK_LBUTTON) & 0x8000)
        except Exception:  # noqa: BLE001
            down = False
        if down and not self._prev_lbtn:
            try:
                pt = wintypes.POINT()
                if _user32.GetCursorPos(ctypes.byref(pt)):
                    scr = QApplication.primaryScreen()
                    dpr = (float(scr.devicePixelRatio() or 1.0)
                           if scr is not None else 1.0)
                    pos = QPoint(int(round(pt.x / dpr)), int(round(pt.y / dpr)))
                    if self.geometry().contains(pos):
                        self._note_click(pos, self._clock.elapsed())
            except Exception:  # noqa: BLE001
                pass
        self._prev_lbtn = down

    def _note_click(self, pos, now_ms):
        """记录一次歌词区域内的按下；与上一次构成双击时发 `restore_requested`。

        独立成方法是为了让探针能直接喂两次点击坐标（不依赖真实鼠标）。
        """
        try:
            dt = int(_user32.GetDoubleClickTime()) if _user32 is not None else 500
        except Exception:  # noqa: BLE001
            dt = 500
        dt = max(200, min(1000, dt))
        if (self._last_click_ts
                and 0 <= int(now_ms) - int(self._last_click_ts) <= dt
                and (pos - self._last_click_pos).manhattanLength() <= 8):
            self._last_click_ts = 0
            self.restore_requested.emit()
            return True
        self._last_click_ts = int(now_ms)
        self._last_click_pos = QPoint(pos)
        return False

    def text(self):
        """当前该显示的歌词（测试/探针用）。"""
        if not self._lines:
            return ""
        idx = self._idx
        if idx < 0:
            idx = 0
        try:
            return str(self._lines[idx][1] or "")
        except Exception:  # noqa: BLE001
            return ""

    # ---------------------------------------------------------------- 跟随任务栏
    def _follow(self):
        if not self._enabled:
            self.hide()
            return
        if self._gate is not None:
            try:
                if not self._gate():
                    self.hide()
                    return
            except Exception:  # noqa: BLE001
                pass
        if _foreground_fullscreen():
            self.hide()
            return
        raw, edge = _taskbar_rect()
        if raw is None or edge not in (_ABE_BOTTOM, _ABE_TOP):
            # 左/右竖排任务栏暂不支持：空间太窄，横向歌词塞不下
            self.hide()
            return
        if _taskbar_autohide() and not _cursor_near_edge(edge):
            self.hide()
            return
        if not self.text():
            self.hide()
            return
        scr = QApplication.primaryScreen()
        if scr is None:
            self.hide()
            return
        try:
            dpr = float(scr.devicePixelRatio() or 1.0)
        except Exception:  # noqa: BLE001
            dpr = 1.0
        x, y, w, h = [int(round(v / dpr)) for v in raw]
        if w <= 0 or h <= 0:
            self.hide()
            return
        # 2026-11-21（用户）：歌词靠右 —— 右边留出任务栏播放控件的位置，
        # 控件的右边再紧贴 Windows「显示隐藏的图标」。
        tray_phys = _tray_left_physical()
        if tray_phys is not None:
            tray_left = int(round(tray_phys / dpr))
        else:
            tray_left = x + w - min(220, max(120, int(w * 0.16)))
        # 2026-11-26（用户）：歌词窗右边缘直接贴播放控件左边缘（不留间隙）。
        right_limit = tray_left - _CTRL_W - _CTRL_RIGHT_GAP
        win_h = max(18, h)
        avail = max(120, right_limit - x)
        text = self.text()
        # 2026-11-26（用户）：固定宽度 = 10 个汉字（省任务栏空间），左右无内边距。
        px = max(12, min(20, int(win_h * 0.44)))
        font = QFont(self._font)
        font.setPixelSize(px)
        self._font = font
        fm = QFontMetrics(font)
        self._text_w = float(fm.horizontalAdvance(text))
        fixed_w = fm.horizontalAdvance("汉" * 10)
        win_w = max(80, min(fixed_w, avail))
        win_x = max(x, right_limit - win_w)
        self._view_w = max(40.0, float(win_w))
        self._max_scroll = max(0.0, self._text_w - self._view_w)
        if self._scroll > self._max_scroll:
            self._scroll = self._max_scroll
        self._scroll_to = min(self._scroll_to, self._max_scroll)
        first_show = not self.isVisible()
        self._sample_taskbar_theme(raw, force=first_show)
        # 2026-11-27（用户）：歌词显示区域整体上移 2px、左移 4px（视觉微调）
        geo = QRect(max(x, win_x - 4), max(0, y - 2), win_w, win_h)
        if self.geometry() != geo:
            self.setGeometry(geo)
        if not self.isVisible():
            self.show()
        _raise_topmost(self)
        self._update_scroll_target()
        self.update()

    # ---------------------------------------------------------------- 任务栏颜色
    def _sample_taskbar_theme(self, raw, force=False):
        """发起一次后台采样（节流与线程管理见 `_TaskbarColorSampler`）。"""
        self._sampler.maybe_sample(raw, force=force)

    def _on_theme_sampled(self, dark):
        if dark is None:
            return
        dark = bool(dark)
        if dark != self._taskbar_dark:
            self._taskbar_dark = dark
            self.update()

    def _played_color(self):
        """已唱部分的颜色：跟任务栏深浅自适应。

        2026-11-26（用户）：深色任务栏用原本的亮强调色（如绿色），
        浅色任务栏把亮色压深（如深绿色），否则浅底上的亮色几乎看不清；
        反向也兜底：深底配深强调色时自动提亮。
        """
        try:
            c = QColor(self._accent)
        except Exception:  # noqa: BLE001
            c = QColor("#4FC3F7")
        luma = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        if self._taskbar_dark:
            if luma < 120:
                c = c.lighter(160)
        elif luma > 130:
            c = c.darker(145)
        c.setAlpha(255)
        return c

    # ---------------------------------------------------------------- 滚动
    def _reset_scroll(self):
        self._scroll = 0.0
        self._scroll_from = 0.0
        self._scroll_to = 0.0
        self._scroll_timer.stop()

    def _animate_scroll(self, target):
        target = max(0.0, min(float(target), self._max_scroll))
        if abs(target - self._scroll_to) < 0.5:
            return
        self._scroll_from = self._scroll
        self._scroll_to = target
        self._scroll_clock.restart()
        self._scroll_timer.start()

    def _tick_scroll(self):
        try:
            t = self._scroll_clock.elapsed() / float(self._scroll_dur)
        except Exception:  # noqa: BLE001
            t = 1.0
        t = max(0.0, min(1.0, t))
        ease = 1.0 - (1.0 - t) ** 3
        self._scroll = self._scroll_from + (self._scroll_to - self._scroll_from) * ease
        self.update()
        if t >= 1.0:
            self._scroll = self._scroll_to
            self._scroll_timer.stop()

    def _current_frac(self):
        idx = self._idx
        if not (0 <= idx < len(self._lines)):
            return 0.0
        try:
            frac = _lyrics.karaoke_frac(
                self._lines, self._char_map, idx, self._est, self._pc) or 0.0
            return max(0.0, min(1.0, float(frac)))
        except Exception:  # noqa: BLE001
            return 0.0

    def _update_scroll_target(self):
        """本句唱过一半 → 滚到最左，露出整句；否则回 0。"""
        if self._max_scroll <= 0.5:
            self._animate_scroll(0.0)
            return
        target = self._max_scroll if self._current_frac() >= 0.5 else 0.0
        self._animate_scroll(target)

    # ---------------------------------------------------------------- 绘制
    def _ensure_metrics(self, full):
        """缓存整句宽度与每个前缀宽度；只在文本或字号变化时重算一次。"""
        key = (full, self._font.pixelSize())
        if self._metrics_key == key:
            return
        fm = QFontMetrics(self._font)
        acc = [0.0] * (len(full) + 1)
        for i in range(1, len(full) + 1):
            acc[i] = float(fm.horizontalAdvance(full[:i]))
        self._metrics_key = key
        self._char_acc = acc
        self._text_w = acc[-1]

    def paintEvent(self, _e):
        full = self.text()
        if not full:
            return
        self._ensure_metrics(full)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setFont(self._font)
        fm = QFontMetrics(self._font)
        # 2026-11-22（用户）：逐字填充 —— 优先 `.lrc` 的 `[wx:]` 真时间戳，
        # 没有就按"本句起点 → 下一句起点"估算（与播放页/桌面歌词同一套）。
        frac = self._current_frac()
        played_chars = len(full) * frac
        # 2026-11-26（用户）：文字颜色跟任务栏深浅走，白/黑二选一，不描边。
        fill = (QColor(255, 255, 255, 242) if self._taskbar_dark
                else QColor(0, 0, 0, 242))
        played = self._played_color()
        free_w = max(1.0, float(self.width()))
        text_w = self._text_w
        if text_w <= free_w:
            # 短句：靠右，贴着任务栏播放控件（窗口内左右无内边距）
            x = free_w - text_w
        else:
            # 长句：从左侧开始，本句过半后整体左滚一次
            x = -self._scroll
        y = (self.height() - fm.height()) / 2.0 + fm.ascent()
        path = QPainterPath()
        path.addText(x, y, self._font, full)
        p.save()
        p.setClipRect(QRectF(0, 0, free_w, self.height()))
        p.fillPath(path, fill)
        if played_chars > 0:
            if played_chars >= len(full):
                clip_w = text_w
            else:
                ki = int(played_chars)
                fpart = played_chars - ki
                w0 = self._char_acc[ki]
                w1 = self._char_acc[ki + 1]
                clip_w = w0 + (w1 - w0) * fpart
            clip_w = max(1.0, min(clip_w, text_w))
            x0 = max(0.0, x)
            x1 = min(free_w, x + clip_w)
            if x1 > x0:
                p.save()
                p.setClipRect(QRectF(x0, 0, x1 - x0, self.height()))
                p.fillPath(path, played)
                p.restore()
        p.restore()


class TaskbarControlsWindow(QWidget):
    """任务栏播放控件（2026-11-21 用户）：上一首 / 播放暂停 / 下一首。

    贴在任务栏里、Windows「显示隐藏的图标」左侧；歌曲歌词在它左边。
    可点击（不像歌词窗那样穿透），但不抢焦点、不进任务栏。
    """

    prev_requested = Signal()
    play_pause_requested = Signal()
    next_requested = Signal()

    def __init__(self, dark=False, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        # 2026-11-26（用户）：按钮图标颜色跟任务栏实际深浅走（与歌词窗同一套采样）
        initial = _system_taskbar_dark()
        self._taskbar_dark = bool(dark) if initial is None else bool(initial)
        self._sampler = _TaskbarColorSampler(parent=self)
        self._sampler.sampled.connect(self._on_taskbar_theme)
        self._enabled = False
        self._gate = None
        self._playing = False

        lay = QHBoxLayout(self)
        # 左边距 0：让第一枚按钮紧贴窗口左边缘，与歌词无缝衔接
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(2)
        self.btn_prev = self._btn("skip_back")
        self.btn_prev.clicked.connect(self.prev_requested.emit)
        lay.addWidget(self.btn_prev, 0, Qt.AlignVCenter)
        self.btn_play = self._btn("play")
        self.btn_play.clicked.connect(self.play_pause_requested.emit)
        lay.addWidget(self.btn_play, 0, Qt.AlignVCenter)
        self.btn_next = self._btn("skip_forward")
        self.btn_next.clicked.connect(self.next_requested.emit)
        lay.addWidget(self.btn_next, 0, Qt.AlignVCenter)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._follow)
        self._apply_qss()
        self._sync_icons()
        # 2026-11-30（用户）：与歌词窗共用同一个前台事件钩子
        _register_overlay(self)

    def _btn(self, name):
        b = QToolButton()
        b.setFixedSize(28, 28)
        b.setIconSize(QSize(16, 16))
        b.setCursor(Qt.PointingHandCursor)
        b.setAutoRaise(True)
        b.setFocusPolicy(Qt.NoFocus)
        b.setProperty("iconName", name)
        return b

    def set_enabled(self, on):
        self._enabled = bool(on)
        if self._enabled:
            self._timer.start()
            self._follow()
        else:
            self._timer.stop()
            self.hide()

    def set_gate(self, fn):
        """三态模式的外部判定：返回 False 时隐藏（如"只在最小化时显示"）。"""
        self._gate = fn

    def set_theme(self, dark):
        """应用主题变化不再决定图标颜色（改由任务栏深浅采样决定），仅保留接口。"""
        self._apply_qss()
        self._sync_icons()

    def _on_taskbar_theme(self, dark):
        if dark is None:
            return
        dark = bool(dark)
        if dark == self._taskbar_dark:
            return
        self._taskbar_dark = dark
        self._apply_qss()
        self._sync_icons()

    def set_playing(self, playing):
        playing = bool(playing)
        if playing != self._playing:
            self._playing = playing
            self._sync_icons()

    def _apply_qss(self):
        hov = ("rgba(255,255,255,0.16)" if self._taskbar_dark
               else "rgba(0,0,0,0.10)")
        self.setStyleSheet(
            "QToolButton { background:transparent; border:none;"
            " border-radius:4px; }"
            f"QToolButton:hover {{ background:{hov}; }}")

    def _sync_icons(self):
        if music_icon_path is None:
            return
        dark = bool(self._taskbar_dark)
        for b in (self.btn_prev, self.btn_next):
            name = b.property("iconName")
            if name:
                b.setIcon(QIcon(music_icon_path(str(name), dark)))
        name = "pause" if self._playing else "play"
        self.btn_play.setProperty("iconName", name)
        self.btn_play.setIcon(QIcon(music_icon_path(name, dark)))

    def _follow(self):
        if not self._enabled:
            self.hide()
            return
        if self._gate is not None:
            try:
                if not self._gate():
                    self.hide()
                    return
            except Exception:  # noqa: BLE001
                pass
        if _foreground_fullscreen():
            self.hide()
            return
        raw, edge = _taskbar_rect()
        if raw is None or edge not in (_ABE_BOTTOM, _ABE_TOP):
            self.hide()
            return
        if _taskbar_autohide() and not _cursor_near_edge(edge):
            self.hide()
            return
        scr = QApplication.primaryScreen()
        if scr is None:
            self.hide()
            return
        try:
            dpr = float(scr.devicePixelRatio() or 1.0)
        except Exception:  # noqa: BLE001
            dpr = 1.0
        x, y, w, h = [int(round(v / dpr)) for v in raw]
        if w <= 0 or h <= 0:
            self.hide()
            return
        tray_phys = _tray_left_physical()
        if tray_phys is not None:
            tray_left = int(round(tray_phys / dpr))
        else:
            tray_left = x + w - min(220, max(120, int(w * 0.16)))
        cx = tray_left - _CTRL_W - _CTRL_RIGHT_GAP
        geo = QRect(cx, y, _CTRL_W, max(20, h))
        if self.geometry() != geo:
            self.setGeometry(geo)
        first_show = not self.isVisible()
        self._sampler.maybe_sample(raw, force=first_show)
        if not self.isVisible():
            self.show()
        _raise_topmost(self)
