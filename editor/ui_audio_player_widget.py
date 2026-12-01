# -*- coding: utf-8 -*-
"""
音频播放/剪辑控件（懒图 2.1 方案 2.2 扩展）
自包含的音频播放 + 波形 + 起止剪辑 + 音量调节控件，可嵌入音乐库或独立复用。

布局（自上而下）：
1. 信息行：当前播放时间 | 文件名（居中） | 总时长（靠最右）
2. 波形图（后台 ffmpeg 解码，播放游标，起止黄色标记可拖拽，选区外灰色，
   已播放区域宝蓝、未播放区域蓝）
3. 控制按钮行：[开始时间框] [ [▶](播放选中) ▶(播放/暂停) ⏹(停止) ⏪(快退) ⏩(快进) ](设定结束) [结束时间框]
4. 文件功能按钮行：保存 重置 导出 输出文件夹 音量开关 音量滑块 导出时长

接口：
- AudioPlayerWidget(parent, main_window=None)
- load(path)            加载音频（后台解码波形）
- get_params() -> dict  当前剪辑参数 {start, end, volume, has_clip}
- set_params(dict)      应用已有剪辑参数
- reset()               重置为初始状态
- stop()                停止播放
- refresh_theme()       深浅主题刷新（自定义绘制部分）
- 信号：params_changed(dict) / save_requested(dict) / state_changed(bool) / loaded(float)
"""
import os
import threading

from PySide6.QtCore import Qt, Signal, QUrl, QRectF, QPointF, QObject, QSize, QEvent, QTimer
from PySide6.QtGui import QPainter, QColor, QPen, QIcon, QPixmap
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QLineEdit,
    QSlider, QStyle, QToolButton, QToolTip, QComboBox,
    QProgressBar, QCheckBox,
)
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput

# §8.207：从懒图/独立剪辑版搬入听雪时只改了三处 —— 模块路径改成包内相对导入，
# 其余逻辑一行未动（波形、选区、导出全走同一套 ffmpeg）。
from . import audio_editor
from . import library_manager
import config


def _fmt_time(sec):
    """秒 -> mm:ss"""
    sec = max(0, int(round(sec)))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _fmt_mmss(sec):
    """秒 -> MMSS（4位无冒号），用于导出文件名后缀"""
    sec = max(0, int(round(sec)))
    return f"{sec // 60:02d}{sec % 60:02d}"


def _unique_output_path(out_dir, name):
    """输出文件重名时自动加 (n)，不覆盖已有文件。"""
    stem, ext = os.path.splitext(name)
    p = os.path.join(out_dir, name)
    n = 1
    while os.path.exists(p):
        p = os.path.join(out_dir, f"{stem}({n}){ext}")
        n += 1
    return p


# 播放器图标（§2026-11-12：统一走 `config.icon_path()`，打包版为 icons.rcc 单文件资源）


class _Emitter(QObject):
    """后台线程安全地把波形峰值投递回主线程"""
    peaks_ready = Signal(object, object)  # (token, peaks)


_EMITTER = _Emitter()


class _WaveformThread(threading.Thread):
    """后台解码音频并计算波形峰值"""
    def __init__(self, path, width, token):
        super().__init__(daemon=True)
        self._path = path
        self._width = width
        self._token = token
        self._stop = False

    def run(self):
        try:
            peaks = audio_editor.waveform_peaks(self._path, self._width,
                                                cancel=lambda: self._stop)
        except Exception:
            peaks = []
        if not self._stop:
            if peaks:
                library_manager.save_music_wave(self._path, peaks)
            _EMITTER.peaks_ready.emit(self._token, peaks)

    def cancel(self):
        self._stop = True


class _ClickSlider(QSlider):
    """点击滑块轨道时直接跳到鼠标位置（而非步进增减），且支持按住拖拽"""
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            val = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), event.position().x(), self.width())
            self.setValue(val)
        super().mousePressEvent(event)


class _RangeDragMixin:
    """波形共享的拖拽逻辑：起止标记拖拽 + 播放头拖拽"""
    _HIT = 8  # 标记命中阈值 px

    def _hit_test(self, x):
        dur = self._owner._duration
        if dur <= 0:
            return None
        w = self.width()
        start = self._owner._start
        end = self._owner._end if self._owner._end is not None else dur
        sx = w * (start / dur)
        ex = w * (end / dur)
        if abs(x - sx) <= self._HIT:
            return "start"
        if abs(x - ex) <= self._HIT:
            return "end"
        return "seek"

    def mousePressEvent(self, event):
        if self._owner._duration <= 0 or event.button() != Qt.LeftButton:
            return
        self._drag_mode = self._hit_test(event.position().x())
        # 按下即 seek：单击/连点每次按下立即跳转（不再等 80ms 合并），
        # 消除"点击后音频延迟响应、连点被吞"的卡顿感（18.32）
        self._drag_update(event.position().x(), immediate=True)

    def mouseMoveEvent(self, event):
        if getattr(self, "_drag_mode", None):
            self._drag_update(event.position().x())

    def mouseReleaseEvent(self, event):
        mode = getattr(self, "_drag_mode", None)
        self._drag_mode = None
        # 松手立即补发最后一次位置，不等 80ms 合并定时器（拖完即跳）
        if mode == "seek":
            self._owner._flush_seek_now()
        super().mouseReleaseEvent(event)

    def _drag_update(self, x, immediate=False):
        dur = self._owner._duration
        if dur <= 0:
            return
        ratio = max(0.0, min(1.0, x / max(1, self.width())))
        sec = ratio * dur
        mode = getattr(self, "_drag_mode", None)
        if mode == "start":
            limit = (self._owner._end if self._owner._end is not None else dur) - 0.05
            self._owner._set_start_sec(min(sec, max(0.0, limit)))
        elif mode == "end":
            # 拖到起点或更左时夹在起点之后，不要瞬间跳到文件末尾（AUD-164）
            self._owner._set_end_sec(max(sec, self._owner._start + 0.05))
        elif mode == "seek":
            self._owner._seek_to_ratio(ratio, immediate=immediate)


# ====================== 波形图 ======================
class _WaveformWidget(_RangeDragMixin, QWidget):
    def __init__(self, owner):
        super().__init__(owner)
        self._owner = owner
        self._peaks = []
        # 列高缓存（按宽度+高度+peaks 重算一次；播放/拖拽重绘直接复用，避免每帧分桶）
        self._col_w = -1
        self._col_peak_h = -1
        self._col_peaks = None
        self._col_h = None
        # 双冻结图缓存：A=选区外灰+选区内天蓝（未播），B=选区外灰+选区内蓝（已播）。
        # 播放帧 = 贴 A 全图 + 从 B 块复制蓝段，两次位图操作，零逐列绘制。
        self._bg_base = None     # (peaks_id, w, h, dark) 基础键
        self._bg_key = None      # 完整键（含选区）
        self._bg_sx = -1
        self._bg_ex = -1
        self._bg_a = None
        self._bg_b = None
        self._hover_cursor = False   # 18.35：当前是否已显示左右移动光标
        self.setMouseTracking(True)  # 悬停显示光标对应时间

    def set_peaks(self, peaks):
        self._peaks = peaks or []
        self._col_w = -1
        self._col_peaks = None
        self._bg_base = None
        self._bg_key = None
        self._bg_a = None
        self._bg_b = None
        self.update()

    def leaveEvent(self, event):
        QToolTip.hideText()
        self._set_hover_cursor(False)   # 18.35：离开清左右移动光标
        super().leaveEvent(event)

    def _set_hover_cursor(self, on):
        """按命中切换光标：命中起止黄线/进度红线→左右移动箭头（只在线状态变化时发一次，避免每帧 setCursor）"""
        if on:
            if getattr(self, "_hover_cursor", False):
                return
            self._hover_cursor = True
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        else:
            if not getattr(self, "_hover_cursor", False):
                return
            self._hover_cursor = False
            self.unsetCursor()

    def _update_hover_cursor(self, x):
        """悬停时判断鼠标是否命中任意指示线（起止黄线 8px / 进度红线 3px）"""
        dur = self._owner._duration
        if dur <= 0:
            self._set_hover_cursor(False)
            return
        w = max(1, self.width())
        start = self._owner._start
        end = self._owner._end if self._owner._end is not None else dur
        sx = w * (start / dur)
        ex = w * (end / dur)
        cx = w * (self._owner._position_ms / 1000.0 / dur) if dur > 0 else -1
        on = (abs(x - sx) <= self._HIT or abs(x - ex) <= self._HIT
              or abs(x - cx) <= 3)
        self._set_hover_cursor(on)

    def mouseMoveEvent(self, event):
        # 未拖拽时按鼠标位置切换左右移动光标（起止黄线/进度红线）
        if not getattr(self, "_drag_mode", None):
            self._update_hover_cursor(event.position().x())
        # 先执行拖拽（起止标记/播放头）逻辑，dragging 模式下无影响
        super().mouseMoveEvent(event)
        # 悬停（未拖拽）时显示光标对应位置的音频时间（30ms 节流：
        # 快速移动/点击时不再每帧重建原生 tooltip 窗口）
        if getattr(self, "_drag_mode", None):
            return
        dur = self._owner._duration
        if dur and dur > 0:
            import time as _t
            now = _t.monotonic()
            if now - getattr(self, "_tip_last", 0.0) < 0.03:
                return
            self._tip_last = now
            ratio = max(0.0, min(1.0, event.position().x() / max(1, self.width())))
            sec = ratio * dur
            mm, ss = int(sec // 60), int(sec % 60)
            QToolTip.showText(event.globalPosition().toPoint(),
                              f"{mm:02d}:{ss:02d}", self)

    def _ensure_col_heights(self, peaks, w, h, y_range):
        """列高数组（列数=控件宽度）：宽度/高度/数据未变时复用缓存，避免每帧重算"""
        if (self._col_w == w and self._col_peak_h == h
                and self._col_peaks is peaks and self._col_h is not None):
            return self._col_h
        n = len(peaks)
        cols = max(1, w)
        heights = [0.0] * cols
        if n >= cols:
            # 采样点不少于列数：按列分桶取该列峰值
            for col in range(cols):
                i0 = col * n // cols
                i1 = max(i0 + 1, (col + 1) * n // cols)
                v = max(peaks[i0:i1])
                heights[col] = max(1.0, (v / y_range) * (h - 20))
        else:
            # 采样点少于列数：线性插值拉伸到宽度列（平滑连续）
            last = n - 1
            for col in range(cols):
                pos = col * last / max(1, cols - 1)
                i0 = int(pos)
                i1 = min(last, i0 + 1)
                frac = pos - i0
                v = peaks[i0] * (1.0 - frac) + peaks[i1] * frac
                heights[col] = max(1.0, (v / y_range) * (h - 20))
        self._col_w = w
        self._col_peak_h = h
        self._col_peaks = peaks
        self._col_h = heights
        return heights

    def _draw_wave(self, p, heights, x0, x1, mid, color):
        """批量画 [x0, x1) 列的 1px 竖线（单次 drawLines，显著快于逐条 drawLine）"""
        n = x1 - x0
        if n <= 0:
            return
        p.setPen(QPen(color, 1))
        pts = []
        for col in range(x0, x1):
            ph = heights[col]
            pts.append(QPointF(col + 0.5, mid - ph / 2))
            pts.append(QPointF(col + 0.5, mid + ph / 2))
        p.drawLines(pts)

    def _inc_redraw(self, pm, heights, mid, lo, hi, sx, ex,
                    wave_color, gray, marker, bg):
        """增量重建：在冻结图 pm 上按当前选区重画 [lo, hi) 窄带列 + 两条标记线。

        ★ 必须先 fillRect 背景填平窄带整条：黄色标记线 drawLine 贯穿全高
        （0→h），而波形竖线只覆盖中间段，若只重画波形竖线段，旧标记线的
        顶部/底部（波形上下留白区）会残留成碎黄条（18.34 修复）。
        拖拽 AB 标记时只重画移动邻域，避免全量重建（最大化大波形下 44ms → 亚毫秒）。
        """
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, False)
        lo = max(0, lo)
        hi = min(len(heights), hi)
        if hi > lo:
            p.fillRect(lo, 0, hi - lo, pm.height(), bg)
            if lo < sx:
                self._draw_wave(p, heights, lo, min(sx, hi), mid, gray)
            if hi > sx:
                self._draw_wave(p, heights, max(lo, sx), min(ex, hi), mid, wave_color)
            if hi > ex:
                self._draw_wave(p, heights, max(lo, ex), hi, mid, gray)
        p.setPen(QPen(marker, 2))
        p.drawLine(sx, 0, sx, pm.height())
        p.drawLine(ex, 0, ex, pm.height())
        p.end()

    def _ensure_frozen(self, peaks, heights, w, h, mid, sx, ex,
                       dark, bg, gray, played, unplayed, marker):
        """双冻结图（A 天蓝/未播 + B 蓝/已播，选区外均为灰，含 AB 标记线）。

        播放帧 = 贴 A 全图 + 从 B 块复制蓝段，零逐列绘制。
        重建策略：
          - 数据/宽高/主题变化 → 全量重建（一次）
          - 仅选区边界（sx 或 ex 单个）移动 → 增量重建：复制旧图 + 只重画变化窄带
            （拖 AB 标记时每帧只画几~几十列，最大化窗口不再卡顿）
        """
        base_key = (id(peaks), w, h, dark)
        if self._bg_a is not None and self._bg_base == base_key:
            # 基础未变：仅选区可能移动 → 增量
            if self._bg_sx == sx and self._bg_ex == ex:
                return self._bg_a, self._bg_b
            moved_sx = (self._bg_sx != sx)
            moved_ex = (self._bg_ex != ex)
            if moved_sx and not moved_ex:
                lo = min(self._bg_sx, sx) - 1
                hi = max(self._bg_sx, sx) + 2
                self._inc_redraw(self._bg_a, heights, mid, lo, hi,
                                 sx, ex, unplayed, gray, marker, bg)
                self._inc_redraw(self._bg_b, heights, mid, lo, hi,
                                 sx, ex, played, gray, marker, bg)
                self._bg_sx = sx
                self._bg_key = (id(peaks), w, h, dark, sx, ex)
                return self._bg_a, self._bg_b
            if moved_ex and not moved_sx:
                lo = min(self._bg_ex, ex) - 1
                hi = max(self._bg_ex, ex) + 2
                self._inc_redraw(self._bg_a, heights, mid, lo, hi,
                                 sx, ex, unplayed, gray, marker, bg)
                self._inc_redraw(self._bg_b, heights, mid, lo, hi,
                                 sx, ex, played, gray, marker, bg)
                self._bg_ex = ex
                self._bg_key = (id(peaks), w, h, dark, sx, ex)
                return self._bg_a, self._bg_b
            # 两个边界同时变（罕见）：走全量重建
        cols = len(heights)

        def _build(wave_color):
            pm = QPixmap(w, h)
            pm.fill(bg)
            pp = QPainter(pm)
            pp.setRenderHint(QPainter.Antialiasing, False)
            self._draw_wave(pp, heights, 0, sx, mid, gray)
            self._draw_wave(pp, heights, sx, ex, mid, wave_color)
            self._draw_wave(pp, heights, ex, cols, mid, gray)
            pp.setPen(QPen(marker, 2))
            pp.drawLine(sx, 0, sx, h)
            pp.drawLine(ex, 0, ex, h)
            pp.end()
            return pm

        self._bg_base = base_key
        self._bg_sx = sx
        self._bg_ex = ex
        self._bg_key = (id(peaks), w, h, dark, sx, ex)
        self._bg_a = _build(unplayed)   # 未播放天蓝
        self._bg_b = _build(played)     # 已播放蓝
        return self._bg_a, self._bg_b

    def paintEvent(self, event):
        p = QPainter(self)
        # 波形为 1px 竖线 + 整幅贴图，无需抗锯齿
        p.setRenderHint(QPainter.Antialiasing, False)
        dark = self._owner._is_dark()
        bg = QColor(0x1E, 0x1E, 0x1E) if dark else QColor(0xF2, 0xF2, 0xF2)
        gray = QColor(0x55, 0x55, 0x55) if dark else QColor(0xC8, 0xC8, 0xC8)
        # 配色：未选中（选区外）=灰；已播放=蓝；未播放=天蓝（亮暗自适应）
        played = QColor(0x21, 0x96, 0xF3)             # 已播放：蓝
        unplayed = (QColor(0x4F, 0xC3, 0xF7) if dark   # 未播放：暗色=天蓝
                    else QColor(0x64, 0xB5, 0xF6))     #          亮色=天蓝
        # 播放游标竖线：1px + 高饱和深色（原 2px 且过淡）
        cursor = QColor(0xFF, 0x3B, 0x30) if dark else QColor(0xC6, 0x28, 0x28)
        marker = QColor(0xFF, 0xC1, 0x07)
        p.fillRect(self.rect(), bg)
        w = self.width()
        h = self.height()
        mid = h / 2.0
        peaks = self._peaks
        dur = self._owner._duration
        if peaks:
            # 动态自适应 Y 轴：用片段真实最大峰值 *1.05 留边，避免压缩歌变实心墙
            peak_val = max(peaks)
            y_range = max(peak_val * 1.05, 0.01)
            heights = self._ensure_col_heights(peaks, w, h, y_range)
            cols = len(heights)
            start = self._owner._start
            end = self._owner._end if self._owner._end is not None else dur
            pos = self._owner._position_ms / 1000.0
            sx = int(w * (start / dur)) if dur > 0 else 0
            ex = int(w * (end / dur)) if dur > 0 else w
            px = int(w * (pos / dur)) if dur > 0 else 0
            sx = max(0, min(cols, sx)); ex = max(0, min(cols, ex))
            px = max(0, min(cols, px))
            pm_a, pm_b = self._ensure_frozen(
                peaks, heights, w, h, mid, sx, ex,
                dark, bg, gray, played, unplayed, marker)
            # 播放帧：贴天蓝全图 + 从蓝图块复制蓝段（已播放），两次位图操作
            p.drawPixmap(0, 0, pm_a)
            end_b = min(px, ex)
            if end_b > sx:
                src = QRectF(sx, 0, end_b - sx, h)
                p.drawPixmap(src, pm_b, src)
        elif dur > 0:
            p.setPen(QColor(0x99, 0x99, 0x99))
            p.drawText(self.rect(), Qt.AlignCenter, "波形解码中...")
        # 播放游标
        if dur > 0:
            pos = self._owner._position_ms / 1000.0
            ratio = min(1.0, pos / dur)
            cx = int(ratio * w)
            p.setPen(QPen(cursor, 1))
            p.drawLine(cx, 0, cx, h)
        p.end()


# ====================== 主控件 ======================
class AudioPlayerWidget(QWidget):
    params_changed = Signal(dict)
    save_requested = Signal(dict)
    state_changed = Signal(bool)
    loaded = Signal(float)
    # 2026-11-25：导出是阻塞调用，用这两个信号让外部/本控件显示进度条
    export_started = Signal()
    export_finished = Signal(bool)
    # 导出成功后的结果（src/dst/delete/add），供工作台同步当前列表
    export_done = Signal(dict)
    # 后台导出线程 → 主线程（成功/失败、文案、输出路径）
    _export_result = Signal(bool, str, str)

    def __init__(self, parent=None, main_window=None):
        super().__init__(parent)
        self._main_window = main_window
        self.audio_path = None
        self._duration = 0.0
        self._start = 0.0
        self._end = None
        self._volume = 1.0
        self._muted = False
        self._playing = False
        self._play_mode = "full"  # full=循环播放全部 / range=循环播放选中
        self._position_ms = 0
        self._waveform = []
        self._wave_token = 0
        self._wave_thread = None
        # seek 合并：80ms 内多次跳转只发最后一次，避免快速点击打满播放器后端
        self._seek_token = 0
        self._seek_pending = None     # (token, sec)
        self._nudge_token = 0
        self._nudge_delta = 0         # 快进/快退累积偏移（秒）
        self._exporting = False
        self._export_ctx = {}

        self._player = QMediaPlayer(self)
        self._audio_output = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_output)
        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.playbackStateChanged.connect(self._on_playback_state)
        _EMITTER.peaks_ready.connect(self._on_peaks_ready)

        self._build_ui()

    # ====================== UI ======================
    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        # 信息行：当前时间 | 文件名（居中） | 总时长（靠最右）
        info = QHBoxLayout()
        info.setSpacing(6)
        self.lbl_cur_time = QLabel("00:00")
        self.lbl_cur_time.setObjectName("timeLabel")
        self.lbl_file_name = QLabel("")
        self.lbl_file_name.setObjectName("fileLabel")
        self.lbl_file_name.setAlignment(Qt.AlignCenter)
        self.lbl_total_time = QLabel("00:00")
        self.lbl_total_time.setObjectName("timeLabel")
        self.lbl_total_time.setAlignment(Qt.AlignRight)
        info.addWidget(self.lbl_cur_time)
        info.addWidget(self.lbl_file_name, 1)
        info.addWidget(self.lbl_total_time)
        lay.addLayout(info)

        # 波形图：最小 90px（2026-11-25 用户：转换参数并入后适当压低），剩余高度全部填充
        self.wave = _WaveformWidget(self)
        self.wave.setMinimumHeight(90)
        lay.addWidget(self.wave, 1)

        # 控制按钮行
        ctrl = QHBoxLayout()
        ctrl.setSpacing(1)
        self.edit_start_min = self._make_time_edit()
        self.edit_start_sec = self._make_time_edit(dec=True)
        self.edit_start_min.editingFinished.connect(self._on_start_edited)
        self.edit_start_sec.editingFinished.connect(self._on_start_edited)
        ctrl.addLayout(self._make_time_box(self.edit_start_min, self.edit_start_sec))

        self.btn_set_start = self._make_ctrl_btn("arrow_left_to_line", "设定开始时间（当前播放位置）")
        self.btn_set_start.clicked.connect(self._set_start_now)
        ctrl.addWidget(self.btn_set_start)

        self.btn_rewind = self._make_ctrl_btn("rewind", "向后快退 5 秒")
        self.btn_rewind.clicked.connect(self._rewind_5)
        ctrl.addWidget(self.btn_rewind)

        self.btn_play_range = self._make_ctrl_btn("square_play", "播放选中区域（循环）")
        self.btn_play_range.clicked.connect(self._toggle_play_range)
        ctrl.addWidget(self.btn_play_range)

        self.btn_play = self._make_ctrl_btn("play", "播放/暂停（从当前进度处播放）")
        self.btn_play.clicked.connect(self._toggle_play)
        ctrl.addWidget(self.btn_play)

        self.btn_stop = self._make_ctrl_btn("stop", "停止")
        self.btn_stop.clicked.connect(self._stop)
        ctrl.addWidget(self.btn_stop)

        self.btn_forward = self._make_ctrl_btn("fast_forward", "向前快进 5 秒")
        self.btn_forward.clicked.connect(self._forward_5)
        ctrl.addWidget(self.btn_forward)

        self.btn_set_end = self._make_ctrl_btn("arrow_right_to_line", "设定结束时间（当前播放位置）")
        self.btn_set_end.clicked.connect(self._set_end_now)
        ctrl.addWidget(self.btn_set_end)

        self.edit_end_min = self._make_time_edit()
        self.edit_end_sec = self._make_time_edit(dec=True)
        self.edit_end_min.editingFinished.connect(self._on_end_edited)
        self.edit_end_sec.editingFinished.connect(self._on_end_edited)
        ctrl.addLayout(self._make_time_box(self.edit_end_min, self.edit_end_sec))
        # 整行包成 QWidget：隐藏时连中间的分隔冒号一起隐藏（只藏控件会剩两个“:”）
        self.row_ctrl = QWidget()
        self.row_ctrl.setLayout(ctrl)
        lay.addWidget(self.row_ctrl)
        lay.addSpacing(5)  # 布局间距4px + 间隔5px ≈ 10px：加大底部按钮行与上一行间距

        # 文件功能按钮行
        file_row = QHBoxLayout()
        file_row.setSpacing(4)
        self.btn_save = QPushButton("保存")
        self.btn_save.setToolTip("在音乐库中保存该文件的剪辑设置")
        self.btn_save.clicked.connect(self._save)
        self.btn_mute = QToolButton()
        self.btn_mute.setAutoRaise(True)
        self.btn_mute.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.btn_mute.setFocusPolicy(Qt.NoFocus)  # 关键：禁止焦点，杜绝蓝色焦点高亮
        self.btn_mute.setToolTip("静音/取消静音")
        self.btn_mute.setFixedWidth(44)
        self.btn_mute.setCursor(Qt.PointingHandCursor)
        self.btn_mute.setStyleSheet(
            "QToolButton { background-color: transparent; border: none; "
            "padding: 0px; }"
            "QToolButton:enabled { background-color: transparent; border: none; }"
            "QToolButton:disabled { background-color: transparent; border: none; }"
            "QToolButton:hover { background-color: rgba(128, 128, 128, 0.12); border: none; }"
            "QToolButton:pressed { background-color: rgba(128, 128, 128, 0.20); border: none; }"
            "QToolButton:focus { background-color: transparent; border: none; }"
            "QToolButton:checked { background-color: transparent; border: none; }"
        )
        self.btn_mute.clicked.connect(self._toggle_mute)
        self.volume_slider = _ClickSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(100)
        self.volume_slider.setFixedWidth(110)
        self.volume_slider.setMouseTracking(True)
        # 悬停显示百分比（原“音量（点击滑块任意位置直接跳转）”tooltip 已删除）
        self.volume_slider.installEventFilter(self)
        self.volume_slider.valueChanged.connect(self._on_volume_slider)
        self.lbl_volume_pct = QLabel("100%")
        self.lbl_volume_pct.setObjectName("volumePct")
        self.lbl_volume_pct.setFixedWidth(38)
        self.lbl_volume_pct.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        # 2026-11-25（用户）：码率下拉删除（由下方「音质」下拉接管），
        # 音量滑块右侧改为两个勾选项，「导出时间」移到本行最右侧。
        self.chk_delete = QCheckBox("删除源文件")
        self.chk_delete.setToolTip("导出成功后删除源文件")
        self.chk_add = QCheckBox("完成后加入当前列表")
        self.chk_add.setToolTip("导出完成后把结果加入当前播放列表")
        for c in (self.chk_delete, self.chk_add):
            c.setChecked(False)
            c.setCursor(Qt.PointingHandCursor)
        self.lbl_clip_duration = QLabel("导出 00:00")
        self.lbl_clip_duration.setObjectName("clipDuration")
        self.lbl_clip_duration.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_clip_duration.setStyleSheet(
            "#clipDuration { color: #2196F3; font-weight: bold; "
            "margin-left: 16px; font-size: 14px; }")  # 18.36：左间距加大16px防贴边/截断，加大字号突出
        for b in (self.btn_save, self.btn_mute):
            b.setCursor(Qt.PointingHandCursor)
        file_row.addWidget(self.btn_save)
        file_row.addWidget(self.btn_mute)
        file_row.addWidget(self.volume_slider)
        file_row.addWidget(self.lbl_volume_pct)
        file_row.addSpacing(8)
        file_row.addWidget(self.chk_delete)
        file_row.addWidget(self.chk_add)
        file_row.addStretch()
        file_row.addWidget(self.lbl_clip_duration)
        self.row_file = QWidget()
        self.row_file.setLayout(file_row)
        lay.addWidget(self.row_file)

        # 转换参数行（2026-11-25 用户：原「音频转换」的 4 个下拉并入剪辑页）
        fmt_row = QHBoxLayout()
        fmt_row.setSpacing(6)
        self.combo_format = QComboBox()
        self.combo_format.setMinimumWidth(120)
        for label, ext in audio_editor.CONV_FORMATS:
            self.combo_format.addItem(label, ext)
        self.combo_br = QComboBox()
        self.combo_br.setMinimumWidth(96)
        for label, br in audio_editor.CONV_BITRATES:
            self.combo_br.addItem(label, br)
        self.combo_sr = QComboBox()
        for label, sr in audio_editor.CONV_SAMPLE_RATES:
            self.combo_sr.addItem(label, sr)
        self.combo_ch = QComboBox()
        for label, ch in audio_editor.CONV_CHANNELS:
            self.combo_ch.addItem(label, ch)
        fmt_row.addWidget(QLabel("输出格式"))
        fmt_row.addWidget(self.combo_format)
        fmt_row.addWidget(QLabel("音质"))
        fmt_row.addWidget(self.combo_br)
        fmt_row.addWidget(QLabel("采样率"))
        fmt_row.addWidget(self.combo_sr)
        fmt_row.addWidget(QLabel("声道"))
        fmt_row.addWidget(self.combo_ch)
        fmt_row.addStretch()
        self.row_fmt = QWidget()
        self.row_fmt.setLayout(fmt_row)
        lay.addWidget(self.row_fmt)
        self.combo_format.currentIndexChanged.connect(self._on_format_changed)
        self._on_format_changed()

        # 导出进度条（2026-11-25 用户：放在「重置」这一行的正上方）
        self.progress_export = QProgressBar()
        self.progress_export.setTextVisible(False)
        self.progress_export.setFixedHeight(8)
        self.progress_export.setVisible(False)
        lay.addWidget(self.progress_export)

        # 底部工具栏行：重置 | 输出文件夹[地址栏]浏览 .... 导出
        out_row = QHBoxLayout()
        out_row.setSpacing(4)
        self.btn_reset = QPushButton("重置")
        self.btn_reset.setToolTip("重置为初始状态")
        self.btn_reset.clicked.connect(self.reset)
        self.lbl_output_dir = QLabel("输出文件夹:")
        self.edit_output_dir = QLineEdit(self._audio_output_dir())
        self.edit_output_dir.setToolTip("音频剪辑专属输出目录（仅本模块生效）")
        self.edit_output_dir.editingFinished.connect(self._on_output_dir_edited)
        self.btn_browse = QPushButton("浏览")
        self.btn_browse.setToolTip("选择输出文件夹")
        self.btn_browse.clicked.connect(self._browse_output_dir)
        self.btn_export = QPushButton("导出")
        self.btn_export.setToolTip("导出为剪辑后的音频文件")
        self.btn_export.clicked.connect(self._export)
        for b in (self.btn_reset, self.btn_export, self.btn_browse):
            b.setCursor(Qt.PointingHandCursor)
        out_row.addWidget(self.btn_reset)
        out_row.addWidget(self.lbl_output_dir)
        out_row.addWidget(self.edit_output_dir, 1)
        out_row.addWidget(self.btn_browse)
        out_row.addStretch()
        out_row.addWidget(self.btn_export)
        self.row_out = QWidget()
        self.row_out.setLayout(out_row)
        lay.addWidget(self.row_out)
        # 尾部弹性空间：窗口被拉高时空白集中在底部，不散落在各行之间
        lay.addStretch()

        self._update_time_boxes()
        self._update_mute_btn()
        self._update_play_btn()
        self._update_info()
        self.lbl_volume_pct.setText(f"{self.volume_slider.value()}%")
        self.export_started.connect(lambda: self._set_export_busy(True))
        self.export_finished.connect(self._set_export_busy)
        self._export_result.connect(self._on_export_result)

    def set_preview_only(self, on):
        """工作台的音频分离页：保留文件信息、时间标题、波形与起止/试听控件，
        只隐藏导出相关行（音量/勾选、输出格式、输出文件夹）。

        整行 QWidget 一起隐藏 —— 只藏控件会让时间框的「:」和参数标签留在界面上。
        """
        on = bool(on)
        self.row_file.setVisible(not on)
        self.row_fmt.setVisible(not on)
        self.row_out.setVisible(not on)
        if on:
            self.progress_export.setVisible(False)

    def _on_format_changed(self, *_a):
        ext = str(self.combo_format.currentData() or "")
        lossless = ext in audio_editor.CONV_LOSSLESS_EXT
        self.combo_br.setEnabled(not lossless)
        if lossless:
            self.combo_br.setCurrentIndex(0)
        self.combo_br.setToolTip("无损格式不需要码率" if lossless else "")

    def _set_export_busy(self, on):
        """导出期间显示一条忙碌进度条（后台线程跑 ffmpeg，条会真实滚动）。"""
        if on:
            try:
                from core import theme as _theme
                accent = _theme.theme_colors(self._is_dark())["accent"].name()
            except Exception:  # noqa: BLE001
                accent = "#2196F3"
            self.progress_export.setStyleSheet(
                "QProgressBar { background: transparent; border: none; }"
                f"QProgressBar::chunk {{ background: {accent}; border-radius: 4px; }}")
            self.progress_export.setRange(0, 0)
            self.progress_export.setVisible(True)
        else:
            self.progress_export.setRange(0, 100)
            self.progress_export.setValue(0)
            self.progress_export.setVisible(False)

    def _make_time_edit(self, dec=False):
        """分/秒时间文本框：dec=True 的秒字段支持一位小数（0.1s 精度）。

        与视频编辑窗口同规格（尺寸已整体放大）：分框 44px/2 位，秒框 58px/可含一位小数。
        """
        e = QLineEdit("00")
        e.setFixedWidth(58 if dec else 44)
        e.setAlignment(Qt.AlignCenter)
        e.setMaxLength(4 if dec else 2)
        return e

    def _make_colon(self):
        lbl = QLabel(":")
        lbl.setContentsMargins(0, 0, 0, 0)
        lbl.setFixedWidth(9)
        lbl.setAlignment(Qt.AlignCenter)
        return lbl

    def _make_time_box(self, edit_min, edit_sec):
        """分:秒 时间框子布局（紧邻无间距）"""
        box = QHBoxLayout()
        box.setSpacing(0)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(edit_min)
        box.addWidget(self._make_colon())
        box.addWidget(edit_sec)
        return box

    def _icon_path(self, name):
        """按当前主题返回图标路径：黑夜用 _white，白天用 _black

        §2026-11-12：走 `config.icon_path()`（打包版为 icons.rcc 单文件资源）。
        """
        suffix = "_white" if self._is_dark() else "_black"
        return config.icon_path(f"{name}{suffix}.png", "music_icon")

    def _set_btn_icon(self, btn, name, size=22):
        btn.setIcon(QIcon(self._icon_path(name)))
        btn.setIconSize(QSize(size, size))

    def _make_ctrl_btn(self, icon_name, tip, size=18):
        # 用 QToolButton + autoRaise：不再是 QPushButton，父级抽屉 QSS 的 QPushButton 规则
        # 不再匹配它。核心：禁止获取焦点，根除点击后平台主题绘制的蓝色焦点背景矩形。
        b = QToolButton()
        b.setAutoRaise(True)
        b.setToolButtonStyle(Qt.ToolButtonIconOnly)
        b.setFocusPolicy(Qt.NoFocus)  # 关键：禁止焦点，杜绝蓝色焦点高亮
        b.setFixedHeight(32)
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        self._set_btn_icon(b, icon_name, size)
        # 补全所有状态避免回退到平台默认绘制
        b.setStyleSheet(
            "QToolButton { background-color: transparent; border: none; "
            "padding: 0px; }"
            "QToolButton:enabled { background-color: transparent; border: none; }"
            "QToolButton:disabled { background-color: transparent; border: none; }"
            "QToolButton:hover { background-color: rgba(128, 128, 128, 0.12); border: none; }"
            "QToolButton:pressed { background-color: rgba(128, 128, 128, 0.20); border: none; }"
            "QToolButton:focus { background-color: transparent; border: none; }"
            "QToolButton:checked { background-color: transparent; border: none; }"
        )
        return b

    # ====================== 主题 ======================
    def _is_dark(self):
        mw = self._main_window
        if mw is not None and hasattr(mw, "dark_mode"):
            return bool(mw.dark_mode)
        return bool(getattr(config, "dark_mode", False))

    def refresh_theme(self):
        dark = self._is_dark()
        if getattr(self, "_ap_thm", None) == dark:
            return
        self._ap_thm = dark
        if not self.isVisible():
            self._ap_thm = None
            return
        self.wave.update()
        self._refresh_btn_icons()

    def _refresh_btn_icons(self):
        self._set_btn_icon(self.btn_set_start, "arrow_left_to_line")
        self._set_btn_icon(self.btn_rewind, "rewind")
        self._set_btn_icon(self.btn_play_range, "pause" if self._playing else "square_play")
        self._set_btn_icon(self.btn_play, "pause" if self._playing else "play")
        self._set_btn_icon(self.btn_stop, "stop")
        self._set_btn_icon(self.btn_forward, "fast_forward")
        self._set_btn_icon(self.btn_set_end, "arrow_right_to_line")
        self._update_mute_btn()

    # ====================== 加载 ======================
    def load(self, path):
        self.audio_path = path
        self._wave_token += 1
        if self._wave_thread is not None:
            self._wave_thread.cancel()
        self._waveform = []
        self.wave.set_peaks([])
        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(path))
        try:
            self._duration = audio_editor.probe_duration(path)
        except Exception:
            self._duration = 0.0
        self._start = 0.0
        self._end = None
        self._volume = 1.0
        self._muted = False
        self._play_mode = "full"
        self._position_ms = 0
        self._audio_output.setVolume(1.0)
        self.volume_slider.setValue(100)
        self._update_time_boxes()
        self._update_mute_btn()
        self._update_play_btn()
        self._update_info()
        self._update_clip_duration()
        self.lbl_volume_pct.setText("100%")
        self.wave.update()
        self.loaded.emit(self._duration)
        # 优先读波形缓存，避免重复解码；无缓存则后台解码并写入缓存
        cached = library_manager.load_music_wave(path)
        if cached:
            self._waveform = cached
            self.wave.set_peaks(self._waveform)
        else:
            token = self._wave_token
            self._wave_thread = _WaveformThread(path, 1000, token)
            self._wave_thread.start()

    def _on_peaks_ready(self, token, peaks):
        if token == self._wave_token:
            self._waveform = peaks or []
            self.wave.set_peaks(self._waveform)

    # ====================== 播放 ======================
    def _refresh_wave(self, px):
        """游标邻域局部重绘：播放推进/点击跳转只更新新旧游标附近窄条。

        最大化大波形下全图贴图数毫秒/帧；Qt 对 update(QRect) 自动裁剪，
        drawPixmap 只拷贝窄条像素 → 亚毫秒级。蓝段增长/回退均被窄条覆盖。
        """
        old = getattr(self, "_last_wave_px", -1)
        self._last_wave_px = px
        if old < 0 or px == old:
            if old < 0:
                self.wave.update()
            return
        w = self.wave.width()
        x0 = max(0, min(old, px) - 2)
        x1 = min(w, max(old, px) + 3)
        if x1 <= x0:
            self.wave.update()
            return
        self.wave.update(x0, 0, x1 - x0, self.wave.height())

    def _on_position_changed(self, pos_ms):
        self._position_ms = pos_ms
        # 选中区域循环：到结束点回到开始
        if self._playing and self._play_mode == "range" and self._end is not None \
                and pos_ms >= self._end * 1000:
            self._player.setPosition(int(self._start * 1000))
        dur = self._duration
        if dur > 0:
            px = int(pos_ms / 1000.0 / dur * self.wave.width())
            self._refresh_wave(px)
        self._update_info()

    def _on_duration_changed(self, ms):
        if ms > 0:
            self._duration = ms / 1000.0
            self.wave.update()
            self._update_info()
            self._update_clip_duration()

    def _on_media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            # 循环播放：播放按钮循环全部，[▶] 循环选中
            if self._play_mode == "range":
                self._player.setPosition(int(self._start * 1000))
            else:
                self._player.setPosition(0)
            self._player.play()

    def _on_playback_state(self, state):
        self._playing = state == QMediaPlayer.PlaybackState.PlayingState
        self._update_play_btn()
        self.state_changed.emit(self._playing)

    def _toggle_play(self):
        if not self.audio_path:
            return
        if self._playing:
            self._player.pause()
        else:
            self.play()  # 从当前进度处播放，而非从头

    def _toggle_play_range(self):
        if not self.audio_path:
            return
        # 选中区域播放：始终从选中区域起点从头播放，不切换为暂停
        self._play_mode = "range"
        self._player.setPosition(int(self._start * 1000))
        self._player.play()

    def _stop(self):
        self._player.stop()
        self._position_ms = 0
        self.wave.update()
        self._update_info()

    def _clamp_to_range(self, sec):
        if self._end is not None:
            sec = min(sec, self._end)
        if self._start > 0:
            sec = max(sec, self._start)
        return sec

    def _seek_to_ratio(self, ratio, immediate=False):
        if self._duration <= 0:
            return
        sec = self._clamp_to_range(ratio * self._duration)
        # 本地先行：窗口坐标→进度是固定公式（x/宽度），点击/拖拽时立即算出
        # 进度并更新 UI（游标/蓝段/时间即时到位），不等播放器事件链回灌；
        # 播放器 seek 合并异步执行，positionChanged 回灌时自动校正（几乎一致）
        self._position_ms = int(sec * 1000)
        if self._duration > 0:
            px = int(sec / self._duration * self.wave.width())
            self._refresh_wave(px)
        self._update_info()
        if immediate:
            # 按下即跳：直接走 flush，不创建 80ms 合并定时器（18.32）
            self._seek_pending = (self._seek_token, max(0.0, sec))
            self._flush_seek(self._seek_token)
        else:
            self._queue_seek(sec)

    def _queue_seek(self, sec):
        """合并 seek：80ms 内多次请求只发最后一次。
        快速点击/拖拽播放头时播放器后端只收到一次跳转，避免管线被打满卡顿。"""
        self._seek_token += 1
        token = self._seek_token
        self._seek_pending = (token, max(0.0, sec))
        QTimer.singleShot(80, lambda: self._flush_seek(token))

    def _flush_seek(self, token):
        if self._seek_pending is None or self._seek_pending[0] != token:
            return  # 已被更新的请求取代
        sec = self._seek_pending[1]
        self._seek_pending = None
        try:
            self._player.setPosition(int(sec * 1000))
        except Exception:
            pass

    def _flush_seek_now(self):
        """松手立即补发最后一次 seek，不等 80ms 合并定时器（18.32）"""
        if self._seek_pending is not None:
            self._flush_seek(self._seek_pending[0])

    def _rewind_5(self):
        self._nudge(-5)

    def _forward_5(self):
        self._nudge(5)

    def _nudge(self, delta):
        """快进/快退合并：80ms 内连续点击累加偏移，一次跳转到位"""
        self._nudge_delta += delta
        self._nudge_token += 1
        token = self._nudge_token
        QTimer.singleShot(80, lambda: self._flush_nudge(token))

    def _flush_nudge(self, token):
        if token != self._nudge_token:
            return
        delta = self._nudge_delta
        self._nudge_delta = 0
        if delta == 0:
            return
        try:
            base = self._player.position()
            self._player.setPosition(max(0, base + int(delta * 1000)))
        except Exception:
            pass

    # ====================== 起止设置 ======================
    def _set_start_sec(self, sec):
        sec = max(0.0, min(sec, self._duration))
        self._start = sec
        if self._end is not None and self._start >= self._end:
            self._end = None
        self._update_time_boxes()
        self.wave.update()
        self._emit_params()

    def _set_end_sec(self, sec):
        sec = max(0.0, min(sec, self._duration))
        if sec <= self._start:
            self._end = None
        else:
            self._end = sec
        self._update_time_boxes()
        self.wave.update()
        self._emit_params()

    def _set_start_now(self):
        if self._duration <= 0:
            return
        self._set_start_sec(self._position_ms / 1000.0)

    def _set_end_now(self):
        if self._duration <= 0:
            return
        self._set_end_sec(self._position_ms / 1000.0)

    # ====================== 音量 ======================
    def _on_volume_slider(self, value):
        self._volume = value / 100.0
        self._muted = False
        self._audio_output.setVolume(self._volume)
        self._update_mute_btn()
        self.lbl_volume_pct.setText(f"{value}%")
        self._emit_params()

    def eventFilter(self, obj, ev):
        # 音量滑块悬停：按光标位置实时显示音量百分比
        if obj is self.volume_slider:
            if ev.type() == QEvent.MouseMove:
                w = self.volume_slider.width()
                if w > 0:
                    x = ev.position().x()
                    pct = int(round(max(0.0, min(1.0, x / w)) * 100))
                    QToolTip.showText(ev.globalPosition().toPoint(),
                                      f"{pct}%", self.volume_slider)
            elif ev.type() == QEvent.Leave:
                QToolTip.hideText()
        return False

    def _toggle_mute(self):
        self._muted = not self._muted
        self._audio_output.setVolume(0.0 if self._muted else self._volume)
        self._update_mute_btn()

    def _update_mute_btn(self):
        if self._muted or self._volume <= 0.001:
            self._set_btn_icon(self.btn_mute, "volume_x")  # 静音
        elif self._volume < 0.34:
            self._set_btn_icon(self.btn_mute, "volume")  # 小音量
        elif self._volume < 0.67:
            self._set_btn_icon(self.btn_mute, "volume_1")  # 中等音量
        else:
            self._set_btn_icon(self.btn_mute, "volume_2")  # 大音量

    # ====================== 时间框 ======================
    @staticmethod
    def _time_parts(total):
        """把秒拆成 (分, 秒)；四舍五入到整秒时先整体进位，避免出现 00:60。"""
        total = max(0.0, float(total or 0.0))
        if abs(total - round(total)) < 0.05:
            return divmod(int(round(total)), 60)
        m = int(total // 60)
        return m, total - m * 60

    def _update_time_boxes(self):
        m, s = self._time_parts(self._start)
        self.edit_start_min.setText(f"{m:02d}")
        self._set_sec_text(self.edit_start_sec, s)
        end = self._end if self._end is not None else self._duration
        m, s = self._time_parts(end)
        self.edit_end_min.setText(f"{m:02d}")
        self._set_sec_text(self.edit_end_sec, s)

    @staticmethod
    def _set_sec_text(edit_sec, s):
        """秒字段写回：整数秒显示 2 位（mm:ss），含小数显示 1 位（mm:ss.s）"""
        if abs(s - round(s)) < 0.05:
            edit_sec.setText(f"{int(round(s)):02d}")
        else:
            edit_sec.setText(f"{s:04.1f}")

    def _on_start_edited(self):
        try:
            m = int(self.edit_start_min.text() or "0")
            s = float(self.edit_start_sec.text() or "0")
        except ValueError:
            return
        self._set_start_sec(m * 60 + s)

    def _on_end_edited(self):
        try:
            m = int(self.edit_end_min.text() or "0")
            s = float(self.edit_end_sec.text() or "0")
        except ValueError:
            return
        self._set_end_sec(m * 60 + s)

    # ====================== 信息行 ======================
    def _update_info(self):
        self.lbl_cur_time.setText(_fmt_time(self._position_ms / 1000.0))
        self.lbl_total_time.setText(_fmt_time(self._duration))
        name = os.path.basename(self.audio_path) if self.audio_path else ""
        self.lbl_file_name.setText(name)

    # ====================== 导出时长 ======================
    def _clip_duration(self):
        end = self._end if self._end is not None else self._duration
        return max(0.0, end - self._start)

    def _update_clip_duration(self):
        self.lbl_clip_duration.setText(f"导出 {_fmt_time(self._clip_duration())}")

    # ====================== 参数 ======================
    def _emit_params(self):
        self._update_clip_duration()
        self.params_changed.emit(self.get_params())

    def get_params(self):
        end = self._end
        if end is not None and end >= self._duration - 0.001:
            end = None
        has_clip = (self._start > 0 or end is not None
                    or abs(self._volume - 1.0) > 0.01)
        return {
            "start": round(self._start, 3),
            "end": round(end, 3) if end is not None else None,
            "volume": round(self._volume, 4),
            "has_clip": has_clip,
        }

    def set_params(self, params):
        d = params or {}
        self._start = max(0.0, float(d.get("start", 0.0)))
        end = d.get("end")
        self._end = float(end) if end else None
        vol = float(d.get("volume", 1.0))
        self._volume = max(0.0, min(1.0, vol))
        self._muted = False
        self._audio_output.setVolume(self._volume)
        self.volume_slider.setValue(int(round(self._volume * 100)))
        self.lbl_volume_pct.setText(f"{self.volume_slider.value()}%")
        self._update_time_boxes()
        self._update_mute_btn()
        self._update_clip_duration()
        self.wave.update()

    def reset(self):
        self._start = 0.0
        self._end = None
        self._volume = 1.0
        self._muted = False
        self._play_mode = "full"
        self._player.pause()
        self._audio_output.setVolume(1.0)
        self.volume_slider.setValue(100)
        self.lbl_volume_pct.setText("100%")
        self._player.setPosition(0)
        self.combo_format.setCurrentIndex(0)
        self.combo_br.setCurrentIndex(0)
        self.combo_sr.setCurrentIndex(0)
        self.combo_ch.setCurrentIndex(0)
        self.chk_delete.setChecked(False)
        self.chk_add.setChecked(False)
        self._update_time_boxes()
        self._update_mute_btn()
        self._update_play_btn()
        self.wave.update()
        self._emit_params()

    def stop(self):
        self._player.stop()

    # ----- 供外部（音乐库列表选中/双击）调用 -----
    def release_file(self, path=None):
        """删除文件前调用：取消波形解码线程并卸载播放源，释放文件句柄，避免删除失败

        AUD-161：只取消**正在解码这首歌**的线程（删别的文件时不动它）；取消后
        最多等 100ms —— 解码线程会自己 `kill()` 掉 ffmpeg，剩下的由删除方重试兜底。
        """
        th = self._wave_thread
        if th is not None:
            cur = str(getattr(th, "_path", "") or "")
            if not path or not cur or os.path.normcase(os.path.abspath(cur)) == \
                    os.path.normcase(os.path.abspath(str(path))):
                th.cancel()
                th.wait(100)
                self._wave_thread = None
        if not path or self.audio_path == path:
            self._player.stop()
            self._player.setSource(QUrl())
            self.audio_path = None
            self._playing = False
            self._position_ms = 0
            self._duration = 0.0
            self._last_wave_px = -1
            self._waveform = []
            self.wave.set_peaks([])
            self.wave.update()
            # 导出后“删除源文件”会走到这里：把界面一起清掉，别继续显示已删的文件（AUD-163）
            self._update_info()
            self._update_time_boxes()
            self._update_clip_duration()
            self._update_play_btn()

    def is_playing(self):
        return self._playing and self.audio_path is not None

    def play(self):
        if not self.audio_path:
            return
        self._play_mode = "full"
        pos = self._player.position() / 1000.0
        if self._duration > 0 and pos >= self._duration - 0.05:
            self._player.setPosition(0)
        self._player.play()

    def pause(self):
        self._player.pause()

    # ====================== 保存 / 导出 ======================
    def _save(self):
        self.save_requested.emit(self.get_params())

    def _export(self):
        if self._exporting:
            return
        if not self.audio_path or not os.path.isfile(self.audio_path):
            return
        params = self.get_params()
        src = self.audio_path
        ext = str(self.combo_format.currentData() or ".mp3")
        base = os.path.splitext(os.path.basename(src))[0]
        end = params["end"] if params["end"] is not None else self._duration
        full = (params["start"] <= 0.001 and
                (params["end"] is None or end >= self._duration - 0.05))
        if full:
            name = f"{base}{ext}"            # 未设起止 = 整首转换
        else:
            suffix = f"_{_fmt_mmss(params['start'])}-{_fmt_mmss(end)}"
            name = f"{base}_剪{suffix}{ext}"
        out_dir = self.edit_output_dir.text().strip() or self._audio_output_dir()
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            from ui_frameless_msgbox import FramelessMessageBox
            FramelessMessageBox.warning(self, "导出失败", f"无法创建输出文件夹：{e}")
            return
        output = _unique_output_path(out_dir, name)

        self._exporting = True
        self._export_ctx = {
            "src": src, "output": output,
            "delete": bool(self.chk_delete.isChecked()),
            "add": bool(self.chk_add.isChecked()),
        }
        self.btn_export.setEnabled(False)
        self.export_started.emit()
        # 2026-11-25：ffmpeg 放后台线程 —— 否则主线程被阻塞，忙碌进度条永远转不起来
        threading.Thread(
            target=self._export_run,
            args=(src, output, params["start"], params["end"], params["volume"],
                  self.combo_br.currentData(), self.combo_sr.currentData(),
                  self.combo_ch.currentData()),
            daemon=True).start()

    def _export_run(self, src, output, start, end, volume, bitrate, sample_rate,
                    channels):
        try:
            audio_editor.cut_audio(
                src, output, start=start, end=end, volume=volume,
                bitrate=bitrate, sample_rate=sample_rate, channels=channels)
            res = (True, f"已导出到\n{output}", output)
        except Exception as e:  # noqa: BLE001
            res = (False, str(e), output)
        try:
            self._export_result.emit(*res)
        except RuntimeError:
            pass

    def _on_export_result(self, success, msg, output):
        self._exporting = False
        self.btn_export.setEnabled(True)
        self.export_finished.emit(bool(success))
        ctx = self._export_ctx or {}
        src = str(ctx.get("src") or "")
        delete = bool(ctx.get("delete"))
        add = bool(ctx.get("add"))

        if success and (delete or add):
            if delete and src and os.path.isfile(src):
                # 自己还占着源文件句柄，先放开再删（Windows 否则报 WinError 32）。
                # 工作台里其它选项卡也可能加载了同一首，交给顶层统一释放。
                top = self.window()
                if hasattr(top, "release_source_everywhere"):
                    top.release_source_everywhere(src)
                else:
                    self.release_file(src)
                try:
                    os.remove(src)
                except OSError:
                    pass
            self.export_done.emit({"src": src, "dst": output,
                                   "delete": delete, "add": add})

        # §8.207：听雪的消息框 API 与独立剪辑版不同（点按钮返回**文本**，不是下标），
        # 所以导出成功那句改成 question(...) + 文案比对。
        from ui_frameless_msgbox import FramelessMessageBox
        if success:
            res = FramelessMessageBox.question(
                self, "导出成功",
                f"{msg}" + ("\n\n源文件已删除。" if delete else "") +
                "\n\n要打开所在文件夹吗？",
                ["打开文件夹", "确定"])
            if res == "打开文件夹":
                from utils import open_folder
                open_folder(output)      # 传文件 → 打开父目录并选中该文件
        else:
            FramelessMessageBox.warning(self, "导出失败", msg)

    # ====================== 输出目录（音乐剪辑专属） ======================
    def _audio_output_dir(self):
        """读取音乐剪辑专属的输出目录（独立持久化，不影响在线下载目录）"""
        try:
            return config.editor_output_dir()
        except Exception:  # noqa: BLE001
            return os.path.join(config.AV_PERSIST_DIR, "download", "music")

    def _persist_audio_output_dir(self, d):
        if not d:
            return
        d = d.rstrip("\\/")
        if d:
            d = os.path.normpath(d)
        try:
            config.save_editor_output_dir(d)
        except Exception:  # noqa: BLE001
            pass
        if hasattr(self, "edit_output_dir"):
            self.edit_output_dir.setText(d)

    def _browse_output_dir(self):
        from PySide6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(
            self, "选择输出文件夹", self._audio_output_dir())
        if d:
            self._persist_audio_output_dir(d)

    def _on_output_dir_edited(self):
        self._persist_audio_output_dir(self.edit_output_dir.text().strip())

    # ====================== 播放按钮 ======================
    def _update_play_btn(self):
        self._set_btn_icon(self.btn_play, "pause" if self._playing else "play")
        # 选中区域播放按钮不切换为暂停，始终保持"播放选中区域"图标
        self._set_btn_icon(self.btn_play_range, "square_play")
