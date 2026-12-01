# -*- coding: utf-8 -*-
"""音乐剪辑窗口（§8.207 从懒图/独立剪辑版搬入听雪）

上下结构：
- 上部：添加文件区（文件名 + 属性）
- 下部：复用音乐库的音频试听/剪辑控件（`AudioPlayerWidget`）
- 支持拖拽音频文件加入

2026-11-25：内容拆到 `ui_audio_editor_panel.AudioEditorPanel`，
「音频处理工作台」的剪辑选项卡复用同一个面板；本窗只保留外壳与入口适配。

与独立版的差别（只有外壳与入口适配，剪辑逻辑一行未动）：
- 基类换成听雪的 `ui_frameless_dialog.FramelessDialog`，并传 `opaque_shell=True`
  （不透明直角外壳、无阴影）—— 波形播放/拖拽是高频重绘，透明分层窗 + 阴影特效
  会反复整窗重合成，表现为"鼠标一直慢半拍"（独立版原注释 18.33 记录过）；
- 深浅主题不再"读主窗口 app_config"，而是由 `main.py` 显式调 `set_dark_mode()`；
- 单实例：本地列表右键重复点只激活已有窗口。

接口：
- `AudioEditorDialog(parent, audio_path=None, dark_mode=None)`
- `instance()` 当前窗口（已销毁返回 None）
- `load_file(path)` / `set_dark_mode(dark)`
"""
import os

from PySide6.QtCore import Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent

import config
from ui_frameless_dialog import FramelessDialog

from .ui_audio_editor_panel import AudioEditorPanel


class AudioEditorDialog(FramelessDialog):
    """音频剪辑窗口：上部添加文件区 + 下部试听/剪辑控件（单实例）。"""

    # 导出完成（src/dst/delete/add）→ 组合根同步当前列表
    export_done = Signal(dict)

    _instance = None

    @classmethod
    def instance(cls):
        """当前已打开的音乐剪辑窗口；已销毁（WA_DeleteOnClose）时返回 None"""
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

    def __init__(self, parent=None, audio_path=None, dark_mode=None):
        # opaque_shell=True：不透明直角外壳（无阴影/无透明背景）。原因见模块头。
        # geometry_key：记住用户调过的尺寸/位置；show_pin=False：剪辑窗不需要置顶按钮。
        super().__init__(parent, title="音乐剪辑", min_width=640, min_height=480,
                         geometry_key="music_editor", default_size=(760, 560),
                         show_pin=False, opaque_shell=True)
        if dark_mode is not None:
            self.dark_mode = bool(dark_mode)
        else:
            self.dark_mode = bool(config.DARK_MODE_DEFAULT)
        self.main_window = parent
        self.audio_path = None

        self._build_ui()
        self.setAcceptDrops(True)

        # 非模态窗口走 `show()`，基类只在 `exec()` 里恢复几何 —— 这里补一次：
        # 有记录就按记录放，没有就居中到主窗口（与设置窗一致，不贴屏幕左上角）。
        if not self._restore_geometry():
            self._center_over_parent()

        if audio_path and os.path.isfile(audio_path):
            self.load_file(audio_path)
        AudioEditorDialog._instance = self

    # ====================== UI ======================
    def _build_ui(self):
        # show_save_button=False（默认）：独立窗口没有音乐库保存场景
        self.panel = AudioEditorPanel(self, main_window=self)
        self.panel.export_done.connect(self.export_done.emit)
        self.content_layout.addWidget(self.panel, 1)

        # 探针/外部沿用的属性（指向面板里的同一批控件）
        self.lbl_file_name = self.panel.lbl_file_name
        self.lbl_props = self.panel.lbl_props
        self.player = self.panel.player

        self._finalize_frameless()

    # ====================== 文件加载 ======================
    def load_file(self, path):
        self.audio_path = path
        self.panel.load_file(path)

    # ====================== 主题 ======================
    def set_dark_mode(self, dark):
        """`main.py::_set_dark()` 切主题时显式调用（不靠父子广播）。"""
        self.dark_mode = bool(dark)
        self._dlg_last_theme = None     # 强制重刷（否则同值会被 `_apply_theme` 跳过）
        self._apply_theme()
        self.panel.refresh_theme()

    def showEvent(self, event):
        super().showEvent(event)
        # 隐藏期间 `refresh_theme()` 会跳过刷新，这里补上（波形/按钮图标）
        self.panel.refresh_theme()

    # ====================== 生命周期 ======================
    def closeEvent(self, ev):
        # 单实例：关闭即释放引用（WA_DeleteOnClose 销毁窗口）
        AudioEditorDialog._instance = None
        self.panel.stop()
        super().closeEvent(ev)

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
