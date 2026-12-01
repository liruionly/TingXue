# -*- coding: utf-8 -*-
"""通用智能滑块：点击轨道跳转 + 悬浮/拖拽透明 tooltip。
所有进度条/音量滑块统一继承本类，避免各自实现不一致。
用法：set_tooltip_formatter(func) 设置悬浮文本，func(value) -> str。
tooltip 样式：透明背景、黑/白字（随亮暗模式），无方块底；位置：横条上方、竖条左侧。"""
from PySide6.QtWidgets import QSlider, QStyle, QStyleOptionSlider, QLabel, QApplication
from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QColor, QPalette


class SmartSlider(QSlider):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.setMouseTracking(True)
        self._fmt = None          # tooltip 格式化函数 func(value)->str
        self._tip = None          # 延迟创建的透明 tooltip label

    def set_tooltip_formatter(self, func):
        """设置悬浮/拖拽时的文本格式化函数"""
        self._fmt = func

    # ---- 透明 tooltip ----
    def _tip_color(self):
        """根据亮暗模式返回字体颜色：亮色模式黑字，暗色模式白字"""
        win = self.window()
        if hasattr(win, "dark_mode"):
            return QColor(0, 0, 0) if not win.dark_mode else QColor(255, 255, 255)
        if QApplication.palette().color(QPalette.Window).lightness() > 128:
            return QColor(0, 0, 0)
        return QColor(255, 255, 255)

    def _ensure_tip(self):
        if self._tip is None:
            self._tip = QLabel()
            self._tip.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
            self._tip.setAttribute(Qt.WA_TranslucentBackground)
            self._tip.setStyleSheet(
                "background:transparent; border:none; padding:1px 3px; font-weight:bold;")
            self._tip.hide()

    def _show_tip(self, text, local_x, local_y):
        """在指定位置显示透明 tooltip：横条上方、竖条左侧"""
        if not text:
            self._hide_tip()
            return
        self._ensure_tip()
        c = self._tip_color()
        self._tip.setStyleSheet(
            f"background:transparent; border:none; padding:0px 2px; font-weight:bold;"
            f"font-size:11px; color:{c.name()};")
        self._tip.setText(text)
        self._tip.adjustSize()
        tw, th = self._tip.width(), self._tip.height()
        if self.orientation() == Qt.Horizontal:
            # 横条：tooltip 在滑块上方（紧贴滑块顶部），水平居中于鼠标 x
            gx = local_x - tw // 2
            gy = -th
        else:
            # 竖条：tooltip 在滑块左侧（紧贴滑块左侧），垂直居中于鼠标 y
            gx = -tw
            gy = local_y - th // 2
        global_pos = self.mapToGlobal(QPoint(gx, gy))
        self._tip.move(global_pos)
        self._tip.show()
        self._tip.raise_()

    def _hide_tip(self):
        if self._tip is not None:
            self._tip.hide()

    def leaveEvent(self, event):
        self._hide_tip()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._hide_tip()
        super().hideEvent(event)

    # ---- 位置 → value 计算（兼容水平/垂直）----
    def _value_at(self, x, y):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        if self.orientation() == Qt.Horizontal:
            if x <= groove.left():
                return self.minimum()
            if x >= groove.right():
                return self.maximum()
            return self.minimum() + round(
                (self.maximum() - self.minimum()) * (x - groove.left()) / max(1, groove.width()))
        else:
            if y <= groove.top():
                return self.maximum()
            if y >= groove.bottom():
                return self.minimum()
            return self.minimum() + round(
                (self.maximum() - self.minimum()) * (1 - (y - groove.top()) / max(1, groove.height())))

    def _on_handle(self, x, y):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        return handle.contains(x, y)

    # ---- 点击轨道跳转（handle 走默认拖拽）----
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pt = event.position().toPoint()
            if not self._on_handle(pt.x(), pt.y()):
                # 点击轨道：直接跳转到点击位置。
                # QSlider 对滑轨按下只做 page-step 且不置 sliderDown（sliderPressed/sliderReleased
                # 都不会发射），导致依赖 sliderReleased 做 seek 的调用方收不到信号、进度被定时器拉回。
                # 这里显式 setSliderDown(True)（会发射 sliderPressed）并 setValue 到点击位置，
                # 释放时由 mouseReleaseEvent 恢复并发射 sliderReleased，与拖拽 handle 信号流一致。
                self.setSliderDown(True)
                self.setValue(self._value_at(pt.x(), pt.y()))
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.isSliderDown():
            self.setSliderDown(False)  # 发射 sliderReleased
        super().mouseReleaseEvent(event)

    # ---- 悬浮/拖拽透明 tooltip ----
    def mouseMoveEvent(self, event):
        if self._fmt:
            pt = event.position().toPoint()
            if event.buttons() & Qt.LeftButton:
                # 拖拽中：显示当前 value
                self._show_tip(self._fmt(self.value()), pt.x(), pt.y())
            else:
                # 悬浮：显示鼠标位置对应的 value
                val = self._value_at(pt.x(), pt.y())
                self._show_tip(self._fmt(val), pt.x(), pt.y())
        else:
            self._hide_tip()
        super().mouseMoveEvent(event)

    def wheelEvent(self, event):
        """§8.43：滚轮调整滑块值，每格8%（范围的8%），向上增大、向下减小"""
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        step = max(1, round((self.maximum() - self.minimum()) * 0.08))
        new_val = self.value() + (step if delta > 0 else -step)
        new_val = max(self.minimum(), min(self.maximum(), new_val))
        self.setValue(new_val)
        event.accept()
