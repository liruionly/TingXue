# -*- coding: utf-8 -*-
"""音频工作台：单页多轨（一轨一文件）。

2026-11-26（用户 v2 方案）：
· 加一轨直接导出=格式转换；设起止=剪辑；多轨=混音；选中轨右键=分离；
· 不做分割/多片段/效果器/包络/波形缩放/撤销栈/工程文件；
· 最多 MAX_TRACKS 轨，试听近似同步，导出采样级精确。
"""
import os
import re
import threading
import time

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal
from PySide6.QtGui import (
    QDragEnterEvent, QDropEvent, QFont, QFontMetrics, QIcon,
)
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QProgressBar, QPushButton,
    QSlider, QToolButton, QVBoxLayout, QWidget,
)

import config

try:
    from core import multitrack as mt
except ImportError:  # pragma: no cover
    import multitrack as mt  # type: ignore

try:
    from core.multitrack import Track, MAX_TRACKS
except ImportError:  # pragma: no cover
    from multitrack import Track, MAX_TRACKS  # type: ignore

try:
    from core.stem_mixer_player import MultiTrackPlayer
except ImportError:  # pragma: no cover
    from stem_mixer_player import MultiTrackPlayer  # type: ignore

try:
    from core import stem_separator
except ImportError:  # pragma: no cover
    import stem_separator  # type: ignore

try:
    from editor import audio_editor as _audio_editor
except ImportError:  # pragma: no cover
    try:
        import audio_editor as _audio_editor  # type: ignore
    except ImportError:
        _audio_editor = None

try:
    from ui.ui_frameless_dialog import FramelessDialog
except ImportError:  # pragma: no cover
    from ui_frameless_dialog import FramelessDialog  # type: ignore

try:
    from ui.ui_frameless_msgbox import FramelessMessageBox
except ImportError:  # pragma: no cover
    try:
        from ui_frameless_msgbox import FramelessMessageBox  # type: ignore
    except ImportError:
        FramelessMessageBox = None

from utils import open_folder, window_control_icon, write_log


def _panel_dark(widget):
    p = widget.parent() if widget is not None else None
    while p is not None:
        if hasattr(p, "dark_mode"):
            return bool(p.dark_mode)
        p = p.parent()
    return bool(config.DARK_MODE_DEFAULT)


def _fmt_sec(sec):
    """mm:ss.mmm"""
    try:
        sec = max(0.0, float(sec))
    except (TypeError, ValueError):
        sec = 0.0
    m = int(sec // 60)
    return f"{m:02d}:{sec - m * 60:06.3f}"


def _fmt_short(sec):
    """mm:ss"""
    try:
        sec = max(0, int(float(sec)))
    except (TypeError, ValueError):
        sec = 0
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _parse_sec(text):
    """把 mm:ss.mmm / mm:ss / 秒数解析成秒；失败返回 None。"""
    s = str(text or "").strip().replace("：", ":")
    if not s:
        return None
    try:
        if ":" in s:
            total = 0.0
            for part in s.split(":"):
                total = total * 60.0 + float(part)
            return total
        return float(s)
    except ValueError:
        return None


# ====================== 时间标尺 ======================
class _Ruler(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._total = 0.0
        self.setFixedHeight(24)

    def set_total(self, seconds):
        self._total = max(0.0, float(seconds or 0.0))
        self.update()

    def paintEvent(self, _ev):
        from PySide6.QtGui import QColor, QPainter, QPen
        p = QPainter(self)
        try:
            from core import theme as _theme
            c = _theme.theme_colors(_panel_dark(self))
            fg = QColor(c["fg"])
            accent = QColor(c["accent"])
        except Exception:  # noqa: BLE001
            fg = QColor("#ffffff")
            accent = QColor("#2196F3")
        w, h = self.width(), self.height()
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 90), 1))
        p.drawLine(0, h - 1, w, h - 1)
        total = self._total
        p.setPen(QColor(fg.red(), fg.green(), fg.blue(), 170))
        font = QFont(p.font())
        font.setPointSizeF(max(7.5, font.pointSizeF() - 1.2))
        p.setFont(font)
        if total <= 0:
            p.drawText(4, h - 7, "0:00")
            p.end()
            return
        for i in range(5):
            x = int(i / 4.0 * (w - 1))
            label = _fmt_short(total * i / 4.0)
            if i == 0:
                p.drawText(4, h - 7, label)
            elif i == 4:
                tw = QFontMetrics(font).horizontalAdvance(label)
                p.drawText(w - tw - 4, h - 7, label)
            else:
                tw = QFontMetrics(font).horizontalAdvance(label)
                p.drawText(x - tw // 2, h - 7, label)
            p.setPen(QPen(QColor(fg.red(), fg.green(), fg.blue(), 70), 1))
            p.drawLine(x, h - 5, x, h - 1)
            p.setPen(QColor(fg.red(), fg.green(), fg.blue(), 170))
        p.end()


# ====================== 单轨波形（裁剪 + 拖动 + 进度） ======================
class _BusyOverlay(QWidget):
    """分离/导出时的遮罩：整窗内容置灰，只留进度条与取消按钮。"""

    cancel_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("busyOverlay")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setVisible(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.panel = QWidget()
        self.panel.setObjectName("busyPanel")
        self.panel.setAttribute(Qt.WA_StyledBackground, True)
        self.panel.setFixedWidth(420)
        lay = QVBoxLayout(self.panel)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        self.lbl_title = QLabel("正在处理…")
        self.lbl_title.setObjectName("busyTitle")
        self.lbl_text = QLabel("")
        self.lbl_text.setObjectName("busyText")
        self.lbl_text.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(10)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setMinimumWidth(80)
        self.btn_cancel.clicked.connect(self.cancel_requested.emit)
        brow = QHBoxLayout()
        brow.addStretch(1)
        brow.addWidget(self.btn_cancel)
        lay.addWidget(self.lbl_title)
        lay.addWidget(self.lbl_text)
        lay.addWidget(self.progress)
        lay.addLayout(brow)
        row.addWidget(self.panel)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)
        self.set_theme(False)

    def set_theme(self, dark):
        from PySide6.QtGui import QColor
        dark = bool(dark)
        try:
            from core import theme as _theme
            c = _theme.theme_colors(dark)
            panel_bg = QColor(c["panel"]).name()
            fg = QColor(c["fg"]).name()
            accent = QColor(c["accent"]).name()
        except Exception:  # noqa: BLE001
            panel_bg = "#232323" if dark else "#ffffff"
            fg = "#e5e5e5" if dark else "#171717"
            accent = "#2196F3"
        veil = "rgba(0,0,0,155)" if dark else "rgba(0,0,0,80)"
        border = "rgba(255,255,255,0.14)" if dark else "rgba(0,0,0,0.14)"
        muted = "rgba(229,229,229,0.72)" if dark else "rgba(23,23,23,0.65)"
        self.setStyleSheet(
            f"#busyOverlay {{ background: {veil}; }}"
            f"#busyPanel {{ background: {panel_bg}; border: 1px solid {border};"
            f" border-radius: 8px; }}"
            f"#busyTitle {{ color: {fg}; font-weight: 600; }}"
            f"#busyText {{ color: {muted}; }}"
            f"#busyPanel QProgressBar {{ background: transparent;"
            f" border: 1px solid {border}; border-radius: 4px; }}"
            f"#busyPanel QProgressBar::chunk {{ background: {accent};"
            f" border-radius: 3px; }}")
        self.btn_cancel.setStyleSheet(
            f"QPushButton {{ color: {fg}; background: transparent;"
            f" border: 1px solid {accent}; border-radius: 4px; padding: 4px 14px; }}"
            f"QPushButton:hover {{ background: {accent}; color: #ffffff; }}")

    def begin(self, title, cancellable=True):
        self.lbl_title.setText(title or "正在处理…")
        self.lbl_text.setText("")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.btn_cancel.setVisible(bool(cancellable))
        self.show()
        self.raise_()

    def set_progress(self, pct, text=""):
        self.progress.setRange(0, 100)
        self.progress.setValue(max(0, min(100, int(pct))))
        if text:
            self.lbl_text.setText(str(text))

    def set_text(self, text):
        if text:
            self.lbl_text.setText(str(text))

    def end(self):
        self.hide()

    def mousePressEvent(self, ev):
        ev.accept()

    def mouseReleaseEvent(self, ev):
        ev.accept()

    def mouseMoveEvent(self, ev):
        ev.accept()


class _Lane(QWidget):
    selected_requested = Signal(str)
    params_changed = Signal(str)      # 拖动中：只刷新界面
    params_committed = Signal(str)    # 松手/双击：同步播放器
    seek_requested = Signal(float)
    menu_requested = Signal(str, object)

    def __init__(self, track, parent=None):
        super().__init__(parent)
        self.track = track
        self.total = 0.0
        self.progress = 0.0
        self.selected = False
        self._drag = None
        self._pending = None          # 按下但还没决定是“拖动”还是“跳转”
        self._scrub = False
        self._last_seek_emit = 0.0
        self.setFixedHeight(46)
        self.setMouseTracking(True)

    # ---------- 状态 ----------
    def set_total(self, seconds):
        self.total = max(0.0, float(seconds or 0.0))
        self.update()

    def set_progress(self, ratio):
        if self._scrub:
            return
        ratio = max(0.0, min(1.0, float(ratio)))
        if abs(ratio - self.progress) < 1e-4:
            return
        self.progress = ratio
        self.update()

    def set_selected(self, on):
        self.selected = bool(on)
        self.update()

    # ---------- 几何 ----------
    def _pps(self):
        return self.width() / max(self.total, 1.0)

    def _span(self):
        t = self.track
        if not t.path or t.trim_length() <= 0:
            return None
        pps = self._pps()
        x0 = t.offset * pps
        return x0, x0 + max(2.0, t.trim_length() * pps)

    def _progress_x(self):
        return int(self.progress * (self.width() - 2)) + 1

    def _near_progress(self, x):
        return abs(x - self._progress_x()) <= 5

    def _edge(self, x):
        span = self._span()
        if span is None:
            return ""
        if abs(x - span[0]) <= 6:
            return "left"
        if abs(x - span[1]) <= 6:
            return "right"
        return ""

    def _inside(self, x):
        span = self._span()
        return bool(span and span[0] - 1 <= x <= span[1] + 1)

    # ---------- 绘制 ----------
    def paintEvent(self, _ev):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QPainter, QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        try:
            from core import theme as _theme
            c = _theme.theme_colors(_panel_dark(self))
            accent = QColor(c["accent"])
            fg = QColor(c["fg"])
        except Exception:  # noqa: BLE001
            accent = QColor("#2196F3")
            fg = QColor("#ffffff")
        w, h = self.width(), self.height()
        base = h - 3
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 70), 1))
        p.drawLine(0, base, w, base)
        t = self.track
        if not t.path:
            p.setPen(QPen(QColor(fg.red(), fg.green(), fg.blue(), 80), 1, Qt.DashLine))
            p.drawRect(0, 2, w - 1, base - 4)
            p.setPen(QColor(fg.red(), fg.green(), fg.blue(), 110))
            p.drawText(8, int(base) - 6, "未载入音频文件")
        elif t.trim_length() > 0:
            # 2026-11-26（用户）：被裁掉的头/尾也画出来，但置灰，方便理解范围。
            pps = self._pps()
            src_x0 = (t.offset - t.trim_start) * pps
            src_x1 = src_x0 + t.duration * pps
            kept_x0 = t.offset * pps
            kept_x1 = kept_x0 + t.trim_length() * pps
            gray_fill = QColor(fg.red(), fg.green(), fg.blue(), 22)
            gray_pen = QPen(QColor(fg.red(), fg.green(), fg.blue(), 55), 1)
            gray_bar = QColor(fg.red(), fg.green(), fg.blue(), 75)
            for ga, gb, sa, sb in (
                    (src_x0, kept_x0, 0.0, t.trim_start),
                    (kept_x1, src_x1, t.trim_end_eff(), t.duration)):
                if gb - ga <= 1:
                    continue
                grect = QRectF(ga, 3, gb - ga, base - 5)
                p.fillRect(grect, gray_fill)
                p.setPen(gray_pen)
                p.drawRect(grect)
                if t.peaks and t.duration > 0 and sb - sa > 0.001:
                    n = len(t.peaks)
                    i0 = max(0, min(n - 1, int(n * sa / t.duration)))
                    i1 = max(i0 + 1, min(n, int(n * sb / t.duration)))
                    seg = t.peaks[i0:i1]
                    cols = max(1, int(gb - ga))
                    usable = base - 10
                    p.setPen(Qt.NoPen)
                    p.setBrush(gray_bar)
                    for i in range(cols):
                        a = int(i * len(seg) / cols)
                        b = max(a + 1, int((i + 1) * len(seg) / cols))
                        try:
                            v = float(max(seg[a:b]))
                        except (TypeError, ValueError):
                            continue
                        bh = max(0.0, min(1.0, v)) * usable
                        if bh <= 0.6:
                            continue
                        p.drawRect(QRectF(ga + i + 0.5, base - 3 - bh, 1.0, bh))
            span = self._span()
            x0, x1 = span
            cw = max(1.0, x1 - x0)
            rect = QRectF(x0, 3, cw, base - 5)
            alpha = 34 if self.selected else 22
            p.fillRect(rect, QColor(accent.red(), accent.green(), accent.blue(), alpha))
            border_alpha = 190 if self.selected else 110
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(),
                                 border_alpha), 2 if self.selected else 1))
            p.drawRect(rect)
            peaks = t.peaks
            if peaks and t.duration > 0:
                # 峰值覆盖整首文件：只取当前裁剪区间对应的那一段
                n = len(peaks)
                i0 = max(0, min(n - 1, int(n * t.trim_start / t.duration)))
                i1 = max(i0 + 1, min(n, int(n * t.trim_end_eff() / t.duration)))
                peaks = peaks[i0:i1]
            if peaks:
                n = len(peaks)
                cols = max(1, int(cw))
                usable = base - 10
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(accent.red(), accent.green(), accent.blue(),
                                  210 if self.selected else 160))
                for i in range(cols):
                    i0 = int(i * n / cols)
                    i1 = max(i0 + 1, int((i + 1) * n / cols))
                    try:
                        v = float(max(peaks[i0:i1]))
                    except (TypeError, ValueError):
                        continue
                    bh = max(0.0, min(1.0, v)) * usable
                    if bh <= 0.6:
                        continue
                    p.drawRect(QRectF(x0 + i + 0.5, base - 3 - bh, 1.0, bh))
            handle_alpha = 255 if self.selected else 120
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), handle_alpha))
            p.drawRect(QRectF(x0 - 2, 2, 4, base - 3))
            p.drawRect(QRectF(x1 - 2, 2, 4, base - 3))
        if self.progress > 0:          # 0 = 还没开始，别在左边缘画一条假播放头
            x = self._progress_x()
            p.setPen(QPen(fg, 2))
            p.drawLine(x, 0, x, h - 1)
        p.end()

    # ---------- 鼠标 ----------
    def _begin_scrub(self, x):
        if self.total <= 0:
            return
        self._scrub = True
        self._apply_scrub(x)

    def _apply_scrub(self, x):
        ratio = max(0.0, min(1.0, x / max(1.0, self.width() - 1.0)))
        self.progress = ratio
        self.update()
        now = time.monotonic()
        if now - self._last_seek_emit >= 0.12:
            self._last_seek_emit = now
            self.seek_requested.emit(ratio * self.total)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.RightButton:
            self.selected_requested.emit(self.track.uid)
            self.menu_requested.emit(self.track.uid,
                                     ev.globalPosition().toPoint())
            return
        if ev.button() != Qt.LeftButton:
            return
        x = ev.position().x()
        if self.total > 0 and self.track.path:
            # 2026-11-26（用户）：进度线和起止线重叠时，优先拖进度线
            if self._near_progress(x):
                self._begin_scrub(x)
                self.setCursor(Qt.SizeHorCursor)
                return
            edge = self._edge(x) if self.track.duration > 0 else ""
            if edge:
                self.selected_requested.emit(self.track.uid)
                self._drag = {"mode": edge, "x": x}
                self.setCursor(Qt.SizeHorCursor)
                return
            if self._inside(x):
                # 先不决定：松手没移动就是“跳转”，移动超过 3px 才是“拖块移动”
                self.selected_requested.emit(self.track.uid)
                self._pending = {"x": x}
                self.setCursor(Qt.OpenHandCursor)
                return
        self.selected_requested.emit(self.track.uid)
        self._begin_scrub(x)

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        if self._scrub:
            self._apply_scrub(pos.x())
            return
        if self._pending is not None:
            if abs(pos.x() - self._pending["x"]) <= 3:
                return
            self._drag = {"mode": "move", "x": self._pending["x"]}
            self._pending = None
            self.setCursor(Qt.ClosedHandCursor)
        if self._drag is None:
            x = pos.x()
            if self.total > 0 and (self._near_progress(x) or self._edge(x)):
                self.setCursor(Qt.SizeHorCursor)
            elif self._inside(x):
                self.setCursor(Qt.OpenHandCursor)
            else:
                self.setCursor(Qt.PointingHandCursor if self.total > 0
                               else Qt.ArrowCursor)
            return
        dx = pos.x() - self._drag["x"]
        self._drag["x"] = pos.x()
        if not dx:
            return
        t = self.track
        pps = self._pps()
        d = dx / max(pps, 1e-9)
        if ev.modifiers() & Qt.ShiftModifier:
            d *= 0.1
        mode = self._drag["mode"]
        if mode == "move":
            new = max(0.0, t.offset + d)
            if abs(new - t.offset) < 1e-6:
                return
            t.offset = round(new, 3)
        elif mode == "left":
            length = t.trim_length()
            limit = min(t.trim_start, t.offset)
            d = max(-limit, min(d, length - 0.05))
            if abs(d) < 1e-6:
                return
            t.trim_start = round(max(0.0, t.trim_start + d), 3)
            t.offset = round(max(0.0, t.offset + d), 3)
        else:
            end = t.trim_end_eff()
            dur = t.duration if t.duration > 0 else end
            new_end = max(t.trim_start + 0.05, min(dur, end + d))
            if abs(new_end - end) < 1e-6:
                return
            t.trim_end = round(new_end, 3)
        self.update()
        self.params_changed.emit(t.uid)

    def mouseReleaseEvent(self, ev):
        if self._pending is not None:
            x = ev.position().x()
            self._pending = None
            self.selected_requested.emit(self.track.uid)
            if self.total > 0:
                ratio = max(0.0, min(1.0, x / max(1.0, self.width() - 1.0)))
                self.progress = ratio
                self.seek_requested.emit(ratio * self.total)
                self.update()
            self.setCursor(Qt.PointingHandCursor)
            return
        if self._scrub:
            self._scrub = False
            self.seek_requested.emit(self.progress * self.total)
            self.setCursor(Qt.PointingHandCursor)
            return
        if self._drag is None:
            return
        self._drag = None
        self.setCursor(Qt.OpenHandCursor)
        self.params_committed.emit(self.track.uid)

    def mouseDoubleClickEvent(self, ev):
        t = self.track
        if not t.path or t.duration <= 0:
            return
        self._pending = None
        x = ev.position().x()
        if self._near_progress(x):
            return
        edge = self._edge(x)
        if edge == "left" and t.trim_start > 0:
            # 能补回多少头部就补多少，保持右边缘不动
            shift = min(t.trim_start, t.offset)
            t.trim_start = round(t.trim_start - shift, 3)
            t.offset = round(t.offset - shift, 3)
        elif edge == "right" and t.trim_end > 0:
            t.trim_end = 0.0
        elif not edge and self._inside(x):
            t.offset = 0.0
        else:
            return
        self.update()
        self.params_changed.emit(t.uid)
        self.params_committed.emit(t.uid)

    def leaveEvent(self, _ev):
        if self._drag is None and self._pending is None and not self._scrub:
            self.setCursor(Qt.ArrowCursor)


# ====================== 音轨行：控制 + 波形 ======================
class _RangeEdit(QLineEdit):
    """起止时间输入框：获得焦点时全选，方便直接覆盖输入。"""

    def focusInEvent(self, ev):
        super().focusInEvent(ev)
        self.selectAll()


class _TrackRow(QWidget):
    pick_requested = Signal(str)
    remove_requested = Signal(str)
    gain_changed = Signal(str, float)
    mute_changed = Signal(str, bool)
    range_edited = Signal(str)

    def __init__(self, track, index, parent=None):
        super().__init__(parent)
        self.track = track
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.lbl_name = QLabel(f"音轨{index + 1}")
        self.lbl_name.setFixedWidth(46)
        self.btn_file = QPushButton()
        self.btn_file.setFlat(True)
        self.btn_file.setCursor(Qt.PointingHandCursor)
        self.btn_file.setStyleSheet(
            "QPushButton { text-align:left; border:none; background:transparent;"
            " padding:2px 4px; }"
            "QPushButton:hover { background:rgba(128,128,128,0.12); }")
        self.btn_file.clicked.connect(lambda: self.pick_requested.emit(self.track.uid))
        ctrl.addWidget(self.lbl_name)
        ctrl.addWidget(self.btn_file, 1)
        self.edit_range = _RangeEdit()
        self.edit_range.setFixedWidth(185)
        self.edit_range.setFrame(False)
        self.edit_range.setStyleSheet(
            "QLineEdit { background:transparent; border:none; padding:0 2px; }"
            "QLineEdit:focus { background:rgba(128,128,128,0.14);"
            " border-radius:3px; }"
            "QLineEdit:hover { background:rgba(128,128,128,0.10);"
            " border-radius:3px; }")
        self.edit_range.setToolTip(
            "源内起止时间：点击编辑，格式 mm:ss.mmm → mm:ss.mmm；"
            "回车或点其他位置确认")
        self.edit_range.editingFinished.connect(self._on_range_edited)
        ctrl.addWidget(self.edit_range)
        ctrl.addWidget(QLabel("增益"))
        self.sl_gain = QSlider(Qt.Horizontal)
        self.sl_gain.setRange(-24, 12)
        self.sl_gain.setValue(int(round(track.gain_db)))
        self.sl_gain.setFixedWidth(96)
        self.sl_gain.setToolTip("音轨增益：-24 dB ~ +12 dB（试听受音量上限限制，导出时真实生效）")
        self.lbl_gain = QLabel(f"{int(round(track.gain_db)):+d} dB")
        self.lbl_gain.setFixedWidth(56)
        self.chk_mute = QCheckBox("静音")
        self.chk_mute.setChecked(bool(track.mute))
        self.chk_mute.setCursor(Qt.PointingHandCursor)
        self.btn_remove = QToolButton()
        self.btn_remove.setText("×")
        self.btn_remove.setAutoRaise(True)
        self.btn_remove.setFixedSize(24, 24)
        self.btn_remove.setToolTip("移除音轨（不删除文件）")
        self.btn_remove.setCursor(Qt.PointingHandCursor)
        ctrl.addWidget(self.sl_gain)
        ctrl.addWidget(self.lbl_gain)
        ctrl.addWidget(self.chk_mute)
        ctrl.addWidget(self.btn_remove)
        root.addLayout(ctrl)
        self.lane = _Lane(track, self)
        root.addWidget(self.lane)
        self.sl_gain.valueChanged.connect(self._on_gain)
        self.chk_mute.toggled.connect(
            lambda on: self.mute_changed.emit(self.track.uid, bool(on)))
        self.btn_remove.clicked.connect(
            lambda: self.remove_requested.emit(self.track.uid))
        self.refresh_file()
        self.refresh_range()

    def set_index(self, index):
        self.lbl_name.setText(f"音轨{index + 1}")

    def refresh_file(self):
        path = self.track.path or ""
        name = os.path.basename(path) if path else "选择文件…"
        fm = QFontMetrics(self.btn_file.font())
        text = fm.elidedText(name, Qt.ElideMiddle, 220)
        self.btn_file.setText(text)
        self.btn_file.setToolTip(path or "选择音频文件")

    def _range_text(self):
        t = self.track
        if not t.path:
            return "未选择"
        if t.duration <= 0:
            return "载入中…"
        return f"{_fmt_sec(t.trim_start)} → {_fmt_sec(t.trim_end_eff())}"

    def refresh_range(self):
        t = self.track
        self.edit_range.setReadOnly(not (t.path and t.duration > 0))
        if self.edit_range.hasFocus():
            return
        self.edit_range.setText(self._range_text())

    def _on_range_edited(self):
        """把输入框里的 `起 → 止` 应用到轨道；越界自动夹住。"""
        t = self.track
        if not t.path or t.duration <= 0:
            self.edit_range.setText(self._range_text())
            return
        parts = re.split(r"\s*(?:→|->|~|至)\s*",
                         self.edit_range.text().strip())
        if len(parts) != 2:
            parts = self.edit_range.text().split()
        if len(parts) != 2:
            self.edit_range.setText(self._range_text())
            return
        start = _parse_sec(parts[0])
        end = _parse_sec(parts[1])
        if start is None or end is None:
            self.edit_range.setText(self._range_text())
            return
        dur = float(t.duration)
        start = max(0.0, min(float(start), max(0.0, dur - 0.05)))
        end = max(start + 0.05, min(float(end), dur))
        # 与拖左边缘一致：源头在时间线上的位置不动，整体右边缘也不动
        delta = start - t.trim_start
        new_offset = t.offset + delta
        if new_offset < 0:
            start = max(0.0, start + new_offset)
            new_offset = 0.0
        t.offset = round(new_offset, 3)
        t.trim_start = round(start, 3)
        t.trim_end = round(max(start + 0.05, min(dur, end)), 3)
        self.edit_range.setText(self._range_text())
        self.range_edited.emit(t.uid)

    def _on_gain(self, value):
        self.lbl_gain.setText(f"{int(value):+d} dB")
        self.gain_changed.emit(self.track.uid, float(value))


# ====================== 导出对话框 ======================
class _ExportDialog(FramelessDialog):
    def __init__(self, parent=None, dark_mode=None, default_format="wav",
                 default_dir=""):
        super().__init__(parent, title="导出音频", min_width=460, min_height=0,
                         show_pin=False)
        # exec() 返回后还要读 values()，别让基类的“关闭即销毁”把对象删掉
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.dark_mode = bool(dark_mode)
        lay = self.content_layout
        row0 = QHBoxLayout()
        row0.addWidget(QLabel("输出文件夹"))
        self.edit_out = QLineEdit(default_dir or "")
        row0.addWidget(self.edit_out, 1)
        self.btn_out = QPushButton("浏览")
        self.btn_out.setCursor(Qt.PointingHandCursor)
        self.btn_out.clicked.connect(self._pick_dir)
        row0.addWidget(self.btn_out)
        lay.addLayout(row0)
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("格式"))
        self.combo_fmt = QComboBox()
        self.combo_fmt.addItem("WAV 无损（.wav）", "wav")
        self.combo_fmt.addItem("MP3（.mp3）", "mp3")
        idx = self.combo_fmt.findData(str(default_format or "wav"))
        if idx >= 0:
            self.combo_fmt.setCurrentIndex(idx)
        row1.addWidget(self.combo_fmt, 1)
        lay.addLayout(row1)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("码率"))
        self.combo_br = QComboBox()
        self.combo_br.addItem("128 kbps", 128)
        self.combo_br.addItem("192 kbps", 192)
        self.combo_br.addItem("320 kbps", 320)
        self.combo_br.setCurrentIndex(1)
        row2.addWidget(self.combo_br, 1)
        lay.addLayout(row2)
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("采样率"))
        self.combo_sr = QComboBox()
        self.combo_sr.addItem("44100 Hz", 44100)
        self.combo_sr.addItem("48000 Hz", 48000)
        row3.addWidget(self.combo_sr, 1)
        row3.addSpacing(12)
        row3.addWidget(QLabel("声道"))
        self.combo_ch = QComboBox()
        self.combo_ch.addItem("立体声", 2)
        self.combo_ch.addItem("单声道", 1)
        row3.addWidget(self.combo_ch, 1)
        lay.addLayout(row3)
        self.chk_add = QCheckBox("完成后加入当前列表")
        self.chk_add.setChecked(True)
        lay.addWidget(self.chk_add)
        rowb = QHBoxLayout()
        rowb.addStretch()
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("导出")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        rowb.addWidget(self.btn_cancel)
        rowb.addWidget(self.btn_ok)
        lay.addLayout(rowb)
        self.combo_fmt.currentIndexChanged.connect(self._sync_bitrate)
        self._sync_bitrate()
        self._finalize_frameless()
        self._center_over_parent()

    def _sync_bitrate(self):
        is_mp3 = self.combo_fmt.currentData() == "mp3"
        self.combo_br.setEnabled(is_mp3)

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(
            self, "选择输出文件夹", self.edit_out.text() or "")
        if d:
            self.edit_out.setText(d)

    def values(self):
        return {
            "format": self.combo_fmt.currentData() or "wav",
            "bitrate": self.combo_br.currentData() if
            self.combo_fmt.currentData() == "mp3" else None,
            "sample_rate": self.combo_sr.currentData() or 44100,
            "channels": self.combo_ch.currentData() or 2,
            "add": self.chk_add.isChecked(),
            "out_dir": self.edit_out.text().strip(),
        }


# ====================== 后台任务 ======================
class _WorkSignals(QObject):
    progress = Signal(int, str)
    done = Signal(bool, str, object)


class _RenderThread(threading.Thread):
    def __init__(self, items, dst, opts, signals):
        super().__init__(daemon=True)
        self._items = list(items or [])
        self._dst = dst
        self._opts = dict(opts or {})
        self._sig = signals
        self._stop = False

    def cancel(self):
        self._stop = True

    def run(self):
        try:
            mt.render_tracks(
                self._items, self._dst,
                out_format=self._opts.get("format", "wav"),
                bitrate=self._opts.get("bitrate"),
                sample_rate=self._opts.get("sample_rate"),
                channels=self._opts.get("channels"),
                on_progress=lambda p, t: self._emit(self._sig.progress, p, t),
                should_stop=lambda: self._stop)
            self._emit(self._sig.done, True, "", self._dst)
        except mt.RenderCancelled:
            self._emit(self._sig.done, False, "已取消", "")
        except Exception as e:  # noqa: BLE001
            self._emit(self._sig.done, False, str(e)[:300], "")

    @staticmethod
    def _emit(sig, *args):
        try:
            sig.emit(*args)
        except RuntimeError:
            pass


class _SeparateThread(threading.Thread):
    def __init__(self, src, src_track, out_format, signals):
        super().__init__(daemon=True)
        self._src = src
        self._start = max(0.0, float(src_track.trim_start or 0.0))
        end = src_track.trim_end_eff()
        self._end = end if src_track.trim_end > 0 and end > self._start else None
        self._fmt = out_format
        self._sig = signals
        self._stop = False

    def cancel(self):
        self._stop = True

    def run(self):
        try:
            res = stem_separator.separate_to_stems(
                self._src, out_dir=os.path.dirname(self._src),
                model_path=stem_separator.find_model_path(),
                want_vocals=True, want_inst=True,
                out_format=self._fmt, start=self._start, end=self._end,
                on_progress=lambda p, t: self._emit(self._sig.progress, p, t),
                should_stop=lambda: self._stop)
            self._emit(self._sig.done, True, "", res)
        except stem_separator.StemCancelled:
            self._emit(self._sig.done, False, "已取消", None)
        except Exception as e:  # noqa: BLE001
            self._emit(self._sig.done, False, str(e)[:300], None)

    @staticmethod
    def _emit(sig, *args):
        try:
            sig.emit(*args)
        except RuntimeError:
            pass


# ====================== 工作台 ======================
class AudioWorkbenchDialog(FramelessDialog):
    files_converted = Signal(list)
    files_separated = Signal(list)

    _instance = None
    _peaks_ready = Signal(str, str, object, float)

    @classmethod
    def instance(cls):
        inst = cls._instance
        if inst is not None:
            try:
                from shiboken6 import isValid
                if not isValid(inst):
                    cls._instance = None
                    return None
            except Exception:  # noqa: BLE001
                pass
        return cls._instance

    def __init__(self, parent=None, dark_mode=None, paths=None, tab_index=None):
        super().__init__(parent, title="音频工作台", min_width=780, min_height=560,
                         geometry_key="audio_workbench_v4", default_size=(880, 640),
                         show_pin=False, opaque_shell=True)
        self.dark_mode = bool(config.DARK_MODE_DEFAULT) if dark_mode is None \
            else bool(dark_mode)
        self.main_window = parent
        self.tracks = []
        self.rows = {}
        self.selected_uid = ""
        self._busy = False
        self._playing = False
        self._playhead_ms = 0
        self._range_active = False
        self._sep_thread = None
        self._render_thread = None
        self._sep_src_uid = ""
        self._render_signals = _WorkSignals(self)
        self._sep_signals = _WorkSignals(self)
        self._last_add = False
        self.player = MultiTrackPlayer(self)
        self.player.ready.connect(self._on_player_ready)
        self.player.error.connect(self._on_player_error)
        self.player.state_changed.connect(self._on_state)
        self.player.position_changed.connect(self._on_position)
        self.player.duration_changed.connect(self._on_duration)
        self.player.track_duration.connect(self._on_track_duration)
        self._peaks_ready.connect(self._on_peaks)
        self._render_signals.progress.connect(self._on_task_progress)
        self._render_signals.done.connect(self._on_render_done)
        self._sep_signals.progress.connect(self._on_task_progress)
        self._sep_signals.done.connect(self._on_sep_done)
        self._build_ui()
        content = self.content_layout.parentWidget()
        self._busy_overlay = _BusyOverlay(content)
        self._busy_overlay.set_theme(self.dark_mode)
        self._busy_overlay.cancel_requested.connect(self._cancel_task)
        self._add_title_buttons()
        if not self._restore_geometry():
            self._center_over_parent()
        self._finalize_frameless()
        self.setAcceptDrops(True)
        if paths:
            self.add_paths(paths)
        self._refresh_total()
        AudioWorkbenchDialog._instance = self

    # ---------- 标题栏按钮 ----------
    def _add_title_buttons(self):
        layout = self.title_bar.layout()
        if layout is None or not hasattr(self, "_dlg_close_btn"):
            return
        idx = layout.indexOf(self._dlg_close_btn)
        if idx < 0:
            idx = layout.count()
        self.btn_min = self._title_btn("minimize", "最小化")
        self.btn_max = self._title_btn("maximize", "最大化")
        self.btn_min.clicked.connect(self.showMinimized)
        self.btn_max.clicked.connect(self.toggle_maximize)
        layout.insertWidget(idx, self.btn_min)
        layout.insertWidget(idx + 1, self.btn_max)
        self._sync_window_buttons()

    def _title_btn(self, icon_name, tip):
        b = QPushButton()
        b.setFixedHeight(24)
        b.setMinimumWidth(30)
        b.setIconSize(QSize(14, 14))
        b.setIcon(window_control_icon(icon_name, _panel_dark(self)))
        b.setCursor(Qt.PointingHandCursor)
        b.setFocusPolicy(Qt.NoFocus)
        b.setObjectName("dlgTitlePin")
        b.setToolTip(tip)
        b.setProperty("iconName", icon_name)
        return b

    def _sync_window_buttons(self):
        dark = _panel_dark(self)
        min_btn = getattr(self, "btn_min", None)
        max_btn = getattr(self, "btn_max", None)
        if min_btn is not None:
            min_btn.setIcon(window_control_icon("minimize", dark))
        if max_btn is not None:
            max_btn.setIcon(window_control_icon(
                "restore" if self.isMaximized() else "maximize", dark))
            max_btn.setToolTip("还原" if self.isMaximized() else "最大化")

    # ---------- UI ----------
    def _build_ui(self):
        root = self.content_layout
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.btn_add = QPushButton("＋ 打开文件")
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.clicked.connect(self._open_files)
        self.btn_sep = QPushButton("分离选中轨")
        self.btn_sep.setCursor(Qt.PointingHandCursor)
        self.btn_sep.setEnabled(False)
        self.btn_sep.clicked.connect(self._separate)
        self.btn_export = QPushButton("导出…")
        self.btn_export.setCursor(Qt.PointingHandCursor)
        self.btn_export.clicked.connect(self._export)
        bar.addWidget(self.btn_add)
        bar.addWidget(self.btn_sep)
        bar.addWidget(self.btn_export)
        bar.addStretch()
        bar.addWidget(QLabel("分离输出"))
        self.combo_fmt = QComboBox()
        self.combo_fmt.addItem("WAV", "wav")
        self.combo_fmt.addItem("MP3", "mp3")
        self.combo_fmt.setToolTip("分离输出的文件格式（默认 WAV；导出音频默认 MP3）")
        bar.addWidget(self.combo_fmt)
        root.addLayout(bar)

        self.ruler = _Ruler(self)
        root.addWidget(self.ruler)

        self.track_host = QWidget()
        self.track_layout = QVBoxLayout(self.track_host)
        self.track_layout.setContentsMargins(0, 0, 0, 0)
        self.track_layout.setSpacing(4)
        self.track_layout.addStretch(1)
        root.addWidget(self.track_host, 1)

        # 试听控制
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        ctrl.addStretch()
        # 2026-11-26（用户）：与原音频剪辑一致 —— 设定开始、快退、区间播放、
        # 播放/暂停、快进、设定结束（停止按钮不再单独放）。
        self.btn_set_start = self._make_ctrl_btn(
            "arrow_left_to_line", "设定开始时间（当前播放位置，作用于选中轨）")
        self.btn_rewind = self._make_ctrl_btn("rewind", "快退 5 秒")
        self.btn_play_range = self._make_ctrl_btn(
            "square_play", "区间播放（全部音轨：最早起点 → 最晚终点，一次）")
        self.btn_play = self._make_ctrl_btn("play", "播放/暂停")
        self.btn_forward = self._make_ctrl_btn("fast_forward", "快进 5 秒")
        self.btn_set_end = self._make_ctrl_btn(
            "arrow_right_to_line", "设定结束时间（当前播放位置，作用于选中轨）")
        ctrl.addWidget(self.btn_set_start)
        ctrl.addWidget(self.btn_rewind)
        ctrl.addWidget(self.btn_play_range)
        ctrl.addWidget(self.btn_play)
        ctrl.addWidget(self.btn_forward)
        ctrl.addWidget(self.btn_set_end)
        ctrl.addSpacing(12)
        ctrl.addWidget(QLabel("试听音量"))
        self.sl_volume = QSlider(Qt.Horizontal)
        self.sl_volume.setRange(0, 100)
        self.sl_volume.setValue(100)
        self.sl_volume.setFixedWidth(110)
        self.lbl_volume = QLabel("100%")
        self.lbl_volume.setFixedWidth(40)
        ctrl.addWidget(self.sl_volume)
        ctrl.addWidget(self.lbl_volume)
        ctrl.addStretch()
        root.addLayout(ctrl)
        for b in (self.btn_set_start, self.btn_play_range, self.btn_set_end):
            b.setEnabled(False)
        self.btn_set_start.clicked.connect(self._set_start_now)
        self.btn_rewind.clicked.connect(lambda: self._seek_relative(-5))
        self.btn_play_range.clicked.connect(self._toggle_range_play)
        self.btn_play.clicked.connect(self._toggle_play)
        self.btn_forward.clicked.connect(lambda: self._seek_relative(5))
        self.btn_set_end.clicked.connect(self._set_end_now)
        self.sl_volume.valueChanged.connect(self._on_volume)

        prow = QHBoxLayout()
        prow.setSpacing(8)
        self.lbl_status = QLabel("拖入音频文件，或点「＋ 打开文件」")
        self.lbl_status.setObjectName("wbStatus")
        self.lbl_status.setWordWrap(True)
        prow.addWidget(self.lbl_status, 2)
        root.addLayout(prow)

    def _icon_path(self, name):
        suffix = "_white" if _panel_dark(self) else "_black"
        return config.icon_path(f"{name}{suffix}.png", "music_icon")

    def _make_ctrl_btn(self, icon_name, tip):
        b = QToolButton()
        b.setAutoRaise(True)
        b.setToolButtonStyle(Qt.ToolButtonIconOnly)
        b.setFocusPolicy(Qt.NoFocus)
        b.setFixedHeight(32)
        b.setIconSize(QSize(20, 20))
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setProperty("iconName", icon_name)
        b.setIcon(QIcon(self._icon_path(icon_name)))
        b.setStyleSheet(
            "QToolButton { background-color: transparent; border: none; padding: 0px; }"
            "QToolButton:hover { background-color: rgba(128,128,128,0.12); border: none; }"
            "QToolButton:pressed { background-color: rgba(128,128,128,0.20); border: none; }"
            "QToolButton:focus { background-color: transparent; border: none; }")
        return b

    def _update_ctrl_icons(self):
        for b in (self.btn_set_start, self.btn_rewind,
                  self.btn_forward, self.btn_set_end):
            name = str(b.property("iconName") or "")
            if name:
                b.setIcon(QIcon(self._icon_path(name)))
        self.btn_play_range.setIcon(QIcon(self._icon_path(
            "pause" if (self._range_active and self._playing) else "square_play")))
        self.btn_play.setIcon(QIcon(self._icon_path(
            "pause" if self._playing else "play")))

    # ---------- 音轨管理 ----------
    def _entries(self):
        return [{
            "uid": t.uid, "path": t.path, "offset": t.offset,
            "trim_start": t.trim_start, "trim_end": t.trim_end,
            "gain_db": t.gain_db, "mute": t.mute,
        } for t in self.tracks]

    def add_paths(self, paths):
        if isinstance(paths, str):
            paths = [paths]
        added = 0
        for p in paths or []:
            p = str(p or "")
            if not p or not os.path.isfile(p):
                continue
            if len(self.tracks) >= MAX_TRACKS:
                self.lbl_status.setText(f"最多 {MAX_TRACKS} 轨，已忽略多余文件")
                break
            track = Track(path=p)
            self.tracks.append(track)
            self._load_peaks(track)
            added += 1
        if not added:
            return
        self._rebuild_rows()
        self.player.set_tracks(self._entries(), keep_playback=True)
        self._select(self.tracks[-1].uid)
        self._refresh_total()

    def _open_files(self):
        start = ""
        for t in reversed(self.tracks):
            if t.path:
                start = os.path.dirname(t.path)
                break
        start = start or config.editor_output_dir()
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择音频文件", start,
            "音频文件 (*.wav *.mp3 *.flac *.ogg *.m4a *.aac);;所有文件 (*.*)")
        if files:
            self.add_paths(files)

    def _pick_file(self, uid):
        track = self._find(uid)
        if track is None:
            return
        start = os.path.dirname(track.path) if track.path else config.editor_output_dir()
        path, _ = QFileDialog.getOpenFileName(
            self, "选择音频文件", start,
            "音频文件 (*.wav *.mp3 *.flac *.ogg *.m4a *.aac);;所有文件 (*.*)")
        if not path:
            return
        track.path = path
        track.duration = 0.0
        track.trim_start = 0.0
        track.trim_end = 0.0
        track.offset = 0.0
        track.peaks = []
        row = self.rows.get(uid)
        if row is not None:
            row.refresh_file()
            row.lane.update()
        self._load_peaks(track)
        self.player.set_tracks(self._entries(), keep_playback=True)
        self._select(uid)
        self._refresh_total()

    def _remove_track(self, uid):
        track = self._find(uid)
        if track is None:
            return
        self._clear_range()
        self.tracks.remove(track)
        if self.selected_uid == uid:
            self.selected_uid = ""
        self.player.remove_track(uid)
        self._rebuild_rows()
        self.player.set_tracks(self._entries(), keep_playback=True)
        self._refresh_total()
        self.lbl_status.setText(f"已移除 音轨（剩 {len(self.tracks)} 轨）")

    def _rebuild_rows(self):
        while self.track_layout.count():
            item = self.track_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self.rows = {}
        for i, track in enumerate(self.tracks):
            row = _TrackRow(track, i, self.track_host)
            row.pick_requested.connect(self._pick_file)
            row.remove_requested.connect(self._remove_track)
            row.gain_changed.connect(self._on_gain)
            row.mute_changed.connect(self._on_mute)
            row.range_edited.connect(self._on_range_edited)
            row.lane.selected_requested.connect(self._select)
            row.lane.params_changed.connect(self._on_params_changed)
            row.lane.params_committed.connect(self._on_params_committed)
            row.lane.seek_requested.connect(self._on_seek)
            row.lane.menu_requested.connect(self._on_lane_menu)
            row.lane.set_total(self._visual_total())
            row.lane.set_selected(track.uid == self.selected_uid)
            self.track_layout.addWidget(row)
            self.rows[track.uid] = row
        self.track_layout.addStretch(1)
        self.btn_sep.setEnabled(bool(self.selected_uid) and not self._busy)

    def _find(self, uid):
        for t in self.tracks:
            if t.uid == uid:
                return t
        return None

    def _select(self, uid):
        self.selected_uid = uid if self._find(uid) else ""
        self._clear_range()
        for u, row in self.rows.items():
            row.lane.set_selected(u == self.selected_uid)
        has = bool(self.selected_uid)
        for b in (self.btn_sep, self.btn_set_start,
                  self.btn_play_range, self.btn_set_end):
            b.setEnabled(has and not self._busy)
        self._update_status()

    def _total(self):
        """输出时长 = 有效音轨从最早开始到最晚结束的跨度（去掉开头静音）。"""
        active = [t for t in self.tracks
                  if t.path and t.trim_length() > 0 and not t.mute]
        if not active:
            return 0.0
        start = min(t.offset for t in active)
        end = max(t.timeline_end() for t in active)
        return max(0.0, end - start)

    def _visual_total(self):
        """时间轴显示长度：额外包含被裁掉的源尾部，方便看到置灰内容。"""
        total = 0.0
        for t in self.tracks:
            if not t.path or t.duration <= 0:
                continue
            total = max(total, t.timeline_end(),
                        (t.offset - t.trim_start) + t.duration)
        return total

    def _refresh_total(self):
        total = self._visual_total()
        self.player.set_timeline_total(total)
        self.ruler.set_total(total)
        for row in self.rows.values():
            row.lane.set_total(total)
            row.refresh_range()
        self._update_status()

    def _update_status(self):
        if self._busy:
            return
        if not self.tracks:
            self.lbl_status.setText("拖入音频文件，或点「＋ 打开文件」")
            return
        t = self._find(self.selected_uid)
        if t is not None and t.path:
            self.lbl_status.setText(
                f"{len(self.tracks)} 轨 · 选中 音轨{self.tracks.index(t) + 1} · "
                f"起点 {_fmt_sec(t.trim_start)} · 结束 {_fmt_sec(t.trim_end_eff())} · "
                f"输出 {_fmt_short(self._total())}")
        else:
            self.lbl_status.setText(
                f"{len(self.tracks)} 轨 · 输出 {_fmt_short(self._total())}")

    # ---------- 波形 ----------
    def _load_peaks(self, track):
        path = track.path
        if not path or not os.path.isfile(path) or _audio_editor is None:
            return
        uid = track.uid

        def _run():
            peaks = []
            dur = 0.0
            try:
                if _audio_editor is not None:
                    peaks = _audio_editor.waveform_peaks(path, 900) or []
                    dur = float(_audio_editor.probe_duration(path) or 0.0)
            except Exception:  # noqa: BLE001
                pass
            try:
                self._peaks_ready.emit(uid, path, peaks, dur)
            except RuntimeError:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _on_peaks(self, uid, path, peaks, duration):
        track = self._find(uid)
        if track is None or track.path != path:
            return
        track.peaks = list(peaks or [])
        if duration > 0 and track.duration <= 0:
            track.duration = float(duration)
            if track.trim_end > track.duration:
                track.trim_end = track.duration
            self._refresh_total()
        row = self.rows.get(uid)
        if row is not None:
            row.lane.update()

    # ---------- 参数 ----------
    def _on_gain(self, uid, db):
        track = self._find(uid)
        if track is None:
            return
        track.gain_db = float(db)
        self.player.update_track(uid, gain_db=float(db))

    def _on_mute(self, uid, on):
        track = self._find(uid)
        if track is None:
            return
        track.mute = bool(on)
        self.player.update_track(uid, mute=bool(on))

    def _on_params_changed(self, _uid):
        self._refresh_total()

    def _on_params_committed(self, uid):
        track = self._find(uid)
        if track is None:
            return
        self.player.update_track(
            uid, offset=track.offset, trim_start=track.trim_start,
            trim_end=track.trim_end, gain_db=track.gain_db, mute=track.mute)
        self._clear_range()
        self._refresh_total()

    def _on_range_edited(self, uid):
        """音轨上方的起止时间输入框：应用后同步播放器。"""
        track = self._find(uid)
        if track is None:
            return
        self._select(uid)
        self._on_params_committed(uid)
        self.lbl_status.setText(
            f"音轨{self.tracks.index(track) + 1} 起止："
            f"{_fmt_sec(track.trim_start)} → {_fmt_sec(track.trim_end_eff())}")

    def _on_seek(self, seconds):
        self._clear_range()
        self._safe_player("seek_to", seconds)

    def _seek_relative(self, delta):
        self._clear_range()
        self._safe_player("seek_by", delta)

    def _clear_range(self):
        if not self._range_active:
            return
        self._range_active = False
        try:
            self.player.set_play_range(None, None)
        except Exception:  # noqa: BLE001
            pass
        self._update_ctrl_icons()

    # ---------- 播放控制 ----------
    def _toggle_play(self):
        if self._range_active:
            self._clear_range()
        self._safe_player("toggle")

    def _toggle_range_play(self):
        """区间播放：遍历全部有效音轨，从最早起点播到最晚终点（一次）。"""
        active = [t for t in self.tracks
                  if t.path and t.trim_length() > 0 and not t.mute]
        if not active:
            self.lbl_status.setText("没有可播放的音轨")
            return
        start = min(float(t.offset) for t in active)
        end = max(float(t.timeline_end()) for t in active)
        if end - start < 0.05:
            self.lbl_status.setText("音轨区间太短")
            return
        if self._range_active and self._playing:
            self._safe_player("pause")
            return
        self.player.set_play_range(start, end)
        self._range_active = True
        self._safe_player("seek_to", start)
        self._safe_player("play")
        self._update_ctrl_icons()

    def _set_start_now(self):
        """把选中轨的左边缘移到当前播放位置（保持右边缘不动）。"""
        track = self._find(self.selected_uid)
        if track is None or not track.path or track.duration <= 0:
            self.lbl_status.setText("请先选中一条有文件的音轨")
            return
        t_abs = max(0.0, self._playhead_ms / 1000.0)
        end_abs = track.offset + track.trim_length()
        earliest = track.offset - track.trim_start
        target = max(earliest, min(t_abs, end_abs - 0.05))
        delta = target - track.offset
        track.offset = round(max(0.0, track.offset + delta), 3)
        track.trim_start = round(max(0.0, track.trim_start + delta), 3)
        self._on_params_committed(track.uid)
        self.lbl_status.setText(
            f"已设定开始：{_fmt_sec(track.trim_start)}")

    def _set_end_now(self):
        """把选中轨的右边缘移到当前播放位置（起点不动）。"""
        track = self._find(self.selected_uid)
        if track is None or not track.path or track.duration <= 0:
            self.lbl_status.setText("请先选中一条有文件的音轨")
            return
        t_abs = max(0.0, self._playhead_ms / 1000.0)
        latest = track.offset + (track.duration - track.trim_start)
        target = min(max(t_abs, track.offset + 0.05), latest)
        new_end = track.trim_start + (target - track.offset)
        track.trim_end = round(
            max(track.trim_start + 0.05, min(track.duration, new_end)), 3)
        self._on_params_committed(track.uid)
        self.lbl_status.setText(
            f"已设定结束：{_fmt_sec(track.trim_end_eff())}")

    # ---------- 播放器回调 ----------
    def _on_track_duration(self, uid, seconds):
        track = self._find(uid)
        if track is None:
            return
        track.duration = max(0.0, float(seconds or 0.0))
        if track.trim_end > track.duration > 0:
            track.trim_end = track.duration
        row = self.rows.get(uid)
        if row is not None:
            row.lane.update()
        self._refresh_total()

    def _on_position(self, ms):
        self._playhead_ms = max(0, int(ms))
        total = self._visual_total()
        ratio = (self._playhead_ms / (total * 1000.0)) if total > 0 else 0.0
        for row in self.rows.values():
            row.lane.set_progress(ratio)

    def _on_duration(self, _ms):
        self._refresh_total()

    def _on_player_ready(self, _duration):
        self._update_status()

    def _on_player_error(self, msg):
        self.lbl_status.setText(f"试听不可用：{str(msg)[:120]}")

    def _on_state(self, playing):
        was = self._playing
        self._playing = bool(playing)
        if was and not self._playing and self._range_active:
            # 区间播放是一次性的：真正从播放态停下时退出区间模式
            self._range_active = False
            try:
                self.player.set_play_range(None, None)
            except Exception:  # noqa: BLE001
                pass
        self._update_ctrl_icons()

    def _on_volume(self, value):
        self.lbl_volume.setText(f"{int(value)}%")
        self.player.set_volume(value / 100.0)

    def _safe_player(self, action, *args):
        try:
            fn = getattr(self.player, action)
            return fn(*args)
        except Exception as e:  # noqa: BLE001
            write_log(f"[音频工作台] 试听操作失败({action})：{str(e)[:160]}")
            self.lbl_status.setText(f"试听失败：{str(e)[:120]}")
            return None

    # ---------- 任务状态 ----------
    def _set_busy(self, on, text="", cancellable=False):
        self._busy = bool(on)
        # AUD-154：底部那套进度条/取消按钮已删除，进度和取消统一由遮罩层提供
        for w in (self.btn_add, self.btn_sep, self.btn_export, self.combo_fmt,
                  self.btn_set_start, self.btn_rewind,
                  self.btn_play_range, self.btn_play, self.btn_forward,
                  self.btn_set_end, self.sl_volume):
            w.setEnabled(not on)
        self.track_host.setEnabled(not on)
        overlay = getattr(self, "_busy_overlay", None)
        if overlay is not None:
            if on:
                self._sync_overlay_geometry()
                overlay.begin(text or "正在处理…", cancellable=cancellable)
                overlay.raise_()
            else:
                overlay.end()
        if not on:
            has = bool(self.selected_uid)
            for b in (self.btn_sep, self.btn_set_start,
                      self.btn_play_range, self.btn_set_end):
                b.setEnabled(has)
        if text:
            self.lbl_status.setText(text)

    def _on_task_progress(self, pct, text):
        # AUD-154：原来这里还更新底部一条永远 `setVisible(False)` 的进度条，
        # 实际进度只在忙碌浮层上显示 —— 那条死控件已删除。
        overlay = getattr(self, "_busy_overlay", None)
        if overlay is not None:
            overlay.set_progress(pct, text)
        if text:
            self.lbl_status.setText(text)

    def _cancel_task(self):
        if self._sep_thread is not None:
            self._sep_thread.cancel()
            self.lbl_status.setText("正在取消分离…")
            overlay = getattr(self, "_busy_overlay", None)
            if overlay is not None:
                overlay.set_text("正在取消分离…")
        elif self._render_thread is not None:
            self._render_thread.cancel()
            self.lbl_status.setText("正在取消导出…")
            overlay = getattr(self, "_busy_overlay", None)
            if overlay is not None:
                overlay.set_text("正在取消导出…")

    # ---------- 分离 ----------
    def _separate(self):
        if self._busy:
            return
        track = self._find(self.selected_uid)
        if track is None or not track.path:
            self.lbl_status.setText("请先选中一条有文件的音轨")
            return
        if len(self.tracks) + 2 > MAX_TRACKS:
            self.lbl_status.setText(
                f"最多 {MAX_TRACKS} 轨：分离会新增 2 轨，请先移除一条音轨")
            return
        if not stem_separator.find_model_path():
            self.lbl_status.setText("未找到分离模型（应随程序放在 bin/models）")
            if FramelessMessageBox is not None:
                FramelessMessageBox.information(
                    self, "音频分离",
                    "未找到 MDX-Net 分离模型。\n\n"
                    "该模型随程序放在 bin/models，请检查程序安装是否完整。")
            return
        self._sep_src_uid = track.uid
        self._set_busy(True, "正在分离音频…", cancellable=True)
        self._sep_thread = _SeparateThread(
            track.path, track,
            self.combo_fmt.currentData() or "wav", self._sep_signals)
        self._sep_thread.start()

    def _on_sep_done(self, ok, msg, res):
        self._sep_thread = None
        self._set_busy(False)
        if not ok:
            self.lbl_status.setText(msg or "分离失败")
            if msg and msg != "已取消" and FramelessMessageBox is not None:
                FramelessMessageBox.information(
                    self, "音频分离", f"分离失败：{msg}\n\n详见日志。")
            return
        res = res or {}
        src = self._find(self._sep_src_uid)
        if src is None:
            return
        idx = self.tracks.index(src)
        new_tracks = []
        for key in ("instrumental", "vocals"):
            p = str(res.get(key) or "")
            if not p:
                continue
            t = Track(path=p, offset=src.offset)
            new_tracks.append(t)
            self._load_peaks(t)
        if not new_tracks:
            self.lbl_status.setText("分离结束，但没有生成可用音轨")
            return
        src.mute = True
        self.player.update_track(src.uid, mute=True)
        row = self.rows.get(src.uid)
        if row is not None:
            row.chk_mute.setChecked(True)
            row.lane.update()
        self.tracks[idx + 1:idx + 1] = new_tracks
        self._rebuild_rows()
        self.player.set_tracks(self._entries(), keep_playback=True)
        self._select(new_tracks[0].uid)
        self._refresh_total()
        out = str(res.get("instrumental") or res.get("vocals") or "")
        self.lbl_status.setText(f"分离完成：新增 {len(new_tracks)} 轨，原轨已静音")
        if out and FramelessMessageBox is not None:
            r = FramelessMessageBox.question(
                self, "音频分离完成", "分离完成，已新增伴奏/人声两轨。\n\n要打开所在文件夹吗？",
                ["打开文件夹", "确定"])
            if r == "打开文件夹":
                open_folder(out)

    # ---------- 导出 ----------
    def _export(self):
        if self._busy:
            return
        active = [t for t in self.tracks
                  if t.path and os.path.isfile(t.path) and not t.mute]
        if not active:
            self.lbl_status.setText("没有可导出的音轨（空轨或已静音）")
            return
        first = active[0]
        out_dir = os.path.dirname(first.path) or config.editor_output_dir()
        # 2026-11-27（用户）：导出默认格式统一为 MP3；分离仍默认 WAV（见工具栏）。
        dlg = _ExportDialog(self, self.dark_mode, "mp3", out_dir)
        if dlg.exec() != FramelessDialog.Accepted:
            dlg.deleteLater()
            return
        opts = dlg.values()
        dlg.deleteLater()
        ext = ".mp3" if opts["format"] == "mp3" else ".wav"
        dst = mt.default_output_path(active, ext,
                                     out_dir=opts.get("out_dir") or out_dir)
        if not dst:
            self.lbl_status.setText("无法确定输出路径")
            return
        try:
            self.player.pause()
        except Exception:  # noqa: BLE001
            pass
        self._last_add = bool(opts.get("add"))
        self._set_busy(True, "正在导出音频…", cancellable=True)    # AUD-156：可取消
        items = [{
            "path": t.path, "offset": t.offset, "trim_start": t.trim_start,
            "trim_end": t.trim_end, "gain_db": t.gain_db, "mute": t.mute,
        } for t in self.tracks]
        self._render_thread = _RenderThread(items, dst, opts, self._render_signals)
        self._render_thread.start()

    def _on_render_done(self, ok, msg, dst):
        self._render_thread = None
        self._set_busy(False)
        if not ok:
            if msg == "已取消":
                self.lbl_status.setText("已取消导出")
                return
            self.lbl_status.setText(f"导出失败：{(msg or '')[:120]}")
            if msg and FramelessMessageBox is not None:
                FramelessMessageBox.information(
                    self, "导出音频", f"导出失败：{msg}\n\n详见日志。")
            return
        self.lbl_status.setText(f"已导出：{dst}")
        if self._last_add:
            active = [t for t in self.tracks if t.path]
            if (len(active) == 1 and not active[0].is_trimmed()
                    and active[0].offset <= 0.001):
                self.files_converted.emit([(active[0].path, dst, False, True)])
            else:
                self.files_separated.emit([dst])
        if FramelessMessageBox is not None:
            r = FramelessMessageBox.question(
                self, "导出完成", f"已导出：\n{dst}\n\n要打开所在文件夹吗？",
                ["打开文件夹", "确定"])
            if r == "打开文件夹":
                open_folder(dst)

    # ---------- 右键菜单 ----------
    def _on_lane_menu(self, uid, pos):
        track = self._find(uid)
        if track is None:
            return
        self._select(uid)
        menu = QMenu(self)
        act_sep = menu.addAction("分离此音轨…")
        act_restore = menu.addAction("恢复整段")
        menu.addSeparator()
        act_open = menu.addAction("打开所在文件夹")
        act_remove = menu.addAction("移除音轨")
        act_delete = menu.addAction("删除源文件…")
        has_file = bool(track.path and os.path.isfile(track.path))
        act_sep.setEnabled(has_file)
        act_restore.setEnabled(has_file)
        act_open.setEnabled(has_file)
        act_delete.setEnabled(has_file)
        action = menu.exec(pos)
        if action is act_sep:
            self._separate()
        elif action is act_restore:
            track.trim_start = 0.0
            track.trim_end = 0.0
            self._on_params_committed(uid)
            self._refresh_total()
        elif action is act_open:
            open_folder(track.path)
        elif action is act_remove:
            self._remove_track(uid)
        elif action is act_delete:
            self._delete_source(track)

    def _delete_source(self, track):
        path = track.path
        if not path:
            return
        try:
            target = os.path.normcase(os.path.abspath(path))
        except Exception:  # noqa: BLE001
            target = path
        for other in self.tracks:
            if other.uid == track.uid or not other.path:
                continue
            try:
                cur = os.path.normcase(os.path.abspath(other.path))
            except Exception:  # noqa: BLE001
                cur = other.path
            if cur == target:
                self.lbl_status.setText("该文件还被另一条音轨使用，已取消删除")
                return
        if FramelessMessageBox is not None:
            r = FramelessMessageBox.question(
                self, "删除源文件", f"确定删除源文件？\n\n{path}", ["删除", "取消"])
            if r != "删除":
                return
        self._remove_track(track.uid)
        try:
            os.remove(path)
            self.lbl_status.setText("源文件已删除")
        except OSError as e:
            write_log(f"[音频工作台] 删除源文件失败：{str(e)[:160]}")
            self.lbl_status.setText(f"删除失败：{str(e)[:100]}")

    # ---------- 对外 ----------
    def release_source_everywhere(self, path):
        try:
            target = os.path.normcase(os.path.abspath(str(path or "")))
        except Exception:  # noqa: BLE001
            target = str(path or "")
        for track in list(self.tracks):
            try:
                cur = os.path.normcase(os.path.abspath(track.path))
            except Exception:  # noqa: BLE001
                cur = track.path
            if cur and cur == target:
                self._remove_track(track.uid)

    def set_dark_mode(self, dark):
        self.dark_mode = bool(dark)
        try:
            self._dlg_last_theme = None
            self._apply_theme()
        except Exception:  # noqa: BLE001
            pass
        self.refresh_theme(dark)

    def refresh_theme(self, _dark=None):
        overlay = getattr(self, "_busy_overlay", None)
        if overlay is not None:
            overlay.set_theme(self.dark_mode)
        self.ruler.update()
        for row in self.rows.values():
            row.lane.update()
        self._sync_window_buttons()
        self._update_ctrl_icons()
        self._sync_overlay_geometry()

    def _sync_overlay_geometry(self):
        overlay = getattr(self, "_busy_overlay", None)
        if overlay is None:
            return
        content = self.content_layout.parentWidget()
        if content is not None:
            overlay.setGeometry(content.rect())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._sync_overlay_geometry()

    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() == QEvent.WindowStateChange:
            self._sync_window_buttons()

    def stop(self):
        try:
            self.player.stop_and_release()
        except Exception:  # noqa: BLE001
            pass
        self._range_active = False
        if self._sep_thread is not None:
            self._sep_thread.cancel()
        # AUD-156 复核：导出线程也要取消，关窗/退出后不再继续写 `.part`
        if self._render_thread is not None:
            self._render_thread.cancel()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_theme(self.dark_mode)

    def closeEvent(self, ev):
        AudioWorkbenchDialog._instance = None
        self.stop()
        super().closeEvent(ev)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent):
        files = [u.toLocalFile() for u in event.mimeData().urls()]
        if files:
            self.add_paths(files)
        event.acceptProposedAction()
