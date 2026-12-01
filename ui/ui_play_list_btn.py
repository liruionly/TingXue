# -*- coding: utf-8 -*-
"""「▶播放此列表」按钮（2026-11-23 用户）。

用户要求：
  · 所有「播放此列表」按钮的文本改成「▶播放此列表」；
  · 开头用图标库里的 `play_black/play_white` 图标（跟随明暗主题），
    字号比按钮主字号小一号，且不加粗；
  · 鼠标移上去用强调色高亮。

QPushButton 的 `text()` 只能一种字号，所以这里把内容**自己画**：
  · 先让 `super().paintEvent()` 画 QSS 的透明底/边框（此时 text 为空）；
  · 再画 play 图标 + 正文，横排居中；悬停时图标染色、正文换强调色。
正文的常态颜色取 QSS 的 `color`（实测会落到 `QPalette.ButtonText`），
所以换主题时不用额外同步；强调色与图标黑白版本由页面在主题切换时调用
`set_hover_color()` / `set_icon_dark()` 更新。
"""
from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QPushButton

_DEFAULT_ACCENT = "#4FC3F7"
_ICON = 16          # play 图标显示边长（逻辑像素）
_GAP = 5            # 图标与正文间距
_PAD_X = 16


class PlayListButton(QPushButton):
    """带 play 图标前缀的整单播放按钮。"""

    def __init__(self, text="播放此列表", parent=None):
        super().__init__("", parent)
        self._label = str(text or "")
        self._accent = QColor(_DEFAULT_ACCENT)
        self._hover = False
        self._icon = None
        self._icon_dark = None
        self._icon_hover = None
        self._icon_tried = set()
        self.setAccessibleName(self._label)
        self.setCursor(Qt.PointingHandCursor)

    # ---------------------------------------------------------------- 对外
    def set_hover_color(self, color):
        """悬停高亮色（页面在切主题时调用）。"""
        c = QColor(color)
        if c.isValid():
            self._accent = c
            self._icon_hover = None
            if self._hover:
                self.update()

    def set_icon_dark(self, dark):
        """切 play 图标的黑/白版本（页面在切主题时调用）。"""
        dark = bool(dark)
        if self._icon is not None and self._icon_dark == dark:
            return
        if self._icon is None and dark in self._icon_tried:
            return                      # 加载失败过就别每帧重试磁盘
        self._icon_tried.add(dark)
        try:
            try:
                from utils import music_icon_path
            except ImportError:  # pragma: no cover
                from core.utils import music_icon_path
            pm = QPixmap(music_icon_path("play", dark))
            if not pm.isNull():
                self._icon = pm
                self._icon_dark = dark
                self._icon_hover = None
                self.update()
        except Exception:  # noqa: BLE001
            pass

    def sizeHint(self):                  # noqa: N802（Qt 命名）
        w = (_ICON + _GAP
             + QFontMetrics(self._label_font()).horizontalAdvance(self._label)
             + _PAD_X)
        return QSize(w, max(28, self.fontMetrics().height() + 10))

    def minimumSizeHint(self):           # noqa: N802（Qt 命名）
        return self.sizeHint()

    # ---------------------------------------------------------------- 悬停
    def enterEvent(self, e):             # noqa: N802（Qt 命名）
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):             # noqa: N802（Qt 命名）
        self._hover = False
        self.update()
        super().leaveEvent(e)

    # ---------------------------------------------------------------- 字体
    def _base_px(self):
        px = int(self.font().pixelSize())
        if px <= 0:
            px = int(self.font().pointSize())
        return max(9, px if px > 0 else 14)

    def _label_font(self):
        """正文：比按钮字号小两号（当前 14 → 12px），且不加粗。"""
        f = QFont(self.font())
        f.setPixelSize(max(8, self._base_px() - 2))
        f.setWeight(QFont.Weight.Normal)
        return f

    def _fallback_font(self):
        """图标缺失时的三角兜底：比按钮字号大两号。"""
        f = QFont(self.font())
        f.setPixelSize(self._base_px() + 2)
        return f

    # ---------------------------------------------------------------- 绘制
    def _tinted_icon(self):
        """悬停时的强调色图标（SourceIn 只染色，保留原图透明度）。"""
        if self._icon is None:
            return None
        if self._icon_hover is not None:
            return self._icon_hover
        pm = QPixmap(self._icon.size())
        pm.setDevicePixelRatio(self._icon.devicePixelRatio())
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.drawPixmap(0, 0, self._icon)
        p.setCompositionMode(QPainter.CompositionMode_SourceIn)
        p.fillRect(pm.rect(), self._accent)
        p.end()
        self._icon_hover = pm
        return pm

    def paintEvent(self, e):             # noqa: N802（Qt 命名）
        super().paintEvent(e)            # QSS：透明底/边框（文字为空）
        if self._icon is None:
            self.set_icon_dark(True if self._icon_dark is None else self._icon_dark)
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        fl = self._label_font()
        ml = QFontMetrics(fl)
        wl = ml.horizontalAdvance(self._label)
        x = (self.width() - (_ICON + _GAP + wl)) / 2.0
        color = (self._accent if self._hover
                 else self.palette().color(QPalette.ButtonText))
        # 图标：常态黑/白原图，悬停换强调色染色版；没有图标则退回「▶」文字
        icon = self._tinted_icon() if self._hover else self._icon
        if icon is not None:
            iy = (self.height() - _ICON) / 2.0
            p.drawPixmap(int(x), int(iy), _ICON, _ICON, icon)
        else:
            ft = self._fallback_font()
            mt = QFontMetrics(ft)
            yt = (self.height() + mt.ascent() - mt.descent()) / 2.0
            p.setFont(ft)
            p.setPen(color)
            p.drawText(QPointF(x, yt), "▶")
        # 正文：小两号、常规字重
        yl = (self.height() + ml.ascent() - ml.descent()) / 2.0
        p.setFont(fl)
        p.setPen(color)
        p.drawText(QPointF(x + _ICON + _GAP, yl), self._label)
