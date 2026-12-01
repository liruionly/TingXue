# -*- coding: utf-8 -*-
"""听雪 2.0 主壳（M2）：左侧栏 + 内容区 + 底部 120px 播放条 + 当前列表抽屉。

设计口径（用户 2026-11-08 的七条决策）：
  · 侧栏 6 项：在线音乐 / 我的列表 / 歌单 / 排行榜 / 歌手 / 本地与下载；
  · 播放条高 120，"播放/暂停"按钮额外加大；
  · "当前列表"按钮放在播放条右侧，图标用 `assets/Icons/list_video_*.png`；
  · 内容区**直接挂现有页面**：0 页是在线音乐对话框（已建好的 5 页），
    1 页是本地列表窗（M4 再换成"本地与下载"）。

为什么不重写页面：1.x 的交互逻辑（播放会话、续播、预取、下载）全部长在
`OnlineMusicDialog` 上，M1b 只拆出了三个独立页。M2 先用"整块嵌入 + 切页"
把侧栏跑通，等 M4 把本地/下载补齐后再按真实边界拆。

兼容层：`main.py` 在壳模式下会调用宿主的
`set_panel_visible / panel_visible / panel_visibility_changed / closed /
restore_state / save_state / fit_to_body / apply_default_layout / set_topmost /
set_dark_mode / on_close_requested` —— 本类把它们按 2.0 语义实现（不是空实现）。
"""
import os
import threading
import time

from PySide6.QtCore import (
    QEasingCurve, QEvent, QPoint, QPointF, QPropertyAnimation, QRect, QRectF,
    QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import (
    QBrush, QColor, QCursor, QIcon, QLinearGradient, QPainter, QPainterPath,
    QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QFileDialog, QFrame,
    QGraphicsOpacityEffect, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMenu, QPushButton, QStackedWidget, QStyledItemDelegate,
    QSystemTrayIcon, QToolButton, QToolTip, QVBoxLayout, QWidget,
)

import config
from ui_frameless_dialog import FramelessWindow
from ui_mini_bar import MiniBar
from ui_now_playing import NowPlayingPage
from utils import (
    app_icon_path, format_ms, main_icon_path, music_icon_path,
    window_control_icon, write_log,
)

try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme

try:
    import recommend as _recommend
except ImportError:  # pragma: no cover
    from core import recommend as _recommend

# 2026-11-30（用户）：系统媒体控件（SMTC）—— 锁屏/音量键/耳机线控/蓝牙控制。
# 非 Windows 或缺少 winrt 包时 `WindowsSmtc` 为 None，所有调用点都有空判断。
try:
    from win_smtc import WindowsSmtc, import_error as _smtc_import_error
except ImportError:  # pragma: no cover
    try:
        from core.win_smtc import WindowsSmtc, import_error as _smtc_import_error
    except ImportError:
        WindowsSmtc = None

        def _smtc_import_error():
            return "win_smtc 模块缺失"

# 侧栏条目：(页键, 文本)。页键 "local" 是 2.0 新增的"本地与下载"。
# "radio" 是动作项（2026-11-16 用户）：点了就按「猜你喜欢」整单播放，不切页。
_NAV = (
    ("home", "主页"),
    ("radio", "随便听听"),
    ("search", "搜索"),
    ("mylist", "我的列表"),
    ("playlist", "歌单"),
    ("chart", "排行榜"),
    ("artist", "歌手"),
    ("local", "本地与下载"),
)

# 当前列表抽屉宽（够放"歌名 - 歌手"两行内的 30 个字左右）
_QUEUE_W = 320
# 播放条刷新节拍（与旧主窗一致：5Hz，够进度条顺滑又不费电）
_TICK_MS = 200
# §8.282：点封面进/出播放模式的整页上推/下滑动画（调试期 700ms）
_NAV_ANIM_MS = 700


# AUD-067：当前列表行上记"本地文件路径"，用于分片检查文件是否还存在
# （`Qt.UserRole + 2` 在本文件尚未占用；+1 是完整条目，+3 是 delegate 的缺失标记）。
_QUEUE_LOCAL_ROLE = Qt.UserRole + 2
# AUD-067：每次事件循环检查多少行（5000 行拆成 25 拍，主线程不会一次卡住）
_MISSING_CHECK_CHUNK = 200


class _QueueItemDelegate(QStyledItemDelegate):
    """当前列表行：本地文件已不存在时，在行上画一条暗红色横线。

    文字置灰由 `_refresh_queue` 写入的前景色负责（选中行仍走 QSS 的强调色），
    这里只补那条删除线；不影响其他行与选中态背景。
    """

    MISSING_ROLE = Qt.UserRole + 3

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if not bool(index.data(self.MISSING_ROLE)):
            return
        try:
            r = option.rect
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setPen(QPen(QColor(142, 44, 44, 210), 1.4))
            y = r.center().y() + 1
            painter.drawLine(QPointF(r.left() + 10, y),
                             QPointF(r.right() - 10, y))
            painter.restore()
        except Exception:  # noqa: BLE001
            pass


# §8.267：主壳 QSS 按**区域**拆开，不再整窗设一份。
# `QWidget.setStyleSheet()` 会把整棵子树重新抛光；在线音乐面板（836 个子控件）
# 被 reparent 进 `_stack` 后也在主壳子树里 —— 旧写法每切一次歌/主题，光这一条
# 就 ≈370ms。拆开后每段只碰自己那几十个控件，整窗重抛光不再发生。
# 根框（mainShellRoot）不走 QSS，改由 `MainShell.paintEvent` 自绘（见该类）。
_QSS_TITLE = """
QWidget#uiTitleStrip { background:%(panel)s; }
QLabel#uiTitleLabel { color:%(fg)s; font-size:12px; }
QToolButton#uiWinBtn { background:transparent; border:none; border-radius:0; }
QToolButton#uiWinBtn:hover { background:transparent; }
"""

# 2026-11-10（用户）：播放模式下背景要一直推到窗口顶部，标题栏也要用同一份背景。
# 标题栏本身必须**透明**，否则会盖住主壳自绘的整窗背景。
_QSS_TITLE_PLAY = """
QWidget#uiTitleStrip { background:transparent; }
QLabel#uiTitleLabel { color:%(fg)s; font-size:12px; }
QToolButton#uiWinBtn { background:transparent; border:none; border-radius:0; }
QToolButton#uiWinBtn:hover { background:transparent; }
"""

_QSS_SIDEBAR = """
QWidget#uiSidebar { background:%(panel)s; border-right:1px solid %(border)s; }
QPushButton#navBtn { background:transparent; border:none;
    border-radius:0; color:%(sub)s; text-align:left;
    padding-left:15px; font-size:13px; }
QPushButton#navBtn:hover { background:transparent; color:%(accent)s; }
QPushButton#navBtn:checked { background:transparent; color:%(accent)s;
    font-weight:bold; }
"""

_QSS_BAR = """
/* §8.304：进度线上移到播放条上沿 3px 后，这条 1px 顶边就成了"进度条下面多出的一条
   细线"，去掉；分隔由进度线本身负责。 */
QFrame#playerBar { background:%(panel_bar)s; border:none; }
QLabel#barTitle { color:%(fg)s; font-size:12px; font-weight:bold; }
QLabel#barArtist { color:%(sub)s; font-size:11px; }
QLabel#barLyric { color:%(sub)s; font-size:11px; background:transparent;
    border:none; padding:0; }
QLabel#barTime { color:%(sub)s; font-size:11px; }
QLabel#barCover { background:%(cover)s; border:1px solid %(border)s; border-radius:8px; }
QToolButton#barBtn { background:transparent; border:none; border-radius:0;
    color:%(sub)s; font-size:12px; }
QToolButton#barBtn:hover { background:transparent; color:%(accent)s; }
QToolButton#barBtn:pressed { background:transparent; color:%(accent)s; }
QToolButton#barBtn:checked { background:transparent; color:%(accent)s;
    font-weight:bold; }
QToolButton#barPlay { background:transparent; border:none; border-radius:0; }
QToolButton#barPlay:hover { background:transparent; }
"""

_QSS_NOW = """
/* 歌曲播放模式（点封面进入）：大封面旁的曲目信息 / 歌词 / 底部控制 */
/* 2026-11-23（用户）：字号随全屏尺寸放大（主壳按播放页 view_scale 动态替换 px 值） */
QLabel#npTitle { color:%(fg)s; font-size:%(np_title_px)spx; font-weight:bold; }
QLabel#npMeta { color:%(sub)s; font-size:%(np_meta_px)spx; }
QLabel#npTime { color:%(sub)s; font-size:%(np_time_px)spx; }
QLabel#npNoLyric { color:%(sub)s; font-size:%(np_no_lyric_px)spx; }
QToolButton#npSmallBtn { background:transparent; border:none; border-radius:0;
    color:%(sub)s; font-size:%(np_small_px)spx; }
QToolButton#npSmallBtn:hover { background:transparent; color:%(accent)s; }
QToolButton#npSmallBtn:pressed { background:transparent; color:%(accent)s; }
QToolButton#npSmallBtn:checked { background:transparent; color:%(accent)s;
    font-weight:bold; }
QToolButton#npBigBtn { background:transparent; border:none; border-radius:0; }
QToolButton#npBigBtn:hover { background:transparent; }
QToolButton#npPlayBtn { background:transparent; border:none; border-radius:0; }
QToolButton#npPlayBtn:hover { background:transparent; }
"""

_QSS_VOL = """
QFrame#volPopup { background:%(panel_popup)s; border:1px solid %(border)s;
    border-radius:8px; }
QLabel#volValue { color:%(sub)s; font-size:9px; }
"""

_QSS_QUEUE = """
QFrame#queueDrawer { background:%(panel_drawer)s; border-left:1px solid %(border)s; }
QLabel#queueTitle { color:%(fg)s; font-size:13px; font-weight:bold; }
QLabel#queueHint { color:%(sub)s; font-size:11px; }
QToolButton#barBtn { background:transparent; border:none; border-radius:0;
    color:%(sub)s; font-size:12px; }
QToolButton#barBtn:hover { background:transparent; color:%(accent)s; }
QListWidget#queueList { background:transparent; border:none;
    color:%(fg)s; font-size:12px; outline:none; }
QListWidget#queueList::item { padding:10px 8px; }
QListWidget#queueList::item:selected { background:%(sel)s; color:%(accent)s; }
/* 当前列表：超窄纵向滚动条；横向条直接关掉（用户第 1 条） */
QListWidget#queueList QScrollBar:vertical {
    background:transparent; width:6px; margin:0; border:none;
}
QListWidget#queueList QScrollBar::handle:vertical {
    background:%(scroll)s; border-radius:3px; min-height:30px;
}
QListWidget#queueList QScrollBar::handle:vertical:hover {
    background:%(scroll_hover)s;
}
QListWidget#queueList QScrollBar::add-line:vertical,
QListWidget#queueList QScrollBar::sub-line:vertical {
    height:0; background:transparent; border:none;
}
QListWidget#queueList QScrollBar::add-page:vertical,
QListWidget#queueList QScrollBar::sub-page:vertical {
    background:transparent;
}
QListWidget#queueList QScrollBar:horizontal { height:0; background:transparent; }
"""


# §8.303（用户："进度条点击范围太小，鼠标不容易点击到，扩大一些点击范围"）：
# 看得见的线仍是 4px，但控件本身留 14px 高的命中区（多出的 10px 向上占用内容区），
# 线画在控件**底部** 4px —— 视觉位置不变，鼠标上下多出来的那段也能点中。
_SEEK_VIS_H = 4
_SEEK_HIT_H = 14
# 线离控件底边留 3px：给半径 5 的把手让出下半边（圆心 = 线正中，圆最低点正好在 h）
_SEEK_BOTTOM_PAD = 3


class _SeekLine(QWidget):
    """顶部进度线：播放条与上方内容区的**交界处**，横跨整个窗口宽。

    用户（2026-11-08）："进度条可以仿酷狗 QQ 音乐等主流播放器，为播放控件上方
    与上面区域交界处的整条横线，横跨整个窗口。"

    行为也照主流播放器：
      · 平时 4px 细线，已播部分用强调色填满；
      · 鼠标移上去出现圆形把手（不改变高度，避免整窗重排抖动）；
      · 按下/拖动只**本地预览**（不联网、不 seek），松手才真正跳转 ——
        拖动过程中每帧 seek 会让解码器反复重定位，听起来像卡带。
    """

    seek_requested = Signal(float)          # 0.0 ~ 1.0（松手时发）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(_SEEK_HIT_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self._ratio = 0.0
        self._dur = 0
        self._hover = False
        self._dragging = False
        self._track = QColor("#3a3a3e")
        self._accent = QColor("#4FC3F7")
        # §8.304：命中区加高后多出来的那 10px 原来是透明的 —— 铺背景图时会露出"没上
        # 面板色"的原图，看起来就是列表与进度条之间多了一条细带。这里跟着页面一起铺。
        self._bg = None
        # 线下方那 3px 用**播放条自己的底色**（面板色或封面渐变），这样线看起来正好
        # 压在播放条上沿；否则会露出一条页面色的窄带（用户："进度条上下两侧出现了
        # 一条浅色色带"）。可以是 QColor，也可以是 (start, end) 两个颜色（水平渐变）。
        self._bar = None
        # §8.310（用户）：中间层 —— "已缓冲/已整首缓存"。0.0~1.0；`None` = 不画这一层
        # （在线流刚起播、还读不到缓冲信息时）。本地文件/已缓存的歌由引擎报"无需限制"，
        # 上层直接给 1.0 —— 视觉上就是"整条都算已缓存"，与本地音乐的未播放色一致。
        self._buf = None
        self._buffer_color = QColor("#5a5a60")

    def set_colors(self, track, accent, bg=None, bar=None, buffer=None):
        self._track = QColor(track)
        self._accent = QColor(accent)
        if bg is not None:
            self._bg = QColor(bg)
        if buffer is not None:
            self._buffer_color = QColor(buffer)
        self._bar = bar
        self.update()

    def set_buffered(self, ratio):
        """缓冲进度（0~1 或 None=不画）。与 `set_progress` 分开，二者刷新频率不同。"""
        if ratio is not None:
            ratio = max(0.0, min(1.0, float(ratio)))
        if ratio != self._buf:
            self._buf = ratio
            self.update()

    def set_progress(self, pos_ms, dur_ms):
        self._dur = int(dur_ms or 0)
        if not self._dragging:
            self._ratio = (float(pos_ms) / self._dur) if self._dur > 0 else 0.0
            self._ratio = max(0.0, min(1.0, self._ratio))
            self.update()

    def _ratio_at(self, x):
        return max(0.0, min(1.0, float(x) / max(1, self.width())))

    # ---------------------------------------------------------------- 绘制
    def paintEvent(self, _e):
        p = QPainter(self)
        w, h = self.width(), self.height()
        # §8.304（用户）：铺背景图时 `_bg` / `_bar` 都是半透明色。控件自己有一层
        # 离屏缓冲，若先把整块铺上 `_bg`（0.40）再叠 `_bar`（0.48），两层的 alpha
        # 会叠成 0.69 —— 比上面的页面和下面的播放条都深，于是进度线下面多出一条
        # **暗线**。所以 `_bg` 只铺到留白上沿，留白由 `_bar` 单独铺一层。
        pad_h = _SEEK_BOTTOM_PAD if self._bar is not None else 0
        if self._bg is not None:
            p.fillRect(0, 0, w, h - pad_h, self._bg)
        # §8.304（用户）：把手要**正好压在线中央**，不能浮在上方、也不能被裁。
        # 线离控件底边留 `_SEEK_BOTTOM_PAD` px，圆心取线的正中 —— 半径 5 时
        # 圆的最低点是 h-3-（5-2)=h，正好落在控件内。
        top = max(0, h - _SEEK_VIS_H - _SEEK_BOTTOM_PAD)
        if self._bar is not None and _SEEK_BOTTOM_PAD > 0:
            pad = h - _SEEK_BOTTOM_PAD
            if isinstance(self._bar, (tuple, list)):
                g = QLinearGradient(0, 0, w, 0)
                g.setColorAt(0.0, self._bar[0])
                g.setColorAt(1.0, self._bar[1])
                p.fillRect(0, pad, w, _SEEK_BOTTOM_PAD, QBrush(g))
            else:
                p.fillRect(0, pad, w, _SEEK_BOTTOM_PAD, self._bar)
        p.fillRect(0, top, w, _SEEK_VIS_H, self._track)
        # §8.310：三层叠画 —— 底槽（未缓冲）→ 缓冲层 → 已播（强调色）。
        # 缓冲层永远 ≥ 已播（已播的那段必然已缓冲），所以顺序画不会被盖住。
        if self._buf is not None and self._buf > 0:
            bw = int(w * self._buf)
            if bw > 0:
                p.fillRect(0, top, bw, _SEEK_VIS_H, self._buffer_color)
        fw = int(w * self._ratio)
        if fw > 0:
            p.fillRect(0, top, fw, _SEEK_VIS_H, self._accent)
        if self._hover or self._dragging:
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(Qt.NoPen)
            p.setBrush(self._accent)
            p.drawEllipse(QPointF(min(fw, w - 1), top + _SEEK_VIS_H / 2.0), 5, 5)

    # ---------------------------------------------------------------- 鼠标
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self._dur <= 0:
            return
        self._dragging = True
        self._ratio = self._ratio_at(e.position().x())
        self.update()

    def mouseMoveEvent(self, e):
        self._hover = True
        x = e.position().x()
        if self._dragging:
            self._ratio = self._ratio_at(x)
            self.update()
        if self._dur > 0:
            QToolTip.showText(
                e.globalPosition().toPoint(),
                format_ms(self._ratio_at(x) * self._dur), self)

    def mouseReleaseEvent(self, e):
        if not self._dragging:
            return
        self._dragging = False
        r = self._ratio_at(e.position().x())
        self._ratio = r
        self.update()
        self.seek_requested.emit(r)

    def leaveEvent(self, _e):
        self._hover = False
        self.update()


class _VolumeBar(QWidget):
    """§8.276：音量浮层的竖条 —— 无滑块、加粗、强调色填充。

    原来的 `SmartSlider(Qt.Vertical)` 带系统滑块（一个方块把手），用户要求
    "去除那个滑块，音量条加粗 50%，使用强调色填充表示"。这里自绘一根圆角条：
    底槽用主题 surface2，已选部分从底部向上用 accent 填满，鼠标按下/拖动直接改值。
    """

    valueChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._min = 0
        self._max = 100
        self._value = 100
        self._track = QColor("#3a3a3e")
        self._accent = QColor("#4FC3F7")
        self._dragging = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)

    def setRange(self, lo, hi):
        self._min, self._max = int(lo), int(hi)
        self.setValue(self._value)

    def value(self):
        return int(self._value)

    def setValue(self, v):
        try:
            v = int(round(float(v)))
        except Exception:  # noqa: BLE001
            return
        v = max(self._min, min(self._max, v))
        if v == self._value:
            return
        self._value = v
        self.update()
        self.valueChanged.emit(v)

    def orientation(self):
        # 兼容旧探针/旧代码（原来这是 QSlider 的接口）
        return Qt.Vertical

    def set_colors(self, track, accent):
        self._track = QColor(track)
        self._accent = QColor(accent)
        self.update()

    def _value_at(self, y):
        h = max(1, self.height())
        r = 1.0 - max(0.0, min(1.0, float(y) / h))
        return self._min + round((self._max - self._min) * r)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 2026-11-18（用户）：轨道由 10px 缩到 6px，浮层整体更紧凑
        bw = 6.0
        x = (self.width() - bw) / 2.0
        r = bw / 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(self._track)
        p.drawRoundedRect(QRectF(x, 0, bw, self.height()), r, r)
        span = max(0, self._max - self._min)
        frac = ((self._value - self._min) / span) if span else 0.0
        fh = self.height() * max(0.0, min(1.0, frac))
        if fh > 0:
            p.setBrush(self._accent)
            p.drawRoundedRect(QRectF(x, self.height() - fh, bw, fh), r, r)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._dragging = True
            self.setValue(self._value_at(e.position().y()))
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self._dragging = True
            self.setValue(self._value_at(e.position().y()))
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self.setValue(self._value_at(e.position().y()))
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def step(self):
        """一格滚轮的步进（量程的 8%）。"""
        return max(1, round((self._max - self._min) * 0.08))

    def wheelEvent(self, e):
        delta = e.angleDelta().y()
        if not delta:
            super().wheelEvent(e)
            return
        self.setValue(self._value + (self.step() if delta > 0 else -self.step()))
        e.accept()


class _MarqueeTitleLabel(QLabel):
    """播放条曲名：文字超出可视宽度时循环左移，否则静态显示（与紧凑模式同款）。

    §2026-11-12（用户）："主界面左下角歌名显示文本（封面右侧），当歌名过长时滚动显示，
    紧凑模式歌名显示有此逻辑。" —— 直接继承 QLabel 是为了继续吃 `QLabel#barTitle`
    的 QSS（字号/加粗/主题色）；只有"确实超宽"时才接管绘制，短歌名仍走原生绘制。
    """

    _TICK_MS = 30          # 与紧凑模式 `_MarqueeLabel` 同节拍
    _GAP_PX = 40           # 循环时两段文字之间的间隔

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._offset = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._on_tick)

    # ---------------------------------------------------------------- 文本
    def setText(self, text):
        text = str(text or "")
        if text == super().text():
            # 播放条 5Hz 刷新会反复 setText 同一曲名：内容没变就别把偏移归零
            return
        self._offset = 0.0
        super().setText(text)
        self._sync_timer()
        self.update()

    def _needs_scroll(self):
        t = self.text()
        return bool(t) and self.fontMetrics().horizontalAdvance(t) > self.width()

    def _sync_timer(self):
        if self.isVisible() and self._needs_scroll():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._offset = 0.0

    # ---------------------------------------------------------------- 事件
    def showEvent(self, e):
        super().showEvent(e)
        self._sync_timer()

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._sync_timer()
        self.update()

    def _on_tick(self):
        if not self._needs_scroll():
            self._timer.stop()
            self._offset = 0.0
            self.update()
            return
        self._offset += 1.0
        if self._offset >= self.fontMetrics().horizontalAdvance(self.text()) + self._GAP_PX:
            self._offset = 0.0
        self.update()

    # ---------------------------------------------------------------- 绘制
    def paintEvent(self, e):
        if not self._needs_scroll():
            super().paintEvent(e)
            return
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self.palette().color(self.foregroundRole()))
        p.setClipRect(self.rect())
        fm = self.fontMetrics()
        y = (self.height() - fm.height()) // 2 + fm.ascent()
        tw = fm.horizontalAdvance(self.text())
        x = -self._offset
        while x < self.width():
            p.drawText(int(x), y, self.text())
            x += tw + self._GAP_PX


class _CoverLoading(QWidget):
    """播放条封面上的"在线等待"指示：半透明遮罩 + 旋转加载环。

    2026-11-30（用户）：在线切歌时音源地址/起播校验未完成，播放会短暂停止，
    原来主界面没有任何反馈。这里盖在左下角 84×84 封面上自绘 spinner ——
    不用任何图片素材（付费图标不抓取），颜色跟随主题强调色，且不占鼠标事件
    （点击封面进入播放模式的交互不受影响）。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._angle = 0
        self._accent = QColor("#5aa9e6")
        self._on = False
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def set_accent(self, color):
        try:
            self._accent = QColor(color)
        except Exception:  # noqa: BLE001
            return
        if self._on:
            self.update()

    def set_loading(self, on):
        on = bool(on)
        if on == self._on:
            return
        self._on = on
        if on:
            self._angle = 0
            self.show()
            self.raise_()
            self._timer.start()
        else:
            self._timer.stop()
            self.hide()
        self.update()

    def is_loading(self) -> bool:
        return self._on

    def _tick(self):
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, _e):
        if not self._on:
            return
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 圆角暗底：与静态封面拉开层次，明确"正在加载"
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h), 8, 8)
        p.fillPath(path, QColor(0, 0, 0, 96))
        inset = 22
        rect = QRectF(inset, inset, w - inset * 2, h - inset * 2)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 56), 3.0))
        p.drawEllipse(rect)
        pen = QPen(self._accent, 3.0)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(rect, int((90 - self._angle) * 16), -100 * 16)
        p.end()


class MainShell(FramelessWindow):
    """2.0 的唯一顶层窗口。"""

    # 与 PanelShell 同名同义：面板显隐、主题变化、关闭。
    panel_visibility_changed = Signal(object, bool)
    theme_changed = Signal(bool)
    closed = Signal(object)
    # 用户 2026-11-11 第 2 条：从系统拖文件到主窗 → 交给应用层入当前列表并播放
    files_dropped = Signal(list)
    # 2026-11-16（用户）：「随便听听」后台挑完歌 → 回主线程整单播放
    radio_ready = Signal(object)
    # 2026-11-17（用户）：分类亲和分后台扫完 → 按口味权重重排分类网格
    radio_categories_ready = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.Window, True)
        self.setAcceptDrops(True)
        self.setWindowTitle(config.APP_TITLE)
        # 2026-11-10（用户："默认配置打开染色不完全"）：初值直接取配置的明暗，
        # 而不是写死 False。`attach()` 结尾会按它先套一次 QSS、图标也按它选
        # 黑白素材 —— 写死 False 的话第一帧永远是浅色，只能等后面 `_set_dark()`
        # 纠正；那一次广播漏掉哪块，那块就停在"没染色"的白底上。
        self.dark_mode = bool(config.av_load_config().get(
            "dark_mode", config.DARK_MODE_DEFAULT))
        self._panels = []                 # [播放器窗(隐藏), 本地列表, 在线音乐]
        self._player_win = None
        self._playlist = None
        self._engine = None
        # §8.310：缓冲层比例（None=不画）与"可 seek 上限"毫秒（None=不限制）
        self._buf_ratio = None
        self._buf_limit = None
        self._list_win = None
        self._online_win = None
        self._local_page = None
        # §2026-11-10：主页（推荐流）。放在 stack 末尾，不打乱 0=在线 / 1=本地。
        self._home = None
        self._home_index = -1
        self._radio_page = None
        self._radio_index = -1
        # 2026-11-10（用户）：整窗背景图（标题栏/侧栏/内容区/播放条共用）。
        # 真正创建在 `attach()` 里（要等主题运行时状态初始化完）。
        self._wallpaper = None
        self._dl_svc = None
        self._nav_btn = {}                # 页键 → 按钮
        self._nav_key = "search"          # 当前真正停留的页（radio 动作项要还原它）
        self._radio_loading = False
        self._affinity_loading = False
        self._bar_key = None
        self._bar_actions_key = None
        self._last_panel = None
        # 抽屉开合用**自己的布尔**记，不查 `isVisible()`：父窗还没 show 时
        # 子控件的 `isVisible()` 恒为 False，会把"已展开"误判成"收起"。
        self._queue_open = False
        # 右键菜单打开期间不响应"点外面就收起"（否则点「移除」「清空列表」会把抽屉关掉）
        self._queue_menu_open = False
        # 音量浮层的锚点（播放条 / 播放模式各有一枚音量键）
        self._vol_anchor = None
        # §8.277：切歌时"先壳后面板"——隐藏面板先记脏，等真正切页时再刷
        self._panels_dirty = set()
        self._panels_timer = QTimer(self)
        self._panels_timer.setSingleShot(True)
        self._panels_timer.setInterval(40)
        self._panels_timer.timeout.connect(lambda: self.apply_panels_theme(visible_only=True))
        self._tint_fade = None
        self._nav_anim = None
        self._nav_overlay = None
        # 歌曲播放模式（点封面进入）；收起按钮只在播放模式显示
        self._now_active = False
        # 2026-11-23（用户）：播放模式全屏（标题栏右上角「全屏/返回」按钮）
        self._now_fullscreen = False
        # 进全屏前的"正常尺寸/位置"快照；退出全屏时按它还原（低分辨率/高 DPI 必需）
        self._pre_fs_geom = None
        # M5：三档界面。`modes` 在 `attach()` 里创建（那时才知道 player_win）；
        # `_mini` 常驻根布局、只在迷你模式显示。
        self.modes = None
        self._mini = None
        self._mode = "full"
        self._cover_img = None
        self._cover_pm = None
        # 2026-11-30：系统媒体控件（SMTC）；窗口首次显示后初始化，失败保持 None。
        self._smtc = None
        self._smtc_ready = False
        self._smtc_cover_key = None
        self._smtc_cover_bytes = None
        # 2026-11-30：最小化到托盘（图标只在最小化期间显示）
        self._tray = None
        self._tray_menu = None
        self._tray_hinted = False
        self._tray_tip_cache = None
        # 2026-12-01（用户）：hide() 进托盘后窗口不再是 WindowMinimized 状态，
        # 单独记一个标志供任务栏歌词的"最小化时显示"判定使用。
        self._hidden_to_tray = False
        # §8.267：根框（背景 + 1px 边框）自绘用色，`_apply_theme` 里更新
        self._root_bg = "#202022"
        self._root_border = "#3a3a40"
        # `main.py` 会在装配后赋值为 `self.quit`
        self.on_close_requested = None
        # 2026-11-13（用户）：EQ 启用后播放条上的「EQ」也要变亮（与「词」两态同款）。
        self._eq_on = False
        self._eq_available = True

        self._build_shell()
        self.setup_frameless(drag_widgets=[self._title_strip])
        # 2026-11-10（用户）：主窗固定尺寸，禁止用户缩放/最大化
        # （三档界面的程序内 setGeometry 不受影响，见 `set_frameless_fixed`）。
        # 2026-11-21（用户）：1080P + 高 DPI 下按屏幕可用区域自适应，不再硬写 1100×770。
        self.set_frameless_fixed(True)
        self.setFixedSize(*self._adaptive_full_size())
        # 浮层（当前列表 / 音量）靠应用级事件过滤实现"点外面就收起"
        _app = QApplication.instance()
        if _app is not None:
            _app.installEventFilter(self)

        self._tick = QTimer(self)
        self._tick.setInterval(_TICK_MS)
        self._tick.timeout.connect(self._refresh_bar)
        self._tick.start()

        # 2026-11-23（用户反馈"整个窗口偶尔卡一下"）：主线程停顿探针。
        # 200ms 心跳；超过阈值说明 UI 线程被某段同步工作阻塞，写进日志便于定位。
        self._stall_last = time.perf_counter()
        self._stall_timer = QTimer(self)
        self._stall_timer.setInterval(200)
        self._stall_timer.timeout.connect(self._watch_stall)
        self._stall_timer.start()

    # ---------------------------------------------------------------- 外壳
    def _build_shell(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._root = QFrame()
        self._root.setObjectName("mainShellRoot")
        outer.addWidget(self._root)
        root = QVBoxLayout(self._root)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._title_strip = self._build_title_strip()
        root.addWidget(self._title_strip)

        # M5：body 包进独立 QWidget —— 三档切换要能整体隐藏侧栏 + 内容区。
        # 之前直接把 QHBoxLayout 塞进 root，布局对象没有 setVisible()，没法整块收起。
        self._body = QWidget()
        body = QHBoxLayout(self._body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self._sidebar = self._build_sidebar()
        body.addWidget(self._sidebar)
        body.addWidget(self._build_content(), 1)

        # 普通视图 = 侧栏/内容区 + 顶部进度线 + 播放条；播放模式整块替换它，
        # 标题栏（含右上角收起按钮）始终保留。
        self._normal_view = QWidget()
        nv = QVBoxLayout(self._normal_view)
        nv.setContentsMargins(0, 0, 0, 0)
        nv.setSpacing(0)
        nv.addWidget(self._body, 1)

        # 进度线：播放条与内容区的**交界处**，横跨整个窗口（含侧栏）。
        # 放在布局里而不是画在播放条上，宽度才能天然等于整窗宽。
        self._seek_line = _SeekLine()
        self._seek_line.seek_requested.connect(self._on_seek_ratio)
        nv.addWidget(self._seek_line)

        self._bar = self._build_player_bar()
        nv.addWidget(self._bar)
        root.addWidget(self._normal_view, 1)

        # 歌曲播放模式（点左下角封面进入）
        self._now_page = NowPlayingPage()
        self._now_page.hide()
        # 2026-11-23（用户）：全屏时播放页按尺寸放大封面/字号 → 主壳重刷播放页 QSS
        self._now_page.view_scale_changed.connect(self._on_now_view_scale)
        self._now_page.transport_requested.connect(self._on_now_transport)
        self._now_page.seek_requested.connect(self._on_seek_ratio)
        self._now_page.eq_requested.connect(self._show_eq)
        self._now_page.desktop_lyric_toggled.connect(self._toggle_desktop_lyric)
        self._now_page.queue_toggled.connect(self._toggle_queue)
        # 2026-11-18（用户）：播放页右下的收藏 / 下载与主播放条走同一套逻辑
        self._now_page.favorite_requested.connect(self._on_bar_favorite)
        self._now_page.download_requested.connect(self._on_bar_download)
        # 播放页「词」右键锁定桌面歌词
        self._now_page.lyric_lock_requested.connect(self._toggle_desktop_lyric_lock)
        # 播放模式右下的音量键也走同一条"悬停弹层"链路
        self._now_page.btn_volume.installEventFilter(self)
        root.addWidget(self._now_page, 1)

        # M5：迷你条常驻根布局、默认隐藏；`player_win` 在 Compact 时才动态加入。
        # 迷你条的音量/静音/菜单等信号统一由 `ModeController._wire_mini` 接线，
        # 这里不再重复连接（否则一次拖动会下发两遍音量）。
        self._mini = MiniBar(self)
        self._mini.hide()
        root.addWidget(self._mini)

    # ---------------------------------------------------------------- 系统拖放
    @staticmethod
    def _dropped_audio_paths(mime):
        """拖拽数据里的本地音频文件（扩展名按 `config.AUDIO_EXTENSIONS`）。"""
        if mime is None or not mime.hasUrls():
            return []
        exts = {str(e).lower() for e in config.AUDIO_EXTENSIONS}
        out = []
        for u in mime.urls():
            if not u.isLocalFile():
                continue
            p = u.toLocalFile()
            if p and os.path.splitext(p)[1].lower() in exts:
                out.append(p)
        return out

    def dragEnterEvent(self, e):          # noqa: N802（Qt 命名）
        if self._dropped_audio_paths(e.mimeData()):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):           # noqa: N802（Qt 命名）
        if self._dropped_audio_paths(e.mimeData()):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):               # noqa: N802（Qt 命名）
        paths = self._dropped_audio_paths(e.mimeData())
        if paths:
            e.acceptProposedAction()
            self.files_dropped.emit(paths)
        else:
            e.ignore()

    def _build_title_strip(self):
        w = QWidget()
        w.setObjectName("uiTitleStrip")
        w.setFixedHeight(34)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 0, 4, 0)
        lay.setSpacing(8)
        # 左上角程序图标 = 主菜单入口（旧主窗把这个入口放在自己的标题栏里，
        # 2.0 里它被隐藏了；不搬过来，"设置 / 音乐剪辑 / 桌面歌词 / EQ / 主题"
        # 就全都点不到了）。菜单仍由旧主窗的 `_build_main_menu()` 生成 —— 那些
        # 动作的信号早已接到 `main.py`，这里只负责弹出来。
        self.btn_app_menu = QToolButton()
        self.btn_app_menu.setObjectName("uiWinBtn")
        self.btn_app_menu.setFixedSize(24, 24)
        self.btn_app_menu.setIconSize(QSize(20, 20))
        self.btn_app_menu.setCursor(Qt.PointingHandCursor)
        self.btn_app_menu.setToolTip("主菜单")
        self.btn_app_menu.clicked.connect(self._show_app_menu)
        _p = app_icon_path()
        if _p:
            self.btn_app_menu.setIcon(QIcon(_p))
        lay.addWidget(self.btn_app_menu)
        # 2026-11-10（用户）：标题栏只显示产品名，版本号只留在「设置-关于」。
        self._title_label = QLabel(config.APP_NAME)
        self._title_label.setObjectName("uiTitleLabel")
        lay.addWidget(self._title_label)
        lay.addStretch(1)
        # M5：三档界面入口（点击弹 完整 / 紧凑 / 迷你）
        self.btn_mode = QToolButton()
        self.btn_mode.setObjectName("uiWinBtn")
        self.btn_mode.setFixedSize(28, 26)
        self.btn_mode.setIconSize(QSize(13, 13))
        self.btn_mode.setCursor(Qt.PointingHandCursor)
        self.btn_mode.setToolTip("进入迷你模式")
        self.btn_mode.setIcon(QIcon(main_icon_path("window_restore", False)))
        # ⚠ `QToolButton.clicked` 会附带 checked(bool)；直接接方法会把 False 当成
        # `animate` 参数传进去 → 点按钮退出永远没动画。这里用 lambda 丢弃该参数。
        self.btn_collapse = self._win_btn("chevron_down", "收起播放模式",
                                         lambda: self.exit_now_playing())
        self.btn_collapse.setIcon(QIcon(main_icon_path("chevron_down", self.dark_mode)))
        self.btn_collapse.hide()
        # 2026-11-23（用户）：收起按钮右侧增加「全屏 / 返回」悬浮按钮
        self.btn_fs = self._win_btn("arrows_out", "全屏播放",
                                    lambda: self.toggle_now_fullscreen())
        self.btn_fs.setIcon(QIcon(main_icon_path("arrows_out", self.dark_mode)))
        self.btn_fs.hide()
        # 2026-11-14（用户）：播放模式里「模式切换」放到下箭头（收起播放模式）右侧；
        # 普通模式没有下箭头，它照旧紧挨最小化按钮。
        lay.addWidget(self.btn_collapse)
        lay.addWidget(self.btn_fs)
        lay.addWidget(self.btn_mode)
        self.btn_min = self._win_btn("minimize", "最小化到托盘", self._minimize_to_tray)
        # 2026-11-10（用户）：去掉最大化按钮（窗口固定 1100×770）
        self.btn_close = self._win_btn("x", "关闭", self._on_close_clicked)
        for b in (self.btn_min, self.btn_close):
            lay.addWidget(b)
        return w

    def _win_btn(self, name, tip, slot):
        b = QToolButton()
        b.setObjectName("uiWinBtn")
        b.setFixedSize(28, 26)
        b.setIconSize(QSize(13, 13))
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.clicked.connect(slot)
        b.setProperty("wcName", name)
        return b

    def _build_sidebar(self):
        w = QWidget()
        w.setObjectName("uiSidebar")
        w.setFixedWidth(config.UI_SIDEBAR_W)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 10, 0, 10)
        lay.setSpacing(2)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for i, (key, text) in enumerate(_NAV):
            b = QPushButton(text)
            b.setObjectName("navBtn")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedHeight(40)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _c=False, idx=i: self._on_nav(idx))
            self._nav_group.addButton(b, i)
            lay.addWidget(b)
            self._nav_btn[key] = b
        lay.addStretch(1)
        # 2026-11-10（用户）：左栏下方版本号文本删除（版本号只留在「设置-关于」）。
        self._nav_btn["search"].setChecked(True)
        self.radio_ready.connect(self._on_radio_ready)
        self.radio_categories_ready.connect(self._on_radio_categories)
        return w

    def _build_content(self):
        host = QWidget()
        self._content_host = host
        lay = QHBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._stack = QStackedWidget()
        lay.addWidget(self._stack, 1)
        # M5.5（用户第 2 条）：当前列表是**浮层**，不参与布局 —— 展开时不压缩内容区。
        self._queue_drawer = self._build_queue_drawer(host)
        self._queue_drawer.hide()
        return host

    def _build_queue_drawer(self, parent=None):
        f = QFrame(parent)
        f.setObjectName("queueDrawer")
        f.setFixedWidth(_QUEUE_W)
        lay = QVBoxLayout(f)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(6)
        t = QLabel("当前列表")
        t.setObjectName("queueTitle")
        head.addWidget(t)
        # 用户 2026-11-11 第 4 条：标题右侧依次是 添加 / 移除选中 / 清空
        for _attr, _icon, _tip, _slot in (
                ("_queue_btn_add", "plus", "添加音乐到当前列表", self._queue_add_music),
                ("_queue_btn_remove", "minus", "移除当前列表里选中的一项",
                 self._queue_remove_current),
                ("_queue_btn_clear", "trash", "清空当前列表", self._queue_clear)):
            _b = QToolButton()
            _b.setObjectName("barBtn")
            _b.setFixedSize(24, 24)
            _b.setIconSize(QSize(12, 12))
            _b.setCursor(Qt.PointingHandCursor)
            _b.setToolTip(_tip)
            _b.setIcon(QIcon(main_icon_path(_icon, self.dark_mode)))
            _b.clicked.connect(_slot)
            setattr(self, _attr, _b)
            head.addWidget(_b)
        head.addStretch(1)
        b = QToolButton()
        b.setObjectName("barBtn")
        b.setFixedSize(24, 24)
        b.setIconSize(QSize(12, 12))
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip("收起")
        b.clicked.connect(lambda: self._toggle_queue(False))
        self._queue_close = b
        head.addWidget(b)
        lay.addLayout(head)
        self._queue_hint = QLabel("双击一项播放")
        self._queue_hint.setObjectName("queueHint")
        lay.addWidget(self._queue_hint)
        self._queue_list = QListWidget()
        self._queue_list.setObjectName("queueList")
        # 2026-11-20（用户）：文件已被移除的本地行 → 置灰 + 暗红删除线
        self._queue_list.setItemDelegate(_QueueItemDelegate(self._queue_list))
        # 横向滚动条不要；纵向用 QSS 里的 6px 超窄款
        self._queue_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._queue_list.itemDoubleClicked.connect(self._on_queue_play)
        # §2026-11-09（用户第 2/3 条）：当前列表右键菜单 + 拖拽调整顺序
        self._queue_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self._queue_list.customContextMenuRequested.connect(self._on_queue_menu)
        self._queue_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self._queue_list.setDragDropMode(QAbstractItemView.InternalMove)
        self._queue_list.setDefaultDropAction(Qt.MoveAction)
        self._queue_list.setDropIndicatorShown(True)
        self._queue_list.model().rowsMoved.connect(self._on_queue_rows_moved)
        lay.addWidget(self._queue_list, 1)
        return f

    def _position_queue_drawer(self):
        host = getattr(self, "_content_host", None)
        drawer = getattr(self, "_queue_drawer", None)
        if drawer is None:
            return
        if getattr(self, "_now_active", False):
            # 播放模式：抽屉挂在主壳上，按**播放页自己的进度条**定位 ——
            # 右边缘贴主窗右边，下边缘停在进度条上沿。
            #
            # 不能再用 `_content_host` 的几何（2026-11-23 用户报"全屏后跑到中间"）：
            # 播放模式下内容区已被隐藏，布局不再更新它，全屏后它仍停留在窗口化时的
            # 旧尺寸 → 抽屉的"右边"就落到了屏幕中间。播放页是铺满标题栏以下的，
            # 它的 `_seek_y()` 才是真正的进度条上沿。
            if drawer.parent() is not self:
                drawer.setParent(self)
            top = 0
            try:
                top = int(self._title_strip.height())
            except Exception:  # noqa: BLE001
                top = 0
            bottom = int(self.height())
            page = getattr(self, "_now_page", None)
            if page is not None:
                try:
                    if page.layout() is not None:
                        page.layout().activate()   # 隐藏期间攒的布局先落地
                    if page.isVisible() and page.height() > 100:
                        bottom = int(page.y()) + int(page._seek_y())
                    else:
                        # 页面尚未完成首次布局（刚进播放模式、抽屉还没显示）：
                        # 按播放页同样的规则手算进度条上沿，口径见 `_seek_y`。
                        bottom = (int(self.height()) - 14 - 64 - 12
                                  - int(page.seek.height()))
                except Exception:  # noqa: BLE001
                    bottom = int(self.height())
            drawer.setGeometry(max(0, self.width() - _QUEUE_W), top,
                               _QUEUE_W, max(0, bottom - top))
        elif host is not None:
            # 普通视图：右边贴主窗右边，下边正好是进度线（内容区底边）
            if drawer.parent() is not host:
                drawer.setParent(host)
            drawer.setGeometry(max(0, host.width() - _QUEUE_W), 0,
                               _QUEUE_W, host.height())
        else:
            return
        drawer.raise_()

    def paintEvent(self, _e):
        """§8.267：根框的底色与 1px 边框改在这里画。

        原来这条规则挂在整窗 QSS（`QFrame#mainShellRoot`）上，而
        `QWidget.setStyleSheet()` 会把**整棵子树**重新抛光 —— 包括嵌在 `_stack`
        里的在线音乐面板（836 个子控件）。根框只是一块矩形 + 一条边，自绘的代价
        可以忽略，却省掉了每次换色的全窗遍历。
        """
        p = QPainter(self)
        if not getattr(self, "_now_active", False) and self._wallpaper is not None:
            # 2026-11-10（用户）：整窗背景图（标题栏/侧栏/内容区/播放条都盖到）
            try:
                self._wallpaper.paint(p, self.rect(), self.dark_mode)
            except Exception:  # noqa: BLE001
                p.fillRect(self.rect(), QColor(getattr(self, "_root_bg", "#202022")))
        else:
            p.fillRect(self.rect(), QColor(getattr(self, "_root_bg", "#202022")))
        # 2026-11-10（用户）：播放模式下整窗背景要一直铺到顶部，标题栏也用它。
        # 背景由播放页统一提供（与它自己画的是同一份缓存），这里只负责画标题栏那一条。
        if getattr(self, "_now_active", False):
            page = getattr(self, "_now_page", None)
            if page is not None and page.isVisible():
                try:
                    page.paint_window_background(p, 0)
                except Exception:  # noqa: BLE001
                    pass
        p.setPen(QColor(getattr(self, "_root_border", "#3a3a40")))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def _layout_bar_info(self):
        """§8.273：把播放条的信息块（歌名/歌手/歌词）摆在封面右侧 18px、下移由
        内部 top margin 6px 负责（原来与封面间距 58px，用户要求左移 40px）。"""
        left = getattr(self, "_bar_left", None)
        w = getattr(self, "_bar_info", None)
        if left is None or w is None:
            return
        cover = self._bar_cover
        x = cover.x() + cover.width() + 18
        x = max(0, x)
        w.setGeometry(x, 0, max(80, left.width() - x), left.height())
        w.raise_()

    def _layout_bar_transport(self):
        """播放 / 上一首 / 下一首整组按**整窗宽度**居中（不受左右内容宽度影响）。"""
        c = getattr(self, "_bar_center", None)
        bar = getattr(self, "_bar", None)
        if c is None or bar is None:
            return
        c.move(max(0, (bar.width() - c.width()) // 2),
               max(0, (bar.height() - c.height()) // 2))
        c.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # 尺寸变了，快照动画的几何已过期，直接收尾，避免残影
        if getattr(self, "_nav_anim", None) is not None:
            self._finish_nav_anim()
        self._position_queue_drawer()
        self._position_vol_popup()
        self._layout_bar_info()
        self._layout_bar_transport()
        if self._tint_fade is not None and self._tint_fade.isVisible():
            self._tint_fade.setGeometry(self.rect())

    def _build_player_bar(self):
        bar = QFrame()
        bar.setObjectName("playerBar")
        bar.setFixedHeight(config.UI_PLAYER_BAR_H)
        # 2026-11-18（用户）：三枚传输按钮按整窗居中 —— 条宽变化时重摆一次
        bar.installEventFilter(self)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(14)

        # ---- 左：封面 + 曲名（曲名小两号、顶部对齐） ----
        left = QWidget()
        left_lay = QHBoxLayout(left)
        # 保持封面原来的水平位置（左内边距 28px）；信息块用绝对几何摆在它右侧 18px
        left_lay.setContentsMargins(28, 0, 0, 0)
        left_lay.setSpacing(14)
        self._bar_cover = QLabel()
        self._bar_cover.setObjectName("barCover")
        self._bar_cover.setFixedSize(84, 84)
        self._bar_cover.setAlignment(Qt.AlignCenter)
        self._bar_cover.setCursor(Qt.PointingHandCursor)
        self._bar_cover.setToolTip("点击进入歌曲播放模式")
        self._bar_cover.installEventFilter(self)
        # 2026-11-30（用户）：在线等待音源/起播校验时，封面上叠一圈自绘加载指示
        self._cover_loading = _CoverLoading(self._bar_cover)
        self._cover_loading.setGeometry(0, 0, 84, 84)
        left_lay.addWidget(self._bar_cover, 0, Qt.AlignVCenter)
        # §8.273（用户）：歌名/歌手/歌词整体**下移 6px、左移 40px**。
        # 布局的负 margin 会被 Qt 夹掉，所以把信息块做成 left 的**绝对定位子控件**
        # （几何由 `_layout_bar_info()` 在 resize 时算：封面右侧 18px，原来 58px）。
        self._bar_left = left
        info_w = QWidget(left)
        info_w.setObjectName("barInfo")
        self._bar_info = info_w
        info = QVBoxLayout(info_w)
        info.setContentsMargins(0, 6, 0, 0)
        info.setSpacing(2)
        # §2026-11-12（用户）：歌名过长时滚动显示（与紧凑模式同款）
        self._bar_title = _MarqueeTitleLabel("—")
        self._bar_title.setObjectName("barTitle")
        self._bar_title.setMinimumWidth(120)
        self._bar_title.setMaximumWidth(220)
        self._bar_artist = QLabel("")
        self._bar_artist.setObjectName("barArtist")
        self._bar_artist.setMaximumWidth(220)
        # 用户 M5.10：曲名下方补一行歌词（无边框/无背景，长句自动换行，最多两行）
        self._bar_lyric = QLabel("")
        self._bar_lyric.setObjectName("barLyric")
        self._bar_lyric.setWordWrap(True)
        self._bar_lyric.setMaximumWidth(220)
        self._bar_lyric.setMaximumHeight(34)
        self._bar_lyric.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        info.addWidget(self._bar_title, 0, Qt.AlignTop)
        info.addWidget(self._bar_artist, 0, Qt.AlignTop)
        info.addWidget(self._bar_lyric, 0, Qt.AlignTop)
        info.addStretch(1)             # 曲名贴顶，不再垂直居中
        left_lay.addStretch(1)         # info 是绝对定位的，这里占位避免封面被拉伸
        left.installEventFilter(self)
        lay.addWidget(left, 1)

        # ---- 中：上一首 / 播放暂停 / 下一首（2026-11-18：按整窗宽度绝对居中） ----
        center = QWidget(bar)
        center_lay = QHBoxLayout(center)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(10)
        self.btn_prev = self._bar_btn("skip_back", "上一首", 34)
        self.btn_play = self._bar_btn("play", "播放 / 暂停", 48, play=True)
        self.btn_next = self._bar_btn("skip_forward", "下一首", 34)
        for b in (self.btn_prev, self.btn_play, self.btn_next):
            center_lay.addWidget(b)
        center.adjustSize()
        self._bar_center = center
        # 布局里只留同宽占位；按钮组由 `_layout_bar_transport()` 绝对摆到整窗中心
        lay.addSpacing(center.sizeHint().width())

        # ---- 右：时间 / 词 / EQ / 当前列表 / 循环 / 音量 ----
        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(6)
        top = QHBoxLayout()
        # 2026-11-18（用户）：7 个动作按钮统一 32×32、图标 19、间距 4，观感才齐
        top.setSpacing(4)
        top.addStretch(1)
        # 用户第 3 条：当前/总时长放到「词」按钮左侧
        self._bar_time = QLabel("00:00 / 00:00")
        self._bar_time.setObjectName("barTime")
        self._bar_time.setToolTip("进度拖动请直接拖顶部那条线")
        self._bar_time.setFixedWidth(92)
        self._bar_time.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(self._bar_time)
        top.addSpacing(6)
        # 用户 2026-11-18：在循环模式左边加「收藏 / 下载」
        # 顺序：收藏 / 下载 / 循环 / 音量 / EQ / 词 / 当前列表
        self.btn_fav = self._bar_btn("heart_plus", "添加收藏", 32)
        self.btn_fav.setIcon(QIcon(main_icon_path("heart_plus", self.dark_mode)))
        self.btn_fav.clicked.connect(self._on_bar_favorite)
        top.addWidget(self.btn_fav)
        self.btn_dl = self._bar_btn("download", "下载当前歌曲", 32)
        self.btn_dl.setIcon(QIcon(main_icon_path("download", self.dark_mode)))
        self.btn_dl.clicked.connect(self._on_bar_download)
        self.btn_dl.setEnabled(False)
        top.addWidget(self.btn_dl)
        # 用户 M5.8：时长往右依次 = 循环 / 音量 / EQ / 词 / 当前列表
        self.btn_loop = self._bar_btn("repeat", "列表循环", 32)
        top.addWidget(self.btn_loop)
        # 音量：只显示图标；悬停弹出滑块，点击切静音
        self.btn_volume = self._bar_btn("volume_1", "静音 / 取消静音（悬停调音量）", 32)
        self.btn_volume.setObjectName("barBtn")
        self.btn_volume.clicked.connect(self._on_mute)
        self.btn_mute = self.btn_volume          # 兼容旧名（探针/旧代码）
        self.btn_volume.installEventFilter(self)
        top.addWidget(self.btn_volume)
        self.btn_eq = self._bar_text_btn("EQ", "均衡器")
        self.btn_eq.clicked.connect(self._show_eq)
        top.addWidget(self.btn_eq)
        self.btn_lyric = self._bar_text_btn(
            "词", "打开/关闭桌面歌词（右键锁定/解锁歌词）", checkable=True)
        self.btn_lyric.clicked.connect(self._toggle_desktop_lyric)
        # 2026-11-18（用户）：右键「词」= 锁定 / 解锁桌面歌词（与紧凑模式一致）
        self.btn_lyric.setContextMenuPolicy(Qt.CustomContextMenu)
        self.btn_lyric.customContextMenuRequested.connect(
            lambda _p: self._toggle_desktop_lyric_lock())
        top.addWidget(self.btn_lyric)
        # 当前列表：只留图标，放在最右
        self.btn_queue = QToolButton()
        self.btn_queue.setObjectName("barBtn")
        self.btn_queue.setCheckable(True)
        self.btn_queue.setFixedSize(32, 32)
        self.btn_queue.setCursor(Qt.PointingHandCursor)
        self.btn_queue.setToolTip("当前列表")
        self.btn_queue.setIconSize(QSize(19, 19))
        self.btn_queue.setIcon(QIcon(main_icon_path("list_video", self.dark_mode)))
        self.btn_queue.clicked.connect(lambda: self._toggle_queue())
        top.addWidget(self.btn_queue)
        right_lay.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        bottom.addStretch(1)
        # 2.0 M4：下载中徽标（0 个时隐藏；点击跳到「本地与下载 → 下载」）
        self.btn_downloads = QToolButton()
        self.btn_downloads.setObjectName("barBtn")
        self.btn_downloads.setFixedHeight(30)
        self.btn_downloads.setCursor(Qt.PointingHandCursor)
        self.btn_downloads.setToolTip("查看下载任务")
        self.btn_downloads.setText("下载中 0")
        self.btn_downloads.clicked.connect(self._on_downloads_clicked)
        self.btn_downloads.hide()
        bottom.addWidget(self.btn_downloads)
        right_lay.addLayout(bottom)
        lay.addWidget(right, 1)

        # ---- 音量浮层（悬停显示；竖向滑块 + 静音按钮，正上方弹出） ----
        self._vol_popup = QFrame(self)
        self._vol_popup.setObjectName("volPopup")
        vl = QVBoxLayout(self._vol_popup)
        vl.setContentsMargins(6, 5, 6, 5)
        vl.setSpacing(5)
        self.lbl_vol = QLabel("100%")
        self.lbl_vol.setObjectName("volValue")
        self.lbl_vol.setFixedWidth(28)
        self.lbl_vol.setAlignment(Qt.AlignCenter)
        vl.addWidget(self.lbl_vol, 0, Qt.AlignHCenter)
        self._bar_vol = _VolumeBar()
        self._bar_vol.setRange(0, 100)
        self._bar_vol.setFixedSize(18, 120)
        self._bar_vol.setToolTip("总音量")
        self._bar_vol.valueChanged.connect(self._on_volume)
        vl.addWidget(self._bar_vol, 0, Qt.AlignHCenter)
        self._vol_popup.hide()
        self._vol_popup.installEventFilter(self)
        # 2026-11-18（用户）：鼠标在浮层任意位置（含百分比文字）都可用滚轮调音量
        self.lbl_vol.installEventFilter(self)
        self._vol_hide_timer = QTimer(self)
        self._vol_hide_timer.setSingleShot(True)
        self._vol_hide_timer.setInterval(260)
        self._vol_hide_timer.timeout.connect(self._hide_vol_popup)

        # ---- 接线（真正干活的是旧主播放器窗，它只被隐藏、逻辑原样保留） ----
        self.btn_prev.clicked.connect(lambda: self._transport("prev"))
        self.btn_next.clicked.connect(lambda: self._transport("next"))
        self.btn_play.clicked.connect(lambda: self._transport("play_pause"))
        self.btn_loop.clicked.connect(self._on_loop)
        return bar

    def _bar_text_btn(self, text, tip, checkable=False):
        """播放条右端的文字开关（词 / EQ）。"""
        b = QToolButton()
        b.setObjectName("barBtn")
        # 2026-11-18（用户）：与图标按钮同尺寸，7 个按钮的间距/高度才一致
        b.setFixedSize(32, 32)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.setText(text)
        b.setCheckable(bool(checkable))
        return b

    def _bar_btn(self, icon_name, tip, size, play=False):
        b = QToolButton()
        b.setObjectName("barPlay" if play else "barBtn")
        b.setFixedSize(size, size)
        b.setIconSize(QSize(int(size * (0.52 if play else 0.62)),
                            int(size * (0.52 if play else 0.62))))
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.setProperty("iconName", icon_name)
        return b

    # ---------------------------------------------------------------- 装配
    def attach(self, player_win, list_win, online_win, local_page=None):
        """挂三块旧面板：播放器（隐藏，仅作逻辑宿主）、本地列表、在线音乐。

        `local_page`（2.0 M4）非空时，页 1 换成「本地与下载」；旧本地列表窗仍然
        保留为**隐藏逻辑宿主**（`main.py` 的信号不能断），只是不再进内容区。
        """
        self._player_win = player_win
        self._list_win = list_win
        self._online_win = online_win
        self._local_page = local_page
        self._panels = [w for w in (player_win, list_win, online_win, local_page)
                        if w is not None]
        if player_win is not None:
            self._playlist = getattr(player_win, "playlist", None)
            self._engine = getattr(player_win, "engine", None)
            # 2026-11-19（用户）：把真频谱数据源交给播放页（全宽频谱用）
            try:
                meter = getattr(getattr(player_win, "info", None), "_meter", None)
                if meter is not None and getattr(self, "_now_page", None) is not None:
                    self._now_page.set_meter(meter)
                # 2026-11-21（用户）：迷你条右侧的频谱用同一数据源
                if meter is not None and getattr(self, "_mini", None) is not None:
                    self._mini.set_meter(meter)
            except Exception:  # noqa: BLE001
                pass
            # 播放器窗不参与 2.0 布局：只借它的路由（_transport）与歌词/EQ 逻辑。
            player_win.hide()
            # §8.291（用户）：紧凑档整块播放器铺满窗口，它的标题栏就是唯一能按住的
            # 地方；面板模式不装 FramelessMixin 的拖动（`attach` 晚于 setup_frameless），
            # 这里把标题栏补进主壳的拖动区，按住它搬的就是主壳窗口。
            _bar = getattr(player_win, "title_bar", None)
            if _bar is not None:
                self.add_drag_widget(_bar)
                _bar.installEventFilter(self)

        # 页 0：在线音乐（隐藏它自己的标题栏 —— 侧栏已经取代了那排选项卡）
        if online_win is not None:
            try:
                online_win.title_bar.hide()
            except Exception:  # noqa: BLE001
                pass
            self._stack.addWidget(online_win)
        # 页 1：本地与下载（M4）；旧的本地列表窗只隐藏、不进内容区
        if local_page is not None:
            self._stack.addWidget(local_page)
            if list_win is not None:
                try:
                    list_win.title_bar.hide()
                except Exception:  # noqa: BLE001
                    pass
                list_win.hide()
        elif list_win is not None:
            # M4 之前的行为（保留给旧布局/旧测试）
            try:
                list_win.title_bar.hide()
            except Exception:  # noqa: BLE001
                pass
            self._stack.addWidget(list_win)

        # 页 2：主页（§2026-11-10 用户 A 方案：推荐流）
        try:
            from ui_home import HomePage
            self._home = HomePage(self)
            self._home_index = self._stack.addWidget(self._home)
            self._home.set_online(online_win)
            self._panels.append(self._home)
        except Exception as e:  # noqa: BLE001
            self._home = None
            write_log(f"[2.0] 主页初始化失败：{str(e)[:100]}")

        # 页 3：随便听听（2026-11-16 用户：分类网格，点分类按口味随机 30 首）
        try:
            from ui_radio import RadioPage
            self._radio_page = RadioPage(self)
            self._radio_index = self._stack.addWidget(self._radio_page)
            self._radio_page.category_requested.connect(self._on_radio_category)
            self._panels.append(self._radio_page)
        except Exception as e:  # noqa: BLE001
            self._radio_page = None
            write_log(f"[2.0] 随便听听初始化失败：{str(e)[:100]}")

        # 2026-11-10（用户）：整窗背景图。放在最后建，确保主题运行时状态已就绪。
        try:
            from ui_wallpaper import Wallpaper
            self._wallpaper = Wallpaper(self)
            self._wallpaper.changed.connect(self.update)
            self._wallpaper.set_theme(self.dark_mode)
            self._wallpaper.start()
        except Exception as e:  # noqa: BLE001
            self._wallpaper = None
            write_log(f"[2.0] 背景图初始化失败：{str(e)[:100]}")

        # 2.0 M4：下载中徽标跟随全局服务
        try:
            from core import download_service as _dl_service
            self._dl_svc = _dl_service.get_service()
            self._dl_svc.active_count_changed.connect(self._refresh_download_badge)
            self._refresh_download_badge()
        except Exception as e:  # noqa: BLE001
            self._dl_svc = None
            write_log(f"[2.0] 下载服务连接失败：{str(e)[:80]}")

        if self._playlist is not None:
            try:
                self._playlist.changed.connect(self._refresh_queue)
                self._playlist.current_changed.connect(self._on_queue_current)
            except Exception:  # noqa: BLE001
                pass
        if online_win is not None and hasattr(online_win, "current_queue_changed"):
            try:
                online_win.current_queue_changed.connect(self._refresh_queue)
            except Exception:  # noqa: BLE001
                pass
        self._on_nav(0)
        self.set_dark_mode(self.dark_mode)
        # M5：三档界面控制器（此时才知道 player_win）。真正的 restore 在
        # `restore_state()` 里做 —— `main.show()` 会按"有无历史记录"决定是否居中。
        if player_win is not None:
            try:
                from ui_mode_controller import ModeController
                self.modes = ModeController(self, player_win)
            except Exception as e:  # noqa: BLE001
                self.modes = None
                write_log(f"[2.0] 界面模式控制器初始化失败：{str(e)[:100]}")

    # ---------------------------------------------------------------- 两档视图
    def apply_mode_view(self, mode):
        """切换 Full / Mini 的可见部件（尺寸由 `ModeController` 设）。

        · Full：侧栏 + 内容区 + 播放条 + 顶部进度线；
        · Mini：只显示 `MiniBar`（2026-11-22 用户：紧凑模式已删除）。
        """
        mode = mode if mode in config.UI_MODES else "full"
        self._mode = mode
        # 2026-11-10（用户）：完整模式固定 1100×770；紧凑/迷你模式仍需程序内改尺寸，
        # 所以切出去时把 min/max 放开（用户手动缩放/最大化已被 `_frameless_fixed` 关掉）。
        if mode == "full":
            self.setFixedSize(*self._adaptive_full_size())
        else:
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
        if mode != "full":
            self._toggle_queue(False)
            self._hide_vol_popup()
            self.exit_now_playing(animate=False)
        full = mode == "full"
        for w in (self._title_strip, self._normal_view, self._body,
                  self._seek_line, self._bar):
            try:
                w.setVisible(full)
            except Exception:  # noqa: BLE001
                pass
        lay = self._root.layout()
        pw = self._player_win
        if pw is not None and lay is not None:
            try:
                lay.removeWidget(pw)
            except Exception:  # noqa: BLE001
                pass
            # 紧凑模式已删除：PlayerWindow 不再作为视图嵌入，统一隐藏。
            pw.hide()
        if self._mini is not None:
            self._mini.setVisible(mode == "mini")
            if mode == "mini":
                self._mini.set_theme(self.dark_mode, _theme.runtime_accent(self.dark_mode))
        self._apply_cover_tint()

    # ---------------------------------------------------------------- 导航
    def _on_nav(self, idx):
        if not _NAV:
            return
        idx = max(0, min(int(idx), len(_NAV) - 1))
        key = _NAV[idx][0]
        # AUD-065：目标页没建起来时，不要把导航切过去、更不要静默落到在线页 ——
        # 否则用户看到"高亮已切、内容没动/停在线页"。
        _ready = {
            "home": self._home is not None,
            "radio": self._radio_page is not None,
            "local": self._local_page is not None or self._list_win is not None,
        }.get(key, self._online_win is not None)
        if not _ready:
            prev = self._nav_btn.get(self._nav_key)
            if prev is not None and not prev.isChecked():
                prev.setChecked(True)
            msg = f"「{_NAV[idx][1]}」页面未就绪"
            ow = self._online_win
            try:
                if ow is not None:
                    ow.lbl_status.setText(msg)
                else:
                    write_log(f"[2.0] {msg}")
            except Exception:  # noqa: BLE001
                write_log(f"[2.0] {msg}")
            return
        self._nav_key = key
        # §8.277：切到某个面板前，先补刷它在切歌时被延后的主题
        _target = (self._home if key == "home"
                   else (self._radio_page if key == "radio"
                         else ((self._local_page or self._list_win) if key == "local"
                               else self._online_win)))
        self._apply_panel_theme_now(_target)
        b = self._nav_btn.get(key)
        if b is not None and not b.isChecked():
            b.setChecked(True)
        if key == "home" and self._home is not None:
            self._stack.setCurrentIndex(self._home_index)
            try:
                self._home.refresh()
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 主页刷新失败：{str(e)[:80]}")
            self._last_panel = self._home
            self.panel_visibility_changed.emit(self._home, True)
            return
        if key == "radio" and self._radio_page is not None:
            self._stack.setCurrentIndex(self._radio_index)
            try:
                self._radio_page.refresh_categories()
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 随便听听分类刷新失败：{str(e)[:80]}")
            self._refresh_radio_affinity()
            self._last_panel = self._radio_page
            self.panel_visibility_changed.emit(self._radio_page, True)
            return
        if key == "local":
            if self._local_page is not None or self._list_win is not None:
                self._stack.setCurrentIndex(1)
            # §8.297（用户）：进入「本地与下载」时，状态栏按当前分段
            # 显示「管理本地歌曲」/「管理下载项」
            _sync = getattr(self._local_page, "sync_status", None)
            if callable(_sync):
                try:
                    _sync()
                except Exception as e:  # noqa: BLE001
                    write_log(f"[2.0] 本地页状态栏刷新失败：{str(e)[:80]}")
            self._last_panel = self._local_page or self._list_win
            self.panel_visibility_changed.emit(self._last_panel, True)
            return
        if self._online_win is not None:
            self._stack.setCurrentIndex(0)
            try:
                self._online_win._on_page_tab_changed(
                    self._online_win._page_index(key))
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 切页失败（{key}）：{str(e)[:80]}")
        self._last_panel = self._online_win
        self.panel_visibility_changed.emit(self._online_win, True)

    # ---------------------------------------------------------------- 主页联动
    def _nav_index(self, key) -> int:
        for i, (k, _t) in enumerate(_NAV):
            if k == key:
                return i
        return -1

    def open_search(self, keyword=""):
        """主页搜索框 → 切到「搜索」页并按关键词搜索（空词只聚焦）。"""
        i = self._nav_index("search")
        if i >= 0:
            self._on_nav(i)
        if self._online_win is None:
            return
        kw = (keyword or "").strip()
        try:
            if kw:
                self._online_win.search_with_keyword(kw)
            else:
                self._online_win.edit_kw.setFocus()
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 主页搜索失败：{str(e)[:80]}")

    def open_chart(self, platform=None, board_id=None):
        """主页「排行榜」→ 切到排行榜页；给了平台/榜单时直接选中那张榜。"""
        i = self._nav_index("chart")
        if i >= 0:
            self._on_nav(i)
        if platform and board_id and self._online_win is not None:
            try:
                self._online_win.open_chart_board(platform, board_id)
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 主页打开榜单失败：{str(e)[:80]}")

    def open_playlist(self, platform, info):
        """主页「歌单推荐」卡 → 切到歌单页并打开这个歌单的详情。"""
        i = self._nav_index("playlist")
        if i >= 0:
            self._on_nav(i)
        if self._online_win is None:
            return
        try:
            self._online_win.open_playlist_detail(platform, info)
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 主页打开歌单失败：{str(e)[:80]}")

    def play_home_song(self, song):
        """主页卡片/列表点播：交给在线窗走既有取址/本地播放链路。"""
        if self._online_win is None or not song:
            return
        try:
            self._online_win.play_song(dict(song))
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 主页点播失败：{str(e)[:80]}")

    # ---------------------------------------------------------------- 随便听听
    def _refresh_radio_affinity(self):
        """后台扫各分类榜，按历史里的歌手/歌曲给分类打亲和分并重排。"""
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if self._affinity_loading or self._radio_page is None:
            return
        try:
            if not _recommend.category_affinity_stale():
                return
        except Exception:  # noqa: BLE001
            return
        self._affinity_loading = True
        self._radio_page.set_status("正在按你的口味校准分类顺序…")

        def work():
            try:
                cats = _recommend.refresh_category_affinity()
            except Exception as e:  # noqa: BLE001
                write_log(f"[随便听听] 分类亲和分失败：{str(e)[:80]}")
                cats = []
            self.radio_categories_ready.emit(list(cats or []))

        threading.Thread(target=work, daemon=True).start()

    def _on_radio_categories(self, cats):
        self._affinity_loading = False
        if self._radio_page is None:
            return
        if cats:
            self._radio_page.set_categories(cats)
        self._radio_page.set_status("")

    def _on_radio_category(self, key):
        """分类页点了某个分类：后台按口味随机 30 首，回主线程整单播放。"""
        # 离屏探针不联网（同主页推荐）
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            if self._radio_page is not None:
                self._radio_page.set_busy(False)
            return
        if self._radio_loading:
            return                      # 推荐中：分类页遮罩已挡住重复点击
        if self._online_win is None:
            if self._radio_page is not None:
                self._radio_page.set_busy(False)
                self._radio_page.set_status("在线音乐还没准备好")
            return
        name = ""
        try:
            for c in _recommend.category_list():
                if c.get("key") == key:
                    name = str(c.get("name") or "")
                    break
        except Exception:  # noqa: BLE001
            pass
        self._radio_loading = True
        if self._radio_page is not None:
            self._radio_page.set_status(f"正在挑「{name or '这个分类'}」的歌…")
        try:
            self._online_win.lbl_status.setText(f"正在挑「{name or '分类'}」的歌…")
        except Exception:  # noqa: BLE001
            pass

        def work():
            try:
                items = _recommend.category_radio(key, limit=30)
            except Exception as e:  # noqa: BLE001
                write_log(f"[随便听听] 分类推荐失败：{str(e)[:80]}")
                items = []
            self.radio_ready.emit({"items": list(items or []), "name": name,
                                   "key": str(key or "")})

        threading.Thread(target=work, daemon=True).start()

    def _on_radio_ready(self, data):
        self._radio_loading = False
        ow = self._online_win
        data = data if isinstance(data, dict) else {"items": list(data or [])}
        items = list(data.get("items") or [])
        name = str(data.get("name") or "")
        if self._radio_page is not None:
            self._radio_page.set_status("")
        if ow is None:
            if self._radio_page is not None:
                self._radio_page.set_busy(False)
            return
        if not items:
            msg = "这个分类暂时挑不到歌，换一个试试"
            if self._radio_page is not None:
                self._radio_page.set_busy(False)
                self._radio_page.set_status(msg)
            try:
                ow.lbl_status.setText(msg)
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            ok = ow.play_entries_now(items, f"随便听听 · {name}" if name else "随便听听")
        except Exception as e:  # noqa: BLE001
            write_log(f"[随便听听] 起播失败：{str(e)[:80]}")
            ok = False
        if self._radio_page is not None:
            # 整单已经交给播放链路（取址在后台继续），遮罩到此收起
            self._radio_page.set_busy(False)
        if not ok:
            try:
                ow.lbl_status.setText("「随便听听」暂时起不来，稍后再试")
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 当前列表
    def _toggle_queue(self, on=None):
        show = (not self._queue_open) if on is None else bool(on)
        # 只有完整模式才允许打开「当前列表」抽屉（迷你档空间不足）
        if show and self._mode != "full":
            return
        self._queue_open = show
        if show:
            self._refresh_queue()
            self._position_queue_drawer()
            self._queue_drawer.raise_()
        self._queue_drawer.setVisible(show)
        self.btn_queue.setChecked(show)
        # 紧凑档播放器窗右下角那枚同一个开关，勾选态要跟着走
        _cq = getattr(getattr(self, "_player_win", None), "btn_queue_compact", None)
        if _cq is not None:
            _cq.setChecked(show)
        # 播放模式右下角也有一枚同一个开关
        if getattr(self, "_now_page", None) is not None:
            try:
                self._now_page.set_queue_checked(show)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- 当前列表工具栏
    def _queue_add_music(self):
        """「＋」：选本地音频文件追加到当前列表（只入列，不打断正在播的）。"""
        exts = " ".join(f"*{e}" for e in config.AUDIO_EXTENSIONS)
        start = getattr(self, "_queue_add_dir", "") or config.audio_download_dir()
        files, _sel = QFileDialog.getOpenFileNames(
            self, "添加音乐到当前列表", start,
            f"音频文件 ({exts});;所有文件 (*)")
        if not files:
            return
        self._queue_add_dir = os.path.dirname(files[0])
        ow = self._online_win
        if ow is None or not hasattr(ow, "append_current_queue_local"):
            self._queue_hint.setText("当前列表不可用，无法添加")
            return
        try:
            n = int(ow.append_current_queue_local(files) or 0)
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 添加音乐失败：{str(e)[:80]}")
            n = 0
        if n:
            self._queue_hint.setText(f"已加入 {n} 首 · 共 {self._queue_list.count()} 首")
        else:
            self._queue_hint.setText("所选文件已在当前列表中")

    def _queue_remove_current(self):
        """「－」：移除当前列表里选中的那一项。"""
        lw = self._queue_list
        item = lw.currentItem()
        if item is None:
            self._queue_hint.setText("先在列表里选中要移除的一项")
            return
        entry = item.data(Qt.UserRole + 1)
        ow = self._online_win
        if not isinstance(entry, dict) or ow is None:
            return
        try:
            if ow.remove_current_queue_entry(entry):
                self._queue_hint.setText("已移除选中项")
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 移除选中项失败：{str(e)[:80]}")

    def _queue_clear(self):
        """「垃圾桶」/ 右键「清空列表」：确认后清空（正在响的这一首不打断）。"""
        lw = self._queue_list
        if lw.count() <= 0:
            self._queue_hint.setText("当前列表已经是空的")
            return
        try:
            from ui_frameless_msgbox import FramelessMessageBox
            ok = FramelessMessageBox.yes_no(
                self, "清空当前列表",
                f"清空当前列表里的 {lw.count()} 首歌？\n\n"
                "正在播放的这一首不会被停止。")
        except Exception as e:  # noqa: BLE001
            # AUD-063：确认框都打不开时**不能继续清空**（原来 except: pass 会跳过确认）。
            write_log(f"[当前列表] 清空确认框失败，已取消清空：{str(e)[:80]}")
            return
        if not ok:
            return
        ow = self._online_win
        if ow is not None and hasattr(ow, "clear_current_queue"):
            try:
                ow.clear_current_queue()
            except Exception as e:  # noqa: BLE001
                write_log(f"[当前列表] 清空失败：{str(e)[:80]}")
        self._queue_hint.setText("双击一项播放")

    def eventFilter(self, obj, event):
        """当前列表是浮层：点它外面任何地方都收起（用户第 2 条）。"""
        etype = event.type()
        if etype == QEvent.Resize and obj is getattr(self, "_bar_left", None):
            self._layout_bar_info()
        if etype == QEvent.Resize and obj is getattr(self, "_bar", None):
            self._layout_bar_transport()
        if obj is getattr(self, "btn_volume", None) or \
                obj is getattr(getattr(self, "_now_page", None), "btn_volume", None):
            if etype == QEvent.Enter:
                self._show_vol_popup(obj)
            elif etype == QEvent.Leave:
                self._schedule_hide_vol_popup()
        elif obj is getattr(self, "_vol_popup", None) or \
                obj is getattr(self, "lbl_vol", None):
            if etype == QEvent.Wheel:
                # 2026-11-18（用户）：鼠标在浮层任意位置（含百分比文字）滚轮调音量
                try:
                    delta = event.angleDelta().y()
                    if delta:
                        step = self._bar_vol.step()
                        self._bar_vol.setValue(
                            self._bar_vol.value() + (step if delta > 0 else -step))
                except Exception:  # noqa: BLE001
                    pass
                return True
            if etype == QEvent.Enter:
                self._vol_hide_timer.stop()
            elif etype == QEvent.Leave:
                self._schedule_hide_vol_popup()
        elif obj is getattr(self, "_bar_cover", None) and etype == QEvent.MouseButtonRelease:
            # 用户 M5.11：点左下角封面 → 歌曲播放模式
            try:
                if event.button() == Qt.LeftButton:
                    self.enter_now_playing()
            except Exception:  # noqa: BLE001
                pass
            return True
        if etype == QEvent.KeyPress and self._now_active:
            try:
                # AUD-064：播放模式下打开 EQ/歌词/确认框时，Esc 先交给模态窗处理，
                # 不能被应用级过滤器抢走并退出播放模式（导致模态窗关不掉）。
                if QApplication.activeModalWidget() is not None:
                    return super().eventFilter(obj, event)
                if event.key() == Qt.Key_Escape:
                    # 2026-11-23（用户）：全屏时 Esc 先"返回"普通窗口；
                    # 不在全屏时保持原来的"退出播放模式"。
                    if self._now_fullscreen:
                        self.toggle_now_fullscreen(False)
                    else:
                        self.exit_now_playing()
                    return True
            except Exception:  # noqa: BLE001
                pass
        # 2026-11-22（用户）：标题栏空白区域双击 → 直接进迷你模式。
        # 主界面与播放模式共用同一条标题栏（`_title_strip`），所以一处即可覆盖。
        if (etype == QEvent.MouseButtonDblClick
                and obj is getattr(self, "_title_strip", None)
                and event.button() == Qt.LeftButton):
            if getattr(self, "modes", None) is not None and self._mode == "full":
                self.modes.set_mode("mini")
            return True
        if self._queue_open and etype == QEvent.MouseButtonPress:
            # 用户 2026-11-11：点右键菜单里的「移除」「清空列表」不收起抽屉 ——
            # 菜单是独立弹窗，按上面的"点外面就收起"会被判成外部点击。
            if getattr(self, "_queue_menu_open", False):
                return super().eventFilter(obj, event)
            try:
                # AUD-064：模态对话框（如清空确认框）不是 popup，但它出现时
                # 不能把抽屉判成“点了外面”而收起。
                if (QApplication.activePopupWidget() is not None
                        or QApplication.activeModalWidget() is not None):
                    return super().eventFilter(obj, event)
            except Exception:  # noqa: BLE001
                pass
            try:
                g = event.globalPosition().toPoint()
            except Exception:  # noqa: BLE001
                g = event.globalPos()
            try:
                inside = self._queue_drawer.rect().contains(
                    self._queue_drawer.mapFromGlobal(g))
                on_btn = self.btn_queue.rect().contains(
                    self.btn_queue.mapFromGlobal(g))
                # 紧凑档的开关在播放器窗右下角：按这枚按钮不算"点外面"
                _cq = getattr(getattr(self, "_player_win", None),
                              "btn_queue_compact", None)
                if _cq is not None and _cq.isVisible():
                    on_btn = on_btn or _cq.rect().contains(_cq.mapFromGlobal(g))
            except Exception:  # noqa: BLE001
                inside, on_btn = False, False
            if not inside and not on_btn:
                self._toggle_queue(False)
        return super().eventFilter(obj, event)

    def _queue(self):
        """引擎此刻真正在放的队列（与旧主窗 `_queue()` 同一口径）。"""
        q = getattr(self._engine, "playlist", None) if self._engine is not None else None
        return q if q is not None else self._playlist

    @staticmethod
    def _queue_key(item):
        """当前列表某行的「内容键」（刷前刷后判断是不是同一份列表）。"""
        if item is None:
            return ""
        e = item.data(Qt.UserRole + 1)
        if isinstance(e, dict):
            if e.get("__local__"):
                return "l:" + str(e.get("__local__") or "").lower()
            return f"{e.get('platform') or ''}:{e.get('id') or ''}"
        return item.text()

    @staticmethod
    def _entry_queue_key(entry):
        """条目（还没做成 QListWidgetItem 时）的内容键，口径与 `_queue_key` 一致。"""
        if not isinstance(entry, dict):
            return ""
        if entry.get("__local__"):
            return "l:" + str(entry.get("__local__") or "").lower()
        return f"{entry.get('platform') or ''}:{entry.get('id') or ''}"

    def _restore_queue_scroll(self, keep, old_keys, new_keys, old_scroll):
        """§8.283：整表重建不该动用户的滚动位置（双击已在视口里的行时"不动"）。

        与 `ui_playlist_window.refresh()` 的 §2026-10-20 同源：`clear()` + `setCurrentRow()`
        会让 `EnsureVisible` 把当前行顶到**视口最后一行**（用户反馈："双击第 3 首，
        播放时自动跳到最后一个了"）。只在"内容没变 + 该行本来就可见"时还原滚动值；
        内容换了或当前行在视口外（自动续播到下一首）仍然正常滚过去。
        """
        if not keep or old_keys != new_keys:
            return
        try:
            # 还原要放在 QListView 走完一次条目布局之后：`clear()` 后的滚动范围是旧的，
            # 直接设值会被钳成 0；`doItemsLayout()` 先把范围算对。
            self._queue_list.doItemsLayout()
            self._queue_list.verticalScrollBar().setValue(old_scroll)
        except Exception:  # noqa: BLE001
            pass

    def _mark_missing_local(self, item, path):
        """2026-11-20（用户）：本地文件已不存在 → 置灰，委托再画一条暗红横线。"""
        p = str(path or "")
        if not p:
            return False
        try:
            if os.path.isfile(p):
                return False
        except Exception:  # noqa: BLE001
            return False
        item.setData(_QueueItemDelegate.MISSING_ROLE, True)
        try:
            item.setForeground(
                QColor(_theme.theme_colors(bool(self.dark_mode))["sub"]))
        except Exception:  # noqa: BLE001
            pass
        item.setToolTip(f"{p}\n文件已不存在，无法播放")
        return True

    def _schedule_missing_check(self):
        """AUD-067：重建完当前列表后，把"文件已不存在"检查拆成小片延后做。

        原来每建一行就 `os.path.isfile()` 一次，5000 条本地路径（机械盘/网络盘）
        会在主线程同步 stat 几千次 —— 切一首歌就卡一下。现在先让列表可用，
        每次事件循环检查 200 行，`_missing_gen` 负责作废旧一轮。
        """
        self._missing_gen = getattr(self, "_missing_gen", 0) + 1
        gen = self._missing_gen
        QTimer.singleShot(0, lambda: self._mark_missing_pass(gen, 0))

    def _mark_missing_pass(self, gen, start):
        if gen != getattr(self, "_missing_gen", 0):
            return                      # 列表已重建过 → 这一轮结果作废
        if not getattr(self, "_queue_open", False):
            return
        lw = getattr(self, "_queue_list", None)
        if lw is None:
            return
        n = lw.count()
        end = min(n, int(start) + _MISSING_CHECK_CHUNK)
        for i in range(int(start), end):
            it = lw.item(i)
            if it is not None:
                self._mark_missing_local(it, it.data(_QUEUE_LOCAL_ROLE))
        if end < n:
            QTimer.singleShot(0, lambda: self._mark_missing_pass(gen, end))

    def _refresh_queue(self, *_a):
        # 2026-11-23（用户）：抽屉没打开时不必重建整份列表 —— 打开时会刷新。
        # 否则在线每切一首歌都会把 N 行 clear + 重建成 QListWidgetItem（N 越大越抖）。
        if not getattr(self, "_queue_open", False):
            return
        # M5.5（用户第 3 条）：当前列表 = 影子列表。只要在线窗里有当前列表
        # （在线列表镜像 / 本地整目录 / 上次退出恢复的），优先展示它 ——
        # 它才是"这一轮播放真正在走的队列"。
        lw = self._queue_list
        sb = lw.verticalScrollBar()
        old_scroll = sb.value()
        old_keys = [self._queue_key(lw.item(i)) for i in range(lw.count())]
        ow = self._online_win
        has_online_queue = False
        entries, cur, label = [], -1, ""
        if ow is not None and hasattr(ow, "current_queue_items"):
            try:
                entries, cur, label = ow.current_queue_items()
                has_online_queue = True
            except Exception:  # noqa: BLE001
                entries, cur, label = [], -1, ""
        # 先组装目标行（只算数据、不动控件）—— AUD-067 靠它判断"内容是否真的变了"。
        rows = []          # (text, tooltip, UserRole 数据, 完整条目, 本地路径)
        if has_online_queue:
            # AUD-066：在线窗提供 `current_queue_items()` 时**信任它的空结果** ——
            # 清空当前列表后不能再回退显示引擎队列（否则看起来"清空没生效"，
            # 且点那些行会按引擎队列播放）。只有接口不存在时才用 `_queue()` 兜底。
            for i, e in enumerate(entries):
                name = str(e.get("name") or "")
                artist = str(e.get("artist") or "")
                text = f"{name}  ·  {artist}" if artist else (name or f"第 {i + 1} 首")
                local = str(e.get("__local__") or "")
                rows.append((text, local or name, ("queue", i), e, local))
            new_keys = [self._entry_queue_key(e) for e in entries]
            hint = (f"来源：{label or '当前列表'} · 共 {len(entries)} 首 · 双击播放"
                    if entries else "当前列表为空")
        else:
            q = self._queue()
            if q is None:
                lw.clear()
                self._queue_hint.setText("双击一项播放")
                return
            for i, it in enumerate(getattr(q, "audio_playlist", []) or []):
                name = getattr(it, "file_name", "") or ""
                text = name if name else f"第 {i + 1} 首"
                rows.append((text, "", i, None,
                             getattr(it, "file_path", "") or ""))
            new_keys = [r[0] for r in rows]
            cur = getattr(q, "current_audio_index", -1)
            hint = "双击一项播放"
        # §8.283：当前行此刻是否已在视口里（决定重建后要不要还原滚动位置）
        keep_scroll = False
        try:
            _i = int(cur)
            if 0 <= _i < lw.count():
                keep_scroll = lw.viewport().rect().contains(lw.visualItemRect(lw.item(_i)))
        except Exception:  # noqa: BLE001
            keep_scroll = False
        # AUD-067：内容一条没变（只是切歌/换当前行）就只移动当前行，不销毁重建
        # 全部条目 —— 上限 5000 条时，切一首歌原来要销毁/创建 5000 个 item。
        if old_keys == new_keys and lw.count() == len(rows):
            try:
                if 0 <= int(cur) < lw.count():
                    lw.setCurrentRow(int(cur))
                    if keep_scroll:
                        sb.setValue(old_scroll)
            except Exception:  # noqa: BLE001
                pass
            self._queue_hint.setText(hint)
            return
        lw.setUpdatesEnabled(False)
        try:
            lw.clear()
            for text, tip, data, entry, local in rows:
                item = QListWidgetItem(text)
                if tip:
                    item.setToolTip(tip)
                item.setData(Qt.UserRole, data)
                # 右键菜单 / 拖拽排序要拿到完整条目（含 platform/id 或 __local__）
                if entry is not None:
                    item.setData(Qt.UserRole + 1, entry)
                if local:
                    item.setData(_QUEUE_LOCAL_ROLE, local)
                lw.addItem(item)
        finally:
            lw.setUpdatesEnabled(True)
        self._queue_hint.setText(hint)
        if 0 <= int(cur) < lw.count():
            lw.setCurrentRow(int(cur))
        self._restore_queue_scroll(keep_scroll, old_keys, new_keys, old_scroll)
        # AUD-067：文件存在性检查分片做，不在刷新路径里同步 stat 几千行。
        self._schedule_missing_check()

    def _on_queue_current(self, idx):
        try:
            i = int(idx)
        except Exception:  # noqa: BLE001
            return
        if 0 <= i < self._queue_list.count():
            self._queue_list.setCurrentRow(i)

    def _on_queue_play(self, item):
        if item is None:
            return
        data = item.data(Qt.UserRole)
        entry = item.data(Qt.UserRole + 1)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "queue":
            ow = self._online_win
            if ow is not None:
                try:
                    # 拖拽后行号可能还没回写，优先按"条目键"播放
                    if (isinstance(entry, dict)
                            and hasattr(ow, "play_current_queue_entry")
                            and ow.play_current_queue_entry(entry)):
                        return
                    # AUD-068：兜底下标取**当前行号**，不用创建行时写死的旧下标
                    lw = getattr(self, "_queue_list", None)
                    row = lw.row(item) if lw is not None else -1
                    if row < 0:
                        row = int(data[1])
                    ow.play_current_queue_index(row)
                except Exception as e:  # noqa: BLE001
                    write_log(f"[2.0] 当前列表点播失败：{str(e)[:80]}")
            return
        if self._engine is None:
            return
        try:
            self._engine.play_index(int(data))
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 当前列表点播失败：{str(e)[:80]}")

    # ---------------------------------------------------------------- 当前列表右键 / 拖拽
    _CONV_BITRATES = (("原码率", None), ("128K", 128), ("320K", 320))

    def _on_queue_rows_moved(self, *_a):
        """拖拽排序落点 → 延后一轮回写（不在 rowsMoved 信号里直接重建列表）。"""
        QTimer.singleShot(0, self._apply_queue_order)

    def _apply_queue_order(self):
        lw = getattr(self, "_queue_list", None)
        ow = self._online_win
        if lw is None or ow is None:
            return
        entries = []
        for i in range(lw.count()):
            it = lw.item(i)
            e = it.data(Qt.UserRole + 1) if it is not None else None
            if isinstance(e, dict):
                entries.append(e)
        if not entries:
            return
        try:
            ow.reorder_current_queue(entries)
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 拖拽排序回写失败：{str(e)[:80]}")
        else:
            # AUD-068：排序成功后同步刷新每行 `UserRole` 的 ("queue", 下标)，
            # 兜底路径（按键查找失败）不会再用拖拽前的旧行号。
            for i in range(lw.count()):
                it = lw.item(i)
                if it is None:
                    continue
                d = it.data(Qt.UserRole)
                if isinstance(d, tuple) and len(d) == 2 and d[0] == "queue":
                    it.setData(Qt.UserRole, ("queue", i))

    def _on_queue_menu(self, pos):
        """当前列表右键：在线一条式、本地一条式（用户第 2 条）。"""
        lw = self._queue_list
        item = lw.itemAt(pos)
        if item is None:
            # 用户 2026-11-11 第 5 条：空白处右键也能清空列表
            menu = QMenu(self)
            act_add = menu.addAction("添加音乐…")
            act_clear = menu.addAction("清空列表")
            act_clear.setEnabled(lw.count() > 0)
            self._queue_menu_open = True
            try:
                action = menu.exec(lw.mapToGlobal(pos))
            finally:
                self._queue_menu_open = False
            if action is act_add:
                self._queue_add_music()
            elif action is act_clear:
                self._queue_clear()
            return
        entry = item.data(Qt.UserRole + 1)
        if not isinstance(entry, dict) or not entry:
            return
        ow = self._online_win
        is_local = bool(entry.get("__local__"))
        path = str(entry.get("__local__") or "")
        menu = QMenu(self)
        act_play = menu.addAction("播放")
        act_next = menu.addAction("稍后播放")
        kw_name = kw_artist = ""
        if ow is not None:
            kw_name = ow.search_keyword_for(entry, "name")
            kw_artist = ow.search_keyword_for(entry, "artist")
        act_s_name = act_s_artist = None
        if kw_name or kw_artist:
            menu.addSeparator()
        if kw_name:
            act_s_name = menu.addAction(f'搜索“{kw_name}”')
        if kw_artist and kw_artist != kw_name:
            act_s_artist = menu.addAction(f'搜索“{kw_artist}”')
        act_dl = act_recache = None
        act_edit = act_lyric = None
        conv_acts = {}
        if not is_local:
            menu.addSeparator()
            act_dl = menu.addAction("下载到...")
            act_recache = menu.addAction("重新缓存")
        else:
            page = getattr(self, "_local_page", None)
            if page is not None:
                menu.addSeparator()
                sub = menu.addMenu("转换为 MP3")
                for label, br in self._CONV_BITRATES:
                    a = sub.addAction(label)
                    conv_acts[a] = br
                act_edit = menu.addAction("音乐剪辑")
                act_lyric = menu.addAction("歌词与封面搜索")
        act_fav = None
        if ow is not None:
            menu.addSeparator()
            act_fav = menu.addAction(
                "取消收藏" if ow.is_favorite_song(entry) else "收藏这首歌")
        menu.addSeparator()
        sub_add = menu.addMenu("添加到列表")
        clist_acts = {}
        if ow is not None:
            for _lst in ow.custom_lists():
                a = sub_add.addAction(_lst["name"])
                clist_acts[a] = _lst["id"]
        if clist_acts:
            sub_add.addSeparator()
        a_new = sub_add.addAction("＋ 新建列表…")
        clist_acts[a_new] = "__new__"
        menu.addSeparator()
        act_remove = menu.addAction("移除")
        menu.addSeparator()
        act_clear_all = menu.addAction("清空列表")
        act_clear_all.setEnabled(lw.count() > 0)

        self._queue_menu_open = True
        try:
            action = menu.exec(lw.mapToGlobal(pos))
        finally:
            self._queue_menu_open = False
        if action is None:
            return
        try:
            if action is act_play:
                if ow is not None:
                    ow.play_current_queue_entry(entry)
            elif action is act_next:
                if ow is not None:
                    ow.insert_current_queue_next([entry])
            elif action is act_s_name:
                # 2026-11-22（用户）：搜索要**跳到搜索页**，不只是内部搜一下
                self._toggle_queue(False)
                self.open_search(kw_name)
            elif action is act_s_artist:
                self._toggle_queue(False)
                self.open_search(kw_artist)
            elif action is act_dl:
                ow.download_entry(entry)
            elif action is act_recache:
                ow.recache_entry(entry)
            elif action is act_fav:
                ow.toggle_favorite_song(entry)
            elif action in conv_acts:
                page = getattr(self, "_local_page", None)
                if page is not None and path:
                    page.convert_paths_to_mp3([path], conv_acts[action])
            elif action is act_edit:
                page = getattr(self, "_local_page", None)
                if page is not None and path:
                    page.request_music_editor.emit(path)
            elif action is act_lyric:
                page = getattr(self, "_local_page", None)
                if page is not None and path:
                    page.request_lyric_search.emit(path)
            elif action in clist_acts:
                if ow is not None:
                    ow.add_song_to_custom_list(entry, clist_acts[action])
            elif action is act_remove:
                if ow is not None:
                    ow.remove_current_queue_entry(entry)
            elif action is act_clear_all:
                self._queue_clear()
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 右键操作失败：{str(e)[:100]}")

    # ---------------------------------------------------------------- 播放路由
    def _transport(self, action):
        pw = self._player_win
        if pw is not None:
            try:
                pw._transport(action)      # 复用旧路由：在线会话优先，否则本地引擎
                self._refresh_bar()        # AUD-074：恢复播放后立即刷新并回到 5Hz
                return
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 播放控件路由失败：{str(e)[:80]}")
        eng = self._engine
        if eng is None:
            return
        {"prev": eng.prev, "next": eng.next,
         "play_pause": eng.play_pause, "stop": eng.stop}.get(action, eng.play_pause)()
        self._refresh_bar()

    # ---------------------------------------------------------------- 系统媒体控件
    def _init_smtc(self):
        """窗口显示后注册 SMTC（锁屏/音量键/耳机线控/蓝牙控制）。

        失败只写日志，绝不影响播放；非 Windows 或缺 winrt 包时 `WindowsSmtc`
        为 None，这里直接返回。
        """
        if WindowsSmtc is None:
            return
        try:
            sm = WindowsSmtc(int(self.winId()), self)
            if not sm.is_ready():
                write_log(f"[系统媒体] 未启用（{sm.error() or _smtc_import_error()}）")
                return
            sm.button_pressed.connect(self._on_smtc_button)
            sm.seek_requested.connect(self._on_smtc_seek)
            self._smtc = sm
            write_log("[系统媒体] 已启用系统媒体控件（锁屏/音量键/耳机线控）")
        except Exception as e:  # noqa: BLE001
            self._smtc = None
            write_log(f"[系统媒体] 初始化失败：{str(e)[:120]}")
            return
        self._refresh_bar()

    def _on_smtc_button(self, name):
        """系统媒体面板/媒体键 → 复用播放路由（在线会话优先，否则本地引擎）。"""
        if name in ("play", "pause"):
            self._transport("play_pause")
        elif name == "next":
            self._transport("next")
        elif name == "previous":
            self._transport("prev")
        elif name == "stop":
            self._transport("stop")

    def _on_smtc_seek(self, seconds):
        """系统面板拖进度 → 换算成 0~1 交给现有 seek 逻辑。"""
        try:
            dur = int(self._engine.duration() or 0) if self._engine is not None else 0
        except Exception:  # noqa: BLE001
            dur = 0
        if dur > 0:
            self._on_seek_ratio(max(0.0, min(1.0, (seconds * 1000.0) / dur)))

    def _sync_smtc(self, title, artist, playing, pos, dur, has_track):
        sm = getattr(self, "_smtc", None)
        if sm is None:
            return
        try:
            cover_png, cover_key = self._smtc_cover()
            sm.update(title, artist, "", bool(playing),
                      pos / 1000.0, dur / 1000.0, bool(has_track),
                      cover_png=cover_png, cover_key=cover_key)
        except Exception:  # noqa: BLE001
            pass

    def _smtc_cover(self):
        """当前封面 → PNG 字节（系统媒体面板用）；同一张图只编码一次。"""
        img = getattr(self, "_cover_img", None)
        if img is None or img.isNull():
            self._smtc_cover_key = None
            self._smtc_cover_bytes = None
            return None, None
        try:
            key = (int(img.cacheKey()), int(img.width()), int(img.height()))
        except Exception:  # noqa: BLE001
            key = None
        if key is not None and key == getattr(self, "_smtc_cover_key", None):
            return getattr(self, "_smtc_cover_bytes", None), key
        data = None
        try:
            from PySide6.QtCore import QBuffer, QIODevice
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            if img.save(buf, "PNG"):
                data = bytes(buf.data()) or None
        except Exception:  # noqa: BLE001
            data = None
        self._smtc_cover_key = key
        self._smtc_cover_bytes = data
        return data, key

    # ---------------------------------------------------------------- 托盘
    def _init_tray(self):
        """首次最小化时创建托盘图标；系统不支持托盘则返回 False。"""
        if self._tray is not None:
            return True
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return False
            ico = QIcon(app_icon_path())
            if ico.isNull():
                ico = self.windowIcon()
            tray = QSystemTrayIcon(ico, self)
            tray.setToolTip("听雪")
            menu = QMenu(self)
            act_show = menu.addAction("显示听雪")
            act_show.triggered.connect(self._restore_from_tray)
            menu.addSeparator()
            act_play = menu.addAction("播放 / 暂停")
            act_play.triggered.connect(lambda: self._transport("play_pause"))
            act_prev = menu.addAction("上一首")
            act_prev.triggered.connect(lambda: self._transport("prev"))
            act_next = menu.addAction("下一首")
            act_next.triggered.connect(lambda: self._transport("next"))
            menu.addSeparator()
            act_quit = menu.addAction("退出听雪")
            act_quit.triggered.connect(self._quit_from_tray)
            tray.setContextMenu(menu)
            tray.activated.connect(self._on_tray_activated)
            self._tray = tray
            self._tray_menu = menu
            return True
        except Exception as e:  # noqa: BLE001
            write_log(f"[托盘] 初始化失败：{e!r}")
            self._tray = None
            return False

    def _minimize_to_tray(self):
        """最小化按钮：有托盘就藏进托盘常驻，否则走普通最小化。"""
        if not self._init_tray():
            self.showMinimized()
            return
        try:
            self._hidden_to_tray = True
            self.hide()
            self._tray.show()
            self._tray.setToolTip(self._tray_tooltip())
            if not self._tray_hinted:
                self._tray_hinted = True
                self._tray.showMessage(
                    "听雪", "已最小化到托盘，双击图标恢复。",
                    QSystemTrayIcon.Information, 1500)
        except Exception as e:  # noqa: BLE001
            self._hidden_to_tray = False
            write_log(f"[托盘] 最小化失败：{str(e)[:100]}")
            self.showMinimized()

    def _restore_from_tray(self):
        try:
            self._hidden_to_tray = False
            if self._tray is not None:
                self._tray.hide()
            if self.isMinimized():
                self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
            self.show()
            self.raise_()
            self.activateWindow()
        except Exception:  # noqa: BLE001
            pass

    def is_minimized_or_in_tray(self) -> bool:
        """2026-12-01（用户）：最小化到托盘后窗口是 hide 的，`isMinimized()`
        会变回 False —— 任务栏歌词"最小化时显示"的判定要把托盘态也算作最小化。"""
        if getattr(self, "_hidden_to_tray", False):
            return True
        return bool(self.isMinimized())

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._restore_from_tray()

    def _quit_from_tray(self):
        try:
            if self._tray is not None:
                self._tray.hide()
        except Exception:  # noqa: BLE001
            pass
        cb = getattr(self, "on_close_requested", None)
        if callable(cb):
            cb()
        else:
            self.close()

    def _tray_tooltip(self):
        try:
            title = self._bar_title.text()
        except Exception:  # noqa: BLE001
            title = ""
        if title and title not in ("—", "未在播放"):
            return f"听雪 - {title}"
        return "听雪"

    def _on_loop(self):
        pw = self._player_win
        if pw is not None:
            try:
                pw._on_loop()
            except Exception:  # noqa: BLE001
                pass
        self._refresh_bar()

    def _on_mute(self):
        pw = self._player_win
        if pw is not None:
            try:
                pw._on_mute()
            except Exception:  # noqa: BLE001
                pass
        self._sync_volume()

    def _on_volume(self, v):
        pw = self._player_win
        if pw is not None:
            try:
                pw._on_volume_slider(int(v))
                return
            except Exception:  # noqa: BLE001
                pass
        if self._engine is not None:
            self._engine.set_volume(int(v))

    def _toggle_desktop_lyric(self, on):
        pw = self._player_win
        if pw is None:
            return
        try:
            pw.request_toggle_desktop_lyric.emit(bool(on))
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 桌面歌词开关失败：{str(e)[:80]}")

    def _toggle_desktop_lyric_lock(self):
        """右键「词」：锁定 / 解锁桌面歌词（鼠标穿透），与紧凑模式同一套请求链路。"""
        pw = self._player_win
        if pw is None:
            return
        try:
            pw.request_toggle_desktop_lyric_lock.emit(
                not bool(pw.desktop_lyric_locked()))
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 桌面歌词锁定切换失败：{str(e)[:80]}")

    def _sync_lyric_state(self):
        """「词」按钮三态配色（2026-11-18 用户）：

        关闭 = 次要色；开启 = 主题前景色（黑夜白 / 白天黑）；锁定 = 强调色。
        「词」是文字按钮，用颜色表达锁定态比盖一枚淡锁更干净。
        """
        on = bool(self.btn_lyric.isChecked())
        locked = False
        try:
            pw = getattr(self, "_player_win", None)
            locked = bool(pw.desktop_lyric_locked()) if pw is not None else False
        except Exception:  # noqa: BLE001
            locked = False
        state = "locked" if (on and locked) else ("on" if on else "off")
        key = (state, bool(self.dark_mode))
        if key == getattr(self, "_lyric_style_key", None):
            return
        self._lyric_style_key = key
        c = _theme.theme_colors(bool(self.dark_mode))
        col = (c["accent"].name() if state == "locked"
               else (c["fg"].name() if state == "on" else c["sub"].name()))
        self.btn_lyric.setStyleSheet(
            "QToolButton#barBtn { background:transparent; border:none;"
            f" color:{col}; font-size:12px;"
            f" font-weight:{'bold' if state != 'off' else 'normal'}; }}"
            "QToolButton#barBtn:hover { background:transparent;"
            f" color:{c['accent'].name()}; }}")

    def _show_eq(self):
        pw = self._player_win
        if pw is None:
            return
        try:
            pw.info.eq_panel_requested.emit()
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 打开 EQ 失败：{str(e)[:80]}")

    def set_eq_state(self, on, available=True):
        """2026-11-13（用户）：「EQ」按钮反映 EQ 是否启用（亮字 + 加粗）。

        2.0 主壳的播放条是独立造的一套按钮，1.x 信息区里那个 `refresh_eq_button()`
        只刷隐藏的旧窗按钮 —— 所以用户看到"EQ 启用后不变亮"。组合根在 EQ 状态变化时
        同时刷这两处（见 `main._sync_visible_eq_buttons`）。
        """
        self._eq_on = bool(on)
        self._eq_available = bool(available)
        btn = getattr(self, "btn_eq", None)
        if btn is None:
            return
        btn.setEnabled(self._eq_available)
        btn.setToolTip(
            ("均衡器：开（点击收起面板）" if self._eq_on else "均衡器：关（点击打开面板）")
            if self._eq_available else "均衡器：当前播放后端不支持 EQ")
        c = _theme.theme_colors(bool(self.dark_mode))
        col = (c["fg"].name() if (self._eq_on and self._eq_available)
               else c["sub"].name())
        btn.setStyleSheet(
            "QToolButton#barBtn { background:transparent; border:none; border-radius:0;"
            f" color:{col}; font-size:12px; padding:0 6px;"
            f" font-weight:{'bold' if (self._eq_on and self._eq_available) else 'normal'}; }}"
            "QToolButton#barBtn:hover { background:transparent; color:%s; }"
            "QToolButton#barBtn:pressed { background:transparent; color:%s; }"
            % (c["accent"].name(), c["accent"].name()))

    # ---------------------------------------------------------------- 音量浮层
    def _position_vol_popup(self):
        pop = getattr(self, "_vol_popup", None)
        btn = getattr(self, "_vol_anchor", None)
        if btn is None or not btn.isVisible():
            btn = getattr(self, "btn_volume", None)
        if pop is None or btn is None:
            return
        pop.adjustSize()
        pos = btn.mapTo(self, QPoint(0, 0))
        x = pos.x() + btn.width() // 2 - pop.width() // 2
        x = max(8, min(x, self.width() - pop.width() - 8))
        # 2026-11-18（用户）：整体下移 12px，底边压住按钮上沿 4px，离音量键更近
        y = pos.y() - pop.height() + 4
        if y < 8:
            y = pos.y() + btn.height() + 8
        pop.move(x, y)

    def _show_vol_popup(self, anchor=None):
        bar_ok = getattr(self, "_bar", None) is not None and self._bar.isVisible()
        now_ok = bool(self._now_active) and getattr(self, "_now_page", None) is not None \
            and self._now_page.isVisible()
        if self._mode != "full" or not (bar_ok or now_ok):
            return
        if anchor is not None:
            self._vol_anchor = anchor
        self._vol_hide_timer.stop()
        self._position_vol_popup()
        self._vol_popup.show()
        self._vol_popup.raise_()

    def _schedule_hide_vol_popup(self):
        try:
            self._vol_hide_timer.start()
        except Exception:  # noqa: BLE001
            pass

    def _hide_vol_popup(self):
        pop = getattr(self, "_vol_popup", None)
        if pop is not None:
            pop.hide()
        self._vol_anchor = None

    def _sync_seek_buffer(self, pos, dur):
        """§8.310：把引擎的"可 seek 上限"换算成进度条的缓冲层 + 钳制上限。

        引擎返回值语义见 `mpv_engine.buffer_end_ms()`：
          `None` 在线但未知 → 不画缓冲层、不钳（宁可不限制，也别把正常播放锁死）；
          `<0`   本地 / 已整首缓存 → 整条都算"已缓存"（用户：与本地音乐的未播放同色）；
          `>=0`  已缓冲到的绝对毫秒 → 画到那里，并记下 `_buf_limit` 供 seek 钳制。
        """
        eng = self._engine
        limit = None
        fn = getattr(eng, "buffer_end_ms", None) if eng is not None else None
        if fn is not None:
            try:
                limit = fn()
            except Exception:  # noqa: BLE001
                limit = None
        if dur <= 0:
            self._buf_ratio = None
            self._buf_limit = None
            self._seek_line.set_buffered(None)
            return
        if limit is None:
            self._buf_ratio = None
            self._buf_limit = None
            self._seek_line.set_buffered(None)
            return
        if limit < 0:
            self._buf_ratio = 1.0
            self._buf_limit = None            # 无需钳制
            self._seek_line.set_buffered(1.0)
            return
        self._buf_limit = int(limit)
        self._buf_ratio = max(0.0, min(1.0, float(limit) / float(dur)))
        self._seek_line.set_buffered(self._buf_ratio)

    def _on_seek_ratio(self, ratio):
        """顶部进度线松手 → 真正 seek（拖动过程只改线条，不碰解码器）。

        §8.310（用户）：**越界 seek 不许发下去**。在线流只能顺序读，拖到未缓冲区域时
        mpv 会钳到缓冲末尾并立刻 EOF → 落到"播完"分支 → 跳到下一首（用户报的 bug）。
        所以这里先按 `_buf_limit` 拦一次：超了就不 seek、原地不动，只提示一句。
        """
        eng = self._engine
        if eng is None:
            return
        try:
            dur = int(eng.duration() or 0)
            if dur <= 0:
                return
            r = max(0.0, min(1.0, float(ratio)))
            target = int(r * dur)
            # 2026-11-17（用户）：手动拖进度条时，若整首缓存已在本地 → 切缓存文件再 seek
            # （平时缓存完成不切，避免起播 1 秒被拉回 0；这里是用户主动跳转，切源可接受）
            ow = getattr(self, "_online_win", None)
            try:
                if (ow is not None and hasattr(ow, "switch_to_cached_at")
                        and bool(getattr(eng, "is_online_playing", lambda: False)())):
                    if ow.switch_to_cached_at(target):
                        # 已切成本地整首缓存：后面任意位置都能拖，进度条整条算可用
                        self._buf_limit = dur
                        self._buf_ratio = 1.0
                        try:
                            self._seek_line.set_buffered(1.0)
                        except Exception:  # noqa: BLE001
                            pass
                        return
            except Exception:  # noqa: BLE001
                pass
            limit = getattr(self, "_buf_limit", None)
            if limit is not None and target > int(limit) + 500:
                QToolTip.showText(QCursor.pos(), "该段还没缓冲好，请稍候再拖")
                return
            eng.seek(target)
            # AUD-074：暂停态节拍已降到 1Hz，seek 后临时恢复 5Hz 一拍，
            # 下一拍 `_refresh_bar` 会按暂停态重新降回 1Hz。
            try:
                self._tick.setInterval(_TICK_MS)
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 播放模式
    def _finish_nav_anim(self):
        anim = getattr(self, "_nav_anim", None)
        self._nav_anim = None
        if anim is not None:
            try:
                anim.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                anim.deleteLater()      # 频繁进出播放模式时别把动画对象一直挂在主壳上
            except Exception:  # noqa: BLE001
                pass
        ov = getattr(self, "_nav_overlay", None)
        self._nav_overlay = None
        self._nav_bg_label = None
        self._nav_ov_label = None
        if ov is not None:
            try:
                ov.hide()
                ov.deleteLater()
            except Exception:  # noqa: BLE001
                pass

    def _shot_widget(self, w):
        """抓图并铺一层主题底色。

        `QWidget.grab()` 对透明区域不会带上主壳自绘的背景，直接贴出来可能发白/发黑。
        这里先按主题底色铺底，再叠抓图 —— 滑动过程中绝不会出现白块。
        """
        try:
            shot = w.grab()
            if shot.isNull():
                return shot
            # 保留抓图的 devicePixelRatio：在 1.25x / 2x 屏幕上按**物理像素**合成，
            # 避免归一化到 1x 后动画里文字发糊。
            dpr = shot.devicePixelRatio() or 1.0
            shot.setDevicePixelRatio(1.0)
            out = QPixmap(shot.size())
            out.fill(QColor(_theme.theme_colors(bool(self.dark_mode))["bg"]))
            p = QPainter(out)
            p.drawPixmap(0, 0, shot)
            p.end()
            out.setDevicePixelRatio(dpr)
            return out
        except Exception:  # noqa: BLE001
            try:
                return w.grab()
            except Exception:  # noqa: BLE001
                return QPixmap()

    def _slide_prepare(self, rect, shot):
        """切页之前先盖一层旧内容快照，返回是否成功。

        2026-11-18（用户）：进入播放模式会先闪一下、滑出时旧画面发白。根因有两条：
          · 覆盖层是普通 QWidget，应用级 QSS 给它铺了浅色底；
          · 快照是在切换可见性之后才盖上去的，中间会露出新页面一帧。
        现在改为切页前就盖好，且容器/标签都**显式透明**；滑出时露出的区域由
        `_slide_start` 填入的新页面快照兜底，绝不会露白。
        """
        try:
            if shot is None or shot.isNull() or rect.height() <= 2:
                return False
            self._finish_nav_anim()
            # 透明裁剪容器：快照上滑时不会盖到标题栏
            clip = QWidget(self._root)
            clip.setObjectName("navSlideClip")
            clip.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            clip.setAttribute(Qt.WA_NoSystemBackground, True)
            clip.setStyleSheet("background:transparent;")
            clip.setGeometry(rect)
            clip.show()
            clip.raise_()

            # 底层：新页面快照（启动动画时填入）—— 旧画面滑走后这里就是"下面那页"
            bg = QLabel(clip)
            bg.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            bg.setStyleSheet("background:transparent;")
            bg.setGeometry(0, 0, rect.width(), rect.height())
            bg.show()

            ov = QLabel(clip)
            ov.setObjectName("navSlideOverlay")
            ov.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            ov.setStyleSheet("background:transparent;")
            ov.setPixmap(shot)
            ov.setScaledContents(True)
            ov.setGeometry(0, 0, rect.width(), rect.height())
            ov.show()
            self._nav_overlay = clip
            self._nav_bg_label = bg
            self._nav_ov_label = ov
            return True
        except Exception:  # noqa: BLE001
            self._finish_nav_anim()
            return False

    def _slide_start(self, rect, direction, back=None):
        """启动快照滑出；`back` = 新页面快照，铺在底层防止露出空白。"""
        try:
            clip = getattr(self, "_nav_overlay", None)
            ov = getattr(self, "_nav_ov_label", None)
            if clip is None or ov is None or rect.height() <= 2:
                return
            clip.raise_()          # 切页过程中的 raise 可能把它压下去，再抬一次
            bg = getattr(self, "_nav_bg_label", None)
            if bg is not None and back is not None and not back.isNull():
                bg.setPixmap(back)
                bg.setScaledContents(True)
            anim = QPropertyAnimation(ov, b"pos", self)
            anim.setDuration(_NAV_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.setStartValue(QPoint(0, 0))
            anim.setEndValue(QPoint(0, direction * rect.height()))
            anim.finished.connect(self._finish_nav_anim)
            self._nav_anim = anim
            anim.start()
        except Exception:  # noqa: BLE001
            self._finish_nav_anim()

    def _set_title_play_bg(self, play):
        """播放模式：标题栏透明，露出整窗背景（2026-11-10 用户）。

        只重刷标题栏这一小块 QSS（`_QSS_TITLE` / `_QSS_TITLE_PLAY` 只差背景），
        不触发整窗重抛光（§8.267）。
        """
        fmt = getattr(self, "_title_qss_fmt", None)
        if not isinstance(fmt, dict):
            return
        try:
            self._title_strip.setStyleSheet(
                (_QSS_TITLE_PLAY if play else _QSS_TITLE) % fmt)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 播放模式全屏
    def _sync_fs_btn(self):
        """按当前状态刷新「全屏 / 返回」按钮（图标、提示、可见性）。"""
        b = getattr(self, "btn_fs", None)
        if b is None:
            return
        name = "arrows_in" if self._now_fullscreen else "arrows_out"
        b.setIcon(QIcon(main_icon_path(name, bool(self.dark_mode))))
        b.setToolTip("返回窗口（Esc）" if self._now_fullscreen else "全屏播放")
        b.setVisible(bool(self._now_active))

    def toggle_now_fullscreen(self, on=None):
        """播放模式全屏 / 返回；`on=None` 表示切换（按钮），Esc 传 False。"""
        if not self._now_active:
            return
        target = (not self._now_fullscreen) if on is None else bool(on)
        if target == self._now_fullscreen:
            return
        self._now_fullscreen = target
        switched = True
        try:
            if target:
                self._hide_vol_popup()
                self._toggle_queue(False)
                # 2026-11-23（用户，1366×768 高 DPI）：进全屏前**记住正常尺寸/位置**。
                # 退出时只靠 `showNormal()` 在 Windows 上不可靠 —— 系统会把窗口还原成
                # 物理像素的全屏矩形，Qt 再按逻辑像素解释，看起来就比屏幕还大。
                self._pre_fs_geom = QRect(self.geometry())
                # Full 档平时是 `setFixedSize`；全屏前先放开尺寸约束，
                # 否则 Windows 上可能被"固定尺寸"夹住而铺不满屏幕。
                self.setMinimumSize(0, 0)
                self.setMaximumSize(16777215, 16777215)
                self.showFullScreen()
                # 2026-11-23（用户）：播放页按全屏尺寸放大封面/字号
                self._now_page.set_fullscreen_mode(True)
            else:
                self.showNormal()
                self._now_page.set_fullscreen_mode(False)
                self._restore_after_fullscreen()
        except Exception as e:  # noqa: BLE001
            # AUD-071：showFullScreen()/showNormal() 在远程桌面、异常 DWM 等环境下
            # 可能抛错。此前只记日志，会留下"按钮说全屏、窗口没全屏"的错位。
            # 这里回滚状态，按回滚后的模式恢复尺寸约束，再刷新按钮。
            switched = False
            self._now_fullscreen = not target
            write_log(f"[2.0] 播放模式全屏切换失败：{str(e)[:80]}")
            try:
                if self._now_fullscreen:
                    self.showFullScreen()
                    self._now_page.set_fullscreen_mode(True)
                else:
                    self.showNormal()
                    self._now_page.set_fullscreen_mode(False)
                    self._restore_after_fullscreen()
            except Exception:  # noqa: BLE001
                pass
        # 窗口尺寸变了：播放页背景按新高度重建，标题栏仍是透明覆盖在上面
        try:
            self._now_page.set_window_bg_extra(self._title_strip.height())
        except Exception:  # noqa: BLE001
            pass
        self._sync_fs_btn()
        # 2026-11-23（用户报"全屏恢复后底部有重影，移动窗口才消失"）：
        # Windows 在 showFullScreen → showNormal 后偶尔不刷新窗口底部，强制整窗
        # 失效并重画两次（立刻 + 等布局落定后），同时重建播放页背景。
        # AUD-070：进入全屏时播放页会自行重建背景（set_fullscreen_mode /
        # set_window_bg_extra），再排 0/160/420ms 三次整窗强制重绘纯属浪费；
        # 只有退出全屏才需要这套"压过 Windows 异步还原"的补画。
        if switched and not target:
            self._schedule_full_repaint()
        self.update()

    def _schedule_full_repaint(self):
        # 2026-11-23（用户复报"退出全屏后仍有主页面残留"）：Windows 的
        # showNormal 是**异步**的，宿主的还原几何可能在我们 setFixedSize 之后
        # 才落地（窗口高度会短暂/持续停在屏幕可用高度）。这里在多个时间点
        # 重新钉一次正常档尺寸，并强制整窗（含子控件）重画。
        for ms in (0, 160, 420):
            QTimer.singleShot(ms, self._force_full_repaint)
        for ms in (40, 220, 480):
            QTimer.singleShot(ms, self._settle_fullscreen_geometry)

    def _restore_after_fullscreen(self):
        """退出播放模式全屏：把窗口**尺寸与位置**显式还原到进全屏前。

        2026-11-23（用户，1366×768 高 DPI）：只 `showNormal()` + `setFixedSize()`
        在 Windows 上不可靠 —— `showNormal()` 是异步的，系统可能把窗口还原成
        **物理像素**的全屏矩形，Qt 再按逻辑像素解释，窗口就比屏幕还大（低分辨率/
        高 DPI 下最明显）。这里用进全屏前的快照重设几何，并按当前屏幕可用区钳位；
        `_settle_fullscreen_geometry` 会在几个时间点重复调用，压过晚到的系统还原。
        """
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        rect = getattr(self, "_pre_fs_geom", None)
        if rect is None or rect.width() <= 0 or rect.height() <= 0:
            w, h = self._adaptive_full_size()
            rect = QRect(self.x(), self.y(), w, h)
        rect = self._fit_rect_on_screen(QRect(rect))
        # AUD-069：延迟钉几何的定时器可能在用户已切到迷你档后才触发。非 full 档时
        # 只恢复尺寸约束，绝不 move —— 否则会把迷你窗拽回完整模式的旧坐标。
        if getattr(self, "_mode", "full") != "full":
            return
        self.setFixedSize(rect.width(), rect.height())
        self.move(rect.x(), rect.y())

    def _fit_rect_on_screen(self, rect):
        """把窗口矩形收进"它所在屏幕"的可用区域（尺寸不超、位置不越界）。"""
        scr = None
        try:
            scr = QApplication.screenAt(rect.center())
        except Exception:  # noqa: BLE001
            scr = None
        if scr is None:
            try:
                scr = self.screen() or QApplication.primaryScreen()
            except Exception:  # noqa: BLE001
                scr = None
        if scr is None:
            return rect
        try:
            a = scr.availableGeometry()
        except Exception:  # noqa: BLE001
            return rect
        w = max(200, min(int(rect.width()), int(a.width())))
        h = max(150, min(int(rect.height()), int(a.height())))
        x = max(int(a.left()), min(int(rect.x()), int(a.right()) - w + 1))
        y = max(int(a.top()), min(int(rect.y()), int(a.bottom()) - h + 1))
        return QRect(x, y, w, h)

    def _settle_fullscreen_geometry(self):
        """全屏退出后把窗口尺寸重新钉回正常档（防止还原几何覆盖 setFixedSize）。

        2026-11-23（用户复报残留）：仅重画窗口内部不够 —— DWM 的窗口表面在
        showNormal 后可能仍是全屏大小，底部那条旧画面会一直悬在窗口外。
        这里像"用鼠标拖一下窗口"那样，让窗口位置变化 1px 再回来，强制
        Windows 重新提交窗口矩形与合成表面。
        """
        if self._now_fullscreen:
            return
        # AUD-069：退出全屏后排了 40/220/480ms 三拍，期间用户可能已切到迷你档；
        # 这种情况下不能再按完整模式的快照钉几何（会把迷你窗搬走）。
        if getattr(self, "_mode", "full") != "full":
            return
        # 探针/正常退出时窗口可能已关闭：别再对失效的 HWND 施加几何/合成操作。
        # offscreen 平台的 winId 是假的，也不做 Win32 合成/挪窗（会让探针退出时崩）。
        if QApplication.platformName().lower() == "offscreen":
            return
        if not self.isVisible() or self.windowHandle() is None:
            return
        try:
            # 2026-11-23（用户，1366×768 高 DPI）：系统晚到的"全屏还原"会把几何顶回
            # 物理像素尺寸 —— 这里按进全屏前的快照**再钉一次尺寸和位置**（含屏幕内钳位）。
            self._restore_after_fullscreen()
        except Exception:  # noqa: BLE001
            pass
        try:
            g = self.geometry()
            self.move(g.x() + 1, g.y())
            self.move(g.x(), g.y())
        except Exception:  # noqa: BLE001
            pass
        try:
            import ctypes
            ctypes.windll.dwmapi.DwmFlush()
        except Exception:  # noqa: BLE001
            pass

    def _force_full_repaint(self):
        """全屏切换后强制整窗重绘（含 Win32 失效 + Qt 重画）。"""
        if QApplication.platformName().lower() == "offscreen":
            return
        if not self.isVisible() or self.windowHandle() is None:
            return
        try:
            import ctypes
            _u = ctypes.windll.user32
            hwnd = ctypes.c_void_p(int(self.winId()))
            _u.InvalidateRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.c_bool]
            _u.InvalidateRect.restype = ctypes.c_bool
            _u.UpdateWindow.argtypes = [ctypes.c_void_p]
            _u.UpdateWindow.restype = ctypes.c_bool
            _u.InvalidateRect(hwnd, None, True)
            _u.UpdateWindow(hwnd)
            # 子控件一起失效并立即重画（RDW_INVALIDATE|RDW_ALLCHILDREN|RDW_UPDATENOW）
            _u.RedrawWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                        ctypes.c_void_p, ctypes.c_uint]
            _u.RedrawWindow.restype = ctypes.c_bool
            _u.RedrawWindow(hwnd, None, None, 0x0001 | 0x0080 | 0x0100)
        except Exception:  # noqa: BLE001
            pass
        try:
            wh = self.windowHandle()
            if wh is not None:
                wh.requestUpdate()
        except Exception:  # noqa: BLE001
            pass
        page = getattr(self, "_now_page", None)
        if page is not None:
            try:
                if page.isVisible():
                    page._rebuild_bg()      # 按当前（非全屏）尺寸重建模糊底
            except Exception:  # noqa: BLE001
                pass
        for w in (self, getattr(self, "_title_strip", None), page,
                  getattr(self, "_bar", None)):
            if w is not None:
                try:
                    w.update()
                    if w.isVisible():
                        w.repaint()     # 同步重画，别等下一轮事件循环
                except Exception:  # noqa: BLE001
                    pass
        try:
            self.repaint()
        except Exception:  # noqa: BLE001
            pass

    def enter_now_playing(self, animate=True):
        """点左下角封面 → 整窗歌曲播放模式（标题栏保留，右上角出现收起按钮）。"""
        if self._now_active or getattr(self, "_mode", "full") != "full":
            return
        # §8.282（2026-11-18 用户建议）：直接截**整个主窗口**（含标题栏）做滑动层，
        # 不再只截内容区 —— 主壳自绘的背景/标题栏都在图里，不会露白或缺块。
        _rect, _shot = None, None
        if animate:
            try:
                self._toggle_queue(False)
                self._hide_vol_popup()
                _rect = self.rect()
                _shot = self._shot_widget(self)
                if not self._slide_prepare(_rect, _shot):
                    _rect, _shot = None, None
            except Exception:  # noqa: BLE001
                _rect, _shot = None, None
        else:
            self._finish_nav_anim()
        # 2026-11-20（用户报"白天模式收起动画发白"）：状态必须在**抓完旧画面之后**
        # 再翻转。`paintEvent` 会按 `_now_active` 决定画壁纸还是纯 `_root_bg`，
        # 先翻状态会让快照里出现一条与主题无关的底色带（白天最明显）。
        self._now_active = True
        # §8.281：每次进播放模式都按**当前**明暗重刷一次本页（主要是曲名/歌手/
        # 专辑的 label 颜色）。启动早期即使有一轮白天 QSS 残留，这里也会被纠正。
        try:
            self._now_page.set_theme(bool(self.dark_mode),
                                     _theme.runtime_accent(bool(self.dark_mode)))
        except Exception:  # noqa: BLE001
            pass
        self._toggle_queue(False)
        self._position_queue_drawer()
        self._hide_vol_popup()
        self._normal_view.hide()
        self._now_page.show()
        self._now_page.raise_()
        # 覆盖层保持在最上层：切换过程中只要有同步重绘，也不会露出新页面
        if _rect is not None:
            _ov = getattr(self, "_nav_overlay", None)
            if _ov is not None:
                try:
                    _ov.raise_()
                except Exception:  # noqa: BLE001
                    pass
        # 2026-11-10：背景按"整窗高"重建，标题栏透明 → 背景一直铺到窗口顶部
        try:
            self._now_page.set_window_bg_extra(self._title_strip.height())
        except Exception:  # noqa: BLE001
            pass
        self._set_title_play_bg(True)
        self.update()
        self.btn_collapse.show()
        self._sync_fs_btn()
        self._sync_now_page(self._now_state())
        if _rect is not None:
            # 新窗口快照铺在覆盖层底部：旧画面滑走后露出的是它，不会露白/错位
            _ov = getattr(self, "_nav_overlay", None)
            _back = None
            try:
                if _ov is not None:
                    _ov.hide()          # 抓图时不能把旧快照自己也拍进去
                _back = self._shot_widget(self)
            except Exception:  # noqa: BLE001
                _back = None
            finally:
                if _ov is not None:
                    _ov.show()
                    _ov.raise_()
            self._slide_start(_rect, -1, _back)

    def exit_now_playing(self, animate=True):
        """收起按钮 / Esc：回到普通播放条视图。"""
        if not self._now_active:
            return
        # 2026-11-23（用户）：全屏中退出播放模式（收起 / 切迷你）→ 先把窗口还原，
        # 否则下一个视图会停在铺满屏幕的全屏窗口里。
        if self._now_fullscreen:
            self.toggle_now_fullscreen(False)
        # §8.282：截整个主窗口做滑动层（与进入同口径）
        _rect, _shot = None, None
        if animate:
            try:
                self._hide_vol_popup()
                _rect = self.rect()
                _shot = self._shot_widget(self)
                if not self._slide_prepare(_rect, _shot):
                    _rect, _shot = None, None
            except Exception:  # noqa: BLE001
                _rect, _shot = None, None
        else:
            self._finish_nav_anim()
        # 2026-11-20：同 `enter_now_playing` —— 先抓旧画面再翻状态，否则标题栏
        # 那一条会按白天/黑夜主题落到纯色底，收起动画里就是一道白带。
        self._now_active = False
        self._toggle_queue(False)
        self._position_queue_drawer()
        self._now_page.hide()
        self._normal_view.show()
        # 覆盖层保持在最上层（show 可能把它压到新页面下面）
        if _rect is not None:
            _ov = getattr(self, "_nav_overlay", None)
            if _ov is not None:
                try:
                    _ov.raise_()
                except Exception:  # noqa: BLE001
                    pass
        # 2026-11-10：退出播放模式，标题栏恢复面板底色，背景不再铺到顶部
        try:
            self._now_page.set_window_bg_extra(0)
        except Exception:  # noqa: BLE001
            pass
        self._set_title_play_bg(False)
        self.update()
        self.btn_collapse.hide()
        self.btn_fs.hide()
        self._hide_vol_popup()
        if _rect is not None:
            # 新窗口快照铺在覆盖层底部，滑出过程不会露白
            _ov = getattr(self, "_nav_overlay", None)
            _back = None
            try:
                if _ov is not None:
                    _ov.hide()
                _back = self._shot_widget(self)
            except Exception:  # noqa: BLE001
                _back = None
            finally:
                if _ov is not None:
                    _ov.show()
                    _ov.raise_()
            self._slide_start(_rect, 1, _back)

    def _on_now_transport(self, action):
        if action == "loop":
            self._on_loop()
        elif action == "mute":
            self._on_mute()
        else:
            self._transport(action)

    def _now_state(self):
        eng = self._engine
        q = self._queue()
        try:
            playing = bool(eng.is_playing()) if eng is not None else False
        except Exception:  # noqa: BLE001
            playing = False
        try:
            pos = int(eng.position() or 0) if eng is not None else 0
            dur = int(eng.duration() or 0) if eng is not None else 0
        except Exception:  # noqa: BLE001
            pos = dur = 0
        return playing, pos, dur, q

    def _sync_now_page(self, state):
        """把当前曲目/歌词/进度同步到播放模式（5Hz，内部按变化去重）。"""
        page = getattr(self, "_now_page", None)
        if page is None:
            return
        playing, pos, dur, q = state
        album = ""
        ow = self._online_win
        if ow is not None and hasattr(ow, "current_cover_context"):
            try:
                ctx = ow.current_cover_context() or {}
                album = str(ctx.get("album") or "")
            except Exception:  # noqa: BLE001
                album = ""
        page.set_track(self._bar_title.text(), self._bar_artist.text(), album)
        lines, idx, chars = [], -1, []
        info = getattr(self._player_win, "info", None)
        if info is not None:
            try:
                lines = info.lyric_lines()
            except Exception:  # noqa: BLE001
                lines = []
            try:
                idx = info.lyric_index(pos)
            except Exception:  # noqa: BLE001
                idx = -1
            # §8.269：真逐字表（`.lrc` 里的 `[wx:]`）→ 播放模式做逐字填充
            try:
                chars = info.lyric_chars()
            except Exception:  # noqa: BLE001
                chars = []
        page.set_lyrics(lines, idx, chars)
        vol = int(getattr(q, "audio_volume", 100) if q is not None else 100)
        muted = bool(getattr(q, "audio_mute", False) if q is not None else False)
        try:
            loop_name = q.loop_icon()
            loop_label = q.loop_label()
        except Exception:  # noqa: BLE001
            loop_name, loop_label = "repeat", "列表循环"
        page.set_state(playing, pos, dur, vol, muted, loop_name, loop_label)
        # §8.310：播放模式的进度条同样画三层（未缓冲/已缓存/已播放）
        try:
            page.set_buffer(getattr(self, "_buf_ratio", None))
        except Exception:  # noqa: BLE001
            pass
        # 播放模式右下的“词 / 当前列表”开关跟随主 UI 状态
        page.set_queue_checked(self._queue_open)
        try:
            lyric_on = bool(self._player_win.desktop_lyric_on()) \
                if self._player_win is not None else False
        except Exception:  # noqa: BLE001
            lyric_on = False
        page.set_lyric_checked(lyric_on)
        # 2026-11-18（用户）：播放页「词」也按三态上色（锁定 = 强调色）
        try:
            locked = bool(self._player_win.desktop_lyric_locked()) \
                if self._player_win is not None else False
        except Exception:  # noqa: BLE001
            locked = False
        page.set_lyric_locked(locked)

    # ---------------------------------------------------------------- 刷新
    def _watch_stall(self):
        """主线程停顿探针：正常 200ms 一拍；明显超时说明有同步工作卡了 UI。"""
        now = time.perf_counter()
        gap = now - getattr(self, "_stall_last", now)
        self._stall_last = now
        if gap >= 0.35:
            write_log(f"[性能] 主线程停顿 {int(gap * 1000)}ms")

    def _refresh_bar(self):
        eng = self._engine
        if eng is None:
            return
        q = self._queue()
        try:
            playing = bool(eng.is_playing())
        except Exception:  # noqa: BLE001
            playing = False
        mode = getattr(q, "audio_loop_mode", "list") if q is not None else "list"
        vol = int(getattr(q, "audio_volume", 100) if q is not None else 100)
        muted = bool(getattr(q, "audio_mute", False) if q is not None else False)
        try:
            lyric_on = bool(self._player_win.desktop_lyric_on())
        except Exception:  # noqa: BLE001
            lyric_on = False
        if self.btn_lyric.isChecked() != lyric_on:
            self.btn_lyric.setChecked(lyric_on)
        # 2026-11-18（用户）：「词」三态配色（关 / 开 / 锁定）
        self._sync_lyric_state()
        # 用户 M5.10：曲名下方实时显示当前歌词（无歌词时留空）
        try:
            _info = getattr(self._player_win, "info", None)
            _txt = _info.lyric_text() if _info is not None else ""
        except Exception:  # noqa: BLE001
            _txt = ""
        if _txt != self._bar_lyric.text():
            self._bar_lyric.setText(_txt)
        key = (playing, mode, self.dark_mode, vol, muted)
        if self._bar_key != key:
            self._bar_key = key
            self.btn_play.setIcon(QIcon(music_icon_path(
                "pause" if playing else "play", self.dark_mode)))
            try:
                self.btn_loop.setIcon(QIcon(music_icon_path(q.loop_icon(),
                                                            self.dark_mode)))
                self.btn_loop.setToolTip(q.loop_label())
            except Exception:  # noqa: BLE001
                pass
            self._sync_volume()
            self._sync_queue_icon()

        try:
            pos = int(eng.position() or 0)
            dur = int(eng.duration() or 0)
        except Exception:  # noqa: BLE001
            pos = dur = 0
        item = getattr(q, "current_audio", None) if q is not None else None
        if dur <= 0 and item is not None and getattr(item, "duration", 0):
            dur = int(item.duration * 1000)
        # AUD-074：文本不变就不重设（QLabel.setText 同内容也会走布局路径）
        time_text = f"{format_ms(pos)} / {format_ms(dur)}"
        if time_text != getattr(self, "_bar_time_text", None):
            self._bar_time_text = time_text
            self._bar_time.setText(time_text)
        self._seek_line.set_progress(pos, dur)
        self._sync_seek_buffer(pos, dur)

        online = False
        try:
            online = bool(eng.is_online_playing())
        except Exception:  # noqa: BLE001
            online = False
        # 2026-11-30（用户）：等待音源地址/起播校验时，左下角封面显示加载指示。
        # 注意**不能**再叠加 `online` 判断：切歌时引擎先 stop，`is_online_playing()`
        # 已是 False，而 `_busy_play/_fo_pending` 仍为 True —— 正是要反馈的等待期。
        _wait = False
        try:
            _ow = getattr(self, "_online_win", None)
            _wait = bool(_ow is not None and _ow.is_loading())
        except Exception:  # noqa: BLE001
            _wait = False
        _cover_ld = getattr(self, "_cover_loading", None)
        if _cover_ld is not None:
            _cover_ld.set_loading(_wait)
            if _wait:
                # 暂停态刷新节拍是 1Hz；等待期间临时提回 5Hz，指示能立即出现
                try:
                    self._tick.setInterval(_TICK_MS)
                except Exception:  # noqa: BLE001
                    pass
        if online:
            name = ""
            artist = ""
            try:
                name = str(eng.online_title() or "")
                artist = str(eng.online_artist() or "")
            except Exception:  # noqa: BLE001
                pass
            title = name or "在线音乐"
        elif item is not None:
            title = getattr(item, "file_name", "") or "—"
            artist = "本地"
        else:
            title = "—"
            artist = "未在播放"
        if title != self._bar_title.text():
            self._bar_title.setText(title)
        if artist != self._bar_artist.text():
            self._bar_artist.setText(artist)
        # 2026-11-30：同步系统媒体面板（锁屏/音量键弹层）。本地曲名去掉扩展名，
        # “本地/未在播放”这种占位文案不往系统面板送。
        if self._smtc is not None:
            _st = title if title not in ("—", "未在播放", "在线音乐") else ""
            if _st and not online:
                _st = os.path.splitext(_st)[0]
            self._sync_smtc(_st, artist if online else "", playing, pos, dur,
                            bool(_st))
        # 托盘悬停提示跟随当前曲目（只在托盘图标可见时更新）
        if self._tray is not None and self._tray.isVisible():
            _tip = self._tray_tooltip()
            if _tip != self._tray_tip_cache:
                self._tray_tip_cache = _tip
                self._tray.setToolTip(_tip)
        # M5：迷你条与播放条共用同一份状态（只在迷你模式可见，刷新成本可忽略）
        if self._mini is not None:
            try:
                self._mini.set_state(self._bar_title.text(),
                                     self._bar_artist.text(),
                                     bool(playing), self._cover_img,
                                     volume=vol, muted=muted,
                                     # §8.292（用户）：曲名下面那行显示当前歌词
                                     lyric=_txt,
                                     # 2026-11-21（用户）：底部进度线 + 时长
                                     pos=pos, dur=dur)
            except Exception:  # noqa: BLE001
                pass
        # 播放模式实时同步（页面内部按文本/歌词签名去重）
        if self._now_active:
            try:
                self._sync_now_page((playing, pos, dur, q))
            except Exception:  # noqa: BLE001
                pass
        # 收藏 / 下载按钮跟随当前歌曲（本地歌下载置灰；收藏态实时同步）
        self._sync_bar_actions()
        # AUD-074：暂停/停止时位置不变，5Hz 刷新纯属浪费 → 降到 1Hz；
        # 恢复播放/切歌/seek 都会立即走一次本函数并恢复 5Hz。
        try:
            self._tick.setInterval(_TICK_MS if playing else 1000)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 封面 / 取色
    def set_cover_image(self, image):
        """当前曲目封面（QImage / None）。播放条显示 + 取色氛围都用它。"""
        self._cover_img = image if (image is not None and not image.isNull()) else None
        self._cover_pm = None
        if self._cover_img is not None:
            try:
                self._cover_pm = QPixmap.fromImage(self._cover_img)
            except Exception:  # noqa: BLE001
                self._cover_pm = None
        self._render_bar_cover()
        self._apply_cover_tint()
        # 2026-11-10（用户）：有歌时整窗背景 = 当前歌曲封面（与歌曲播放模式同口径）
        if self._wallpaper is not None:
            try:
                self._wallpaper.set_cover(self._cover_pm)
            except Exception:  # noqa: BLE001
                pass
        if getattr(self, "_now_page", None) is not None:
            try:
                self._now_page.set_cover(self._cover_pm)
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _rounded_pixmap(pm, size, radius=8):
        """按"填充裁切"缩放到 size×size，并裁成圆角。"""
        if pm is None or pm.isNull():
            return QPixmap()
        scaled = pm.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                           Qt.SmoothTransformation)
        x = max(0, (scaled.width() - size) // 2)
        y = max(0, (scaled.height() - size) // 2)
        scaled = scaled.copy(x, y, size, size)
        out = QPixmap(size, size)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, size, size), radius, radius)
        p.setClipPath(path)
        p.drawPixmap(0, 0, scaled)
        p.end()
        return out

    def _render_bar_cover(self):
        """播放条 84×84 封面；没有封面时回默认音乐图标。"""
        lab = getattr(self, "_bar_cover", None)
        if lab is None:
            return
        if self._cover_pm is not None and not self._cover_pm.isNull():
            lab.setPixmap(self._rounded_pixmap(self._cover_pm, 84, 8))
            return
        pm = QPixmap(main_icon_path("music_notes_plus", self.dark_mode))
        if pm.isNull():
            # AUD-073：兜底图标也取不到（精简包/被杀软隔离/误删 assets）时清空，
            # 否则 QLabel 会继续显示上一首的封面。
            lab.clear()
            return
        lab.setPixmap(pm.scaled(36, 36, Qt.KeepAspectRatio,
                                Qt.SmoothTransformation))

    # §8.304（用户）：进度线上方是页面色、下方那 3px 要跟播放条同底色。封面取色时
    # 播放条是**水平渐变**，所以这里也传同一条渐变，否则会露出一条浅色窄带。
    def _sync_seek_fill(self):
        line = getattr(self, "_seek_line", None)
        if line is None:
            return
        c = _theme.theme_colors(self.dark_mode)
        dark = bool(self.dark_mode)
        page = QColor(c["panel"])
        if _theme.wallpaper_on():
            page.setAlphaF(0.40 if dark else 0.30)
        stops = getattr(self, "_bar_stops", None)
        if stops:
            bar = (QColor(stops[0]), QColor(stops[1]))
        else:
            bar = QColor(c["panel"])
            if _theme.wallpaper_on():
                bar.setAlphaF(0.48 if dark else 0.36)
        line.set_colors(c["border"], c["accent"], page, bar,
                        buffer=self._buffer_color_for(c, dark))

    @staticmethod
    def _buffer_color_for(c, dark):
        """§8.310：缓冲层颜色 —— 由"底槽色"朝文字色混一档：暗色变浅、亮色变深。

        统一一条公式，两个主题都不用各写一份；权重压得很低（0.24~0.26），保证
        "看得出有一段已缓存"，但不会抢走已播放强调色的注意力。
        """
        tr, fg = QColor(c["border"]), QColor(c["fg"])
        w = 0.26 if dark else 0.24
        return QColor(int(round(tr.red() * (1 - w) + fg.red() * w)),
                      int(round(tr.green() * (1 - w) + fg.green() * w)),
                      int(round(tr.blue() * (1 - w) + fg.blue() * w)))

    def _apply_cover_tint(self):
        """开启"封面取色"时，给播放条铺一层低饱和渐变；关闭则恢复令牌底色。"""
        bar = getattr(self, "_bar", None)
        if bar is None:
            return
        base = getattr(self, "_bar_base_qss", "")
        on = (bool(config.cover_tint())
              and self._cover_img is not None
              and self._mode == "full"
              # 2026-11-10（用户）：铺背景图时播放条要透出背景，不再盖整条封面渐变
              and not _theme.wallpaper_on())
        if not on:
            self._bar_stops = None
            bar.setStyleSheet(base)
            self._sync_seek_fill()
            return
        try:
            c = _theme.cover_color(self._cover_img, self.dark_mode)
            start, end = _theme.tint_pair(c, self.dark_mode)
            # §8.267：基础规则（barTitle/barBtn/barCover…）必须一起带上 ——
            # 这些规则现在挂在播放条自身，只给渐变会把它们整条覆盖掉。
            # §8.304：不再画 1px 顶边（进度线已承担分隔，多一条线就是"细线"）
            bar.setStyleSheet(
                base
                + "QFrame#playerBar { background: qlineargradient("
                "x1:0, y1:0, x2:1, y2:0, "
                f"stop:0 {start.name()}, stop:1 {end.name()}); "
                "border:none; }")
            self._bar_stops = (start.name(), end.name())
        except Exception:  # noqa: BLE001
            self._bar_stops = None
            bar.setStyleSheet(base)
        self._sync_seek_fill()

    def _sync_volume(self):
        q = self._queue()
        vol = int(getattr(q, "audio_volume", 100) if q is not None else 100)
        muted = bool(getattr(q, "audio_mute", False) if q is not None else False)
        self._bar_vol.blockSignals(True)
        self._bar_vol.setValue(vol)
        self._bar_vol.blockSignals(False)
        if muted or vol <= 0:
            name = "volume_x"
        elif vol <= 33:
            name = "volume"
        elif vol <= 66:
            name = "volume_1"
        else:
            name = "volume_2"
        icon = QIcon(music_icon_path(name, self.dark_mode))
        self.btn_volume.setIcon(icon)
        self.lbl_vol.setText(f"{vol}%")

    def _sync_queue_icon(self):
        icon = QIcon(main_icon_path("list_video", self.dark_mode))
        self.btn_queue.setIcon(icon)
        self._queue_close.setIcon(QIcon(main_icon_path("window_x", self.dark_mode)))
        # 用户 2026-11-11 第 4 条：标题右侧三枚工具按钮也随明暗换黑白图标
        for _attr, _name in (("_queue_btn_add", "plus"), ("_queue_btn_remove", "minus"),
                             ("_queue_btn_clear", "trash")):
            _b = getattr(self, _attr, None)
            if _b is not None:
                _b.setIcon(QIcon(main_icon_path(_name, self.dark_mode)))

    # ---------------------------------------------------------------- 收藏 / 下载
    def _bar_current_song(self):
        """播放条按钮用的「当前歌曲」（在线 / 本地，取不到为 None）。"""
        ow = getattr(self, "_online_win", None)
        if ow is not None:
            try:
                song = ow.current_song()
            except Exception:  # noqa: BLE001
                song = None
            if song:
                return song
        # 兜底（2026-11-18）：引擎当前载入的本地曲（老本地列表恢复等场景），
        # 让收藏/下载按钮与播放条显示的曲目保持一致，而不是一直灰着。
        q = self._queue()
        item = getattr(q, "current_audio", None) if q is not None else None
        path = str(getattr(item, "file_path", "") or "") if item is not None else ""
        if not path:
            return None
        return {"__local__": path,
                "name": getattr(item, "file_name", "") or os.path.basename(path),
                "duration": int((getattr(item, "duration", 0) or 0) * 1000)}

    def _sync_bar_actions(self):
        """播放条「收藏 / 下载」按钮跟随当前歌曲与收藏状态（200ms 节拍调用）。"""
        song = self._bar_current_song()
        self._bar_song = song
        is_local = bool((song or {}).get("__local__"))
        has_key = bool(song) and (is_local or bool(
            (song or {}).get("platform") and (song or {}).get("id")))
        fav = False
        if song:
            try:
                fav = bool(self._online_win.is_favorite_song(song))
            except Exception:  # noqa: BLE001
                fav = False
        # AUD-074：歌曲/收藏/可用性没变就不再重设按钮（200ms 节拍）。
        # 主题切换时由主题刷新显式清空该键，保证图标会重取。
        song_key = None
        if song:
            song_key = (str(song.get("platform") or ""),
                        str(song.get("id") or ""),
                        str(song.get("__local__") or ""),
                        str(song.get("name") or ""))
        key = (song_key, fav, has_key, is_local)
        if key == self._bar_actions_key:
            return
        self._bar_actions_key = key
        self.btn_fav.setEnabled(has_key)
        name = "heart_off" if fav else "heart_plus"
        if getattr(self, "_fav_icon_name", None) != name:
            self._fav_icon_name = name
            self.btn_fav.setIcon(QIcon(main_icon_path(name, self.dark_mode)))
        self.btn_fav.setToolTip("取消收藏" if fav else "添加收藏")
        # 本地歌曲没有可下载的在线直链 → 置灰（用户 2026-11-18）
        # AUD-075：缺 platform/id 的在线条目同样不可下载（否则按钮可点但取不到音源）
        can_dl = has_key and not is_local
        self.btn_dl.setEnabled(can_dl)
        if song and is_local:
            self.btn_dl.setToolTip("本地歌曲无需下载")
        elif song and not has_key:
            self.btn_dl.setToolTip("该音源不支持下载")
        else:
            self.btn_dl.setToolTip("下载当前歌曲")
        # 播放页右下的同款按钮同步状态
        page = getattr(self, "_now_page", None)
        if page is not None:
            try:
                page.set_song_actions(fav, has_key, can_dl)
            except Exception:  # noqa: BLE001
                pass

    def _on_bar_favorite(self):
        song = self._bar_current_song() or getattr(self, "_bar_song", None)
        ow = getattr(self, "_online_win", None)
        if not song or ow is None:
            return
        try:
            ow.toggle_favorite_song(song)
        except Exception as e:  # noqa: BLE001
            write_log(f"[播放条] 收藏切换失败：{str(e)[:80]}")
        self._sync_bar_actions()

    def _on_bar_download(self):
        song = self._bar_current_song() or getattr(self, "_bar_song", None)
        ow = getattr(self, "_online_win", None)
        if not song or song.get("__local__") or ow is None:
            return
        try:
            ow.download_entry(song)
        except Exception as e:  # noqa: BLE001
            write_log(f"[播放条] 下载失败：{str(e)[:80]}")

    # ---------------------------------------------------------------- 下载徽标
    def _refresh_download_badge(self, *_a):
        svc = getattr(self, "_dl_svc", None)
        n = 0
        if svc is not None:
            try:
                n = int(svc.active_count())
            except Exception:  # noqa: BLE001
                n = 0
        self.btn_downloads.setText(f"下载中 {n}")
        self.btn_downloads.setVisible(n > 0)

    def _on_downloads_clicked(self):
        self._on_nav(len(_NAV) - 1)
        page = getattr(self, "_local_page", None)
        if page is not None:
            try:
                page.show_downloads()
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 打开下载页失败：{str(e)[:80]}")

    # ---------------------------------------------------------------- 主题
    def set_dark_mode(self, dark, panels=True):
        """刷新主壳主题。

        `panels=False`（§8.277 切歌）：只刷主壳/播放条/播放页，面板记脏后
        40ms 再刷**当前可见**那一块；隐藏面板等真正切过去时再补。这样"播放、
        曲名、封面、封面取色、主壳"先落地，重面板（在线音乐 836 控件）不挡路。
        """
        self.dark_mode = bool(dark)
        self._apply_theme()
        # 2026-11-13：主题变了要按新配色重刷 EQ 按钮（否则深色底上还是旧色）
        try:
            self.set_eq_state(self._eq_on, self._eq_available)
        except Exception:  # noqa: BLE001
            pass
        if panels:
            self.apply_panels_theme(visible_only=False)
        else:
            self._panels_dirty.update(self._panels)
            # §8.277：单曲切换后先让用户把"下一首/暂停"点完；连续切歌会不断
            # 重置这个单发定时器，只有停手 ≈0.9s 才会为重面板付一次 QSS 重建。
            self.schedule_panels_theme(delay_ms=900)
        self.theme_changed.emit(bool(dark))

    def refresh_wallpaper(self):
        """换一张整窗背景（主页右上角「刷新背景」/ 设置里改了图片开关）。"""
        if self._wallpaper is None:
            return
        try:
            self._wallpaper.set_theme(self.dark_mode)
            self._wallpaper.set_enabled(_theme.wallpaper_on())
            self._wallpaper.refresh()
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 刷新背景失败：{str(e)[:80]}")

    def apply_panels_theme(self, visible_only=False):
        current = None
        try:
            current = self._stack.currentWidget()
        except Exception:  # noqa: BLE001
            current = None
        for w in self._panels:
            if visible_only and w is not current:
                self._panels_dirty.add(w)
                continue
            try:
                w.set_dark_mode(self.dark_mode)
            except Exception:  # noqa: BLE001
                pass
            self._panels_dirty.discard(w)

    def schedule_panels_theme(self, delay_ms=900):
        try:
            self._panels_timer.start(int(delay_ms))
        except Exception:  # noqa: BLE001
            pass

    def _apply_panel_theme_now(self, w):
        """切到某个面板前，如果它在"切歌延后"里被记脏，先补刷一次。"""
        if w is not None and w in self._panels_dirty:
            try:
                w.set_dark_mode(self.dark_mode)
            except Exception:  # noqa: BLE001
                pass
            self._panels_dirty.discard(w)

    def fade_tint(self, old_hex, ms=500):
        """§8.277：换封面染色时，用旧色薄薄盖一层再淡出（纯色淡入淡出）。

        不抓整窗截图（那会把旧文字/旧封面一起淡出）；只在壳上盖一层
        `WA_TransparentForMouseEvents` 的纯色小窗，透明度 0.18 → 0，下面已经是
        新主题，所以观感是"颜色慢慢过去"，文字/封面不受影响。
        """
        try:
            c = QColor(str(old_hex or ""))
            if not c.isValid():
                return
            if self._tint_fade is None:
                w = QWidget(self)
                w.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                w.setAttribute(Qt.WA_NoSystemBackground, True)
                eff = QGraphicsOpacityEffect(w)
                eff.setOpacity(0.0)
                w.setGraphicsEffect(eff)
                anim = QPropertyAnimation(eff, b"opacity", self)
                anim.setDuration(int(ms))
                anim.finished.connect(w.hide)
                self._tint_fade = w
                self._tint_fade_eff = eff
                self._tint_fade_anim = anim
            w = self._tint_fade
            w.setStyleSheet(f"background:{c.name()};")
            w.setGeometry(self.rect())
            w.show()
            w.raise_()
            anim = self._tint_fade_anim
            anim.stop()
            anim.setDuration(int(ms))
            anim.setStartValue(0.18)
            anim.setEndValue(0.0)
            anim.start()
        except Exception:  # noqa: BLE001
            pass

    def _on_now_view_scale(self, _scale):
        """播放页尺寸变化 → 按新缩放比重刷它的 QSS（字号）。"""
        self._apply_now_page_qss()

    def _apply_now_page_qss(self):
        """把 `_QSS_NOW` 的空格字号按播放页 `view_scale()` 放大后套用。

        正常窗口 scale=1（维持 18/12/12/13/12px）；全屏时按页高比例放大，
        全局字体缩放（`ui_font` 包装）仍会在原始串上再乘一次用户字号比例。
        """
        fmt = getattr(self, "_now_fmt", None)
        page = getattr(self, "_now_page", None)
        if not fmt or page is None:
            return
        try:
            s = float(page.view_scale())
        except Exception:  # noqa: BLE001
            s = 1.0
        f = dict(fmt)
        f.update({
            "np_title_px": max(14, int(round(18 * s))),
            "np_meta_px": max(10, int(round(12 * s))),
            "np_time_px": max(10, int(round(12 * s))),
            "np_no_lyric_px": max(11, int(round(13 * s))),
            "np_small_px": max(9, int(round(12 * s))),
        })
        try:
            page.setStyleSheet(_QSS_NOW % f)
        except Exception:  # noqa: BLE001
            pass

    def _apply_theme(self):
        dark = self.dark_mode
        c = _theme.theme_colors(dark)
        fmt = {
            "bg": c["bg"].name(),
            # 铺背景图时面板带 alpha（标题栏/侧栏/播放条/当前列表都透出背景）
            "panel": _theme.surface_css(dark, "panel", 0.40 if dark else 0.30),
            "panel_bar": _theme.surface_css(dark, "panel", 0.48 if dark else 0.36),
            "panel_drawer": _theme.surface_css(dark, "panel", 0.72 if dark else 0.62),
            # 2026-11-18（用户）：音量浮层用半透明底色（透出下方播放条/背景）
            "panel_popup": "rgba(%d,%d,%d,0.86)" % (
                c["panel"].red(), c["panel"].green(), c["panel"].blue()),
            "fg": c["fg"].name(),
            "sub": c["sub"].name(),
            "accent": c["accent"].name(),
            "accent_hi": c["accent"].lighter(115).name(),
            "border": c["border"].name(),
            "sel": c["row_sel"].name() if dark else c["surface2"].name(),
            "hov": "rgba(255,255,255,0.08)" if dark else "rgba(0,0,0,0.06)",
            "cover": c["surface2"].name(),
            "scroll": c["scroll"].name(),
            "scroll_hover": c["scroll_hover"].name(),
        }
        # 2026-11-23（用户）：播放页字号基准（正常窗口 18/12/12/13/12px）。
        # 全屏时 `_apply_now_page_qss()` 用播放页的 view_scale 把这些值放大。
        fmt.update({
            "np_title_px": 18,
            "np_meta_px": 12,
            "np_time_px": 12,
            "np_no_lyric_px": 13,
            "np_small_px": 12,
        })
        self._now_fmt = dict(fmt)
        # §8.267：按区域设样式（每块只抛光自己那几十个控件）。原来的
        # `self.setStyleSheet(qss)` 会把在线音乐那 836 个控件一起重抛光。
        # `ui_font` 的包装会按「原始串 + 缩放比」去重，重复调用也不再重复抛光。
        # 播放模式下标题栏必须透明，露出播放页铺到窗口顶部的背景（2026-11-10 用户）
        self._title_qss_fmt = fmt
        for _w, _tpl in ((self._title_strip,
                          _QSS_TITLE_PLAY if getattr(self, "_now_active", False)
                          else _QSS_TITLE),
                         (self._sidebar, _QSS_SIDEBAR),
                         (self._bar, _QSS_BAR),
                         (self._vol_popup, _QSS_VOL),
                         (self._queue_drawer, _QSS_QUEUE),
                         (self._now_page, _QSS_NOW)):
            try:
                if _w is self._now_page:
                    self._apply_now_page_qss()
                    continue
                _qss = _tpl % fmt
                _w.setStyleSheet(_qss)
                if _w is self._bar:
                    # §8.267：封面取色的渐变会**拼在**这份基础样式后面
                    # （规则搬到播放条自身了，不能再像以前那样整条覆盖）
                    self._bar_base_qss = _qss
            except Exception:  # noqa: BLE001
                pass
        # 根框（背景 + 1px 边框）改由 paintEvent 自绘：不再挂在整窗 QSS 上
        # §8.303（用户）："我们的风格是整体主程序 UI 一种颜色" —— 关背景图时窗口底
        # 用面板那一档（与列表/侧栏/播放条同色），这样主页右栏、页面与播放条之间的
        # 空隙等"没自己画底色的地方"也不会再露出深一档的底色。
        self._root_bg = (c["bg"].name() if _theme.wallpaper_on()
                         else c["panel"].name())
        self._root_border = c["border"].name()
        # 2026-11-10（用户）：背景图跟随明暗/开关（关闭时 paintEvent 只铺背景色）
        if self._wallpaper is not None:
            try:
                self._wallpaper.set_theme(dark)
                self._wallpaper.set_enabled(_theme.wallpaper_on())
            except Exception:  # noqa: BLE001
                pass
        self.update()
        # §8.304：细条与页面/侧栏同一档面板色；线下方那 3px 跟播放条同底色
        self._sync_seek_fill()
        # §8.276：播放条曲名/歌手/歌词同样落一份调色板（QSS 首次抛光时机不稳时兜底）
        for _lbl, _col in ((getattr(self, "_bar_title", None), c["fg"]),
                           (getattr(self, "_bar_artist", None), c["sub"]),
                           (getattr(self, "_bar_lyric", None), c["sub"])):
            if _lbl is None:
                continue
            try:
                _pal = _lbl.palette()
                _pal.setColor(QPalette.WindowText, _col)
                _pal.setColor(QPalette.Text, _col)
                _lbl.setPalette(_pal)
            except Exception:  # noqa: BLE001
                pass
        if getattr(self, "_bar_vol", None) is not None:
            self._bar_vol.set_colors(c["surface2"], c["accent"])
        for name, attr in (("minimize", "btn_min"), ("x", "btn_close")):
            getattr(self, attr).setIcon(window_control_icon(name, dark))
        if getattr(self, "btn_mode", None) is not None:
            self.btn_mode.setIcon(QIcon(main_icon_path("window_restore", dark)))
        # §8.291（用户）：紧凑档播放器标题栏那枚模式按钮是 `ModeController` 事后插进去的，
        # 不在主壳的换肤列表里 —— 早上/晚上切换时这里跟着一起换图标。
        _pmb = getattr(getattr(self, "modes", None), "btn_player_mode", None)
        if _pmb is not None:
            _pmb.setIcon(QIcon(main_icon_path("window_restore", dark)))
        if getattr(self, "btn_collapse", None) is not None:
            self.btn_collapse.setIcon(QIcon(main_icon_path("chevron_down", dark)))
        # 2026-11-23（用户）：全屏/返回按钮的黑白箭头随主题切换
        self._sync_fs_btn()
        if getattr(self, "_now_page", None) is not None:
            try:
                self._now_page.set_theme(dark, c["accent"].name())
            except Exception:  # noqa: BLE001
                pass
        self._render_bar_cover()
        if getattr(self, "_cover_loading", None) is not None:
            self._cover_loading.set_accent(c["accent"])
        if self._mini is not None:
            self._mini.set_theme(dark, c["accent"].name())
        for b in (self.btn_prev, self.btn_next, self.btn_loop,
                  self.btn_volume, self.btn_play):
            name = b.property("iconName")
            if name:
                b.setIcon(QIcon(music_icon_path(name, dark)))
        # 2026-11-18：收藏 / 下载按钮走 assets/Icons，随主题重取黑白图标
        self._fav_icon_name = None
        self.btn_dl.setIcon(QIcon(main_icon_path("download", dark)))
        self._bar_key = None
        self._bar_actions_key = None
        self._sync_queue_icon()
        self._sync_volume()
        self._refresh_bar()
        self._apply_cover_tint()

    # ---------------------------------------------------------------- 宿主兼容层
    def _adaptive_full_size(self):
        """完整模式窗口的合适尺寸（Qt 逻辑像素）。

        2026-11-21（用户）：朋友 1080P 笔记本开了高 DPI 缩放，逻辑可用高度不足
        770，固定尺寸会让底部播放条超出屏幕。这里按所在屏幕的 `availableGeometry`
        收缩（四边留 12px），非高 DPI 大屏仍保持设计尺寸 1100×770。
        """
        scr = None
        try:
            scr = self.screen()
        except Exception:  # noqa: BLE001
            scr = None
        if scr is None:
            try:
                scr = QApplication.primaryScreen()
            except Exception:  # noqa: BLE001
                scr = None
        if scr is None:
            return config.UI_MAIN_W, config.UI_MAIN_H
        try:
            a = scr.availableGeometry()
            return config.ui_full_size(a.width(), a.height())
        except Exception:  # noqa: BLE001
            return config.UI_MAIN_W, config.UI_MAIN_H

    def showEvent(self, e):
        super().showEvent(e)
        # 2026-11-30：窗口可见后再注册系统媒体控件（SMTC 需要有效的顶层 HWND）。
        if not getattr(self, "_smtc_ready", False):
            self._smtc_ready = True
            QTimer.singleShot(0, self._init_smtc)
        # 2026-11-21（用户）：窗口被拖到另一块 DPI/分辨率不同的屏幕时重新量一次。
        if getattr(self, "_screen_hooked", False):
            return
        wh = self.windowHandle()
        if wh is None:
            return
        self._screen_hooked = True
        try:
            wh.screenChanged.connect(self._on_screen_changed)
        except Exception:  # noqa: BLE001
            pass

    def _on_screen_changed(self, screen=None):
        # AUD-072：播放模式全屏时换屏/DPI 变化不能按窗口档尺寸 setFixedSize，
        # 否则会把全屏窗口打回普通尺寸；全屏由系统管理，直接跳过。
        if self._now_fullscreen:
            return
        if getattr(self, "_mode", "full") != "full":
            return
        try:
            w, h = self._adaptive_full_size()
            if (w, h) != (self.width(), self.height()):
                self.setFixedSize(w, h)
            scr = screen or self.screen()
            if scr is not None:
                a = scr.availableGeometry()
                x = min(max(a.left(), self.x()), a.right() - w + 1)
                y = min(max(a.top(), self.y()), a.bottom() - h + 1)
                if (x, y) != (self.x(), self.y()):
                    self.move(x, y)
        except Exception:  # noqa: BLE001
            pass

    def fit_to_body(self):
        """回到 2.0 的默认尺寸（先切回 Full，免得在迷你档里被放大）。"""
        if self.modes is not None and self.modes.current_mode != "full":
            self.modes.set_mode("full", persist=False)
        # 2026-11-21（用户）：默认尺寸也按当前屏幕可用区域收缩，高 DPI 不裁底。
        self.setFixedSize(*self._adaptive_full_size())

    def apply_default_layout(self):
        """首次启动：按屏幕可用区域取合适尺寸并摆到屏幕中央。"""
        if self.modes is not None and self.modes.current_mode != "full":
            self.modes.set_mode("full", persist=False)
        try:
            scr = QApplication.primaryScreen()
            geo = scr.availableGeometry() if scr is not None else None
            if geo is not None:
                w, h = config.ui_full_size(geo.width(), geo.height())
            else:
                w, h = self._adaptive_full_size()
            self.setFixedSize(w, h)
            if geo is not None:
                x = max(geo.left(), geo.center().x() - w // 2)
                y = max(geo.top(), geo.center().y() - h // 2)
                x = min(x, geo.right() - w + 1)
                y = min(y, geo.bottom() - h + 1)
                self.move(x, y)
        except Exception:  # noqa: BLE001
            pass

    def restore_state(self):
        if self.modes is not None:
            try:
                if self.modes.restore():
                    return True
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 恢复界面模式失败（回退 Full）：{str(e)[:80]}")
        try:
            cfg = config.av_load_config()
            # §8.265：旧默认尺寸的存档作废一次（与 `ModeController.restore` 同口径）
            if int(cfg.get("ui2_geom_rev") or 1) < int(getattr(config, "UI_GEOM_REV", 1)):
                return False
            g = cfg.get("ui2_geom") or {}
            w = int(g.get("w") or 0)
            h = int(g.get("h") or 0)
            if w >= config.UI_FULL_MIN_W and h >= config.UI_FULL_MIN_H:
                self.setGeometry(int(g.get("x") or 0), int(g.get("y") or 0), w, h)
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def save_state(self):
        if self.modes is not None:
            try:
                self.modes.save()
                return
            except Exception as e:  # noqa: BLE001
                write_log(f"[2.0] 保存界面模式/几何失败（回退旧键）：{str(e)[:80]}")
        try:
            g = self.geometry()
            cfg = config.av_load_config()
            cfg["ui2_geom_rev"] = int(getattr(config, "UI_GEOM_REV", 1))
            cfg["ui2_geom"] = {"x": g.x(), "y": g.y(),
                               "w": g.width(), "h": g.height()}
            config.av_save_config(cfg)
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 保存窗口位置失败：{str(e)[:80]}")

    def set_topmost(self, on):
        try:
            from ui_native_topmost import native_topmost
            native_topmost(int(self.winId()), bool(on))
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 置顶失败：{str(e)[:80]}")

    def set_panel_visible(self, win, on):
        """面板显隐 → 2.0 里翻译成"切到对应侧栏页"。"""
        if not on:
            return False
        if win is self._list_win:
            self._on_nav(len(_NAV) - 1)      # 本地与下载
            return True
        if win is self._online_win:
            # 兼容层语义仍是「显示在线音乐窗」；侧栏第 0 项已换成主页，
            # 所以这里按页键取「搜索」的下标，不能写死 0。
            self._on_nav(self._nav_index("search"))
            return True
        return False

    def panel_visible(self, win):
        if win is self._list_win:
            return self._stack.currentIndex() == 1
        if win is self._online_win:
            return self._stack.currentIndex() == 0
        return False

    # ---------------------------------------------------------------- 窗口
    def _show_app_menu(self):
        """弹出旧主窗的主菜单（设置 / 音频处理工作台 / 歌词与封面搜索 / 桌面歌词 / EQ / 主题 / 关闭）。"""
        pw = self._player_win
        if pw is None:
            return
        try:
            menu = pw._build_main_menu()
        except Exception as e:  # noqa: BLE001
            write_log(f"[2.0] 主菜单构建失败：{str(e)[:80]}")
            return
        menu.exec(self.btn_app_menu.mapToGlobal(
            self.btn_app_menu.rect().bottomLeft()))

    def _on_close_clicked(self):
        cb = self.on_close_requested
        if callable(cb):
            cb()
        else:
            self.close()

    def closeEvent(self, event):
        # 2026-11-30：撤掉系统媒体会话，避免锁屏/音量面板留下“幽灵”播放器。
        try:
            if self._smtc is not None:
                self._smtc.close()
                self._smtc = None
        except Exception:  # noqa: BLE001
            pass
        # 2026-11-30：退出时收掉托盘图标（否则会在托盘里留一个点不开的图标）。
        try:
            if self._tray is not None:
                self._tray.hide()
                self._tray = None
        except Exception:  # noqa: BLE001
            pass
        try:
            self.closed.emit(self)
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and self.isMinimized():
            # 2026-11-30：系统/迷你条/播放器窗触发的“最小化”也统一收进托盘；
            # 没有托盘环境时保持普通最小化。
            if self._tray is not None or QSystemTrayIcon.isSystemTrayAvailable():
                QTimer.singleShot(0, self._minimize_to_tray)
        if event.type() == QEvent.Type.ActivationChange:
            # 用户第 2 条：失去焦点（点了别的窗口）→ 当前列表收起
            # AUD-064：模态确认框（清空列表等）出现时主窗也会失活，此时必须保持抽屉展开。
            if not self.isActiveWindow() and QApplication.activeModalWidget() is None:
                self._toggle_queue(False)
                self._hide_vol_popup()
