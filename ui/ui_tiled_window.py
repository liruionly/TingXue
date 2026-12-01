# -*- coding: utf-8 -*-
"""平铺窗口基类：无边框 + 阴影留白 + 自绘标题栏 + 主题。

三个窗口（主播放器 / 列表 / 在线音乐）共用同一套外壳，保证拼在一起时视觉一致。
标题栏支持插入自定义按钮（主播放器的「列表开关」「在线音乐开关」「设置」都放这里）。

主题：标题栏右侧的显隐开关由主窗负责；主题切换入口在「设置 → 外观设置」和左上角主菜单。
"""
from PySide6.QtCore import Qt, QEvent, QSize, Signal
from PySide6.QtWidgets import (
    QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton,
    QToolButton, QVBoxLayout, QWidget,
)
from PySide6.QtGui import QColor, QIcon

import config
from ui_frameless_dialog import FramelessWindow
from utils import window_control_icon

try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme

SHADOW_MARGIN = 0           # §8.232：取消窗口外的半透明投影带（用户：10px 阴影太大了）


class TiledWindow(FramelessWindow):
    """平铺用无边框窗口：`content_layout` 是放业务控件的容器。

    `as_panel=False`（默认）＝独立顶层窗口，自己处理边缘缩放与拖动。
    `as_panel=True`          ＝**宿主内的面板**，由 2.x 主壳（`MainShell`）托管：
        · 不加 `Qt.Window` 标记 → 保持为子控件；
        · 不要阴影留白、不要透明底、不要圆角 → 面板之间才能严丝合缝（无缝无拖影的关键）；
        · 不注册自己那套无边框缩放/拖动 → 整窗的移动缩放归宿主。
    单窗口宿主是"移动如一个整体"的根治方案（1.x 的多窗回退已删除）。
    """

    closed = Signal(object)          # 关闭时通知上层（面板隐藏/退出）
    resized = Signal(object)         # 尺寸变化（在线音乐页据此重排）
    moved = Signal(object)           # 位置变化
    activated = Signal(object)       # 被点击/获得键盘焦点

    # 面板模式：把窗口级动作交给宿主（面板自己不是窗口，最小化/关闭都没有意义）
    request_hide_panel = Signal()    # 请求宿主隐藏本面板
    request_app_minimize = Signal()  # 请求宿主最小化整个窗口
    # 主题变化。**必须声明在类上**：`self.theme_changed = Signal(...)` 这种写法会把
    # 类属性（描述符）用实例属性盖掉，实例上拿到的是裸 Signal 对象，
    # 调 `.emit()` 会报 "'Signal' object has no attribute 'emit'"。
    theme_changed = Signal(bool)

    def __init__(self, title="", parent=None, as_panel=False):
        super().__init__(parent)
        self.as_panel = bool(as_panel)
        if not self.as_panel:
            self.setWindowFlag(Qt.Window, True)
            # 独立窗口（多窗回退模式）时给任务栏一个正经名字；面板模式下整组的
            # 名字由宿主（PanelShell）统一设置，这里不用管。
            if title:
                self.setWindowTitle(title)
        # 面板模式没有阴影留白：留白是给独立窗口投影用的，面板拼在一起时它就是缝隙
        self._shadow_margin = 0 if self.as_panel else SHADOW_MARGIN
        self.dark_mode = config.DARK_MODE_DEFAULT
        self._build_shell(title)
        if self.as_panel:
            self._wire_panel_mode()
        else:
            # UI 就绪后再注册事件过滤器（基类要求：避免构建期间触发子类 eventFilter）
            self.setup_frameless(drag_widgets=[self.title_bar])
        self.setMinimumSize(config.WIN_MIN_W + 2 * self._shadow_margin,
                            config.WIN_MIN_H + 2 * self._shadow_margin)

    def _wire_panel_mode(self):
        """面板模式：两个窗口按钮改义为"宿主动作"。

        · 关闭 → 请求宿主隐藏本面板（播放器那一块由宿主翻译成"退出程序"）
        · 最小化 → 请求宿主最小化整个窗口（宿主会把它从卫星面板上摘掉）
        """
        try:
            self.btn_min.clicked.disconnect()
            self.btn_close.clicked.disconnect()
        except Exception:  # noqa: BLE001
            pass
        self.btn_min.clicked.connect(self.request_app_minimize.emit)
        self.btn_close.clicked.connect(self.request_hide_panel.emit)

    # ---------------------------------------------------------------- 外壳
    def _build_shell(self, title):
        outer = QVBoxLayout(self)
        # 留白用**本窗自己的** `_shadow_margin`，不能用常量 SHADOW_MARGIN：
        # 面板模式下它是 0，而这里若硬写 10，面板四周就会各留 10px 空档 ——
        # 那圈空档不属于标题栏、也不属于内容区，点上去什么都不会发生（用户反馈
        # "主窗口很多区域点击不能拖拽（如按钮上方空白处）"就是这个）。
        # 因为面板与宿主底色相同，肉眼看不出这圈空档，只有逐点点击才暴露。
        outer.setContentsMargins(self._shadow_margin, self._shadow_margin,
                                 self._shadow_margin, self._shadow_margin)
        outer.setSpacing(0)

        self._container = QFrame()
        self._container.setObjectName("tileContainer")
        cl = QVBoxLayout(self._container)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        # ---- 标题栏 ----
        bar = QWidget()
        bar.setObjectName("tileTitleBar")
        bar.setFixedHeight(32)
        self.title_bar = bar
        tb = QHBoxLayout(bar)
        tb.setContentsMargins(10, 4, 6, 4)
        # 间距 4（原来 6）：标题栏上按钮变多了（设置/列表/在线音乐/主题/置顶/—/×），
        # 主窗只有 380 宽，收紧间距才放得下且不挤在一起。
        tb.setSpacing(4)
        self.lbl_title = QLabel(title)
        self.lbl_title.setObjectName("tileTitle")
        tb.addWidget(self.lbl_title)
        tb.addStretch(1)
        self._extra_btns = []
        self._title_left_widgets = []       # 插在标题文字右侧的控件（选项卡等）
        self._title_extra_layout = tb          # 供子类 insertWidget
        self._after_extra = None

        # 最小化 / 关闭
        self.btn_min = self._ctrl_btn("minimize", "最小化")
        self.btn_min.clicked.connect(self.showMinimized)
        self.btn_close = self._ctrl_btn("x", "关闭")
        self.btn_close.clicked.connect(self.close)
        tb.addWidget(self.btn_min)
        tb.addWidget(self.btn_close)
        cl.addWidget(bar)

        # ---- 内容区 ----
        content = QWidget()
        content.setObjectName("tileContent")
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(10, 8, 10, 10)
        self.content_layout.setSpacing(8)
        cl.addWidget(content, 1)
        outer.addWidget(self._container)

        # 阴影与透明底只属于"独立顶层窗"。面板是宿主的一部分：一透明就会露出面板之间的缝，
        # 一投影就会盖到邻居身上 —— 这正是多窗口方案里"能看到缝隙"的来源之一。
        # §8.232：阴影留白为 0（用户取消 10px 投影带）→ 独立窗也不再挂投影。
        if not self.as_panel and SHADOW_MARGIN > 0:
            eff = QGraphicsDropShadowEffect(self._container)
            eff.setBlurRadius(22)
            eff.setOffset(0, 2)
            eff.setColor(QColor(0, 0, 0, 140))
            self._container.setGraphicsEffect(eff)
            self._shadow_effect = eff       # 供 FramelessMixin.set_drag_light 在拖动期停用
            self.setAttribute(Qt.WA_TranslucentBackground, True)

    def _ctrl_btn(self, icon_name, tip):
        b = QToolButton()
        b.setObjectName("tileCtrl")
        b.setFixedSize(22, 22)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setIcon(window_control_icon(icon_name, self.dark_mode))
        b.setIconSize(QSize(12, 12))
        return b

    def insert_after_title(self, widget):
        """把控件插到**标题文字右侧、拉伸区之前**（即标题栏的左半边）。

        给"标题栏与选项卡合并"用（本地列表）：选项卡要跟在标题文字的位置上，
        而不是被推到右边跟窗口按钮挤在一起。
        """
        tb = self.title_bar.layout()
        if tb is None:
            return
        tb.insertWidget(1, widget)      # 0 = 标题文字，1 = 紧随其后
        self._title_left_widgets.append(widget)

    def set_title_text(self, text):
        """改标题栏文字（空串 = 只剩一条空白标题条）"""
        try:
            self.lbl_title.setText(text)
            self.lbl_title.setVisible(bool(text))
        except Exception:  # noqa: BLE001
            pass

    def add_title_button(self, text, tip="", checkable=False, on_click=None,
                         obj_name=None):
        """在标题栏（最小化按钮左侧）加一个文字按钮，返回该按钮。

        §8.197（用户第 5 条）：`obj_name` 让调用方挑样式配方 —— 默认仍是细边描边的
        `#tileTitleBtn`；传 `"tileToggleBtn"` 就得到与 EQ/「词」同款的"开关"外观
        （无边框、开启亮字加粗、关闭灰字，见 `_apply_theme`）。
        """
        b = QPushButton(text)
        b.setObjectName(obj_name or "tileTitleBtn")
        b.setFixedHeight(22)
        b.setCursor(Qt.PointingHandCursor)
        b.setCheckable(bool(checkable))
        if tip:
            b.setToolTip(tip)
        if on_click is not None:
            b.clicked.connect(on_click)
        # 插到最小化按钮之前
        tb = self.title_bar.layout()
        tb.insertWidget(tb.indexOf(self.btn_min), b)
        self._extra_btns.append(b)
        return b

    def add_title_icon_button(self, icon_path, tip="", on_click=None, size=22):
        """在标题栏（最小化按钮左侧）加一个图标按钮，返回该按钮。

        与 `add_title_button` 同样的插入位置规则：**最后添加的那个最靠近最小化按钮**。
        """
        b = QToolButton()
        b.setObjectName("tileCtrl")
        b.setFixedSize(size, size)
        b.setCursor(Qt.PointingHandCursor)
        if tip:
            b.setToolTip(tip)
        if icon_path:
            b.setIcon(QIcon(icon_path))
        b.setIconSize(QSize(int(size * 0.68), int(size * 0.68)))
        if on_click is not None:
            b.clicked.connect(on_click)
        tb = self.title_bar.layout()
        tb.insertWidget(tb.indexOf(self.btn_min), b)
        self._extra_btns.append(b)
        return b

    # ---------------------------------------------------------------- 主题
    def set_dark_mode(self, dark):
        """设置主题（不发主题信号，由 Project 层统一广播给所有窗口）"""
        self.dark_mode = bool(dark)
        self.btn_min.setIcon(window_control_icon("minimize", self.dark_mode))
        self.btn_close.setIcon(window_control_icon("x", self.dark_mode))
        self._apply_theme()

    def _apply_theme(self):
        """外壳配色（子类覆写时请调用 super()._apply_theme()）"""
        dark = self.dark_mode
        c = _theme.theme_colors(dark)
        # §8.262：底色/边框/选中色不再写死，跟随主题令牌（非默认强调色会整体染色）
        # 2026-11-10（用户）：主壳铺背景图时外壳用半透明，让整窗背景透出来
        bg = _theme.surface_css(dark, "panel", 0.25)
        border = c["border"].name()
        fg = "#e0e0e0" if dark else "#333333"
        # §8.197（用户第 5 条）：开关按钮的"关/开"两态色，取自 `ui_info_panel`
        # 那份主题表里的 `dtl_off` / `dtl_on`（EQ / 「词」用的就是它俩）。
        toggle_off = "#7c7c84" if dark else "#a8a8ae"
        toggle_on = "#f5f5f5" if dark else "#1a1a1a"
        # §2026-09-21（用户第 4 条）：标题栏上的按钮（设置/列表/在线音乐，以及
        # —/□/× 三个窗口控制）统一到全项目那一套细边样式。用户点名的参考就是
        # 「设置」按钮，所以它的规则一个字不改，其余向它对齐。
        bp = config.button_palette(dark)
        # 面板模式：不要圆角、不要外边框 —— 圆角会在拼缝处露出缺口，边框会画出内部分隔线
        r = 0 if self.as_panel else 8
        box = "none" if self.as_panel else f"1px solid {border}"
        self.setStyleSheet(
            f"#tileContainer {{ background:{bg}; border:{box};"
            f" border-radius:{r}px; }}"
            # 标题栏 = 透明（透出容器底色，即"与窗口同色"）。用户（§2026-09-20）：
            # "3 个窗口标题栏使用透明背景或与窗口同色背景" —— 原来给的是比底色**更浅**一档的
            # 色（深色 #323232 / 浅色 #fafafa），三块拼在一起时看着像在窗口顶上贴了一条异色带。
            # 分界仍由下面那条 1px 边框表达。
            f"#tileTitleBar {{ background:transparent; border:none;"
            f" border-bottom:1px solid {border};"
            f" border-top-left-radius:{r}px; border-top-right-radius:{r}px; }}"
            f"#tileTitle {{ color:{fg}; font-weight:bold; font-size:13px;"
            f" background:transparent; }}"
            f"#tileContent {{ background:{bg};"
            f" border-bottom-left-radius:{r}px; border-bottom-right-radius:{r}px; }}"
            f"#tileCtrl {{ background:transparent; color:{fg};"
            f" border:1px solid {border}; border-radius:4px; }}"
            f"#tileCtrl:hover {{ background:{bp['btn_hover']}; }}"
            f"#tileCtrl:pressed {{ background:{bp['btn_pressed']}; }}"
            f"#tileTitleBtn {{ background:transparent; color:{fg}; border:1px solid {border};"
            f" border-radius:4px; padding:0 8px; font-size:12px; }}"
            f"#tileTitleBtn:hover {{ background:rgba(128,128,128,0.18); }}"
            f"#tileTitleBtn:checked {{ background:{c['accent'].name()}; color:#ffffff;"
            f" border-color:{c['accent'].name()}; }}"
            # §8.197（用户第 5 条）：标题栏那两个「列表」「在线音乐」开关改成与
            # 「EQ」/「词」**同款** —— 透明底、无边框、开启=亮字加粗、关闭=灰字。
            # 色值口径逐条对齐 `ui_info_panel._THEME_COLORS` 的 `dtl_off` / `dtl_on`
            # （用户点名的参照物就是那两个按钮）。
            f"#tileToggleBtn {{ background:transparent; border:none; border-radius:10px;"
            f" padding:0 6px; font-size:13px; color:{toggle_off}; font-weight:normal; }}"
            f"#tileToggleBtn:hover {{ background:rgba(128,128,128,0.30); }}"
            f"#tileToggleBtn:pressed {{ background:rgba(128,128,128,0.45); }}"
            f"#tileToggleBtn:checked {{ color:{toggle_on}; font-weight:bold; }}"
        )

    # ---------------------------------------------------------------- 事件
    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resized.emit(self)

    def changeEvent(self, e):
        """窗口被点击/获得键盘焦点 → 通知分组"三窗一起置顶"。

        三窗是三个独立顶层窗口，只点一个时另外两个可能还压在别的程序底下；
        由 `WindowGroup.bring_all_to_front()` 统一抬起来。
        基类（FramelessMixin/FramelessWindow）没有实现 changeEvent，这里可以放心覆写。
        """
        super().changeEvent(e)
        try:
            if e.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
                self.activated.emit(self)
        except Exception:  # noqa: BLE001
            pass

    def moveEvent(self, e):
        super().moveEvent(e)
        self.moved.emit(self)

    def closeEvent(self, e):
        self.closed.emit(self)
        super().closeEvent(e)
