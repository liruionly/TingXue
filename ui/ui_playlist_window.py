# -*- coding: utf-8 -*-
"""本地音乐列表窗口（左下）。

标题栏下方是**选项卡**：每个选项卡 = 一个本地播放列表。
  · 默认有一个「默认」选项卡，其右侧是「+」（新增列表，默认名 `列表N`）；
  · 右键选项卡 → 增加 / 修改（改名）/ 删除；
  · 选项卡可直接拖动排序（Qt 自带的 movable 行为，落位后同步模型）。

列表内容展示 `core.playlist.Playlist`：序号 + 文件名（超长省略）+ 时长（右对齐）。
支持双击播放、右键菜单（播放 / 音乐剪辑 / 移除 / 删除文件 / 打开位置 / 清空）、拖入文件添加、
**列表内拖拽排序**（§8.199，见 `ui_reorder_list`）。
时长由 `core.duration_probe.DurationProber` 后台回填（**不用 ffprobe**）。

本窗口**不认识** `PlaylistBook`：它只负责把用户操作转成信号，由 Project 层落到模型上。
"""
import json
import os
import threading
import time

from PySide6.QtCore import QObject, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QHBoxLayout, QLabel,
    QListWidgetItem, QMenu, QPushButton, QSizePolicy, QStyle, QStyledItemDelegate,
    QTabBar, QToolButton, QWidget,
)

import config
# 2.0 M3：本地条目也能加入自定义列表（与在线面板共用同一份数据文件）
try:
    import custom_lists as _clist
except ImportError:  # pragma: no cover
    from core import custom_lists as _clist
try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme
from ui_frameless_dialog import ChineseLineEdit
from ui_frameless_msgbox import FramelessInputBox, FramelessMessageBox
from ui_reorder_list import ROWS_MIME, ReorderListWidget
from ui_tiled_window import TiledWindow
from utils import format_ms, main_icon_path, open_folder, write_log

# 关键词推导（歌名 / 歌手）复用桥接里那套 —— 与在线面板右键"搜索"同一套取法
try:
    import core.lx_bridge as lxbridge
except Exception:  # noqa: BLE001  pragma: no cover
    lxbridge = None

# §8.214：删本地文件时要连带删同名 .lrc（与下载/自动补词同一套命名规则）
try:
    import lyrics as _lyrics
except Exception:  # noqa: BLE001
    try:
        from core import lyrics as _lyrics
    except Exception:  # noqa: BLE001
        _lyrics = None

# §8.219：右键「转换为 MP3」—— 复用剪辑模块的 ffmpeg 封装（探测 + 编码）
try:
    from editor import audio_editor as _audio_editor
except Exception:  # noqa: BLE001
    try:
        import audio_editor as _audio_editor
    except Exception:  # noqa: BLE001
        _audio_editor = None

try:
    from core.playlist import MediaItem
except Exception:  # noqa: BLE001  pragma: no cover
    MediaItem = None

# §8.221（用户）：各平台客户端下载的加密容器（ncm/kgm/qmc…）。
# 只用来**放开**"添加音乐"的文件过滤器与拖放过滤 —— 解密本身在组合根的导入链路里做
# （窗口不认识解密模块，与"窗口不碰播放状态/其它窗口"同一条分层）。
try:
    from core.audio_unlock import ENCRYPTED_EXTENSIONS as _ENC_EXTS
except Exception:  # noqa: BLE001
    try:
        from audio_unlock import ENCRYPTED_EXTENSIONS as _ENC_EXTS
    except Exception:  # noqa: BLE001
        _ENC_EXTS = ()

_IMPORT_EXTS = tuple(config.AUDIO_EXTENSIONS) + tuple(_ENC_EXTS)

_ROLE_INDEX = Qt.UserRole + 1
_ROLE_PATH = Qt.UserRole + 2

# §8.168 状态栏那三个图标按钮的尺寸。26×26 按钮 + 18 图标：
# 状态栏本来就矮（列表下面窄窄一条），按钮给大了会把列表挤矮。
_STATUS_BTN = 26
_STATUS_ICON = 18

# §8.219「转换为 MP3」的 3 个子菜单项：(文案, 码率 kbps)。None = 原码率（跟随源文件）。
_CONV_BITRATES = (("原码率", None), ("128K", 128), ("320K", 320))


def _try_remove(path):
    """静默删文件（失败只吞掉，交给调用方自己记日志）"""
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except Exception:  # noqa: BLE001
        pass


class _ConvertSignals(QObject):
    """后台转换为 MP3 的结果投递（(单个结果 dict) / (成功数, 失败数)）"""
    one_done = Signal(object)     # {"row_hint", "src", "dst", "error"}
    all_done = Signal(int, int)


def _convert_target_path(src):
    """转换目标：与源文件**同目录同名**，只把扩展名改成 .mp3；已有同名文件加 (n)。

    绝不覆盖用户已有的 mp3（转换结果要回到列表**原位置**，同名反倒最省事）。
    """
    base = os.path.splitext(src)[0]
    dst = base + ".mp3"
    n = 1
    while os.path.exists(dst) and os.path.abspath(dst) != os.path.abspath(src):
        dst = f"{base}({n}).mp3"
        n += 1
    return dst


class _ConvertThread(threading.Thread):
    """后台把一批文件转换成 MP3（ffmpeg 阻塞，不能放主线程）。

    逐个转换、逐个投递结果；失败的目标文件当场删掉（不留半成品）。
    """

    def __init__(self, jobs, bitrate, signals):
        super().__init__(daemon=True)
        self._jobs = list(jobs or [])
        self._bitrate = bitrate
        self._sig = signals

    def run(self):
        ok = fail = 0
        for row_hint, src in self._jobs:
            dst = ""
            try:
                dst = _convert_target_path(src)
                _audio_editor.convert_audio(src, dst, bitrate=self._bitrate)
                ok += 1
                self._sig.one_done.emit({"row_hint": row_hint, "src": src,
                                         "dst": dst, "error": ""})
            except Exception as e:  # noqa: BLE001
                fail += 1
                _try_remove(dst)
                self._sig.one_done.emit({"row_hint": row_hint, "src": src,
                                         "dst": "", "error": str(e)[:160]})
        self._sig.all_done.emit(ok, fail)


class _TabBar(QTabBar):
    """选项卡条：**宽度只跟内容走**，好让「+」一直紧贴在最后一个选项卡右侧。

    为什么必须覆写 `minimumSizeHint`（实测）：Qt 的 `QTabBar::minimumSizeHint()` 会给
    左右两个滚动箭头预留位置，本机实测是 **121px**。而 `QSizePolicy::Maximum` 的取值规则是
    "至少要给到 minimumSizeHint" —— 于是只有 1 张选项卡（48px 宽）时，选项卡条仍被撑到
    121px，「+」被推到 **76px 之外**（用户反馈的"「+」应一直靠近选项卡"就是这个）。

    这里把宽度下限放掉（高度保留），宽度交给 `sizeHint`（= 所有选项卡的自然宽度）与布局
    协商：内容少时刚好贴住、内容多时被压窄并自动出现滚动箭头。

    §8.228（用户 2026-11-02）：它还负责接住"从本地列表拖过来的曲目"——
    拖到哪张选项卡上释放，就把那几行移动到那个列表末尾（意图交给窗口 → 组合根）。
    """

    songs_dropped = Signal(object, int)   # (行号列表, 落点选项卡下标)

    def __init__(self, parent=None):
        super().__init__(parent)
        # `QTabBar` 默认不收外部拖放；movable 只负责"选项卡自己换位"。
        self.setAcceptDrops(True)

    @staticmethod
    def _rows_payload(e):
        """取出 `ui_reorder_list` 附带的 {kind, rows}；不是本地列表来的 → None。"""
        try:
            md = e.mimeData()
            if not md.hasFormat(ROWS_MIME):
                return None
            obj = json.loads(bytes(md.data(ROWS_MIME)).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(obj, dict) or obj.get("kind") != "local":
            return None
        rows = obj.get("rows")
        if not isinstance(rows, list) or not rows:
            return None
        try:
            return [int(r) for r in rows]
        except Exception:  # noqa: BLE001
            return None

    def dragEnterEvent(self, e):          # noqa: N802（Qt 命名）
        if self._rows_payload(e) is not None:
            e.acceptProposedAction()
            return
        super().dragEnterEvent(e)

    def dragMoveEvent(self, e):           # noqa: N802（Qt 命名）
        if self._rows_payload(e) is not None:
            e.acceptProposedAction()
            return
        super().dragMoveEvent(e)

    def dropEvent(self, e):               # noqa: N802（Qt 命名）
        rows = self._rows_payload(e)
        if rows is not None:
            i = self.tabAt(e.position().toPoint())
            if i >= 0:
                e.acceptProposedAction()
                self.songs_dropped.emit(rows, i)
                return
            e.ignore()                    # 落在选项卡条空白处 → 不是"移动到某个列表"
            return
        super().dropEvent(e)

    def minimumSizeHint(self):        # noqa: N802（Qt 命名）
        return QSize(0, super().minimumSizeHint().height())


class _TabRenameEdit(ChineseLineEdit):
    """选项卡上的**就地改名**输入框（§2026-09-21 用户："双击选项卡可直接修改名称文本"）。

    只多一件事：`Esc` 取消。回车/失焦提交走 `QLineEdit.editingFinished`（Qt 本来就有），
    Esc 不会触发 `editingFinished`，所以得自己发一个 `cancelled` 让外面收尾。
    继承 `ChineseLineEdit` 是为了右键菜单也随项目一致（中文）。
    """

    cancelled = Signal()

    def keyPressEvent(self, e):       # noqa: N802（Qt 命名）
        if e.key() == Qt.Key_Escape:
            e.accept()
            self.cancelled.emit()
            return
        super().keyPressEvent(e)


class _RowDelegate(QStyledItemDelegate):
    """一行：`序号  文件名（省略）  时长（右对齐，等宽）`"""

    def __init__(self, owner):
        super().__init__(owner)
        self._owner = owner

    def paint(self, painter, option, index):
        opt = option
        painter.save()
        # 背景（选中/悬浮）
        if opt.state & QStyle.State_Selected:
            painter.fillRect(opt.rect, QColor("#3a4a5e" if self._owner.dark_mode
                                             else "#dceffa"))
        elif opt.state & QStyle.State_MouseOver:
            painter.fillRect(opt.rect, QColor(128, 128, 128, 38))
        fg = QColor("#e8e8e8" if self._owner.dark_mode else "#222222")
        sub = QColor("#b8b8c2" if self._owner.dark_mode else "#6a6a72")
        r = opt.rect.adjusted(8, 0, -8, 0)

        idx = index.data(_ROLE_INDEX) or 0
        dur = index.data(Qt.DisplayRole) or ""
        name = index.data(Qt.UserRole) or ""

        # 序号
        painter.setPen(sub)
        ir = QRect(r.left(), r.top(), 26, r.height())
        painter.drawText(ir, Qt.AlignLeft | Qt.AlignVCenter, f"{idx:02d}")

        # 时长（右）
        dr = QRect(r.right() - 48, r.top(), 48, r.height())
        painter.setPen(sub)
        painter.drawText(dr, Qt.AlignRight | Qt.AlignVCenter, dur)

        # 曲名（中间，超长省略）
        nr = QRect(ir.right() + 4, r.top(), dr.left() - ir.right() - 12, r.height())
        # §2026-09-20 修复"播的是这首、高亮的却是上一首"：
        # `idx` 是**显示用序号（从 1 开始）**，`playing_index()` 是**列表下标（从 0 开始）**，
        # 早先直接拿这两个数比大小 → 恒不相等或错一行，强调色被画到真正播放行的**上一行**
        # （像素实测：播第 2 行时第 1 行的曲名变蓝、第 2 行仍是普通色）。
        # 改成统一用 **0 基行号** 比较，从根上避免这类错位。
        painter.setPen(self._owner.accent() if index.row() == self._owner.playing_row() else fg)
        painter.drawText(nr, Qt.AlignLeft | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(name, Qt.ElideMiddle, nr.width()))
        painter.restore()


class PlaylistWindow(TiledWindow):
    """本地音乐列表窗口（含多列表选项卡）。"""

    request_play_index = Signal(int)
    request_add_files = Signal(list)
    # ---- 多列表（选项卡）：只发意图，具体动作由 Project 层落到 PlaylistBook ----
    request_new_list = Signal()            # 点「+」
    request_switch_list = Signal(int)      # 切选项卡
    request_rename_list = Signal(int, str)  # 改名（名字已在窗口内收集好）
    request_delete_list = Signal(int)      # 删除
    request_move_list = Signal(int, int)   # 拖拽排序 (from, to)
    # §8.228（用户 2026-11-02）：把当前列表的选中行**移动到另一个本地列表**（行号, 目标列表下标）
    request_move_items = Signal(object, int)
    # §2026-09-21（用户）：右键"在在线音乐中搜索「…」"→ 把关键词交给组合根
    # （由它展开在线面板并搜索；本窗口不认识在线面板，只发意图）
    request_online_search = Signal(str)
    # §8.207（用户）：右键「音乐剪辑」→ 把音频路径交给组合根打开剪辑窗
    # （本窗口不认识剪辑窗，只发意图，保持"窗口不碰其它窗口"的分层）
    request_music_edit = Signal(str)
    # §8.220（用户）：右键「歌词与封面搜索」→ 把**那一行的下标**交给组合根开窗。
    # 为什么传行号而不是路径：开窗要带的还有曲名与时长（排候选用），都在列表条目里；
    # 组合根拿到行号即可一次取全。本窗口仍然不认识歌词窗，只发意图。
    request_lyric_search_item = Signal(int)

    # 删文件前先"把本应用占着它的句柄都放开"的钩子（`(path) -> bool`）。
    # 由组合根注入（main 里同时放开**播放引擎**与**时长探针**）—— 本窗口
    # **不认识引擎**，所以只留一个钩子，保持"窗口不碰播放状态"的分层。
    release_file_handles = None

    def __init__(self, playlist, parent=None, as_panel=False):
        super().__init__(title="本地列表", parent=parent, as_panel=as_panel)
        self.playlist = playlist
        self.setAcceptDrops(True)
        self._syncing_tabs = False       # 程序化重建选项卡期间，抑制"切页"信号
        self._tab_names = []             # §8.228 右键「移动到」子菜单用的列表名（由 sync_tabs 回填）
        # 就地改名（双击选项卡）：正在编辑的那个输入框 / 它对应的选项卡下标
        self._tab_edit = None
        self._rename_index = -1
        # §8.219：正在转换为 MP3 的源文件集合（防重复点同一项）
        self._converting = set()
        self._conv_total = 0
        self._conv_done = 0
        self._conv_fail = 0
        self._conv_thread = None
        self._conv_sig = _ConvertSignals(self)
        self._conv_sig.one_done.connect(self._on_convert_one)
        self._conv_sig.all_done.connect(self._on_convert_all_done)
        self._build_ui()
        self._wire()
        self.refresh()

    # ---------------------------------------------------------------- UI
    def _build_ui(self):
        lay = self.content_layout
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(6)

        # ---- 选项卡行 —— **搬进标题栏**（用户 §2026-09-20："本地列表标题栏与列表选项卡
        # 合并，'本地列表'文本删除"）。标题栏本身就 32px 高，选项卡 22px 正好放得下，
        # 合并后省出一整行高度，也让"哪一页是哪一页"离窗口顶更近。
        self.set_title_text("")            # 标题文字删掉，位置让给选项卡
        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(2)
        self.tabs = _TabBar()
        self.tabs.setMovable(True)                 # 拖拽排序（落位后由 tabMoved 同步模型）
        self.tabs.setExpanding(False)              # 选项卡按文字宽度，不平均分配
        self.tabs.setDrawBase(False)
        self.tabs.setUsesScrollButtons(True)       # 选项卡很多时可以滚动
        self.tabs.setElideMode(Qt.ElideRight)
        self.tabs.setContextMenuPolicy(Qt.CustomContextMenu)
        # 「+」要紧贴在最后一个选项卡右侧（而不是被推到窗口最右边）：
        # 让选项卡条**只占内容宽度**（Maximum = 想用 sizeHint，但空间不够时可被压缩），
        # 布局自然就把「+」摆在它右边。宽度下限由 `_TabBar.minimumSizeHint` 放掉 ——
        # Qt 默认会在那里给滚动箭头预留 121px，导致「+」被推到 76px 之外（实测过）。
        #
        # 踩过的坑：先前这里用 `setFixedWidth(最后一张卡的右边缘)` 手动收紧宽度，
        # 结果**自锁** —— 宽度一旦被设小，Qt 就打开左右滚动箭头、`tabRect()` 随之变成
        # 压缩后的窄矩形，再按它算宽度只会更窄，最后 3 个选项卡只剩 1 个可见。
        # 交给布局算就不会有这种反馈环。
        self.tabs.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        tab_row.addWidget(self.tabs)

        self.btn_new = QToolButton()
        self.btn_new.setText("+")
        self.btn_new.setFixedSize(22, 22)
        self.btn_new.setCursor(Qt.PointingHandCursor)
        self.btn_new.setToolTip("新增本地列表")
        tab_row.addWidget(self.btn_new)
        # 用一层容器把"选项卡 + +"当作一个整体插进标题栏：
        # QLayout 不能直接加进另一个 QLayout 里 `insertWidget`，包一层最省事，
        # 也让它们与右边的窗口按钮之间有拉伸区隔开（那片拉伸区正好是可拖动的标题栏空白）。
        tab_holder = QWidget()
        tab_holder.setObjectName("tileTitleTabs")
        tab_holder.setLayout(tab_row)
        self.insert_after_title(tab_holder)

        self.lbl_count = QLabel("0 首")
        bar2 = QHBoxLayout()
        bar2.setSpacing(6)
        # §8.168（用户）：三个按钮由**文字**换成**图标** ——
        #   「添加」→ plus、「移除」→ minus、「清空」→ brush_cleaning（黑白两套随主题）。
        self.btn_add = self._icon_btn("plus", "添加本地音乐文件")
        self.btn_remove = self._icon_btn("minus", "从列表移除（不删文件）")
        self.btn_clear = self._icon_btn("brush_cleaning", "清空当前列表")
        # §8.199（用户："本地列表项应能拖拽顺序"）：换成会**自己算落点**的列表 ——
        # 不用 Qt 的 InternalMove 搬行，理由见 `ui_reorder_list` 的说明（序号会错、
        # 行控件会被销毁）。落点算完发信号，交给 Playlist.move_many 重排。
        # `drag_kind="local"`：拖拽数据带上"来自本地列表"，选项卡条才肯接（§8.228）
        self.list = ReorderListWidget(drag_kind="local")
        self.list.setAlternatingRowColors(False)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setUniformItemSizes(True)
        self.list.setItemDelegate(_RowDelegate(self))
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        lay.addWidget(self.list, 1)

        for b in (self.btn_add, self.btn_remove, self.btn_clear):
            bar2.addWidget(b)
        bar2.addStretch(1)
        bar2.addWidget(self.lbl_count)
        lay.addLayout(bar2)

    def _icon_btn(self, icon_name, tip=""):
        """状态栏图标按钮（§8.168）。

        用户："本地列表最下方状态栏「添加」图标换为图标「+」，移除换成「-」，
        清空换成 brush_cleaning（黑白，刚刚入库）"。

        三条说明：
          · 图标走 `main_icon_path()`（自动按主题取 `_black`/`_white`），换主题时由
            `_apply_theme()` 重新 `setIcon` —— 否则黑夜模式下黑图标等于看不见。
          · QSS 与主窗那排播放按钮**同款**（透明底 + 灰悬停），这样状态栏和它看起来
            是一套东西，而不是"这里另有一组按钮"。
          · 「-」那枚 `minus_*.png` 原本**不在**图标库里，是**从 `plus_*.png` 裁出横杠**
            生成的 —— 所以长度/粗细/颜色与「+」天然一致（几何全部量出来，见文档 §8.168）。
        """
        b = QPushButton()
        b.setFixedSize(_STATUS_BTN, _STATUS_BTN)
        b.setCursor(Qt.PointingHandCursor)
        b.setFocusPolicy(Qt.NoFocus)
        b.setIconSize(QSize(_STATUS_ICON, _STATUS_ICON))
        b.setIcon(QIcon(main_icon_path(icon_name, self.dark_mode)))
        b.setStyleSheet(
            "QPushButton { border:none; background:transparent; border-radius:4px; }"
            "QPushButton:hover { background:rgba(128,128,128,0.22); }")
        if tip:
            b.setToolTip(tip)
        return b

    def _wire(self):
        self.btn_add.clicked.connect(self._on_add)
        self.btn_remove.clicked.connect(self._on_remove)
        self.btn_clear.clicked.connect(self._on_clear)
        self.list.itemDoubleClicked.connect(self._on_double_click)
        self.list.customContextMenuRequested.connect(self._on_menu)
        self.list.rows_dropped.connect(self._on_rows_dropped)
        self.list.files_dropped.connect(self._on_files_dropped)
        self.playlist.changed.connect(self.refresh)
        self.playlist.current_changed.connect(lambda _i: self.refresh())

        self.btn_new.clicked.connect(lambda: self.request_new_list.emit())
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.tabMoved.connect(self._on_tab_moved)
        self.tabs.customContextMenuRequested.connect(self._on_tab_menu)
        self.tabs.songs_dropped.connect(self._on_songs_dropped_on_tab)
        # §2026-09-21（用户）：双击选项卡 → 就地改名字（与右键「修改名称」同一个落地信号）
        self.tabs.tabBarDoubleClicked.connect(self._begin_tab_rename)

    # ---------------------------------------------------------------- 选项卡
    def sync_tabs(self, names, active):
        """由 Project 层在模型变化后回填选项卡（带防信号环）。

        每次**整条重建**：选项卡通常只有个位数，重建比"逐个 diff"简单且不会漏。
        """
        names = list(names or [])
        self._tab_names = names
        # 选项卡要重建了 → 就地改名的输入框先收掉：它绑着"下标 + 那时的 tabRect"，
        # 重建之后两者都可能变（下标漂移/卡片宽度变），留着就会盖错地方。
        self._finish_tab_rename(False)
        self._syncing_tabs = True
        try:
            # 数量对且文字相同 → 只挪当前页（避免重建导致闪烁/丢失拖拽态）
            same = (self.tabs.count() == len(names)
                    and all(self.tabs.tabText(i) == names[i] for i in range(len(names))))
            if same:
                if 0 <= active < self.tabs.count() and self.tabs.currentIndex() != active:
                    self.tabs.setCurrentIndex(active)
            else:
                self.tabs.blockSignals(True)
                while self.tabs.count():
                    self.tabs.removeTab(0)
                for nm in names:
                    self.tabs.addTab(nm)
                if 0 <= active < self.tabs.count():
                    self.tabs.setCurrentIndex(active)
                self.tabs.blockSignals(False)
        finally:
            self._syncing_tabs = False
        self._sync_tab_width()

    def _sync_tab_width(self):
        """选项卡内容变化后让布局重新量一次尺寸。

        **不再手动设固定宽度**（那会和 Qt 的滚动箭头形成自锁，见 `_build_ui` 里的说明）：
        选项卡条是 `Maximum` 策略，尺寸由 Qt 按内容算，「+」自然紧跟其后。
        """
        try:
            self.tabs.updateGeometry()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------- 就地改名（双击）
    def _tab_edit_qss(self):
        """就地改名输入框的配色 —— 与选项卡/列表取同一套色值，日夜都跟得上。"""
        dark = self.dark_mode
        panel = "#2a2a2e" if dark else "#ffffff"
        fg = "#e0e0e0" if dark else "#333333"
        return (f"QLineEdit {{ background:{panel}; color:{fg};"
                f" border:1px solid {self.accent().name()}; border-radius:3px;"
                f" padding:0 4px; font-size:12px; }}")

    def _begin_tab_rename(self, index):
        """双击选项卡 → **就地**改名。

        §2026-09-21（用户）："本地列表-列表选项卡 增加快捷键，双击选项卡可直接修改名称文本，
        注意符合亮暗模式"。

        为什么不用 `setTabButton` 那套"官方写法"：本选项卡条的宽度是**跟文字走**的
        （`_TabBar.minimumSizeHint` 特意放掉了宽度下限），把 tabText 清空会把卡片抽窄、
        输入框跟着缩 —— 边打字边跳。这里改成**把输入框盖在选项卡矩形上**（不碰 tabText）：
        宽度稳定，输入照样正常。配色由 `_tab_edit_qss()` 按当前主题给（这是用户强调的那点）。
        """
        if index < 0 or index >= self.tabs.count():
            return                     # 点在选项卡条空白处：不是"改哪个"，什么也不做
        if self._tab_edit is not None:
            self._finish_tab_rename(True)   # 上一张卡还在改 → 先提交它
        r = self.tabs.tabRect(index)
        if r.isEmpty():
            return
        le = _TabRenameEdit(self.tabs.tabText(index), self.tabs)
        le.setObjectName("tabRenameEdit")
        le.setGeometry(r)
        le.setStyleSheet(self._tab_edit_qss())
        le.setToolTip("改完按回车确认，Esc 取消")
        self._tab_edit = le
        self._rename_index = index
        le.editingFinished.connect(lambda: self._finish_tab_rename(True))
        le.cancelled.connect(lambda: self._finish_tab_rename(False))
        le.show()
        le.raise_()
        le.setFocus(Qt.OtherFocusReason)
        le.selectAll()

    def _finish_tab_rename(self, commit):
        """收尾：拆掉输入框；`commit=True` 且名字真变了才发改名信号。"""
        le, self._tab_edit = self._tab_edit, None
        index, self._rename_index = self._rename_index, -1
        if le is None:
            return
        text = (le.text() or "").strip()
        try:
            le.blockSignals(True)      # 拆的过程中别再触发 editingFinished
        except Exception:  # noqa: BLE001
            pass
        try:
            le.hide()
            le.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        self.tabs.update()
        if not commit or not text or index < 0 or index >= self.tabs.count():
            return
        if text == self.tabs.tabText(index):
            return                     # 没改，别白跑一趟模型层
        self.request_rename_list.emit(index, text)

    def _on_tab_changed(self, i):
        if self._syncing_tabs or i < 0:
            return
        self.request_switch_list.emit(i)

    def _on_tab_moved(self, frm, to):
        if self._syncing_tabs:
            return
        self.request_move_list.emit(frm, to)
        self._sync_tab_width()

    def _on_songs_dropped_on_tab(self, rows, tab_index):
        """§8.228（用户 2026-11-02）：从本地列表拖到某张选项卡上释放 → 移动到该列表末尾。

        落在**自己这一页**上时什么都不做 —— 那是"同列表内排序"，由列表控件自己处理。
        """
        if tab_index < 0 or tab_index == self.tabs.currentIndex():
            return
        rows = sorted({int(r) for r in (rows or [])
                       if 0 <= int(r) < len(self.playlist)})
        if rows:
            self.request_move_items.emit(rows, tab_index)

    def build_tab_menu(self, i):
        """构造选项卡右键菜单（**不弹出**）。

        单独拆出来是为了可测：`QMenu.exec()` 是原生阻塞调用，
        探针没法在不真的弹菜单的情况下检查菜单项，拆开后直接看 `actions()` 即可。
        """
        menu = QMenu(self)
        self._style_menu(menu)                     # §2026-09-23：右键菜单跟亮/暗主题
        act_add = menu.addAction("增加列表")
        menu.addSeparator()
        act_rename = menu.addAction("修改名称")
        act_del = menu.addAction("删除列表")
        has_tab = (i >= 0)
        act_rename.setEnabled(has_tab)
        # 只剩一个列表时不允许删（否则界面上没有可选的选项卡了）
        act_del.setEnabled(has_tab and self.tabs.count() > 1)
        if not act_del.isEnabled():
            act_del.setToolTip("至少要保留一个列表")
        return menu, act_add, act_rename, act_del

    def _on_tab_menu(self, pos):
        """右键选项卡：增加 / 修改 / 删除（用户明确要求这三项）"""
        i = self.tabs.tabAt(pos)
        menu, act_add, act_rename, act_del = self.build_tab_menu(i)
        has_tab = (i >= 0)
        action = menu.exec(self.tabs.mapToGlobal(pos))
        if action is None:
            return
        if action is act_add:
            self.request_new_list.emit()
        elif action is act_rename and has_tab:
            cur = self.tabs.tabText(i)
            nm = FramelessInputBox.get_text(self, "修改列表名称",
                                            "给这个列表起个新名字：", cur)
            if nm and nm != cur:
                self.request_rename_list.emit(i, nm)
        elif action is act_del and has_tab:
            cur = self.tabs.tabText(i)
            if FramelessMessageBox.yes_no(
                    self, "删除列表",
                    f"删除列表「{cur}」？\n\n"
                    f"只删除这个列表（及其中的条目），**不会**删除磁盘上的音频文件。"):
                self.request_delete_list.emit(i)

    # ---------------------------------------------------------------- 查询
    def playing_row(self):
        """当前曲在本列表里的 **0 基行号**（-1 = 无）。

        绘制/交互一律用这个 0 基行号；`playing_index()` 是同一数值的历史别名，
        保留是为了不动既有调用点。显示用的 "01/02/…" 序号是 `行号 + 1`，
        两者**不能混着比**（见 `_RowDelegate.paint` 里的说明）。
        """
        return self.playlist.current_audio_index

    def playing_index(self):
        return self.playlist.current_audio_index

    def accent(self):
        return QColor(config.ACCENT)

    def selected_indexes(self):
        return sorted({self.list.row(it) for it in self.list.selectedItems()})

    # ---------------------------------------------------------------- 刷新
    def refresh(self):
        """整表重建（列表通常只有几十~几百首，重建足够快且永不与模型脱节）"""
        # §2026-10-20（用户）：双击靠后的行时列表会"跳一下"——
        # 根因是这里先 `clear()`（滚动位置被重置到顶部），随后 `setCurrentRow(当前曲)`；
        # 而 `setCurrentRow` 内部会 `EnsureVisible` 把该行滚进视口，从顶部起算正好把它
        # 顶到"可见的最后一行"（双击第 23 行 → 视口变成 17~23）。
        # 正确语义：刷新不该动用户的滚动位置。故**先记住滚动值、设完当前行再还原**。
        # 还原必须放在 `setCurrentRow` **之后**：QListView 的条目布局是**延迟**的
        # （`scheduleDelayedItemsLayout` 只投递一个 LayoutRequest），`clear()` 后紧接着
        # 设滚动值会用到**旧**范围而被钳成 0；`setCurrentRow` 内部会
        # `executePostedLayout()` 强制布局一次，那之后滚动条范围才是对的、还原才生效。
        sb = self.list.verticalScrollBar()
        scroll = sb.value()
        self.list.clear()
        for i, it in enumerate(self.playlist.audio_playlist):
            row = QListWidgetItem()
            row.setData(_ROLE_INDEX, i + 1)          # 显示用序号（从 1 开始）
            row.setData(Qt.UserRole, it.file_name)
            row.setData(Qt.DisplayRole, it.duration_text())
            row.setData(_ROLE_PATH, it.file_path)
            self.list.addItem(row)
        if 0 <= self.playlist.current_audio_index < self.list.count():
            self.list.setCurrentRow(self.playlist.current_audio_index)
        sb.setValue(scroll)                          # 还原滚动位置（抵消上面的 clear + 自动滚动）
        self.lbl_count.setText(f"{len(self.playlist)} 首")
        self.list.viewport().update()

    # ---------------------------------------------------------------- 交互
    def _on_add(self):
        from PySide6.QtWidgets import QFileDialog
        exts = " ".join(f"*{e}" for e in config.AUDIO_EXTENSIONS)
        enc = " ".join(f"*{e}" for e in _ENC_EXTS)
        # §8.221：加密格式单独列一条过滤器（导入时会自动解密成普通音频）
        flt = f"音频文件 ({exts});;所有文件 (*.*)"
        if enc:
            flt = f"音频文件 ({exts});;加密音乐 · 导入时自动解密 ({enc});;所有文件 (*.*)"
        files, _ = QFileDialog.getOpenFileNames(
            self, "添加音乐", config.audio_download_dir(), flt)
        if files:
            self.request_add_files.emit(list(files))

    def _on_remove(self):
        idx = self.selected_indexes()
        if not idx:
            return
        self.playlist.remove_many(idx)

    def _on_clear(self):
        if len(self.playlist) == 0:
            return
        if FramelessMessageBox.yes_no(self, "清空列表",
                                      f"从列表移除全部 {len(self.playlist)} 首？\n\n"
                                      f"只清列表，不删除磁盘上的文件。"):
            self.playlist.clear_audio()

    def _on_double_click(self, item):
        self.request_play_index.emit(self.list.row(item))

    def _on_rows_dropped(self, rows, dst):
        """列表内拖拽排序（§8.199）：顺序即播放顺序，落回模型后由 `changed` 触发整表刷新。

        刷新会顺带把每行的**显示序号**重画一遍（序号是模型下标算的，不是 Qt 搬行留下的）。
        """
        self.playlist.move_many(rows, dst)

    def _on_files_dropped(self, paths):
        """外部文件拖进来 → 只挑音频扩展名（含 §8.221 的可解密加密格式），转成添加意图。"""
        paths = [p for p in (paths or []) if os.path.splitext(p)[1].lower()
                 in _IMPORT_EXTS]
        if paths:
            self.request_add_files.emit(paths)

    def online_search_keywords(self, path):
        """本地文件 → 可用的在线搜索关键词 `[("歌名", 词), ("歌手", 词), …]`。

        §2026-09-21（用户）："本地播放列表也需支持右键选择关键字在在线音乐中搜索"。
        关键词取法与在线面板右键那两项**同一套**（`name_for_search` / `artist_for_search`），
        两处搜出来的东西才一致，用户不用重新学。

        曲名/歌手是从**文件名**猜的（`guess_title_artist`，与"自动补歌词"同一套），
        所以只是**候选** —— 不满意可以在在线面板的搜索框里改。
        空词不返回（免得菜单项点了没反应）。
        """
        out = []
        if lxbridge is None or not path:
            return out
        try:
            cands = lxbridge.guess_title_artist(path) or []
        except Exception:  # noqa: BLE001
            cands = []
        title, artist = (cands[0] if cands else ("", ""))
        try:
            kw_name = lxbridge.name_for_search(title)
            kw_artist = lxbridge.artist_for_search(artist)
        except Exception:  # noqa: BLE001
            kw_name, kw_artist = "", ""
        if kw_name:
            out.append(("歌名", kw_name))
        if kw_artist and kw_artist != kw_name:
            out.append(("歌手", kw_artist))
        return out

    def _on_menu(self, pos):
        item = self.list.itemAt(pos)
        menu = QMenu(self)
        self._style_menu(menu)                     # §2026-09-23：右键菜单跟亮/暗主题
        act_play = act_edit = act_remove = act_del = act_open = act_clear = act_conv = None
        act_lyric = None                     # §8.220：歌词与封面搜索
        acts_online = []                     # [(action, 关键词)]：在在线音乐中搜索
        act_conv_items = []                  # [(action, 码率)]：转换为 MP3 的 3 个子项
        move_actions = []                    # §8.228：[(action, 目标列表下标)]：移动到子菜单
        clist_actions = []                   # 2.0 M3：[(action, 自定义列表 id)]
        rows = []                            # §8.215：菜单作用的**选中行**（支持多选）
        conv_rows = []                       # 选中项里"需要转换"的非 MP3 行
        path = ""
        if item is not None:
            # §8.215（用户）：右键落在**未选中**的行上时，按文件管理器的习惯先把选择切到
            # 该行 —— 否则"已多选 3 首、右键第 3 首"会把别处那 3 首删掉。
            #
            # ⚠ `setCurrentItem` 会**把多选收成单选**（实测：已选 0/2 行 → 调它之后只剩 0），
            # 所以它只能在"刚切成单选"这一支里调；右键已选中的行时**必须跳过**，
            # 否则"多选 3 首再右键其中一首"又退化成只作用于 1 首。
            if not item.isSelected():
                self.list.clearSelection()
                item.setSelected(True)
                self.list.setCurrentItem(item)
            rows = self.selected_indexes()
            n = len(rows)
            path = item.data(_ROLE_PATH) or ""
            act_play = menu.addAction("播放")
            # §8.207（用户："入口设在本地列表右键增加'音乐剪辑'项"）
            # 文件不在了就置灰 —— 剪辑窗要 ffmpeg 去读真实文件，没有文件点开也没用。
            act_edit = menu.addAction("音乐剪辑")
            act_edit.setEnabled(bool(path) and os.path.isfile(path))
            # §8.220（用户）：为**鼠标指着的那一行**单独搜歌词 / 封面。
            # 与"当前播放的那首"可以不同 —— 组合根按这一行的文件路径去写词/写图。
            # 文件不在了就置灰（搜到了也没处落盘）。
            act_lyric = menu.addAction("歌词与封面搜索")
            act_lyric.setEnabled(bool(path) and os.path.isfile(path))
            act_lyric.setToolTip(
                "为这一首单独搜歌词 / 封面（不必先播放它；\n"
                "挑中的歌词写成同名 .lrc，封面优先嵌进文件）")
            # §2026-09-21（用户）：把这条的歌名/歌手当关键词丢到在线音乐里搜
            pairs = self.online_search_keywords(path)
            if pairs:
                menu.addSeparator()
                for label, kw in pairs:
                    act = menu.addAction(f"在在线音乐中搜索「{kw}」（按{label}）")
                    act.setToolTip(
                        f"把「{kw}」填进在线音乐的搜索框并搜索（按{label}）——\n"
                        "曲名/歌手是从文件名猜的，不满意可在在线音乐里改搜索框再搜")
                    acts_online.append((act, kw))
            menu.addSeparator()
            # §8.228（用户 2026-11-02）：在「从列表移除」**上方**加「移动到」子菜单，
            # 子项就是其它本地列表的名字。没有其它列表时不出现（点了也没去处）。
            cur = self.tabs.currentIndex()
            others = [(i, nm) for i, nm in enumerate(self._tab_names) if i != cur]
            if others:
                m_move = menu.addMenu("移动到" if n <= 1 else f"移动到（{n} 首）")
                for di, nm in others:
                    a = m_move.addAction(nm)
                    move_actions.append((a, di))
            # 2.0 M3：加入自定义列表（在线 + 本地混合的那份）。
            # 本地条目就按"路径 + 文件名 + 时长"进列表，播放时按本地文件直接放。
            try:
                m_cl = menu.addMenu(
                    "添加到自定义列表" if n <= 1 else f"添加到自定义列表（{n} 首）")
                for _lst in _clist.list_meta():
                    a = m_cl.addAction(_lst["name"])
                    clist_actions.append((a, _lst["id"]))
                if clist_actions:
                    m_cl.addSeparator()
                a = m_cl.addAction("＋ 新建列表…")
                clist_actions.append((a, "__new__"))
            except Exception:  # noqa: BLE001
                pass
            # §8.215（用户）：这两项作用于**当前选中项**（多选时显示数量、批量执行）
            act_remove = menu.addAction(
                "从列表移除" if n <= 1 else f"从列表移除（{n} 首）")
            act_del = menu.addAction(
                "删除文件" if n <= 1 else f"删除文件（{n} 首）")
            # §8.219（用户）：转换为 MP3（原码率 / 128K / 320K 三个子项）
            conv_rows = [r for r in rows
                         if 0 <= r < len(self.playlist)
                         and self._needs_convert(self.playlist.audio_playlist[r].file_path)]
            act_conv = menu.addMenu("转换为 MP3")
            for label, br in _CONV_BITRATES:
                a = act_conv.addAction(label)
                a.setEnabled(bool(conv_rows))
                act_conv_items.append((a, br))
            if conv_rows:
                act_conv.setToolTip(
                    f"把选中的 {len(conv_rows)} 个非 MP3 文件转换为 MP3，\n"
                    "转换后放回列表原位置并删除原文件（同名 .lrc 歌词保留）")
            else:
                act_conv.setToolTip("选中的条目里没有需要转换的非 MP3 文件")
            act_open = menu.addAction("打开所在文件夹")
            act_open.setEnabled(bool(path) and os.path.isfile(path))
            menu.addSeparator()
        act_clear = menu.addAction("清空列表")
        action = menu.exec(self.list.mapToGlobal(pos))
        if action is None:
            return
        for act, kw in acts_online:
            if action is act:
                self.request_online_search.emit(kw)
                return
        for act, br in act_conv_items:
            if action is act:
                self._convert_to_mp3(conv_rows, br)
                return
        for act, di in move_actions:
            if action is act:
                self.request_move_items.emit(rows, di)
                return
        for act, lid in clist_actions:
            if action is act:
                self._add_rows_to_custom_list(rows, lid)
                return
        if action is act_play and item is not None:
            self.request_play_index.emit(self.list.row(item))
        elif action is act_edit and item is not None:
            self.request_music_edit.emit(path)
        elif action is act_lyric and item is not None:
            self.request_lyric_search_item.emit(self.list.row(item))
        elif action is act_remove and rows:
            self.playlist.remove_many(rows)
        elif action is act_del and rows:
            self._delete_files(rows)
        elif action is act_open and item is not None:
            open_folder(path)
        elif action is act_clear:
            self._on_clear()

    def _add_rows_to_custom_list(self, rows, lid):
        """把选中的本地条目加入自定义列表（2.0 M3）。"""
        items = []
        for r in rows or []:
            if not (0 <= r < len(self.playlist)):
                continue
            it = self.playlist.audio_playlist[r]
            if not getattr(it, "file_path", ""):
                continue
            items.append(_clist.item_from_local(
                it.file_path, getattr(it, "file_name", ""),
                int(float(getattr(it, "duration", 0) or 0))))
        if not items:
            return
        if lid == "__new__":
            name = FramelessInputBox.get_text(self, "新建列表", "列表名称：")
            if not name:
                return
            lid = _clist.create(str(name).strip())
            if not lid:
                write_log("[自定义列表] 新建失败：名字为空或已存在")
                return
        added, skipped = _clist.add_items(lid, items)
        d = _clist.get(lid) or {}
        write_log(f"[自定义列表] 加入《{d.get('name') or ''}》："
                  f"成功 {added}、跳过 {skipped}（重复或非法）")

    def _delete_files(self, rows):
        """删除文件（§8.215 支持多选）：释放句柄 → 删音频 → 删同名 .lrc → 从列表移除。

        `rows` 是菜单弹出时的选择行（0 基）。删除过程中 `_remove_with_retry` 会跑
        `processEvents()`，所以最后**按路径**重新定位（旧行号可能已漂移）。
        """
        entries = []                    # [(row, path, name)]：磁盘上确实存在的
        missing = []                    # 文件已不在磁盘上的行（只需从列表摘掉）
        for r in rows:
            if not (0 <= r < len(self.playlist)):
                continue
            it = self.playlist.audio_playlist[r]
            p = it.file_path or ""
            if p and os.path.isfile(p):
                entries.append((r, p, it.file_name or os.path.basename(p)))
            else:
                missing.append(r)
        if not entries and not missing:
            return
        if entries:
            if len(entries) == 1:
                text = (f"把文件从磁盘上永久删除？\n\n{entries[0][2]}"
                        f"\n\n此操作不可撤销（同名 .lrc 歌词一并删除）。")
            else:
                head = "\n".join("· " + (nm or os.path.basename(p))
                                 for _r, p, nm in entries[:8])
                more = f"\n… 共 {len(entries)} 个文件" if len(entries) > 8 else ""
                text = (f"把 {len(entries)} 个文件从磁盘上永久删除？\n\n{head}{more}"
                        f"\n\n此操作不可撤销（同名 .lrc 歌词一并删除）。")
            if not FramelessMessageBox.yes_no(self, "删除文件", text):
                return
        deleted = []
        failed = []
        for _r, p, name in entries:
            # §2026-09-21（用户）：**正在播放的那首**在 Windows 上被媒体后端占着句柄，
            # 直接 `os.remove` 报 WinError 32。删前先把占着它的都放开。
            self._release_holders(p)
            err = self._remove_with_retry(p)
            if err is not None:
                failed.append((name, err))
                continue
            self._remove_lyric(p)
            write_log(f"[列表] 已删除文件：{p}")
            deleted.append(p)
        # 按路径重新定位要从列表移除的行（见方法说明里"行号可能漂移"）
        keys = {self._path_key(p) for p in deleted}
        drop = [i for i, it in enumerate(self.playlist.audio_playlist)
                if self._path_key(it.file_path) in keys]
        drop.extend(r for r in missing if 0 <= r < len(self.playlist))
        if drop:
            self.playlist.remove_many(sorted(set(drop)))
        if failed:
            head = "\n".join(f"· {nm}：{e}" for nm, e in failed[:6])
            FramelessMessageBox.information(
                self, "部分文件删除失败",
                f"以下文件无法删除（可能仍被其它程序占用）：\n\n{head}")

    def _delete_file(self, path, item):
        """单条删除（`tests/_probe_delete_playing.py` 直接调用这个旧入口）"""
        row = -1
        try:
            if item is not None:
                row = self.list.row(item)
        except Exception:  # noqa: BLE001
            row = -1
        if row < 0:
            key = self._path_key(path)
            for i, it in enumerate(self.playlist.audio_playlist):
                if self._path_key(it.file_path) == key:
                    row = i
                    break
        if row >= 0:
            self._delete_files([row])

    @staticmethod
    def _path_key(path):
        """路径比较用的规范化键（空路径返回空串）"""
        try:
            return os.path.normcase(os.path.abspath(path)) if path else ""
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _remove_lyric(audio_path):
        """删除与音频**同名**的 .lrc（§8.214 用户第 1 条）。

        与下载 / 自动补词同一套命名规则（`lyrics.lrc_path_for`：只换扩展名），
        所以不需要"歌词索引表"来查。删歌词失败只记日志，不影响音频删除的结果。
        """
        if _lyrics is None:
            return
        lrc = ""
        try:
            lrc = _lyrics.lrc_path_for(audio_path)
        except Exception:  # noqa: BLE001
            lrc = ""
        if not lrc or not os.path.isfile(lrc):
            return
        try:
            os.remove(lrc)
            write_log(f"[列表] 已删除同名歌词：{lrc}")
        except Exception as e:  # noqa: BLE001
            write_log(f"[列表] 同名歌词删除失败（不影响音频）：{str(e)[:100]}")

    # ---------------------------------------------------------- §8.219 转换为 MP3
    def _needs_convert(self, path):
        """是否需要转换：文件存在、不是 MP3、且没在转换中"""
        if not path or not os.path.isfile(path):
            return False
        if os.path.splitext(path)[1].lower() == ".mp3":
            return False
        return path not in self._converting

    def _convert_to_mp3(self, rows, bitrate=None):
        """把选中的非 MP3 文件转换为 MP3（后台线程），完成后原位替换并删原文件。"""
        if _audio_editor is None or MediaItem is None:
            FramelessMessageBox.information(
                self, "转换为 MP3", "剪辑模块或 ffmpeg 不可用，无法转换。")
            return
        jobs = []
        for r in sorted(rows or []):
            if not (0 <= r < len(self.playlist)):
                continue
            p = self.playlist.audio_playlist[r].file_path or ""
            if not self._needs_convert(p):
                continue
            self._converting.add(p)
            jobs.append((r, p))
        if not jobs:
            FramelessMessageBox.information(
                self, "转换为 MP3", "选中的条目里没有需要转换的非 MP3 文件。")
            return
        self._conv_total = len(jobs)
        self._conv_done = 0
        self._conv_fail = 0
        self.lbl_count.setText(f"转换为 MP3：0/{self._conv_total}")
        write_log(f"[列表] 开始转换为 MP3：{len(jobs)} 个文件"
                  f"（码率 {bitrate if bitrate else '原码率'}）")
        self._conv_thread = _ConvertThread(jobs, bitrate, self._conv_sig)
        self._conv_thread.start()

    def _on_convert_one(self, res):
        """单个文件转换完成（主线程）：成功则替换列表项、删原文件。"""
        res = res or {}
        src = res.get("src") or ""
        self._converting.discard(src)
        self._conv_done += 1
        err = res.get("error") or ""
        dst = res.get("dst") or ""
        if err:
            self._conv_fail += 1
            write_log(f"[列表] 转换为 MP3 失败：{src} — {err}")
        elif dst:
            self._replace_with_mp3(src, dst)
        self.lbl_count.setText(
            f"转换为 MP3：{self._conv_done}/{self._conv_total}"
            + (f"（失败 {self._conv_fail}）" if self._conv_fail else ""))

    def _replace_with_mp3(self, src, dst):
        """把列表里的 `src` 原位替换成刚转出的 `dst`，并删掉原文件。

        转换结果只是换了个容器，时长/音量/区间这些**用户设置要跟着走**。
        原文件若正在播放，先放开句柄（播放会停，但这与"删除正在播的歌"同一条路径）。
        """
        idx = -1
        key = self._path_key(src)
        for i, it in enumerate(self.playlist.audio_playlist):
            if self._path_key(it.file_path) == key:
                idx = i
                break
        self._release_holders(src)
        err = self._remove_with_retry(src)
        if err is not None:
            write_log(f"[列表] 转换为 MP3 后删原文件失败（保留原文件）：{src} — {err}")
        else:
            write_log(f"[列表] 已转换为 MP3：{src} → {dst}")
        if idx < 0:
            return                 # 用户已经把它从列表移除了：只留转换出的文件
        old = self.playlist.audio_playlist[idx]
        item = MediaItem(file_path=dst, file_name=os.path.basename(dst),
                         duration=old.duration,
                         audio_volume=old.audio_volume,
                         audio_start=old.audio_start, audio_end=old.audio_end)
        self.playlist.replace_audio(idx, item)

    def _on_convert_all_done(self, ok, fail):
        """整批转换结束：恢复计数文案；有失败才提示（成功是静默的）。"""
        self._conv_thread = None
        self.lbl_count.setText(f"{len(self.playlist)} 首")
        write_log(f"[列表] 转换为 MP3 结束：成功 {ok}，失败 {fail}")
        if fail:
            FramelessMessageBox.information(
                self, "转换为 MP3 结束",
                f"成功 {ok} 个，失败 {fail} 个。\n\n"
                f"失败的文件保留原样（详见 MusicPlayer_Log.txt）。")

    def _release_holders(self, path):
        """删之前把本应用占着该文件的句柄放开（由组合根注入的钩子做）。"""
        fn = self.release_file_handles
        if not callable(fn):
            return
        try:
            if fn(path):
                write_log(f"[列表] 删前已停止占用该文件的播放：{os.path.basename(path)}")
        except Exception as e:  # noqa: BLE001
            # 释放失败不该阻断删除：下面还会重试，真删不掉再报错给用户。
            write_log(f"[列表] 释放文件占用失败（仍会尝试删除）：{str(e)[:100]}")

    @staticmethod
    def _remove_with_retry(path, tries=30, interval=0.05):
        """删文件；被占用时重试若干次。

        为什么需要重试：媒体后端**卸载是异步的**（`setSource(QUrl())` 只是发起卸载），
        句柄要等事件循环转一圈才真正归还给系统。所以这里边删边 `processEvents()`。
        返回 None = 已删掉（或本来就不在）；否则返回最后一次的异常，交给弹窗。
        """
        last = None
        for i in range(tries):
            try:
                os.remove(path)
                return None
            except FileNotFoundError:
                return None                      # 已经不在了 = 目标达成
            except Exception as e:  # noqa: BLE001
                last = e
                if i < tries - 1:
                    QApplication.processEvents()
                    time.sleep(interval)
        return last

    # ---------------------------------------------------------------- 拖放
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        """窗口层面的拖放（落在列表以外的区域，如选项卡条/状态栏）。

        列表内部的拖放由 `list` 自己接管（它会把文件走 `files_dropped` 转回来），
        两处都归到 `_on_files_dropped`，扩展名过滤只有一套。
        """
        self._on_files_dropped([u.toLocalFile() for u in e.mimeData().urls()
                                if u.isLocalFile()])

    # ---------------------------------------------------------------- 主题
    def _style_menu(self, menu):
        """给右键菜单套上当前主题的配色（§2026-09-23 用户报"菜单不跟主题变"）。

        为什么每个菜单都得单独设：`QMenu` 虽然 parent 是本窗，但它是**独立弹出层**，
        不会继承本窗**子控件**（`self.list` / `self.tabs`）那些 QSS；而本窗的窗口级 QSS
        来自 `super()._apply_theme()`，里面没有 `QMenu` 规则 —— 所以不套就会弹系统浅色。

        菜单每次都是**新建**的（`build_tab_menu` / `_on_menu`），所以现读 `self.dark_mode`
        即可，天然跟着当前主题走、不存在"切主题后旧菜单没更新"的残留问题。
        """
        try:
            menu.setStyleSheet(config.menu_qss(bool(self.dark_mode)))
        except Exception as e:  # noqa: BLE001
            write_log(f"[列表] 右键菜单配色设置失败（用系统默认）：{str(e)[:80]}")

    def _apply_theme(self):
        super()._apply_theme()
        dark = self.dark_mode
        c = _theme.theme_colors(dark)
        # §8.262：列表底色/边框/选中/滚动条都走主题令牌，随强调色整体染色
        # 2026-11-10（用户）：主壳铺背景图时列表用半透明，让整窗背景透出来
        panel = _theme.surface_css(dark, "panel", 0.40 if dark else 0.32)
        border = c["border"].name()
        fg = c["fg"].name()
        sub = c["sub"].name()
        tab_sel = c["row_sel"].name()
        hover = c["tab_hover"]
        scroll = c["scroll"].name()
        scroll_hover = c["scroll_hover"].name()
        # §8.203（用户）："本地列表右侧的滚动翻页滑块需使用与在线列表相同的超窄滑块，
        # 配色也统一" —— 这里与 `ui_online_music.py` 的滚动条规则**逐字同口径**：
        # 6px 宽、3px 圆角、透明槽、常态/悬停两色（深 #555555/#777777，浅 #c0c0c0/#a0a0a0）。
        # 两处都写进各自窗口的 QSS（不是应用级），否则会把设置窗等其它滚动条也一起改细。
        self.lbl_count.setStyleSheet(f"color:{sub}; font-size:12px;")
        self.list.setStyleSheet(
            f"QListWidget {{ background:{panel}; color:{fg};"
            f" border:none; border-radius:6px; outline:none; }}"
            f"QListWidget::item {{ height:39px; border:none; }}"
            f"QScrollBar:vertical {{ background:transparent; width:6px; margin:0; }}"
            f"QScrollBar::handle:vertical {{ background:{scroll};"
            f" min-height:30px; border-radius:3px; }}"
            f"QScrollBar::handle:vertical:hover {{ background:{scroll_hover}; }}"
            f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}"
            f"QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background:transparent; }}"
        )
        # 选项卡：当前页用与列表选中行同色，视觉上连成一体
        self.tabs.setStyleSheet(
            f"QTabBar {{ background:transparent; }}"
            f"QTabBar::tab {{ background:transparent; color:{sub};"
            f" border:1px solid transparent; border-bottom:none;"
            f" border-top-left-radius:5px; border-top-right-radius:5px;"
            f" padding:3px 10px; margin-right:2px; font-size:12px; }}"
            f"QTabBar::tab:hover {{ background:{hover}; }}"
            f"QTabBar::tab:selected {{ background:{tab_sel}; color:{fg};"
            f" border-color:{border}; font-weight:bold; }}"
        )
        # 就地改名的输入框（若正开着）跟着换色 —— 否则改到一半切主题，
        # 屏幕上会留一个"旧配色的小白框"，正是用户要避免的那种不协调。
        if self._tab_edit is not None:
            try:
                self._tab_edit.setStyleSheet(self._tab_edit_qss())
            except Exception:  # noqa: BLE001
                pass
        # §2026-09-21（用户第 4 条）：这个"+"也是按钮，色值改从统一配方取，
        # 免得别处调了配色而它留在这里自成一套。
        _bp = config.button_palette(self.dark_mode)
        self.btn_new.setStyleSheet(
            f"QToolButton {{ background:transparent; color:{_bp['btn_fg']};"
            f" border:1px solid {_bp['btn_border']}; border-radius:4px;"
            f" font-size:14px; font-weight:bold; }}"
            f"QToolButton:hover {{ background:{_bp['btn_hover']}; }}"
        )
        # §8.168：状态栏那三个**图标**按钮也要跟着换黑白 —— 黑图标在黑夜模式下
        # 等于没有（这正是 §8.155 记过的坑：换主题必须把 `setIcon` 重来一遍）。
        for _b, _ic in ((self.btn_add, "plus"),
                        (self.btn_remove, "minus"),
                        (self.btn_clear, "brush_cleaning")):
            _b.setIcon(QIcon(main_icon_path(_ic, dark)))
        self._sync_tab_width()

    # ---------------------------------------------------------------- 时长回填
    def apply_duration(self, path, seconds):
        """探测到时长后回填模型 + 只刷新对应行文本（不整表重建，避免闪烁）"""
        for i, it in enumerate(self.playlist.audio_playlist):
            if it.file_path == path:
                it.duration = float(seconds or 0)
                row = self.list.item(i)
                if row is not None:
                    row.setData(Qt.DisplayRole, it.duration_text())
                break
