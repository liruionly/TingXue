# -*- coding: utf-8 -*-
"""2.0 M5.11：歌曲播放模式（点播放条左下角封面进入）。

版式参考用户给的酷狗/洛雪截图：
  · 左侧大封面 + 歌曲名 / 艺术家 / 专辑名；
  · 右侧居中滚动歌词，当前句用强调色加粗；
  · 底部整宽细进度线 + 时间 + 上一首 / 播放暂停 / 下一首；
  · 收起按钮不在这里，由主壳标题栏右上角（最小化左侧）承担。

本页只负责"显示 + 发意图"，不碰播放器/引擎；所有动作通过信号回主壳：
    transport_requested(str) -> "prev" / "play_pause" / "next" / "loop" / "mute"
    seek_requested(float)     -> 0.0~1.0（松手才发）
    eq_requested()            -> 打开 EQ
    desktop_lyric_toggled(bool) -> 桌面歌词开关
    queue_toggled(bool)       -> 当前列表开关
"""
import os

from PySide6.QtCore import (
    QElapsedTimer, QPoint, QPointF, QRectF, Qt, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter,
    QPainterPath, QPalette, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

import config
from utils import blur_pixmap, format_ms, main_icon_path, music_icon_path

try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme

try:
    from core import lyrics as _lyrics
except ImportError:  # pragma: no cover
    import lyrics as _lyrics

_COVER = 300
# 2026-11-11（用户）：缩到 160px 保留封面轮廓，放大后再补一次真高斯模糊去台阶感。
_BG_BLUR_SIDE = 160
_BG_BLUR_RADIUS = 12
# 曲名去扩展名时只认已知音频后缀（避免误截 "Mr. Brightside" 这类曲名）
_AUDIO_EXTS = {str(e).lower() for e in config.AUDIO_EXTENSIONS}
# §8.269（用户）：播放模式歌词照洛雪 —— 可见 11 行（原来 7 行）、字号放大、
# 当前句居中并逐字填充，滚动/换行都是平滑动画（不再是整行硬切）。
_LYRIC_ROWS = 11
_LYRIC_BASE_RATIO = 1.45      # 普通行字号 = 界面字号 × 1.45（默认 14 → 20px）
_LYRIC_CUR_SCALE = 1.22       # 当前行 = 普通行 × 1.22（≈25px，洛雪两侧字号差不大）
_LYRIC_ROW_FACTOR = 2.00      # 行高 = 普通行字号 × 2.0
_LYRIC_TICK_MS = 33           # 内部节拍：滚动补间 + 逐字进度外推（30fps）
# §8.274（用户）：换行先高亮、300ms 后再滚动；滚动补间速度减半。
_LYRIC_SCROLL_DELAY_MS = 300
_LYRIC_SCROLL_EASE = 0.11
# §8.307（用户："未播放和已播放字体在某些背景下不清楚，色差太小"）：歌词不再直接用主题
# `sub`（暗 #9A9AA2 / 亮 #888890，都在中灰），而是按模式各选一档**离背景更远**的灰 ——
# 黑夜提亮、白天压暗；渐隐下限也从 80 提到 118，最远那几句不至于糊成一片。
_LYRIC_SUB_DARK = "#F0F0F6"
_LYRIC_SUB_LIGHT = "#3A3A42"
_LYRIC_ALPHA_TOP = 236        # 紧邻当前句的两侧行
_LYRIC_ALPHA_STEP = 30        # 每远一行递减
_LYRIC_ALPHA_FLOOR = 124      # 再远也不低于这个（原 80，暗背景上几乎看不见）


class _LyricView(QWidget):
    """洛雪式滚动歌词（§8.269）：当前句居中、上下渐隐、逐字填充、平滑滚动。

    为什么自绘而不是堆 QLabel：
      · 逐字填充需要**按宽度裁剪**当前行（已唱部分上强调色），QLabel 做不到；
      · 平滑滚动需要一个连续的小数偏移量，QLabel + 布局只能整行跳；
      · 11 行 × 30fps 的文本重绘很便宜，反而省掉 11 个控件的布局开销。

    进度来源：`set_progress(pos, playing)` 由主壳 5Hz 喂入；内部用单调外推
    补到 30fps（最多领先引擎 260ms，暂停时停在外推值上），所以逐字是连续的，
    不是 200ms 一格一格跳。

    2026-11-23（用户）：当前句右侧加一条虚线 + 时间 + 悬浮播放按钮；
    歌词区可上下拖拽做**预览**（不改进度）：播放中停手 3 秒自动回到当前句，
    暂停时预览一直保留；只有点虚线上的播放按钮才从该句起播。
    """

    # 用户：点虚线上的悬浮播放按钮 → 从该行开始播放
    play_line_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._lines = []
        self._char_map = {}
        self._pc = None
        self._idx = -1
        self._pos = 0
        self._pos_est = 0
        self._pos_ts = 0
        self._playing = False
        self._frac = 0.0
        self._scroll = 0.0
        self._scroll_target = 0.0
        self._pending_scroll_target = None
        self._scroll_delay = QTimer(self)
        self._scroll_delay.setSingleShot(True)
        self._scroll_delay.setInterval(_LYRIC_SCROLL_DELAY_MS)
        self._scroll_delay.timeout.connect(self._commit_scroll_delay)
        self._accent = QColor("#4FC3F7")
        self._fg = QColor("#E8E8E8")
        self._sub = QColor(_LYRIC_SUB_DARK)
        self._fonts = {}
        self._dark = False
        self._icon_cache = {}
        # 2026-11-23（用户）：歌词区拖拽跳转的状态
        self._dragging = False
        self._drag_idx = -1
        self._drag_moved = False
        # 拖拽后的"预览行"（-1 = 没有预览，标记跟随当前播放行）。
        # 用户：拖拽只预览；播放中停手 3 秒自动回到当前播放行；暂停时一直保留。
        self._preview_idx = -1
        self._revert_timer = QTimer(self)
        self._revert_timer.setSingleShot(True)
        self._revert_timer.setInterval(3000)
        self._revert_timer.timeout.connect(self.clear_preview)
        self._press_y = 0.0
        self._scroll0 = 0.0
        self._btn_rect = QRectF()      # 悬浮播放按钮的命中区（每帧更新）
        self._btn_press = False
        self.setMouseTracking(True)
        # 2026-11-23（用户）：全屏时歌词/字号随播放页尺寸放大（按逻辑像素，
        # 因此天然跟随屏幕分辨率与 DPI 缩放）
        self._view_scale = 1.0
        self._clock = QElapsedTimer()
        self._clock.start()
        self._tick = QTimer(self)
        self._tick.setInterval(_LYRIC_TICK_MS)
        self._tick.timeout.connect(self._on_tick)

    # ---------------------------------------------------------------- 数据
    def set_theme(self, dark, accent):
        c = _theme.theme_colors(bool(dark))
        self._accent = QColor(accent) if accent else QColor(c["accent"])
        self._fg = QColor(c["fg"])
        # §8.307：歌词底色按模式单独取，不走主题 `sub`
        self._sub = QColor(_LYRIC_SUB_DARK if dark else _LYRIC_SUB_LIGHT)
        self._dark = bool(dark)
        self._fonts.clear()
        self._icon_cache.clear()       # play_circle 黑白两枚随主题换
        self.update()

    def set_view_scale(self, scale):
        """全屏/大窗口时放大歌词字号与行高（`scale` 由播放页按尺寸算）。"""
        try:
            scale = max(0.8, min(4.0, float(scale)))
        except Exception:  # noqa: BLE001
            scale = 1.0
        if abs(scale - self._view_scale) < 0.01:
            return
        self._view_scale = scale
        self._fonts.clear()
        # 行高变了：当前句（或预览句）重新定位到视图中心，避免放大后停在半截
        _center = self._preview_idx if self.has_preview() else self._idx
        if self._lines and _center >= 0:
            t = self._scroll_for(_center)
            self._scroll = self._scroll_target = t
            self._pending_scroll_target = None
            if self._scroll_delay.isActive():
                self._scroll_delay.stop()
        self.update()

    def set_lines(self, lines, chars=None):
        """整批换歌词。`chars` = `[(ms, text, [(s,d,seg),…]), …]`（真逐字表，可空）。"""
        self._lines = list(lines or [])
        cmap = {}
        for c in (chars or []):
            try:
                cmap[(int(c[0]), str(c[1]))] = c[2]
            except Exception:  # noqa: BLE001
                continue
        self._char_map = cmap
        self._pc = None
        self._idx = -1
        self._preview_idx = -1
        if self._revert_timer.isActive():
            self._revert_timer.stop()
        self._frac = 0.0
        self._pos_est = 0
        self._scroll = 0.0
        self._scroll_target = 0.0
        self._pending_scroll_target = None
        if self._scroll_delay.isActive():
            self._scroll_delay.stop()
        self.update()

    def set_index(self, index):
        try:
            index = int(index)
        except Exception:  # noqa: BLE001
            index = -1
        if index == self._idx:
            return
        self._idx = index
        # 拖拽/预览期间不跟随引擎滚动（否则预览会被"当前句"拽回去），
        # 结束后再按真实当前句重新定位。
        if self._dragging or self.has_preview():
            return
        target = self._scroll_for(index)
        # 首次定位直接从目标开始（否则第一句会从顶部"滑"到中间）
        if abs(self._scroll) < 1.0:
            self._scroll_target = target
            self._scroll = target
            self._pending_scroll_target = None
            if self._scroll_delay.isActive():
                self._scroll_delay.stop()
        else:
            # §8.274（用户）：高亮立即换行，滚动延后 300ms；
            # 300ms 内再次换行则重新计时，始终以最后一行为准。
            self._pending_scroll_target = target
            self._scroll_delay.start()
        self._ensure_tick()

    def _commit_scroll_delay(self):
        if self._pending_scroll_target is None:
            return
        self._scroll_target = self._pending_scroll_target
        self._pending_scroll_target = None
        self._ensure_tick()

    def _scroll_for(self, index):
        """当前行停在**垂直中心上移一行**的位置（§8.273，用户对照洛雪）。

        不再 `max(0)`：第一句从中间开始显示，而不是贴在最上方。
        """
        row = self._row_h()
        return index * row - (self.height() - row) / 2.0 + row

    def set_progress(self, pos_ms, playing=False):
        self._pos = max(0, int(pos_ms or 0))
        self._pos_ts = self._clock.elapsed()
        self._playing = bool(playing)
        # 预览的存留只跟播放状态有关：播放中停手 3 秒回当前句，暂停时一直保留。
        if self.has_preview():
            if self._playing:
                if not self._revert_timer.isActive():
                    self._revert_timer.start()
            else:
                self._revert_timer.stop()
        self._refresh_frac(self._pos)
        self._ensure_tick()

    # ---------------------------------------------------------------- 几何/字体
    def _base_px(self):
        try:
            base = float(config.ui_font_size()) * _LYRIC_BASE_RATIO
        except Exception:  # noqa: BLE001
            base = 18.0
        return max(15.0, base * self._view_scale)

    def _row_h(self):
        return self._base_px() * _LYRIC_ROW_FACTOR

    def _font(self, size, bold=False):
        key = (int(round(size)), bool(bold))
        f = self._fonts.get(key)
        if f is None:
            f = QFont(self.font())
            f.setPixelSize(max(8, int(round(size))))
            f.setBold(bool(bold))
            self._fonts[key] = f
        return f

    def paintEvent(self, _e):
        self._btn_rect = QRectF()      # 每帧按实际标记重算命中区
        if not self._lines:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        w, h = self.width(), self.height()
        row = self._row_h()
        base = self._base_px()
        cur_size = base * _LYRIC_CUR_SCALE
        first = max(0, int(self._scroll // row) - 1)
        last = min(len(self._lines), int((self._scroll + h) // row) + 2)
        cur = self._marker_row()
        # 用户 2026-11-23：虚线/时间/播放按钮**只在拖拽预览时**出现；
        # 正常播放（以及预览自动回位后）不显示，当前句只保留高亮。
        marker_on = bool(self._dragging or self.has_preview())
        cur_box = None
        for i in range(first, last):
            text = str(self._lines[i][1] or "")
            y = i * row - self._scroll
            d = abs(i - cur)
            if i == cur:
                # 文字为空也要画标记（虚线/时间/播放按钮不依赖文字）；
                # 拖拽预览行不是正在播放的那句 → 不做逐字填充（否则会借到别句的进度）
                cur_box = (self._draw_current(p, text, y, w, row, cur_size,
                                              fill=(i == self._idx),
                                              reserve=marker_on)
                           if text else (w / 2.0, 0.0))
                continue
            if not text:
                continue
            size = base if d == 1 else base * 0.92
            # 2026-11-23（用户）：从下边缘进入 / 从上边缘退出的一行做淡入淡出。
            # 淡变带约 0.85 行高，配合换行滚动缓动 ≈ 500ms。
            _fade = self._edge_fade(y, row, h)
            if _fade <= 0.01:
                continue
            col = QColor(self._sub)
            # §8.307：渐隐下限 80 → 118（原值在暗背景上几乎消失，读不出"还有下一句"）
            _alpha = max(_LYRIC_ALPHA_FLOOR,
                         _LYRIC_ALPHA_TOP - max(0, d - 1) * _LYRIC_ALPHA_STEP)
            col.setAlpha(max(1, int(round(_alpha * _fade))))
            p.setFont(self._font(size))
            p.setPen(col)
            p.drawText(QRectF(0, y, w, row), Qt.AlignCenter, text)
        if cur_box is not None and marker_on:
            self._draw_marker(p, w, h, row, cur, cur_box)

    @staticmethod
    def _edge_fade(y, row, h):
        """行在歌词区上下边缘的可见淡变系数（0 = 刚好在边缘外，1 = 完全进入）。

        下边缘：行从下方进入时淡入；上边缘：行向上退出时淡出。带宽取 0.85 行高，
        与 `_LYRIC_SCROLL_EASE` 的换行滚动叠加后视觉时长约 500ms。
        """
        band = max(1.0, row * 0.85)
        top_f = (y + row) / band          # 上边缘：行底越往下越亮
        bot_f = (h - y) / band            # 下边缘：行顶越往上越亮
        return max(0.0, min(1.0, top_f, bot_f))

    def _draw_current(self, p, text, y, w, row, size, fill=True, reserve=False):
        # 2026-11-23（用户）：拖拽预览时当前句左右要留出「时间 / 播放按钮」的位置，
        # 文字在剩下的区间里居中；正常播放不显示标记，就按整宽居中（与其它行一致）。
        base = self._base_px()
        pad_l = max(40.0, base * 2.3) if reserve else 0.0
        pad_r = max(28.0, base * 1.5) if reserve else 0.0
        span = max(40.0, w - pad_l - pad_r)
        avail = max(40.0, span - (8.0 if reserve else 24.0))
        # 单行显示：太宽就逐级缩字号（逐字裁剪按单行宽度算，换行会失准）
        for _ in range(12):
            fm = QFontMetrics(self._font(size, True))
            tw = fm.horizontalAdvance(text)
            if tw <= avail:
                break
            size *= 0.94
        font = self._font(size, True)
        fm = QFontMetrics(font)
        tw = float(fm.horizontalAdvance(text))
        x = pad_l + (span - tw) / 2.0
        rect = QRectF(pad_l, y, span, row)
        # 未唱：副色（灰）—— 与已唱的强调色有明显色相/明度差，逐字边界才看得清
        p.setFont(font)
        idle = QColor(self._sub)
        idle.setAlpha(_LYRIC_ALPHA_TOP)
        p.setPen(idle)
        p.drawText(rect, Qt.AlignCenter, text)
        # 已唱：强调色 + 按宽度裁剪（真逐字；没有逐字表时是估算进度）
        if fill and self._frac > 0.001:
            p.save()
            p.setClipRect(QRectF(x, y, tw * self._frac, row))
            p.setPen(self._accent)
            p.drawText(rect, Qt.AlignCenter, text)
            p.restore()
        return x, tw

    # ------------------------------------------------- 当前句标记（时间/虚线/播放）
    def _marker_row(self):
        """标记落在哪一行：拖拽中跟手，松手后停在预览行，否则就是当前播放行。"""
        if self._dragging and 0 <= self._drag_idx < len(self._lines):
            return self._drag_idx
        if self.has_preview():
            return self._preview_idx
        return self._idx

    def has_preview(self):
        return 0 <= self._preview_idx < len(self._lines)

    def clear_preview(self):
        """结束预览：标记与滚动都回到当前播放句（播放中 3 秒自动走这里）。"""
        if self._dragging:
            return
        self._revert_timer.stop()
        if self._preview_idx < 0:
            return
        self._preview_idx = -1
        self._scroll_target = self._scroll_for(self._idx)
        self._ensure_tick()
        self.update()

    def _play_icon(self):
        key = bool(self._dark)
        ic = self._icon_cache.get(key)
        if ic is None:
            try:
                ic = QIcon(main_icon_path("play_circle", key))
            except Exception:  # noqa: BLE001
                ic = QIcon()
            self._icon_cache[key] = ic
        return ic

    def _draw_marker(self, p, w, h, row, idx, box):
        """当前句（或拖拽到的句）上的：最左时间 + 一条虚线 + 最右悬浮播放按钮。

        用户 2026-11-23 给的效果图：时间在歌词区最左侧，虚线从时间右侧一直拉到
        最右侧的播放按钮；虚线在**文字处断开**（截图里文字两侧各留一小段）。
        播放按钮无背景无边框，只用已入库的 `play_circle` 黑白图标。
        """
        if not (0 <= idx < len(self._lines)):
            return
        y = idx * row - self._scroll
        cy = y + row / 2.0
        if cy < -row or cy > h + row:
            return
        base = self._base_px()
        # ---- 时间（该句的起始时间，拖拽时就是"拖到的这一句"的时间）
        tpx = max(10, int(round(base * 0.62)))
        tfm = QFontMetrics(self._font(tpx, True))
        try:
            ms = int(self._lines[idx][0] or 0)
        except Exception:  # noqa: BLE001
            ms = 0
        tstr = format_ms(ms)
        tw = float(tfm.horizontalAdvance(tstr))
        p.setFont(self._font(tpx, True))
        p.setPen(self._accent)
        p.drawText(QRectF(2, y, tw + 8, row), Qt.AlignLeft | Qt.AlignVCenter, tstr)
        # ---- 悬浮播放按钮（最右侧；只画图标，无底无框）
        side = max(18, min(int(round(base * 1.02)), max(16, int(row * 0.66))))
        btn = QRectF(w - side - 2, cy - side / 2.0, side, side)
        self._btn_rect = btn
        icon = self._play_icon()
        if not icon.isNull():
            icon.paint(p, btn.toRect(), Qt.AlignCenter)
        else:                          # 图标缺失时的兜底：一个细圆 + 三角
            p.save()
            pen = QPen(self._accent)
            pen.setWidthF(1.4)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(btn.adjusted(1, 1, -1, -1))
            tri = QPainterPath()
            tri.moveTo(btn.left() + side * 0.40, btn.top() + side * 0.30)
            tri.lineTo(btn.left() + side * 0.40, btn.top() + side * 0.70)
            tri.lineTo(btn.left() + side * 0.70, cy)
            tri.closeSubpath()
            p.setPen(Qt.NoPen)
            p.setBrush(self._accent)
            p.drawPath(tri)
            p.restore()
        # ---- 虚线：时间右侧 → 文字左侧；文字右侧 → 按钮左侧
        dash = QColor(self._sub)
        dash.setAlpha(96)
        pen = QPen(dash)
        pen.setWidthF(1.3)
        pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        x0 = float(box[0])
        x1 = float(box[0] + box[1])
        left_a = tw + 12.0
        if x0 - 10.0 > left_a:
            p.drawLine(QPointF(left_a, cy), QPointF(x0 - 10.0, cy))
        right_a = x1 + 10.0
        right_b = btn.left() - 12.0
        if right_b > right_a:
            p.drawLine(QPointF(right_a, cy), QPointF(right_b, cy))

    # ---------------------------------------------------------------- 拖拽跳转
    def _scroll_bounds(self):
        if not self._lines:
            return 0.0, 0.0
        lo = self._scroll_for(0)
        hi = self._scroll_for(len(self._lines) - 1)
        return min(lo, hi), max(lo, hi)

    def _center_index(self):
        """按当前滚动偏移反算"停在中间的是哪一句"（`_scroll_for` 的逆运算）。"""
        row = max(1.0, self._row_h())
        i = int(round((self._scroll + (self.height() - row) / 2.0 - row) / row))
        return max(0, min(len(self._lines) - 1, i))

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or not self._lines:
            super().mousePressEvent(e)
            return
        pos = e.position()
        # 一动手就冻结"3 秒自动回位"，避免拖到一半标记被计时器抢走
        self._revert_timer.stop()
        if self._btn_rect.contains(pos):
            self._btn_press = True
            return
        self._dragging = True
        self._drag_moved = False
        self._press_y = float(pos.y())
        self._scroll0 = float(self._scroll)
        self._drag_idx = self._preview_idx if self.has_preview() else self._center_index()
        self.update()

    def mouseMoveEvent(self, e):
        if self._dragging:
            dy = float(e.position().y()) - self._press_y
            if abs(dy) > 3.0:
                self._drag_moved = True
            lo, hi = self._scroll_bounds()
            self._scroll = max(lo, min(hi, self._scroll0 - dy))
            self._scroll_target = self._scroll
            self._drag_idx = self._center_index()
            self.update()
            return
        if self._btn_rect.contains(e.position()):
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.unsetCursor()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            super().mouseReleaseEvent(e)
            return
        if self._btn_press:
            self._btn_press = False
            if self._btn_rect.contains(e.position()):
                idx = self._marker_row()
                if 0 <= idx < len(self._lines):
                    self.play_line_requested.emit(int(idx))
            elif self._playing and self.has_preview():
                self._revert_timer.start()     # 没点中 → 继续按 3 秒规则计时
            self.update()
            return
        if not self._dragging:
            return
        self._dragging = False
        moved = self._drag_moved
        idx = self._drag_idx
        if moved and 0 <= idx < len(self._lines):
            # 用户：拖拽只预览，不改进度 —— 停在这一句上，等 3 秒（播放中）
            # 或用户操作（暂停时一直保留）。
            self._preview_idx = idx
            self._scroll_target = self._scroll_for(idx)
            if self._playing:
                self._revert_timer.start()
            else:
                self._revert_timer.stop()
        else:
            # 只是点了一下没拖：不改变预览，也不动滚动
            if self._playing and self.has_preview():
                self._revert_timer.start()
        self._ensure_tick()
        self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.unsetCursor()

    # ---------------------------------------------------------------- 节拍
    def _refresh_frac(self, pos_ms):
        if not self._lines or self._idx < 0 or self._idx >= len(self._lines):
            self._frac = 0.0
            return
        if self._pc is None:
            self._pc = _lyrics.per_char_ms(self._lines)
        try:
            self._frac = float(_lyrics.karaoke_frac(
                self._lines, self._char_map, self._idx, int(pos_ms), self._pc) or 0.0)
        except Exception:  # noqa: BLE001
            self._frac = 0.0

    def _on_tick(self):
        now = self._clock.elapsed()
        # 单调外推：最多领先引擎 260ms（暂停时用引擎原值）
        est = self._pos
        if self._playing:
            est = self._pos + min(260, max(0, now - self._pos_ts))
        self._pos_est = est
        self._refresh_frac(est)
        moved = abs(self._scroll - self._scroll_target)
        if moved > 0.3:
            self._scroll += (self._scroll_target - self._scroll) * _LYRIC_SCROLL_EASE
            if abs(self._scroll - self._scroll_target) <= 0.3:
                self._scroll = self._scroll_target
        self.update()
        if not self._playing and abs(self._scroll - self._scroll_target) <= 0.3:
            self._tick.stop()

    def _ensure_tick(self):
        if not self.isVisible():
            if self._tick.isActive():
                self._tick.stop()
            return
        if not self._tick.isActive():
            self._tick.start()

    def showEvent(self, e):
        super().showEvent(e)
        self._ensure_tick()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._tick.stop()
        # 离开播放页：预览作废（下次进来按真实播放进度重新定位）
        self._revert_timer.stop()
        self._preview_idx = -1
        self._dragging = False
        self._scroll_target = self._scroll_for(self._idx)
        self._scroll = self._scroll_target

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._pending_scroll_target = None
        if self._scroll_delay.isActive():
            self._scroll_delay.stop()
        _center = self._preview_idx if self.has_preview() else self._idx
        self._scroll_target = self._scroll_for(_center)
        self._scroll = self._scroll_target
        self.update()

    # ---------------------------------------------------------------- 自检口
    def visible_rows(self):
        return _LYRIC_ROWS

    def fill_fraction(self):
        """当前句"已唱几成" 0~1（探针不用截图就能验逐字）。"""
        return float(self._frac)

    def current_index(self):
        return int(self._idx)


class _SeekLine(QWidget):
    """播放模式底部的整宽细进度线（与主壳播放条顶部那条同口径）。"""

    seek_requested = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(5)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self._ratio = 0.0
        self._dragging = False
        self._track = QColor("#3a3a3e")
        self._accent = QColor("#4FC3F7")
        # §8.310：中间层"已缓冲/已整首缓存"；None = 不画（在线流缓冲未知）
        self._buf = None
        self._buffer_color = QColor("#5a5a60")

    def set_colors(self, track, accent, buffer=None):
        self._track = QColor(track)
        self._accent = QColor(accent)
        if buffer is not None:
            self._buffer_color = QColor(buffer)
        self.update()

    def set_buffer(self, ratio):
        if ratio is not None:
            ratio = max(0.0, min(1.0, float(ratio)))
        if ratio != self._buf:
            self._buf = ratio
            self.update()

    def set_progress(self, pos, dur):
        if self._dragging:
            return
        self._ratio = max(0.0, min(1.0, (float(pos) / float(dur)))) if dur else 0.0
        self.update()

    def _at(self, x):
        return max(0.0, min(1.0, float(x) / max(1, self.width())))

    def paintEvent(self, _e):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, self._track)
        if self._buf is not None and self._buf > 0:
            bw = int(w * self._buf)
            if bw > 0:
                p.fillRect(0, 0, bw, h, self._buffer_color)
        fw = int(w * self._ratio)
        if fw > 0:
            p.fillRect(0, 0, fw, h, self._accent)
        if self._dragging:
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(Qt.NoPen)
            p.setBrush(self._accent)
            p.drawEllipse(QPointF(min(fw, w - 1), h / 2.0), 5, 5)

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        self._dragging = True
        self._ratio = self._at(e.position().x())
        self.update()

    def mouseMoveEvent(self, e):
        if self._dragging:
            self._ratio = self._at(e.position().x())
            self.update()

    def mouseReleaseEvent(self, e):
        if not self._dragging:
            return
        self._dragging = False
        self._ratio = self._at(e.position().x())
        self.update()
        self.seek_requested.emit(self._ratio)


class _PageSpectrum(QWidget):
    """播放页全宽频谱（2026-11-19 用户）：透明底、镜像曲线、主题底色淡淡一笔。

    数据来自 `ListMeter.bands`（真 FFT）；本控件只负责画，不碰音频线程。
    上边界 = 封面下边缘，下边界 = 进度条上边缘，左右铺满整页。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._levels = [0.0] * 24
        self._targets = [0.0] * 24
        self._enabled = True
        self._color = QColor(255, 255, 255, 84)

    def set_enabled(self, on):
        self._enabled = bool(on)
        self.update()

    def set_theme(self, dark):
        """黑夜比背景略浅、白天略深；整体约 41% 不透明度。"""
        try:
            c = _theme.theme_colors(bool(dark))
            bg = QColor(c["bg"])
            target = QColor(255, 255, 255) if dark else QColor(0, 0, 0)
            k = 0.36 if dark else 0.28
            col = QColor(int(bg.red() * (1 - k) + target.red() * k),
                         int(bg.green() * (1 - k) + target.green() * k),
                         int(bg.blue() * (1 - k) + target.blue() * k))
            col.setAlpha(104)
            self._color = col
        except Exception:  # noqa: BLE001
            pass
        self.update()

    def set_backdrop_rgb(self, r, g, b):
        """2026-11-20（用户）：按频谱背后的**实际**底色挑线色。

        背景是封面模糊图 + 压色层，明暗随歌曲变化 —— 固定一条半透明白线
        在亮封面上会糊掉。这里取条带平均色：暗底提亮、亮底压暗，
        并保留一点背景色相，保证任何封面下都能看清。
        """
        try:
            bg = QColor(int(r), int(g), int(b))
            h, s, l, _a = bg.getHslF()
        except Exception:  # noqa: BLE001
            return
        if h < 0:
            h = 0.58
        if l < 0.55:
            col = QColor.fromHslF(h, min(0.40, s * 0.55), 0.84, 0.40)
        else:
            col = QColor.fromHslF(h, min(0.50, s * 0.65), 0.22, 0.40)
        if col != self._color:
            self._color = col
            self.update()


    def set_bands(self, bands):
        t = list(bands or [])
        if not t:
            t = [0.0] * len(self._levels)
        if len(t) != len(self._levels):
            self._levels = list(t)
            self._targets = list(t)
            self.update()
            return
        self._targets = t
        changed = False
        for i, tg in enumerate(t):
            cur = self._levels[i]
            nv = tg if tg > cur else cur + (tg - cur) * 0.30
            if abs(nv - cur) > 0.001:
                changed = True
            self._levels[i] = nv
        if changed:
            self.update()

    def paintEvent(self, _e):
        if not self._enabled:
            return
        lv = self._levels
        if not lv or max(lv) < 0.012:
            return
        w, h = self.width(), self.height()
        if w <= 8 or h <= 10:
            return
        n = len(lv)
        amp = max(2.0, h - 6.0)
        left, right = 4.0, w - 4.0
        if n > 1:
            xs = [left + (right - left) * i / (n - 1) for i in range(n)]
        else:
            xs = [w / 2.0]
        # 2026-11-19（用户）：不做镜像 —— 以进度条上沿为基线，向上长到封面下边缘
        ys = [h - 3.0 - min(1.0, max(0.0, lv[i])) * amp for i in range(n)]
        path = QPainterPath()
        path.moveTo(xs[0], h)
        path.lineTo(xs[0], ys[0])
        for i in range(n - 1):
            mx = (xs[i] + xs[i + 1]) / 2.0
            path.cubicTo(mx, ys[i], mx, ys[i + 1], xs[i + 1], ys[i + 1])
        path.lineTo(xs[-1], h)
        path.closeSubpath()
        g = QLinearGradient(0, 0, 0, h)
        edge = QColor(self._color)
        edge.setAlpha(max(0, int(self._color.alpha() * 0.40)))
        g.setColorAt(0.0, self._color)     # 上沿（曲线附近）更实
        g.setColorAt(1.0, edge)            # 底部渐隐
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawPath(path)


class NowPlayingPage(QWidget):
    transport_requested = Signal(str)
    seek_requested = Signal(float)
    eq_requested = Signal()
    desktop_lyric_toggled = Signal(bool)
    queue_toggled = Signal(bool)
    # 2026-11-18（用户）：播放页右下角与主播放条同位置的「收藏 / 下载」
    favorite_requested = Signal()
    download_requested = Signal()
    # 2026-11-18（用户）：右键「词」→ 锁定 / 解锁桌面歌词
    lyric_lock_requested = Signal()
    # 2026-11-23（用户）：全屏自适应 —— 封面/字号缩放比变化时通知主壳重刷 QSS
    view_scale_changed = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.dark_mode = False
        self._eq_on = False
        self._eq_available = True
        self._accent = QColor("#4FC3F7")
        self._bg_top = QColor("#2A2A2E")
        self._bg_bottom = QColor("#202022")
        self._cover_tint = None
        self._cover_pm = None
        # 2026-11-23（用户报"偶尔整窗卡一下"）：播放页 5Hz 同步去重用的缓存。
        # 曲名/图标没变就不再 setText / 新建 QIcon（后者会反复读 PNG、制造 GC 压力）。
        self._track_key = None
        self._state_play = None
        self._state_vol = None
        self._state_loop = None
        # 2026-11-23（用户）：播放页自适应缩放（正常窗口 = 1.0；全屏按高度放大）
        self._view_scale = 1.0
        # 2026-11-23（用户）：歌词拖拽跳转需要总时长把"行时间"换算成进度比例
        self._dur_ms = 0
        self._cover_side = _COVER
        self._fs_mode = False
        self._scale_timer = QTimer(self)
        self._scale_timer.setSingleShot(True)
        self._scale_timer.setInterval(80)          # 尺寸连续变化时只算最后一次
        self._scale_timer.timeout.connect(self._apply_view_scale)
        # 2026-11-19（用户）：播放页全宽频谱（数据来自 ListMeter.bands）
        self._meter = None
        self._spec_on = True
        self._spectrum = None
        # §2026-11-09：整页"封面辐射"背景 —— 把封面缩到很小再放大铺满，
        # 等价于一次廉价高斯模糊（几毫秒），按"封面 / 尺寸 / 明暗"缓存。
        self._bg_pixmap = None
        # 2026-11-10（用户）：播放模式下背景要一直铺到窗口顶部，标题栏也要用同一份
        # 背景。这里记录"本页上方被标题栏占掉的高度"，背景按整窗高计算。
        self._bg_extra_top = 0
        self._bg_timer = QTimer(self)
        self._bg_timer.setSingleShot(True)
        self._bg_timer.setInterval(60)
        self._bg_timer.timeout.connect(self._rebuild_bg)
        self._playing = False
        self._lines = []
        self._line_idx = -2
        self.lyric_view = None
        self._build()
        self.set_theme(False)
        self._spec_timer = QTimer(self)
        self._spec_timer.setInterval(50)          # 20Hz，与紧凑模式频谱同一节拍
        self._spec_timer.timeout.connect(self._tick_spectrum)
        self._spec_timer.start()

    # ---------------------------------------------------------------- 构建
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(44, 28, 44, 14)
        root.setSpacing(12)
        self._root_layout = root
        # 2026-11-19（用户）：全宽频谱层最先创建 → 位于封面/歌词/按钮之下
        self._spectrum = _PageSpectrum(self)
        self._spectrum.set_enabled(bool(self._spec_on))

        top = QHBoxLayout()
        top.setSpacing(54)
        # 2026-11-23（用户）：封面下移 90px（60 + 30）、右移 100px；歌词等上部内容随之调整。
        # 全屏放大时这两个偏移同样按 view_scale 放大（见 `_apply_view_scale`）。
        top.setContentsMargins(100, 90, 0, 0)
        self._top_layout = top

        left = QWidget()
        left.setFixedWidth(_COVER)
        self._left_col = left
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(8)
        self._left_layout = ll
        self.lbl_cover = QLabel()
        self.lbl_cover.setFixedSize(_COVER, _COVER)
        self.lbl_cover.setAlignment(Qt.AlignCenter)
        ll.addWidget(self.lbl_cover, 0, Qt.AlignLeft)
        self.lbl_title = QLabel("—")
        self.lbl_title.setObjectName("npTitle")
        self.lbl_title.setWordWrap(True)
        self.lbl_artist = QLabel("")
        self.lbl_artist.setObjectName("npMeta")
        self.lbl_artist.setWordWrap(True)
        self.lbl_album = QLabel("")
        self.lbl_album.setObjectName("npMeta")
        self.lbl_album.setWordWrap(True)
        ll.addWidget(self.lbl_title)
        ll.addWidget(self.lbl_artist)
        ll.addWidget(self.lbl_album)
        ll.addStretch(1)
        top.addWidget(left)

        # 2026-11-23（用户）：歌词区**不再**跟封面一起被上部边距推下去 ——
        # 改为绝对定位：上边距标题栏 40px、下边距进度线 40px（见 `_layout_lyric`）。
        self.lyric_view = _LyricView(self)
        # 2026-11-23（用户）：点虚线上的播放按钮 → 从该句起播（拖拽本身只预览，不跳转）
        self.lyric_view.play_line_requested.connect(self._on_lyric_play_line)
        self.lbl_no_lyric = QLabel("", self)
        self.lbl_no_lyric.setObjectName("npNoLyric")
        self.lbl_no_lyric.setAlignment(Qt.AlignCenter)
        self.lbl_no_lyric.hide()
        top.addStretch(1)
        root.addLayout(top, 1)

        self.seek = _SeekLine(self)
        self.seek.seek_requested.connect(self.seek_requested.emit)
        # 2026-11-19（用户）：进度条要横跨整窗 → 脱离带 44px 留白的布局，改绝对定位；
        # 布局里只留同高占位，避免歌词区下探压到进度条
        root.addSpacing(self.seek.height())

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        # 搬走三枚大按钮后，底部行自身只剩 32px 高 —— 补一条 64px 的垂向支撑，
        # 让时间标签 / 右下按钮组仍与大按钮垂直居中
        bottom.addStrut(64)
        self.lbl_time = QLabel("00:00 / 00:00")
        self.lbl_time.setObjectName("npTime")
        bottom.addWidget(self.lbl_time)
        bottom.addStretch(1)
        # 2026-11-18（用户）：播放/上一首/下一首整组按**整窗宽度**绝对居中，
        # 不再受左侧时间 / 右侧按钮组的宽度影响
        self._transport = QWidget(self)
        tlay = QHBoxLayout(self._transport)
        tlay.setContentsMargins(0, 0, 0, 0)
        tlay.setSpacing(8)
        self.btn_prev = self._big_btn("skip_back", "上一首", 46)
        self.btn_prev.clicked.connect(lambda: self.transport_requested.emit("prev"))
        tlay.addWidget(self.btn_prev)
        self.btn_play = self._big_btn("play", "播放 / 暂停", 64, play=True)
        self.btn_play.clicked.connect(self._on_big_play)
        tlay.addWidget(self.btn_play)
        self.btn_next = self._big_btn("skip_forward", "下一首", 46)
        self.btn_next.clicked.connect(lambda: self.transport_requested.emit("next"))
        tlay.addWidget(self.btn_next)
        self._transport.adjustSize()
        # 布局里只留同宽占位，真实按钮组由 `_layout_transport()` 绝对定位
        bottom.addSpacing(self._transport.sizeHint().width())
        bottom.addStretch(1)
        # 2026-11-18（用户）：右下角整组与主播放条同序同尺寸、间距一致：
        # 收藏 / 下载 / 频谱 / 循环 / 音量 / EQ / 词 / 当前列表
        actions = QHBoxLayout()
        actions.setSpacing(4)
        self.btn_fav = self._small_btn("heart_plus", "添加收藏", main=True)
        self.btn_fav.clicked.connect(lambda: self.favorite_requested.emit())
        actions.addWidget(self.btn_fav)
        self.btn_dl = self._small_btn("download", "下载当前歌曲", main=True)
        self.btn_dl.clicked.connect(lambda: self.download_requested.emit())
        self.btn_dl.setEnabled(False)
        actions.addWidget(self.btn_dl)
        # 2026-11-19（用户）：频谱开关放在循环模式左侧
        self.btn_spec = self._small_btn(
            "waveform", "频谱可视化（点击开/关）", checkable=True, main=True)
        self.btn_spec.setChecked(bool(self._spec_on))
        self.btn_spec.toggled.connect(self._on_spec_toggled)
        actions.addWidget(self.btn_spec)
        self.btn_loop = self._small_btn("repeat", "列表循环")
        self.btn_loop.clicked.connect(lambda: self.transport_requested.emit("loop"))
        actions.addWidget(self.btn_loop)
        self.btn_volume = self._small_btn(
            "volume_1", "静音 / 取消静音（悬停调音量）")
        self.btn_volume.clicked.connect(lambda: self.transport_requested.emit("mute"))
        actions.addWidget(self.btn_volume)
        # §8.274（用户）：右下角补齐 EQ / 词 / 当前列表，顺序与主播放条一致：
        # 循环 → 音量 → EQ → 词 → 当前列表。
        self.btn_eq = self._small_text_btn("EQ", "均衡器")
        self.btn_eq.clicked.connect(self.eq_requested.emit)
        actions.addWidget(self.btn_eq)
        self.btn_lyric = self._small_text_btn(
            "词", "打开/关闭桌面歌词（右键锁定/解锁歌词）", checkable=True)
        self.btn_lyric.toggled.connect(self.desktop_lyric_toggled.emit)
        # 2026-11-18（用户）：与主播放条 / 紧凑模式一致 —— 右键锁定，颜色表达三态
        self.btn_lyric.setContextMenuPolicy(Qt.CustomContextMenu)
        self.btn_lyric.customContextMenuRequested.connect(
            lambda _p: self.lyric_lock_requested.emit())
        actions.addWidget(self.btn_lyric)
        self.btn_queue = self._small_btn(
            "list_video", "当前列表", checkable=True, main=True)
        self.btn_queue.toggled.connect(self.queue_toggled.emit)
        actions.addWidget(self.btn_queue)
        bottom.addLayout(actions)
        root.addLayout(bottom)

    def _small_text_btn(self, text, tip, checkable=False):
        b = QToolButton()
        b.setObjectName("npSmallBtn")
        # 2026-11-18（用户）：与图标按钮同尺寸，整组间距/高度才一致
        b.setFixedSize(32, 32)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setText(text)
        b.setCheckable(bool(checkable))
        return b

    def set_song_actions(self, fav, fav_enabled, dl_enabled):
        """播放页「收藏 / 下载」状态（主壳随播放节拍同步）。

        2026-11-18（用户）：与主窗口播放条同口径 —— 已收藏显示取消收藏图标，
        本地歌曲没有在线直链，下载按钮置灰。
        """
        self._fav_on = bool(fav)
        self._fav_enabled = bool(fav_enabled)
        self._dl_enabled = bool(dl_enabled)
        self.btn_fav.setEnabled(self._fav_enabled)
        self._apply_fav_icon()
        self.btn_dl.setEnabled(self._dl_enabled)
        self.btn_dl.setToolTip("下载当前歌曲" if self._dl_enabled
                               else "本地歌曲无需下载")

    def _apply_fav_icon(self):
        fav = bool(getattr(self, "_fav_on", False))
        name = "heart_off" if fav else "heart_plus"
        if getattr(self, "_fav_icon_name", None) != name:
            self._fav_icon_name = name
            self.btn_fav.setIcon(QIcon(main_icon_path(name, self.dark_mode)))
        self.btn_fav.setToolTip("取消收藏" if fav else "添加收藏")

    def set_eq_state(self, on, available=True):
        """2026-11-13（用户）：播放模式右下角「EQ」也反映启用态（亮字 + 加粗）。"""
        self._eq_on = bool(on)
        self._eq_available = bool(available)
        btn = getattr(self, "btn_eq", None)
        if btn is None:
            return
        btn.setEnabled(self._eq_available)
        btn.setToolTip(
            ("均衡器：开（点击收起面板）" if self._eq_on else "均衡器：关（点击打开面板）")
            if self._eq_available else "均衡器：当前播放后端不支持 EQ")
        c = _theme.theme_colors(self.dark_mode)
        col = (c["fg"].name() if (self._eq_on and self._eq_available)
               else c["sub"].name())
        btn.setStyleSheet(
            "QToolButton#npSmallBtn { background:transparent; border:none;"
            f" color:{col}; padding:0 6px;"
            f" font-weight:{'bold' if (self._eq_on and self._eq_available) else 'normal'}; }}"
            "QToolButton#npSmallBtn:hover { background:transparent; color:%s; }"
            "QToolButton#npSmallBtn:pressed { background:transparent; color:%s; }"
            % (c["accent"].name(), c["accent"].name()))

    def _small_btn(self, icon, tip, checkable=False, main=False):
        b = QToolButton()
        b.setObjectName("npSmallBtn")
        b.setFixedSize(32, 32)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        # 2026-11-18（用户）：与主播放条 32px 按钮的图标尺寸（19px）对齐
        b.setIconSize(self._scaled(19))
        b.setCheckable(bool(checkable))
        b.setProperty("iconName", icon)
        b.setProperty("mainIcon", bool(main))
        path = main_icon_path(icon, self.dark_mode) if main \
            else music_icon_path(icon, self.dark_mode)
        b.setIcon(QIcon(path))
        return b

    def _big_btn(self, icon, tip, size, play=False):
        b = QToolButton()
        b.setObjectName("npPlayBtn" if play else "npBigBtn")
        b.setFixedSize(size, size)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setIconSize(self._scaled(int(size * 0.62)))
        b.setProperty("iconName", icon)
        b.setIcon(QIcon(music_icon_path(icon, self.dark_mode)))
        return b

    @staticmethod
    def _scale():
        try:
            return max(0.75, float(config.ui_font_size()) / 12.0)
        except Exception:  # noqa: BLE001
            return 1.0

    def _scaled(self, v):
        from PySide6.QtCore import QSize
        return QSize(int(round(v * self._scale())), int(round(v * self._scale())))

    # ---------------------------------------------------------------- 主题
    def set_theme(self, dark, accent=None):
        self.dark_mode = bool(dark)
        c = _theme.theme_colors(self.dark_mode)
        self._accent = QColor(accent) if accent else QColor(c["accent"])
        self._bg_top = QColor(c["surface"])
        self._bg_bottom = QColor(c["bg"])
        self._schedule_bg()
        self.seek.set_colors(c["border"], self._accent,
                             buffer=self._buffer_color_for(c, self.dark_mode))
        # §8.276：QSS 的 `#npTitle/#npMeta` 颜色在"启动即黑夜"时可能还没被
        # 首次抛光（页面此时还隐藏），先落一份调色板兜底；切主题时同时更新，
        # 这样即使 QSS 尚未生效，封面下的曲名也不会停在白天黑字。
        self._set_label_palette(self.lbl_title, c["fg"])
        self._set_label_palette(self.lbl_artist, c["sub"])
        self._set_label_palette(self.lbl_album, c["sub"])
        if self._cover_pm is None or self._cover_pm.isNull():
            self.lbl_cover.setPixmap(self._placeholder())
        if self.lyric_view is not None:
            self.lyric_view.set_theme(self.dark_mode, self._accent)
        for b in (self.btn_prev, self.btn_play, self.btn_next,
                  self.btn_loop, self.btn_volume, self.btn_dl, self.btn_spec,
                  self.btn_queue):
            name = b.property("iconName")
            if name:
                if b is self.btn_play:
                    name = "pause" if self._playing else "play"
                path = main_icon_path(name, self.dark_mode) \
                    if b.property("mainIcon") else music_icon_path(name, self.dark_mode)
                b.setIcon(QIcon(path))
        # 收藏图标随状态（heart_plus / heart_off），换主题后重取黑白版
        self._fav_icon_name = None
        self._apply_fav_icon()
        # 2026-11-13：EQ 启用态跟着主题重刷（亮字/加粗）
        self.set_eq_state(self._eq_on, self._eq_available)
        # 2026-11-18（用户）：「词」三态颜色跟随主题重刷
        self._lyric_style_key = None
        self._sync_lyric_btn_style()
        # 2026-11-19（用户）：频谱开关的未启用态用灰色图标
        self._sync_spec_icon()
        # 2026-11-19（用户）：全宽频谱颜色跟着主题重取
        if self._spectrum is not None:
            self._spectrum.set_theme(self.dark_mode)
        self.update()

    @staticmethod
    def _buffer_color_for(c, dark):
        """§8.310：与主播放条同一口径 —— 底槽色朝文字色混一档（暗变浅 / 亮变深）。"""
        tr, fg = QColor(c["border"]), QColor(c["fg"])
        w = 0.26 if dark else 0.24
        return QColor(int(round(tr.red() * (1 - w) + fg.red() * w)),
                      int(round(tr.green() * (1 - w) + fg.green() * w)),
                      int(round(tr.blue() * (1 - w) + fg.blue() * w)))

    @staticmethod
    def _set_label_palette(lbl, color):
        if lbl is None:
            return
        try:
            c = QColor(color)
            pal = lbl.palette()
            pal.setColor(QPalette.WindowText, c)
            pal.setColor(QPalette.Text, c)
            lbl.setPalette(pal)
            # §8.281：不只依赖页面级 `#npTitle` —— 用户实报"启动即黑夜时曲名仍是
            # #222"，说明启动早期有一轮白天 QSS 残留在该 label 上。这里给 label
            # 自己一条只含 `color` 的样式，优先级高于任何祖先/窗口级 QSS；
            # 字号/字重仍由页面 QSS 提供，不会被这条覆盖。
            lbl.setStyleSheet(f"color:{c.name()};")
        except Exception:  # noqa: BLE001
            pass

    def showEvent(self, e):
        super().showEvent(e)
        # 2026-11-23（用户）：隐藏期间换歌不重建整窗模糊背景 —— 进入播放页时补一次。
        self._schedule_bg()
        self._scale_timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        # 离开播放页就释放整窗模糊底（几 MB），下次进入按当前封面重建。
        self._bg_pixmap = None

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._schedule_bg()
        self._layout_transport()
        self._layout_spectrum()
        self._layout_lyric()
        self._scale_timer.start()

    # ---------------------------------------------------------------- 自适应缩放
    # 2026-11-23（用户）：全屏时封面/字体随屏幕分辨率和 DPI 自适应放大。
    # 播放页尺寸用的是**逻辑像素**（已含系统 DPI 缩放），所以按"页高 / 正常档页高"
    # 算比例，在 1080p@100%、4K@150% 等组合下得到的物理观感一致。
    def view_scale(self):
        return float(self._view_scale)

    def set_fullscreen_mode(self, on):
        """主壳进入/退出全屏时调用：决定是否按页面尺寸放大。

        不能只靠 `window().isFullScreen()` 判断 —— 退出全屏那一瞬页面尺寸
        还带着放大后的最小值，按它反算会把比例卡在中间值（缩不回 1.0）。
        """
        self._fs_mode = bool(on)
        self._scale_timer.start()

    def _fit_view_scale(self):
        if not self._fs_mode:
            return 1.0
        w, h = max(1, self.width()), max(1, self.height())
        # 正常完整档播放页约 736 逻辑像素高；低于它不缩小，保持现有版式。
        s = max(1.0, float(h) / 736.0)
        # 宽度护栏：封面最多占页面宽度的 38%，防止超宽屏把左栏撑得过大。
        s = min(s, max(1.0, float(w) * 0.38 / _COVER))
        return max(1.0, min(3.2, round(s, 3)))

    def _apply_view_scale(self):
        if self.width() < 200 or self.height() < 200:
            return
        s = self._fit_view_scale()
        if abs(s - self._view_scale) < 0.02:
            return
        self._view_scale = s
        side = int(round(_COVER * s))
        self._cover_side = side
        self.lbl_cover.setFixedSize(side, side)
        self._left_col.setFixedWidth(side)
        # 边距与栏间距同步放大，全屏时才不会还挤在左上角
        self._root_layout.setContentsMargins(
            int(round(44 * s)), int(round(28 * s)),
            int(round(44 * s)), int(round(14 * s)))
        # 封面/上部内容的基础偏移：右 100px、下 90px（随全屏比例放大）
        self._top_layout.setContentsMargins(
            int(round(100 * s)), int(round(90 * s)), 0, 0)
        self._top_layout.setSpacing(int(round(54 * s)))
        self._left_layout.setSpacing(int(round(8 * s)))
        self._refresh_cover()
        if self.lyric_view is not None:
            self.lyric_view.set_view_scale(s)
        # 主壳据此重刷 #npTitle/#npMeta/#npTime 等字号
        self.view_scale_changed.emit(s)
        self._layout_transport()
        self._layout_spectrum()
        self._layout_lyric()
        self.update()

    def set_meter(self, meter):
        """主壳把 `ListMeter` 交给本页（真 FFT 频带数据）。"""
        self._meter = meter

    def _on_spec_toggled(self, on):
        self._spec_on = bool(on)
        sp = getattr(self, "_spectrum", None)
        if sp is not None:
            sp.set_enabled(self._spec_on)
        self._sync_spec_icon()

    def _gray_icon(self, name):
        """把主题图标染成**未启用**的灰色（保留 alpha / DPR），无需额外灰色素材。"""
        try:
            pm = QPixmap(main_icon_path(name, self.dark_mode))
            if pm.isNull():
                return QIcon()
            dpr = pm.devicePixelRatio() or 1.0
            pm.setDevicePixelRatio(1.0)
            out = QPixmap(pm.size())
            out.fill(Qt.transparent)
            p = QPainter(out)
            p.drawPixmap(0, 0, pm)
            p.setCompositionMode(QPainter.CompositionMode_SourceIn)
            p.fillRect(out.rect(), _theme.theme_colors(bool(self.dark_mode))["sub"])
            p.end()
            out.setDevicePixelRatio(dpr)
            return QIcon(out)
        except Exception:  # noqa: BLE001
            return QIcon()

    def _sync_spec_icon(self):
        btn = getattr(self, "btn_spec", None)
        if btn is None:
            return
        if self._spec_on:
            btn.setIcon(QIcon(main_icon_path("waveform", self.dark_mode)))
            btn.setToolTip("频谱可视化：开（点击关闭）")
        else:
            btn.setIcon(self._gray_icon("waveform"))
            btn.setToolTip("频谱可视化：关（点击开启）")

    def _tick_spectrum(self):
        """20Hz 把频带数据喂给全宽频谱（隐藏/关闭时不做任何事）。"""
        if not self._spec_on or not self.isVisible():
            return
        bands = []
        meter = self._meter
        if meter is not None:
            try:
                got = getattr(meter, "bands", None)
                if got is not None:
                    bands = list(got)
            except Exception:  # noqa: BLE001
                bands = []
        sp = getattr(self, "_spectrum", None)
        if sp is not None:
            sp.set_bands(bands)

    def _seek_y(self):
        """进度线在页面坐标里的 y（底部控制区固定高度）。"""
        bottom_y = self.height() - 14 - 64
        return max(0, bottom_y - 12 - self.seek.height())

    def _layout_spectrum(self):
        """进度条横跨整窗；频谱铺在「封面下边缘 → 进度条上边缘」之间。"""
        try:
            lay = self.layout()
            if lay is not None:
                lay.activate()      # 保证封面的几何是最新的
        except Exception:  # noqa: BLE001
            pass
        seek_y = self._seek_y()
        self.seek.setGeometry(0, seek_y, self.width(), self.seek.height())
        try:
            cover_bottom = self.lbl_cover.mapTo(
                self, QPoint(0, self.lbl_cover.height())).y()
        except Exception:  # noqa: BLE001
            cover_bottom = int(round(28 * self._view_scale)) + self._cover_side
        top = max(0, min(int(cover_bottom), int(seek_y)))
        sp = getattr(self, "_spectrum", None)
        if sp is not None:
            sp.setGeometry(0, top, self.width(), max(0, int(seek_y) - top))
            sp.lower()              # 始终压在封面/歌词/按钮之下
            self._update_spec_backdrop()

    def _layout_lyric(self):
        """歌词区绝对定位：上距标题栏 58px、下距进度线 58px（随缩放比放大）。

        2026-11-23（用户）：封面下移/右移不应带着歌词一起走；歌词的纵向范围
        只跟标题栏和进度线有关。用户在 40px 基础上要求上下再各收 18px。
        """
        if self.lyric_view is None:
            return
        s = float(self._view_scale)
        top = int(round(58 * s))
        bottom = self._seek_y() - int(round(58 * s))
        # 左边界 = 封面右边缘 + 栏间距；右边界 = 页面右内边距
        try:
            left_right = self._left_col.mapTo(
                self, QPoint(self._left_col.width(), 0)).x()
        except Exception:  # noqa: BLE001
            left_right = int(round((44 + 100 + _COVER) * s))
        x = left_right + int(round(54 * s))
        right = int(round(44 * s))
        w = max(0, self.width() - x - right)
        h = max(0, bottom - top)
        self.lyric_view.setGeometry(x, top, w, h)
        self.lbl_no_lyric.setGeometry(x, top, w, h)
        self.lyric_view.raise_()
        self.lbl_no_lyric.raise_()

    def _update_spec_backdrop(self):
        """2026-11-20（用户）：按频谱条带背后的**真实**底色挑对比色。

        背景是"封面模糊 + 压色 + 径向/底部渐变"，直接用封面亮度会误判；
        这里把整页背景按 1/8 缩略重绘一次，再取条带平均色。只在换封面、
        改尺寸、改主题时算，20Hz 刷新时不再重复取样。
        """
        sp = getattr(self, "_spectrum", None)
        if sp is None or getattr(self, "_spec_sampling", False):
            return
        pm = self._bg_pixmap
        if pm is None or pm.isNull() or self.width() < 32 or self.height() < 32:
            return
        g = sp.geometry()
        if g.width() < 8 or g.height() < 8:
            return
        w = max(1, self.width())
        h = max(1, self.height() + self._bg_extra_top)
        if pm.width() != w or pm.height() != h:
            # 尺寸刚变、背景还没重建：等 `_rebuild_bg` 完成后再取样，
            # 否则会在每次拖动窗口时同步跑一遍模糊。
            return
        self._spec_sampling = True
        try:
            tw, th = max(8, w // 8), max(8, h // 8)
            small = QPixmap(tw, th)
            small.fill(Qt.transparent)
            p = QPainter(small)
            p.scale(tw / float(w), th / float(h))
            self.paint_window_background(p, 0)
            p.end()
            x0 = max(0, min(tw - 1, int(g.left() * tw / float(w))))
            x1 = max(x0 + 1, min(tw, int((g.right() + 1) * tw / float(w)) + 1))
            y0 = max(0, min(th - 1,
                            int((g.top() + self._bg_extra_top) * th / float(h))))
            y1 = max(y0 + 1, min(th, int((g.bottom() + 1 + self._bg_extra_top)
                                         * th / float(h)) + 1))
            cell = small.copy(x0, y0, x1 - x0, y1 - y0).toImage().scaled(
                1, 1, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            c = cell.pixelColor(0, 0)
            sp.set_backdrop_rgb(c.red(), c.green(), c.blue())
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._spec_sampling = False

    def _layout_transport(self):
        """播放 / 上一首 / 下一首整组按**整窗宽度**居中。"""
        t = getattr(self, "_transport", None)
        if t is None:
            return
        # 底部行是根布局最后一项：底边距 14px，行高 = 大播放键 64px
        t.move(max(0, (self.width() - t.width()) // 2),
               max(0, self.height() - 14 - t.height()))
        t.raise_()

    # ---------------------------------------------------------------- 背景
    def set_window_bg_extra(self, px):
        """标题栏高度：本页背景向上多铺这么多像素（2026-11-10 用户）。

        播放页自己画背景时会把这部分让出去，主壳再用**同一份**缓存把标题栏那一条
        补上，两边接缝处像素完全一致。
        """
        try:
            px = max(0, int(px))
        except Exception:  # noqa: BLE001
            px = 0
        if px == self._bg_extra_top:
            return
        self._bg_extra_top = px
        self._rebuild_bg()

    def _schedule_bg(self):
        """尺寸/封面/主题变了 → 60ms 后重建背景（连续拖窗口时只算最后一次）。"""
        try:
            self._bg_timer.start()
        except Exception:  # noqa: BLE001
            self._rebuild_bg()

    def _rebuild_bg(self):
        """把封面压成"色块"再铺满**整窗**（含标题栏），缓存成 pixmap。"""
        if not self.isVisible():
            # 隐藏时没必要为每首歌算一遍整窗模糊底（临时 pixmap 有数 MB）。
            return
        w = max(1, self.width())
        h = max(1, self.height() + self._bg_extra_top)
        pm = self._cover_pm
        if pm is None or pm.isNull():
            self._bg_pixmap = None
            self.update()
            return
        # ① 先缩到 _BG_BLUR_SIDE px：只留大色块（耗时几毫秒）
        small = pm.scaled(_BG_BLUR_SIDE, _BG_BLUR_SIDE,
                          Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        # ② 平滑放大到铺满整页，再居中裁掉多余部分（ByExpanding 保证 ≥ 页面）
        big = small.scaled(w, h, Qt.KeepAspectRatioByExpanding,
                           Qt.SmoothTransformation)
        x = max(0, (big.width() - w) // 2)
        y = max(0, (big.height() - h) // 2)
        # ③ 补一次真模糊：抹掉放大后的台阶感（只在换封面/改尺寸时算一次）
        self._bg_pixmap = blur_pixmap(
            big.copy(x, y, min(w, big.width()), min(h, big.height())),
            _BG_BLUR_RADIUS)
        self.update()
        self._update_spec_backdrop()

    def paint_window_background(self, p, dy=0):
        """把整窗背景画到 painter 上（`dy` = 背景顶端在 painter 坐标里的 y）。

        播放页自己画时传 `-self._bg_extra_top`（页面起点在标题栏下面），主壳画标题栏
        那一条时传 0。两边用同一份缓存与同一组渐变参数，接缝处像素完全一致。
        """
        w = max(1, self.width())
        h = max(1, self.height() + self._bg_extra_top)
        p.save()
        p.translate(0, dy)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        if (self._bg_pixmap is None or self._bg_pixmap.isNull()
                or self._bg_pixmap.width() != w or self._bg_pixmap.height() != h):
            self._rebuild_bg()
        area = QRectF(0, 0, w, h)
        if self._bg_pixmap is not None and not self._bg_pixmap.isNull():
            # 底：模糊封面铺满**整窗**（含标题栏那一条）
            p.drawPixmap(0, 0, self._bg_pixmap)
            base = QColor(self._bg_bottom)
            clear = QColor(base)
            clear.setAlpha(0)
            # ① 整体压一层页面底色：保证曲名/歌词/按钮可读（白天要更重）
            scrim = QColor(base)
            scrim.setAlpha(120 if self.dark_mode else 175)
            p.fillRect(area, scrim)
            # ② 径向收边：中心透、四周收到页面底色 —— "从封面辐射出去"的观感
            rad = QRadialGradient(QPointF(w * 0.5, h * 0.44), max(w, h) * 0.62)
            edge = QColor(base)
            edge.setAlpha(150 if self.dark_mode else 200)
            rad.setColorAt(0.0, clear)
            rad.setColorAt(0.55, QColor(clear))
            rad.setColorAt(1.0, edge)
            p.fillRect(area, rad)
            # ③ 底部压深：进度线/控制按钮那一带不能花
            gb = QLinearGradient(0, h * 0.56, 0, h)
            gb.setColorAt(0.0, QColor(clear))
            deep = QColor(base)
            deep.setAlpha(215)
            gb.setColorAt(1.0, deep)
            p.fillRect(area, gb)
            p.restore()
            return
        # 没有封面：退回原来的线性底色 + 淡色光晕
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0.0, self._bg_top)
        g.setColorAt(1.0, self._bg_bottom)
        p.fillRect(area, g)
        glow = QColor(self._cover_tint or self._accent)
        glow.setAlpha(26 if self.dark_mode else 22)
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QRectF(-w * 0.18, -h * 0.22, w * 0.85, h * 0.85))
        p.restore()

    def paintEvent(self, _e):
        p = QPainter(self)
        self.paint_window_background(p, -self._bg_extra_top)

    # ---------------------------------------------------------------- 内容
    @staticmethod
    def _rounded(pm, size, radius=12):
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

    def _placeholder(self):
        """无封面时的占位：圆角面板底 + 居中的音符图标（随主题取色）。"""
        side = max(1, int(self._cover_side))
        radius = max(6, int(round(12 * self._view_scale)))
        pm = QPixmap(side, side)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, side, side), radius, radius)
        p.setClipPath(path)
        p.fillRect(0, 0, side, side,
                   QColor(_theme.theme_colors(self.dark_mode)["surface2"]))
        icon = QPixmap(main_icon_path("music_notes_plus", self.dark_mode))
        if not icon.isNull():
            s = int(side * 0.28)
            icon = icon.scaled(s, s, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.drawPixmap((side - icon.width()) // 2,
                         (side - icon.height()) // 2, icon)
        p.end()
        return pm

    def _refresh_cover(self):
        """按当前封面边长重画圆角封面（没有封面就画占位图）。"""
        side = max(1, int(self._cover_side))
        radius = max(6, int(round(12 * self._view_scale)))
        pm = self._cover_pm
        if pm is not None and not pm.isNull():
            self.lbl_cover.setPixmap(self._rounded(pm, side, radius))
        else:
            self.lbl_cover.setPixmap(self._placeholder())

    def set_cover(self, pm):
        self._cover_pm = pm
        if pm is not None and not pm.isNull():
            self._refresh_cover()
            try:
                img = pm.toImage()
                self._cover_tint = _theme.cover_color(img, self.dark_mode)
            except Exception:  # noqa: BLE001
                self._cover_tint = None
        else:
            self._refresh_cover()
            self._cover_tint = None
        # 2026-11-23（用户）：页面没显示时只记住封面，背景等进入播放模式再建。
        if self.isVisible():
            self._rebuild_bg()
        else:
            self._bg_pixmap = None

    def set_track(self, title, artist, album=""):
        # §8.274（用户）：本地曲目显示的是文件名，去掉音频扩展名；
        # 只剥已知音频后缀，避免把 "Mr. Brightside" 这类曲名误截。
        title = str(title or "")
        stem, ext = os.path.splitext(title)
        if ext and ext.lower() in _AUDIO_EXTS:
            title = stem
        album = str(album or "")
        # 5Hz 同步会反复喂同一首歌：内容没变就不要再触发 label 重排
        key = (title, str(artist or ""), album)
        if key == self._track_key:
            return
        self._track_key = key
        self.lbl_title.setText(title or "—")
        self.lbl_artist.setText(str(artist or ""))
        self.lbl_album.setText(f"专辑：{album}" if album else "")
        self.lbl_album.setVisible(bool(album))

    def set_lyric_checked(self, on):
        on = bool(on)
        if self.btn_lyric.isChecked() != on:
            self.btn_lyric.blockSignals(True)
            self.btn_lyric.setChecked(on)
            self.btn_lyric.blockSignals(False)
        self._sync_lyric_btn_style()

    def set_lyric_locked(self, locked):
        """外部同步桌面歌词的锁定态（只影响「词」的颜色）。"""
        self._lyric_locked = bool(locked)
        self._sync_lyric_btn_style()

    def _sync_lyric_btn_style(self):
        """「词」三态配色（2026-11-18 用户）：关 = 次要色；开 = 主题前景色
        （黑夜白 / 白天黑）；锁定 = 强调色。加粗表示已开启。
        """
        btn = getattr(self, "btn_lyric", None)
        if btn is None:
            return
        on = bool(btn.isChecked())
        locked = bool(getattr(self, "_lyric_locked", False))
        state = "locked" if (on and locked) else ("on" if on else "off")
        key = (state, bool(self.dark_mode))
        if key == getattr(self, "_lyric_style_key", None):
            return
        self._lyric_style_key = key
        c = _theme.theme_colors(bool(self.dark_mode))
        col = (c["accent"].name() if state == "locked"
               else (c["fg"].name() if state == "on" else c["sub"].name()))
        accent = c["accent"].name()
        btn.setStyleSheet(
            "QToolButton#npSmallBtn { background:transparent; border:none;"
            " border-radius:0;"
            f" color:{col}; font-size:12px;"
            f" font-weight:{'bold' if on else 'normal'}; }}"
            "QToolButton#npSmallBtn:hover { background:transparent;"
            f" color:{accent}; }}"
            "QToolButton#npSmallBtn:pressed { background:transparent;"
            f" color:{accent}; }}")

    def set_queue_checked(self, on):
        on = bool(on)
        if self.btn_queue.isChecked() != on:
            self.btn_queue.blockSignals(True)
            self.btn_queue.setChecked(on)
            self.btn_queue.blockSignals(False)

    def set_lyrics(self, lines, index, chars=None):
        """整批歌词 + 当前行号（+ 可选真逐字表），由主壳 5Hz 喂入（内部去重）。

        §8.269：改用 `_LyricView` 自绘后，这里不再维护 7 个 QLabel ——
        歌词文本变了就重建视图数据，只有行号变了就只更新滚动目标。
        """
        lines = list(lines or [])
        try:
            index = int(index)
        except Exception:  # noqa: BLE001
            index = -1
        _chars_len = len(chars or [])
        lines_key = (tuple(t for _ms, t in lines), _chars_len)
        if getattr(self, "_lyric_lines_key", None) != lines_key:
            self._lyric_lines_key = lines_key
            self._lines = lines
            if lines:
                self.lyric_view.set_lines(lines, chars)
            else:
                self.lyric_view.set_lines([])
        if not lines:
            self.lyric_view.hide()
            self.lbl_no_lyric.setText("暂无歌词")
            self.lbl_no_lyric.show()
            return
        self.lbl_no_lyric.hide()
        self.lyric_view.show()
        self._line_idx = index
        self.lyric_view.set_index(index)

    # ------------------------------------------------- 歌词拖拽 / 播放按钮 → 跳转
    def _lyric_line_ratio(self, idx):
        """把"第几句"换算成进度比例（0~1）；缺时长或行号越界返回 None。"""
        lines = getattr(self, "_lines", []) or []
        if not (0 <= idx < len(lines)):
            return None
        try:
            ms = int(lines[idx][0] or 0)
        except Exception:  # noqa: BLE001
            return None
        dur = int(getattr(self, "_dur_ms", 0) or 0)
        if dur <= 0:
            return None
        return max(0.0, min(1.0, ms / float(dur)))

    def _on_lyric_play_line(self, idx):
        """点虚线上的悬浮播放按钮：从该句开始播放（暂停时顺带起播）。

        这是唯一会因歌词预览而改变进度的入口；点完预览即结束，标记跟着播放走。
        """
        r = self._lyric_line_ratio(idx)
        if r is not None:
            self.lyric_view.clear_preview()
            # 乐观地把当前句挪到目标行：滚动/逐字立刻从这一句开始，
            # 不先弹回旧句再跳过来（引擎回报后行号本来也会一致）。
            try:
                self.lyric_view.set_index(idx)
            except Exception:  # noqa: BLE001
                pass
            self.seek_requested.emit(r)
        if not bool(getattr(self, "_playing", False)):
            self.transport_requested.emit("play_pause")

    def _on_big_play(self):
        """下方主播放按钮：从暂停状态起播时，放弃歌词预览、回到当前进度。

        用户：拖拽只预览，不改进度。暂停时引擎仍停在原处，所以这里清掉预览让
        标记回到当前句，再发 play_pause 即可从原进度继续。
        """
        if not bool(getattr(self, "_playing", False)):
            try:
                self.lyric_view.clear_preview()
            except Exception:  # noqa: BLE001
                pass
        self.transport_requested.emit("play_pause")

    def set_buffer(self, ratio):
        """§8.310：缓冲层比例（0~1；None = 在线流缓冲未知，不画）。"""
        try:
            self.seek.set_buffer(ratio)
        except Exception:  # noqa: BLE001
            pass

    def set_state(self, playing, pos, dur, vol, muted, loop_name="repeat",
                  loop_label="列表循环"):
        playing = bool(playing)
        self._playing = playing
        try:
            self._dur_ms = int(dur or 0)
        except Exception:  # noqa: BLE001
            self._dur_ms = 0
        # 只在状态真的变了才换图标：5Hz 反复 new QIcon 会重复读 PNG，
        # 还会给 Python GC 制造无谓对象（用户报的偶发卡顿来源之一）。
        if playing != self._state_play:
            self._state_play = playing
            self.btn_play.setIcon(QIcon(music_icon_path(
                "pause" if playing else "play", self.dark_mode)))
        self.seek.set_progress(pos, dur)
        if self.lyric_view is not None:
            self.lyric_view.set_progress(pos, playing)
        time_text = f"{format_ms(pos)} / {format_ms(dur)}"
        if time_text != self.lbl_time.text():
            self.lbl_time.setText(time_text)
        if muted or vol <= 0:
            vname = "volume_x"
        elif vol <= 33:
            vname = "volume"
        elif vol <= 66:
            vname = "volume_1"
        else:
            vname = "volume_2"
        if vname != self._state_vol:
            self._state_vol = vname
            self.btn_volume.setProperty("iconName", vname)
            self.btn_volume.setIcon(QIcon(music_icon_path(vname, self.dark_mode)))
        if loop_name != self._state_loop:
            self._state_loop = loop_name
            self.btn_loop.setProperty("iconName", loop_name)
            self.btn_loop.setIcon(QIcon(music_icon_path(loop_name, self.dark_mode)))
            self.btn_loop.setToolTip(loop_label or "列表循环")
