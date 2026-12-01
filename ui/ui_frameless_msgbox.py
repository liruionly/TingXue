# -*- coding: utf-8 -*-
"""
无边框消息框（统一中文按钮 + 无边框样式）
替代 QMessageBox，解决按钮英文、有系统边框的问题。

用法：
    from ui_frameless_msgbox import FramelessMessageBox
    ret = FramelessMessageBox.question(self, "标题", "消息内容",
                                        buttons=["保存", "不保存", "取消"])
    if ret == "保存":
        ...
    elif ret == "取消":
        ...

    # 快捷方法
    FramelessMessageBox.information(self, "标题", "内容")
    FramelessMessageBox.warning(self, "标题", "内容")
    FramelessMessageBox.yes_no(self, "标题", "内容")  # 返回 True/False
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QWidget,
)
from ui_frameless_dialog import ChineseLineEdit, FramelessDialog
import config          # §2026-09-21：按钮样式统一走 config.button_qss / primary_button_qss


class FramelessMessageBox(FramelessDialog):
    """无边框消息框：中文按钮 + 无边框 + 深浅色自适应"""

    def __init__(self, parent=None, title="", text="", buttons=None,
                 icon_type="question", min_width=360):
        # §8.210（用户："「恢复默认设置」的弹出窗口，「置顶」按钮也删除掉"）：
        # 消息框是"问一句就关"的临时窗，置顶没有意义 —— 和设置窗同一处理（`show_pin=False`）。
        super().__init__(parent, title=title, min_width=min_width, min_height=0,
                         show_pin=False)
        self._clicked_button = None
        self._build_ui(text, buttons or ["确定"], icon_type)
        self._finalize_frameless()

    def _build_ui(self, text, buttons, icon_type):
        main = self.content_layout
        main.setContentsMargins(20, 16, 20, 16)
        main.setSpacing(16)

        # 消息文本
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("font-size:13px;line-height:1.5;")
        lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        main.addWidget(lbl)

        main.addStretch()

        # 按钮行
        btn_row = QWidget()
        bl = QHBoxLayout(btn_row)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        bl.addStretch()

        for i, btn_text in enumerate(buttons):
            btn = QPushButton(btn_text)
            btn.setFixedHeight(32)
            btn.setMinimumWidth(72)
            btn.setCursor(Qt.PointingHandCursor)
            # 第一个按钮为主按钮（实心），其余为次按钮（描边）。
            # §2026-09-21（用户第 4 条）：原来主按钮写死 #4FC3F7、次按钮写死
            # `color:#666; border:1px solid #ccc` —— 后者是**浅色专用色值**，黑夜模式下
            # 深底上配 #666 灰字几乎看不见。现在主次都取自统一配方（见 config.button_qss），
            # 主次靠"实心 vs 描边"区分，不再靠硬编码颜色。
            _dark = bool(self._is_dark())
            if i == 0:
                btn.setStyleSheet(config.primary_button_qss(_dark)
                                  + "QPushButton { font-size:12px; }")
            else:
                btn.setStyleSheet(config.button_qss(_dark, pad="0 12px")
                                  + "QPushButton { font-size:12px; }")
            btn.clicked.connect(lambda checked, t=btn_text: self._on_button_clicked(t))
            bl.addWidget(btn)

        main.addWidget(btn_row)

    def _on_button_clicked(self, text):
        self._clicked_button = text
        self.accept()

    def exec(self):
        """模态执行，返回点击的按钮文本；关闭（X按钮）返回 None"""
        super().exec()
        return self._clicked_button

    # ============ 快捷静态方法 ============

    @staticmethod
    def question(parent, title, text, buttons=None):
        """通用问答框，返回点击的按钮文本"""
        dlg = FramelessMessageBox(parent, title=title, text=text,
                                   buttons=buttons or ["确定", "取消"],
                                   icon_type="question")
        return dlg.exec()

    @staticmethod
    def information(parent, title, text):
        """信息提示框，只有"确定"按钮"""
        dlg = FramelessMessageBox(parent, title=title, text=text,
                                   buttons=["确定"], icon_type="info")
        dlg.exec()

    @staticmethod
    def warning(parent, title, text):
        """警告框，只有"确定"按钮"""
        dlg = FramelessMessageBox(parent, title=title, text=text,
                                   buttons=["确定"], icon_type="warning")
        dlg.exec()

    @staticmethod
    def yes_no(parent, title, text):
        """是/否框，返回 True（是）/ False（否/关闭）"""
        dlg = FramelessMessageBox(parent, title=title, text=text,
                                   buttons=["是", "否"], icon_type="question")
        return dlg.exec() == "是"


class FramelessInputBox(FramelessDialog):
    """无边框文本输入框（选项卡改名、新建列表命名等用）。

    与 `FramelessMessageBox` 同一套外壳，样式统一；回车 = 确定，Esc = 取消。
    """

    def __init__(self, parent=None, title="", text="", default="", min_width=380):
        # §8.210：输入框同样是一次性临时窗 → 不显示「置顶」按钮。
        super().__init__(parent, title=title, min_width=min_width, min_height=0,
                         show_pin=False)
        self._result = None
        self._build_ui(text, default)
        self._finalize_frameless()

    def _build_ui(self, text, default):
        main = self.content_layout
        main.setContentsMargins(20, 16, 20, 16)
        main.setSpacing(12)

        if text:
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("font-size:13px;")
            main.addWidget(lbl)

        self.edit = ChineseLineEdit(str(default or ""))
        self.edit.setFixedHeight(30)
        self.edit.selectAll()
        self.edit.returnPressed.connect(self._on_ok)
        main.addWidget(self.edit)

        btn_row = QWidget()
        bl = QHBoxLayout(btn_row)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        bl.addStretch()
        btn_ok = QPushButton("确定")
        btn_ok.setFixedHeight(32)
        btn_ok.setMinimumWidth(72)
        btn_ok.setCursor(Qt.PointingHandCursor)
        # §2026-09-21（用户第 4 条）：主/次按钮都取自统一配方（原来写死浅色专用色值，
        # 黑夜模式下"取消"是深底灰字，几乎看不见）
        _dark = bool(self._is_dark())
        btn_ok.setStyleSheet(config.primary_button_qss(_dark)
                             + "QPushButton { font-size:12px; }")
        btn_ok.clicked.connect(self._on_ok)
        btn_cancel = QPushButton("取消")
        btn_cancel.setFixedHeight(32)
        btn_cancel.setMinimumWidth(72)
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.setStyleSheet(config.button_qss(_dark, pad="0 12px")
                                 + "QPushButton { font-size:12px; }")
        btn_cancel.clicked.connect(self.reject)
        bl.addWidget(btn_ok)
        bl.addWidget(btn_cancel)
        main.addWidget(btn_row)

    def _on_ok(self):
        text = (self.edit.text() or "").strip()
        if not text:
            return               # 空名不接受（保持对话框开着，让用户改）
        self._result = text
        self.accept()

    def showEvent(self, e):
        super().showEvent(e)
        self.edit.setFocus()

    @staticmethod
    def get_text(parent, title, text="", default=""):
        """弹出输入框；返回去空白后的文本，取消/关闭返回 None"""
        dlg = FramelessInputBox(parent, title=title, text=text, default=default)
        dlg.exec()
        return dlg._result
