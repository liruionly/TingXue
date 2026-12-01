# -*- coding: utf-8 -*-
"""主播放器窗口（左上）：信息区 + 进度条 + 播放控件 + 音量 + 两个窗口开关 + 设置入口。

信息区（文件名/频谱/歌词）直接复用 `ui_info_panel.InfoPanel`，
它就是原 AVPlayer 主界面信息区那一坨搬过来的（倒计时已按用户要求换成歌词）。

标题栏：`[主程序图标] 听雪` + `[—]` `[×]`（§8.209 已删除「置顶」按钮）；
「列表 / 在线音乐」在**进度条行右侧**（§8.205 用户），主题入口在设置 → 外观设置 / 主菜单。
"""
import os
import threading

from PySide6.QtCore import Qt, QSize, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QIcon
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QToolButton, QVBoxLayout,
)

import config
from ui_info_panel import InfoPanel
from ui_smart_slider import SmartSlider
from ui_tiled_window import TiledWindow
from utils import (app_icon_path, format_ms, main_icon_path, music_icon_path,
                   write_log)

# 双路导入：直跑（ui/ 在 sys.path）与包内导入都要能用
try:
    import lyrics as _lyrics
except ImportError:  # pragma: no cover
    from core import lyrics as _lyrics

# §2026-09-21（用户第 2 条）：自动补充歌词要联网取词，走洛雪桥接。
# 用 try/except 包住：桥接模块因环境缺失导不进来时，只是"自动补充"这个功能不生效，
# 主界面照常能用（歌词本来就不是播放的必要条件）。
try:
    import core.lx_bridge as _lxbridge
except Exception:  # noqa: BLE001  pragma: no cover
    _lxbridge = None

# §8.221（用户）：拖进主窗的加密容器（ncm/kgm/qmc…）也要放行 —— 解密在组合根做。
try:
    from core.audio_unlock import ENCRYPTED_EXTENSIONS as _ENC_EXTS
except Exception:  # noqa: BLE001
    try:
        from audio_unlock import ENCRYPTED_EXTENSIONS as _ENC_EXTS
    except Exception:  # noqa: BLE001
        _ENC_EXTS = ()

_IMPORT_EXTS = tuple(config.AUDIO_EXTENSIONS) + tuple(_ENC_EXTS)

_REFRESH_MS = 200

# 主窗只有 380 宽（用户指定 380x360），控件行必须按这个宽度做得紧凑。
# 这几个数字不是拍脑袋的：内容可用宽 = 380 - 左右边距 24 = 356；
# 固定占位 = 6 个 28px 图标按钮 168 + 音量百分比 36 + 7 处间距 28 = 232，
# 剩下的 ~124px 全给音量滑块（`setMinimumWidth(46)` 保证再窄也不会挤没）。
#
# §8.168（用户："播放器窗口「添加音乐」按钮删除"）：原先这里还有个 58 宽的「添加音乐」
# **文字**按钮，删掉后省下的 58px 归了音量滑块（380 宽的窗里，滑块明显更好拖了）。
# 加歌的入口一个没少：主窗**拖放**（加入并播放）、左下本地列表的「+」（只加入）。
_ICON_BTN = 28
_CTRL_SPACING = 4
_VOL_LABEL_W = 36
_VOL_SLIDER_MIN = 46
# §8.205（用户："列表、在线音乐两个按钮移动到进度条右侧，缩小尺寸适应行高"）。
# 进度行由 12px 的时间标签决定高度，这个值比标题栏按钮（22）更矮。
_PROG_TOGGLE_H = 20


class PlayerWindow(TiledWindow):
    """主播放器窗口。

    需要外部注入：
      · heap        —— 播放列表模型（core.playlist.Playlist）
      · engine      —— 音频引擎（core.audio_engine.AudioEngine）
      · meter       —— 电平/频谱数据源（core.list_meter.ListMeter，可为 None）
      · on_open_settings / on_add_files / on_toggle_* —— 由 Project 层提供的回调
    """

    request_add_files = Signal(list)      # 拖入/选择的本地文件（只加入列表）
    request_add_play_files = Signal(list)  # 拖到**主窗**：加入列表并立刻播放
    request_settings = Signal()
    # §8.211（用户）：主菜单「音乐剪辑」（设置下方） / 「关闭」（最下方）
    # 2026-11-25（用户）：改为「音频处理工作台」——转换 / 剪辑 / 分离三合一
    request_audio_workbench = Signal()
    request_close_app = Signal()
    request_about = Signal()               # 2026-11-13（用户）：主菜单「关于」
    request_toggle_list = Signal(bool)
    request_toggle_online = Signal(bool)
    request_toggle_theme = Signal()       # 白天/黑夜切换（由 Project 层广播给三窗）
    request_volume = Signal(int)          # 总音量（0-100）
    request_lyric_search = Signal()       # 点歌词栏那个小刷新按钮 → 请求搜歌词
    # §2026-09-24（用户）：曲名右侧那个「词」开关（桌面歌词）→ 请求开/关桌面歌词窗。
    request_toggle_desktop_lyric = Signal(bool)
    # §2026-09-24（用户第 2 轮）：右键「词」→ 请求切换桌面歌词的"锁定"（鼠标穿透）。
    request_toggle_desktop_lyric_lock = Signal(bool)
    # §8.149（用户第 3 轮）：歌词显示区右键菜单里的"桌面歌词"动作，原样往上传给组合根。
    # id 见 `InfoPanel.lyric_menu()`：toggle / topmost / lock / offset_advance / offset_delay /
    # font_down / font_up / bright_down / bright_up。
    request_desktop_lyric_action = Signal(str)
    # 2026-11-22（用户）：主菜单「任务栏歌词」三态（minimized / always / off）
    request_taskbar_lyric_mode = Signal(str)
    # §2026-09-24：整批歌词变了（换曲/换源/补到歌词）→ 让桌面歌词窗跟着换一份。
    lyric_changed = Signal(list)
    # §8.141：整批歌词对应的**逐字时间戳**（来自 .lrc 末尾的 `[wx:]` 行）→ 桌面歌词做真·逐字填充。
    # 单独一路信号而不是并进 `lyric_changed`：`LyricLabel`/信息区只吃 2 元组，不改既有形状。
    lyric_chars_changed = Signal(list)
    lyric_autofilled = Signal(str)        # 后台补到歌词了（跨线程 → 回主线程刷新字幕）
    # §8.259：后台补到封面了（参数：本地路径, 图片原始字节）→ 主线程刷新播放条/信息区
    cover_autofilled = Signal(str, object)
    # §2026-09-21（用户第 2 条）：换曲了 → 让应用层去解析封面（本地读嵌入封面、在线联网取）。
    # 参数：(曲名, 是否在线, 本地文件路径或空串)
    track_changed = Signal(str, bool, str)

    def __init__(self, playlist, engine, meter=None, parent=None, as_panel=False):
        # 标题栏左上角文字用 `APP_TITLE`（§2026-09-23 起是"听雪"，署名已挪到
        # 设置 →「关于」；§8.194 起再**拼上版本号** → "听雪 V1.01"，拼接在 config 里派生，
        # 这里只管取值）；`APP_NAME` 是产品名本身，用于配置/日志/应用名。
        super().__init__(title=config.APP_TITLE, parent=parent, as_panel=as_panel)
        self.playlist = playlist
        self.engine = engine
        self._seeking = False
        self._icon_key = None
        self._artist_cache = {}          # §8.158：本地文件"文件名 - 歌手"用；按路径缓存，一首只读一次标签
        # §2026-09-21（用户第 2 条）："自动补充下载歌词"的去重表。`reload_lyric` 会被
        # 换歌/换主题/歌词到达等**多个**事件触发，不去重就会对同一首歌反复联网。
        self._lyric_try = set()
        # 2026-11-22（用户）：任务栏歌词三态（窗口由组合根懒建）
        self._taskbar_lyric_mode = config.TASKBAR_LYRIC_MODE_DEFAULT
        # §8.259：自动补封面的去重表（同一路径一试一次；仅本地曲）
        self._cover_try = set()
        # §2026-09-23（用户第 1 条）：收藏列表播放时，播放控件要**跟着控制收藏列表**。
        # 组合根会注入一个"接手方"（在线音乐窗）；没注入就是 None → 控件永远管本地列表
        # （与以前完全一致，老测试/单独用本窗口都不受影响）。
        self._online_transport = None
        self.setAcceptDrops(True)
        self._build_ui(meter)
        self._wire()
        self._refresh(force_icons=True)

    # ---------------------------------------------------------------- UI
    def _build_ui(self, meter):
        lay = self.content_layout
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)

        # ---- 左上角主程序图标按钮（§8.205 用户）----
        # 插到标题栏 layout 的 index 0，即「听雪」标题左侧。
        self.btn_app_menu = QToolButton()
        self.btn_app_menu.setObjectName("tileCtrl")
        self.btn_app_menu.setFixedSize(22, 22)
        self.btn_app_menu.setIconSize(QSize(18, 18))
        self.btn_app_menu.setIcon(QIcon(self._app_icon(self.dark_mode)))
        self.btn_app_menu.setCursor(Qt.PointingHandCursor)
        self.btn_app_menu.setToolTip("主菜单")
        self.btn_app_menu.clicked.connect(self._show_main_menu)
        self.title_bar.layout().insertWidget(0, self.btn_app_menu)

        # ---- 信息区：文件名 / 频谱 / 歌词 ----
        self.info = InfoPanel(color=config.ZONE_COLORS.get("A", "#4FC3F7"),
                              meter=meter, on_volume_step=self._on_wheel_volume)
        self.info.setMinimumHeight(150)
        lay.addWidget(self.info, 1)

        # 进度条 + 时间
        prog = QHBoxLayout()
        prog.setSpacing(6)
        # §8.209（用户："滑块左侧当前时长文本到左边框、右侧总时长文本到「列表」按钮
        # 之间，视觉上各空出约一个汉字"）：两个时间标签原先写死 44px 宽，而实际
        # "00:00"（12px 字号）只有 31px —— 多出来的 13px 就是那圈"空"。
        # 这里**不写死**，宽度在 `_apply_theme()` 里按该字号的实际字宽重新设定
        # （固定成字宽 + 2 而不是完全自适应：数字宽度会随 "09:59→10:00" 变，
        # 自适应会让滑块在播放中左右抖 1~2px）。
        self.lbl_pos = QLabel("00:00")
        self.lbl_pos.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        prog.addWidget(self.lbl_pos)
        self.slider = SmartSlider(Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.setCursor(Qt.PointingHandCursor)
        self.slider.setToolTip("点击/拖动跳转播放位置")
        self.slider.set_tooltip_formatter(self._progress_tip)
        prog.addWidget(self.slider, 1)
        self.lbl_dur = QLabel("00:00")
        self.lbl_dur.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        prog.addWidget(self.lbl_dur)
        # §8.205（用户）：列表 / 在线音乐从标题栏搬到进度条右侧，高度按行高缩小。
        self.btn_toggle_list = self._prog_toggle_btn(
            "列表", "显示 / 隐藏本地列表窗口", self._on_toggle_list)
        self.btn_toggle_list.setChecked(True)
        prog.addWidget(self.btn_toggle_list)
        self.btn_toggle_online = self._prog_toggle_btn(
            "在线音乐", "显示 / 隐藏在线音乐窗口", self._on_toggle_online)
        self.btn_toggle_online.setChecked(True)
        prog.addWidget(self.btn_toggle_online)
        lay.addLayout(prog)

        # ---- 播放控件行（主窗 380 宽 → 紧凑布局，见文件顶部常量说明）----
        ctrl = QHBoxLayout()
        ctrl.setSpacing(_CTRL_SPACING)
        self.btn_prev = self._icon_btn("skip_back", "上一首")
        self.btn_play = self._icon_btn("play", "播放 / 暂停")
        self.btn_stop = self._icon_btn("stop", "停止")
        self.btn_next = self._icon_btn("skip_forward", "下一首")
        self.btn_loop = self._icon_btn("repeat", "列表循环")
        for b in (self.btn_prev, self.btn_play, self.btn_stop, self.btn_next, self.btn_loop):
            ctrl.addWidget(b)

        # ---- 音量（不用 addStretch：让滑块自己吃掉剩余宽度，标签自然贴到最右）----
        self.btn_mute = self._icon_btn("volume_1", "静音 / 取消静音")
        ctrl.addWidget(self.btn_mute)
        self.slider_vol = SmartSlider(Qt.Horizontal)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setMinimumWidth(_VOL_SLIDER_MIN)
        self.slider_vol.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.slider_vol.setToolTip("总音量")
        self.slider_vol.set_tooltip_formatter(lambda v: f"{int(v)}%")
        ctrl.addWidget(self.slider_vol, 1)
        self.lbl_vol = QLabel("100%")
        self.lbl_vol.setFixedWidth(_VOL_LABEL_W)
        self.lbl_vol.setAlignment(Qt.AlignCenter)
        ctrl.addWidget(self.lbl_vol)
        # §8.291（用户）：紧凑档右下角「当前列表」按钮。只在被主壳接管（面板模式）时
        # 由 `ModeController` 显示并接线；多窗口模式保持隐藏（那里没有当前列表面板）。
        self.btn_queue_compact = QPushButton()
        self.btn_queue_compact.setFixedSize(_ICON_BTN, _ICON_BTN)
        self.btn_queue_compact.setCursor(Qt.PointingHandCursor)
        self.btn_queue_compact.setFocusPolicy(Qt.NoFocus)
        self.btn_queue_compact.setToolTip("当前列表")
        self.btn_queue_compact.setIconSize(QSize(16, 16))
        self.btn_queue_compact.setCheckable(True)
        # 透明底 + 悬停浅灰（与进度行 EQ/词 两个开关同一套观感）
        self.btn_queue_compact.setStyleSheet(
            "QPushButton { background:transparent; border:none; border-radius:4px; }"
            "QPushButton:hover { background:rgba(128,128,128,0.22); }"
            "QPushButton:checked { background:rgba(128,128,128,0.30); }"
        )
        self.btn_queue_compact.setVisible(False)
        ctrl.addWidget(self.btn_queue_compact)
        lay.addLayout(ctrl)

        # ---- 标题栏按钮 ----
        # §8.206（用户："删除主界面上的『设置』按钮"）：这里已**没有**「设置」按钮 ——
        # 入口只保留在左上角主程序图标的主菜单第一项（见 `_build_main_menu`）。
        # 标题栏自此只剩「最小化 / 关闭」，由 `add_title_button` 单独创建（见上方）。

        # §8.232（用户：窗口压太矮时控件会堆叠）：把播放器最小高度锁定到内容的自然最小高，
        # 这样再怎么缩也不会让信息区/进度条/控制栏互相压叠。`minimumSizeHint()` 由 Qt 按
        # 各子控件 minimum + 布局 margins + spacing 算出（标题栏+信息区+进度行+控制行）。
        self.setMinimumHeight(self.minimumSizeHint().height())

    def _prog_toggle_btn(self, text, tip, on_click):
        """进度条行里的紧凑开关按钮（§8.205 用户："缩小尺寸适应行高"）。"""
        b = QPushButton(text)
        b.setObjectName("progToggle")
        b.setCheckable(True)
        b.setFixedHeight(_PROG_TOGGLE_H)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        b.clicked.connect(on_click)
        return b

    def _sync_prog_toggle_style(self):
        """按当前主题刷新进度行两个开关的配色（选中 = 亮字加粗）。

        配方与「EQ」/「词」那两个开关一致：**透明底、无边框**，悬停才出一层半透明灰
        —— 进度条行只有 20px 高，再套一圈描边会显得拥挤；无边框也避免了 11px 细边框
        在缩放屏上糊成一条灰带。
        """
        dark = self.dark_mode
        fg = "#f5f5f5" if dark else "#1a1a1a"
        off = "#7c7c84" if dark else "#a8a8ae"
        qss = (
            f"QPushButton#progToggle {{ background:transparent; color:{off};"
            f" border:none; border-radius:0; padding:0 5px; font-size:11px; }}"
            f"QPushButton#progToggle:hover {{ background:transparent; color:{fg}; }}"
            f"QPushButton#progToggle:checked {{ color:{fg}; font-weight:bold; }}"
        )
        for b in (getattr(self, "btn_toggle_list", None),
                  getattr(self, "btn_toggle_online", None)):
            if b is not None:
                b.setStyleSheet(qss)

    def _app_icon(self, dark):
        """主程序图标：TingXue.ico / MusicPlayer.ico，缺失时回退音乐图标。"""
        p = app_icon_path()
        return p or main_icon_path("music_notes_plus", bool(dark))

    def _build_main_menu(self):
        """左上角主程序图标的主菜单（§8.205 用户指定的顺序）。

        单独拆出来（不直接 exec）是为了离屏探针能断言顺序、动态文案与信号接线。
        """
        menu = QMenu(self)
        menu.setStyleSheet(config.menu_qss(bool(self.dark_mode)))

        menu.addAction("设置", self.request_settings.emit)
        # 2026-11-25（用户）：设置下方改为「音频处理工作台」，替换原「音乐剪辑」
        menu.addAction("音频工作台", self.request_audio_workbench.emit)
        menu.addSeparator()
        menu.addAction("歌词与封面搜索", self.request_lyric_search.emit)

        a_dl = menu.addAction("桌面歌词")
        a_dl.setCheckable(True)
        a_dl.setChecked(bool(self.desktop_lyric_on()))
        a_dl.toggled.connect(
            lambda on: self.request_toggle_desktop_lyric.emit(bool(on)))

        # 2026-11-22（用户）：任务栏歌词三态子菜单
        tb_menu = menu.addMenu("任务栏歌词")
        cur_tb = self.taskbar_lyric_mode()
        for _key in ("minimized", "always", "off"):
            _a = tb_menu.addAction(
                config.TASKBAR_LYRIC_MODE_LABELS.get(_key, _key))
            _a.setCheckable(True)
            _a.setChecked(_key == cur_tb)
            _a.triggered.connect(
                lambda _c=False, k=_key: self.request_taskbar_lyric_mode.emit(k))

        menu.addAction("EQ", self.info.eq_panel_requested.emit)
        # 2026-11-11（用户）：删掉「打开/关闭本地列表」「打开/关闭在线音乐」两项
        # —— 播放器上已有对应的开关按钮，菜单里重复了。
        menu.addSeparator()
        menu.addAction("白天模式" if self.dark_mode else "黑夜模式",
                       self.request_toggle_theme.emit)
        # §8.211（用户："在最下方增加『关闭』项"）—— 与标题栏 × 同一条退出流程。
        menu.addSeparator()
        # 2026-11-13（用户）：「关于」放在「关闭」上面。
        menu.addAction("关于", self.request_about.emit)
        menu.addAction("关闭", self.request_close_app.emit)
        return menu

    def _show_main_menu(self):
        menu = self._build_main_menu()
        menu.exec(self.btn_app_menu.mapToGlobal(
            self.btn_app_menu.rect().bottomLeft()))

    def _icon_btn(self, name, tip):
        b = QPushButton()
        b.setFixedSize(_ICON_BTN, _ICON_BTN)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setIcon(QIcon(music_icon_path(name, self.dark_mode)))
        b.setIconSize(QSize(20, 20))
        b.setStyleSheet(
            "QPushButton { border:none; background:transparent; border-radius:4px; }"
            "QPushButton:hover { background:rgba(128,128,128,0.22); }")
        return b

    # ---------------------------------------------------------------- 接线
    def _wire(self):
        # §2026-09-23（用户第 1 条）：上一首/下一首/播放/停止改成**经 `_transport` 路由**。
        # 以前是硬接线到 `engine.*`，而引擎只认识本地列表 —— 从收藏列表点播后按"下一首"
        # 会跳到本地列表的歌（用户实测："控制的还是本地列表"）。
        self.btn_prev.clicked.connect(lambda: self._transport("prev"))
        self.btn_next.clicked.connect(lambda: self._transport("next"))
        self.btn_play.clicked.connect(lambda: self._transport("play_pause"))
        self.btn_stop.clicked.connect(lambda: self._transport("stop"))
        self.btn_loop.clicked.connect(self._on_loop)
        self.btn_mute.clicked.connect(self._on_mute)
        self.slider.sliderPressed.connect(self._on_seek_start)
        self.slider.sliderReleased.connect(self._on_seek_end)
        self.slider_vol.valueChanged.connect(self._on_volume_slider)

        self.playlist.changed.connect(self._on_list_changed)
        self.playlist.current_changed.connect(self._on_track_changed)
        self.playlist.mode_changed.connect(lambda _m: self._refresh(force_icons=True))
        self.engine.state_changed.connect(lambda _p: self._refresh(force_icons=True))
        self.engine.online_changed.connect(self._on_track_changed)
        self.lyric_autofilled.connect(self._on_lyric_autofilled)
        # 歌词栏右侧那个小刷新按钮：本窗只负责把请求转上去（谁接谁开搜索窗）
        self.info.lyric_search_requested.connect(self.request_lyric_search.emit)
        # §2026-09-24（用户）：曲名右侧的「词」开关（桌面歌词）同样只往上转
        self.info.desktop_lyric_toggled.connect(self.request_toggle_desktop_lyric.emit)
        self.info.desktop_lyric_lock_toggled.connect(
            self.request_toggle_desktop_lyric_lock.emit)
        # §8.149（用户第 3 轮）：歌词区右键菜单的动作同样只往上转（谁接谁执行）
        self.info.desktop_lyric_action.connect(self.request_desktop_lyric_action.emit)

        self._timer = QTimer(self)
        self._timer.setInterval(_REFRESH_MS)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()

        # §8.202（用户）："音量大小不能持久化" —— 总音量要记住。
        # 拖滑块/滚轮会连发很多次，落盘（整份配置 + fsync）不能每次都做，
        # 所以用一次性定时器**合并**：停手 500ms 后写一次。
        self._vol_save_timer = QTimer(self)
        self._vol_save_timer.setSingleShot(True)
        self._vol_save_timer.setInterval(500)
        self._vol_save_timer.timeout.connect(self._save_volume)

        # §8.154（用户："主窗口的歌词，逐字显示的时候感觉一顿一顿的"）：歌词的逐字进度
        # **跟着引擎的位置**走（实测 `position_changed` ≈ 10Hz），而不是只在上面那个
        # 200ms 拍子上取一次（那样是 5 步/秒，一步跳约 3 个字）。
        # 只接歌词这一条 —— 主窗其它部件（曲名/进度条/图标）仍按 200ms 一拍刷，省电。
        try:
            self.engine.position_changed.connect(self._on_engine_position)
        except Exception:  # noqa: BLE001
            pass                     # 引擎是桩（探针/离线）时不必有这条

        # §8.156（用户："停止或暂停播放时，歌词仍不停的染色半个字（像个横向电平表一样）"）：
        # 暂停/停止时引擎位置不再推进，而补间是拿本地时钟外推的 → 必须把播放态也告诉歌词，
        # 由它停掉节拍（详见 `ui_info_panel.LyricLabel.set_playing`）。`_refresh` 里还有一条兜底。
        try:
            self.engine.state_changed.connect(self._on_engine_state)
        except Exception:  # noqa: BLE001
            pass

    def _on_engine_position(self, pos_ms):
        """§8.154：引擎位置直连歌词（≈10Hz）。行号没变时 `LyricLabel` 内部自己判要不要重绘。"""
        try:
            self.info.set_lyric_position(pos_ms)
        except Exception:  # noqa: BLE001
            pass

    def _on_engine_state(self, playing):
        """§8.156：播放态直连歌词（暂停/停止 → 停补间）。"""
        try:
            self.info.set_lyric_playing(playing)
        except Exception:  # noqa: BLE001
            pass

    def set_lyric_offset(self, ms):
        """§8.154：歌词偏移（正 = 提前）—— 桌面歌词窗改了偏移后由 `main` 镜像到这里。"""
        self.info.set_lyric_offset(ms)

    def set_lyric_playing(self, on):
        """§8.156：播放态（暂停/停止 → 歌词停补间）。"""
        self.info.set_lyric_playing(on)

    def lyric_playing(self):
        """§8.156：当前播放态（抽出来便于自检，不用截图判）。"""
        return self.info.lyric_playing()

    def lyric_offset(self):
        """§8.154：当前歌词偏移（毫秒，正 = 提前）。"""
        return self.info.lyric_offset()

    # ---------------------------------------------------------------- 桌面歌词开关
    def set_desktop_lyric_on(self, on):
        """外部同步曲名右侧的「词」开关（启动时按配置回填、或别处改了设置时对齐）。

        §2026-09-24（用户）：走 `InfoPanel.set_desktop_lyric_on`，**不会**再冒
        `request_toggle_desktop_lyric`（那边 blockSignals 了），所以不会来回打架。
        """
        self.info.set_desktop_lyric_on(bool(on))

    def desktop_lyric_on(self):
        """当前「词」开关是开是关。"""
        return self.info.desktop_lyric_on()

    def set_desktop_lyric_locked(self, locked):
        """外部同步桌面歌词的"锁定"态（只改提示文字，不回流信号）。"""
        self.info.set_desktop_lyric_locked(bool(locked))

    def desktop_lyric_locked(self):
        return self.info.desktop_lyric_locked()

    def set_desktop_lyric_topmost(self, topmost):
        """§8.149：外部同步桌面歌词的"置顶"态（只改歌词区右键菜单的文案）。"""
        self.info.set_desktop_lyric_topmost(bool(topmost))

    def desktop_lyric_topmost(self):
        return self.info.desktop_lyric_topmost()

    # ---------------------------------------------------------------- 任务栏歌词开关
    def set_taskbar_lyric_mode(self, mode):
        """2026-11-22（用户）：外部同步任务栏歌词三态（菜单勾选态用）。"""
        mode = str(mode or "")
        if mode not in config.TASKBAR_LYRIC_MODES:
            mode = config.TASKBAR_LYRIC_MODE_DEFAULT
        self._taskbar_lyric_mode = mode

    def taskbar_lyric_mode(self):
        return str(self._taskbar_lyric_mode or config.TASKBAR_LYRIC_MODE_DEFAULT)

    # ---------------------------------------------------------------- 交互
    def set_online_transport(self, owner):
        """由组合根注入"在线会话"的播放控件接手方（§2026-09-23 用户第 1 条）。

        `owner` 需提供四个方法：`fav_transport_active()` / `fav_transport_play_pause()` /
        `fav_transport_step(delta)` / `fav_transport_stop()`。传 `None`（或从不调用）时
        控件永远控制本地列表 —— 与改造前一致。

        名字里的 `fav_` 是历史命名（第一版只有收藏走这条路）；§2026-09-23 第 2 轮起，
        **排行榜**（以及将来的歌单）只要有播放会话就同样接手 —— 具体是哪个列表由在线音乐
        窗自己记着，这里只按 `fav_transport_active()` 路由。
        """
        self._online_transport = owner

    def _transport(self, action):
        """播放控件路由：在线会话（收藏 / 排行榜）进行中 → 交给在线音乐窗；否则走本地引擎。

        判据放在**接手方**那边（`fav_transport_active()`）：只有它知道"这次播放是不是
        从本窗的某个列表点起来的"（`_fav_session` + `_sess_source`）。本窗只做路由，
        不复制它的状态。路由出错时**回落本地**并记日志 —— 播放控件不能因为路由问题变成没反应。
        """
        owner = getattr(self, "_online_transport", None)
        if owner is not None:
            try:
                if owner.fav_transport_active():
                    if action == "play_pause":
                        owner.fav_transport_play_pause()
                    elif action == "stop":
                        owner.fav_transport_stop()
                    else:
                        owner.fav_transport_step(1 if action == "next" else -1)
                    return
            except Exception as e:  # noqa: BLE001
                write_log(f"[播放] 收藏会话控件路由失败，回落本地列表：{str(e)[:80]}")
        if action == "prev":
            self.engine.prev()
        elif action == "next":
            self.engine.next()
        elif action == "play_pause":
            self.engine.play_pause()
        else:
            self.engine.stop()

    def _on_toggle_list(self, checked):
        self.request_toggle_list.emit(bool(checked))

    def _on_toggle_online(self, checked):
        self.request_toggle_online.emit(bool(checked))

    def set_toggle_state(self, list_on, online_on):
        """由 Project 层回写开关状态（避免信号环）"""
        for b, on in ((self.btn_toggle_list, list_on), (self.btn_toggle_online, online_on)):
            b.blockSignals(True)
            b.setChecked(bool(on))
            b.blockSignals(False)

    def _on_loop(self):
        # §8.230：轮转的是**引擎此刻在放的队列**（切本地列表时它可能不是 self.playlist）
        q = self._queue()
        mode = q.cycle_loop_mode()
        if q is not self.playlist:
            self.playlist.audio_loop_mode = mode    # 界面/落盘口径保持一致
        self._refresh(force_icons=True)
        write_log(f"[播放] 循环模式：{q.loop_label()}")

    def set_loop_mode(self, mode):
        """直接指定循环模式（迷你条右键「播放模式」用，不轮转）。"""
        from core.playlist import LOOP_ORDER
        mode = str(mode or "")
        if mode not in LOOP_ORDER:
            return
        q = self._queue()
        if q is None:
            return
        q.audio_loop_mode = mode
        if q is not self.playlist:
            self.playlist.audio_loop_mode = mode
        self._refresh(force_icons=True)
        try:
            write_log(f"[播放] 循环模式：{q.loop_label()}")
        except Exception:  # noqa: BLE001
            pass

    def _on_mute(self):
        self.playlist.audio_mute = not bool(self.playlist.audio_mute)
        self.engine.set_mute(self.playlist.audio_mute)
        self._sync_volume_widgets()

    def _on_volume_slider(self, v):
        # §8.230：影子队列存活时引擎写的是它，live 也要跟上（界面/落盘读 live）
        self.playlist.set_volume(int(v))
        self.engine.set_volume(int(v))
        self.lbl_vol.setText(f"{int(v)}%")
        self._sync_mute_icon()
        self._vol_save_timer.start()      # §8.202 停手 500ms 后落盘

    def _save_volume(self):
        """§8.202：把总音量写进配置（合并后的那一次）。失败只记日志。"""
        try:
            config.save_player_volume(int(self.playlist.audio_volume))
        except Exception as e:  # noqa: BLE001
            write_log(f"[音量] 落盘失败（不影响本次播放）：{str(e)[:80]}")

    def _on_wheel_volume(self, delta):
        v = max(0, min(100, int(self.playlist.audio_volume) + int(delta)))
        self.engine.set_volume(v)
        self.playlist.set_volume(v)       # §8.230：影子队列时 live 也要跟上
        self._sync_volume_widgets()
        self._vol_save_timer.start()

    def _on_seek_start(self):
        self._seeking = True

    def _on_seek_end(self):
        self._seeking = False
        dur = self.engine.duration()
        if dur > 0:
            self.engine.seek(int(self.slider.value() / 1000.0 * dur))
        QTimer.singleShot(120, self._refresh)

    def _progress_tip(self, value):
        dur = self.engine.duration()
        if dur <= 0:
            return ""
        return f"{format_ms(value / 1000.0 * dur)} / {format_ms(dur)}"

    # ---------------------------------------------------------------- 主题
    def _apply_theme(self):
        super()._apply_theme()
        dark = self.dark_mode
        sub = "#b8b8c2" if dark else "#6a6a72"
        for lb in (self.lbl_pos, self.lbl_dur):
            lb.setStyleSheet(f"color:{sub}; font-size:12px;")
            # §8.209：宽度 = 该字号下 "00:00" 的实际字宽（+2 留给抗锯齿），
            # 不再写死 44px（那会多出约一个汉字的空白，见 `_build_ui` 注释）。
            _f = lb.font()
            _f.setPixelSize(int(config.ui_font_size()))
            lb.setFixedWidth(QFontMetrics(_f).horizontalAdvance("00:00") + 2)
        self.lbl_vol.setStyleSheet(f"color:{sub}; font-size:12px;")
        self.info.set_theme(dark, flat=bool(self.as_panel))
        # §8.205：进度行两个开关的配色随主题走（标题栏不再有主题按钮）
        self._sync_prog_toggle_style()
        try:
            # 主菜单图标（.ico 本身不分黑白；回退的 music 图标要换变体）
            self.btn_app_menu.setIcon(QIcon(self._app_icon(dark)))
        except Exception:  # noqa: BLE001
            pass
        # 图标随主题换黑白变体（否则切主题后图标留在旧变体上，白天会看不清）
        self._icon_key = None
        self._refresh(force_icons=True)

    # ---------------------------------------------------------------- 拖放
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        """拖到**主窗** = 加入列表并立刻播放（拖到列表窗则是"只加入"，见 PlaylistWindow）。

        用户 2026-09-20："拖拽到列表为加入列表，拖拽到主窗口为加入列表并立刻播放"。
        两个窗口各自发不同信号，由 Project 层决定要不要接着播 —— 窗口只表达意图。
        """
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        paths = [p for p in paths if os.path.splitext(p)[1].lower()
                 in _IMPORT_EXTS]
        if paths:
            self.request_add_play_files.emit(paths)

    # ---------------------------------------------------------------- 刷新
    def _queue(self):
        """§8.230：引擎此刻真正在放的那份队列。

        正常情况与 `self.playlist` 是同一个对象；切本地列表时会话里会临时换成
        "影子队列"（见 main 的 `_detach_play_queue`）。凡是"当前曲/循环模式"都读这里。
        """
        q = getattr(self.engine, "playlist", None)
        return q if q is not None else self.playlist

    def _on_list_changed(self):
        # §8.230：只有引擎队列**就是** live 时，空列表才该停播。
        # 切本地列表时引擎挂在影子队列上，新列表空不空都与正在播的歌无关。
        if self._queue() is self.playlist and len(self.playlist) == 0:
            # §2026-09-23（用户："增加本地列表为什么会中断收藏列表播放？"）：
            # 这里原来调 `stop()`，而 `stop()` 会 `_clear_online()` —— 新建/切换本地列表
            # 时新列表是空的，于是"清空列表就停播"顺手把**在线流**也停了。
            # 改用 `stop_local()`：只停本地曲，正在播的在线流不受影响。
            fn = getattr(self.engine, "stop_local", None) or self.engine.stop
            fn()
            self.reload_lyric()          # 列表空了 → 歌词也清掉
        self._refresh()

    def _on_track_changed(self, *_a):
        """当前曲 / 在线源变了 → 先让曲名/封面链路跑起来，再取歌词。

        §8.277：歌词要读本地 `.lrc`（或查缓存），可能比"切歌"本身慢；先 `_refresh()`
        把曲名/歌手/进度/封面轨迹落地，歌词随后补上 —— 用户先看到"歌名已经变了"。
        """
        self._refresh()
        self.reload_lyric()

    def reload_lyric(self):
        """重新取当前曲目的歌词。

        找词顺序（实机覆盖率最高的排前面）：
          1. **本地曲**：与音频**同名**的 .lrc；
          2. **在线但播的是本地缓存文件**（缓存命中，`allow_local`）：同样按同名找；
          3. **在线远端直链**：本地还没有对应文件、拿不到同名路径 → 按**曲名**去
             缓存索引反查。§项 P 起歌词在**起播时就并行取回并登记**（不再等整首缓存），
             并由 `OnlineMusicDialog.lyric_cached` → 本方法被再次调用，所以播放中就能显示。

        远端直链且缓存里也还没有歌词时，显示"在线播放 · 暂无歌词"而不是空白，
        免得让人以为功能坏了。

        §2026-09-21（用户第 2 条）：**没歌词且开了"自动补充下载歌词"时，顺手联网补一份**
        （见 `_maybe_autofill_lyric`）。补到之后由 `lyric_autofilled` 信号回到这里重跑一次，
        所以调用方不需要额外做什么。
        """
        lines, hint = [], "暂无歌词"
        chars = []                        # §8.141：逐字时间戳（`[wx:]` 行解析出来）
        path, online = "", False
        try:
            online = bool(self.engine.is_online_playing())
            if online:
                url = self.engine.online_url() or ""
                if url and os.path.isfile(url):
                    path = url                       # 在线语义但数据源是本地缓存
            else:
                item = self._queue().current_audio
                if item is not None and item.file_path:
                    path = item.file_path
            if path:
                lines, chars = _lyrics.load_for_ex(path)
            elif online:
                lines, chars = _lyrics.load_for_online_title_ex(self.engine.online_title())
            if online and not lines:
                hint = "在线播放 · 暂无歌词"
        except Exception:  # noqa: BLE001
            lines, chars, hint = [], [], "暂无歌词"
        self.info.set_lyric(lines, hint=hint, chars=chars)
        # §2026-09-24：整批歌词换好了 → 桌面歌词窗也要跟着换（同一份数据、不重复取词）
        try:
            self.lyric_changed.emit(list(lines))
            self.lyric_chars_changed.emit(list(chars))    # §8.141 逐字时间戳同批送
        except Exception:  # noqa: BLE001
            pass
        if not lines:
            self._maybe_autofill_lyric(path, online)
        # §8.259：本地曲没有内嵌封面时，后台补一张（与歌词互不依赖）
        self._maybe_autofill_cover(path, online)

    # ------------------------------------------- 自动补充下载封面（§8.259 用户 2026-11-08）
    def _maybe_autofill_cover(self, path, online):
        """本地曲没有封面 → 后台按曲名/歌手找一张、尽量写进标签并立即显示。

        与自动补词同款约束：**只补不覆盖**（文件已有嵌入封面/同名图片就跳过）、
        同一路径只试一次、全后台、失败安静放弃。
        """
        try:
            if not config.cover_autofill_enabled():
                return
            if _lxbridge is None:
                return
            if not path or online or not os.path.isfile(path):
                return
            key = os.path.normcase(os.path.abspath(path))
            if key in self._cover_try:
                return
            if len(self._cover_try) > 500:
                self._cover_try.clear()
            self._cover_try.add(key)
            threading.Thread(target=self._cover_autofill_worker, args=(path,),
                             daemon=True).start()
        except Exception as e:  # noqa: BLE001
            write_log(f"[封面] 自动补充启动失败：{str(e)[:80]}")

    def _cover_autofill_worker(self, path):
        try:
            try:
                import cover_art
            except ImportError:  # pragma: no cover
                from core import cover_art
            try:
                if cover_art.cover_bytes_for_file(path):
                    return                        # 已有封面（内嵌或同名图），不覆盖
            except Exception:  # noqa: BLE001
                pass
            data = None
            for title, artist in (_lxbridge.guess_title_artist(path) or []):
                try:
                    data = cover_art.cover_bytes_by_search(title, artist)
                except Exception:  # noqa: BLE001
                    data = None
                if data:
                    break
            if not data:
                return
            try:
                try:
                    import pic_embed
                except ImportError:  # pragma: no cover
                    from core import pic_embed
                pic_embed.embed_cover_bytes(path, data)
            except Exception:  # noqa: BLE001
                pass                              # 容器不支持嵌入也不影响本次显示
            try:
                self.cover_autofilled.emit(path, data)
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            write_log(f"[封面] 自动补充出错：{str(e)[:80]}")

    # ------------------------------------------- 自动补充下载歌词（§2026-09-21 用户第 2 条）

    def _maybe_autofill_lyric(self, path, online):
        """当前播放的歌**没有歌词** → 自动联网补一份、落盘、再显示出来。

        设置里"自动补充下载歌词"的落点。几条设计约束（都是踩过才定下来的）：

          · **只补、不覆盖**：`.lrc` 已存在就轮不到这里（`reload_lyric` 会先读到行），
            所以手工放的歌词永远不会被网络歌词顶掉；
          · **同一首歌只试一次**：`reload_lyric` 被换歌/换主题/歌词到达等多个事件驱动，
            不按路径去重就会对同一首歌反复联网（`_lyric_try`）；
          · **在线远端直链不管**：那种情况没有本地文件可写同名 `.lrc`，而且在线音乐那边
            起播就并行取歌词、缓存后还会再补一次（`ui_online_music._save_cache_lyric`），
            这里再插手只会重复联网；
          · **曲名/歌手从文件名猜**（`guess_title_artist`），两种切分顺序都试一遍；
          · **全在后台线程做**，失败就安静放弃 —— 补歌词绝不能卡住播放界面。
        """
        try:
            if not config.lyric_autofill_enabled():
                return
            if _lxbridge is None:
                return
            if not path or online or not os.path.isfile(path):
                return
            lrc = _lyrics.lrc_path_for(path)
            if lrc and os.path.isfile(lrc) and os.path.getsize(lrc) > 0:
                return                            # 已有歌词（可能是用户手工放的）
            key = os.path.normcase(os.path.abspath(path))
            if key in self._lyric_try:
                return
            if len(self._lyric_try) > 500:        # 长会话下别无限涨
                self._lyric_try.clear()
            cands = _lxbridge.guess_title_artist(path)
            if not cands:
                return
            self._lyric_try.add(key)
            threading.Thread(target=self._autofill_worker,
                             args=(path, cands, self._track_duration_ms()),
                             daemon=True).start()
        except Exception as e:  # noqa: BLE001
            write_log(f"[歌词] 自动补充启动失败：{str(e)[:80]}")

    def _track_duration_ms(self):
        """当前曲目时长（毫秒；拿不到给 0）。§2026-09-23：给歌词候选按**时长**决胜用。"""
        try:
            return max(0, int(self.engine.duration() or 0))
        except Exception:  # noqa: BLE001
            return 0

    def _autofill_worker(self, path, cands, target_ms=0):
        """后台线程：逐个候选（曲名-歌手 / 歌手-曲名）跨平台找歌词，成功后通知主线程刷新。

        §2026-09-23（用户）：带上 `target_ms`（当前曲目时长）—— 同名多版本
        （DJ版/现场版…）光靠曲名分不开，按时长决胜能明显降低配错率。
        """
        for title, artist in cands:
            try:
                res = _lxbridge.fetch_and_save_lyric_any(
                    path, title, artist=artist,
                    encoding=config.lyric_file_format(),
                    with_translation=config.download_lyric_translation(),
                    target_duration=target_ms)
            except Exception as e:  # noqa: BLE001
                write_log(f"[歌词] 自动补充出错（{title}）：{str(e)[:80]}")
                continue
            if isinstance(res, dict) and res.get("ok") and res.get("path"):
                mt = res.get("matched") or {}
                src = mt.get("platform") or res.get("viaSource") or "-"
                write_log(f"[歌词] 自动补充成功：{os.path.basename(path)}"
                          f" ← {title}（源 {src}，{res.get('bytes') or 0} 字节）")
                self.lyric_autofilled.emit(path)
                return
        write_log(f"[歌词] 自动补充未找到：{os.path.basename(path)}"
                  f"（试过 {cands[0][0] if cands else '-'}）")

    def _on_lyric_autofilled(self, path):
        """主线程：补到的歌词若是**当前这首歌**的，就重新取一次歌词把字幕显示出来。"""
        try:
            cur = self._queue().current_audio
            if cur is None or not cur.file_path:
                return
            if os.path.normcase(os.path.abspath(cur.file_path)) != os.path.normcase(
                    os.path.abspath(path)):
                return                            # 用户已经换歌了，这份歌词留给下次
            self.reload_lyric()
        except Exception:  # noqa: BLE001
            pass

    def _music_icon_name(self, base):
        return music_icon_path(base, self.dark_mode)

    def _sync_volume_widgets(self):
        v = int(max(0, min(100, self.playlist.audio_volume)))
        self.slider_vol.blockSignals(True)
        self.slider_vol.setValue(v)
        self.slider_vol.blockSignals(False)
        self.lbl_vol.setText(f"{v}%")
        self._sync_mute_icon()

    def _sync_mute_icon(self):
        muted = bool(self.playlist.audio_mute)
        v = int(self.playlist.audio_volume)
        if muted or v <= 0:
            name = "volume_x"
        elif v <= 33:
            name = "volume"
        elif v <= 66:
            name = "volume_1"
        else:
            name = "volume_2"
        self.btn_mute.setIcon(QIcon(self._music_icon_name(name)))

    @staticmethod
    def _display_name(name, artist):
        """信息区标题怎么拼（§8.158 定的规则 + §8.181 的补丁）。

        §8.158：文件名后面带上歌手 → "文件名 - 歌手"（拿不到歌手就只显示文件名）。
        §8.181（用户实测）：本地曲常按「曲名 - 歌手」命名，这时再拼一次就重复了
        —— 用户看到的 `笑纳 - 花僮.flac - 花僮`。所以**歌手已在文件名里就不再拼**。
        抽成独立函数是为了能被探针直接钉住（它原来内联在 `_refresh` 里，测不到）。
        """
        name = name or ""
        if artist and artist not in name:
            return f"{name} - {artist}"
        return name

    def _tag_artist(self, path):
        """§8.158（用户）：读本地音频标签里的**歌手**，给信息区的"文件名 - 歌手"用。

        ⚠ 信息区是 **5Hz** 刷的，绝不能每拍都去解析标签 → **按路径缓存**，一首只读一次。
        读不到（没有 mutagen / 标签损坏 / 格式不支持）就返回空串，界面只显示文件名。
        """
        if not path:
            return ""
        cached = self._artist_cache.get(path)
        if cached is not None:
            return cached
        artist = ""
        try:
            try:
                import pic_embed
            except Exception:  # noqa: BLE001
                from core import pic_embed
            artist = str(pic_embed.read_artist(path) or "").strip()
        except Exception:  # noqa: BLE001
            artist = ""
        self._artist_cache[path] = artist
        return artist

    def _refresh(self, force_icons=False):
        """周期刷新：图标、进度、时间、信息区（曲名 + 歌词）"""
        dark = self.dark_mode
        playing = False
        try:
            playing = bool(self.engine.is_playing())
        except Exception:  # noqa: BLE001
            playing = False
        # §8.230：循环模式/当前曲都要读**引擎在放的那份队列**（切本地列表后它可能不是 live）
        q = self._queue()
        mode = q.audio_loop_mode
        key = (playing, dark, mode)
        if force_icons or self._icon_key != key:
            self._icon_key = key
            self.btn_play.setIcon(QIcon(self._music_icon_name("pause" if playing else "play")))
            self.btn_prev.setIcon(QIcon(self._music_icon_name("skip_back")))
            self.btn_stop.setIcon(QIcon(self._music_icon_name("stop")))
            self.btn_next.setIcon(QIcon(self._music_icon_name("skip_forward")))
            self.btn_loop.setIcon(QIcon(self._music_icon_name(q.loop_icon())))
            self.btn_loop.setToolTip(q.loop_label())
            self.btn_queue_compact.setIcon(QIcon(main_icon_path("list_video", dark)))
            self._sync_mute_icon()

        pos = self.engine.position()
        dur = self.engine.duration()
        item = q.current_audio
        if dur <= 0 and item is not None and item.duration:
            dur = int(item.duration * 1000)
        self.lbl_pos.setText(format_ms(pos))
        self.lbl_dur.setText(format_ms(dur))
        if dur > 0 and not self._seeking:
            self.slider.blockSignals(True)
            self.slider.setValue(int(pos / dur * 1000))
            self.slider.blockSignals(False)

        # ---- 信息区 ----
        # §8.158（用户）：文件名后面带上歌手 → "文件名 - 歌手"（拿不到歌手就只显示文件名）。
        # 在线：歌手跟着在线曲目（`play_url(artist=…)` 一路传进来的）；本地：读音频标签。
        online = bool(self.engine.is_online_playing())
        if online:
            name = self.engine.online_title() or "在线音乐"
            try:
                artist = self.engine.online_artist() or ""
            except Exception:  # noqa: BLE001
                artist = ""
        elif item is not None:
            name = item.file_name
            artist = self._tag_artist(item.file_path)
        else:
            name = "—"
            artist = ""
        # §8.181（用户）：本地曲常按「曲名 - 歌手」命名（如 `笑纳 - 花僮.flac`），
        # 再拼一次歌手就成了「笑纳 - 花僮.flac - 花僮」——**重复**。
        # ⇒ 歌手**已经在文件名里就不再拼接**（§8.158 的本意是"缺歌手信息时补上"）。
        # 扩展名照原样保留（用户："本地列表显示文件名即可，加扩展名其实也行"）。
        name = self._display_name(name, artist)
        self.info.set_file(name, playing)
        # §8.156：播放态兜底（`state_changed` 万一没接上，这拍也一定会到）——
        # 暂停/停止时歌词必须停掉补间，否则已唱边界会像电平表一样自己往前扫。
        self.info.set_lyric_playing(playing)
        # 歌词随播放进度推进（行号没变时 LyricLabel 内部不重绘，不会 5Hz 空转）
        self.info.set_lyric_position(pos)

        # §2026-09-21（用户第 2 条）：换曲 → 通知应用层解析封面。
        # 用"曲名 + 在线标志 + 本地路径"作为曲目指纹，变了才通知（_refresh 是 5Hz 跑的）。
        path = ""
        try:
            if online:
                u = self.engine.online_url() or ""
                if u and os.path.isfile(u):
                    path = u                     # 在线语义但数据源是本地缓存文件
            elif item is not None and item.file_path:
                path = item.file_path
        except Exception:  # noqa: BLE001
            path = ""
        track_key = (name, online, path)
        if track_key != getattr(self, "_track_key", None):
            self._track_key = track_key
            try:
                self.track_changed.emit(name or "", bool(online), path)
            except Exception:  # noqa: BLE001
                pass

        # 音量控件跟随（外部改了总音量时同步）
        if self.slider_vol.value() != int(self.playlist.audio_volume):
            self._sync_volume_widgets()
