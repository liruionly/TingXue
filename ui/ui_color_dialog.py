# -*- coding: utf-8 -*-
"""
无边框取色对话框（**中文界面**）

替代 `QColorDialog`（§8.139 用户："颜色设置窗口没做无边框，全是英文，请改成中文"）：
Qt 自带的取色器按钮/标签全英文（要中文得额外装 qttranslations），而且带系统边框，
和本项目其它弹窗（`FramelessDialog` 家族）风格不一致。这里自己画一个。

用法：
    from ui_color_dialog import FramelessColorDialog
    c = FramelessColorDialog.get_color(self, "#07c556", "选择桌面歌词颜色")
    if c is not None:               # 取消/关闭返回 None
        ...

界面：饱和度-明度方块 + 色相条 + 颜色值（#RRGGBB）+ 红/绿/蓝 + 常用色 + 预览 + 确定/取消。
"""
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSpinBox, QWidget,
)
from ui_frameless_dialog import ChineseLineEdit, FramelessDialog
import config

_SQUARE_W, _SQUARE_H = 262, 166
_HUE_W = 18
# 常用色（与界面常用色同源；调用方可用 `presets=` 覆盖）
_PRESETS = ("#ffffff", "#000000", "#07c556", "#4fc3f7", "#ff5252",
            "#ffb300", "#ab47bc", "#26a69a", "#78909c", "#ff80ab")


class _SVSquare(QWidget):
    """饱和度 / 明度方块：横轴 = 饱和度，纵轴 = 明度（上亮下暗）。"""

    picked = Signal(int, int)            # (饱和度 0-255, 明度 0-255)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(_SQUARE_W, _SQUARE_H)
        self.setCursor(Qt.CrossCursor)
        self._h, self._s, self._v = 0, 255, 255

    def set_hsv(self, h, s, v):
        self._h, self._s, self._v = int(h), int(s), int(v)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        r = self.rect().adjusted(0, 0, -1, -1)
        g1 = QLinearGradient(r.left(), 0, r.right(), 0)
        g1.setColorAt(0.0, QColor.fromHsv(self._h, 0, 255))
        g1.setColorAt(1.0, QColor.fromHsv(self._h, 255, 255))
        p.fillRect(r, g1)
        g2 = QLinearGradient(0, r.top(), 0, r.bottom())
        g2.setColorAt(0.0, QColor(0, 0, 0, 0))
        g2.setColorAt(1.0, QColor(0, 0, 0, 255))
        p.fillRect(r, g2)
        p.setPen(QPen(QColor(150, 150, 150), 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        x = int(self._s / 255.0 * (r.width() - 1))
        y = int((1 - self._v / 255.0) * (r.height() - 1))
        p.setPen(QPen(QColor(0, 0, 0), 3))
        p.drawEllipse(QPoint(x, y), 6, 6)
        p.setPen(QPen(QColor(255, 255, 255), 2))
        p.drawEllipse(QPoint(x, y), 6, 6)

    def _emit_from(self, pos):
        r = self.rect().adjusted(0, 0, -1, -1)
        fx = max(0.0, min(1.0, float(pos.x()) / max(1, r.width() - 1)))
        fy = max(0.0, min(1.0, float(pos.y()) / max(1, r.height() - 1)))
        self._s, self._v = int(fx * 255), int((1 - fy) * 255)
        self.update()
        self.picked.emit(self._s, self._v)

    def mousePressEvent(self, e):
        self._emit_from(e.position())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self._emit_from(e.position())


class _HueBar(QWidget):
    """色相条（竖）：0~359。"""

    picked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(_HUE_W, _SQUARE_H)
        self.setCursor(Qt.PointingHandCursor)
        self._h = 0

    def set_hsv(self, h, s, v):
        self._h = int(h) % 360
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        r = self.rect().adjusted(0, 0, -1, -1)
        g = QLinearGradient(0, r.top(), 0, r.bottom())
        for i in range(7):
            g.setColorAt(i / 6.0, QColor.fromHsv(min(359, i * 60), 255, 255))
        p.fillRect(r, g)
        p.setPen(QPen(QColor(150, 150, 150), 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        y = int(self._h / 359.0 * (r.height() - 1))
        p.setPen(QPen(QColor(0, 0, 0), 1))
        p.drawLine(r.left(), y, r.right(), y)
        p.setPen(QPen(QColor(255, 255, 255), 2))
        p.drawLine(r.left(), y - 1, r.right(), y - 1)

    def _emit_from(self, pos):
        r = self.rect().adjusted(0, 0, -1, -1)
        fy = max(0.0, min(1.0, float(pos.y()) / max(1, r.height() - 1)))
        self._h = int(fy * 359)
        self.update()
        self.picked.emit(self._h)

    def mousePressEvent(self, e):
        self._emit_from(e.position())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self._emit_from(e.position())


class FramelessColorDialog(FramelessDialog):
    """无边框取色对话框（中文）。`show_pin=False` —— 取色用完就关，不需要置顶按钮。"""

    def __init__(self, parent=None, color=None, title="选择颜色", presets=None):
        super().__init__(parent, title=title, min_width=420, show_pin=False)
        self._result = None
        self._updating = False
        self._color = QColor(color) if color is not None else QColor(255, 255, 255)
        if not self._color.isValid():
            self._color = QColor(255, 255, 255)
        self._presets = tuple(presets or _PRESETS)
        self._build_ui()
        self._finalize_frameless()
        self._sync_all()

    # ------------------------------------------------ 界面
    def _build_ui(self):
        main = self.content_layout
        main.setContentsMargins(20, 16, 20, 14)
        main.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.sq = _SVSquare()
        self.sq.picked.connect(self._on_sv)
        top.addWidget(self.sq)
        self.hue = _HueBar()
        self.hue.picked.connect(self._on_hue)
        top.addWidget(self.hue)
        top.addStretch(1)
        main.addLayout(top)

        mid = QHBoxLayout()
        mid.setSpacing(8)
        mid.addWidget(QLabel("颜色值"))
        self.ed_hex = ChineseLineEdit("")
        self.ed_hex.setFixedWidth(96)
        self.ed_hex.setMaxLength(7)
        self.ed_hex.setToolTip("十六进制，如 #07C556")
        self.ed_hex.editingFinished.connect(self._on_hex)
        mid.addWidget(self.ed_hex)
        self.sp = {}
        for key, label in (("r", "红"), ("g", "绿"), ("b", "蓝")):
            mid.addSpacing(4)
            mid.addWidget(QLabel(label))
            sp = QSpinBox()
            sp.setRange(0, 255)
            sp.setFixedWidth(60)
            sp.valueChanged.connect(self._on_rgb)
            self.sp[key] = sp
            mid.addWidget(sp)
        mid.addStretch(1)
        main.addLayout(mid)

        prow = QHBoxLayout()
        prow.setSpacing(6)
        prow.addWidget(QLabel("常用"))
        for c in self._presets:
            b = QPushButton()
            b.setFixedSize(22, 22)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(c)
            b.setStyleSheet(f"QPushButton {{ background:{c}; border:1px solid #8a8a8a;"
                            " border-radius:3px; }"
                            "QPushButton:hover { border:2px solid #4fc3f7; }")
            b.clicked.connect(lambda checked=False, cc=c: self._on_preset(cc))
            prow.addWidget(b)
        prow.addStretch(1)
        main.addLayout(prow)

        brow = QHBoxLayout()
        brow.setSpacing(8)
        brow.addWidget(QLabel("预览"))
        self.lbl_prev = QLabel()
        self.lbl_prev.setFixedSize(72, 26)
        brow.addWidget(self.lbl_prev)
        brow.addStretch(1)
        _dark = bool(self._is_dark())
        btn_ok = QPushButton("确定")
        btn_ok.setFixedHeight(32)
        btn_ok.setMinimumWidth(72)
        btn_ok.setCursor(Qt.PointingHandCursor)
        btn_ok.setStyleSheet(config.primary_button_qss(_dark)
                             + "QPushButton { font-size:12px; }")
        btn_ok.clicked.connect(self._on_ok)
        brow.addWidget(btn_ok)
        btn_cancel = QPushButton("取消")
        btn_cancel.setFixedHeight(32)
        btn_cancel.setMinimumWidth(72)
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.setStyleSheet(config.button_qss(_dark, pad="0 12px")
                                 + "QPushButton { font-size:12px; }")
        btn_cancel.clicked.connect(self.reject)
        brow.addWidget(btn_cancel)
        main.addLayout(brow)

    # ------------------------------------------------ 同步
    def _sync_all(self):
        """按 `self._color` 刷新所有控件（`_updating` 防信号回环）。"""
        self._updating = True
        try:
            h, s, v, _a = self._color.getHsv()
            if h < 0:
                h = 0                       # 白/灰/黑没有色相 → 用 0，避免 -1 把标记画飞
            self.hue.set_hsv(h, s, v)
            self.sq.set_hsv(h, s, v)
            self.ed_hex.setText(self._color.name().upper())
            self.sp["r"].setValue(self._color.red())
            self.sp["g"].setValue(self._color.green())
            self.sp["b"].setValue(self._color.blue())
            self.lbl_prev.setStyleSheet(
                f"background:{self._color.name()}; border:1px solid #8a8a8a;"
                " border-radius:3px;")
        finally:
            self._updating = False

    # ------------------------------------------------ 交互
    def _on_sv(self, s, v):
        h = self._color.hue()
        self._color = QColor.fromHsv(h if h >= 0 else 0, int(s), int(v))
        self._sync_all()

    def _on_hue(self, h):
        _h, s, v, _a = self._color.getHsv()
        if s <= 0:
            s = 255                          # 从白/灰里拖色相 → 给足饱和度，否则看着毫无变化
        self._color = QColor.fromHsv(int(h), int(s), int(v))
        self._sync_all()

    def _on_rgb(self, *_):
        if self._updating:
            return
        self._color = QColor(self.sp["r"].value(), self.sp["g"].value(),
                             self.sp["b"].value())
        self._sync_all()

    def _on_hex(self):
        if self._updating:
            return
        txt = (self.ed_hex.text() or "").strip()
        c = QColor(txt if txt.startswith("#") else "#" + txt)
        if c.isValid():
            self._color = c
        self._sync_all()                     # 非法输入也回填 —— 别把垃圾留在框里

    def _on_preset(self, css):
        c = QColor(css)
        if c.isValid():
            self._color = c
            self._sync_all()

    def _on_ok(self):
        self._result = QColor(self._color)
        self.accept()

    def color(self):
        return QColor(self._color)

    def exec(self):
        """模态执行；关闭（X）或取消 → `_result` 仍是 None。"""
        super().exec()
        return self._result

    @staticmethod
    def get_color(parent, initial=None, title="选择颜色", presets=None):
        """弹出取色框；确定返回 `QColor`，取消/关闭返回 **None**。"""
        dlg = FramelessColorDialog(parent, color=initial, title=title, presets=presets)
        dlg.exec()
        return dlg._result
