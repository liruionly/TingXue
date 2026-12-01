# -*- coding: utf-8 -*-
"""2.0 M5 迷你播放条（320×92）：两行 —— 上行「封面 + 曲名 / 歌词」，下行「上一首/播放/下一首/音量」。

为什么单独做一个部件而不是继续缩 `PlayerWindow`：
  · 迷你档要的是"一条"，没有标题栏、进度条、歌词、EQ；
  · `PlayerWindow` 的最小高度由内容自然高度锁死（≈350），压不到 92；
  · 迷你窗的拖动/双击/贴边语义和主壳不同：`FramelessWindow` 会把标题栏双击
    解释成"最大化"，所以迷你条**不注册为拖拽控件**，自己处理鼠标。

信号全部只发出"意图"，由 `ModeController` 接到 `MainShell` 现有播放路由
（`player_win._transport`），不直接碰引擎。
"""
from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPixmap,
)
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QSlider, QToolButton,
    QVBoxLayout, QWidget,
)

import config
from ui_info_panel import SpectrumWidget
from utils import format_ms, main_icon_path, music_icon_path, window_control_icon

try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme
# AUD-135：单行省略标签统一到公共控件
try:
    from ui_elide_label import ElideLabel
except ImportError:  # pragma: no cover
    from ui.ui_elide_label import ElideLabel

_COVER = 82
_BTN = 24
_PLAY_BTN = 30
_GAP = 8
_PAD_L = 4
_PAD_TOP = 4
_PAD_R = 8
_PAD_B = 5
_PROG_HIT = 8
_PROG_LINE = 2

# 2026-11-21（用户）：迷你条右键「频谱可视化」的可选款式（与信息区频谱同一套实现）
MINI_SPEC_STYLES = (
    ("bars", "柱状"),
    ("peak", "峰值帽"),
    ("mirror", "镜像"),
    ("curve", "曲线"),
    ("dots", "点阵"),
    # ("ring", "圆环"),   # 2026-11-21（用户）：先注释掉，菜单里不再提供
)


class _MarqueeLabel(QWidget):
    """跑马灯曲名：文字比控件宽时循环左移，否则静止居中。"""

    _TICK_MS = 30
    _GAP_PX = 24

    def __init__(self, parent=None):
        super().__init__(parent)
        scale = max(0.75, float(config.ui_font_size()) / 12.0)
        self.setFixedHeight(max(20, int(round(20 * scale))))
        self._text = ""
        self._offset = 0.0
        self._color = QColor("#e8e8e8")
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._on_tick)
        f = QFont(self.font())
        f.setPixelSize(max(1, int(round(13 * scale))))
        f.setWeight(QFont.DemiBold)
        self.setFont(f)

    def setText(self, text):
        text = str(text or "")
        # §8.292（用户）：播放条 5Hz 刷新会把同一个曲名反复 setText，之前每次都把
        # 偏移归零 → 歌名每拍回跳一次，看起来"来回晃荡"。内容没变就别动偏移。
        if text == self._text:
            return
        self._text = text
        self._offset = 0.0
        if self.isVisible() and self._needs_scroll():
            self._timer.start()
        self.update()

    def text(self):
        return self._text

    def set_text_color(self, color):
        self._color = QColor(color)
        self.update()

    def _needs_scroll(self):
        return QFontMetrics(self.font()).horizontalAdvance(self._text) > self.width()

    def showEvent(self, e):
        super().showEvent(e)
        if self._needs_scroll():
            self._timer.start()

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._needs_scroll() and self.isVisible():
            self._timer.start()
        elif not self._needs_scroll():
            self._timer.stop()
            self._offset = 0.0
        self.update()

    def _on_tick(self):
        if not self._needs_scroll():
            self._timer.stop()
            return
        self._offset += 1.0
        tw = QFontMetrics(self.font()).horizontalAdvance(self._text)
        if self._offset >= tw + self._GAP_PX:
            self._offset = 0.0
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self._color)
        p.setClipRect(self.rect())
        fm = QFontMetrics(self.font())
        y = (self.height() - fm.height()) // 2 + fm.ascent()
        tw = fm.horizontalAdvance(self._text)
        if tw <= self.width():
            p.drawText(0, y, self._text)
            return
        x = -self._offset
        while x < self.width():
            p.drawText(int(x), y, self._text)
            x += tw + self._GAP_PX


class _MiniProgress(QWidget):
    """2026-11-21（用户）：迷你条底部整宽细进度线（强调色，可点击/拖动调整进度）。"""

    seek_requested = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self._ratio = 0.0
        self._dragging = False
        self._track = QColor(90, 90, 96)
        self._accent = QColor("#4FC3F7")

    def set_colors(self, track, accent):
        self._track = QColor(track)
        self._accent = QColor(accent)
        self.update()

    def set_progress(self, pos, dur):
        if self._dragging:
            return
        try:
            r = (float(pos) / float(dur)) if dur else 0.0
        except Exception:  # noqa: BLE001
            r = 0.0
        r = max(0.0, min(1.0, r))
        if abs(r - self._ratio) > 0.0005:
            self._ratio = r
            self.update()

    def _at(self, x):
        return max(0.0, min(1.0, float(x) / max(1, self.width())))

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)
        self._dragging = True
        self._ratio = self._at(e.position().x())
        self.update()
        e.accept()

    def mouseMoveEvent(self, e):
        if not self._dragging:
            return super().mouseMoveEvent(e)
        self._ratio = self._at(e.position().x())
        self.update()

    def mouseReleaseEvent(self, e):
        if not self._dragging:
            return super().mouseReleaseEvent(e)
        self._dragging = False
        self._ratio = self._at(e.position().x())
        self.update()
        self.seek_requested.emit(self._ratio)

    def paintEvent(self, _e):
        p = QPainter(self)
        h = _PROG_LINE
        y = max(0, self.height() - h)
        p.fillRect(0, y, self.width(), h, self._track)
        fw = int(self.width() * self._ratio)
        if fw > 0:
            p.fillRect(0, y, fw, h, self._accent)


class MiniBar(QWidget):
    """320×92 迷你条。只在 `MainShell` 的迷你模式显示。"""

    prev_requested = Signal()
    play_pause_requested = Signal()
    next_requested = Signal()
    full_requested = Signal()          # 双击
    menu_requested = Signal(object)    # QPoint（全局坐标）
    volume_changed = Signal(int)       # 音量浮层拖动/点击
    mute_requested = Signal()          # 点击音量图标 = 静音开关（与主窗口一致）
    minimize_requested = Signal()      # 2026-11-20（用户）：右上角「最小化」
    close_requested = Signal()         # 2026-11-20（用户）：右上角「X」
    seek_requested = Signal(float)     # 2026-11-21（用户）：底部进度线点击/拖动

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("miniBar")
        self.dark_mode = config.DARK_MODE_DEFAULT
        self._accent = "#4FC3F7"
        self._cover_pm = None
        self._volume = 100
        self._muted = False
        self._drag_from = None
        self._drag_win_pos = None
        self._meter = None
        self._spec_style = self._load_spec_style()
        self._spec_on = self._spec_style != "off"
        self._build_ui()
        self.set_theme(self.dark_mode, _theme.runtime_accent(self.dark_mode))
        self._spec_timer = QTimer(self)
        self._spec_timer.setInterval(50)
        self._spec_timer.timeout.connect(self._tick_spectrum)
        self._spec_timer.start()

    @staticmethod
    def _load_spec_style():
        valid = {k for k, _n in MINI_SPEC_STYLES} | {"off"}
        try:
            st = str(config.av_load_config().get("mini_spec_style") or "bars")
        except Exception:  # noqa: BLE001
            st = "bars"
        return st if st in valid else "bars"

    # ---------------------------------------------------------------- UI
    def _build_ui(self):
        """2026-11-21（用户）：封面撑满整条，右侧叠加频谱，底部整宽细进度线。"""
        # 频谱是纯视觉覆盖层：不参与布局、不吃鼠标、压在文字/按钮之下
        self._spectrum = SpectrumWidget(self)
        self._spectrum.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._spectrum.set_bg(QColor(0, 0, 0, 0))
        self._spectrum.set_style(self._spec_style if self._spec_on else "bars")
        self._spectrum.setVisible(self._spec_on)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(_PAD_L, _PAD_TOP, _PAD_R, _PAD_B)
        lay.setSpacing(_GAP)

        self._cover = QLabel()
        self._cover.setObjectName("miniCover")
        self._cover.setFixedSize(_COVER, _COVER)
        self._cover.setAlignment(Qt.AlignCenter)
        self._cover.setScaledContents(False)
        lay.addWidget(self._cover, 0, Qt.AlignTop)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(1)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(2)
        self._title = _MarqueeLabel()
        head.addWidget(self._title, 1)
        # 2026-11-20（用户）：右上角「最小化 / X」
        self.btn_min = self._win_button("minimize", "最小化")
        self.btn_min.clicked.connect(self.minimize_requested.emit)
        head.addWidget(self.btn_min, 0, Qt.AlignTop)
        self.btn_close = self._win_button("x", "关闭")
        self.btn_close.clicked.connect(self.close_requested.emit)
        head.addWidget(self.btn_close, 0, Qt.AlignTop)
        right.addLayout(head)

        # §8.292（用户）：曲名下面一行放**当前歌词**（没有歌词时退回歌手/来源）
        _scale = max(0.75, float(config.ui_font_size()) / 12.0)
        self._sub = ElideLabel(
            font_px=max(1, int(round(10 * _scale))),
            fixed_height=max(14, int(round(14 * _scale))),
            color="#b8b8c2", hide_when_empty=True)
        right.addWidget(self._sub)
        right.addStretch(1)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addStretch(1)
        self.btn_prev = self._button("skip_back", "上一首", _BTN)
        self.btn_prev.clicked.connect(self.prev_requested.emit)
        row.addWidget(self.btn_prev)

        self.btn_play = self._button("play", "播放 / 暂停", _PLAY_BTN, play=True)
        self.btn_play.clicked.connect(self.play_pause_requested.emit)
        row.addWidget(self.btn_play)

        self.btn_next = self._button("skip_forward", "下一首", _BTN)
        self.btn_next.clicked.connect(self.next_requested.emit)
        row.addWidget(self.btn_next)

        # §8.292（用户）：悬停弹音量条、点击 = 静音（与主窗口音量键同一套操作）
        self.btn_volume = self._button("volume_2", "音量", _BTN)
        self.btn_volume.clicked.connect(self._on_volume_click)
        self.btn_volume.installEventFilter(self)
        row.addWidget(self.btn_volume)
        # 2026-11-21（用户）：音量右侧显示「当前时长 / 最大时长」
        self._time = QLabel("00:00 / 00:00")
        self._time.setObjectName("miniTime")
        self._time.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._time.setMinimumWidth(70)
        row.addWidget(self._time)
        row.addStretch(1)
        right.addLayout(row)
        lay.addLayout(right, 1)

        self._progress = _MiniProgress(self)
        self._progress.seek_requested.connect(self.seek_requested.emit)
        self._spectrum.lower()
        self._progress.raise_()
        self._build_volume_popup()
        # 鼠标从按钮移到浮层要有几百毫秒缓冲，否则鼠标扫过按钮就会闪一下
        self._vol_hide_timer = QTimer(self)
        self._vol_hide_timer.setSingleShot(True)
        self._vol_hide_timer.setInterval(260)
        self._vol_hide_timer.timeout.connect(self._maybe_hide_volume_popup)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout_overlays()

    def _layout_overlays(self):
        """频谱铺满封面右侧、进度线上方的整块区域；进度线贴着下边框内侧。"""
        try:
            self._progress.setGeometry(
                1, max(0, self.height() - 1 - _PROG_HIT),
                max(0, self.width() - 2), _PROG_HIT)
            x = _PAD_L + _COVER
            y = 1
            bottom = self._progress.y() + (_PROG_HIT - _PROG_LINE)
            self._spectrum.setGeometry(
                x, y, max(0, self.width() - x - 1), max(0, bottom - y))
            self._spectrum.lower()
            self._progress.raise_()
            # 进度条的点击热区有 8px 高，压在按钮/封面底部会抢点击 ——
            # 把这些控件重新抬到它上面（可见的进度线仍在最底部）。
            for w in (self._cover, self._time, self.btn_prev, self.btn_play,
                      self.btn_next, self.btn_volume, self.btn_min, self.btn_close):
                w.raise_()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 频谱
    def set_meter(self, meter):
        """主壳把 `ListMeter` 交给迷你条（与播放页/紧凑信息区同一数据源）。"""
        self._meter = meter

    def _tick_spectrum(self):
        if not self._spec_on or not self.isVisible():
            return
        bands = []
        meter = self._meter
        if meter is not None:
            try:
                bands = list(getattr(meter, "bands", []) or [])
            except Exception:  # noqa: BLE001
                bands = []
        try:
            self._spectrum.set_bands(bands)
        except Exception:  # noqa: BLE001
            pass

    def spectrum_style(self):
        return self._spec_style

    def set_spectrum_style(self, key):
        """2026-11-21（用户）：关闭 / 柱状 / 峰值帽 / 镜像 / 曲线 / 点阵 / 圆环。"""
        valid = {k for k, _n in MINI_SPEC_STYLES}
        if key == "off":
            self._spec_style = "off"
            self._spec_on = False
            self._spectrum.hide()
        elif key in valid:
            self._spec_style = key
            self._spec_on = True
            self._spectrum.set_style(key)
            self._spectrum.show()
            self._spectrum.lower()
        else:
            return
        try:
            cfg = config.av_load_config()
            cfg["mini_spec_style"] = self._spec_style
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass

    def eventFilter(self, obj, event):
        et = event.type()
        if obj is self.btn_volume:
            if et == QEvent.Enter:
                self._vol_hide_timer.stop()
                self._show_volume_popup()
            elif et == QEvent.Leave:
                self._vol_hide_timer.start()
        elif obj is self._vol_pop:
            # 浮层里的子控件（滑块/数值）会先收 Enter，浮层自己只会收到 Leave ——
            # 所以这里不做"立刻隐藏"，统一交给定时器按全局光标位置判一次。
            if et == QEvent.Enter:
                self._vol_hide_timer.stop()
            elif et == QEvent.Leave:
                self._vol_hide_timer.start()
        return super().eventFilter(obj, event)

    def _maybe_hide_volume_popup(self):
        """光标已经离开按钮和浮层才收起来（含停在滑块上拖动的场景）。"""
        if not self._vol_pop.isVisible():
            return
        p = QCursor.pos()
        for w in (self.btn_volume, self._vol_pop):
            try:
                if w.rect().contains(w.mapFromGlobal(p)):
                    self._vol_hide_timer.start()   # 还在里面，再等一轮
                    return
            except Exception:  # noqa: BLE001
                pass
        self._vol_pop.hide()

    def _on_volume_click(self):
        """点击音量图标 = 静音开关（调音量走悬停浮层，与主窗口同一套手感）。"""
        self._muted = not bool(self._muted)
        if not self._muted and self._volume <= 0:
            self._volume = 100        # 从 0 取消静音时给个能听见的音量
        self._sync_volume_ui()
        self.mute_requested.emit()

    def hideEvent(self, e):
        try:
            self._vol_pop.hide()
        except Exception:  # noqa: BLE001
            pass
        super().hideEvent(e)

    def _build_volume_popup(self):
        """音量浮层（顶层 Qt.Popup：迷你窗只有 320×92，子控件会被窗口裁掉）。"""
        self._vol_pop = QFrame(None, Qt.Popup | Qt.FramelessWindowHint)
        self._vol_pop.setObjectName("miniVolPopup")
        self._vol_pop.setAttribute(Qt.WA_StyledBackground, True)
        vl = QVBoxLayout(self._vol_pop)
        vl.setContentsMargins(10, 8, 10, 8)
        vl.setSpacing(4)
        self._vol_lab = QLabel("100%")
        self._vol_lab.setObjectName("miniVolValue")
        self._vol_lab.setAlignment(Qt.AlignCenter)
        vl.addWidget(self._vol_lab, 0, Qt.AlignHCenter)
        self._vol_slider = QSlider(Qt.Vertical)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setValue(self._volume)
        self._vol_slider.setFixedSize(24, 96)
        self._vol_slider.valueChanged.connect(self._on_vol_slider)
        vl.addWidget(self._vol_slider, 0, Qt.AlignHCenter)
        self._vol_pop.installEventFilter(self)

    def _on_vol_slider(self, v):
        self._volume = int(v)
        self._vol_lab.setText(f"{self._volume}%")
        self._update_volume_icon()
        self.volume_changed.emit(self._volume)

    def _sync_volume_ui(self):
        self._vol_slider.blockSignals(True)
        self._vol_slider.setValue(int(self._volume))
        self._vol_slider.blockSignals(False)
        self._vol_lab.setText(f"{self._volume}%")
        self._update_volume_icon()

    def _update_volume_icon(self):
        if self._muted or self._volume <= 0:
            name = "volume_x"
        elif self._volume <= 33:
            name = "volume"
        elif self._volume <= 66:
            name = "volume_1"
        else:
            name = "volume_2"
        self.btn_volume.setProperty("iconName", name)
        self.btn_volume.setIcon(QIcon(music_icon_path(name, self.dark_mode)))
        self.btn_volume.setToolTip(
            "静音" if (self._muted or self._volume <= 0) else f"音量 {self._volume}%")

    def _show_volume_popup(self):
        pop = self._vol_pop
        pop.adjustSize()
        g = self.btn_volume.mapToGlobal(QPoint(0, 0))
        scr = QApplication.screenAt(g) or QApplication.primaryScreen()
        a = scr.availableGeometry() if scr is not None else self.geometry()
        x = g.x() + self.btn_volume.width() // 2 - pop.width() // 2
        x = max(a.left() + 4, min(x, a.right() - pop.width() - 4))
        y = g.y() - pop.height() - 6
        if y < a.top() + 4:
            y = g.y() + self.btn_volume.height() + 6
        self._sync_volume_ui()
        pop.move(x, y)
        pop.show()
        pop.raise_()

    def _button(self, icon_name, tip, size, play=False):
        b = QToolButton()
        b.setObjectName("miniPlay" if play else "miniBtn")
        b.setFixedSize(size, size)
        b.setIconSize(QSize(int(size * 0.58), int(size * 0.58)))
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.setProperty("iconName", icon_name)
        return b

    def _win_button(self, name, tip):
        """2026-11-20（用户）：迷你条右上角的窗口控制键（与标题栏同一套图标）。"""
        b = QToolButton()
        b.setObjectName("miniWinBtn")
        b.setFixedSize(20, 20)
        b.setIconSize(QSize(12, 12))
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.setProperty("iconName", name)
        b.setIcon(window_control_icon(name, self.dark_mode))
        return b

    # ---------------------------------------------------------------- 主题
    def set_theme(self, dark, accent=None):
        self.dark_mode = bool(dark)
        self._accent = str(accent or _theme.runtime_accent(self.dark_mode))
        c = _theme.theme_colors(self.dark_mode)
        self.setStyleSheet(
            "QWidget#miniBar { background:%(panel)s; border:1px solid %(border)s;"
            " border-radius:12px; }"
            "QLabel#miniCover { background:%(cover)s; border:1px solid %(border)s;"
            " border-radius:8px; }"
            "QToolButton#miniBtn { background:transparent; border:none;"
            " border-radius:0; }"
            "QToolButton#miniBtn:hover { background:transparent; }"
            "QToolButton#miniPlay { background:transparent; border:none;"
            " border-radius:0; }"
            "QToolButton#miniPlay:hover { background:transparent; }"
            "QToolButton#miniWinBtn { background:transparent; border:none;"
            " border-radius:4px; }"
            "QToolButton#miniWinBtn:hover { background:%(hov)s; }"
            # 2026-11-21（用户）：音量右侧的「当前 / 总时长」
            "QLabel#miniTime { color:%(sub)s; font-size:10px; }"
            # 音量浮层（顶层 Qt.Popup）
            "QFrame#miniVolPopup { background:%(panel)s; border:1px solid %(border)s;"
            " border-radius:8px; }"
            "QLabel#miniVolValue { color:%(sub)s; font-size:11px; }"
            "QSlider::groove:vertical { width:6px; background:%(cover)s;"
            " border-radius:3px; }"
            # §8.294（用户）：竖向滑块的 `sub-page` 是**手柄上方**那半段 ——
            # 原先涂成强调色，结果是"上面接近 100% 的部分是填充色、下面反而空着"。
            # 填充色改到 `add-page`（手柄下方 = 已走过的那段），上方保持未填充色。
            "QSlider::sub-page:vertical { background:%(cover)s; border-radius:3px; }"
            "QSlider::add-page:vertical { background:%(accent)s; border-radius:3px; }"
            "QSlider::handle:vertical { width:12px; height:12px; margin:0 -4px;"
            " background:%(accent)s; border-radius:6px; }"
            % {"panel": c["surface"].name(), "border": c["border"].name(),
               "sub": c["sub"].name(), "cover": c["surface2"].name(),
               "accent": c["accent"].name(),
               "hov": "rgba(255,255,255,0.10)" if self.dark_mode else "rgba(0,0,0,0.06)"})
        self._title.set_text_color(c["fg"])
        self._sub.set_text_color(c["sub"])
        # 2026-11-21（用户）：频谱是**动态中性覆盖层** —— 跟随当前面板底色
        # （面板会被封面取色染色）：亮底用近黑、暗底用近白，保证任何封面下都看得清；
        # 与播放页频谱同一套"按背景亮度取反色"的思路，不是固定色。
        try:
            panel = QColor(c["surface"])
            light_bg = panel.lightnessF() >= 0.5
            col = QColor(14, 16, 20) if light_bg else QColor(240, 243, 248)
            self._spectrum.set_color(col)
            self._spectrum.set_color_hi("")
            self._spectrum.set_bg(QColor(0, 0, 0, 0))
            self._spectrum.set_alpha_scale(0.40)
            self._progress.set_colors(c["border"], QColor(self._accent))
        except Exception:  # noqa: BLE001
            pass
        for b in (self.btn_prev, self.btn_next, self.btn_play, self.btn_volume):
            name = b.property("iconName")
            if name:
                b.setIcon(QIcon(music_icon_path(name, self.dark_mode)))
        for b in (self.btn_min, self.btn_close):
            name = b.property("iconName")
            if name:
                b.setIcon(window_control_icon(str(name), self.dark_mode))
        if hasattr(self, "_vol_pop"):
            self._vol_pop.setStyleSheet(self.styleSheet())
        self._render_cover()

    # ---------------------------------------------------------------- 状态
    def set_state(self, title, artist, playing, cover=None, volume=None, muted=False,
                  lyric=None, pos=None, dur=None):
        """`cover` 接受 QPixmap / QImage / None；`volume` 传了才同步音量图标/浮层。

        `lyric`（§8.292）：当前歌词行；有就显示在曲名下面，没有则显示 `artist`。
        `pos` / `dur`（2026-11-21 用户）：底部进度线与音量右侧的时长文本。
        """
        self._title.setText(title or "—")
        _sub = str(lyric or "").strip() or str(artist or "")
        self._sub.setText(_sub)
        if pos is not None or dur is not None:
            try:
                _p = int(pos or 0)
                _d = int(dur or 0)
            except Exception:  # noqa: BLE001
                _p = _d = 0
            _txt = f"{format_ms(_p)} / {format_ms(_d)}"
            if _txt != self._time.text():
                self._time.setText(_txt)
            self._progress.set_progress(_p, _d)
        if volume is not None:
            try:
                self._volume = max(0, min(100, int(volume)))
            except Exception:  # noqa: BLE001
                self._volume = 100
            self._muted = bool(muted)
            self._sync_volume_ui()
        # 先用 cacheKey 判重，再决定要不要 QPixmap.fromImage —— 播放条 5Hz 刷新，
        # 每拍都转换一张 500×500 封面会白烧 CPU。
        key = None
        if cover is not None:
            try:
                key = ("pm" if isinstance(cover, QPixmap) else "img",
                       cover.cacheKey())
            except Exception:  # noqa: BLE001
                key = None
        if key != getattr(self, "_cover_key", None):
            self._cover_key = key
            pm = None
            if cover is not None:
                try:
                    pm = (cover if isinstance(cover, QPixmap)
                          else QPixmap.fromImage(cover))
                except Exception:  # noqa: BLE001
                    pm = None
            self._cover_pm = pm
            self._render_cover()
        want = "pause" if playing else "play"
        if self.btn_play.property("iconName") != want:
            self.btn_play.setProperty("iconName", want)
            self.btn_play.setIcon(QIcon(music_icon_path(want, self.dark_mode)))

    def _render_cover(self):
        pm = self._cover_pm
        if pm is None or pm.isNull():
            self._cover.setPixmap(QPixmap())
            icon = QIcon(main_icon_path("music_notes_plus", self.dark_mode))
            self._cover.setPixmap(icon.pixmap(_COVER - 12, _COVER - 12))
            return
        scaled = pm.scaled(_COVER, _COVER, Qt.KeepAspectRatioByExpanding,
                           Qt.SmoothTransformation)
        x = max(0, (scaled.width() - _COVER) // 2)
        y = max(0, (scaled.height() - _COVER) // 2)
        scaled = scaled.copy(QRect(x, y, _COVER, _COVER))
        rounded = QPixmap(_COVER, _COVER)
        rounded.fill(Qt.transparent)
        p = QPainter(rounded)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, _COVER, _COVER), 8, 8)
        p.setClipPath(path)
        p.drawPixmap(0, 0, scaled)
        p.end()
        self._cover.setPixmap(rounded)

    # ---------------------------------------------------------------- 拖动 / 双击 / 右键
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_from = e.globalPosition().toPoint()
            self._drag_win_pos = self.window().pos()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_from is not None and (e.buttons() & Qt.LeftButton):
            delta = e.globalPosition().toPoint() - self._drag_from
            self.window().move(self._drag_win_pos + delta)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._drag_from is not None:
            self._drag_from = None
            self._drag_win_pos = None
            self.snap_to_screen()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.full_requested.emit()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def contextMenuEvent(self, e):
        self.menu_requested.emit(e.globalPos())
        e.accept()

    def snap_to_screen(self):
        """四边距离 < `config.UI_SNAP_PX` 时贴边（用户口径）。"""
        win = self.window()
        g = QRect(win.x(), win.y(), win.width(), win.height())
        scr = QApplication.screenAt(g.center()) or QApplication.primaryScreen()
        if scr is None:
            return
        a = scr.availableGeometry()
        snap = int(getattr(config, "UI_SNAP_PX", 12) or 12)
        x, y = g.x(), g.y()
        if abs(x - a.left()) < snap:
            x = a.left()
        elif abs(a.right() - (x + g.width() - 1)) < snap:
            x = a.right() - g.width() + 1
        if abs(y - a.top()) < snap:
            y = a.top()
        elif abs(a.bottom() - (y + g.height() - 1)) < snap:
            y = a.bottom() - g.height() + 1
        if x != g.x() or y != g.y():
            win.move(x, y)
