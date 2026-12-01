# -*- coding: utf-8 -*-
"""单行省略标签（公共控件）。

原先 `_ElideLabel` 在 `ui_local_download` / `ui_mini_bar` / `ui_online_music` /
`ui_settings_dialog` / `ui_source_priority` 里各有一份实现，省略宽度、tooltip、
空文本显隐都不一致。这里收拢成一份，用构造参数保留各处差异：

    ElideLabel(text, parent)                        # 右侧省略
    ElideLabel(text, parent, mode=Qt.ElideMiddle)   # 路径列：省略中间
    ElideLabel(text, tooltip=True)                  # 完整文本进 tooltip
    ElideLabel(text, font_px=10, fixed_height=14,   # 迷你条说明行
               color="#b8b8c2", hide_when_empty=True)

`text()` 返回**完整文本**（不是被省略后的显示串），便于调用方回读。
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QLabel, QSizePolicy


class ElideLabel(QLabel):
    """宽度不够时按 `mode` 省略的单行标签。"""

    def __init__(self, text="", parent=None, mode=Qt.ElideRight, *,
                 tooltip=False, hide_when_empty=False,
                 font_px=None, fixed_height=None, color=None):
        super().__init__(parent)
        self._full = str(text or "")
        self._mode = mode
        self._tooltip = bool(tooltip)
        self._hide_when_empty = bool(hide_when_empty)
        # 省略是本控件的职责：不让完整文本反过来把父布局撑宽。
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        if font_px:
            f = QFont(self.font())
            f.setPixelSize(max(1, int(font_px)))
            self.setFont(f)
        if fixed_height:
            self.setFixedHeight(int(fixed_height))
        if color is not None:
            self.set_text_color(color)
        if self._hide_when_empty:
            self.setVisible(bool(self._full))
        self._apply_elide()

    # ---------------------------------------------------------------- 文本
    def setText(self, text):                     # noqa: N802（Qt 命名）
        text = str(text or "")
        # 5Hz 刷新会反复 setText 同一个值：没变就别重排，避免闪烁。
        if text == self._full:
            return
        self._full = text
        if self._hide_when_empty:
            self.setVisible(bool(text))
        self._apply_elide()

    def text(self):                              # noqa: N802（Qt 命名）
        return self._full

    def set_text_color(self, color):
        self.setStyleSheet("color:%s;" % QColor(color).name())

    def _apply_elide(self):
        if not self._full:
            super().setText("")
            if self._tooltip:
                self.setToolTip("")
            return
        fm = self.fontMetrics()
        super().setText(fm.elidedText(self._full, self._mode,
                                      max(24, self.width() - 2)))
        if self._tooltip:
            self.setToolTip(self._full)

    def resizeEvent(self, e):                    # noqa: N802（Qt 命名）
        super().resizeEvent(e)
        self._apply_elide()
