# -*- coding: utf-8 -*-
"""音频剪辑面板（从音频剪辑窗口拆出来的可嵌入控件）。

「音频剪辑」窗口与「音频处理工作台」的剪辑选项卡共用这一套 UI：
上部添加文件区（文件名 + 属性），下部试听/剪辑控件（`AudioPlayerWidget`）。
"""
import os

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

import config

try:
    from editor import audio_editor
except ImportError:  # pragma: no cover
    import audio_editor  # type: ignore

try:
    from editor.ui_audio_player_widget import AudioPlayerWidget
except ImportError:  # pragma: no cover
    from ui_audio_player_widget import AudioPlayerWidget  # type: ignore


def _fmt_duration(sec):
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _fmt_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)}B" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024


def _format_props(info: dict) -> str:
    parts = []
    fmt = (info.get("format") or "").upper()
    if fmt:
        parts.append(fmt)
    if info.get("codec"):
        parts.append(info["codec"])
    if info.get("sample_rate"):
        parts.append(f"{info['sample_rate'] / 1000:.1f}kHz")
    if info.get("channels"):
        parts.append(f"{info['channels']}声道")
    if info.get("bitrate"):
        parts.append(f"{info['bitrate'] // 1000}kbps")
    if info.get("duration"):
        parts.append(f"时长 {_fmt_duration(info['duration'])}")
    return "  |  ".join(parts) if parts else "未知格式"


def _format_basic_props(path: str, duration: float = 0.0) -> str:
    parts = []
    ext = os.path.splitext(path)[1].lstrip(".").upper()
    if ext:
        parts.append(ext)
    try:
        parts.append(_fmt_size(os.path.getsize(path)))
    except OSError:
        pass
    if duration and duration > 0:
        parts.append(f"时长 {_fmt_duration(duration)}")
    return "  |  ".join(parts) if parts else "未知格式"


class AudioEditorPanel(QWidget):
    """添加文件 + 属性 + 试听/剪辑控件。"""

    file_loaded = Signal(str)
    export_done = Signal(dict)

    def __init__(self, parent=None, main_window=None, show_save_button=False,
                 preview_only=False):
        super().__init__(parent)
        self.main_window = main_window or parent
        self.audio_path = ""
        self._pending_props_path = ""
        self._build_ui(show_save_button)
        if preview_only:
            self.player.set_preview_only(True)
        self.setAcceptDrops(True)

    def _build_ui(self, show_save_button):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        top = QFrame()
        top.setObjectName("fileArea")
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(4)

        row1 = QHBoxLayout()
        row1.setSpacing(6)
        row1.addWidget(QLabel("文件名:"))
        self.lbl_file_name = QLabel("（未选择文件）")
        self.lbl_file_name.setObjectName("fileName")
        self.lbl_file_name.setWordWrap(True)
        row1.addWidget(self.lbl_file_name, 1)
        self.btn_open = QPushButton("打开文件")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.clicked.connect(self._on_open)
        row1.addWidget(self.btn_open)
        top_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        row2.addWidget(QLabel("属性:"))
        self.lbl_props = QLabel("请选择或拖入音频文件")
        self.lbl_props.setObjectName("fileProps")
        self.lbl_props.setWordWrap(True)
        row2.addWidget(self.lbl_props, 1)
        top_layout.addLayout(row2)

        layout.addWidget(top)

        # `main_window` 只用来读 `dark_mode`（AudioPlayerWidget 内部会沿父链找）
        self.player = AudioPlayerWidget(self, main_window=self.main_window)
        self.player.btn_save.setVisible(bool(show_save_button))
        self.player.export_done.connect(self.export_done.emit)
        layout.addWidget(self.player, 1)

    # ====================== 文件加载 ======================
    def _on_open(self):
        start_dir = (os.path.dirname(self.audio_path) if self.audio_path
                     else config.editor_output_dir())
        path, _ = QFileDialog.getOpenFileName(
            self, "选择音频文件", start_dir,
            "音频文件 (*.mp3 *.wav *.aac *.flac *.ogg *.m4a *.wma *.opus);;所有文件 (*.*)"
        )
        if path:
            self.load_file(path)

    def load_file(self, path):
        self.audio_path = str(path or "")
        self.player.load(self.audio_path)
        self.lbl_file_name.setText(os.path.basename(self.audio_path))
        self.lbl_file_name.setToolTip(self.audio_path)
        self._pending_props_path = self.audio_path
        try:
            info = audio_editor.probe_info(self.audio_path)
            self.lbl_props.setText(_format_props(info))
        except Exception:  # noqa: BLE001
            # ffmpeg 探测失败（部分带封面等附加流的文件）：先显示基础信息，
            # 稍后补播放器解出来的时长。
            self.lbl_props.setText(_format_basic_props(self.audio_path))
            QTimer.singleShot(800, self._refresh_props_with_player_duration)
        self.file_loaded.emit(self.audio_path)

    def _refresh_props_with_player_duration(self):
        if self.audio_path != self._pending_props_path:
            return
        dur = getattr(self.player, "_duration", 0.0) or 0.0
        if dur > 0:
            self.lbl_props.setText(_format_basic_props(self.audio_path, dur))

    # ====================== 主题 / 生命周期 ======================
    def refresh_theme(self):
        try:
            self.player.refresh_theme()
        except Exception:  # noqa: BLE001
            pass

    def stop(self):
        try:
            self.player.stop()
        except Exception:  # noqa: BLE001
            pass

    # ====================== 拖拽 ======================
    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent):
        for url in event.mimeData().urls():
            p = url.toLocalFile()
            if p and os.path.isfile(p):
                self.load_file(p)
                break
        event.acceptProposedAction()
