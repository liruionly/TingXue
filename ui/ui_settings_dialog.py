# -*- coding: utf-8 -*-
"""设置窗口（本项目版）：六个选项卡 —— **外观设置** / **音频设置** / **音效** / **音源管理** /
**桌面歌词** / **关于**。

§8.202（用户）："设置增加选项卡『外观设置』，放置在第一个选项卡；外观设置内增加字体设置，
可设置字体、字号（自适应行距）。"


§2026-09-23：原来的第二页「可视化」已整块删除（用户："可视化功能对我来说是个鸡肋"），
代码与 `libs/projectm` 备份在 `backup/可视化/`，恢复步骤见那里的说明文档。

与 AVPlayer 的区别：
  · 去掉「输出设备」「画面设置」「快捷键」三个选项卡（依赖 router/分区/视频预处理，本项目没有）；
  · 新增「音频设置」：下载目录与音质 / 输出设备 / 歌词下载 / 缓存保留；
  · §8.171 新增「音效」：音量均衡 / 起播淡入 / 网络流缓存落盘 / 额外 mpv 选项（DSP 口子）；
  · 「音源管理」**整块原样搬运**（扫描、勾选启用、本地导入、在线导入、缓存清理、歌词默认项）；
  · 「关于」已从设置页移出（2026-11-13 用户）：改为主界面左上角图标菜单里的「关于」弹窗
    （见 `AboutDialog`）。

`音源管理` 部分刻意不做任何"顺手简化"：那块是与 Node 桥接交互最容易出问题的地带。
"""
import os
import threading

from PySide6.QtCore import Qt, Signal, QPointF, QRect, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTabWidget,
    QWidget, QCheckBox, QComboBox, QFontComboBox, QGroupBox, QSpinBox, QSlider,
    QScrollArea, QFrame, QListWidget, QListWidgetItem, QRadioButton, QButtonGroup,
    QFileDialog, QDialog, QDoubleSpinBox, QPlainTextEdit,
)
from ui_frameless_dialog import ChineseLineEdit, FramelessDialog
from ui_frameless_msgbox import FramelessMessageBox
# AUD-135：单行省略标签统一到公共控件
try:
    from ui_elide_label import ElideLabel
except ImportError:  # pragma: no cover
    from ui.ui_elide_label import ElideLabel
import config
from utils import open_folder, log_once, write_log

try:
    import autostart as _autostart
except ImportError:  # pragma: no cover
    from core import autostart as _autostart

# 音频输出设备枚举（§8.147）。QtMultimedia 缺失/初始化失败时**不炸**：下拉里只剩"系统默认"。
try:
    from PySide6.QtMultimedia import QMediaDevices
except Exception:  # noqa: BLE001  pragma: no cover
    QMediaDevices = None

# §8.147：色块宽度。原来 64px 会把 `#07C556` 这种 7 字符色号**截掉 1 个字符**（用户报的）
_COLOR_BTN_W = 84

# AUD-131：全选会一次性给每个音源起一个切换线程；限制并发，避免同时打几十个桥接请求。
_SRC_TOGGLE_SEM = threading.Semaphore(4)


def _audio_output_devices(devices=None) -> list:
    """枚举音频输出设备 → `[(显示名, 设备标识)]`。

    §2026-11-13（用户报"输出设备切换不生效"）：mpv 后端要的是它**自己的**设备名
    （`wasapi/{GUID}`），而原来的列表来自 Qt（`QAudioDevice.id()`）—— 两者对不上，
    `set_audio_device()` 只能按描述做包含匹配，匹配失败就静默退回 `auto`，看起来就是
    "切了没反应"。所以现在优先用引擎给的 `[(mpv 名, 描述)]`（`devices` 参数），
    只有拿不到时才退回 Qt 枚举（qt 后端 / 引擎未就绪）。

    归一规则抄 `core/audio_engine._dev_text()`：`id()` 是 QByteArray，不转成 str
    后面 `.strip()` 会抛 AttributeError。这里直接 `bytes(...)` 走 buffer 协议。
    """
    out = []
    if devices:
        for name, desc in devices:
            key = str(name or "").strip()
            # `auto` 由上面的"系统默认输出设备"负责；空名跳过
            if not key or key == "auto":
                continue
            if any(key == _k for _n, _k in out):
                continue
            out.append((str(desc or key), key))
        if out:
            return out
    if QMediaDevices is None:
        return out
    try:
        for d in QMediaDevices.audioOutputs():
            try:
                key = bytes(d.id()).decode("utf-8", "replace").strip()
            except Exception:  # noqa: BLE001
                key = ""
            out.append((str(d.description() or key or "未命名设备"), key))
    except Exception:  # noqa: BLE001
        return []
    return out


class _GridPicker(QWidget):
    """§8.147（用户第 7 条）：九宫格点选器（165×120）。

    用户："画一个165*120的矩形，把它分成九宫格，点击此九宫格的9个位置，
    歌词窗口就居中在此位置上。"

    自绘，不引图片资源：格子线 + 悬停格浅蓝 + 选中格亮蓝 + 每格中心一个小点
    （小点就是"窗口会居中到这里"的暗示）。格子编号**行优先**：0 1 2 / 3 4 5 / 6 7 8
    —— 与 `config.DL_GRID_DEFAULT`、`DesktopLyricWindow.apply_placement()` 同一套。
    """

    picked = Signal(int)              # 点了第几格（0~8）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(165, 120)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self._sel = int(config.DL_GRID_DEFAULT)
        self._hover = -1

    # ---- 状态 ----
    def set_selected(self, i):
        try:
            i = max(0, min(8, int(i)))
        except Exception:  # noqa: BLE001
            return
        if i != self._sel:
            self._sel = i
            self.update()

    def selected(self) -> int:
        return int(self._sel)

    def _cell_at(self, pos) -> int:
        cw = self.width() / 3.0
        ch = self.height() / 3.0
        col = max(0, min(2, int(pos.x() // cw)))
        row = max(0, min(2, int(pos.y() // ch)))
        return row * 3 + col

    # ---- 绘制 ----
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cw, ch = self.width() / 3.0, self.height() / 3.0
        for i in range(9):
            if i == self._sel:
                fill = QColor(80, 150, 255, 150)
            elif i == self._hover:
                fill = QColor(80, 150, 255, 60)
            else:
                continue
            col, row = i % 3, i // 3
            p.fillRect(QRect(int(col * cw), int(row * ch), int(cw), int(ch)), fill)
        p.setPen(QPen(QColor(150, 150, 158), 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        for k in (1, 2):
            p.drawLine(int(k * cw), 0, int(k * cw), self.height())
            p.drawLine(0, int(k * ch), self.width(), int(k * ch))
        p.setPen(QPen(QColor(120, 120, 130), 1))
        for i in range(9):
            col, row = i % 3, i // 3
            p.drawEllipse(QPointF((col + 0.5) * cw, (row + 0.5) * ch), 1.5, 1.5)
        p.end()

    # ---- 交互 ----
    def mouseMoveEvent(self, e):
        i = self._cell_at(e.position())
        if i != self._hover:
            self._hover = i
            self.update()

    def leaveEvent(self, _e):
        if self._hover != -1:
            self._hover = -1
            self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            i = self._cell_at(e.position())
            self.set_selected(i)
            self.picked.emit(i)

# 本地音频缓存（与在线音乐同款双路导入，避免同一模块被加载成两份实例）
try:
    import lx_audio_cache as _audio_cache
except ImportError:
    from core import lx_audio_cache as _audio_cache


class _ElideLabel(ElideLabel):
    """音源名/平台名过长时省略，完整文本放 tooltip（不撑宽列表项）。"""

    def __init__(self, text="", parent=None, mode=Qt.ElideRight):
        super().__init__(text, parent, mode, tooltip=True)




# §8.190（用户）：「额外 mpv 选项」的帮助文案。做成**只读但可整段复制**的文本框内容。
#
# ⚠ 模板**只列软件自己不设的选项**。为什么这么苛刻：`mpv_engine._creation_opts()` 会先摆
#   自己那一批（audio-buffer / cache-secs / gapless-audio / volume / ao / …），
#   `apply_filters()` 又在启动时**整条重设** `af` 与 `replaygain` —— 所以
#   `af=…`（滤镜）和 `replaygain=…` 写在这里**根本不会生效**，写重名的选项则会把软件的值顶掉。
#   这两条都写进帮助里说清楚，免得用户照着"旧提示"里的 `af=loudnorm` 白试一遍。
_MPV_EXTRA_HELP = """\
【这个框是干什么的】
这里写的每一行都会原样交给 libmpv —— 一行一个 key=value。
以 # 开头的行是注释、空行也忽略。

⚠ 三个必须知道的坑
1) 音频滤镜 af=… 在这里【不会生效】：软件自己的「音效」链（均衡器 / 音量均衡 / 起播淡入）
   占着 af 这个属性，启动时会把它整条重设掉。要调音请用「音效」页那几项。
   同理 replaygain=… 也被「音效」页的「音量均衡」接管。
2) 与「音频设置」「音效」页重名的选项，这里写的会【覆盖】软件自己的值
   （audio-buffer / audio-exclusive / cache-secs / demuxer-readahead-secs /
   gapless-audio / volume …）。想用软件那一套，就别在这里重复写。
3) 改了要【重启软件】才生效；写错不会崩 —— mpv 拒收那一项并忽略它，
   软件只在日志里记一笔（TingXue_Log.txt 里搜「拒收」）。

【可以直接复制的模板】复制要用的行，粘到上面的框里

# ── 采样率 / 声道 ──
audio-samplerate=48000          # 统一重采样到 48kHz；默认 0 = 跟随源采样率（不转换）
audio-channels=stereo           # 强制双声道（多声道源下混）；默认按源（auto-safe）

# ── 变速 ──
speed=1.05                      # 播放速度倍率（默认 1）
audio-pitch-correction=yes      # 变速时保持音高（默认 yes）

# ── 源码流直通（给功放/声卡；与 EQ、音量互斥）──
audio-spdif=ac3,eac3,dts        # 把 AC3/EAC3/DTS 原样直通出去（设备不支持会没声音）

# ── 网络流 / 请求头 ──
network-timeout=15              # 网络超时（秒）
demuxer-max-bytes=200MiB        # 解复用缓冲上限（越大越扛卡顿，也越吃内存）
user-agent=Mozilla/5.0          # 自定义 UA
referrer=https://y.qq.com/      # 自定义 Referer（个别平台会校验来源）

# ── 其它 ──
audio-file-auto=no              # 不自动加载同名的外挂音轨（默认 fuzzy）
"""


class _MpvExtraHelpDialog(FramelessDialog):
    """「额外 mpv 选项」的帮助窗（§8.190 用户）：说明 + 可整段复制的常用模板。

    文本框是 **`setReadOnly(True)`** —— 只读，但仍可选中、Ctrl+C、右键复制；
    另外给一个「复制全部」按钮（模板就是拿来粘贴的，让用户手拖选一长串不合理）。
    """

    def __init__(self, parent=None, dark_mode=False):
        super().__init__(parent, title="额外 mpv 选项 · 帮助",
                         min_width=560, min_height=420,
                         geometry_key="mpv_extra_help",
                         default_size=(660, 560), show_pin=False)
        self.dark_mode = bool(dark_mode)
        main = self.content_layout
        self.edit_help = QPlainTextEdit()
        self.edit_help.setObjectName("mpvHelp")
        self.edit_help.setReadOnly(True)
        self.edit_help.setPlainText(_MPV_EXTRA_HELP)
        self.edit_help.setToolTip("可以直接选中复制，或点右下角「复制全部」")
        main.addWidget(self.edit_help, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.btn_mpv_copy = QPushButton("复制全部")
        self.btn_mpv_copy.setCursor(Qt.PointingHandCursor)
        self.btn_mpv_copy.setMinimumWidth(96)
        self.btn_mpv_copy.clicked.connect(self._on_copy_all)
        row.addWidget(self.btn_mpv_copy)
        self.btn_mpv_close = QPushButton("关闭")
        self.btn_mpv_close.setCursor(Qt.PointingHandCursor)
        self.btn_mpv_close.setMinimumWidth(76)
        self.btn_mpv_close.setDefault(True)
        self.btn_mpv_close.clicked.connect(self.reject)
        row.addWidget(self.btn_mpv_close)
        main.addLayout(row)
        self._finalize_frameless()

    def _on_copy_all(self):
        """把整段帮助复制到剪贴板（按钮文案短暂变成「已复制」给个反馈）。"""
        try:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(self.edit_help.toPlainText())
            self.btn_mpv_copy.setText("已复制")
        except Exception as e:  # noqa: BLE001
            write_log(f"[设置] 复制帮助文本失败：{str(e)[:80]}")


class SettingsDialog(FramelessDialog):
    """设置窗（音频设置 + 音源管理）。"""

    # 音源管理后台线程结果投递（桥接调用为阻塞式，不能卡设置窗口）
    _src_refreshed = Signal(object)
    _src_op_done = Signal(object)
    # §2026-09-23（项②）：扫描进度 (已完成, 总数)。分批发给服务端，每批回来报一次，
    # 用信号而不是直接 setText —— 后台线程不能碰 Qt 控件。
    _src_progress = Signal(int, int)

    def __init__(self, parent=None, dark_mode=None, on_theme_change=None,
                 on_sources_reload=None, on_desktop_lyric_change=None,
                 on_audio_device_change=None, on_settings_reset=None,
                 on_audio_effects_change=None,
                 on_appearance_change=None,
                 on_theme_accent_change=None, on_background_change=None,
                 on_taskbar_lyric_mode_change=None,
                 audio_devices=None):
        """`on_sources_reload`：音源目录被热重载后要通知谁（给常驻的在线音乐面板重查用）。

        走回调而不是模块级全局信号，避免 `ui_xxx` / `ui.ui_xxx` 双份模块导致通知丢失。

        §2026-09-24（用户第 2 轮）：`on_desktop_lyric_change` —— 「桌面歌词」页改了东西后
        通知组合根把样式**立刻**套到桌面上那个窗（设置窗是模态的，用户能一边调一边看）。
        §8.147：`on_audio_device_change` —— 「音频设置」页换了输出设备后立刻切（传设备标识，
        `""` = 系统默认）。`audio_devices` 是引擎给的设备表（mpv 后端用 mpv 自己的名字，
        见 `_audio_output_devices()`）；为空则退回 Qt 枚举。
        §8.157（用户第 1 条）：`on_settings_reset` —— 「音频设置」页最下方点了「恢复默认设置」，
        配置已经删干净了，但要**把活着的窗口/引擎也拉回默认**（否则等于没重置，见
        `_on_reset_settings` 的第 ③ 步）。
        §8.171：`on_audio_effects_change` —— 「音效」页改了音量均衡/起播淡入 → 立刻让引擎
        重下发 `af` 链（这两个都体现在同一条 `af` 上，选完就能听到变化）。

        §2026-09-23：`on_visualizer_change` 这个参数随可视化功能一并删除（见
        `backup/可视化/说明文档.md`）。
        """
        super().__init__(parent, title="设置", min_width=580, min_height=430,
                         # §8.149（用户）：整体高度 640 → 670（+30px）。`default_size` 是**下限**
                         # 语义（`_restore_geometry` 里 `max(存下来的高, 默认高)`），
                         # 所以老用户存过 640 也会被顶到 670，不必清配置。
                         geometry_key="settings", default_size=(580, 670),
                         show_pin=False)      # §2026-09-21 设置窗不要「置顶」按钮
        self.dark_mode = (config.DARK_MODE_DEFAULT if dark_mode is None
                          else bool(dark_mode))
        self._on_theme_change = on_theme_change
        self._on_sources_reload = on_sources_reload
        self._on_desktop_lyric_change = on_desktop_lyric_change
        self._on_audio_device_change = on_audio_device_change
        self._audio_devices = audio_devices
        self._on_settings_reset = on_settings_reset       # §8.157 整体重置后收尾
        self._on_audio_effects_change = on_audio_effects_change   # §8.171 音效页即时生效
        # §8.202：外观页改了字体/字号 → 组合根立刻套用（落盘做延迟合并，见 `main._apply_ui_font`）
        self._on_appearance_change = on_appearance_change
        # 2.0 M5：外观页改了主题预设/自定义强调色/封面取色 → 组合根重读配置并广播
        self._on_theme_accent_change = on_theme_accent_change
        # 2026-11-22（用户）：外观页「任务栏歌词」三态切换 → 组合根立刻应用
        self._on_taskbar_lyric_mode_change = on_taskbar_lyric_mode_change
        # 2026-11-10（用户）：背景图片/背景色改动 → 组合根重刷整窗背景
        self._on_background_change = on_background_change
        # 音源管理所需状态（原实现同名）
        self._src_checks = []
        self._src_batch = None         # 全选批量切换：{"gen", "pending": set(files), "checked"}
        self._src_batch_gen = 0
        self._src_refreshed.connect(self._src_on_refreshed)
        self._src_op_done.connect(self._src_on_op_done)
        self._src_progress.connect(self._src_on_progress)
        # AUD-130：「桌面歌词」页的滑条/SpinBox 是连续信号，原来每动一格就
        # `av_load_config()` + 写 20 多个键 + fsync（拖一次不透明度滑条能写上百次）。
        # 这里用一个 120ms 的单次定时器合并落盘；动作型入口（竖排对调/重置字体/确定）
        # 仍直接走 `_dl_apply_now()`，不等定时器。
        self._dl_apply_timer = QTimer(self)
        self._dl_apply_timer.setSingleShot(True)
        self._dl_apply_timer.setInterval(120)
        self._dl_apply_timer.timeout.connect(self._dl_apply_now)

        self._tabs = QTabWidget()
        # 2026-11-13（用户）：默认字体从 12 提到 14 后，选项卡底边会压住下面内容区的
        # 顶边框（看起来像"设置区的边框被截断"）。基类 QSS 里 `QTabWidget::pane{top:-1px}`
        # 是为了让选中页签和边框贴合成一条线，字变大后这条线正好被页签盖住 ——
        # 这里只把 top 调回 0，边框完整露出来。
        self._tabs.setStyleSheet("QTabWidget::pane { top: 0px; }")
        # §8.202（用户）："设置增加选项卡『外观设置』，放置在第一个选项卡"
        self._appearance_tab = self._wrap_scroll(self._build_appearance_tab())
        self._tabs.addTab(self._appearance_tab, "外观设置")
        self._tabs.addTab(self._wrap_scroll(self._build_audio_tab()), "音频设置")
        # §8.171（用户）："一起加个『音效』设置页" —— 音量均衡 / 起播淡入 / 流缓存落盘 / DSP 口子。
        # 插在「音频设置」**右边**（同类项挨着）；EQ 不在这里（它是主窗按钮弹的独立浮窗，§8.169）。
        self._effects_tab = self._wrap_scroll(self._build_effects_tab())
        self._tabs.addTab(self._effects_tab, "音效")
        self._sources_tab = self._wrap_scroll(self._build_sources_tab())
        self._tabs.addTab(self._sources_tab, "音源管理")
        # §2026-09-24（用户第 2 轮）："另外设置中增加『桌面歌词』选项卡，可设置歌词字号、
        # 颜色、锁定、显示位置等信息。"
        self._dl_tab = self._wrap_scroll(self._build_desktop_lyric_tab())
        self._tabs.addTab(self._dl_tab, "桌面歌词")
        # 2026-11-13（用户）：设置里的「关于」选项卡删除，改为主界面图标菜单里的「关于」弹窗。
        self._tabs.currentChanged.connect(self._on_settings_tab_changed)
        self.content_layout.addWidget(self._tabs, 1)

        br = QHBoxLayout()
        br.addStretch(1)
        # §8.147（用户第 1 条）：底部的「打开下载目录」按钮**搬进**「下载目录」那一行
        # （在"浏览"右边、文字改成"打开目录"），这里不再放。
        self.btn_ok = QPushButton("确定")
        self.btn_ok.setCursor(Qt.PointingHandCursor)
        self.btn_ok.setMinimumWidth(84)
        self.btn_ok.clicked.connect(self._on_ok)
        br.addWidget(self.btn_ok)
        self.content_layout.addLayout(br)
        self._finalize_frameless()

    # ================== 外观设置（§8.202 用户） ==================
    def _build_appearance_tab(self):
        """「外观设置」页：主题（白天/黑夜）+ 字体族 + 字号。

        用户原话（§8.205）："『主题』按钮移动到设置-外观设置里，变成白天/黑夜主题的选项，
        默认设置为黑夜主题。"

        改一项**立刻生效**（设置窗是模态的，主窗口就在后面，能直接看到变化）：
        回调 → `main._apply_ui_font` → `ui_font.apply()` 重设所有带 QSS 的控件。
        落盘做**延迟合并**（§8.203 用户）：连点字号箭头时每格只套用、不写盘，停手后才写一次。
        「自适应行距」不用单独给开关：字号一变，`ui_font` 会把列表 `::item` 的行高按同一
        比例一起缩放，文字行距本身由字体度量决定。
        """
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        # ---- 主题（§8.205 用户：从标题栏搬到这里，默认黑夜；M5 加预设/取色）----
        box_theme = QGroupBox("主题")
        tv = QVBoxLayout(box_theme)
        tv.setContentsMargins(10, 8, 10, 10)
        tv.setSpacing(8)
        tl = QHBoxLayout()
        tl.setSpacing(12)
        tl.addWidget(QLabel("主题："))
        self.rb_theme_dark = QRadioButton("黑夜")
        self.rb_theme_light = QRadioButton("白天")
        self._theme_group = QButtonGroup(w)     # AUD-133：随外观页一起销毁
        self._theme_group.addButton(self.rb_theme_dark)
        self._theme_group.addButton(self.rb_theme_light)
        (self.rb_theme_dark if self.dark_mode else self.rb_theme_light).setChecked(True)
        self.rb_theme_dark.toggled.connect(
            lambda on: self._on_theme_radio(True, on))
        self.rb_theme_light.toggled.connect(
            lambda on: self._on_theme_radio(False, on))
        tl.addWidget(self.rb_theme_dark)
        tl.addWidget(self.rb_theme_light)
        tl.addStretch(1)
        tv.addLayout(tl)

        # M5：5 套预设 + 自定义强调色 + 封面取色
        ar = QHBoxLayout()
        ar.setSpacing(8)
        ar.addWidget(QLabel("强调色："))
        self._preset_btns = {}
        for pid, name in (("blue", "默认蓝"), ("green", "墨绿"),
                          ("orange", "暖橙"), ("violet", "紫罗兰"),
                          ("gray", "中性灰")):
            b = QPushButton()
            b.setFixedSize(22, 22)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(name)
            b.setProperty("preset", pid)
            b.clicked.connect(lambda _c=False, p=pid: self._on_preset_clicked(p))
            self._preset_btns[pid] = b
            ar.addWidget(b)
        self.btn_accent_custom = QPushButton("自定义…")
        self.btn_accent_custom.setCursor(Qt.PointingHandCursor)
        self.btn_accent_custom.setToolTip("选一个自定义强调色（覆盖预设）")
        self.btn_accent_custom.clicked.connect(self._pick_accent)
        ar.addWidget(self.btn_accent_custom)
        self.btn_accent_default = QPushButton("跟随预设")
        self.btn_accent_default.setCursor(Qt.PointingHandCursor)
        self.btn_accent_default.setToolTip("清除自定义色，恢复使用所选预设")
        self.btn_accent_default.clicked.connect(self._reset_accent)
        ar.addWidget(self.btn_accent_default)
        ar.addStretch(1)
        tv.addLayout(ar)

        cr = QHBoxLayout()
        cr.setSpacing(8)
        self.cb_cover_tint = QCheckBox("封面取色（播放条低饱和氛围）")
        self.cb_cover_tint.setChecked(bool(config.cover_tint()))
        self.cb_cover_tint.setToolTip("用当前封面主色给播放条铺一层低饱和渐变")
        self.cb_cover_tint.toggled.connect(self._on_cover_tint_toggled)
        cr.addWidget(self.cb_cover_tint)
        cr.addStretch(1)
        tv.addLayout(cr)

        # 2026-11-10（用户）：整窗背景 —— 图片开关 + 白天/黑夜两套兜底背景色
        bgr = QHBoxLayout()
        bgr.setSpacing(8)
        self.cb_bg_image = QCheckBox("背景图片（四平台封面轮流，整窗模糊底）")
        self.cb_bg_image.setChecked(bool(config.bg_image_enabled()))
        self.cb_bg_image.setToolTip("开启后标题栏/侧栏/所有主页面共用一张模糊背景；\n"
                                    "关闭则使用下面的背景色")
        self.cb_bg_image.toggled.connect(self._on_bg_image_toggled)
        bgr.addWidget(self.cb_bg_image)
        bgr.addStretch(1)
        tv.addLayout(bgr)

        bcr = QHBoxLayout()
        bcr.setSpacing(8)
        bcr.addWidget(QLabel("背景色："))
        bcr.addWidget(QLabel("白天"))
        self.btn_bg_light = QPushButton()
        self.btn_bg_light.setFixedSize(_COLOR_BTN_W, 24)
        self.btn_bg_light.setCursor(Qt.PointingHandCursor)
        self.btn_bg_light.clicked.connect(lambda: self._pick_bg_color(False))
        bcr.addWidget(self.btn_bg_light)
        bcr.addSpacing(10)
        bcr.addWidget(QLabel("黑夜"))
        self.btn_bg_dark = QPushButton()
        self.btn_bg_dark.setFixedSize(_COLOR_BTN_W, 24)
        self.btn_bg_dark.setCursor(Qt.PointingHandCursor)
        self.btn_bg_dark.clicked.connect(lambda: self._pick_bg_color(True))
        bcr.addWidget(self.btn_bg_dark)
        self.btn_bg_default = QPushButton("恢复默认")
        self.btn_bg_default.setCursor(Qt.PointingHandCursor)
        self.btn_bg_default.setToolTip("白天 / 黑夜背景色都恢复成默认值")
        self.btn_bg_default.clicked.connect(self._reset_bg_colors)
        bcr.addWidget(self.btn_bg_default)
        bcr.addStretch(1)
        tv.addLayout(bcr)

        self.lbl_bg_hint = QLabel("背景图片开启时，背景色只在图片取不到时兜底；未自定义时跟随主题染色")
        self.lbl_bg_hint.setStyleSheet("color:#8a8a8a; font-size:11px;")
        tv.addWidget(self.lbl_bg_hint)
        lay.addWidget(box_theme)

        box = QGroupBox("字体")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(10, 8, 10, 10)
        bl.setSpacing(10)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("字体："))
        self.cb_ui_font = QComboBox()
        self.cb_ui_font.setMinimumWidth(240)
        # 第一项 = 跟随系统默认（数据 `""`，与 `config.ui_font_family()` 的默认口径一致）
        self.cb_ui_font.addItem("系统默认字体", "")
        try:
            for _fam in QFontDatabase.families():
                if _fam:
                    self.cb_ui_font.addItem(_fam, _fam)
        except Exception:  # noqa: BLE001
            pass
        _fi = self.cb_ui_font.findData(config.ui_font_family())
        self.cb_ui_font.setCurrentIndex(_fi if _fi >= 0 else 0)
        self.cb_ui_font.setToolTip("只影响界面文字，不改歌词字体（歌词字号在「桌面歌词」页）")
        row.addWidget(self.cb_ui_font, 1)
        bl.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("字号："))
        self.sp_ui_font = QSpinBox()
        self.sp_ui_font.setRange(config.UI_FONT_SIZE_MIN, config.UI_FONT_SIZE_MAX)
        self.sp_ui_font.setValue(config.ui_font_size())
        self.sp_ui_font.setFixedWidth(76)
        self.sp_ui_font.setSuffix(" px")
        self.sp_ui_font.setToolTip("界面基准字号（默认 %d px）。列表行高会按同一比例自动调整"
                                   % config.UI_FONT_SIZE_DEFAULT)
        row2.addWidget(self.sp_ui_font)
        # §8.203（用户）："在「字号」的右侧增加字号预览，文本：听雪抛尘入梦乡"。
        # 用**显式 QFont**（像素字号）画，**不写 QSS font-size** —— 否则会被 `ui_font`
        # 的等比缩放再乘一遍，预览就不是"所选字号"了。
        row2.addSpacing(4)
        self.lbl_ui_font_preview = QLabel("听雪抛尘入梦乡")
        row2.addWidget(self.lbl_ui_font_preview)
        row2.addStretch(1)
        bl.addLayout(row2)

        lay.addWidget(box)

        # ---- 任务栏歌词（2026-11-22 用户）----
        box_tb = QGroupBox("任务栏歌词")
        tbl = QVBoxLayout(box_tb)
        tbl.setContentsMargins(10, 8, 10, 10)
        tbl.setSpacing(6)
        row_tb = QHBoxLayout()
        row_tb.setSpacing(8)
        row_tb.addWidget(QLabel("显示方式："))
        self.cb_tb_lyric = QComboBox()
        for _key in ("minimized", "always", "off"):
            self.cb_tb_lyric.addItem(
                config.TASKBAR_LYRIC_MODE_LABELS.get(_key, _key), _key)
        _ti = self.cb_tb_lyric.findData(config.taskbar_lyric_mode())
        self.cb_tb_lyric.setCurrentIndex(_ti if _ti >= 0 else 0)
        self.cb_tb_lyric.setToolTip("任务栏歌词与播放控件的显示时机：\n"
                                    "最小化时打开 / 始终打开 / 关闭")
        self.cb_tb_lyric.currentIndexChanged.connect(self._on_taskbar_lyric_mode)
        row_tb.addWidget(self.cb_tb_lyric, 1)
        tbl.addLayout(row_tb)
        lay.addWidget(box_tb)

        # 2026-11-30（用户）：开机自启 —— 放在外观设置最下方，默认不勾；仅打包版可用。
        self.cb_autostart = QCheckBox("开机自动启动听雪")
        self.cb_autostart.setCursor(Qt.PointingHandCursor)
        _auto_ok = bool(_autostart is not None and _autostart.available())
        try:
            self.cb_autostart.setChecked(bool(_auto_ok and _autostart.is_enabled()))
        except Exception:  # noqa: BLE001
            self.cb_autostart.setChecked(False)
        if not _auto_ok:
            self.cb_autostart.setEnabled(False)
            self.cb_autostart.setToolTip("仅打包版可用：开发环境没有固定的 exe 路径")
        self.cb_autostart.toggled.connect(self._on_autostart_toggled)
        lay.addWidget(self.cb_autostart)
        _auto_hint = QLabel("登录 Windows 后自动启动听雪（当前用户，不需要管理员权限）")
        _auto_hint.setStyleSheet("color:#8a8a8a; font-size:11px;")
        lay.addWidget(_auto_hint)

        lay.addStretch(1)

        self._sync_ui_font_preview()
        self._sync_accent_btns()
        self._sync_bg_btns()
        self.cb_ui_font.currentIndexChanged.connect(self._on_ui_font_changed)
        self.sp_ui_font.valueChanged.connect(self._on_ui_font_changed)
        return w

    # ---------------------------------------------------------------- 主题预设 / 取色（M5）
    def _theme_preset_color(self, pid):
        try:
            from core import theme as _theme
            return _theme.accent_of(pid, self.dark_mode)
        except Exception:  # noqa: BLE001
            return "#4FC3F7"

    def _sync_accent_btns(self):
        """色块按钮：底色 = 该预设的当前明暗档色；当前预设加粗描边。"""
        cur = config.theme_preset()
        custom = config.theme_accent()
        for pid, b in getattr(self, "_preset_btns", {}).items():
            c = self._theme_preset_color(pid)
            border = (f"2px solid {custom or c}" if pid == cur
                      else "1px solid #8a8a8a")
            b.setStyleSheet(
                f"QPushButton {{ background:{c}; border:{border}; border-radius:3px; }}"
                "QPushButton:hover { border:2px solid #4fc3f7; }")
        try:
            if custom:
                self.btn_accent_custom.setToolTip(f"当前自定义色：{custom}")
            else:
                self.btn_accent_custom.setToolTip("选一个自定义强调色（覆盖预设）")
        except Exception:  # noqa: BLE001
            pass

    def _notify_theme_accent(self):
        cb = getattr(self, "_on_theme_accent_change", None)
        if cb is None:
            return
        try:
            cb()
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 主题强调色应用失败（界面保持原样）：{str(e)[:100]}")

    def _on_preset_clicked(self, pid):
        try:
            config.save_theme_preset(pid)
            config.save_theme_accent("")
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 主题预设落盘失败：{str(e)[:80]}")
        self._sync_accent_btns()
        self._notify_theme_accent()

    def _pick_accent(self):
        from ui_color_dialog import FramelessColorDialog
        cur = config.theme_accent() or self._theme_preset_color(config.theme_preset())
        c = FramelessColorDialog.get_color(self, QColor(cur), "选择强调色")
        if c is None:
            return
        try:
            config.save_theme_accent(c.name())
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 自定义强调色落盘失败：{str(e)[:80]}")
        self._sync_accent_btns()
        self._notify_theme_accent()

    def _reset_accent(self):
        try:
            config.save_theme_accent("")
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 清除自定义强调色失败：{str(e)[:80]}")
        self._sync_accent_btns()
        self._notify_theme_accent()

    def _on_cover_tint_toggled(self, on):
        try:
            config.save_cover_tint(bool(on))
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 封面取色开关落盘失败：{str(e)[:80]}")

    def _on_autostart_toggled(self, on):
        """写/删 HKCU Run 启动项；失败时把勾选框回滚到真实状态。"""
        if _autostart is None:
            return
        try:
            _autostart.set_enabled(bool(on))
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 开机自启设置失败：{str(e)[:100]}")
            try:
                self.cb_autostart.blockSignals(True)
                self.cb_autostart.setChecked(bool(_autostart.is_enabled()))
                self.cb_autostart.blockSignals(False)
            except Exception:  # noqa: BLE001
                pass
        self._notify_theme_accent()

    # ---------------------------------------------------------------- 背景（2026-11-10 用户）
    def _sync_bg_btns(self):
        on = bool(config.bg_image_enabled())
        self.cb_bg_image.blockSignals(True)
        self.cb_bg_image.setChecked(on)
        self.cb_bg_image.blockSignals(False)
        self._paint_swatch(self.btn_bg_light, config.bg_color(False))
        self._paint_swatch(self.btn_bg_dark, config.bg_color(True))
        tip = ("背景图片开启：此色仅在图片取不到时兜底\n未自定义时跟随主题染色；关闭图片后直接生效"
               if on else "当前生效（背景图片已关闭）")
        for b in (self.btn_bg_light, self.btn_bg_dark):
            b.setToolTip(tip)
            # 用户口径："启用背景图片时背景色不生效" —— 直接置灰，避免误以为能同时生效
            b.setEnabled(not on)

    def _notify_background(self):
        cb = getattr(self, "_on_background_change", None)
        if cb is None:
            return
        try:
            cb()
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 背景设置应用失败（界面保持原样）：{str(e)[:100]}")

    def _on_bg_image_toggled(self, on):
        try:
            config.save_bg_image_enabled(bool(on))
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 背景图片开关落盘失败：{str(e)[:80]}")
        self._sync_bg_btns()
        self._notify_background()

    def _pick_bg_color(self, dark):
        from ui_color_dialog import FramelessColorDialog
        cur = config.bg_color(bool(dark))
        c = FramelessColorDialog.get_color(
            self, QColor(cur), "选择黑夜背景色" if dark else "选择白天背景色")
        if c is None:
            return
        try:
            config.save_bg_color(bool(dark), c.name())
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 背景色落盘失败：{str(e)[:80]}")
        self._sync_bg_btns()
        self._notify_background()

    def _reset_bg_colors(self):
        try:
            # 删键而不是写默认值：空 = 跟随主题（默认底色 + 强调色染色）
            config.clear_bg_color(False)
            config.clear_bg_color(True)
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 背景色恢复默认失败：{str(e)[:80]}")
        self._sync_bg_btns()
        self._notify_background()

    @staticmethod
    def _paint_swatch(btn, hexv, text=None, fs=11):
        """色块按钮：底色=颜色，文字=色号（或指定文案）。

        `fs` 是原始 QSS 字号（`ui_font` 会按当前界面字号再缩放）；「无渐变」这类中文
        文案比色号长，调用方可以单独调小一档，避免被按钮宽度截断。
        """
        c = QColor(hexv)
        lum = (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000.0
        fg = "#202020" if lum > 140 else "#f0f0f0"
        btn.setText(text if text is not None else hexv.upper())
        btn.setStyleSheet(
            f"QPushButton {{ background:{hexv}; color:{fg}; border:1px solid #9a9a9a;"
            f" border-radius:4px; font-size:{int(fs)}px; }}")

    def _sync_ui_font_preview(self):
        """字号预览跟着当前字体族/字号走（1:1 像素，不参与 `ui_font` 的 QSS 缩放）。"""
        try:
            _fam = str(self.cb_ui_font.currentData() or "")
            f = QFont(self.font())          # 以当前界面字体为底（跟随系统时就是它）
            if _fam:
                f.setFamily(_fam)
            f.setPixelSize(int(self.sp_ui_font.value()))
            self.lbl_ui_font_preview.setFont(f)
        except Exception:  # noqa: BLE001
            pass

    def _on_ui_font_changed(self, *_):
        """字体/字号变了 → 交给组合根立刻套用（落盘由组合根延迟合并，**异常都不影响设置窗**）。"""
        cb = getattr(self, "_on_appearance_change", None)
        if cb is not None:
            try:
                cb(str(self.cb_ui_font.currentData() or ""), int(self.sp_ui_font.value()))
            except Exception as e:  # noqa: BLE001
                write_log(f"[外观] 字体应用失败（界面保持原样）：{str(e)[:100]}")
        # 预览**在套用之后**同步：选「系统默认字体」时要把预览也拉回默认族，
        # 而默认族是套用后应用字体里的那一个。
        self._sync_ui_font_preview()

    def _on_taskbar_lyric_mode(self, *_):
        """2026-11-22（用户）：任务栏歌词三态（最小化时 / 始终 / 关闭）。"""
        mode = str(self.cb_tb_lyric.currentData()
                   or config.TASKBAR_LYRIC_MODE_DEFAULT)
        try:
            cfg = config.av_load_config()
            cfg["taskbar_lyric_mode"] = mode
            config.av_save_config(cfg)
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 任务栏歌词模式落盘失败：{str(e)[:80]}")
        cb = getattr(self, "_on_taskbar_lyric_mode_change", None)
        if cb is not None:
            try:
                cb(mode)
            except Exception as e:  # noqa: BLE001
                write_log(f"[外观] 任务栏歌词模式应用失败：{str(e)[:80]}")

    def _on_theme_radio(self, dark, checked):
        """§8.205：外观页选了白天/黑夜 → 本窗先换装，再让组合根广播三窗并落盘。"""
        if not checked:
            return
        self.dark_mode = bool(dark)
        try:
            self._dlg_last_theme = None       # 逼 `_apply_theme()` 重刷一次
            self._apply_theme()
            self._sync_accent_btns()          # 预设色块按明/暗档换一档
        except Exception as e:  # noqa: BLE001
            write_log(f"[外观] 设置窗主题刷新失败：{str(e)[:100]}")
        if self._on_theme_change is not None:
            try:
                self._on_theme_change(bool(dark))
            except Exception as e:  # noqa: BLE001
                write_log(f"[外观] 主题切换失败：{str(e)[:100]}")

    # ================== 桌面歌词（§2026-09-24 用户第 2 轮） ==================
    def _build_desktop_lyric_tab(self):
        """「桌面歌词」页：字号 / 颜色 / 描边 / 不透明度 / 显示位置 / 锁定 / 置顶 / 暂停隐藏。

        用户原话："另外设置中增加『桌面歌词』选项卡，可设置歌词字号、颜色、锁定、
        显示位置等信息。字号初始默认先设置为48，看到实际效果再调整。"

        每一项改完**立刻**生效并落盘（`_dl_apply`）—— 设置窗是模态的，桌面歌词窗就浮在
        后面，用户能一边拖滑块一边看效果；不用"改了再点确定再看"。
        """
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        st = config.desktop_lyric_style()
        self._dl_color_played = st["color_played"]
        self._dl_color_unplayed = st["color_unplayed"]
        self._dl_color_outline = st["outline_color"]     # §8.140

        box = QGroupBox("桌面歌词")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(10, 8, 10, 10)
        bl.setSpacing(8)

        self.cb_dl_on = QCheckBox("启用桌面歌词（等同播放器窗口曲名右侧的「词」按钮）")
        self.cb_dl_on.setCursor(Qt.PointingHandCursor)
        bl.addWidget(self.cb_dl_on)

        # ---- 字号 + 行距 ----
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("字号："))
        self.sp_dl_font = QSpinBox()
        # §8.148（用户）：上限 120 → **240**（高分屏 120 有时仍嫌小）。上下限读配置常量。
        self.sp_dl_font.setRange(config.DL_FONT_SIZE_MIN, config.DL_FONT_SIZE_MAX)
        self.sp_dl_font.setFixedWidth(76)
        self.sp_dl_font.setToolTip(f"桌面歌词的字号（像素）。默认 {config.DL_FONT_SIZE_DEFAULT}"
                                   f"（用户实测这个尺寸最合适）；"
                                   f"上限 {config.DL_FONT_SIZE_MAX}（高分屏用）")
        row.addWidget(self.sp_dl_font)
        row.addSpacing(12)
        row.addWidget(QLabel("行距："))
        self.sp_dl_gap = QSpinBox()
        self.sp_dl_gap.setRange(0, 60)
        self.sp_dl_gap.setFixedWidth(64)
        self.sp_dl_gap.setToolTip("行与行之间的空隙（像素）。默认 15；"
                                  "拉大更疏朗，调到 0 就紧挨着")
        row.addWidget(self.sp_dl_gap)
        # §8.187（用户）：行数 —— 放在行距项的后面
        row.addSpacing(12)
        row.addWidget(QLabel("行数："))
        self.cb_dl_lines = QComboBox()
        self.cb_dl_lines.setFixedWidth(72)
        self.cb_dl_lines.setToolTip("歌词窗口**显示几行**：\n"
                                    "· 3 行：当前句 + 上下各一句（＝原来的自动尺寸行数）；\n"
                                    "· 2 行：当前句 + 即将播放的下一句；\n"
                                    "· 1 行：只显示当前播放的这一句。\n"
                                    "「自动尺寸」开着时窗口按「N 行 × 16 汉字」整体重算；\n"
                                    "关着时只把窗口那一侧调成 N 行（另一侧保留你拖出来的值）。")
        self.cb_dl_lines.addItem("3 行", 3)
        self.cb_dl_lines.addItem("2 行", 2)
        self.cb_dl_lines.addItem("1 行", 1)
        row.addWidget(self.cb_dl_lines)
        row.addStretch(1)
        bl.addLayout(row)

        # ---- §8.187（用户）：歌词**在窗口里**的位置 —— 放在行数的后面 ----
        larow = QHBoxLayout()
        larow.setSpacing(8)
        larow.addWidget(QLabel("歌词位置："))
        self.cb_dl_lyric_align = QComboBox()
        self.cb_dl_lyric_align.setFixedWidth(96)
        self.cb_dl_lyric_align.setToolTip(
            "歌词**在窗口里**的位置（与下面「显示位置」＝窗口在九宫格里的位置不是一回事）：\n"
            "· 居中：当前句在窗口正中（默认）；\n"
            "· 居上 / 居右：横排时当前句贴窗口**顶部**、竖排时贴**右侧**。")
        larow.addWidget(self.cb_dl_lyric_align)
        larow.addStretch(1)
        bl.addLayout(larow)

        # ---- 字体 + 粗体 / 倾斜（§8.133 用户第 2 条 + §8.138）----
        frow = QHBoxLayout()
        frow.setSpacing(8)
        frow.addWidget(QLabel("字体："))
        self.cb_dl_font = QFontComboBox()
        # §8.138（用户）："减小字体下拉框的长度，右侧增加粗体和倾斜勾选项"
        self.cb_dl_font.setFixedWidth(150)
        self.cb_dl_font.setToolTip("歌词字体。默认「微软雅黑」；换字体后行高/换行会跟着重算")
        frow.addWidget(self.cb_dl_font)
        frow.addSpacing(12)
        self.cb_dl_bold = QCheckBox("粗体")
        self.cb_dl_bold.setCursor(Qt.PointingHandCursor)
        self.cb_dl_bold.setToolTip("歌词加粗（默认开 —— 洛雪 isFontWeightLine 默认开）")
        frow.addWidget(self.cb_dl_bold)
        self.cb_dl_italic = QCheckBox("倾斜")
        self.cb_dl_italic.setCursor(Qt.PointingHandCursor)
        self.cb_dl_italic.setToolTip("歌词倾斜（默认关）")
        frow.addWidget(self.cb_dl_italic)
        frow.addStretch(1)
        bl.addLayout(frow)

        # ---- 歌词不透明度：两档**并到一行**（§8.147 用户：①"整体不透明度"取消
        #      ②"正在播放"/"未播放"放同一行、各自后面跟一条百分比条）----
        oprow = QHBoxLayout()
        oprow.setSpacing(6)
        oprow.addWidget(QLabel("歌词不透明度："))
        oprow.addWidget(QLabel("正在播放"))
        self.sl_dl_op_played = QSlider(Qt.Horizontal)
        self.sl_dl_op_played.setRange(5, 100)
        self.sl_dl_op_played.setFixedWidth(118)
        self.sl_dl_op_played.setToolTip("当前这一句的不透明度（默认 70%）")
        oprow.addWidget(self.sl_dl_op_played)
        self.lbl_dl_op_played = QLabel("")
        # §8.149（用户："「正在播放」和「未播放」之间的间距过大了"）：原来这里有两个坑，
        # 实测加起来是 30px 的空档 ——
        #   ① 标签 `setFixedWidth(40)` 而文字（"70%"/"100%"）只有 26~30px，**左对齐** →
        #      文字右边白留 14px；
        #   ② 后面又 `addSpacing(10)`。
        # 现在：宽度收到 36 并**居中**（留白对半分、数字变化也不会左右跳），`addSpacing` 删掉。
        self.lbl_dl_op_played.setFixedWidth(36)
        self.lbl_dl_op_played.setAlignment(Qt.AlignCenter)
        oprow.addWidget(self.lbl_dl_op_played)
        oprow.addWidget(QLabel("未播放"))
        self.sl_dl_op_unplayed = QSlider(Qt.Horizontal)
        self.sl_dl_op_unplayed.setRange(5, 100)
        self.sl_dl_op_unplayed.setFixedWidth(118)
        self.sl_dl_op_unplayed.setToolTip("其它句的不透明度（默认 40%）")
        oprow.addWidget(self.sl_dl_op_unplayed)
        self.lbl_dl_op_unplayed = QLabel("")
        self.lbl_dl_op_unplayed.setFixedWidth(36)
        self.lbl_dl_op_unplayed.setAlignment(Qt.AlignCenter)
        oprow.addWidget(self.lbl_dl_op_unplayed)
        oprow.addStretch(1)
        bl.addLayout(oprow)

        # ---- 颜色：已唱 / 未唱 **并到一行**（§8.147 用户第 3 条）----
        # 色块宽度从 64 加到 84：`#07C556` 这种色号文本原来会被**截掉 1 个字符**
        # （用户报的），三个色块（含描边色）一起加宽。
        crow = QHBoxLayout()
        crow.setSpacing(8)
        crow.addWidget(QLabel("已唱颜色："))
        self.btn_dl_c_played = QPushButton()
        self.btn_dl_c_played.setFixedSize(_COLOR_BTN_W, 24)
        self.btn_dl_c_played.setCursor(Qt.PointingHandCursor)
        self.btn_dl_c_played.setToolTip("当前这一句的颜色（默认天蓝 #4FC3F7，与本软件主色一致）")
        self.btn_dl_c_played.clicked.connect(lambda: self._dl_pick_color("played"))
        crow.addWidget(self.btn_dl_c_played)
        crow.addSpacing(12)
        crow.addWidget(QLabel("未唱颜色："))
        self.btn_dl_c_unplayed = QPushButton()
        self.btn_dl_c_unplayed.setFixedSize(_COLOR_BTN_W, 24)
        self.btn_dl_c_unplayed.setCursor(Qt.PointingHandCursor)
        self.btn_dl_c_unplayed.setToolTip("其它行的颜色（默认白）")
        self.btn_dl_c_unplayed.clicked.connect(lambda: self._dl_pick_color("unplayed"))
        crow.addWidget(self.btn_dl_c_unplayed)
        crow.addStretch(1)
        bl.addLayout(crow)

        # ---- 描边 / 描边色 / 粗细：**单独一行**（§8.147 用户第 4 条："已经出边界了"，
        #      放到"已唱颜色"下面）----
        wrow = QHBoxLayout()
        wrow.setSpacing(8)
        self.cb_dl_outline = QCheckBox("描边")
        self.cb_dl_outline.setCursor(Qt.PointingHandCursor)
        self.cb_dl_outline.setToolTip("给歌词加一圈描边，浅色壁纸上也读得清")
        wrow.addWidget(self.cb_dl_outline)
        # §8.140（用户："描边颜色确实需要实施"）：描边色可配（原来写死黑）
        self.btn_dl_c_outline = QPushButton()
        self.btn_dl_c_outline.setFixedSize(_COLOR_BTN_W, 24)
        self.btn_dl_c_outline.setCursor(Qt.PointingHandCursor)
        self.btn_dl_c_outline.setToolTip("描边颜色（默认黑，半透明叠加；深色壁纸可换浅色）")
        self.btn_dl_c_outline.clicked.connect(lambda: self._dl_pick_color("outline"))
        wrow.addWidget(self.btn_dl_c_outline)
        # §8.141（用户："描边是多少？太粗了吧，整个字都变颜色了，应该可以设置"）：
        # 描边**粗细**独立可调（px，0 = 不描边）。旧版是"字号 × 0.04"的比例 —— 字号越大
        # 描边越粗（用户就是这么觉得太粗的）；现在改成固定像素，与字号解耦。
        wrow.addSpacing(6)
        wrow.addWidget(QLabel("粗细："))
        self.sp_dl_outline_w = QSpinBox()
        self.sp_dl_outline_w.setRange(0, config.DL_OUTLINE_WIDTH_MAX)
        self.sp_dl_outline_w.setFixedWidth(56)
        self.sp_dl_outline_w.setSuffix(" px")
        self.sp_dl_outline_w.setToolTip("描边粗细（像素）：0 = 不描边。\n"
                                        "旧版是按「字号×0.04」自动算的，字号调大描边就跟着变粗；"
                                        "现在固定成这个值，不再随字号变")
        wrow.addWidget(self.sp_dl_outline_w)
        wrow.addStretch(1)
        bl.addLayout(wrow)

        # ---- §8.147（用户第 7 条）：九宫格点选（窗口"居中"到哪一格）----
        gridrow = QHBoxLayout()
        gridrow.setSpacing(10)
        self.grid_dl = _GridPicker()
        self.grid_dl.picked.connect(self._dl_pick_grid)
        gridrow.addWidget(self.grid_dl)
        grid_hint = QLabel("点九宫格：歌词窗口**居中**在那一格。\n"
                           "右边「显示位置」是在这一格里再对位。")
        grid_hint.setStyleSheet("color:#8a8a92;")
        gridrow.addWidget(grid_hint)
        gridrow.addStretch(1)
        bl.addLayout(gridrow)

        # ---- 显示位置（§8.147：**只管窗口位置**，不再管"当前句在窗内哪"）+ 竖排 + 错位 ----
        prow = QHBoxLayout()
        prow.setSpacing(8)
        prow.addWidget(QLabel("显示位置："))
        self.cb_dl_align = QComboBox()
        # 三档的**文案**由 `_dl_fill_align_combo()` 按竖排/横排填（数据值恒为 center/top/bottom）
        self.cb_dl_align.setFixedWidth(118)
        self.cb_dl_align.setToolTip("窗口在**所选九宫格格子里**的位置：\n"
                                    "· 横排：居中 / 贴格子顶 / 贴格子底；\n"
                                    "· 竖排：居中 / 贴格子右 / 贴格子左。\n"
                                    "（上面「歌词位置」管的是歌词在窗口里居中还是靠边）")
        prow.addWidget(self.cb_dl_align)
        # §8.142（用户第 2 轮）：竖排 + 错位显示
        self.cb_dl_vertical = QCheckBox("竖排")
        self.cb_dl_vertical.setCursor(Qt.PointingHandCursor)
        self.cb_dl_vertical.setToolTip("歌词竖着排：按古书习惯**从右往左**，一句歌词 = 一列或几列，\n"
                                       "一个字一个字往下堆（字保持正立）。\n"
                                       "窗口拉**高**一点才能一列多放几个字，拉**宽**一点能多看到几列")
        prow.addWidget(self.cb_dl_vertical)
        self.cb_dl_stagger = QCheckBox("错位显示")
        self.cb_dl_stagger.setCursor(Qt.PointingHandCursor)
        self.cb_dl_stagger.setToolTip("逐句**跨轴**交替：\n"
                                      "· 横排：一句居左、下一句居右；\n"
                                      "· 竖排：一句居上、下一句居下")
        prow.addWidget(self.cb_dl_stagger)
        # §8.158（用户）：自动尺寸 —— 改字号时窗口跟着变（3 行 × 16 个汉字，上限=屏幕）
        self.cb_dl_auto_size = QCheckBox("自动尺寸")
        self.cb_dl_auto_size.setCursor(Qt.PointingHandCursor)
        self.cb_dl_auto_size.setToolTip(
            f"调字号时窗口尺寸跟着字号变：基准 **「行数」行 × {config.DL_AUTO_CHARS} 个汉字**"
            "（竖排照旧长宽对调）。\n"
            "上限 = 所在屏幕的可用区（字号调得很大也不会顶出屏幕）。\n"
            "关掉之后窗口尺寸只由你手动拖动 /「重置字体」决定。")
        prow.addWidget(self.cb_dl_auto_size)
        prow.addStretch(1)
        bl.addLayout(prow)

        # ---- §8.147（用户第 8 条）：输出到哪块屏 ----
        srow = QHBoxLayout()
        srow.setSpacing(8)
        srow.addWidget(QLabel("显示屏："))
        self.cb_dl_screen = QComboBox()
        self.cb_dl_screen.setMinimumWidth(260)
        self.cb_dl_screen.setToolTip("歌词窗口输出到哪块显示器上（多屏时用）；\n"
                                     "换屏后窗口会按当前九宫格重新落位")
        srow.addWidget(self.cb_dl_screen)
        srow.addStretch(1)
        bl.addLayout(srow)

        rrow = QHBoxLayout()
        rrow.setSpacing(12)
        # §8.147（用户第 5 条）：说明改成"（鼠标穿透）"就够，原来那句太累赘
        self.cb_dl_lock = QCheckBox("锁定（鼠标穿透）")
        self.cb_dl_lock.setCursor(Qt.PointingHandCursor)
        self.cb_dl_lock.setToolTip("也可以直接**右键**播放器窗曲名右侧的「词」按钮来切换")
        rrow.addWidget(self.cb_dl_lock)
        self.cb_dl_top = QCheckBox("总在最前")
        self.cb_dl_top.setCursor(Qt.PointingHandCursor)
        rrow.addWidget(self.cb_dl_top)
        self.cb_dl_pause = QCheckBox("暂停时淡出")
        self.cb_dl_pause.setCursor(Qt.PointingHandCursor)
        rrow.addWidget(self.cb_dl_pause)
        # §8.140（用户："逐字卡拉OK是必做的"）
        self.cb_dl_karaoke = QCheckBox("逐字填充")
        self.cb_dl_karaoke.setCursor(Qt.PointingHandCursor)
        self.cb_dl_karaoke.setToolTip("当前句按时间逐字填色（卡拉 OK）。\n"
                                      "没有逐字时间戳的歌词按「本句 → 下一句」的时长估算")
        rrow.addWidget(self.cb_dl_karaoke)
        rrow.addStretch(1)
        bl.addLayout(rrow)

        # ---- 位置与大小（§8.147 用户第 6 条：**拆成两个**按钮）----
        grow = QHBoxLayout()
        grow.setSpacing(8)
        btn_reset_pos = QPushButton("重置位置")
        btn_reset_pos.setCursor(Qt.PointingHandCursor)
        btn_reset_pos.setToolTip("回到**屏幕中间下部居中**（= 九宫格下排中间那格）")
        btn_reset_pos.clicked.connect(self._dl_reset_position)
        grow.addWidget(btn_reset_pos)
        btn_reset_size = QPushButton("重置字体")
        btn_reset_size.setCursor(Qt.PointingHandCursor)
        btn_reset_size.setToolTip("恢复桌面歌词的**默认字体与配色**：字号 / 字体 / 粗体 / 斜体 /\n"
                                  "行距 / 行数 / 歌词位置 / 已唱色 / 未唱色 / 描边（开关·颜色·粗细） /\n"
                                  "不透明度，并把窗口缩回当前字号下的默认尺寸（字号 36 时就是 620×256）")
        btn_reset_size.clicked.connect(self._dl_reset_font)
        grow.addWidget(btn_reset_size)
        grow.addStretch(1)
        bl.addLayout(grow)

        # §8.149（用户）：原来的「窗口操作：拖空白处=移动窗口；……」那行长提示**删掉** ——
        # 它占两行却没人看（这些都是常识操作），删掉后腾出的高度还给窗口本身（见
        # `default_size` 的 +30px）。工具条上各按钮本来就有 tooltip，不必在这儿再列一遍。
        lay.addWidget(box)
        lay.addStretch(1)

        # ---- 回填（读配置失败也不能让设置窗打不开）----
        try:
            self.cb_dl_on.setChecked(bool(config.desktop_lyric_enabled()))
            self.sp_dl_font.setValue(int(st["font_size"]))
            self.sp_dl_gap.setValue(int(st["line_gap"]))
            # §8.147：整体不透明度那一档的 UI 已取消，这里不再回填（配置键 `dl_opacity`
            # 与画布里的乘法都保留，只是没有入口去改它了）
            self.sl_dl_op_played.setValue(int(st["opacity_played"]))
            self.sl_dl_op_unplayed.setValue(int(st["opacity_unplayed"]))
            _fam = str(st["font_family"] or "")
            if _fam:
                _fi = self.cb_dl_font.findText(_fam)
                if _fi >= 0:
                    self.cb_dl_font.setCurrentIndex(_fi)
                else:
                    self.cb_dl_font.setCurrentFont(QFont(_fam))
            self.cb_dl_bold.setChecked(bool(st["font_bold"]))
            self.cb_dl_italic.setChecked(bool(st["font_italic"]))
            self.cb_dl_outline.setChecked(bool(st["outline"]))
            self.sp_dl_outline_w.setValue(int(st["outline_width"]))   # §8.141 描边粗细
            self.cb_dl_vertical.setChecked(bool(st["vertical"]))      # §8.142 竖排
            self.cb_dl_stagger.setChecked(bool(st["stagger"]))        # §8.142 错位显示
            # §8.147：三档文案按竖排/横排填，再选中配置里那个值
            self._dl_fill_align_combo(bool(st["vertical"]))
            _i = self.cb_dl_align.findData(st["align"])
            self.cb_dl_align.setCurrentIndex(_i if _i >= 0 else 0)
            self.grid_dl.set_selected(int(st["grid"]))                # §8.147 九宫格
            self._dl_fill_screen_combo(str(st["screen"]))             # §8.147 显示屏
            self.cb_dl_lock.setChecked(bool(config.desktop_lyric_lock()))
            self.cb_dl_top.setChecked(bool(st["topmost"]))
            self.cb_dl_pause.setChecked(bool(st["pause_hide"]))
            self.cb_dl_karaoke.setChecked(bool(st["karaoke"]))     # §8.140
            self.cb_dl_auto_size.setChecked(bool(st["auto_size"]))  # §8.158 自动尺寸
            # §8.187：行数 + 歌词在窗口里的位置（后者两项的文案按竖排/横排填）
            _li = self.cb_dl_lines.findData(int(st["lines"]))
            self.cb_dl_lines.setCurrentIndex(
                _li if _li >= 0 else max(0, self.cb_dl_lines.findData(int(config.DL_LINES_DEFAULT))))
            self._dl_fill_lyric_align_combo(bool(st["vertical"]))
            _lj = self.cb_dl_lyric_align.findData(str(st["lyric_align"]))
            self.cb_dl_lyric_align.setCurrentIndex(_lj if _lj >= 0 else 0)
        except Exception:  # noqa: BLE001
            pass
        self._dl_sync_color_btns()
        self.lbl_dl_op_played.setText(f"{self.sl_dl_op_played.value()}%")
        self.lbl_dl_op_unplayed.setText(f"{self.sl_dl_op_unplayed.value()}%")
        # §8.149：记住"竖排"上一次的值，用来判断这次点击是不是**真的翻了**（翻了才长宽对调）。
        # 为什么不用配置里的 `dl_vertical` 当基准：`cb_dl_vertical.toggled` 先接到
        # 下面那个通用 `_dl_apply()`（它立刻把新值写进配置），再接到
        # `_dl_on_vertical_toggle()` —— 那时候配置里已经是**新值**了，拿它比永远"没变"。
        self._dl_vertical_last = bool(self.cb_dl_vertical.isChecked())
        # 每项改动立刻生效（`_on_ok` 里也会再调一次，幂等）
        for sig in (self.cb_dl_on.toggled, self.cb_dl_outline.toggled,
                    self.cb_dl_lock.toggled, self.cb_dl_top.toggled,
                    self.cb_dl_pause.toggled, self.cb_dl_bold.toggled,
                    self.cb_dl_italic.toggled, self.cb_dl_karaoke.toggled,
                    self.cb_dl_vertical.toggled, self.cb_dl_stagger.toggled,
                    self.cb_dl_auto_size.toggled):
            sig.connect(lambda *_a: self._dl_apply())
        self.sp_dl_font.valueChanged.connect(lambda *_a: self._dl_apply())
        self.sp_dl_gap.valueChanged.connect(lambda *_a: self._dl_apply())
        self.cb_dl_lines.currentIndexChanged.connect(lambda *_a: self._dl_apply())        # §8.187
        self.cb_dl_lyric_align.currentIndexChanged.connect(lambda *_a: self._dl_apply())  # §8.187
        self.sp_dl_outline_w.valueChanged.connect(lambda *_a: self._dl_apply())   # §8.141
        self.cb_dl_font.currentFontChanged.connect(lambda *_a: self._dl_apply())
        self.cb_dl_align.currentIndexChanged.connect(lambda *_a: self._dl_apply())
        # §8.147：竖排一勾，三档文案要跟着换（居中/顶部/底部 ↔ 居中/居左/居右）
        self.cb_dl_vertical.toggled.connect(self._dl_on_vertical_toggle)
        self.cb_dl_screen.currentIndexChanged.connect(self._dl_on_screen_changed)
        self.sl_dl_op_played.valueChanged.connect(self._on_dl_op_played)
        self.sl_dl_op_unplayed.valueChanged.connect(self._on_dl_op_unplayed)
        return w

    def _dl_fill_align_combo(self, vertical):
        """§8.147：按横排/竖排把「显示位置」三档的**文案**填好（数据值恒为 center/top/bottom）。

        横排 → 窗口在格子里的 上/中/下；竖排 → 窗口在格子里的 左/中/右。
        竖排那条的"居左/居右"映射到数据 `bottom`/`top`，与本项目画布竖排既有的
        "top→贴右、bottom→贴左"是同一套约定（见 §8.142），不是随手编的。
        """
        cur = self.cb_dl_align.currentData() or "center"
        self.cb_dl_align.blockSignals(True)
        self.cb_dl_align.clear()
        if vertical:
            self.cb_dl_align.addItem("居中", "center")
            self.cb_dl_align.addItem("居左", "bottom")
            self.cb_dl_align.addItem("居右", "top")
        else:
            self.cb_dl_align.addItem("居中", "center")
            self.cb_dl_align.addItem("顶部", "top")
            self.cb_dl_align.addItem("底部", "bottom")
        _i = self.cb_dl_align.findData(cur)
        self.cb_dl_align.setCurrentIndex(_i if _i >= 0 else 0)
        self.cb_dl_align.blockSignals(False)

    def _dl_fill_lyric_align_combo(self, vertical):
        """§8.187：按横排/竖排把「歌词位置」两项的**文案**填好（数据值恒为 center/top）。

        横排 → 居中 / 居上；竖排 → 居中 / 居右。落回画布 `align`：`top` 在竖排里就是"贴右"
        （竖排从右往左排，见 §8.142），与上面「显示位置」那一栏是同一套约定，不是随手编的。
        """
        cur = self.cb_dl_lyric_align.currentData() or str(config.DL_LYRIC_ALIGN_DEFAULT)
        self.cb_dl_lyric_align.blockSignals(True)
        self.cb_dl_lyric_align.clear()
        self.cb_dl_lyric_align.addItem("居中", "center")
        self.cb_dl_lyric_align.addItem("居右" if vertical else "居上", "top")
        _i = self.cb_dl_lyric_align.findData(cur)
        self.cb_dl_lyric_align.setCurrentIndex(_i if _i >= 0 else 0)
        self.cb_dl_lyric_align.blockSignals(False)

    def _dl_on_vertical_toggle(self, _on=None):
        """竖排切换：三档文案跟着换 + **窗口尺寸长宽对调**（§8.149 用户第 4 条）。

        用户原话："增加逻辑：「竖排」勾选时，窗口尺寸需长宽对调。"

        对调的是**配置里的 `dl_w`/`dl_h`**（不是只改那扇窗）：桌面歌词窗是**懒建**的 ——
        用户完全可能在窗口还没开的时候勾这一下。写进配置后两种情形都对得上：
          · 窗口开着 → 组合根收到 `"vertical"` 动作，按新尺寸把窗口缩过去；
          · 窗口没开 → 下次 `restore_geometry()` 直接读到新尺寸。
        只有"真的翻了"才动（`_dl_vertical_last`）：反复点同一个状态不该反复对调。
        """
        on = bool(self.cb_dl_vertical.isChecked())
        was = bool(getattr(self, "_dl_vertical_last", on))
        self._dl_vertical_last = on
        swapped = (on != was)
        if swapped:
            try:
                cfg = config.av_load_config()
                w = int(cfg.get("dl_w") or config.DL_W_DEFAULT)
                h = int(cfg.get("dl_h") or config.DL_H_DEFAULT)
                cfg["dl_w"], cfg["dl_h"] = h, w           # 长宽对调
                config.av_save_config(cfg)
            except Exception as e:  # noqa: BLE001
                log_once("settings.dl_vertical_fail",
                         f"[设置] 桌面歌词竖排尺寸写盘失败：{str(e)[:120]}")
        self._dl_fill_align_combo(on)
        self._dl_fill_lyric_align_combo(on)     # §8.187：居上 ↔ 居右 文案跟着竖排换
        self._dl_apply_now()                    # 动作型：尺寸对调要立刻落盘
        if swapped:                                        # 让**开着**的那扇窗也换形状
            self._notify_dl("vertical")

    def _dl_fill_screen_combo(self, want=""):
        """§8.147（用户第 8 条）：填「显示屏」下拉。

        第一项恒为 **主屏**（数据 `""`）—— 主屏换了它也跟着换，比存死屏名稳；
        其余项用 `QScreen.name()` 做数据（Windows 上是 `\\\\.\\DISPLAY1` 这种）。
        """
        from PySide6.QtWidgets import QApplication
        self.cb_dl_screen.blockSignals(True)
        self.cb_dl_screen.clear()
        self.cb_dl_screen.addItem("主屏（跟随系统）", "")
        try:
            screens = list(QApplication.screens())
        except Exception:  # noqa: BLE001
            screens = []
        prim = QApplication.primaryScreen() if screens else None
        for s in screens:
            try:
                nm = s.name()
                g = s.geometry()
                if prim is not None and s is prim:
                    label = f"主屏  {g.width()}×{g.height()}"
                else:
                    label = f"{nm}  {g.width()}×{g.height()}"
                self.cb_dl_screen.addItem(label, nm)
            except Exception:  # noqa: BLE001
                continue
        _i = self.cb_dl_screen.findData(want)
        self.cb_dl_screen.setCurrentIndex(_i if _i >= 0 else 0)
        self.cb_dl_screen.blockSignals(False)

    def _dl_on_screen_changed(self, _i=None):
        """换屏：落盘 + 立刻生效（窗口侧会发现 screen 变了 → 按当前九宫格重摆）。"""
        self._dl_apply()

    def _dl_pick_grid(self, idx):
        """§8.147：点了九宫格第 `idx` 格 → 窗口**居中**在那格（用户原话）。

        点格子的语义就是"居中"，所以顺手把「显示位置」复位到`居中`；
        然后把这三样（grid/align/屏幕）落盘并通知组合根重摆。
        """
        try:
            cfg = config.av_load_config()
            cfg["dl_grid"] = int(idx)
            cfg["dl_align"] = "center"
            config.av_save_config(cfg)
        except Exception as e:  # noqa: BLE001
            log_once("settings.dl_grid_fail",
                     f"[设置] 桌面歌词位置写盘失败：{str(e)[:120]}")
        _i = self.cb_dl_align.findData("center")
        if _i >= 0:
            self.cb_dl_align.blockSignals(True)
            self.cb_dl_align.setCurrentIndex(_i)
            self.cb_dl_align.blockSignals(False)
        self.grid_dl.set_selected(int(idx))
        self._notify_dl()

    def _on_dl_op_played(self, value):
        self.lbl_dl_op_played.setText(f"{int(value)}%")
        self._dl_apply()

    def _on_dl_op_unplayed(self, value):
        self.lbl_dl_op_unplayed.setText(f"{int(value)}%")
        self._dl_apply()

    def _dl_sync_color_btns(self):
        """色块按钮：底色=当前颜色，字色按亮度取黑/白（保证数字读得清）。"""
        for key, btn in (("played", self.btn_dl_c_played),
                         ("unplayed", self.btn_dl_c_unplayed),
                         ("outline", self.btn_dl_c_outline)):     # §8.140 描边色
            hexv = getattr(self, f"_dl_color_{key}")
            c = QColor(hexv)
            lum = (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000.0
            fg = "#202020" if lum > 140 else "#f0f0f0"
            btn.setText(hexv.upper())
            btn.setStyleSheet(
                f"QPushButton {{ background:{hexv}; color:{fg}; border:1px solid #9a9a9a;"
                f" border-radius:4px; font-size:11px; }}")

    def _dl_pick_color(self, which):
        key = f"_dl_color_{which}"
        cur = QColor(getattr(self, key))
        # §8.139（用户）：原来是 `QColorDialog.getColor` —— 按钮/标签全英文、还带系统边框。
        # 换成项目自己的无边框中文取色框（取消/关闭返回 None）。
        from ui_color_dialog import FramelessColorDialog
        c = FramelessColorDialog.get_color(self, cur, "选择桌面歌词颜色")
        if c is None:
            return
        setattr(self, key, c.name())
        self._dl_sync_color_btns()
        self._dl_apply()

    def _dl_reset_position(self):
        """§8.147（用户第 6 条）：**只重置位置** —— 回到屏幕中间下部居中。

        做法：把 `dl_grid`/`dl_align` 复位到默认、**清掉 `dl_x`/`dl_y`** ——
        组合根那句 `cfg.get("dl_x") is None → restore_geometry()` 就会按九宫格重摆
        （窗口没开时也无所谓：下次开窗自然落在那儿）。尺寸**不动**。
        """
        try:
            cfg = config.av_load_config()
            for k in ("dl_x", "dl_y"):
                cfg.pop(k, None)
            cfg["dl_grid"] = int(config.DL_GRID_DEFAULT)
            cfg["dl_align"] = str(config.DL_ALIGN_DEFAULT)
            config.av_save_config(cfg)
        except Exception as e:  # noqa: BLE001
            log_once("settings.dl_reset_pos_fail",
                     f"[设置] 桌面歌词重置位置写盘失败：{str(e)[:120]}")
        self.grid_dl.set_selected(int(config.DL_GRID_DEFAULT))
        _i = self.cb_dl_align.findData(str(config.DL_ALIGN_DEFAULT))
        if _i >= 0:
            self.cb_dl_align.blockSignals(True)
            self.cb_dl_align.setCurrentIndex(_i)
            self.cb_dl_align.blockSignals(False)
        self._notify_dl()

    def _dl_reset_font(self):
        """§8.149（用户第 4 条）：按钮由「重置大小」改名「重置字体」，复位范围随之扩大。

        用户原话："重置大小文本改为「重置字体」，包括字体大小间距颜色等等" ——
        按"把桌面歌词的文字外观恢复默认"来复位，一次覆盖：
            字号 / 字体 / 粗体 / 斜体 / 行距（间距） / 已唱色 / 未唱色 /
            描边（开关·颜色·粗细） / 不透明度（正在播放·未播放）
        **窗口尺寸**照旧一起复位（原来「重置大小」就是这个行为，改名不该把它弄丢），
        尺寸公式仍走 `config.desktop_lyric_default_size()`（与窗口侧 `reset_size()` 同一份），
        竖排时**长宽对调**。

        实现上"先把控件归位、再走一遍 `_dl_apply()`"：这样设置页显示的和写进配置的永远是
        同一份（不必把这一长串默认值在两个地方各抄一遍）。归位期间 `blockSignals`，免得每设
        一个值就触发一次 `_dl_apply()` + 弹出式广播。
        """
        def _set(widget, value, setter="setValue"):
            """归位一个控件，期间屏蔽它的信号（避免每设一个值就 `_dl_apply()` / 广播一次）。"""
            try:
                widget.blockSignals(True)
                getattr(widget, setter)(value)
            finally:
                try:
                    widget.blockSignals(False)
                except Exception:  # noqa: BLE001
                    pass
        _set(self.sp_dl_font, int(config.DL_FONT_SIZE_DEFAULT))
        _set(self.sp_dl_gap, int(config.DL_LINE_GAP_DEFAULT))
        _set(self.cb_dl_bold, bool(config.DL_FONT_BOLD_DEFAULT), "setChecked")
        _set(self.cb_dl_italic, bool(config.DL_FONT_ITALIC_DEFAULT), "setChecked")
        _set(self.cb_dl_outline, bool(config.DL_OUTLINE_DEFAULT), "setChecked")
        _set(self.sp_dl_outline_w, int(config.DL_OUTLINE_WIDTH_DEFAULT))
        _set(self.sl_dl_op_played, int(config.DL_OPACITY_PLAYED_DEFAULT))
        _set(self.sl_dl_op_unplayed, int(config.DL_OPACITY_UNPLAYED_DEFAULT))
        # §8.187：行数 / 歌词位置 也一起回默认（就摆在这一排里，不复位才别扭）
        try:
            self.cb_dl_lines.blockSignals(True)
            _li = self.cb_dl_lines.findData(int(config.DL_LINES_DEFAULT))
            self.cb_dl_lines.setCurrentIndex(_li if _li >= 0 else 0)
            self.cb_dl_lines.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.cb_dl_lyric_align.blockSignals(True)
            _lj = self.cb_dl_lyric_align.findData(str(config.DL_LYRIC_ALIGN_DEFAULT))
            self.cb_dl_lyric_align.setCurrentIndex(_lj if _lj >= 0 else 0)
            self.cb_dl_lyric_align.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass
        try:                                        # 字体（按族名找回下拉里的那一项）
            _fam = str(config.DL_FONT_FAMILY_DEFAULT or "")
            self.cb_dl_font.blockSignals(True)
            _fi = self.cb_dl_font.findText(_fam)
            if _fi >= 0:
                self.cb_dl_font.setCurrentIndex(_fi)
            elif _fam:
                self.cb_dl_font.setCurrentFont(QFont(_fam))
            self.cb_dl_font.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass
        # 三个颜色：色块按钮的底色/文字都靠 `_dl_sync_color_btns()` 重画
        self._dl_color_played = str(config.DL_COLOR_PLAYED_DEFAULT)
        self._dl_color_unplayed = str(config.DL_COLOR_UNPLAYED_DEFAULT)
        self._dl_color_outline = str(config.DL_OUTLINE_COLOR_DEFAULT)
        self._dl_sync_color_btns()
        self.lbl_dl_op_played.setText(f"{self.sl_dl_op_played.value()}%")
        self.lbl_dl_op_unplayed.setText(f"{self.sl_dl_op_unplayed.value()}%")
        # 窗口尺寸：默认字号下的默认尺寸；竖排则长宽对调（与 `DesktopLyricWindow.reset_size()` 一致）。
        # 写进配置是为了"窗口没开"也正确 —— `"reset_size"` 动作只管那扇已经开着的窗。
        try:
            w, h = config.desktop_lyric_default_size(int(config.DL_FONT_SIZE_DEFAULT))
            if bool(self.cb_dl_vertical.isChecked()):
                w, h = h, w
            cfg = config.av_load_config()
            cfg["dl_w"] = int(w)
            cfg["dl_h"] = int(h)
            config.av_save_config(cfg)
        except Exception as e:  # noqa: BLE001
            log_once("settings.dl_reset_font_fail",
                     f"[设置] 桌面歌词默认尺寸写盘失败：{str(e)[:120]}")
        self._dl_apply_now()             # 把上面归位的所有值一次写盘 + 通知组合根
        self._notify_dl("reset_size")    # 动作名沿用：组合根那边就是"把窗口缩回默认尺寸"

    def _dl_apply(self):
        """桌面歌词页的**合并落盘**入口（AUD-130）。

        滑条/SpinBox/字体下拉这类连续控件每动一格都会发信号，原来直接整份写配置 +
        fsync；现在只重启 120ms 单次定时器，停手后才真正写一次。需要立刻生效的动作
        （竖排长宽对调、重置字体、点确定）直接调 `_dl_apply_now()`。
        """
        timer = getattr(self, "_dl_apply_timer", None)
        if timer is None:
            self._dl_apply_now()
            return
        timer.start()

    def _dl_apply_now(self):
        """把本页所有项写盘 + 通知组合根立刻套到桌面那扇窗上。"""
        try:
            cfg = config.av_load_config()
            cfg["desktop_lyric"] = bool(self.cb_dl_on.isChecked())
            cfg["desktop_lyric_lock"] = bool(self.cb_dl_lock.isChecked())
            cfg["dl_font_size"] = int(self.sp_dl_font.value())
            cfg["dl_line_gap"] = int(self.sp_dl_gap.value())
            cfg["dl_font_family"] = self.cb_dl_font.currentFont().family()
            cfg["dl_font_bold"] = bool(self.cb_dl_bold.isChecked())
            cfg["dl_font_italic"] = bool(self.cb_dl_italic.isChecked())
            # §8.147：「整体不透明度」UI 取消 → 这里**不再写** `dl_opacity`
            # （键与画布里的乘法都留着，旧配置里的值继续生效，只是没入口改）
            cfg["dl_opacity_played"] = int(self.sl_dl_op_played.value())
            cfg["dl_opacity_unplayed"] = int(self.sl_dl_op_unplayed.value())
            cfg["dl_color_played"] = self._dl_color_played
            cfg["dl_color_unplayed"] = self._dl_color_unplayed
            cfg["dl_outline"] = bool(self.cb_dl_outline.isChecked())
            cfg["dl_outline_color"] = self._dl_color_outline          # §8.140
            cfg["dl_outline_width"] = int(self.sp_dl_outline_w.value())   # §8.141 描边粗细
            cfg["dl_karaoke"] = bool(self.cb_dl_karaoke.isChecked())  # §8.140
            cfg["dl_vertical"] = bool(self.cb_dl_vertical.isChecked())    # §8.142 竖排
            cfg["dl_stagger"] = bool(self.cb_dl_stagger.isChecked())      # §8.142 错位显示
            # §8.158：自动尺寸（改字号时窗口按「行数 × 16 汉字」跟着变；默认关）
            cfg["dl_auto_size"] = bool(self.cb_dl_auto_size.isChecked())
            # §8.187：显示行数（1~3）+ 歌词在窗口里的位置（center 居中 / top 居上·居右）
            cfg["dl_lines"] = int(self.cb_dl_lines.currentData() or config.DL_LINES_DEFAULT)
            cfg["dl_lyric_align"] = str(self.cb_dl_lyric_align.currentData()
                                        or config.DL_LYRIC_ALIGN_DEFAULT)
            # §8.147：`align` 管的是"窗口在九宫格格子里的对位"（§8.187 起歌词在窗内哪由
            # `dl_lyric_align` 单独管）
            cfg["dl_align"] = self.cb_dl_align.currentData() or str(config.DL_ALIGN_DEFAULT)
            cfg["dl_grid"] = int(self.grid_dl.selected())                 # §8.147 九宫格
            cfg["dl_screen"] = str(self.cb_dl_screen.currentData() or "")  # §8.147 显示屏
            cfg["dl_topmost"] = bool(self.cb_dl_top.isChecked())
            cfg["dl_pause_hide"] = bool(self.cb_dl_pause.isChecked())
            if not config.av_save_config(cfg):          # AUD-134：失败留日志，不再静默
                log_once("settings.dl_apply_fail",
                         "[设置] 桌面歌词设置写入配置失败（磁盘只读或配置损坏？）")
        except Exception as e:  # noqa: BLE001
            log_once("settings.dl_apply_fail",
                     f"[设置] 桌面歌词设置写盘异常：{str(e)[:120]}")
        self._notify_dl()

    def _notify_dl(self, action=None):
        """通知组合根"桌面歌词设置变了"。`action` 见 `main._dl_settings_changed`（§8.147）。"""
        cb = getattr(self, "_on_desktop_lyric_change", None)
        if cb is None:
            return
        try:
            cb(action)
        except Exception:  # noqa: BLE001
            pass

    def _notify_audio_device(self):
        """§8.147：把「输出设备」的当前选择告诉组合根（它去切引擎）。"""
        cb = getattr(self, "_on_audio_device_change", None)
        if cb is None:
            return
        try:
            cb(str(self.cb_output_device.currentData() or ""))
        except Exception:  # noqa: BLE001
            pass

    # ================== 音频设置 ==================
    def _build_audio_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        cfg = config.av_load_config()

        # ---- 外观 ----
        # §2026-09-21 用户："取消外观-深色模式选项（主窗口有，这里不需要）" —— 整组删掉。
        # 主题开关只在主窗口标题栏，`dark_mode` 由那里写盘，这里不再写它（写了反而会互相盖）。

        # ---- 下载 ----
        g_dl = QGroupBox("下载")
        gd = QVBoxLayout(g_dl)
        row = QHBoxLayout()
        row.addWidget(QLabel("下载目录："))
        self.edit_dl_dir = ChineseLineEdit(cfg.get("audio_download_dir")
                                    or config.AUDIO_DOWNLOAD_DIR)
        # §8.147（用户第 1 条）：**缩短文本框** —— 这一行现在要挤下"浏览…"和"打开目录"两个按钮。
        self.edit_dl_dir.setMaximumWidth(240)
        row.addWidget(self.edit_dl_dir, 1)
        btn_browse = QPushButton("浏览…")
        btn_browse.setCursor(Qt.PointingHandCursor)
        btn_browse.clicked.connect(self._on_browse_dir)
        row.addWidget(btn_browse)
        # §8.147（用户第 1 条）：原来在窗口底部按钮栏里的「打开下载目录」**搬到这里**，
        # 紧挨"浏览…"右侧，文字改成"打开目录"。
        btn_open_dl = QPushButton("打开目录")
        btn_open_dl.setCursor(Qt.PointingHandCursor)
        btn_open_dl.setToolTip("用资源管理器打开当前下载目录")
        btn_open_dl.clicked.connect(lambda: open_folder(config.audio_download_dir()))
        row.addWidget(btn_open_dl)
        row.addStretch(1)
        gd.addLayout(row)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("默认音质："))
        self.cb_dl_quality = QComboBox()
        self.cb_dl_quality.addItem("自动（跟随歌曲默认）", "")
        for q in ("flac", "320k", "128k"):
            self.cb_dl_quality.addItem(q, q)
        _qi = self.cb_dl_quality.findData(config.download_quality(cfg))
        self.cb_dl_quality.setCurrentIndex(_qi if _qi >= 0 else 0)
        self.cb_dl_quality.setMaximumWidth(200)
        self.cb_dl_quality.setToolTip("下载对话框里仍可临时改；这里只是默认值")
        row2.addWidget(self.cb_dl_quality)
        row2.addStretch(1)
        gd.addLayout(row2)
        lay.addWidget(g_dl)

        # ---- §8.147（用户第 2 条）：输出设置（输出设备下拉）----
        g_out = QGroupBox("输出设置")
        go = QVBoxLayout(g_out)
        orow = QHBoxLayout()
        orow.addWidget(QLabel("输出设备："))
        self.cb_output_device = QComboBox()
        # 第一项恒为"系统默认输出设备"（数据 `""`）—— 与 `config.audio_output_device()` 一致
        self.cb_output_device.addItem("系统默认输出设备", "")
        for _name, _key in _audio_output_devices(getattr(self, "_audio_devices", None)):
            if not _key:
                continue
            self.cb_output_device.addItem(_name, _key)
        _oi = self.cb_output_device.findData(config.audio_output_device(cfg))
        self.cb_output_device.setCurrentIndex(_oi if _oi >= 0 else 0)
        self.cb_output_device.setMinimumWidth(300)
        self.cb_output_device.setToolTip("切换立即生效并记住。\n"
                                         "选中的设备被拔掉时，会自动退回系统默认输出设备。")
        orow.addWidget(self.cb_output_device)
        orow.addStretch(1)
        go.addLayout(orow)
        # 换设备**立刻**生效（写盘在 `_on_ok` 里也会再做一次，幂等）
        self.cb_output_device.currentIndexChanged.connect(lambda *_a: self._on_output_device())
        lay.addWidget(g_out)

        # ---- 歌词（原实现整块） ----
        lay.addWidget(self._build_lyric_box())

        # ---- 缓存保留策略（「缓存**清理**」按钮在「音源管理」页） ----
        g_ck = QGroupBox("缓存保留")
        gc = QVBoxLayout(g_ck)
        r3 = QHBoxLayout()
        r3.addWidget(QLabel("保留启动次数："))
        self.sp_launches = QSpinBox()
        self.sp_launches.setRange(1, 99)
        self.sp_launches.setValue(config.cache_retention_launches(cfg))
        self.sp_launches.setMaximumWidth(80)
        self.sp_launches.setToolTip("缓存音频在经历这么多次启动后自动清除（默认 3）")
        r3.addWidget(self.sp_launches)
        r3.addSpacing(16)
        r3.addWidget(QLabel("保留天数："))
        self.sp_days = QSpinBox()
        self.sp_days.setRange(1, 365)
        self.sp_days.setValue(config.cache_retention_days(cfg))
        self.sp_days.setMaximumWidth(80)
        r3.addWidget(self.sp_days)
        r3.addStretch(1)
        gc.addLayout(r3)
        # §8.115：收藏列表的缓存**永久保存**，不受上面的保留策略影响
        r4 = QHBoxLayout()
        self.cb_keep_fav = QCheckBox("收藏列表的缓存永久保存（不受上面策略清理）")
        self.cb_keep_fav.setChecked(config.cache_keep_favorites(cfg))
        self.cb_keep_fav.setToolTip(
            "勾选后：收藏歌曲的缓存文件**永不失效** —— 不参与上面的「保留启动次数/天数」\n"
            "淘汰，也不会被容量上限挤掉；退出软件时顺带清一遍已过期的缓存。\n"
            "取消勾选则收藏缓存也按上面的策略清理（不再有豁免）。\n"
            "注：这里只管「缓存保留」；「音源管理」页的手动清理照样会删，收藏本身不受影响。")
        r4.addWidget(self.cb_keep_fav)
        r4.addStretch(1)
        gc.addLayout(r4)
        lay.addWidget(g_ck)
        # §2026-09-23（用户报"清理缓存统计一直是正在统计..."）：这里原来还有一份
        # `_build_cache_box()`。它与「音源管理」页里那份**重复**，而 `self.src_cache_info` /
        # `src_btn_clear_url` 这些属性会被**后创建的那份覆盖** → 本页那份成了"假控件"：
        # 统计永远停在「正在统计...」、按钮的可用性也不跟着变。
        # 按文档（3.4 节 + 功能清单第 11 条）「缓存清理」归**音源管理**，这里不再建它。
        lay.addStretch(1)

        # ---- §8.157（用户第 1 条）：整份设置恢复默认 ----
        # 2026-11-13（用户）：这一块只留一个按钮 —— 去掉「重置」分组标题和说明文字。
        self.btn_reset_all = QPushButton("恢复默认设置")
        self.btn_reset_all.setCursor(Qt.PointingHandCursor)
        self.btn_reset_all.setMinimumWidth(120)
        self.btn_reset_all.setToolTip(
            "把所有设置项恢复默认（重置前会自动留一份 .bak 备份）。\n"
            "歌单、收藏、缓存文件、封面记忆、音源记录都不受影响。")
        self.btn_reset_all.clicked.connect(self._on_reset_settings)
        lay.addWidget(self.btn_reset_all, 0, Qt.AlignRight)
        return w

    # ================== 音效（§8.171） ==================
    def _build_effects_tab(self):
        """「音效」页：音量均衡 / 起播淡入 / 网络流缓存落盘 / 额外 mpv 选项（DSP 口子）。

        为什么单开一页而不是塞进「音频设置」：这四项全是**听感/滤镜层**的处理，与那一页的
        输出设备、下载目录、缓存保留政策不是一类；而且它们背后是 **libmpv 的 `af` 滤镜链**
        （`qt` 后端没有），分开放才好解释清楚。

        ⚠ **EQ 不在这里** —— 它是主窗歌名行左侧那个按钮弹出的独立浮窗（§8.169），
        这里再放一份就成了两个入口、两处状态，最容易"这边改了那边不认"。

        三项的即时性：
          · 音量均衡 / 起播淡入 → **改完立刻生效**（都进同一条 `af`，重下发一次即可）；
          · 流缓存落盘 → 是 mpv **建实例时**的选项（`cache-on-disk`），运行期改不了 →
            只能下次启动生效（页面上写清楚，不做"点了没反应"的哑巴交互）；
          · 额外 mpv 选项 → 同理，建实例时用，标"需重启"。
        """
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        cfg = config.av_load_config()

        # ---- 音量均衡 ----
        g_nm = QGroupBox("音量均衡")
        gn = QVBoxLayout(g_nm)
        tip_nm = QLabel("让不同歌曲的响度尽量接近（切歌不再忽大忽小）。")
        tip_nm.setWordWrap(True)
        tip_nm.setStyleSheet("color:#8a8a92;font-size:12px;")
        gn.addWidget(tip_nm)
        rn = QHBoxLayout()
        rn.addWidget(QLabel("模式："))
        self.cb_normalize = QComboBox()
        self.cb_normalize.addItem("关闭", "off")
        self.cb_normalize.addItem("重放增益", "replaygain")
        self.cb_normalize.addItem("动态均衡", "dynamic")
        _ni = self.cb_normalize.findData(config.normalize_mode(cfg))
        self.cb_normalize.setCurrentIndex(_ni if _ni >= 0 else 0)
        self.cb_normalize.setMinimumWidth(320)
        self.cb_normalize.setToolTip(
            "关闭：什么都不做。\n"
            "重放增益：读歌曲文件里的 ReplayGain 标签来调音量 —— **不改变音质**，\n"
            "  但要求歌曲本身带这个标签（很多网络音源没有，那就等于没开）。\n"
            "动态均衡：实时动态压缩（dynaudnorm）—— **不依赖标签、一定生效**，\n"
            "  代价是轻微压缩动态范围；就是商用播放器说的「音量均衡」。\n"
            "默认关闭：它会改变听感，不该替你决定。")
        rn.addWidget(self.cb_normalize)
        rn.addStretch(1)
        gn.addLayout(rn)
        lay.addWidget(g_nm)

        # ---- 起播淡入 ----
        g_fd = QGroupBox("起播淡入")
        gf = QVBoxLayout(g_fd)
        rf = QHBoxLayout()
        rf.addWidget(QLabel("淡入时长："))
        self.sp_fade = QDoubleSpinBox()
        self.sp_fade.setRange(0.0, float(config.FADE_IN_MAX))
        self.sp_fade.setSingleStep(0.02)
        self.sp_fade.setDecimals(2)
        self.sp_fade.setSuffix(" 秒")
        self.sp_fade.setValue(config.fade_in_sec(cfg))
        self.sp_fade.setMaximumWidth(120)
        self.sp_fade.setToolTip(
            "每首歌**起播时**从静音淡入，消掉「咔」的爆音。\n"
            "0 = 关闭；默认 0.08 秒（短到听不出「渐入」，但爆音没了）。\n"
            "注：只作用于流时间 0 处 —— 中途拖进度条不会重新淡入。")
        rf.addWidget(self.sp_fade)
        rf.addStretch(1)
        gf.addLayout(rf)
        lay.addWidget(g_fd)

        # ---- 网络流缓存落盘 ----
        g_ck = QGroupBox("网络流缓存")
        gc = QVBoxLayout(g_ck)
        tip_ck = QLabel("在线播放时把解码缓存写到磁盘（只对**网络流**生效，本地文件不受影响）。")
        tip_ck.setWordWrap(True)
        tip_ck.setStyleSheet("color:#8a8a92;font-size:12px;")
        gc.addWidget(tip_ck)
        rck = QHBoxLayout()
        self.cb_stream_cache = QCheckBox("试听落盘（重启生效）")
        self.cb_stream_cache.setChecked(config.stream_cache_on_disk(cfg))
        self.cb_stream_cache.setToolTip(
            "开启后 mpv 把网络流的解码缓存放到磁盘而不是内存：\n"
            "  · 好处：更抗网络抖动；同一首往回拖不用重新下载；\n"
            "  · 代价：占一点磁盘 IO（缓存文件由 mpv 自己清理，播放一停就没了）。\n"
            "**只影响在线直链/网络流**：本地文件本来就不需要这个缓存。\n"
            "⚠ 这是 mpv **建实例时**的选项，运行期改不了 → 下次启动才生效。")
        rck.addWidget(self.cb_stream_cache)
        rck.addStretch(1)
        gc.addLayout(rck)
        lay.addWidget(g_ck)

        # ---- 高级：额外 mpv 选项（DSP 口子） ----
        g_adv = QGroupBox("高级：额外 mpv 选项（DSP）")
        ga = QVBoxLayout(g_adv)
        # §8.190（用户）：原来那行「一行一个 key=value（# 开头忽略）……」的**说明整块删掉**，
        # 改成输入框右上角一个「帮助」按钮 —— 说明与常用模板都收进弹窗（可整段复制）。
        hrow = QHBoxLayout()
        hrow.setSpacing(6)
        hrow.addStretch(1)
        self.btn_mpv_help = QPushButton("帮助")
        self.btn_mpv_help.setObjectName("mpvHelpBtn")
        self.btn_mpv_help.setCursor(Qt.PointingHandCursor)
        self.btn_mpv_help.setToolTip(
            "这个框能写什么：格式说明 + **可直接复制的常用选项模板**（含中文说明）")
        self.btn_mpv_help.setStyleSheet(
            config.button_qss(bool(self.dark_mode), pad="2px 14px"))
        self.btn_mpv_help.clicked.connect(self._on_mpv_help)
        hrow.addWidget(self.btn_mpv_help)
        ga.addLayout(hrow)
        self.edit_mpv_extra = QPlainTextEdit()
        self.edit_mpv_extra.setObjectName("mpvExtra")
        self.edit_mpv_extra.setPlainText(config.audio_mpv_extra(cfg))
        self.edit_mpv_extra.setPlaceholderText("# 例：\n# audio-samplerate=48000\n"
                                               "# replaygain=track\n"
                                               "# 点右上角「帮助」有可复制的模板")
        self.edit_mpv_extra.setMinimumHeight(120)
        self.edit_mpv_extra.setMaximumHeight(120)
        self.edit_mpv_extra.setToolTip(
            "原样透传给 mpv 的选项。写错不会崩 —— `mpv_engine` 会把被拒收的项记进日志。")
        ga.addWidget(self.edit_mpv_extra)
        lay.addWidget(g_adv)

        lay.addStretch(1)

        # ---- 接线：均衡/淡入 = 即时生效；流缓存 = 即时写盘（重启生效） ----
        self.cb_normalize.currentIndexChanged.connect(lambda *_a: self._on_effects_live())
        self.sp_fade.valueChanged.connect(lambda *_a: self._on_effects_live())
        self.cb_stream_cache.toggled.connect(lambda *_a: self._on_stream_cache_toggle())
        return w

    def _on_effects_live(self):
        """音量均衡 / 起播淡入 改动 → **立刻**写盘 + 让引擎重下发 `af` 链。

        只写这两项（`save_audio_opts` 的"只传要改的"语义）—— 别顺手把 DSP 文本框也写进去：
        那个是"改完重启"的，跟着每次拖数字写盘纯属多余。
        """
        try:
            config.save_audio_opts(normalize=str(self.cb_normalize.currentData() or "off"),
                                   fade_in=float(self.sp_fade.value()))
        except Exception as e:  # noqa: BLE001
            log_once("settings.audio_effects_fail",
                     f"[设置] 音效即时写盘异常：{str(e)[:120]}")
        self._notify_audio_effects()

    def _on_stream_cache_toggle(self):
        """流缓存落盘开关：立刻写盘（运行期改不了，下次启动生效）。"""
        try:
            config.save_audio_opts(cache_disk=bool(self.cb_stream_cache.isChecked()))
        except Exception as e:  # noqa: BLE001
            log_once("settings.stream_cache_fail",
                     f"[设置] 流缓存开关写盘异常：{str(e)[:120]}")

    def _notify_audio_effects(self):
        """§8.171：告诉组合根「音效设置变了」→ 它去调引擎 `apply_filters()` 重下发。"""
        cb = getattr(self, "_on_audio_effects_change", None)
        if cb is None:
            return
        try:
            cb()
        except Exception:  # noqa: BLE001
            pass

    def _on_mpv_help(self):
        """§8.190（用户）：点「帮助」→ 弹一个**可复制**的文本框（说明 + 常用模板）。"""
        try:
            dlg = _MpvExtraHelpDialog(parent=self, dark_mode=bool(self.dark_mode))
            dlg.exec()
        except Exception as e:  # noqa: BLE001
            write_log(f"[设置] 打开 DSP 帮助失败：{str(e)[:100]}")

    # ---------------------------------------------------------------- §8.157 重置
    def _on_reset_settings(self):
        """§8.157（用户第 1 条）：把**全部设置项**恢复默认。

        范围（用户 2026-09-25 选定的"全量"档）：下载 / 歌词 / 桌面歌词 /
        缓存保留策略 / **主题** / **各窗口尺寸位置**。
        一律**不动**：本地列表（歌单）、在线收藏、封面与歌词记忆、各类缓存文件、音源坏链记录。

        必须走完三步，少一步都会"看着重置了其实没"：
          ① `config.reset_settings()` —— 删掉设置键（读的时候一律 `cfg.get(k, 默认值)`，
             删了就是默认）；
          ② 本页 UI 按新配置**重建** —— 尤其「桌面歌词」页是"改一项写一次"的，
             不重建的话，用户接着碰一下那个页上的任何控件就会把旧值又写回去；
          ③ 通知组合根把**活着的窗口/引擎**也拉回默认 —— 主窗口几何是退出时按当时的
             真实值写回去的，只删键毫无意义。
        """
        if not FramelessMessageBox.yes_no(
                self, "恢复默认设置",
                "把全部设置项恢复为默认值？\n\n"
                "包括：下载 / 歌词 / 桌面歌词 / 缓存保留策略 / 主题 / 窗口尺寸位置。\n"
                "不会动你的本地列表、收藏、缓存文件、封面记忆与音源记录。\n\n"
                "（重置前会自动留一份 .bak 备份）"):
            return
        try:
            config.reset_settings()
        except Exception as e:  # noqa: BLE001
            FramelessMessageBox.warning(self, "恢复失败", f"写配置出错：{str(e)[:120]}")
            return

        # ② 本页按新配置重建（重建后就能看到默认值），顺带把设置窗自己也摆回默认
        # §8.205：主题默认是黑夜，重建外观页前先同步，单选才会勾在正确的一项上。
        self.dark_mode = config.DARK_MODE_DEFAULT
        self._reload_tabs()
        self._reset_own_geometry()

        # ③ 主题（默认黑夜）：本窗先自己换装，再让主窗口跟着换
        try:
            self._dlg_last_theme = None       # 逼 `_apply_theme()` 重刷一次
            self._apply_theme()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._on_theme_change is not None:
                self._on_theme_change(config.DARK_MODE_DEFAULT)
        except Exception:  # noqa: BLE001
            pass
        # M5：主题预设 / 自定义强调色 / 封面取色也回到默认（键已删）
        self._notify_theme_accent()

        # ③ 引擎/窗口侧：输出设备回"系统默认"，再交给组合根收尾
        self._notify_audio_device()
        cb = getattr(self, "_on_settings_reset", None)
        if cb is not None:
            try:
                cb()
            except Exception:  # noqa: BLE001
                pass
        FramelessMessageBox.information(
            self, "已恢复默认设置",
            "全部设置项已恢复为默认值。\n\n"
            "主题与桌面歌词已经立刻生效；主窗口也已摆回默认尺寸与位置。")

    def _reload_tabs(self):
        """§8.157：按当前配置**重建**「外观设置 / 音频设置 / 音效 / 桌面歌词」四页。

        为什么不重建「音源管理」：那一页跟配置无关（每个源的开/关/顺序都存在桥接侧的
        `_priority.json` 里），而且它的构造函数会**真去刷一遍音源** —— 重置个设置不该
        顺带联网重扫。页序保持不变
        （0 外观设置 / 1 音频设置 / 2 音效 / 3 音源管理 / 4 桌面歌词），
        所以重建后同一个下标还是同一页。
        """
        idx = self._tabs.currentIndex()
        # 从后往前删（**跳过 3 = 音源管理**），下标不会错位
        for i in (4, 2, 1, 0):
            w = self._tabs.widget(i)
            self._tabs.removeTab(i)
            if w is not None:
                w.deleteLater()
        # AUD-133：旧页马上销毁，滚动区列表必须清空后重建，否则 `_apply_theme`
        # 会一直遍历已销毁对象（每次都要吃一遍 RuntimeError），且越积越多。
        self._thin_scrolls = []
        # §8.202：外观页也随重置重建（字体/字号回到默认）
        self._appearance_tab = self._wrap_scroll(self._build_appearance_tab())
        self._tabs.insertTab(0, self._appearance_tab, "外观设置")
        self._tabs.insertTab(1, self._wrap_scroll(self._build_audio_tab()), "音频设置")
        # §8.171：音效页也随重置重建（均衡/淡入/流缓存都会回到默认值），插在音频设置右边。
        self._effects_tab = self._wrap_scroll(self._build_effects_tab())
        self._tabs.insertTab(2, self._effects_tab, "音效")
        # ⚠ 追加顺序必须与 `__init__` 一致（桌面歌词最后）：删完只剩「音源管理」。
        self._dl_tab = self._wrap_scroll(self._build_desktop_lyric_tab())
        self._tabs.addTab(self._dl_tab, "桌面歌词")
        self._tabs.setCurrentIndex(max(0, min(idx, self._tabs.count() - 1)))

    def _reset_own_geometry(self):
        """§8.157：设置窗**自己**的尺寸/位置也回默认。

        必须做：`FramelessDialog.closeEvent` 里的 `_save_geometry()` 会把**当前**尺寸写回
        配置 —— 只删 `window_settings_w/h` 却不把窗口摆回默认，关窗那一刻就把旧尺寸又写
        回去了。位置那边把 `_dlg_user_moved` 清掉即可（基类"只有手动挪过才记位置"），
        所以这里**不搬动**当前窗口，只是让下次开窗重新居中。
        """
        try:
            self._dlg_user_moved = False
            if self._default_size:
                self.resize(int(self._default_size[0]), int(self._default_size[1]))
        except Exception:  # noqa: BLE001
            pass

    def _on_browse_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择下载目录",
                                            self.edit_dl_dir.text().strip() or "")
        if d:
            self.edit_dl_dir.setText(d)

    def _on_ok(self):
        """把音频设置写盘并关闭（音源管理是即时生效，不在这里处理）

        §2026-09-24：「桌面歌词」页是**改一项立刻生效/落盘**，这里再调一次只是幂等兜底
        （万一有哪一项的即时回调没接上）。
        """
        try:
            self._dl_apply_timer.stop()      # 丢掉还没触发的合并写，避免关窗后补写
            self._dl_apply_now()
        except Exception:  # noqa: BLE001
            pass
        saved = True
        try:
            cfg = config.av_load_config()
            # §2026-09-21：**不再写 `dark_mode`** —— 外观组的"深色模式"已删除，
            # 主题只由主窗口标题栏的开关负责。以前这里会把 `self.cb_dark` 的状态写回去，
            # 而它只在开窗时读一次 → 用户在主窗口切了主题再打开设置窗点确定，就会把主题**改回去**。
            cfg["audio_download_dir"] = self.edit_dl_dir.text().strip() \
                or config.AUDIO_DOWNLOAD_DIR
            cfg["download_quality"] = self.cb_dl_quality.currentData() or ""
            # §8.147：输出设备（`""` = 系统默认输出设备）
            cfg["audio_output_device"] = str(self.cb_output_device.currentData() or "")
            cfg["cache_retention_launches"] = int(self.sp_launches.value())
            cfg["cache_retention_days"] = int(self.sp_days.value())
            cfg["cache_keep_favorites"] = bool(self.cb_keep_fav.isChecked())
            # §8.171「音效」页：均衡/淡入/流缓存三项在改动时**已经即时写盘**，这里只是幂等兜底；
            # 而「额外 mpv 选项」**没有即时回调**（那是"改完重启"的）→ 只在点确定时落盘。
            cfg["normalize"] = str(self.cb_normalize.currentData() or "off")
            cfg["fade_in_sec"] = max(0.0, min(float(config.FADE_IN_MAX),
                                              float(self.sp_fade.value())))
            cfg["stream_cache_disk"] = bool(self.cb_stream_cache.isChecked())
            cfg["audio_mpv_extra"] = self.edit_mpv_extra.toPlainText()
            saved = bool(config.av_save_config(cfg))
        except Exception as e:  # noqa: BLE001
            saved = False
            write_log(f"[设置] 保存失败：{str(e)[:120]}")
        if not saved:
            # AUD-134：写盘失败时不要假装成功关窗 —— 明确告知用户这次修改可能不保留。
            FramelessMessageBox.information(
                self, "设置未保存",
                "写入配置文件失败（磁盘只读或配置文件损坏）。\n\n"
                "本次修改可能不会在重启后保留，请检查磁盘空间/权限后重试。")
            return
        self.accept()

    def _on_output_device(self):
        """§8.147：换输出设备 → 立刻写盘 + 通知组合根切引擎。"""
        try:
            cfg = config.av_load_config()
            cfg["audio_output_device"] = str(self.cb_output_device.currentData() or "")
            if not config.av_save_config(cfg):          # AUD-134
                log_once("settings.output_device_fail",
                         "[设置] 输出设备写入配置失败")
        except Exception as e:  # noqa: BLE001
            log_once("settings.output_device_fail",
                     f"[设置] 输出设备写盘异常：{str(e)[:120]}")
        self._notify_audio_device()

    def _wrap_scroll(self, w: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(w)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 2026-11-18（用户）：设置页右侧滚动条改成与主页同款超细滚动条
        if not hasattr(self, "_thin_scrolls"):
            self._thin_scrolls = []
        self._thin_scrolls.append(scroll)
        try:
            scroll.setStyleSheet(self._thin_scroll_qss())
        except Exception:  # noqa: BLE001
            pass
        return scroll

    def _thin_scroll_qss(self) -> str:
        """超细竖向滚动条：6px、3px 圆角、30px 最小滑块、无箭头（主页同款）。"""
        try:
            from core import theme as _theme
            c = _theme.theme_colors(bool(self.dark_mode))
            scroll, hover = c["scroll"].name(), c["scroll_hover"].name()
        except Exception:  # noqa: BLE001
            scroll, hover = "#555555", "#777777"
        return (
            "QScrollBar:vertical { background:transparent; width:6px;"
            " margin:0; border:none; }"
            f"QScrollBar::handle:vertical {{ background:{scroll};"
            " border-radius:3px; min-height:30px; }"
            f"QScrollBar::handle:vertical:hover {{ background:{hover}; }}"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {"
            " height:0; background:transparent; border:none; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {"
            " background:transparent; }"
            "QScrollBar::up-arrow:vertical, QScrollBar::down-arrow:vertical {"
            " width:0; height:0; background:transparent; border:none; }"
        )

    def _apply_theme(self, *args):
        """基类换主题 + 本窗滚动条跟着重刷（滚动条颜色取自主题令牌）。"""
        super()._apply_theme(*args)
        try:
            qss = self._thin_scroll_qss()
            for s in getattr(self, "_thin_scrolls", []):
                try:
                    s.setStyleSheet(qss)
                except RuntimeError:
                    pass
        except Exception:  # noqa: BLE001
            pass

    # ================== 可视化（projectM）已移除（§2026-09-23） ==================
    # 这里原来是整页「可视化」选项卡：`_build_visualizer_tab()` + 预设清单/缩略图、
    # 预览小窗与「生成预览图」流程、以及配套的 `_vis_alive()`/`_vis_unhook()`
    # （给嵌套事件循环期间「设置窗可能已被销毁」兜底）与 `closeEvent` 里的摘钩子。
    # 用户 §2026-09-23：「可视化功能……对我来说现在是个鸡肋，找了几百个就没有能用的」
    # → 代码 + `libs/projectm` 一起删掉并备份到 `backup/可视化/`；
    # 恢复步骤见 `backup/可视化/说明文档.md`（该说明第 5 步专门讲这一页怎么回填）。

    # ================== 音源管理 ==================
    def _build_sources_tab(self):
        """音源管理页（原样搬运，未做简化 —— 这块与桥接交互最容易出问题）"""
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # 2026-11-13（用户）：删除「管理洛雪生态外部音源……」整段说明文字。

        row = QHBoxLayout()
        row.setSpacing(6)
        self.src_cb_all = QCheckBox("全部选择")
        self.src_cb_all.setCursor(Qt.PointingHandCursor)
        self.src_cb_all.setToolTip("一键勾选 / 取消勾选全部音源（即时生效）")
        self.src_cb_all.toggled.connect(self._src_on_toggle_all)
        self.src_cb_all.setStyleSheet("QCheckBox { color:#aaa; font-size:12px; }")
        row.addWidget(self.src_cb_all)
        # 「刷新音源」：从"在线音乐"面板搬来（用户 §2026-09-20："把刷新音源按钮移动到
        # 设置-音源管理里去"）。放在最左边，因为它是最全局的那个动作：重扫目录 + 清冷却。
        self.src_btn_reload = QPushButton("刷新音源")
        self.src_btn_reload.setCursor(Qt.PointingHandCursor)
        self.src_btn_reload.setToolTip(
            "重新扫描 sources 目录并热重载（新增/更新/删除的音源立即生效，无需重启程序）；"
            "同时重置失败源冷却")
        self.src_btn_reload.clicked.connect(self._src_on_reload)
        self.src_btn_scan = QPushButton("扫描音源")
        self.src_btn_scan.setCursor(Qt.PointingHandCursor)
        self.src_btn_scan.clicked.connect(self._src_on_scan)
        self.src_btn_local = QPushButton("本地导入")
        self.src_btn_local.setCursor(Qt.PointingHandCursor)
        self.src_btn_local.clicked.connect(self._src_on_local_import)
        self.src_btn_online = QPushButton("在线导入")
        self.src_btn_online.setCursor(Qt.PointingHandCursor)
        self.src_btn_online.clicked.connect(self._src_on_online_import)
        # §2026-09-23（用户）："音源管理-在线导入 右侧增加音源目录按钮，点击打开音源目录"。
        # 「本地导入 / 在线导入」都是把 .js **复制进 sources 目录**再热重载的，
        # 所以这个按钮就是"我导进来的东西在哪、要去改/删"的入口。
        self.src_btn_open_dir = QPushButton("音源目录")
        self.src_btn_open_dir.setCursor(Qt.PointingHandCursor)
        self.src_btn_open_dir.setToolTip(
            "在资源管理器里打开音源脚本目录（本地导入 / 在线导入进来的 .js 都在这里；"
            "改动后回本页点「刷新音源」即可生效）")
        self.src_btn_open_dir.clicked.connect(self._src_on_open_dir)
        for b in (self.src_btn_reload, self.src_btn_scan,
                  self.src_btn_local, self.src_btn_online, self.src_btn_open_dir):
            # §2026-09-21（用户第 4 条）：原来这排按钮是"亮蓝描边 + 亮蓝字"，在浅色
            # （#fafafa）底上本来就发飘，和主窗口那套细边按钮也不是一家。改为统一配方。
            b.setStyleSheet(config.button_qss(bool(self.dark_mode), pad="5px 14px"))
            row.addWidget(b)
        row.addStretch(1)
        layout.addLayout(row)

        # §2026-09-23（用户提议）：单独一行 —— 上面那排已经五个按钮，再加会挤；而且这个功能
        # 非直观（生效顺序 + 手动加权 + 同址标红），需要一句说明。
        row2 = QHBoxLayout()
        self.src_btn_priority = QPushButton("音源优先级管理")
        self.src_btn_priority.setCursor(Qt.PointingHandCursor)
        self.src_btn_priority.setToolTip(
            "打开「音源优先级管理」：按平台看**实际生效的取源顺序**，可逐个检测、手动调序、"
            "按平台禁用。标红的是“对不同歌曲返回同一条直链”的可疑源"
            "（症状就是点哪首歌都播同一首）。")
        self.src_btn_priority.setStyleSheet(config.button_qss(bool(self.dark_mode), pad="5px 14px"))
        self.src_btn_priority.clicked.connect(self._src_on_priority)
        row2.addWidget(self.src_btn_priority)
        lab_prio_tip = QLabel("各平台按什么顺序试音源、哪个坏了 —— 可检测 / 调序 / 禁用")
        lab_prio_tip.setStyleSheet("color:#888; font-size:12px;")
        row2.addWidget(lab_prio_tip)
        row2.addStretch(1)
        layout.addLayout(row2)

        self.src_list = QListWidget()
        self.src_list.setAlternatingRowColors(False)
        layout.addWidget(self.src_list, 1)

        self.src_status = QLabel("外部音源检测中...")
        self.src_status.setStyleSheet("color:#888;font-size:12px;")
        layout.addWidget(self.src_status)

        layout.addWidget(self._build_cache_box())
        # §2026-09-23：这里原来还有一份 `_build_lyric_box()`（歌词下载设置）。它与「音频设置」
        # 页里那份**重复**，属性被覆盖后本页成了"假控件" —— `_on_dl_lyric_changed()` 读的是
        # `self.cb_dl_lyric`，也就是**另一页那份**的状态：实测在音频设置取消勾选，
        # 配置里却存成 True。按文档，「歌词下载」归**音频设置**（与下载目录/音质/缓存保留同页），
        # 这里不再建它。
        self._src_refresh_cache_info()      # §项 K：进页即显示当前缓存条数

        self._src_checks = []          # [(QCheckBox, file)] 供全选/扫描收集
        self._src_batch = None         # 全选批量切换：{"gen", "pending": set(files), "checked"}
        self._src_batch_gen = 0
        # §2026-09-21 代码审查修复：这里原本又 connect 了一次 `_src_refreshed` /
        # `_src_op_done`（__init__ 里已经连过），于是每次刷新回调被触发**两遍**：
        # 音源列表整张重建两次；"全选/扫描"的 `_src_bulk_pending` 双倍递减 → 提前报
        # "已全部启用"。连接只在 `__init__` 里做一次。
        self._src_refresh()
        return w

    # ---------------- §项 K 缓存管理（从"在线音乐"对话框挪来，并加二次确认） ----------------
    def _on_settings_tab_changed(self, idx):
        """切到「音源管理」页时刷新缓存统计（§项 K）"""
        try:
            if self._tabs.widget(idx) is getattr(self, "_sources_tab", None):
                self._src_refresh_cache_info()
        except Exception:  # noqa: BLE001
            pass

    def _build_cache_box(self):
        """缓存清理入口：**原先挂在在线音乐对话框的音源行上，紧挨常用按钮，误点一下就把
        全部直链/整首缓存清光**（用户 2026-09-19 反馈"太危险"）。现移到设置 → 音源管理，
        并改为：先显示条数 → 点击弹二次确认 → 才执行。"""
        box = QGroupBox("缓存")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(10, 8, 10, 10)
        bl.setSpacing(6)

        # 2026-11-13（用户）：删除「歌曲直链缓存……」整段说明文字。

        self.src_cache_info = QLabel("正在统计...")
        self.src_cache_info.setStyleSheet("color:#888;font-size:12px;")
        bl.addWidget(self.src_cache_info)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.src_btn_clear_url = QPushButton("清理歌曲 URL 缓存")
        self.src_btn_clear_url.setToolTip("清除已解析的歌曲直链缓存（下次播放会重新解析音源，可能变慢）。"
                                          "不会删除已下载或已缓存音频文件。")
        self.src_btn_clear_audio = QPushButton("清理本地缓存音频")
        self.src_btn_clear_audio.setToolTip("删除播放成功后自动缓存的整首音频文件。"
                                            "已下载到「下载目录」的文件不受影响。")
        # §8.140（用户）：坏链表**不需要界面可见**，但要有清理入口 —— 就放在这排红色按钮里
        self.src_btn_clear_bad = QPushButton("清理坏链接记录")
        self.src_btn_clear_bad.setToolTip(
            "把音源「连续失败 5 次 → 第一轮不再尝试」的记账全部清零。\n"
            "源大多会自愈，长期不用后想让所有源都重新上场就点这里。")
        self.src_btn_clear_url.clicked.connect(lambda: self._src_on_clear_cache("url"))
        self.src_btn_clear_audio.clicked.connect(lambda: self._src_on_clear_cache("audio"))
        self.src_btn_clear_bad.clicked.connect(lambda: self._src_on_clear_cache("bad"))
        for b in (self.src_btn_clear_url, self.src_btn_clear_audio,
                  self.src_btn_clear_bad):
            b.setCursor(Qt.PointingHandCursor)
            # 橙红描边：与"常规操作"按钮区分，提示这是破坏性操作。
            # §2026-09-21（用户第 4 条）："两个清理缓存的红色字体边框别动，配色可以符合
            # 白天黑夜模式" —— 描边保留，色值改成随主题走（浅色底上 #FF8A65 太淡看不清，
            # 深色底上深红又发闷，所以浅色用 #E64A19、深色用 #FF8A65）。
            b.setStyleSheet(config.danger_button_qss(bool(self.dark_mode)))
            row.addWidget(b)
        row.addStretch(1)
        bl.addLayout(row)
        return box

    def _build_lyric_box(self):
        """§项 O 歌词下载偏好：**默认值**（下载对话框里每次仍可临时改，改完即写回这里）。

        歌词用于后续字幕功能：与歌曲同名（`track.mp3` → `track.lrc`）、带时间轴。
        编码默认 UTF-8 带 BOM（洛雪同做法）——Windows 播放器/字幕软件多靠 BOM 判 UTF-8，
        不带 BOM 常被当成 ANSI 显示成乱码。
        """
        box = QGroupBox("歌词下载")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(10, 8, 10, 10)
        bl.setSpacing(6)

        # §2026-09-21 用户："设置-歌词下载，取消文本说明" —— 整段说明删掉（选项本身够直白）
        row = QHBoxLayout()
        row.setSpacing(12)
        self.cb_dl_lyric = QCheckBox("下载歌曲时同时保存歌词")
        self.cb_dl_lyric.setCursor(Qt.PointingHandCursor)
        self.cb_dl_lyric.setToolTip("关闭后，下载与「下载并加入列表」都不再取歌词")
        row.addWidget(self.cb_dl_lyric)

        self.cb_dl_lyric_tr = QCheckBox("合并翻译")
        self.cb_dl_lyric_tr.setCursor(Qt.PointingHandCursor)
        self.cb_dl_lyric_tr.setToolTip("把翻译歌词按主歌词时间轴过滤后合并进同一个 .lrc")
        row.addWidget(self.cb_dl_lyric_tr)

        row.addWidget(QLabel("编码："))
        self.cb_dl_lyric_enc = QComboBox()
        self.cb_dl_lyric_enc.addItem("UTF-8（带 BOM，推荐）", "utf8")
        self.cb_dl_lyric_enc.addItem("GBK（老播放器）", "gbk")
        self.cb_dl_lyric_enc.setMaximumWidth(150)
        self.cb_dl_lyric_enc.setToolTip("UTF-8 带 BOM 兼容性最好；仅当播放器把 UTF-8 显示成乱码时才改用 GBK")
        row.addWidget(self.cb_dl_lyric_enc)
        row.addStretch(1)
        bl.addLayout(row)

        # §2026-09-21 用户第 2 条：播放的歌曲没有歌词时，自动去取一份并显示
        self.cb_lyric_autofill = QCheckBox("自动补充下载歌词")
        self.cb_lyric_autofill.setCursor(Qt.PointingHandCursor)
        self.cb_lyric_autofill.setToolTip(
            "当前播放的歌曲没有歌词时，自动联网取一份歌词、保存并立即显示"
            "（本地歌曲按文件名里的曲名/歌手去搜；找不到就安静跳过）")

        # §8.259（用户 2026-11-08）：封面也要自动补充（本地歌曲没有内嵌封面时）
        self.cb_cover_autofill = QCheckBox("自动补充下载封面")
        self.cb_cover_autofill.setCursor(Qt.PointingHandCursor)
        self.cb_cover_autofill.setToolTip(
            "本地歌曲没有内嵌封面时，自动按曲名/歌手联网找一张封面、尽量写进音频标签，"
            "并立刻显示（找不到就安静跳过；不会覆盖已有封面）")
        # 2026-11-13（用户）：两个「自动补充」并到同一行。
        arow = QHBoxLayout()
        arow.setSpacing(16)
        arow.addWidget(self.cb_lyric_autofill)
        arow.addWidget(self.cb_cover_autofill)
        arow.addStretch(1)
        bl.addLayout(arow)

        # §2026-09-23（用户："看看能否借用专业的歌词网站"）：LRCLIB 专业歌词库**兜底**
        self.cb_lrclib = QCheckBox("用 LRCLIB 歌词库兜底")
        self.cb_lrclib.setCursor(Qt.PointingHandCursor)
        self.cb_lrclib.setToolTip(
            "四个音乐平台都找不到歌词时，再向 LRCLIB（专业歌词库，免注册）要一次。\n"
            "好处：它是按**录音版本**登记的，同名多版本（DJ版/现场版）用时长相配更准，"
            "也常有平台侧缺失的冷门歌。\n"
            "关掉不影响已能取到的歌词 —— 它只在「都没找到」时才被调用。")
        bl.addWidget(self.cb_lrclib)

        # 回填当前值（读配置失败也不能让设置窗打不开）
        try:
            self.cb_dl_lyric.setChecked(bool(config.download_lyric_enabled()))
            self.cb_dl_lyric_tr.setChecked(bool(config.download_lyric_translation()))
            self.cb_lyric_autofill.setChecked(bool(config.lyric_autofill_enabled()))
            self.cb_cover_autofill.setChecked(bool(config.cover_autofill_enabled()))
            self.cb_lrclib.setChecked(bool(config.lrclib_enabled()))
            _i = self.cb_dl_lyric_enc.findData(config.lyric_file_format())
            if _i >= 0:
                self.cb_dl_lyric_enc.setCurrentIndex(_i)
        except Exception:  # noqa: BLE001
            self.cb_dl_lyric.setChecked(True)
            self.cb_dl_lyric_tr.setChecked(True)
            self.cb_lyric_autofill.setChecked(True)
            self.cb_cover_autofill.setChecked(True)
            self.cb_lrclib.setChecked(True)
        self.cb_dl_lyric_tr.setEnabled(self.cb_dl_lyric.isChecked())
        self.cb_dl_lyric_enc.setEnabled(self.cb_dl_lyric.isChecked())

        # 即时生效（与音源勾选一致，不依赖「保存」按钮）
        self.cb_dl_lyric.toggled.connect(self._on_dl_lyric_changed)
        self.cb_dl_lyric_tr.toggled.connect(self._on_dl_lyric_changed)
        self.cb_dl_lyric_enc.currentIndexChanged.connect(self._on_dl_lyric_changed)
        self.cb_lyric_autofill.toggled.connect(self._on_dl_lyric_changed)
        self.cb_cover_autofill.toggled.connect(self._on_dl_lyric_changed)
        self.cb_lrclib.toggled.connect(self._on_dl_lyric_changed)
        return box

    def _on_dl_lyric_changed(self, *args):
        """歌词偏好即时写盘（并联动子控件可用性）"""
        on = bool(self.cb_dl_lyric.isChecked())
        self.cb_dl_lyric_tr.setEnabled(on)
        self.cb_dl_lyric_enc.setEnabled(on)
        try:
            cfg = config.av_load_config()
            cfg["download_lyric"] = on
            cfg["download_lyric_translation"] = bool(self.cb_dl_lyric_tr.isChecked())
            cfg["lyric_file_format"] = self.cb_dl_lyric_enc.currentData() or "utf8"
            cfg["lyric_autofill"] = bool(self.cb_lyric_autofill.isChecked())
            cfg["cover_autofill"] = bool(self.cb_cover_autofill.isChecked())
            cfg["lrclib"] = bool(self.cb_lrclib.isChecked())
            if not config.av_save_config(cfg):          # AUD-134
                log_once("settings.lyric_pref_fail",
                         "[设置] 歌词偏好写入配置失败")
        except Exception as e:  # noqa: BLE001
            log_once("settings.lyric_pref_fail",
                     f"[设置] 歌词偏好写盘异常：{str(e)[:120]}")

    @staticmethod
    def _src_cache_counts():
        """(直链缓存条数, 本地缓存音频首数, 音频字节数, 其中带歌词条数)"""
        import core.lx_bridge as lxbridge
        n_url = 0
        try:
            n_url = int(lxbridge.url_cache_stats().get("count") or 0)
        except Exception:  # noqa: BLE001
            pass
        n_audio, n_bytes, n_lyric = 0, 0, 0
        try:
            st = _audio_cache.stats()
            n_audio = int(st.get("count") or 0)
            n_bytes = int(st.get("bytes") or 0)
            n_lyric = int(st.get("lyrics") or 0)     # §项 O：播放时顺带缓存的歌词数
        except Exception:  # noqa: BLE001
            pass
        return n_url, n_audio, n_bytes, n_lyric

    def _src_refresh_cache_info(self):
        """刷新缓存统计文字 + 按钮可用性（空缓存时按钮置灰，避免无意义点击）"""
        try:
            n_url, n_audio, n_bytes, n_lyric = self._src_cache_counts()
        except Exception:  # noqa: BLE001
            n_url = n_audio = n_bytes = n_lyric = 0
        extra = f"，其中 {n_lyric} 首含歌词" if n_lyric > 0 else ""
        # §8.115：有收藏缓存时如实标出来（它们在退出清理时会被保留）
        try:
            st = _audio_cache.stats()
            n_fav = int(st.get("favorites") or 0)
            if st.get("keep_favorites") and n_fav > 0:
                extra += f"，其中 {n_fav} 首已收藏（永久保留）"
        except Exception:  # noqa: BLE001
            pass
        self.src_cache_info.setText(
            f"歌曲 URL 缓存：{n_url} 条　|　本地缓存音频：{n_audio} 首"
            f"（{n_bytes / 1024 / 1024:.1f}MB{extra}）")
        self.src_btn_clear_url.setEnabled(n_url > 0)
        self.src_btn_clear_audio.setEnabled(n_audio > 0)

    def _src_on_clear_cache(self, kind):
        """清理缓存（破坏性）：**先二次确认**再执行，并回报数量。"""
        import core.lx_bridge as lxbridge
        n_url, n_audio, n_bytes, n_lyric = self._src_cache_counts()
        if kind == "url":
            if n_url <= 0:
                self.src_status.setText("歌曲 URL 缓存已是空的，无需清理")
                return
            if not FramelessMessageBox.yes_no(
                    self, "确认清理",
                    f"清除全部 {n_url} 条歌曲直链缓存？\n\n"
                    f"不会删除已下载或已缓存音频文件；但下次播放每首歌都会重新解析音源，"
                    f"可能变慢，音源不稳定时也可能解析失败。"):
                self.src_status.setText("已取消清理")
                return
            try:
                removed = lxbridge.invalidate_url_cache()
            except Exception as e:  # noqa: BLE001
                self.src_status.setText(f"清理失败：{e}")
                return
            self.src_status.setText(f"已清理 {removed} 条歌曲 URL 缓存（下次播放将重新解析）")
        elif kind == "bad":
            # §8.140（用户）：清空坏链表（后端 `/priority` 的 clearBad）
            if not FramelessMessageBox.yes_no(
                    self, "确认清理",
                    "清空音源「坏链接」记账？\n\n"
                    "失败 5 次以上、当前在自动流程第一轮**不再被尝试**的音源会全部恢复上场。\n"
                    "不会改动你的手动顺序、按平台禁用与标红。"):
                self.src_status.setText("已取消清理")
                return
            try:
                lxbridge.priority_clear_bad()
            except Exception as e:  # noqa: BLE001
                self.src_status.setText(f"清理失败：{e}")
                return
            self.src_status.setText("已清空坏链接记录（所有音源恢复参与第一轮）")
        else:
            if n_audio <= 0:
                self.src_status.setText("本地缓存音频已是空的，无需清理")
                return
            if not FramelessMessageBox.yes_no(
                    self, "确认清理",
                    f"删除 {n_audio} 首本地缓存音频（约 {n_bytes / 1024 / 1024:.1f}MB）"
                    + (f"，其中 {n_lyric} 首含歌词（会一并删除）" if n_lyric > 0 else "")
                    + "？\n\n"
                    f"这些是播放成功后自动落盘的整首文件（未收藏的会按「保留启动次数/天数」"
                    f"淘汰；收藏过的默认**永久保存**，但这里的手动清理照样会删，"
                    f"收藏本身不受影响）；再次播放该歌曲会重新联网解析并缓存。"
                    f"已下载到「下载目录」的文件不受影响。"):
                self.src_status.setText("已取消清理")
                return
            try:
                removed = _audio_cache.clear()
            except Exception as e:  # noqa: BLE001
                self.src_status.setText(f"清理失败：{e}")
                return
            self.src_status.setText(f"已删除 {removed} 首本地缓存音频")
        self._src_refresh_cache_info()

    def _src_emit(self, sig, *args):
        """后台线程 → 主线程序列发信号；窗口已销毁时安静放弃。

        AUD-131：设置窗关掉后线程还在跑，原来 `emit` 会抛
        `RuntimeError: Internal C++ object already deleted`，把整段结果丢掉（日志里一堆）。
        """
        try:
            sig.emit(*args)
        except RuntimeError:
            pass

    def _src_refresh(self, reload=False):
        """后台拉取音源列表（reload=True 时先热重载 sources 目录再拉取）"""

        def run():
            try:
                import core.lx_bridge as lxbridge
                lxbridge.ensure_server()
                if reload:
                    # 清空服务端"失败源冷却表"：只 reload 不冷却清空的话，刚失败过的源在
                    # 冷却期内仍不参与解析，用户会觉得"明明刷新了却没用"。在线音乐那个
                    # 按钮原先就是两个都做，搬过来必须保持同样语义。
                    try:
                        lxbridge.clear_cooldown()
                    except Exception:  # noqa: BLE001
                        pass
                    lxbridge.reload_sources()
                    # 通知常驻的在线音乐面板重查可用平台
                    # （走组合根注入的回调，不用模块级全局信号：本项目 UI 模块有
                    #  `ui_xxx` / `ui.ui_xxx` 两种导入路径，全局信号会落到另一份模块对象上）
                    if callable(self._on_sources_reload):
                        try:
                            self._on_sources_reload()
                        except Exception:  # noqa: BLE001
                            pass
                self._src_emit(self._src_refreshed, lxbridge.list_sources())
            except Exception as e:  # noqa: BLE001
                self._src_emit(self._src_refreshed, e)

        threading.Thread(target=run, daemon=True).start()

    def _src_on_reload(self):
        """「刷新音源」按钮（从在线音乐面板搬来，用户 §2026-09-20）"""
        self.src_status.setText("音源热重载中...（含清空失败源冷却）")
        self._src_refresh(reload=True)

    def _src_on_refreshed(self, result):
        if isinstance(result, Exception):
            self.src_status.setText(f"音源列表获取失败：{result}")
            return
        self.src_list.clear()
        self._src_checks = []
        dark = bool(getattr(self.parent(), "dark_mode", True))
        fg = "#E8E8E8" if dark else "#222222"
        sub = "#9A9A9A" if dark else "#888888"
        ok_c = "#5FCB5F" if dark else "#2E9E44"
        bad_c = "#FF6B6B" if dark else "#C62828"
        for s in result or []:
            name = s.get("name") or "（未命名）"
            file = s.get("file") or ""
            plats = ",".join(s.get("platforms") or []) or "-"
            ok = s.get("ok")
            enabled = s.get("enabled", True)
            note = s.get("note") or ""
            item = QListWidgetItem()
            item.setData(Qt.UserRole, s)
            item.setToolTip(f"文件：{file}\n平台：{plats}\n状态：{'可用' if ok else '不可用'}{'；' + note if note else ''}")
            # 两行布局：第1行 = 勾选 + 音源名 + 状态；第2行 = 平台 + 备注。
            # 高 ~48px，超长文本由 _ElideLabel 省略号截断（完整文本在 tooltip），不撑宽/不截断
            row_w = QWidget()
            rv = QVBoxLayout(row_w)
            rv.setContentsMargins(8, 4, 8, 4)
            rv.setSpacing(2)
            top = QHBoxLayout()
            top.setSpacing(8)
            cb = QCheckBox()
            cb.setChecked(bool(enabled))
            cb.setToolTip("勾选=启用该音源（即时生效，未勾选仍保留在列表）")
            cb.toggled.connect(lambda chk, f=file: self._src_on_toggle(f, chk))
            top.addWidget(cb)
            lbl_name = _ElideLabel(name)
            lbl_name.setStyleSheet(f"color:{fg};font-size:13px;font-weight:bold;background:transparent;")
            top.addWidget(lbl_name, 1)
            st = "可用" if ok else ("已停用" if not enabled else "不可用")
            st_c = ok_c if ok else sub
            lbl_st = QLabel(st)
            lbl_st.setStyleSheet(f"color:{st_c};font-size:11px;background:transparent;")
            top.addWidget(lbl_st)
            rv.addLayout(top)
            sub_l = QHBoxLayout()
            sub_l.setSpacing(8)
            lbl_plat = _ElideLabel(f"平台：{plats}")
            lbl_plat.setStyleSheet(f"color:{sub};font-size:11px;background:transparent;")
            sub_l.addWidget(lbl_plat, 1)
            if note and not ok:
                lbl_note = QLabel("⚠ " + note[:32])
                lbl_note.setStyleSheet(f"color:{bad_c};font-size:11px;background:transparent;")
                lbl_note.setToolTip(note)
                sub_l.addWidget(lbl_note)
            rv.addLayout(sub_l)
            self._src_checks.append((cb, file))
            item.setSizeHint(row_w.sizeHint())
            self.src_list.addItem(item)
            self.src_list.setItemWidget(item, row_w)
        n = len(result or [])
        self.src_status.setText(f"共 {n} 个音源（勾选即启用，未勾选保留在列表）" if n else "外部音源：已启动但目录为空（可扫描/导入）")
        # 同步「全部选择」复选态（不触发信号）
        self.src_cb_all.blockSignals(True)
        self.src_cb_all.setChecked(bool(self._src_checks) and all(cb.isChecked() for cb, _ in self._src_checks))
        self.src_cb_all.blockSignals(False)

    def _src_on_toggle_all(self, checked):
        """全部选择：勾选/取消勾选所有音源（各自即时热生效）。

        AUD-132：用批次号 + 待完成集合归集，结果只认**当前批次**；中途单点某一项
        不会把旧批次减错，重复点全选也不会提前报完成。
        """
        changed = [(cb, f) for cb, f in self._src_checks if cb.isChecked() != checked]
        if not changed:
            return
        self._src_batch_gen += 1
        self._src_batch = {"gen": self._src_batch_gen,
                           "pending": {f for _cb, f in changed},
                           "checked": bool(checked)}
        self.src_status.setText(("全部启用中" if checked else "全部停用中") + f"…（{len(changed)} 个）")
        for cb, _f in changed:
            cb.setChecked(checked)   # 触发各自 toggled → _src_on_toggle 即时热生效

    def _src_on_toggle(self, file, checked):
        """勾选/取消勾选音源 → 立即热生效（后台线程，避免卡设置窗口）"""
        batch = self._src_batch
        gen = batch["gen"] if batch is not None else None

        def run():
            try:
                import core.lx_bridge as lxbridge
                # AUD-131：全选时最多 4 路并发，其余排队等信号量
                with _SRC_TOGGLE_SEM:
                    lxbridge.ensure_server()
                    res = lxbridge.set_source_enabled(file, checked)
                self._src_emit(self._src_op_done,
                               {"toggle": res, "file": file, "gen": gen})
            except Exception as e:  # noqa: BLE001
                self._src_emit(self._src_op_done,
                               {"toggle_error": e, "file": file, "gen": gen})

        self.src_status.setText(("启用中" if checked else "停用中") + f"：{file} ...")
        threading.Thread(target=run, daemon=True).start()

    def _src_on_scan(self):
        """扫描音源：只扫描已勾选项，扫描失败的自动取消勾选（后台线程）

        §2026-09-23（项②）：改走 `scan_sources(on_progress=...)` 的**分批**模式 ——
        每批回来刷新一次"扫描 x/y"，不再全程只显示一个静止的"扫描中"；
        同时客户端超时放宽到 120s（原 40s 是「桥接服务请求失败：timed out」的成因）。
        """
        checked_files = [f for cb, f in self._src_checks if cb.isChecked()]
        if not checked_files:
            self.src_status.setText("没有已勾选的音源可扫描（先勾选或点「全部选择」）")
            return
        total = len(checked_files)
        self.src_status.setText(f"扫描 {total} 个已勾选音源...")

        def run():
            try:
                import core.lx_bridge as lxbridge
                lxbridge.ensure_server()
                r = lxbridge.scan_sources(
                    checked_files,
                    on_progress=lambda done, tot: self._src_emit(self._src_progress, done, tot))
                failed = [x for x in (r.get("results") or []) if not x.get("ok")]
                # 扫描失败的自动取消勾选（即时热生效）
                for x in failed:
                    try:
                        lxbridge.set_source_enabled(x["file"], False)
                    except Exception:
                        pass
                self._src_emit(self._src_op_done,
                               {"scan": r, "failed": [x.get("name") or x.get("file") for x in failed]})
            except Exception as e:  # noqa: BLE001
                self._src_emit(self._src_op_done, e)

        threading.Thread(target=run, daemon=True).start()

    def _src_on_progress(self, done, total):
        """扫描进度（主线程槽，由 `_src_progress` 信号投递）"""
        self.src_status.setText(f"扫描音源 {done}/{total}...")

    def _src_on_local_import(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "导入本地音源（洛雪 userApi 脚本，支持多选）", "", "音源脚本 (*.js);;所有文件 (*.*)")
        if not paths:
            return
        self.src_status.setText(f"本地导入 {len(paths)} 个音源...")
        threading.Thread(target=self._src_import_worker, args=("local", paths), daemon=True).start()

    def _src_on_online_import(self):
        dlg = _SourceImportDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        url = dlg.url().strip()
        if not url:
            self.src_status.setText("在线导入：地址为空")
            return
        self.src_status.setText(f"在线导入中：{url[:60]} ...")
        threading.Thread(target=self._src_import_worker,
                         args=("online", url, dlg.proxy()), daemon=True).start()

    def _src_on_open_dir(self):
        """在资源管理器里打开**音源脚本目录**（用户 §2026-09-23）。

        为什么要有这个按钮：「本地导入 / 在线导入」的产物（`.js`）都落在
        `tools/lx-source-bridge/sources/`，用户想看一眼、手工改一改、删掉某个音源，
        原先都得自己去翻目录。这里直接打开它，并在状态行写出路径 ——
        路径本身也很有用（打包后目录结构不同、或用户想拷给别人时）。

        目录不存在时**如实提示**而不是静默无反应：`open_folder()` 对不存在的目录是
        直接 return 的（它不抛），那样用户只会觉得"点了没反应"。
        """
        import core.lx_bridge as lxbridge
        path = lxbridge.sources_dir()
        if not os.path.isdir(path):
            self.src_status.setText(f"音源目录不存在：{path}")
            FramelessMessageBox.warning(
                self, "音源目录不存在",
                f"没有找到音源脚本目录：\n{path}\n\n"
                "它应该随程序一起提供（tools\\lx-source-bridge\\sources）。\n"
                "若你是在打包版里看到这条，说明打包时没有带上 tools 目录。")
            return
        open_folder(path)
        self.src_status.setText(f"已打开音源目录：{path}")

    def _src_on_priority(self):
        """打开「音源优先级管理」（§2026-09-23 用户提议）。

        功能全在对话框里（数据与动作都走桥接 `/priority`），这里只负责开窗；
        关掉后顺手刷一下本页的勾选状态，免得两处显示不一致。
        """
        try:
            from ui_source_priority import SourcePriorityDialog
        except ImportError:                     # 双路导入兜底（`ui_xxx` / `ui.ui_xxx`）
            from ui.ui_source_priority import SourcePriorityDialog
        dlg = SourcePriorityDialog(parent=self, dark_mode=self.dark_mode)
        dlg.exec()
        self.src_status.setText("音源优先级已更新（该页不影响勾选/启用状态）")

    def _src_import_worker(self, kind, arg, proxy=""):
        try:
            import core.lx_bridge as lxbridge
            lxbridge.ensure_server()
            if kind == "local":
                if isinstance(arg, (list, tuple)):
                    self._src_emit(self._src_op_done, lxbridge.import_local_sources(list(arg)))
                else:
                    self._src_emit(self._src_op_done, lxbridge.import_local_source(arg))
            else:
                self._src_emit(self._src_op_done, lxbridge.import_online_source(arg, proxy=proxy))
        except Exception as e:  # noqa: BLE001
            self._src_emit(self._src_op_done, e)

    def _src_batch_done(self, gen, file):
        """批次里某项结束（成功或失败）时从待完成集合扣掉；返回当前批次是否收齐。

        AUD-132：只认同批次号，避免旧批次的迟到结果把新批次减错。
        """
        batch = self._src_batch
        if batch is None or gen != batch.get("gen"):
            return False
        batch["pending"].discard(file)
        if batch["pending"]:
            return False
        self._src_batch = None
        return True

    def _src_on_op_done(self, result):
        if isinstance(result, Exception):
            self._src_batch = None
            self.src_status.setText(f"操作失败：{result}")
            return
        info = result if isinstance(result, dict) else {}
        if "toggle_error" in info:
            err = info.get("toggle_error")
            if self._src_batch_done(info.get("gen"), info.get("file")):
                self.src_status.setText("全部切换完成（有失败项）")
                self._src_refresh()
            else:
                self.src_status.setText(f"操作失败：{err}")
            return
        if "toggle" in info:
            batch = self._src_batch
            if batch is not None and info.get("gen") == batch.get("gen"):
                if self._src_batch_done(info.get("gen"), info.get("file")):
                    self.src_status.setText(
                        f"已{'全部启用' if batch['checked'] else '全部停用'}音源")
                    self._src_refresh()
                else:
                    self.src_status.setText(
                        ("全部启用中" if batch["checked"] else "全部停用中")
                        + f"…（还剩 {len(batch['pending'])} 个）")
                return
            sub = info.get("toggle") or {}
            file = sub.get("file") or info.get("file") or ""
            enabled = sub.get("enabled")
            if enabled is not None:
                self.src_status.setText(f"音源「{file}」已{'启用' if enabled else '停用'}")
            self._src_refresh()
            return
        if "scan" in info:
            results = info["scan"].get("results") or []
            ok_n = sum(1 for x in results if x.get("ok"))
            failed = info.get("failed") or []
            self.src_status.setText(
                f"扫描完成：{ok_n} 个可用" + (f"，{len(failed)} 个失败已自动取消勾选：{'、'.join(failed[:3])}" if failed else ""))
            self._src_refresh()
            return
        file = info.get("file") or ""
        enabled = info.get("enabled")
        if enabled is not None:
            self.src_status.setText(f"音源「{file}」已{'启用' if enabled else '停用'}")
        else:
            name = info.get("name") or ""
            loaded = info.get("loaded")
            self.src_status.setText(f"导入成功：{name}（当前加载 {loaded} 个音源）")
        self._src_refresh()  # 操作后刷新列表状态



class _SourceImportDialog(FramelessDialog):
    """在线导入音源对话框：URL + 可选用公共代理（内置 GitHub 加速前缀）。

    AUD-136：改走项目统一的 `FramelessDialog` —— 自绘标题栏、跟随主题，不再带系统边框。
    """

    def __init__(self, parent=None):
        dark = bool(getattr(parent, "dark_mode", True)) if parent is not None else True
        super().__init__(parent, title="在线导入音源", min_width=520, min_height=260,
                         geometry_key="source_import", default_size=(560, 300),
                         show_pin=False)
        self.dark_mode = dark
        # §8.265：跟随主题令牌（含封面取色染色），不再写死 #2B2B2B
        try:
            from core import theme as _theme
            _c = _theme.theme_colors(dark)
            sub = _c["sub"].name()
        except Exception:  # noqa: BLE001
            sub = "#9A9A9A" if dark else "#888888"
        root = self.content_layout
        root.setContentsMargins(16, 12, 16, 16)
        root.setSpacing(10)

        hint = QLabel("粘贴音源脚本直链（支持洛雪 userApi 的 .js 地址，如 GitHub raw 链接）。"
                      "若直连失败，可勾选公共代理加速。")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{sub};font-size:12px;")
        root.addWidget(hint)

        self.edit_url = ChineseLineEdit()
        self.edit_url.setPlaceholderText("https://raw.githubusercontent.com/.../xxx.js")
        root.addWidget(self.edit_url)

        self.cb_proxy = QCheckBox("使用公共代理（GitHub 等海外资源加速）")
        self.cb_proxy.toggled.connect(
            lambda on: self.cmb_proxy.setEnabled(on) if hasattr(self, "cmb_proxy") else None)
        root.addWidget(self.cb_proxy)

        pr = QHBoxLayout()
        pr.setSpacing(6)
        pr.addWidget(QLabel("代理："))
        self.cmb_proxy = QComboBox()
        self.cmb_proxy.setEnabled(False)
        for label, _val in config.SOURCE_PROXIES[1:]:
            self.cmb_proxy.addItem(label)
        self.cmb_proxy.setCurrentIndex(0)
        self.cmb_proxy.setMinimumWidth(280)
        pr.addWidget(self.cmb_proxy, 1)
        root.addLayout(pr)

        br = QHBoxLayout()
        br.addStretch(1)
        btn_ok = QPushButton("导入")
        btn_ok.setCursor(Qt.PointingHandCursor)
        btn_ok.clicked.connect(self.accept)
        btn_cancel = QPushButton("取消")
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        br.addWidget(btn_ok)
        br.addWidget(btn_cancel)
        root.addLayout(br)
        self.edit_url.setFocus()
        self._finalize_frameless()

    def url(self):
        return self.edit_url.text()

    def proxy(self):
        if not self.cb_proxy.isChecked():
            return ""
        idx = self.cmb_proxy.currentIndex()
        if 0 <= idx < len(config.SOURCE_PROXIES[1:]):
            return config.SOURCE_PROXIES[1:][idx][1]
        return ""


class AboutDialog(FramelessDialog):
    """「关于」弹窗（2026-11-13 用户）：主界面左上角图标菜单 →「关于」。

    内容：产品名 / 版本号 / 更新日期 / 依赖版本 / 开发人员。
    日期与版本都来自 `config`：打包后日期取 exe 的修改时间（每次构建自动刷新），
    版本号取 `config.APP_VERSION`，不用在 UI 里再写一遍。
    """

    def __init__(self, parent=None, dark_mode=None):
        super().__init__(parent, title="关于", min_width=430, min_height=320,
                         geometry_key="about", default_size=(460, 380),
                         show_pin=False)
        self.dark_mode = (config.DARK_MODE_DEFAULT if dark_mode is None
                          else bool(dark_mode))
        lay = self.content_layout
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(6)

        name = QLabel("听雪播放器")
        name.setStyleSheet("font-size:24px; font-weight:bold;")
        lay.addWidget(name)

        ver = QLabel(config.APP_VERSION)
        ver.setStyleSheet("color:#8a8a92; font-size:13px;")
        lay.addWidget(ver)

        date = QLabel(f"更新日期：{config.app_build_date()}")
        date.setStyleSheet("color:#8a8a92; font-size:12px;")
        lay.addWidget(date)

        lay.addSpacing(12)
        for line in (f"FFmpeg V {config.DEP_FFMPEG_VERSION}",
                     f"libmpv V {config.DEP_LIBMPV_VERSION}",
                     f"Qt V {config.DEP_QT_VERSION}",
                     f"Python V {config.DEP_PYTHON_VERSION}"):
            lbl = QLabel(line)
            lbl.setStyleSheet("font-size:12px;")
            lay.addWidget(lbl)

        lay.addSpacing(12)
        sign = QLabel("听雪播放器开放人员：")
        sign.setStyleSheet("font-size:13px; font-weight:bold;")
        lay.addWidget(sign)
        names = QLabel("LiRui  DeepSeek  DouBao")
        names.setStyleSheet("font-size:13px;")
        lay.addWidget(names)

        lay.addStretch(1)
        br = QHBoxLayout()
        br.addStretch(1)
        btn = QPushButton("关闭")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setMinimumWidth(84)
        btn.clicked.connect(self.reject)
        br.addWidget(btn)
        lay.addLayout(br)
        self._finalize_frameless()


