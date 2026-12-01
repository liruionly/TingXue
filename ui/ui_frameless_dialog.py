import os
# -*- coding: utf-8 -*-
"""
无边框窗体自绘基类
✅ setWindowFlags(Qt.FramelessWindowHint) 去掉系统标题栏/边框
✅ 自绘标题栏空白区域拖拽移动窗口
✅ 8px 边缘 + 四角拖拽缩放（命中测试，支持子控件覆盖边缘）
✅ 双击标题栏空白区域 最大化 / 还原
✅ 最大化 / 全屏状态自动禁用拖拽与缩放
✅ FramelessMixin：拖拽/缩放逻辑抽为混入，QWidget（FramelessWindow）与
   QMainWindow（FramelessMainWindow）均可复用
供主窗口、预览窗口、设置对话框、日志窗口等窗体继承复用
"""
from PySide6.QtCore import Qt, QEvent, QRect, QRectF, QPoint, QEventLoop, QSize
from PySide6.QtWidgets import (
    QWidget, QMainWindow, QVBoxLayout, QHBoxLayout, QFrame, QLabel,
    QLineEdit, QPushButton, QApplication, QGraphicsDropShadowEffect
)
from PySide6.QtGui import QColor, QPainter, QPen, QGuiApplication
import config
from utils import window_control_icon

_DIALOG_QSS_CACHE = {}

def _build_dialog_qss(dark):
    # §8.265（用户第 5 条）：勾了「封面取色」→ 对话框也按封面主色染色。
    # 缓存键必须带上染色色值（否则换一首歌对话框仍是上一首的颜色）。
    try:
        from core import theme as _theme
        _tint_hex = str(_theme.runtime_theme().get("tint") or "")
    except Exception:  # noqa: BLE001
        _tint_hex, _theme = "", None
    _cache_key = (bool(dark), _tint_hex)
    cached = _DIALOG_QSS_CACHE.get(_cache_key)
    if cached is not None:
        return cached
    if dark:
        C = dict(bg="#2b2b2b", content="#2b2b2b", border="#3c3c3c", group_border="#555555",
                 fg="#e0e0e0", fg_disabled="#888888", input_bg="#3c3f41",
                 input_disabled="#555555",
                 btn="#0d47a1", btn_hover="#1565c0", btn_disabled="#555555",
                 tab_sel="#3A4A5E",
                 title="#e0e0e0", close_hover="rgba(255,60,60,0.55)")
    else:
        C = dict(bg="#f0f0f0", content="#fafafa", border="#dcdcdc", group_border="#cccccc",
                 fg="#333333", fg_disabled="#9e9e9e", input_bg="#ffffff",
                 input_disabled="#e0e0e0",
                 btn="#2196F3", btn_hover="#1976D2", btn_disabled="#9e9e9e",
                 tab_sel="#DCEFFA",
                 title="#333333", close_hover="rgba(255,60,60,0.55)")
    if _tint_hex:
        _t = QColor(_tint_hex)
        _w = {"bg": 0.10, "content": 0.13, "border": 0.30, "group_border": 0.26,
              "input_bg": 0.15, "input_disabled": 0.12, "tab_sel": 0.30}
        if not dark:
            _w = {k: v * 0.75 for k, v in _w.items()}
        for _k, _weight in _w.items():
            _c = QColor(C[_k])
            C[_k] = QColor(
                int(round(_c.red() * (1 - _weight) + _t.red() * _weight)),
                int(round(_c.green() * (1 - _weight) + _t.green() * _weight)),
                int(round(_c.blue() * (1 - _weight) + _t.blue() * _weight))).name()
    # §2026-11-12：图标走 `config.icon_path()` —— 打包版是 icons.rcc 单文件资源
    _suffix = "_white" if dark else "_black"
    C["radio_unchecked"] = config.icon_path(f"radio_unchecked{_suffix}.png")
    C["radio_checked"] = config.icon_path(f"radio_checked{_suffix}.png")
    C["square"] = config.icon_path(f"square{_suffix}.png")
    C["check_square"] = config.icon_path(f"check_square{_suffix}.png")
    _dis_suffix = "_DARK" if dark else "_GLOBAL"
    C["square_dis"] = config.icon_path(f"square{_dis_suffix}.png")
    C["check_square_dis"] = config.icon_path(f"check_square{_dis_suffix}.png")
    # §2026-09-21（用户第 4 条）：按钮配色全项目只认 `config.button_palette` 一份，
    # 对话框这里不再自己写一套蓝色实心。`btn` 仍留给"选中/生效"（标签页、下拉选中项），
    # 新加的 `bt_*` 一组专供 QPushButton 的统一样式。
    _bp = config.button_palette(bool(dark))
    C.update(bt_fg=_bp["btn_fg"], bt_border=_bp["btn_border"],
             bt_hover=_bp["btn_hover"], bt_pressed=_bp["btn_pressed"],
             bt_off_fg=_bp["btn_off_fg"], bt_off_border=_bp["btn_off_border"])
    qss = """
/* ===== 容器类控件：必须放在最前面 =====
   §2026-09-21 起补上。以前这里没写这几条，于是 QGroupBox / 普通 QWidget / QScrollArea /
   QTabWidget / QTabBar / QScrollBar 全都落到**应用级浅色** QSS（`QWidget{background:#f0f0f0}`），
   而本表又把文字设成浅色（#e0e0e0）→ **浅底浅字**，或者反过来的深底深字。
   用户反馈的"设置窗口黑色模式未能实施完整"就是这个（截图里分组框内浅底 + 文字发灰）。
   放在最前是为了让后面更具体的规则（QPushButton / QLineEdit / QCheckBox…）能覆盖同名的
   属性 —— 同优先级时后写的规则生效。 */
QWidget { background-color: %(content)s; color: %(fg)s; }
QGroupBox { background: transparent; }
QScrollArea { background: transparent; border: none; }
QStackedWidget { background-color: %(content)s; }
QTabWidget::pane {
background-color: %(content)s;
border: 1px solid %(group_border)s;
border-radius: 4px;
top: -1px;
}
QTabBar { background-color: %(bg)s; }
QTabBar::tab {
background-color: transparent;
color: %(fg_disabled)s;
border: 1px solid transparent;
border-bottom: none;
border-top-left-radius: 4px;
border-top-right-radius: 4px;
padding: 4px 12px;
margin-right: 2px;
}
QTabBar::tab:selected { background-color: %(tab_sel)s; color: %(fg)s;
border-color: %(group_border)s; font-weight: bold; }
QScrollBar:vertical, QScrollBar:horizontal { background-color: %(content)s; border: none; margin: 0; }
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
background-color: %(group_border)s;
border-radius: 4px;
min-height: 24px;
min-width: 24px;
}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background-color: %(fg_disabled)s; }
QScrollBar::add-line, QScrollBar::sub-line { background: none; border: none; height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QToolButton {
background-color: %(input_bg)s;
color: %(fg)s;
border: 1px solid %(group_border)s;
border-radius: 4px;
}

#dlgContainer {
background-color: %(bg)s;
border: 1px solid %(border)s;
border-radius: 6px;
}
#dlgTitleBar {
background-color: %(bg)s;
border: none;
border-bottom: 1px solid %(border)s;
border-top-left-radius: 6px;
border-top-right-radius: 6px;
}
#dlgTitle {
color: %(title)s;
font-size: 13px;
font-weight: bold;
}
#dlgTitleClose {
background-color: transparent;
border: 1px solid %(bt_border)s;
border-radius: 4px;
color: %(fg)s;
font-size: 14px;
font-weight: bold;
}
#dlgTitleClose:hover {
background-color: %(close_hover)s;
color: white;
border-color: %(close_hover)s;
}
#dlgTitlePin {
background-color: transparent;
border: 1px solid %(bt_border)s;
border-radius: 4px;
color: %(fg)s;
font-size: 11px;
padding: 2px 8px;
}
#dlgTitlePin:hover {
background-color: %(input_bg)s;
}
#dlgTitlePin:checked {
background-color: %(btn)s;
color: white;
font-weight: bold;
}
#dlgContent {
background-color: %(content)s;
}
#libDrawer {
background-color: %(content)s;
border: 1px solid %(border)s;
border-radius: 6px;
}
#libDrawerTitle {
color: %(title)s;
font-size: 13px;
font-weight: bold;
}
#libDrawerClose {
background-color: transparent;
border: 1px solid %(bt_border)s;
border-radius: 4px;
color: %(fg)s;
font-size: 14px;
font-weight: bold;
}
#libDrawerClose:hover {
background-color: %(close_hover)s;
color: white;
border-color: %(close_hover)s;
}
#libDrawerTitleBar QToolButton {
background-color: transparent;
border: 1px solid %(bt_border)s;
border-radius: 4px;
color: %(fg)s;
font-size: 13px;
padding: 2px 10px;
}
#libDrawerTitleBar QToolButton:hover {
background-color: %(bt_hover)s;
}
#libDrawerTitleBar QToolButton:checked {
background-color: %(btn)s;
color: white;
font-weight: bold;
}
QGroupBox {
font-weight: bold;
border: 1px solid %(group_border)s;
border-radius: 4px;
margin-top: 8px;
padding-top: 12px;
color: %(fg)s;
}
QGroupBox::title {
subcontrol-origin: margin;
left: 10px;
padding: 0 5px;
color: %(fg)s;
}
QLabel { color: %(fg)s; background: transparent; }
QPushButton {
background-color: transparent;
color: %(bt_fg)s;
border: 1px solid %(bt_border)s;
border-radius: 4px;
padding: 6px 12px;
}
QPushButton:hover { background-color: %(bt_hover)s; }
QPushButton:pressed { background-color: %(bt_pressed)s; }
QPushButton:checked { background-color: %(btn)s; color: white;
border-color: %(btn)s; font-weight: bold; }
QPushButton:disabled { color: %(bt_off_fg)s; border-color: %(bt_off_border)s;
background-color: transparent; }
QLineEdit {
border: 1px solid %(group_border)s;
border-radius: 4px;
padding: 4px 6px;
background-color: %(input_bg)s;
color: %(fg)s;
}
QLineEdit:disabled { background-color: %(input_disabled)s; color: %(fg_disabled)s; }
QPlainTextEdit {
border: 1px solid %(group_border)s;
border-radius: 4px;
padding: 4px 6px;
background-color: %(input_bg)s;
color: %(fg)s;
}
QPlainTextEdit:disabled { background-color: %(input_disabled)s; color: %(fg_disabled)s; }
QComboBox {
border: 1px solid %(group_border)s;
border-radius: 4px;
padding: 4px 6px;
background-color: %(input_bg)s;
color: %(fg)s;
}
QComboBox:disabled { background-color: %(input_disabled)s; color: %(fg_disabled)s; }
QComboBox QAbstractItemView {
background-color: %(input_bg)s;
color: %(fg)s;
border: 1px solid %(group_border)s;
selection-background-color: %(btn)s;
selection-color: white;
}
QSpinBox, QDoubleSpinBox {
border: 1px solid %(group_border)s;
border-radius: 4px;
padding: 3px 6px;
background-color: %(input_bg)s;
color: %(fg)s;
}
QSpinBox:disabled, QDoubleSpinBox:disabled { background-color: %(input_disabled)s; color: %(fg_disabled)s; }
QSpinBox::up-button:disabled, QSpinBox::down-button:disabled,
QDoubleSpinBox::up-button:disabled, QDoubleSpinBox::down-button:disabled { background-color: transparent; }
QDateTimeEdit:disabled, QDateEdit:disabled, QTimeEdit:disabled { background-color: %(input_disabled)s; color: %(fg_disabled)s; }
QTextEdit:disabled { background-color: %(input_disabled)s; color: %(fg_disabled)s; }
QCheckBox, QRadioButton {
spacing: 6px;
padding: 3px;
color: %(fg)s;
}
QCheckBox:disabled, QRadioButton:disabled { color: %(fg_disabled)s; }
QCheckBox::indicator, QRadioButton::indicator { width: 16px; height: 16px; }
QCheckBox::indicator {
width: 16px;
height: 16px;
border: none;
background-color: transparent;
image: url(%(square)s);
}
QCheckBox::indicator:checked { image: url(%(check_square)s); }
QCheckBox::indicator:disabled { image: url(%(square_dis)s); }
QCheckBox::indicator:disabled:checked { image: url(%(check_square_dis)s); }
QRadioButton::indicator {
width: 16px;
height: 16px;
border: none;
background-color: transparent;
image: url(%(radio_unchecked)s);
}
QRadioButton::indicator:hover { image: url(%(radio_unchecked)s); }
QRadioButton::indicator:checked { image: url(%(radio_checked)s); }
QRadioButton::indicator:disabled { image: url(%(radio_unchecked)s); }
QListWidget {
border: 1px solid %(group_border)s;
border-radius: 4px;
background-color: %(input_bg)s;
color: %(fg)s;
padding: 4px;
}
QListWidget::item { padding: 4px; }
QListWidget::item:selected { background-color: %(btn)s; color: white; }
QSlider::groove:horizontal {
height: 6px;
background-color: %(group_border)s;
border-radius: 3px;
}
QSlider::handle:horizontal {
width: 14px;
height: 14px;
margin: -4px 0;
border-radius: 7px;
background-color: %(btn)s;
}
QDialogButtonBox QPushButton { min-width: 80px; }
#msgDefaultBtn { border: 2px solid %(btn_hover)s; }
#msgText { font-size: 12px; }
""" % C
    # §8.268：应用级 QSS 已不再装载（见 `main._apply_app_qss`），下拉箭头配方
    # 改在这里给所有对话框补上 —— 字体/主题等下拉框都在对话框里。
    qss += config.combo_arrow_qss(bool(dark))
    _DIALOG_QSS_CACHE[_cache_key] = qss
    return qss

# 边缘命中码
_HIT_NONE = 0
_HIT_LEFT = 1
_HIT_RIGHT = 2
_HIT_TOP = 3
_HIT_BOTTOM = 4
_HIT_TOPLEFT = 5
_HIT_TOPRIGHT = 6
_HIT_BOTLEFT = 7
_HIT_BOTRIGHT = 8

# 各边缘对应的缩放鼠标形状
_EDGE_CURSORS = {
    _HIT_LEFT: Qt.SizeHorCursor,
    _HIT_RIGHT: Qt.SizeHorCursor,
    _HIT_TOP: Qt.SizeVerCursor,
    _HIT_BOTTOM: Qt.SizeVerCursor,
    _HIT_TOPLEFT: Qt.SizeFDiagCursor,
    _HIT_BOTRIGHT: Qt.SizeFDiagCursor,
    _HIT_TOPRIGHT: Qt.SizeBDiagCursor,
    _HIT_BOTLEFT: Qt.SizeBDiagCursor,
}

_FR_NONE = 0      # 无操作
_FR_DRAG = 1      # 拖动窗口
_FR_RESIZE = 2    # 缩放窗口


class _ResizeRectOverlay(QWidget):
    """缩放预览矩形覆盖层：拖拽缩放时在屏幕（虚拟桌面）上绘制目标窗口矩形。

    纯矩形模式：无尺寸文字/参考线。
    - 填充 = 当前主题底色半透明（缩小目标时透明度提高=高亮醒目）
    - 边框 = 对比色；缩小时用高亮色加粗
    覆盖层不拦截鼠标（WA_TransparentForMouseEvents），拖拽中的鼠标事件
    由已隐式抓取鼠标的窗口继续接收，主窗口真实尺寸在拖拽中完全不动，
    释放后由宿主一次性 setGeometry（根治 mpv HWND 逐帧重配导致的缩放卡顿）。
    """

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.NoFocus)
        # 兜底基准：拿不到屏幕信息时用虚拟桌面。**正常路径下每次 `set_target` 都会把
        # 覆盖层对齐到"目标矩形所在那块屏"**（原因见 `_base_for`）。
        self._vg = QGuiApplication.primaryScreen().virtualGeometry()
        self._base = QRect(self._vg)
        self.setGeometry(self._base)
        self._local = QRect()      # 目标矩形（覆盖层本地坐标）
        self._shrink = False
        self._dark = False
        self._bg = None            # QColor 可选（主题底色）

    def _base_for(self, global_rect: QRect) -> QRect:
        """覆盖层该铺在哪块屏上 —— **必须是目标矩形所在的那一块**。

        踩过的坑（用户 §2026-09-23："拖拽以上两条线及角时，指示线比实际窗口要小很多"）。
        真实数据（本机）：主屏 1707x960 @150%、副屏 1920x1080 @100%，
        `primaryScreen().virtualGeometry()` = (0,0,4480,1080) —— 它把副屏的**物理**像素
        当逻辑像素拼了进来。覆盖层铺满这个矩形后**横跨了两种缩放比**，Qt 只能给它一个
        `devicePixelRatio = 1.0`；而主窗口在主屏上是 **1.5**。于是同一个逻辑矩形
        (653,190,970,660) 在两边落到屏幕上差了 1.5 倍 —— 画出来只有真窗口的 2/3，
        位置也偏，正是"指示线比实际窗口小很多"。

        把覆盖层严格压在**一块屏**的 `geometry()` 上，它的 dpr 就与那块屏一致，
        本地坐标便与窗口的逻辑坐标共用同一套单位（单屏 100% 时这与原来完全等价）。
        """
        try:
            scr = QGuiApplication.screenAt(global_rect.center()) \
                or QGuiApplication.primaryScreen()
            if scr is not None:
                return QRect(scr.geometry())
        except Exception:  # noqa: BLE001
            pass
        return QRect(self._vg)

    def set_target(self, global_rect: QRect, shrink: bool, dark: bool, bg):
        base = self._base_for(global_rect)
        if base != self._base:
            self._base = base
            self.setGeometry(base)
        self._local = QRect(global_rect).translated(-base.topLeft())
        self._shrink = shrink
        self._dark = dark
        self._bg = bg
        self.update()

    def paintEvent(self, event):
        if self._local.isNull() or not self._local.isValid():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self._bg is not None:
            fill = QColor(self._bg)
        else:
            fill = QColor("#ffffff" if self._dark else "#000000")
        # 缩小时高亮：填充透明度提高 + 高亮色加粗边框
        fill.setAlpha(80 if self._shrink else 36)
        if self._shrink:
            pen = QPen(QColor("#FFD54F"))
            pen.setWidth(2)
        else:
            pen = QPen(QColor("#ffffff" if self._dark else "#000000"))
            pen.setWidth(1)
        painter.setPen(pen)
        painter.setBrush(fill)
        painter.drawRect(QRectF(self._local))


class FramelessMixin:
    """无边框拖拽/缩放混入。使用时须在 __init__ 内调用 _init_frameless_state()，
    UI（含各控件）就绪后调用 setup_frameless()。"""

    def _init_frameless_state(self):
        self._frameless_resize_margin = 8
        self._frameless_drag_widgets = []
        self._fr_mode = _FR_NONE
        self._fr_edge = _HIT_NONE
        self._fr_global = QPoint()
        self._fr_drag_offset = QPoint()
        self._fr_start_geo = None
        self._fr_native_drag = False
        # 缩放矩形框预览：拖拽中主窗口真实尺寸不动，覆盖层显示目标矩形，
        # 释放鼠标后一次性 setGeometry（根治缩放卡顿）。仅矩形框模式，无开关。
        self._resize_rect_preview = True
        self._fr_overlay = None
        self._fr_pending_rect = None
        # 吸附：_snap_main_window 为目标主窗口（None 表示不启用吸附）
        self._snap_main_window = None
        self._snap_state = None
        self._snap_followers = []
        # 阴影留白：窗口内容四周的阴影空间，吸附贴齐以内容边缘为准
        self._shadow_margin = 10
        # 成组拖动（自驱）：由宿主注入控制器，见 set_group_drag
        self._group_drag = None
        self._group_draging = False
        # 拖动期降级开关的状态（见 set_drag_light）
        self._drag_light = False
        # 2026-11-10（用户）：主窗固定尺寸 —— True 时禁用边缘缩放与双击标题栏最大化
        self._frameless_fixed = False

    # ====================== 成组拖动（自驱） ======================
    def set_group_drag(self, controller):
        """注入"成组拖动"控制器（None = 关闭，退回系统原生拖动）。

        为什么需要它（实测结论，不是猜的）
        ----------------------------------
        主窗原本走 `startSystemMove()`：把移动交给系统的**模态拖动循环**。实测（真实鼠标注入）
        发现两件事：
          · 那条循环里 **WM_MOVING 一次都不来**（本机 Qt/Windows 组合），所以"在主窗移动前
            同帧搬兄弟窗"的原生钩子根本没机会执行；
          · 循环期间 Qt 的几何事件被**成段饿死**：主窗 `moveEvent` 统计到 44 次、
            `follow_main` 也被调了 44 次，但卫星窗在拖动过程中相对偏移最大偏了 274px，
            松手才"啪"地跳回原位 —— 这正是用户看到的"一顿一顿 / 没跟上"。
        结论：**追系统的模态循环这条路走不通**（追多快都只是追）。所以成组拖动改为
        "不让系统接管，自己在 MouseMove 里同一个 tick 内把整组搬齐"：
        三个窗口的 SetWindowPos 在同一个消息处理内连续发出，远早于合成器下一次合成，
        肉眼即"一个整体"。

        `controller` 需提供四个方法：
          `should_use()`            现在是否该用自驱成组拖动（例如有卫星窗在跟随）
          `on_start()`              拖动开始（拖动期降级）
          `on_move(new_frame_pos)`  **同一个 tick 内**把整组搬到新位置
          `on_end()`                拖动结束（精确对齐 + 还原降级）
        """
        self._group_drag = controller

    # ====================== 拖动期降级 ======================
    def set_drag_light(self, on):
        """拖动期间临时停用本窗的阴影模糊（成组拖动热路径用）。

        阴影是拖动时最贵的一项：模糊在 CPU 上算、`boundingRect` 被外扩、
        每帧整表面还要做一次 alpha 合成。三个窗口同时在动时代价是叠加的，
        所以拖动一开始就全组停用、松手立刻恢复。

        放在 `FramelessMixin` 而不是各窗口里：三个窗口不是同一个基类
        （`TiledWindow` / `OnlineMusicDialog` 各建各的阴影），只有这里才是公共层。

        **用 `setEnabled(False)` 而不是 `setGraphicsEffect(None)`**：
        Qt 的 `setGraphicsEffect()` 会 **delete 旧 effect**，传 None 会把我们自己
        持有的 `_shadow_effect` 引用变成野指针（恢复时直接崩）；`setEnabled` 保留对象、
        只跳过绘制。没有阴影效果的窗口（`_shadow_effect` 不存在）静默跳过。
        """
        on = bool(on)
        if on == getattr(self, "_drag_light", False):
            return                      # 幂等：拖动中途重入不反复触发重绘
        self._drag_light = on
        eff = getattr(self, "_shadow_effect", None)
        if eff is not None:
            eff.setEnabled(not on)

    # ====================== 供子类使用 ======================
    def setup_frameless(self, resize_margin: int = 8, drag_widgets=None):
        """开启无边框。drag_widgets：可拖动窗口的标题栏等控件列表。"""
        self._frameless_resize_margin = max(2, int(resize_margin))
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        if drag_widgets:
            if not isinstance(drag_widgets, (list, tuple)):
                drag_widgets = [drag_widgets]
            for w in drag_widgets:
                self._frameless_drag_widgets.append(w)
        # 子控件已就绪，此刻才注册事件过滤器，避免构建期间触发子类 eventFilter
        self.installEventFilter(self)
        self._install_resize_filters(self)

    def add_drag_widget(self, widget):
        """运行期追加可拖动区域"""
        if widget not in self._frameless_drag_widgets:
            self._frameless_drag_widgets.append(widget)

    def set_frameless_fixed(self, fixed=True):
        """固定窗口尺寸（2026-11-10 用户）。

        只关掉**用户**能改变尺寸的入口：四边/四角缩放、悬浮双向箭头、双击标题栏
        最大化/还原。程序内的 `resize()` / `setGeometry()` 不受影响 —— 三档界面
        （完整/紧凑/迷你）仍靠它切换尺寸。
        """
        self._frameless_fixed = bool(fixed)
        if self._frameless_fixed:
            self.unsetCursor()

    def toggle_maximize(self):
        """最大化 / 还原"""
        if getattr(self, "_frameless_fixed", False):
            return
        if self.windowState() & Qt.WindowFullScreen:
            return
        if self.windowState() & Qt.WindowMaximized:
            self.showNormal()
        else:
            self.showMaximized()

    def showEvent(self, event):
        """窗口重新显示时补刷最新主题（隐藏期间被跳过的 repolish 在此补上）

        **§8.206 性能：只有主题真的变过才补刷。** 从前这里无条件调 `_apply_theme()`——
        对它自己（一个对话框）无所谓，但抽屉里的"在线音乐"面板有 404 个子控件，它的
        `_apply_theme` 会 `setStyleSheet` 整棵子树（实测 ≈105ms）再重设 141 个图标
        （≈49ms）。于是每次"伸出在线音乐抽屉"，光 `show()` 就要 **160ms**。
        而主题没变时根本没有东西需要补刷（`set_dark_mode` 本来就会直接刷一遍，
        不管当时窗是不是可见的）。实测改后 `show()` 回到 5ms 量级。
        """
        super().showEvent(event)
        ap = getattr(self, "_apply_theme", None)
        if ap is None:
            return
        dark = getattr(self, "dark_mode", None)
        if dark is not None and dark == getattr(self, "_theme_shown_with", object()):
            return
        try:
            ap()
        except Exception:
            pass
        self._theme_shown_with = dark

    # ====================== 内部实现 ======================
    def _install_resize_filters(self, root):
        """在窗口及所有子控件上安装事件过滤器，保证边缘缩放即使被子控件覆盖也能命中"""
        root.setMouseTracking(True)
        if root is not self:  # 窗口自身已在 __init__ 注册，避免重复
            root.installEventFilter(self)
        if hasattr(root, "viewport"):
            vp = root.viewport()
            vp.setMouseTracking(True)
            vp.installEventFilter(self)
        for child in root.findChildren(QWidget):
            try:
                child.setMouseTracking(True)
            except Exception:
                pass
            child.installEventFilter(self)

    def reinstall_event_filters(self, root):
        """把事件过滤器重新挂到 `root` 及其**所有子控件**上（幂等）。

        为什么必须补这一步（实测踩到的坑）：
        **控件被 `setParent()` 搬过家之后，原先挂在它上面的 Qt 事件过滤器会失效。**
        面板在"主窗口 ↔ 抽屉"之间搬家（`PanelShell.pop_out/retract` 会 `setParent`），
        症状就是"弹出一次再收回之后，拖标题栏完全没反应"——`_handle_mouse` 调用数变 0。

        先 `removeEventFilter` 再 `installEventFilter` 保证幂等：
        同一个对象上重复挂同一个过滤器会让同一个事件被处理两次。
        """
        targets = [root] + list(root.findChildren(QWidget))
        try:
            if hasattr(root, "viewport"):
                targets.append(root.viewport())
        except Exception:  # noqa: BLE001
            pass
        for t in targets:
            try:
                t.setMouseTracking(True)
            except Exception:  # noqa: BLE001
                pass
            try:
                t.removeEventFilter(self)
                t.installEventFilter(self)
            except Exception:  # noqa: BLE001
                pass

    def _maximized(self):
        return bool(self.windowState() & (Qt.WindowMaximized | Qt.WindowFullScreen))

    @staticmethod
    def _screen_geometry_for(pt):
        """pt 所在那块屏幕的可用区（多屏下必须在**目标窗口那块**屏上算，否则会被夹回主屏）。

        放在 `FramelessMixin` 上是为了让**宿主 `PanelShell` 也能用** ——
        它继承 `FramelessWindow`（不是 `FramelessDialog`），却同样需要这个来算
        "窗口还能往右/往下长多大"（拖分隔条时用）。
        """
        try:
            scr = QGuiApplication.screenAt(pt) or QGuiApplication.primaryScreen()
            if scr is not None:
                return scr.availableGeometry()
        except Exception:  # noqa: BLE001
            pass
        return QApplication.primaryScreen().availableGeometry()

    def _hit_edge(self, pos: QPoint) -> int:
        # 固定尺寸：不识别任何缩放边缘（光标也就不会变成双向箭头）
        if getattr(self, "_frameless_fixed", False):
            return _HIT_NONE
        m = self._frameless_resize_margin
        rect = self.rect()
        x, y = pos.x(), pos.y()
        w, h = rect.width(), rect.height()
        if not (0 <= x < w and 0 <= y < h):
            return _HIT_NONE
        left = x < m
        right = x >= w - m
        top = y < m
        bottom = y >= h - m
        if top and left:
            return _HIT_TOPLEFT
        if top and right:
            return _HIT_TOPRIGHT
        if bottom and left:
            return _HIT_BOTLEFT
        if bottom and right:
            return _HIT_BOTRIGHT
        if left:
            return _HIT_LEFT
        if right:
            return _HIT_RIGHT
        if top:
            return _HIT_TOP
        if bottom:
            return _HIT_BOTTOM
        return _HIT_NONE

    def _set_edge_cursor(self, edge: int):
        if edge == _HIT_NONE:
            self.unsetCursor()
        else:
            self.setCursor(_EDGE_CURSORS[edge])

    def _apply_resize(self, edge: int, global_pos: QPoint):
        geo = self._fr_start_geo
        dx = global_pos.x() - self._fr_global.x()
        dy = global_pos.y() - self._fr_global.y()
        l, t = geo.left(), geo.top()
        r, b = geo.right(), geo.bottom()
        minw = self.minimumWidth()
        minh = self.minimumHeight()
        if edge in (_HIT_LEFT, _HIT_TOPLEFT, _HIT_BOTLEFT):
            nl = l + dx
            if r - nl < minw:
                nl = r - minw
            l = nl
        if edge in (_HIT_RIGHT, _HIT_TOPRIGHT, _HIT_BOTRIGHT):
            nr = r + dx
            if nr - l < minw:
                nr = l + minw
            r = nr
        if edge in (_HIT_TOP, _HIT_TOPLEFT, _HIT_TOPRIGHT):
            nt = t + dy
            if b - nt < minh:
                nt = b - minh
            t = nt
        if edge in (_HIT_BOTTOM, _HIT_BOTLEFT, _HIT_BOTRIGHT):
            nb = b + dy
            if nb - t < minh:
                nb = t + minh
            b = nb
        target = QRect(l, t, r - l + 1, b - t + 1)
        if self._resize_rect_preview:
            # 矩形框预览：拖拽中只更新覆盖层，不真实改窗口尺寸（释放后一次到位）
            self._fr_pending_rect = target
            self._show_resize_overlay(target)
        else:
            self._fr_pending_rect = None
            self.setGeometry(target)

    # ====================== 缩放矩形框预览 ======================
    def _resize_preview_bg(self):
        """当前主题底色（QColor 或 None）；子类可覆盖以贴合实际背景色"""
        return None

    def _resize_preview_dark(self) -> bool:
        """当前是否暗色模式（决定无底色时的默认填充/边框）；子类可覆盖"""
        try:
            return self.palette().window().color().lightness() < 128
        except Exception:
            return False

    def _show_resize_overlay(self, target: QRect):
        if self._fr_overlay is None:
            self._fr_overlay = _ResizeRectOverlay()
        # 每次拖拽都要重新 show()：覆盖层在上一轮结束被 hide()，仅 set_target 不会重新显示
        self._fr_overlay.raise_()
        self._fr_overlay.show()
        start = self._fr_start_geo
        shrink = (target.width() * target.height()) < (start.width() * start.height())
        self._fr_overlay.set_target(target, shrink, self._resize_preview_dark(), self._resize_preview_bg())

    def _finish_resize(self):
        """缩放结束（鼠标释放）：隐藏覆盖层并一次性应用目标矩形"""
        self._fr_mode = _FR_NONE
        if self._fr_overlay is not None:
            self._fr_overlay.hide()
        if self._fr_pending_rect is not None:
            rect = self._fr_pending_rect
            self._fr_pending_rect = None
            self.setGeometry(rect)

    def _handle_mouse(self, obj, event) -> bool:
        if self._maximized():
            # 最大化 / 全屏：不拖拽、不缩放（保持正常事件流）。
            etype = event.type()
            if self._fr_mode != _FR_NONE:
                self._fr_mode = _FR_NONE
            # 但**双击标题栏必须还能还原**：这里是"进去就出不来"的那个坑 ——
            # 原先无条件 `return False`，双击事件根本走不到下面的 `toggle_maximize()`，
            # 于是最大化之后无论怎么双击都回不去（用户反馈）。
            if (etype == QEvent.MouseButtonDblClick
                    and obj in self._frameless_drag_widgets
                    and event.button() == Qt.LeftButton):
                self.toggle_maximize()
                return True
            return False

        etype = event.type()
        gpos = event.globalPos()
        if gpos.isNull():
            return False
        pos_self = self.mapFromGlobal(gpos)

        if etype == QEvent.MouseButtonPress:
            if event.button() != Qt.LeftButton:
                return False
            edge = self._hit_edge(pos_self)
            if edge != _HIT_NONE:
                # 边缘按下 → 开始缩放（矩形框预览：拖拽中只画目标矩形）
                self._fr_mode = _FR_RESIZE
                self._fr_edge = edge
                self._fr_global = gpos
                self._fr_start_geo = QRect(self.geometry())
                self._fr_pending_rect = None
                if self._fr_overlay is not None:
                    self._fr_overlay.hide()
                self._set_edge_cursor(edge)
                return True
            if obj in self._frameless_drag_widgets:
                # 标题栏空白处按下 → 开始拖动
                self._fr_mode = _FR_DRAG
                self._fr_global = gpos
                self._fr_drag_offset = gpos - self.pos()
                self._fr_native_drag = False
                # §2026-09-20 成组拖动优先：有卫星窗在跟随时**不交给系统**。
                # 原因见 set_group_drag 的实测说明：系统模态循环里 WM_MOVING 不来、
                # Qt 的几何事件被成段饿死，兄弟窗追不上（实测偏移最大 274px）。
                if self._group_drag is not None and self._group_drag.should_use():
                    self._group_draging = True
                    self._group_drag.on_start()
                    return True
                # §2026-09-11 Tool 拖影对比开关：AV_MAIN_DRAG_SYSTEM=0 时主窗改走
                # Qt 逐帧 move()（与 Tool 窗同机制）——moveEvent 链路同步 Tool 窗，
                # 两窗同一事件循环迭代内到位 → 无'系统 move loop 原子搬移追不上'的拖影；
                # 代价：透明+阴影主窗逐帧 move() 可能卡（当初用 startSystemMove 的原因）。
                # 默认 1 = 现状 startSystemMove。
                if (self._snap_main_window is None
                        and os.environ.get('AV_MAIN_DRAG_SYSTEM', '1') != '0'):
                    # 锚点窗口（未吸附到任何主窗口，即主窗口本身）用系统原生移动：
                    # 主窗口透明+阴影，逐帧 move() 会反复 α 重绘/重算阴影导致拖拽卡顿；
                    # startSystemMove 由 OS 直接搬移窗口表面，moveEvent 仍会触发（跟随吸附子窗）。
                    wh = self.windowHandle()
                    if wh is not None:
                        try:
                            wh.startSystemMove()
                            self._fr_native_drag = True
                            self._fr_mode = _FR_NONE  # 原生移动接管后续事件
                        except Exception:
                            self._fr_native_drag = False
                return True
            return False

        if etype == QEvent.MouseButtonDblClick:
            if obj in self._frameless_drag_widgets and event.button() == Qt.LeftButton:
                if self._fr_mode != _FR_NONE:
                    self._fr_mode = _FR_NONE
                if not getattr(self, "_frameless_fixed", False):
                    self.toggle_maximize()
                return True
            return False

        if etype == QEvent.MouseMove:
            if self._fr_mode == _FR_DRAG:
                new_pos = gpos - self._fr_drag_offset
                # 控制器可以否决"移动本窗"：面板被从宿主里撕下来时，要移动的是**面板窗**
                # 而不是宿主本身（宿主原地不动），否则两者会互相打架。
                move_self = True
                if self._group_draging and self._group_drag is not None:
                    fn = getattr(self._group_drag, "should_move_self", None)
                    if callable(fn):
                        move_self = bool(fn())
                if move_self:
                    self.move(new_pos)
                if self._group_draging and self._group_drag is not None:
                    # **同一个 tick 内**把整组搬齐：紧跟在主窗 move() 之后，
                    # 三个窗口的位置提交远早于合成器下一次合成 → 肉眼"一个整体"。
                    self._group_drag.on_move(new_pos)
                self._snap_check()
                return True
            if self._fr_mode == _FR_RESIZE:
                self._apply_resize(self._fr_edge, gpos)
                return True
            # 悬浮时只更新缩放光标，事件继续交给子控件
            self._set_edge_cursor(self._hit_edge(pos_self))
            return False

        if etype == QEvent.MouseButtonRelease:
            if self._fr_mode == _FR_RESIZE:
                # 缩放结束：应用矩形框预览的目标尺寸
                self._finish_resize()
                return True
            if self._group_draging:
                # 成组拖动结束：精确对齐（拼合关系）+ 还原拖动期降级
                self._group_draging = False
                self._fr_mode = _FR_NONE
                if self._group_drag is not None:
                    self._group_drag.on_end()
                return True
            if self._fr_mode != _FR_NONE:
                self._fr_mode = _FR_NONE
                return True
            return False

        return False

    # ====================== 吸附 ======================
    def set_snap_main_window(self, main_window):
        """设置吸附目标主窗口（None 表示不启用吸附）"""
        self._snap_main_window = main_window

    def _snap_check(self):
        """拖动中实时吸附检测：四边贴齐 + 上边对齐高度
        以内容边缘（窗口边缘向内偏移阴影留白）为贴齐基准。
        语义：x_edge/y_edge 表示"本窗口内容某条边贴主窗口某条边"
          left        本窗口内容左边 贴 主窗口左边
          right       本窗口内容右边 贴 主窗口右边
          left_of_main 本窗口内容右边 贴 主窗口左边（本窗口在主窗口左侧）
          right_of_main 本窗口内容左边 贴 主窗口右边（本窗口在主窗口右侧）
          top         本窗口内容上边 贴 主窗口上边
          bottom      本窗口内容下边 贴 主窗口下边
          above_main  本窗口内容下边 贴 主窗口上边（本窗口在主窗口上方）
          below_main  本窗口内容上边 贴 主窗口下边（本窗口在主窗口下方）
        """
        mw = self._snap_main_window
        if mw is None or not mw.isVisible():
            return
        threshold = 20
        m = self._shadow_margin
        main_geo = mw.geometry()
        g = self.geometry()
        x, y, w, h = g.x(), g.y(), g.width(), g.height()
        cx0, cy0 = x + m, y + m
        cx1, cy1 = x + w - m, y + h - m

        x_edge = None
        if abs(cx0 - main_geo.left()) < threshold:
            x = main_geo.left() - m
            x_edge = "left"
        elif abs(cx1 - (main_geo.right() + 1)) < threshold:
            x = main_geo.right() - w + 1 + m
            x_edge = "right"
        elif abs(cx1 - main_geo.left()) < threshold:
            x = main_geo.left() - w + m
            x_edge = "left_of_main"
        elif abs(cx0 - (main_geo.right() + 1)) < threshold:
            x = main_geo.right() + 1 - m
            x_edge = "right_of_main"

        y_edge = None
        if abs(cy0 - main_geo.top()) < threshold:
            y = main_geo.top() - m
            y_edge = "top"
        elif abs(cy1 - (main_geo.bottom() + 1)) < threshold:
            y = main_geo.bottom() - h + 1 + m
            y_edge = "bottom"
        elif abs(cy1 - main_geo.top()) < threshold:
            y = main_geo.top() - h + m
            y_edge = "above_main"
        elif abs(cy0 - (main_geo.bottom() + 1)) < threshold:
            y = main_geo.bottom() + 1 - m
            y_edge = "below_main"

        # 双轴同时贴齐才算吸附：任一轴拖离即完全分离，避免单轴半吸附导致单向跟随
        snapped = x_edge is not None and y_edge is not None

        if snapped:
            self.setGeometry(x, y, w, h)
            self._snap_state = {"x_edge": x_edge, "y_edge": y_edge}
            self._register_snap()
        else:
            # 拖拽分离：完全解除吸附，子窗口自由移动（不跟随主窗口）
            if self._snap_state is not None:
                self._snap_state = None
                self._unregister_snap()

    def _update_snap_position(self, main_geo):
        """主窗口移动/缩放后，按吸附状态重新计算本窗口位置（内容贴齐）"""
        if self._snap_state is None:
            return
        m = self._shadow_margin
        x, y, w, h = self.x(), self.y(), self.width(), self.height()
        x_edge = self._snap_state.get("x_edge")
        y_edge = self._snap_state.get("y_edge")
        if x_edge == "left":
            x = main_geo.left() - m
        elif x_edge == "right":
            x = main_geo.right() - w + 1 + m
        elif x_edge == "left_of_main":
            x = main_geo.left() - w + m
        elif x_edge == "right_of_main":
            x = main_geo.right() + 1 - m
        if y_edge == "top":
            y = main_geo.top() - m
        elif y_edge == "bottom":
            y = main_geo.bottom() - h + 1 + m
        elif y_edge == "above_main":
            y = main_geo.top() - h + m
        elif y_edge == "below_main":
            y = main_geo.bottom() + 1 - m
        self.setGeometry(x, y, w, h)
        self.raise_()

    def _register_snap(self):
        mw = self._snap_main_window
        if mw is not None and hasattr(mw, "_snap_followers"):
            if self not in mw._snap_followers:
                mw._snap_followers.append(self)

    def _unregister_snap(self):
        mw = self._snap_main_window
        if mw is not None and hasattr(mw, "_snap_followers"):
            if self in mw._snap_followers:
                mw._snap_followers.remove(self)


class FramelessWindow(FramelessMixin, QWidget):
    """通用无边框弹窗（QWidget）基类，供预览、日志、设置对话框复用"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_frameless_state()
        # 注意：不在此处注册事件过滤器，需等子类 UI（含各控件）就绪后由 setup_frameless 调用

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                     QEvent.MouseButtonDblClick, QEvent.MouseMove):
            if self._handle_mouse(obj, event):
                return True
        return super().eventFilter(obj, event)


class FramelessDialog(FramelessWindow):
    """无边框模态对话框基类

    在 FramelessWindow 基础上提供 QDialog 兼容接口（exec/accept/reject/done/result），
    并内置：
    - 自绘标题栏（拖拽移动 + 关闭按钮 + 双击最大化）
    - 阴影留白 + 圆角容器（外层 10px 阴影空间）
    - 深浅色主题自适应（跟随主窗口 theme_changed 信号）
    子类在 __init__ 末尾调用 _finalize_frameless() 完成事件过滤器注册与主题应用。

    自实现对话框非 QDialog，exec() 返回 _dialog_result（accept→done(1)、reject→done(0)），
    此处补齐 QDialog.DialogCode 同名类常量，方便调用处 `dlg.exec() == XxxDialog.Accepted` 解析。
    """
    Accepted = 1
    Rejected = 0

    def __init__(self, parent=None, title="", min_width=0, min_height=0, geometry_key="",
                 default_size=None, show_pin=True, opaque_shell=False):
        """`show_pin=False`：标题栏不显示「置顶」按钮（用户 §2026-09-21：
        "顺手把设置窗口的置顶按钮删除掉" —— 设置窗是模态的、用完就关，置顶没有意义）。

        `opaque_shell=True`（§8.207 音乐剪辑搬入）：不透明直角外壳 —— 去掉 10px 阴影留白、
        `QGraphicsDropShadowEffect` 和 `WA_TranslucentBackground`。波形图播放/拖拽时**高频重绘**，
        分层透明窗 + 阴影特效会在合成路径上反复整窗重合成，表现为"鼠标一直慢半拍"
        （独立剪辑版实测就是这么修的，原注释在 `F:\\CBZPY\\music_editor_app\\ui\\ui_frameless_dialog.py`）。
        """
        super().__init__(parent)
        # 作为顶层窗口（Qt 子窗口），层级随主窗口管理
        self.setWindowFlag(Qt.Window, True)
        self._show_pin = bool(show_pin)      # 供 `_build_dialog_shell` 用
        self._shell_opaque = bool(opaque_shell)
        # 模态对话框每次重建，关闭即销毁，避免关闭后仍以主窗口的 Qt 子控件形式常驻后台占用资源
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._dialog_result = 0
        self._dialog_loop = None
        self._dialog_clicked_button = None
        self._geometry_key = geometry_key
        # §2026-09-19 `default_size=(w,h)`：内容 sizeHint 往往偏小（几个选项卡加起来也才 400 多），
        # 再被 min_height 一夹，窗口就开得很矮。传了就保证**开窗不小于该尺寸**（仅影响显式传入者；
        # 已保存的用户几何尺寸仍优先，只是不会小于默认值 —— 免得"调大了下次又变矮"）。
        self._default_size = tuple(default_size) if default_size else None
        # 用户是否**手动**挪过这个对话框（见 `_save_geometry`/`moveEvent`）。
        # 只有挪过才记住位置，否则每次都在"主窗口中央"弹出。
        self._dlg_user_moved = False
        # 最近一次"程序自动摆"的位置：`moveEvent` 靠它区分"自动居中"与"用户拖的"
        self._dlg_auto_pos = None
        if min_width:
            self.setMinimumWidth(min_width)
        if min_height:
            self.setMinimumHeight(min_height)
        self._build_dialog_shell(title)

    # ====================== 对话框外壳 ======================
    def _build_dialog_shell(self, title):
        outer = QVBoxLayout(self)
        if self._shell_opaque:
            outer.setContentsMargins(0, 0, 0, 0)   # 不透明外壳：不留阴影空间
        else:
            outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(0)
        container = QFrame()
        container.setObjectName("dlgContainer")
        self._dlg_container = container
        cl = QVBoxLayout(container)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        title_bar = QWidget()
        title_bar.setFixedHeight(34)
        title_bar.setObjectName("dlgTitleBar")
        self.title_bar = title_bar
        tb = QHBoxLayout(title_bar)
        tb.setContentsMargins(8, 5, 8, 5)
        tb.setSpacing(6)
        self.lbl_dialog_title = QLabel(title)
        self.lbl_dialog_title.setObjectName("dlgTitle")
        tb.addWidget(self.lbl_dialog_title)
        tb.addStretch()
        self._dlg_pin_btn = QPushButton("置顶")
        self._dlg_pin_btn.setFixedHeight(24)
        self._dlg_pin_btn.setMinimumWidth(44)
        self._dlg_pin_btn.setCursor(Qt.PointingHandCursor)
        self._dlg_pin_btn.setObjectName("dlgTitlePin")
        self._dlg_pin_btn.setCheckable(True)
        self._dlg_pin_btn.setToolTip("窗口置顶")
        self._dlg_pin_btn.clicked.connect(self._toggle_pin)
        if self._show_pin:
            tb.addWidget(self._dlg_pin_btn)
        else:
            # 不显示，但对象仍然存在 —— `_apply_theme` 等地方会引用它，留个引用避免到处判空
            self._dlg_pin_btn.hide()
        self._dlg_close_btn = QPushButton()
        self._dlg_close_btn.setFixedHeight(24)
        self._dlg_close_btn.setMinimumWidth(30)
        self._dlg_close_btn.setIconSize(QSize(14, 14))
        self._dlg_close_btn.setIcon(window_control_icon("x", self._is_dark()))
        self._dlg_close_btn.setCursor(Qt.PointingHandCursor)
        self._dlg_close_btn.setObjectName("dlgTitleClose")
        self._dlg_close_btn.setToolTip("关闭")
        self._dlg_close_btn.clicked.connect(self.reject)
        tb.addWidget(self._dlg_close_btn)
        cl.addWidget(title_bar)

        content = QWidget()
        content.setObjectName("dlgContent")
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(12, 10, 12, 12)
        self.content_layout.setSpacing(8)
        cl.addWidget(content, stretch=1)
        outer.addWidget(container)

        if self._shell_opaque:
            # 不透明外壳：无阴影、无透明背景（见 `__init__` 的说明）
            self._shadow_effect = None
        else:
            self._shadow_effect = QGraphicsDropShadowEffect(container)
            self._shadow_effect.setBlurRadius(24)
            self._shadow_effect.setOffset(0, 2)
            self._shadow_effect.setColor(QColor(0, 0, 0, 140))
            container.setGraphicsEffect(self._shadow_effect)
            self.setAttribute(Qt.WA_TranslucentBackground, True)

    def _finalize_frameless(self):
        """子类 UI 构建完成后调用：注册事件过滤器 + 应用主题 + 连接主题信号"""
        self.setup_frameless(drag_widgets=[self.title_bar])
        self._apply_theme()
        # 沿父链向上查找 theme_changed 信号（中间层对话框可能未定义该信号）
        p = self.parent()
        while p is not None:
            if hasattr(p, "theme_changed"):
                try:
                    p.theme_changed.connect(self._apply_theme)
                except Exception:
                    pass
                break
            p = p.parent()

    def set_dialog_title(self, title):
        self.lbl_dialog_title.setText(title)
        self.setWindowTitle(title)

    def setWindowTitle(self, title):
        super().setWindowTitle(title)
        if hasattr(self, "lbl_dialog_title"):
            self.lbl_dialog_title.setText(title)

    # ====================== 主题 ======================
    def _is_dark(self) -> bool:
        """本窗该用深色还是浅色。

        查找顺序（§2026-09-21 修正）：
          1. **自己身上的 `dark_mode`** —— `SettingsDialog` 等会在构造时把主题显式传进来
             并存在自己身上；以前这里**只查父链**，于是"显式传了 dark_mode=True 却不生效"：
             父链上找不到（或父级主题相反）时会拿到**浅色** QSS，而应用级调色板是深色 →
             浅色文字配浅色底、或深字配深底，正是用户看到的"设置窗口黑色模式未能实施完整"。
          2. 沿父链向上找 `dark_mode`（子对话框的父级可能定义了这个属性）；
          3. 退回**配置文件里记着的主题**。

        第 3 条原来写的是 `getattr(config, "dark_mode", False)` —— 但 `config` 模块里
        **根本没有 `dark_mode` 这个属性**（主题只存在配置文件的 `dark_mode` 键里），
        于是这个兜底恒为 `False`：`parent=None` 的消息框在黑夜模式下会拿到浅色按钮
        （深底上配浅字色的按钮，等于看不清）。§2026-09-21 顺手改成真去读配置。
        """
        if hasattr(self, "dark_mode"):
            return bool(self.dark_mode)
        p = self.parent()
        while p is not None:
            if hasattr(p, "dark_mode"):
                return bool(p.dark_mode)
            p = p.parent()
        try:
            return bool((config.av_load_config() or {}).get(
                "dark_mode", config.DARK_MODE_DEFAULT))
        except Exception:  # noqa: BLE001
            return config.DARK_MODE_DEFAULT

    def _apply_theme(self, *args):
        dark = self._is_dark()
        if getattr(self, "_dlg_last_theme", None) == dark:
            return
        self._dlg_last_theme = dark
        if not self.isVisible():
            self._dlg_last_theme = None  # 隐藏期间跳过 repolish，SHOW 时补刷
            return
        self.setStyleSheet(_build_dialog_qss(dark))
        self._dlg_close_btn.setIcon(window_control_icon("x", dark))

    def _dialog_qss(self, dark):
        return _build_dialog_qss(dark)

    # ====================== 置顶切换 ======================
    def _toggle_pin(self, checked):
        """标题栏「置顶」按钮：切换窗口置顶并持久化"""
        self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(checked))
        self.show()  # 重新应用窗口标志
        self._dlg_pin_btn.setToolTip("取消置顶" if checked else "窗口置顶")
        if self._geometry_key:
            cfg = config.av_load_config()
            cfg[f"window_{self._geometry_key}_pin"] = bool(checked)
            config.av_save_config(cfg)

    # ====================== 几何持久化 ======================
    def _save_geometry(self):
        """落盘尺寸；**位置只在用户手动挪过时才记住**。

        为什么位置要加这个条件（用户 §2026-09-20："所有弹出的子窗口，如设置、各个确认项等，
        需在主窗口位置弹出，而不是左上角"）：以前不管三七二十一把当前位置存下来，而"当前
        位置"是上一版**算错的居中结果**（见 `_anchor_rect` 的说明：它把子控件的局部坐标当
        屏幕坐标用，结果贴到屏幕左上角）。于是错误位置被固化，改了居中逻辑也回不来。
        现在：没手动挪过就不存位置、每次重新居中；挪过才记住。
        """
        if not self._geometry_key:
            return
        cfg = config.av_load_config()
        if self._dlg_user_moved:
            cfg[f"window_{self._geometry_key}_x"] = self.x()
            cfg[f"window_{self._geometry_key}_y"] = self.y()
            cfg[f"window_{self._geometry_key}_moved"] = True
        else:
            cfg.pop(f"window_{self._geometry_key}_moved", None)
        cfg[f"window_{self._geometry_key}_w"] = self.width()
        cfg[f"window_{self._geometry_key}_h"] = self.height()
        config.av_save_config(cfg)

    def _restore_geometry(self):
        """恢复尺寸与（仅当用户手动挪过的）位置；返回值 = 位置是否已确定。

        返回 False 表示"位置还没定" → 调用方应当把它居中到主窗口上。
        """
        if not self._geometry_key:
            return False
        cfg = config.av_load_config()
        x = cfg.get(f"window_{self._geometry_key}_x")
        y = cfg.get(f"window_{self._geometry_key}_y")
        w = cfg.get(f"window_{self._geometry_key}_w")
        h = cfg.get(f"window_{self._geometry_key}_h")
        moved = bool(cfg.get(f"window_{self._geometry_key}_moved"))
        if all(v is not None for v in (w, h)):
            if self._default_size:
                w = max(w, self._default_size[0])     # §default_size：不小于默认尺寸
                h = max(h, self._default_size[1])
            self.resize(w, h)
        if moved and all(v is not None for v in (x, y)):
            avail = self._screen_geometry_for(QPoint(int(x), int(y)))
            x = max(avail.left(), min(int(x), avail.right() - self.width()))
            y = max(avail.top(), min(int(y), avail.bottom() - self.height()))
            self._dlg_auto_pos = None                 # 这是用户的位置，不是我们摆的
            self.setGeometry(x, y, self.width(), self.height())
            restored = True
        else:
            restored = False
        if cfg.get(f"window_{self._geometry_key}_pin"):
            self._dlg_pin_btn.setChecked(True)
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
            self._dlg_pin_btn.setToolTip("取消置顶")
        return restored

    # ====================== 弹出位置 ======================
    def _anchor_rect(self):
        """对话框该以哪个矩形为基准居中：**主窗口**（可能不是父控件本身）。

        为什么不能用 `self.parent().geometry()`（这是原来的实现，也就是那个 bug）：
        设置对话框的父级是**播放器面板**，它是宿主窗口里的子控件 —— `geometry()` 返回的是
        "父控件坐标系里的位置"，本机上就是 (11, 11, 378, 328) 这种小数字，当成屏幕坐标去
        居中，算出来的位置必然在屏幕左上角，再被 clamp 一下正好贴到 (0,0)——用户看到的就是
        "弹出的窗口跑到左上角去了"。

        正确做法：拿到父控件所属的**顶层窗口**，并且优先用它的"主窗口本体"（壳模式下抽屉
        伸出时窗口矩形比主窗体大，拿窗口矩形居中会让对话框偏向抽屉那一侧）。
        """
        p = self.parent()
        if p is None:
            return None
        try:
            win = p.window() if hasattr(p, "window") else None
        except Exception:  # noqa: BLE001
            win = None
        if win is None:
            return p.frameGeometry() if hasattr(p, "frameGeometry") else None
        # 壳模式（PanelShell）：它单独记着主窗口本体的位置与尺寸
        body_pos = getattr(win, "_body_pos", None)
        body_size = getattr(win, "_body_size", None)
        if callable(body_pos) and body_size:
            try:
                tl = body_pos()
                return QRect(int(tl.x()), int(tl.y()),
                             max(1, int(body_size[0])), max(1, int(body_size[1])))
            except Exception:  # noqa: BLE001
                pass
        try:
            return win.frameGeometry()
        except Exception:  # noqa: BLE001
            return None

    def moveEvent(self, event):
        """区分"程序自动居中"与"用户手动挪动"（只有后者才值得记住）"""
        super().moveEvent(event)
        try:
            auto = self._dlg_auto_pos
            if auto is not None and (self.pos() - auto).manhattanLength() <= 4:
                return                      # 正是我们刚摆的位置
            if self.isVisible():
                self._dlg_user_moved = True
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, event):
        self._save_geometry()
        if self._dialog_loop is not None:
            self._dialog_loop.quit()
            self._dialog_loop = None
        super().closeEvent(event)

    # ====================== QDialog 兼容接口 ======================
    def exec(self):
        self._dialog_result = 0
        self._dialog_clicked_button = None
        self._dlg_user_moved = False
        self.adjustSize()
        if self._default_size:
            # adjustSize 会按内容收缩（设置页内容 sizeHint 只有 400 多）→ 这里托底到默认尺寸
            self.resize(max(self.width(), self._default_size[0]),
                        max(self.height(), self._default_size[1]))
        # 顺序很重要：先按记录定**尺寸**（并恢复用户手动挪过的位置），再决定**位置**。
        # 原来是先居中、后 `_restore_geometry()`，于是"记下来的位置"直接盖掉了居中结果；
        # 而同一次 restore 会同时改尺寸 → 居中的基准尺寸又不对。
        positioned = self._restore_geometry()
        anchor = self._anchor_rect()
        avail = self._screen_geometry_for(
            anchor.center() if anchor is not None else self.pos())
        w = min(self.width(), avail.width() - 40)
        h = min(self.height(), avail.height() - 40)
        self.resize(w, h)
        if not positioned:
            # 没手动挪过（或还没有记录）→ 一律在主窗口中央弹出（用户要求：
            # "所有弹出的子窗口，如设置、各个确认项等，需在主窗口位置弹出，而不是左上角"）
            self._center_over_parent()
        # WindowModal：只阻塞父窗口及其兄弟，允许对话框的子窗口（资源库抽屉、图片预览）正常交互
        self.setWindowModality(Qt.WindowModal)
        self.show()
        self.raise_()
        self.activateWindow()
        # §8.48诊断：进入/退出嵌套事件循环打日志；若对话框挂起（进入后无退出），
        # AV_Log.txt 最后一行即定位到卡死的对话框
        try:
            from utils import write_log
            write_log(f"[对话框] 进入 {self.__class__.__name__}")
        except Exception:
            pass
        loop = QEventLoop(self)
        self._dialog_loop = loop
        loop.exec()
        self._dialog_loop = None
        try:
            from utils import write_log
            write_log(f"[对话框] 退出 {self.__class__.__name__}")
        except Exception:
            pass
        return self._dialog_result

    def done(self, result):
        self._dialog_result = result
        if self._dialog_loop is not None:
            self._dialog_loop.quit()
        self.close()

    def accept(self):
        self.done(1)

    def reject(self):
        self.done(0)

    def result(self):
        return self._dialog_result

    def setResult(self, result):
        self._dialog_result = result

    def _center_over_parent(self):
        """把对话框居中到**主窗口**上（不是父控件的局部坐标，见 `_anchor_rect`）。

        多屏：夹取范围用主窗口所在那块屏的可用区，否则主窗口在副屏时会被夹回主屏。
        """
        anchor = self._anchor_rect()
        if anchor is not None and anchor.width() > 0 and anchor.height() > 0:
            x = anchor.center().x() - self.width() // 2
            y = anchor.center().y() - self.height() // 2
        else:
            avail0 = self._screen_geometry_for(self.pos())
            x = avail0.center().x() - self.width() // 2
            y = avail0.center().y() - self.height() // 2
        avail = self._screen_geometry_for(QPoint(int(x), int(y)))
        x = max(avail.left(), min(x, avail.right() - self.width()))
        y = max(avail.top(), min(y, avail.bottom() - self.height()))
        # 记下"这是我们摆的位置"：`moveEvent` 靠它把自动居中与用户拖动区分开，
        # 免得自动居中本身被当成"用户挪过"从而把位置固化下来。
        self._dlg_auto_pos = QPoint(int(x), int(y))
        self.move(x, y)


# ================================================================ 中文右键菜单输入框
class ChineseLineEdit(QLineEdit):
    """`QLineEdit` 的中文右键菜单版。

    §2026-09-21（用户）："在线音乐搜索框内右键全是英文，改成中文"。
    QLineEdit 的默认右键菜单由 Qt 自带翻译提供，英文环境下是 Undo/Redo/Cut/Copy/
    Paste/Delete/Select All。这里只把菜单文案翻成中文，行为与原来完全一致。
    """

    _I18N = {
        "undo": "撤销", "redo": "重做",
        "cut": "剪切", "copy": "复制", "paste": "粘贴",
        "delete": "删除", "select all": "全选",
    }

    def _translate(self, menu):
        try:
            for act in menu.actions():
                # 去掉助记符（&）与快捷键后缀（\tCtrl+Z）再匹配
                key = (act.text() or "").replace("&", "").split("\t")[0].strip().lower()
                if key in self._I18N:
                    act.setText(self._I18N[key])
        except Exception:  # noqa: BLE001
            pass
        return menu

    def createStandardContextMenu(self):
        return self._translate(super().createStandardContextMenu())

    def contextMenuEvent(self, ev):
        """§8.237（用户 2026-11-06 截图）：真机上右键仍是英文。

        原因：Qt 的 C++ `QLineEdit::contextMenuEvent()` 里调的是**基类**
        `createStandardContextMenu()`（非虚），Python 侧的重写不参与那次调用。
        所以必须在事件层自己拦一次：拿基类菜单 → 翻译 → 弹出。
        """
        try:
            menu = self._translate(QLineEdit.createStandardContextMenu(self))
            menu.exec(ev.globalPos())
            ev.accept()
        except Exception:  # noqa: BLE001
            super().contextMenuEvent(ev)