# -*- coding: utf-8 -*-
"""2.0 M4「本地与下载」页。

用户（2026-11-08）：
> 本地按目录分组，含「全部」项
> 下载中（进度/取消/重试） + 已完成（记录 + 磁盘校验，文件不在则标灰）

结构
----
    [本地 | 下载]  分段控件 + 状态行
    本地：左栏目录（全部 + 各目录 + 添加/移除/刷新）｜右栏文件（文件名 | 时长 | 大小）
    下载：下载中（进度/取消）｜已完成（记录/磁盘校验/重试）

设计约束
--------
- **不读标签、不建库**：本地目录递归扫描子文件夹，扩展名用 `config.AUDIO_EXTENSIONS`。
- 下载执行在 `core/download_service.py`；本页只订阅信号刷新显示，不自己起线程。
- 本地文件的行操作通过信号交给 `main.py`（播放/入列），页面不直接碰播放引擎。
- 「添加到自定义列表」在页内完成（数据层 `core/custom_lists.py`），只提示、不弹模态成功框。
"""
import json
import os
import threading
import time

from PySide6.QtCore import QEventLoop, QMimeData, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox,
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QListView,
    QListWidget, QListWidgetItem, QMenu, QPushButton, QStackedWidget,
    QTreeView, QVBoxLayout, QWidget,
)

import config
from utils import format_ms, open_folder, write_log

try:
    import lx_bridge as _lxbridge
except ImportError:  # pragma: no cover
    from core import lx_bridge as _lxbridge
try:
    import online_favorites as _fav
except ImportError:  # pragma: no cover
    from core import online_favorites as _fav
try:
    from editor import audio_editor as _audio_editor
except ImportError:  # pragma: no cover
    try:
        import audio_editor as _audio_editor
    except ImportError:
        _audio_editor = None

try:
    import duration_probe as _duration_probe
except ImportError:  # pragma: no cover
    from core import duration_probe as _duration_probe
try:
    import custom_lists as _clist
except ImportError:  # pragma: no cover
    from core import custom_lists as _clist
# §8.286：删本地文件时连带删同名 .lrc（与列表窗/下载链路同一套命名规则）
try:
    import lyrics as _lyrics
except ImportError:  # pragma: no cover
    try:
        from core import lyrics as _lyrics
    except ImportError:
        _lyrics = None
try:
    from core import download_service as _dl_service
except ImportError:  # pragma: no cover
    import download_service as _dl_service
try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme
try:
    from ui_frameless_msgbox import FramelessInputBox, FramelessMessageBox
except ImportError:  # pragma: no cover
    from ui.ui_frameless_msgbox import FramelessInputBox, FramelessMessageBox
try:
    from ui_frameless_dialog import FramelessDialog
except ImportError:  # pragma: no cover
    from ui.ui_frameless_dialog import FramelessDialog
# §8.298：行内容自绘的列表要让委托闭嘴，否则 item text 会和行控件叠字
try:
    from ui_reorder_list import ReorderListWidget, RowWidgetDelegate
except ImportError:  # pragma: no cover
    from ui.ui_reorder_list import ReorderListWidget, RowWidgetDelegate
try:
    from ui_play_list_btn import PlayListButton
except ImportError:  # pragma: no cover
    from ui.ui_play_list_btn import PlayListButton
# 用户 2026-11-11：大列表只给视口附近挂行控件，打开时不再一次建几百个 QWidget
try:
    from ui_lazy_rows import LazyRowWidgets
except ImportError:  # pragma: no cover
    from ui.ui_lazy_rows import LazyRowWidgets
# AUD-135：单行省略标签统一到公共控件（原先各页各有一份实现）
try:
    from ui_elide_label import ElideLabel as _ElideLabel
except ImportError:  # pragma: no cover
    from ui.ui_elide_label import ElideLabel as _ElideLabel

# §2026-11-09（用户第 6 条）：本地列表右键「转换为 MP3」（沿用旧本地列表的原逻辑）
# 2026-11-11（用户）：改成弹窗选择格式/参数。
# 2026-11-25：常量搬到 `editor.audio_editor`，与剪辑窗共用同一份（这里保留旧名字）。
CONV_FORMATS = _audio_editor.CONV_FORMATS
CONV_BITRATES = _audio_editor.CONV_BITRATES
CONV_SAMPLE_RATES = _audio_editor.CONV_SAMPLE_RATES
CONV_CHANNELS = _audio_editor.CONV_CHANNELS
CONV_LOSSLESS_EXT = _audio_editor.CONV_LOSSLESS_EXT


class _ConvSignals(QObject):
    one_done = Signal(object)
    all_done = Signal(int, int)


class _DirCountSignals(QObject):
    """目录歌曲数统计（工作线程 → 主线程）：(目录路径, 首数, 批次号)。

    批次号用于丢弃过期结果 —— 反复「添加/移除目录」时可能有多个统计线程在跑，
    只认最新一批，否则旧结果会把新列表的数字覆盖回去。
    """
    counted = Signal(str, int, int)


class _ScanSignals(QObject):
    """后台目录扫描 → 主线程填充（AUD-121）：(批次号, 目录, 文件列表)。"""
    ready = Signal(int, str, object)


def _convert_target_path(src, ext=".mp3", out_dir=None):
    """转换目标：同名换扩展名，已有同名文件加 (n)。

    `out_dir` 为空 → 与源文件同目录；否则输出到指定文件夹。
    """
    ext = str(ext or ".mp3")
    if not ext.startswith("."):
        ext = "." + ext
    if out_dir:
        base = os.path.join(str(out_dir), os.path.splitext(os.path.basename(src))[0])
    else:
        base = os.path.splitext(src)[0]
    dst = base + ext
    n = 1
    while os.path.exists(dst):
        dst = f"{base}({n}){ext}"
        n += 1
    return dst


def _try_remove(path):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except Exception:  # noqa: BLE001
        pass


class _ConvertThread(threading.Thread):
    """后台把一批文件转换成目标格式（逐个投递结果）。"""

    def __init__(self, jobs, bitrate, signals, ext=".mp3", sample_rate=None,
                 channels=None, delete_original=True, add_to_list=True,
                 out_dir=None):
        super().__init__(daemon=True)
        self._jobs = list(jobs or [])
        self._bitrate = bitrate
        self._sig = signals
        self._ext = ext
        self._sample_rate = sample_rate
        self._channels = channels
        self._delete_original = bool(delete_original)
        self._add_to_list = bool(add_to_list)
        self._out_dir = str(out_dir or "")

    def run(self):
        ok = fail = 0
        for src in self._jobs:
            dst = ""
            try:
                dst = _convert_target_path(src, self._ext, self._out_dir or None)
                _audio_editor.convert_audio(src, dst, bitrate=self._bitrate,
                                            sample_rate=self._sample_rate,
                                            channels=self._channels)
                ok += 1
                self._emit(self._sig.one_done, {
                    "src": src, "dst": dst, "error": "",
                    "delete_original": self._delete_original,
                    "add_to_list": self._add_to_list,
                })
            except Exception as e:  # noqa: BLE001
                fail += 1
                _try_remove(dst)
                self._emit(self._sig.one_done,
                           {"src": src, "dst": "", "error": str(e)[:160]})
        self._emit(self._sig.all_done, ok, fail)

    @staticmethod
    def _emit(sig, *args):
        """宿主窗口可能已被关闭（QObject 已销毁），此时静默丢弃结果。"""
        try:
            sig.emit(*args)
        except RuntimeError:
            pass


class _ConvertDialog(FramelessDialog):
    """音频转换设置窗（2026-11-11 用户：格式/参数/删原文件/加入列表）。

    与 `FramelessMessageBox` 同一套外壳：无边框、阴影、跟随主窗日夜主题。
    """

    def __init__(self, parent, count):
        super().__init__(parent, title="音频转换", min_width=480, show_pin=False)
        self._result = None
        self._build_ui(int(count))
        self._finalize_frameless()

    def _build_ui(self, count):
        main = self.content_layout
        main.setContentsMargins(20, 16, 20, 16)
        main.setSpacing(12)

        intro = QLabel(f"将选中的 {count} 个文件转换为：")
        intro.setStyleSheet("font-size:13px;")
        main.addWidget(intro)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)

        def _label(text):
            lb = QLabel(text)
            lb.setStyleSheet("font-size:12px;")
            return lb

        self.cb_fmt = QComboBox()
        self.cb_fmt.setFixedHeight(28)
        for label, ext in CONV_FORMATS:
            self.cb_fmt.addItem(label, ext)
        grid.addWidget(_label("输出格式"), 0, 0)
        grid.addWidget(self.cb_fmt, 0, 1)

        self.cb_br = QComboBox()
        self.cb_br.setFixedHeight(28)
        for label, br in CONV_BITRATES:
            self.cb_br.addItem(label, br)
        grid.addWidget(_label("音质 / 码率"), 1, 0)
        grid.addWidget(self.cb_br, 1, 1)

        self.cb_sr = QComboBox()
        self.cb_sr.setFixedHeight(28)
        for label, sr in CONV_SAMPLE_RATES:
            self.cb_sr.addItem(label, sr)
        grid.addWidget(_label("采样率"), 2, 0)
        grid.addWidget(self.cb_sr, 2, 1)

        self.cb_ch = QComboBox()
        self.cb_ch.setFixedHeight(28)
        for label, ch in CONV_CHANNELS:
            self.cb_ch.addItem(label, ch)
        grid.addWidget(_label("声道"), 3, 0)
        grid.addWidget(self.cb_ch, 3, 1)
        main.addLayout(grid)

        self.chk_delete = QCheckBox("删除原文件（转换成功后）")
        self.chk_delete.setChecked(True)
        self.chk_delete.setCursor(Qt.PointingHandCursor)
        main.addWidget(self.chk_delete)

        self.chk_add = QCheckBox("转换后加入当前列表")
        self.chk_add.setChecked(True)
        self.chk_add.setCursor(Qt.PointingHandCursor)
        main.addWidget(self.chk_add)

        self._hint = QLabel("")
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet("font-size:11px;")
        main.addWidget(self._hint)

        btn_row = QWidget()
        bl = QHBoxLayout(btn_row)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        bl.addStretch()
        dark = bool(self._is_dark())
        btn_ok = QPushButton("开始转换")
        btn_ok.setFixedHeight(32)
        btn_ok.setMinimumWidth(84)
        btn_ok.setCursor(Qt.PointingHandCursor)
        btn_ok.setStyleSheet(config.primary_button_qss(dark)
                             + "QPushButton { font-size:12px; }")
        btn_ok.clicked.connect(self._on_ok)
        btn_cancel = QPushButton("取消")
        btn_cancel.setFixedHeight(32)
        btn_cancel.setMinimumWidth(72)
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.setStyleSheet(config.button_qss(dark, pad="0 12px")
                                 + "QPushButton { font-size:12px; }")
        btn_cancel.clicked.connect(self.reject)
        bl.addWidget(btn_ok)
        bl.addWidget(btn_cancel)
        main.addWidget(btn_row)

        self.cb_fmt.currentIndexChanged.connect(self._on_fmt_changed)
        self.chk_delete.toggled.connect(self._update_hint)
        self.chk_add.toggled.connect(self._update_hint)
        self._on_fmt_changed()
        self._update_hint()

    def _on_fmt_changed(self, *_a):
        ext = str(self.cb_fmt.currentData() or "")
        lossless = ext in CONV_LOSSLESS_EXT
        self.cb_br.setEnabled(not lossless)
        if lossless:
            self.cb_br.setCurrentIndex(0)
        self.cb_br.setToolTip("无损格式不需要码率" if lossless else "")

    def _update_hint(self, *_a):
        delete = self.chk_delete.isChecked()
        add = self.chk_add.isChecked()
        if delete:
            self._hint.setText("转换成功后删除原文件，当前列表里的原位置会同步指向新文件。")
        elif add:
            self._hint.setText("保留原文件，转换结果会插到原文件的下一位。")
        else:
            self._hint.setText("只在磁盘生成新文件，不改动当前列表。")

    def _on_ok(self):
        ext = str(self.cb_fmt.currentData() or ".mp3")
        bitrate = None if ext in CONV_LOSSLESS_EXT else self.cb_br.currentData()
        self._result = {
            "ext": ext,
            "bitrate": bitrate,
            "sample_rate": self.cb_sr.currentData(),
            "channels": self.cb_ch.currentData(),
            "delete_original": bool(self.chk_delete.isChecked()),
            "add_to_list": bool(self.chk_add.isChecked()),
        }
        self.accept()

    def exec(self):
        super().exec()
        return self._result


_QSS = """
/* §8.304：页面根**不画底色**（顶栏 / 左右栏各自铺一层）。铺背景图时页面底色是
   「面板色 + alpha」，根再铺一层就会叠成两道、比侧栏深，所以只让最外层各画一次。 */
/* §8.303（用户）：整页一种底色 —— 顶部条也用页面同一个颜色（写 `transparent` 时
   QWidget 会落回调色板窗口色，和页面差一档，所以这里显式写 `%(bg)s`），只留分隔线 */
QWidget#ldHead { background:%(bg)s; border-bottom:1px solid %(border)s; }
QPushButton#ldSeg { background:transparent; border:none; border-radius:0;
    color:%(sub)s; padding:6px 18px; font-size:13px; }
QPushButton#ldSeg:hover { background:transparent; color:%(accent)s; }
QPushButton#ldSeg:checked { background:transparent; color:%(accent)s;
    font-weight:bold; }
QLabel#ldStatus { color:%(sub)s; font-size:11px; }
QWidget#ldPane { background:%(bg)s; }
QLabel#ldColTitle { color:%(sub)s; font-size:11px; padding:2px 4px; }
/* §8.303：`::item` 内边距清零后，首个/末个条目的选中底色会一直铺到列表的圆角上，
   圆角处就露出一块和圆角轮廓对不上的方角色块（用户："左栏和右栏边框处颜色有差别"）。
   给列表本身加一点点内边距（缩小 viewport，不压行控件高度），选中块就缩在里面了。 */
QListWidget#ldDirs { background:%(list_bg)s; border:none;
    border-radius:8px; color:%(fg)s; font-size:12px; outline:none;
    padding:3px 4px; }
/* §8.298：行内容由行控件自绘（名称 | 大小 | 时长 | 目录），item 内边距必须清零 ——
   留着 12px 的 item padding 会把行控件压成 14px 高，列全被裁掉。 */
QListWidget#ldDirs::item { padding:0px; border-radius:4px; }
QListWidget#ldDirs::item:selected { background:%(sel)s; color:%(accent)s; }
QListWidget#ldFiles, QListWidget#ldTasks { background:%(list_bg)s;
    border:none; border-radius:8px; color:%(fg)s;
    font-size:12px; outline:none; padding:3px 4px; }
QListWidget#ldFiles::item, QListWidget#ldTasks::item { padding:0px; border-radius:4px; }
QListWidget#ldFiles::item:selected, QListWidget#ldTasks::item:selected {
    background:%(sel)s; color:%(accent)s; }
/* §8.298（用户）：列表行内多列 —— 名称用正文色，其余列用次要文字色 */
QLabel#rowText { color:%(fg)s; background:transparent; }
QLabel#rowDur { color:%(sub)s; font-size:11px; background:transparent; }
QPushButton#ldBtn { background:transparent; border:none;
    border-radius:0; color:%(sub)s; padding:5px 10px; font-size:12px; }
QPushButton#ldBtn:hover { background:transparent; color:%(accent)s; }
QPushButton#ldBtn:disabled { color:%(sub)s; }
/* 2026-11-10：列表正上方的整单播放按钮（字大）；2026-11-11 用户：改用默认文字色 */
QPushButton#listPlayBtn { background:transparent; border:none; border-radius:0;
    color:%(fg)s; padding:5px 8px; font-size:14px; font-weight:600; }
QPushButton#listPlayBtn:hover { background:transparent; color:%(fg)s; }
/* §8.272（用户）：左右结构用一条竖线分隔，列表本身不再画边框 */
QFrame#vSep { background:%(border)s; border:none; }
/* 超窄滚动条：与本地列表 / 在线列表同款（6px、3px 圆角、30px 最小滑块、无箭头） */
QListWidget#ldDirs QScrollBar:vertical,
QListWidget#ldFiles QScrollBar:vertical,
QListWidget#ldTasks QScrollBar:vertical {
    background:transparent; width:6px; margin:0; border:none;
}
QListWidget#ldDirs QScrollBar::handle:vertical,
QListWidget#ldFiles QScrollBar::handle:vertical,
QListWidget#ldTasks QScrollBar::handle:vertical {
    background:%(scroll)s; border-radius:3px; min-height:30px;
}
QListWidget#ldDirs QScrollBar::handle:vertical:hover,
QListWidget#ldFiles QScrollBar::handle:vertical:hover,
QListWidget#ldTasks QScrollBar::handle:vertical:hover {
    background:%(scroll_hover)s;
}
QListWidget#ldDirs QScrollBar::add-line:vertical,
QListWidget#ldDirs QScrollBar::sub-line:vertical,
QListWidget#ldFiles QScrollBar::add-line:vertical,
QListWidget#ldFiles QScrollBar::sub-line:vertical,
QListWidget#ldTasks QScrollBar::add-line:vertical,
QListWidget#ldTasks QScrollBar::sub-line:vertical {
    height:0; background:transparent; border:none;
}
QListWidget#ldDirs QScrollBar::add-page:vertical,
QListWidget#ldDirs QScrollBar::sub-page:vertical,
QListWidget#ldFiles QScrollBar::add-page:vertical,
QListWidget#ldFiles QScrollBar::sub-page:vertical,
QListWidget#ldTasks QScrollBar::add-page:vertical,
QListWidget#ldTasks QScrollBar::sub-page:vertical {
    background:transparent;
}
"""

# 2026-11-10（用户）：顶部「播放此列表」要与右栏文件列表的**列表项左对齐**。
# 这几个常量同时供 `_build_local_pane` 与顶部标题行使用，改一处两边一起动。
_PANE_PAD = 12          # 本地页左右内边距
_DIRS_W = 190           # 左栏目录宽度
_PANE_GAP = 10          # 目录栏 / 竖线 / 文件列表之间的间距
_LIST_X = _PANE_PAD + _DIRS_W + _PANE_GAP + 1 + _PANE_GAP   # 右栏列表的 x = 223
_HEAD_PAD = 14          # 顶部标题行的左内边距


def _fmt_dur(sec) -> str:
    sec = float(sec or 0)
    if sec <= 0:
        return "--:--"
    return format_ms(int(sec * 1000))


def _fmt_size(n) -> str:
    """字节 → 「21.2MB」这种展示（<10MB 保留两位，与在线下载提示同口径）。"""
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        n = 0.0
    if n <= 0:
        return ""
    mb = n / (1024.0 * 1024.0)
    return f"{mb:.2f}MB" if mb < 10 else f"{mb:.1f}MB"


def _file_size(path) -> int:
    try:
        return int(os.path.getsize(path))
    except OSError:
        return 0


# §8.298（用户）：列表行内多列 —— 文件名（拉伸） | 大小 | 时长 | 所在目录
_ROLE_DUR_LABEL = Qt.UserRole + 1
_ROLE_COUNT_LABEL = Qt.UserRole + 2
# AUD-017：下载行增量刷新 —— 行内标签与“是否压灰”随行项存一份，进度更新只改文字
_ROLE_TASK_LABELS = Qt.UserRole + 10
_ROLE_TASK_DIM = Qt.UserRole + 11
# 已完成项的 isfile 结果缓存 5 秒：既不再每拍重复 stat，外部删文件也能在 5 秒内反映
_DL_DONE_STAT_TTL = 5.0
_FILE_ROW_H = 38
_DIR_ROW_H = 38
_COUNT_W = 46           # 左栏「N 首」列
_SIZE_W = 60            # 大小列
_DUR_W = 44             # 时长列
# §8.298（用户）：本地右栏只留「文件名 | 时长 | 大小」三列（路径在悬浮提示里），
# 下载项仍保留所在目录列（页宽够用）。
_TASK_DIR_W = 150       # 下载项的所在目录列


def _iter_audio_files(root):
    """递归收集 `root` 下（含子文件夹）的音频文件。"""
    for base, _dirs, names in os.walk(root):
        for n in names:
            if os.path.splitext(n)[1].lower() in config.AUDIO_EXTENSIONS:
                yield os.path.join(base, n)


# ---------------------------------------------------------------- 排序 / 手动顺序
# 2026-11-23（用户）：本地列表右键「排序方式」（名称 / 修改日期，再点同一项反向），
# 并且可拖拽调整顺序、重启后仍按手动顺序显示。状态落在独立的 json 里
# （放配置里会让 TingXue_Config.json 随文件数膨胀，且"恢复默认设置"不该清用户顺序）。
_LD_VIEW_STATE_FILE = "local_view.json"

# AUD-121/127：目录扫描结果的短时缓存（目录 → (时间戳, 文件列表)）。
# 「全部」视图扫描 + 左栏目录计数线程原来各走一遍 `os.walk`；现在同一批目录
# 在 `_SCAN_CACHE_TTL` 秒内只走一次。删除/转换/下载完成等会改动文件集合的
# 操作显式清缓存（`_invalidate_scan_cache`），外部新增文件最多 TTL 秒后可见。
_SCAN_CACHE_TTL = 3.0
# AUD-121：缓存未命中的 `os.walk` 串行化 —— 扫描线程与左栏计数线程同时启动时，
# 同一目录只让一个线程真正走盘，另一个等锁后直接复用结果。
_SCAN_IO_LOCK = threading.Lock()

# AUD-127：`local_view.json` 进程内缓存（按 mtime+size 失效），扫描一次只解析一次。
_VIEW_STATE_CACHE = {"sig": None, "data": {}}


def _view_state_path():
    return os.path.join(config.AV_PERSIST_DIR, _LD_VIEW_STATE_FILE)


def _load_view_state():
    try:
        p = _view_state_path()
        st = os.stat(p)
        sig = (int(st.st_mtime_ns), int(st.st_size))
        if _VIEW_STATE_CACHE.get("sig") == sig:
            return dict(_VIEW_STATE_CACHE.get("data") or {})
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
        _VIEW_STATE_CACHE["sig"] = sig
        _VIEW_STATE_CACHE["data"] = data
        return dict(data)
    except Exception:  # noqa: BLE001
        return {}


def _save_view_state(state):
    try:
        p = _view_state_path()
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
        # 保存后让缓存失效：下次按新文件的 mtime 重新读一次（写操作很少，代价可忽略）
        _VIEW_STATE_CACHE["sig"] = None
        _VIEW_STATE_CACHE["data"] = {}
    except Exception as e:  # noqa: BLE001
        write_log(f"[本地页] 保存排序状态失败：{str(e)[:80]}")


class LocalDownloadPage(QWidget):
    """侧栏最后一项「本地与下载」。"""

    play_requested = Signal(str)        # 本地文件绝对路径
    play_all_requested = Signal()       # 本地页「播放」：当前目录整单播放（从头）
    # §2026-11-09（用户第 6 条）：本地列表右键新增的动作
    play_next_requested = Signal(list)     # 稍后播放：插到当前播放的下一首
    search_requested = Signal(str)          # 搜索"歌名 / 歌手"（关键词）
    request_music_editor = Signal(str)      # 音乐剪辑
    request_audio_workbench = Signal(list)  # 音频处理工作台（转换/剪辑/分离），带选中文件
    request_lyric_search = Signal(str)      # 歌词与封面搜索（按文件路径）
    files_converted = Signal(object)        # [(src, dst, 删原文件, 加入列表), …]

    # §8.286：删文件前放开本应用占用的句柄（组合根注入，与本地列表窗同一套钩子）
    release_file_handles = None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ldRoot")
        # 跟随主壳当前明暗（写死 False 会让本地页在黑夜主题下先套一套浅色，
        # 主题广播漏掉时就成了"染色不全"）。
        self.dark_mode = bool(getattr(parent, "dark_mode", config.DARK_MODE_DEFAULT))
        self._dur = {}                  # path → seconds
        self._row_by_path = {}          # path → QListWidgetItem
        self._dirty_local = False
        self._seg = "local"
        # 下载进度最多 5Hz/任务；整表重建太贵，这里合并成 300ms 一次（AUD-122）
        self._dl_refresh_timer = QTimer(self)
        self._dl_refresh_timer.setSingleShot(True)
        self._dl_refresh_timer.setInterval(300)
        self._dl_refresh_timer.timeout.connect(self._refresh_downloads_now)
        self._converting = set()
        self._conv_pending = []         # 批量转换结果（AUD-128：结束时一次性通知主壳）
        self._deleting = False          # 删除文件进行中（AUD-125：屏蔽重入）
        # AUD-017：任务 id → 行项（增量刷新复用，不再 clear + 整表重建）
        self._dl_rows = {"run": {}, "done": {}}
        self._dl_done_stat = {}         # 已完成项 → (签名, 是否存在, 检查时间)
        self._dl_theme_dark = None      # 主题变化时让下载行整表重建一次
        self._scan_cache = {}           # 目录 → (时间戳, 文件列表)，见 `_SCAN_CACHE_TTL`
        self._scan_gen = 0              # AUD-121：扫描批次号（丢弃过期结果）
        self._scan_filled_dir = None    # 当前列表内容对应的目录（切目录时先清空）
        self._play_after_gen = None     # 目录右键「播放此列表」：等这批扫描落定后再播
        self._scan_sig = _ScanSignals(self)
        self._scan_sig.ready.connect(self._on_scan_ready)
        self._count_gen = 0
        self._count_sig = _DirCountSignals(self)
        self._count_sig.counted.connect(self._on_dir_counted)
        self._conv_sig = _ConvSignals(self)
        self._conv_sig.one_done.connect(self._on_convert_one)
        self._conv_sig.all_done.connect(self._on_convert_all_done)
        self._conv_thread = None
        self._build_ui()
        self._prober = _duration_probe.DurationProber(self)
        self._prober.duration_ready.connect(self._on_duration)
        svc = _dl_service.get_service()
        try:
            svc.task_added.connect(self._on_task_changed)
            svc.task_updated.connect(self._on_task_changed)
            svc.task_finished.connect(self._on_task_finished)
        except Exception:  # noqa: BLE001
            pass
        self.reload_dirs()
        self.refresh_downloads()
        self.set_dark_mode(self.dark_mode)
        self.sync_status()

    # ---------------------------------------------------------------- 构建
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        head = QWidget()
        head.setObjectName("ldHead")
        head.setFixedHeight(46)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(_HEAD_PAD, 0, _HEAD_PAD, 0)
        hl.setSpacing(0)
        self._grp = QButtonGroup(self)
        self._grp.setExclusive(True)
        self.btn_local = QPushButton("本地")
        self.btn_down = QPushButton("下载")
        # 分段按钮占一个固定宽度的容器：宽度 = 右栏列表的 x - 标题行左内边距，
        # 这样后面的「播放此列表」正好落在列表项的左边缘上（与收藏/排行榜一致）。
        seg_wrap = QWidget()
        sw = QHBoxLayout(seg_wrap)
        sw.setContentsMargins(0, 0, 0, 0)
        sw.setSpacing(6)
        for i, b in enumerate((self.btn_local, self.btn_down)):
            b.setObjectName("ldSeg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, idx=i: self._set_segment(idx))
            self._grp.addButton(b, i)
            sw.addWidget(b)
        sw.addStretch(1)
        seg_wrap.setFixedWidth(_LIST_X - _HEAD_PAD)
        hl.addWidget(seg_wrap)
        # 2026-11-11（用户）：播放按钮再右移 12px
        hl.addSpacing(12)
        self.btn_local.setChecked(True)
        # 2026-11-10（用户）：播放按钮上移到横线（ldHead 底边）上方，并与列表项左对齐；
        # 只在「本地」分段显示，下载分段隐藏。
        self.btn_play_all = PlayListButton("播放此列表")
        self.btn_play_all.setObjectName("listPlayBtn")
        self.btn_play_all.setFixedHeight(28)
        self.btn_play_all.setToolTip("清空当前列表，从第一首开始播放当前目录的全部歌曲")
        self.btn_play_all.clicked.connect(lambda: self.play_all_requested.emit())
        hl.addWidget(self.btn_play_all)
        hl.addStretch(1)
        self._status = QLabel("")
        self._status.setObjectName("ldStatus")
        hl.addWidget(self._status)
        root.addWidget(head)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)
        self._stack.addWidget(self._build_local_pane())
        self._stack.addWidget(self._build_download_pane())

    def _build_local_pane(self):
        w = QWidget()
        w.setObjectName("ldPane")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(_PANE_PAD, _PANE_PAD, _PANE_PAD, _PANE_PAD)
        lay.setSpacing(_PANE_GAP)

        # ---- 左：目录分组 ----
        left = QVBoxLayout()
        left.setSpacing(6)
        t = QLabel("目录")
        t.setObjectName("ldColTitle")
        left.addWidget(t)
        self.list_dirs = QListWidget()
        self.list_dirs.setObjectName("ldDirs")
        self.list_dirs.setItemDelegate(RowWidgetDelegate(self.list_dirs))
        self.list_dirs.setFixedWidth(_DIRS_W)
        self.list_dirs.currentRowChanged.connect(self._on_dir_changed)
        # 2026-11-10（用户）：左栏目录右键「播放此列表」
        self.list_dirs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_dirs.customContextMenuRequested.connect(self._on_dir_menu)
        left.addWidget(self.list_dirs, 1)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_add_dir = QPushButton("+ 添加目录")
        self.btn_del_dir = QPushButton("移除")
        self.btn_rescan = QPushButton("刷新")
        for b in (self.btn_add_dir, self.btn_del_dir, self.btn_rescan):
            b.setObjectName("ldBtn")
            b.setCursor(Qt.PointingHandCursor)
            row.addWidget(b)
        self.btn_add_dir.clicked.connect(self._on_add_dir)
        self.btn_del_dir.clicked.connect(self._on_remove_dir)
        self.btn_rescan.clicked.connect(lambda *_a: self._scan_current(force=True))
        left.addLayout(row)
        lay.addLayout(left)

        # §8.272（用户）：左右结构中间一条竖线（两侧列表不再画边框）
        _vsep = QFrame()
        _vsep.setObjectName("vSep")
        _vsep.setFixedWidth(1)
        lay.addWidget(_vsep)

        # ---- 右：文件列表（「播放此列表 / 文件（N）」已上移到顶部横线上方）----
        right = QVBoxLayout()
        right.setSpacing(6)
        self.list_files = ReorderListWidget(self)
        self.list_files.setObjectName("ldFiles")
        self.list_files.setItemDelegate(RowWidgetDelegate(self.list_files))
        self.list_files.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list_files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_files.customContextMenuRequested.connect(self._on_files_menu)
        self.list_files.itemDoubleClicked.connect(self._on_file_double)
        # 2026-11-23（用户）：拖拽调整顺序 → 记进当前目录的手动顺序并落盘
        self.list_files.rows_dropped.connect(self._on_files_reordered)
        self._file_loader = LazyRowWidgets(
            self.list_files,
            lambda i: self._attach_file_row(self.list_files.item(i)),
            batch=24, parent=self)
        right.addWidget(self.list_files, 1)
        lay.addLayout(right, 1)
        return w

    def _build_download_pane(self):
        w = QWidget()
        w.setObjectName("ldPane")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(6)

        row1 = QHBoxLayout()
        t1 = QLabel("下载中")
        t1.setObjectName("ldColTitle")
        row1.addWidget(t1)
        row1.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_retry = QPushButton("重试")
        self.btn_retry.setToolTip("对选中的已完成/失败任务重新下载")
        for b in (self.btn_cancel, self.btn_retry):
            b.setObjectName("ldBtn")
            b.setCursor(Qt.PointingHandCursor)
            row1.addWidget(b)
        self.btn_cancel.clicked.connect(self._on_cancel)
        self.btn_retry.clicked.connect(self._on_retry)
        lay.addLayout(row1)
        self.list_running = QListWidget()
        self.list_running.setObjectName("ldTasks")
        self.list_running.setItemDelegate(RowWidgetDelegate(self.list_running))
        self.list_running.setMaximumHeight(200)
        lay.addWidget(self.list_running)

        row2 = QHBoxLayout()
        t2 = QLabel("已完成")
        t2.setObjectName("ldColTitle")
        row2.addWidget(t2)
        row2.addStretch(1)
        self.btn_clear = QPushButton("清空已完成")
        self.btn_clear.setObjectName("ldBtn")
        self.btn_clear.setCursor(Qt.PointingHandCursor)
        self.btn_clear.clicked.connect(self._on_clear_finished)
        row2.addWidget(self.btn_clear)
        lay.addLayout(row2)
        self.list_done = QListWidget()
        self.list_done.setObjectName("ldTasks")
        self.list_done.setItemDelegate(RowWidgetDelegate(self.list_done))
        self.list_done.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_done.customContextMenuRequested.connect(self._on_done_menu)
        self.list_done.itemDoubleClicked.connect(self._on_done_double)
        lay.addWidget(self.list_done, 1)
        return w

    # ---------------------------------------------------------------- 主题
    def set_dark_mode(self, dark):
        self.dark_mode = bool(dark)
        c = _theme.theme_colors(self.dark_mode)
        # §8.304（用户）：铺背景图时，侧栏/标题栏/播放条都是「面板色 40%（黑夜）/30%（白天）」，
        # 而页面原来是「底色 10%」、列表透明 —— 黑夜下图右半边明显比左栏暗。这里把**页面**
        # 也抬到和侧栏同一个面板色（关图时 surface_css 自动返回实色面板），列表保持透明，
        # 于是页面 / 顶栏 / 两栏空隙 / 列表 / 侧栏全是同一个色。
        _page_bg = _theme.surface_css(
            self.dark_mode, "panel", 0.40 if self.dark_mode else 0.30)
        self.setStyleSheet(_QSS % {
            "bg": _page_bg,
            "panel": _theme.surface_css(
                self.dark_mode, "panel", 0.40 if self.dark_mode else 0.32),
            "list_bg": "transparent",
            "fg": c["fg"].name(),
            "sub": c["sub"].name(),
            "accent": c["accent"].name(),
            "border": c["border"].name(),
            "sel": c["row_sel"].name() if self.dark_mode else c["surface2"].name(),
            "surface2": c["surface2"].name(),
            "hov": "rgba(255,255,255,0.08)" if self.dark_mode else "rgba(0,0,0,0.06)",
            "scroll": c["scroll"].name(),
            "scroll_hover": c["scroll_hover"].name(),
        })
        # 2026-11-23（用户）：整单播放按钮的文字是自绘的，悬停强调色在这里跟随主题
        if callable(getattr(self.btn_play_all, "set_hover_color", None)):
            self.btn_play_all.set_hover_color(c["accent"])
        if callable(getattr(self.btn_play_all, "set_icon_dark", None)):
            self.btn_play_all.set_icon_dark(self.dark_mode)
        # AUD-017：压灰行的颜色是行控件内联样式，主题变了要整表重建一次
        self._dl_theme_dark = None

    # ---------------------------------------------------------------- 分段
    def _set_segment(self, idx):
        idx = 1 if int(idx) == 1 else 0
        self._seg = "down" if idx else "local"
        self._stack.setCurrentIndex(idx)
        # 播放按钮只属于「本地」分段（它已移到顶部横线上方）
        self.btn_play_all.setVisible(idx == 0)
        if self._seg == "local" and self._dirty_local:
            self._dirty_local = False
            self._scan_current()
        # §8.297（用户）：进入分段时状态栏给一句该页用途说明
        self.sync_status()

    def sync_status(self):
        """按当前分段复位状态栏（进入「本地与下载」页时由主壳调用）。"""
        if self._seg == "down":
            self.refresh_downloads()
            self._status.setText("管理下载项")
        else:
            self._status.setText("管理本地歌曲")

    def show_downloads(self):
        """播放条徽标点击 → 直接看下载。"""
        self.btn_down.setChecked(True)
        self._set_segment(1)

    def show_local(self):
        self.btn_local.setChecked(True)
        self._set_segment(0)

    # ---------------------------------------------------------------- 目录
    def reload_dirs(self, wait=False):
        cur = self._current_dir()
        self.list_dirs.blockSignals(True)
        self.list_dirs.clear()
        it = QListWidgetItem("全部")
        it.setData(Qt.UserRole, "")
        self.list_dirs.addItem(it)
        self._attach_dir_row(it, "全部", "")
        for d in config.local_dirs():
            x = QListWidgetItem(d)
            x.setData(Qt.UserRole, d)
            x.setToolTip(d)
            self.list_dirs.addItem(x)
            self._attach_dir_row(x, os.path.basename(d.rstrip("\\/")) or d, d)
        idx = 0
        if cur:
            for i in range(self.list_dirs.count()):
                if self.list_dirs.item(i).data(Qt.UserRole) == cur:
                    idx = i
                    break
        self.list_dirs.setCurrentRow(idx)
        self.list_dirs.blockSignals(False)
        self._scan_current(wait=wait)
        self._start_dir_count()

    def _attach_dir_row(self, item, name, path):
        """§8.298（用户）：目录行内两列 —— 名称（拉伸） | 歌曲数（右侧固定宽）。"""
        item.setSizeHint(QSize(0, _DIR_ROW_H))
        row = QWidget()
        row.setObjectName("ldDirRow")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(6)
        lb = _ElideLabel(name, row)
        lb.setObjectName("rowText")
        lb.setToolTip(path or name)
        lay.addWidget(lb, 1)
        cnt = QLabel("", row)
        cnt.setObjectName("rowDur")
        cnt.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cnt.setFixedWidth(_COUNT_W)
        lay.addWidget(cnt)
        item.setData(_ROLE_COUNT_LABEL, cnt)
        self.list_dirs.setItemWidget(item, row)

    def _update_dir_count(self, path, n):
        for i in range(self.list_dirs.count()):
            it = self.list_dirs.item(i)
            if str(it.data(Qt.UserRole) or "") != path:
                continue
            lab = it.data(_ROLE_COUNT_LABEL)
            if lab is not None:
                try:
                    lab.setText(f"{n} 首")
                except RuntimeError:
                    pass
            return

    def _on_dir_counted(self, path, n, gen):
        if gen == self._count_gen:
            self._update_dir_count(path, n)

    def _start_dir_count(self):
        """后台统计各目录歌曲数（递归、去重），结果按批次号丢弃过期值。

        AUD-121：与 `_scan_current` 共用 `_scan_cache` —— 刚扫过的目录直接复用
        文件列表，不再把同一批目录递归走第二遍。
        """
        self._count_gen += 1
        gen = self._count_gen
        dirs = list(config.local_dirs())

        def _run():
            seen = set()
            for d in dirs:
                paths = self._cached_dir_files(d)
                n = 0
                for p in paths:
                    n += 1
                    seen.add(os.path.normcase(os.path.abspath(p)))
                if gen != self._count_gen:
                    return
                try:
                    self._count_sig.counted.emit(d, n, gen)
                except RuntimeError:      # 页面已销毁
                    return
            try:
                self._count_sig.counted.emit("", len(seen), gen)
            except RuntimeError:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _current_dir(self) -> str:
        it = self.list_dirs.currentItem() if hasattr(self, "list_dirs") else None
        return str(it.data(Qt.UserRole) or "") if it is not None else ""

    def _on_dir_changed(self, _row):
        self._scan_current()

    def _on_dir_menu(self, pos):
        """左栏目录右键：播放此列表（切到该目录后整单播放）。"""
        item = self.list_dirs.itemAt(pos)
        if item is None:
            return
        m = QMenu(self)
        act = m.addAction("播放此列表")
        if m.exec(self.list_dirs.mapToGlobal(pos)) is not act:
            return
        if self.list_dirs.currentItem() is not item:
            self.list_dirs.setCurrentItem(item)     # 触发 currentRowChanged → 扫描
        else:
            self._scan_current()
        # AUD-121：扫描在后台，等这批结果落定后再发播放请求，否则会读到刚清空的列表
        self._play_after_gen = self._scan_gen

    def _make_dir_dialog(self):
        """构造多选目录对话框（独立出来便于探针验证选择模式）。"""
        dlg = QFileDialog(self, "添加本地目录（可多选）", config.audio_download_dir())
        dlg.setFileMode(QFileDialog.FileMode.Directory)
        dlg.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dlg.setOption(QFileDialog.Option.ShowDirsOnly, True)
        for view in dlg.findChildren(QListView) + dlg.findChildren(QTreeView):
            view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        # 用户 2026-11-11 第 1 条：qtbase_zh_CN.qm 里是 "Look in:" / "Files of type:"，
        # 而 Qt 6.9 的控件文本带了助记符（"&Look in:"），翻译命中不了 → 这里补齐。
        for lbl in dlg.findChildren(QLabel):
            _t = lbl.text().replace("&", "")
            if _t == "Look in:":
                lbl.setText("查找范围：")
            elif _t == "Files of type:":
                lbl.setText("文件类型：")
            elif _t == "File name:":
                lbl.setText("文件名：")
        return dlg

    def _pick_dirs_multi(self):
        """多选目录对话框（2026-11-10 用户："添加目录"支持多选）。

        Windows 原生目录选择器只允许单选，所以这里用 Qt 自绘对话框，并把内部
        列表/树设为 ExtendedSelection；确定后 `selectedFiles()` 返回所有选中目录。
        """
        dlg = self._make_dir_dialog()
        if dlg.exec() != QFileDialog.DialogCode.Accepted:
            return []
        return [str(p) for p in dlg.selectedFiles() if p and os.path.isdir(p)]

    def _on_add_dir(self):
        picked = self._pick_dirs_multi()
        if not picked:
            return
        dirs = config.local_dirs()
        added = 0
        for d in picked:
            if any(os.path.normcase(os.path.abspath(x))
                   == os.path.normcase(os.path.abspath(d)) for x in dirs):
                continue
            dirs.append(d)
            added += 1
        if not added:
            self._status.setText("所选目录都已在列表中")
            return
        config.set_local_dirs(dirs)
        self.reload_dirs()
        self._status.setText(f"已添加 {added} 个目录")

    def _on_remove_dir(self):
        d = self._current_dir()
        if not d:
            self._status.setText("「全部」不能移除")
            return
        dirs = [x for x in config.local_dirs()
                if os.path.normcase(os.path.abspath(x)) != os.path.normcase(os.path.abspath(d))]
        config.set_local_dirs(dirs)
        self.reload_dirs()

    # ---------------------------------------------------------------- 排序 / 手动顺序
    def _view_key(self) -> str:
        """当前视图的持久化键：具体目录用规范化路径，「全部」用 `__all__`。"""
        cur = self._current_dir()
        return os.path.normcase(os.path.abspath(cur)) if cur else "__all__"

    @staticmethod
    def _view_sort_of(view_key):
        """`view_key` 对应的排序口径 `(key, desc)`；`key` 为 `""` = 手动顺序。"""
        s = (_load_view_state().get("sorts") or {}).get(view_key) or {}
        key = str(s.get("key", "name") or "")
        if key not in ("name", "mtime", ""):
            key = "name"
        return key, bool(s.get("desc", False))

    def _view_sort(self):
        """当前视图的排序口径 `(key, desc)`（主线程入口，内部转静态实现）。"""
        return self._view_sort_of(self._view_key())

    def _set_view_sort(self, key, desc):
        st = _load_view_state()
        sorts = st.get("sorts")
        if not isinstance(sorts, dict):
            sorts = {}
        sorts[self._view_key()] = {"key": str(key), "desc": bool(desc)}
        st["sorts"] = sorts
        _save_view_state(st)

    @staticmethod
    def _saved_order_of(view_key):
        orders = _load_view_state().get("orders") or {}
        got = orders.get(view_key) or []
        return [str(p) for p in got if p]

    def _saved_order(self):
        return self._saved_order_of(self._view_key())

    def _save_manual_order(self, paths):
        """拖拽后的整份顺序落盘，并把本视图标记成"手动顺序"（随后双击等也照它走）。"""
        st = _load_view_state()
        orders = st.get("orders")
        if not isinstance(orders, dict):
            orders = {}
        orders[self._view_key()] = [str(p) for p in paths if p]
        st["orders"] = orders
        sorts = st.get("sorts")
        if not isinstance(sorts, dict):
            sorts = {}
        sorts[self._view_key()] = {"key": "", "desc": False}
        st["sorts"] = sorts
        _save_view_state(st)

    @staticmethod
    def _file_mtime(path):
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0

    def _on_files_reordered(self, rows, dst):
        """`ReorderListWidget.rows_dropped`：按落点重排 → 记成手动顺序 → 重刷列表。"""
        paths = self.current_paths()
        idx = sorted({int(r) for r in (rows or []) if 0 <= int(r) < len(paths)})
        if not idx:
            return
        picked = set(idx)
        moved = [paths[i] for i in idx]
        rest = [p for i, p in enumerate(paths) if i not in picked]
        dst = max(0, min(int(dst), len(rest)))
        rest[dst:dst] = moved
        self._save_manual_order(rest)
        # AUD-121：拖拽只是重排已显示的行，不必再回磁盘枚举；同时作废在途扫描结果。
        self._scan_gen += 1
        self._fill_files(self._scan_gen, self._current_dir(), rest)

    # ---------------------------------------------------------------- 扫描
    @staticmethod
    def _dir_sig(d):
        """目录签名 `(mtime_ns, size)`：目录内增删文件时 Windows 会更新 mtime，
        用它判断缓存是否还新鲜。"""
        try:
            st = os.stat(d)
            return (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return None

    def _cached_dir_files(self, d):
        """目录 → 音频文件列表（短时缓存，AUD-121）。同一批目录被 `_scan_current`
        与左栏计数线程重复遍历时只走一次 `os.walk`；目录签名变了立即重扫
        （外部在本目录下增删文件也能看到；深层子目录内的改动最多等 TTL）。"""
        now = time.time()
        sig = self._dir_sig(d)
        ent = self._scan_cache.get(d)
        if ent is not None and (now - ent[0]) < _SCAN_CACHE_TTL and ent[2] == sig:
            return ent[1]
        # 两个线程可能同时未命中：等锁后先复查，避免同一目录走两遍 os.walk。
        with _SCAN_IO_LOCK:
            ent = self._scan_cache.get(d)
            if (ent is not None and (time.time() - ent[0]) < _SCAN_CACHE_TTL
                    and ent[2] == self._dir_sig(d)):
                return ent[1]
            paths = list(_iter_audio_files(d))
            self._scan_cache[d] = (time.time(), paths, self._dir_sig(d))
            return paths

    def _scan_dir_files(self, d, force=False):
        """单个目录的文件列表；`force` 绕过缓存（「刷新」按钮）。"""
        if not force:
            return self._cached_dir_files(d)
        with _SCAN_IO_LOCK:
            paths = list(_iter_audio_files(d))
            self._scan_cache[d] = (time.time(), paths, self._dir_sig(d))
            return paths

    def _invalidate_scan_cache(self):
        """文件集合被本页改动后清缓存（删除/转换/下载完成等）。"""
        self._scan_cache.clear()

    def _collect_files(self, dirs, view_key, force=False):
        """后台线程执行：枚举目录、去重、按视图排序（不碰 Qt 控件）。"""
        files, seen = [], set()
        for d in dirs:
            # 2026-11-10（用户）：穿透子文件夹递归扫描
            for p in self._scan_dir_files(d, force):
                k = os.path.normcase(os.path.abspath(p))
                if k in seen:
                    continue
                seen.add(k)
                files.append(p)
        # 2026-11-23（用户）：排序方式 / 手动拖拽顺序（都在 `local_view.json` 里）
        key, desc = self._view_sort_of(view_key)
        if key == "mtime":
            # 两次稳定排序：先按名称正序垫底，再按时间主排 —— 时间相同仍保持名称正序
            files.sort(key=lambda p: os.path.basename(p).casefold())
            files.sort(key=self._file_mtime, reverse=desc)
        elif key == "name":
            files.sort(key=lambda p: os.path.basename(p).casefold(), reverse=desc)
        else:
            order = {os.path.normcase(os.path.abspath(p)): i
                     for i, p in enumerate(self._saved_order_of(view_key))}
            files.sort(key=lambda p: (
                order.get(os.path.normcase(os.path.abspath(p)), len(order)),
                os.path.basename(p).casefold()))
        return files

    def _scan_current(self, force=False, wait=False):
        """重建「本地」文件列表。

        AUD-121：目录枚举 + 排序键默认放到后台线程，主线程只负责建行；结果带
        批次号，切目录/连续操作时旧结果自动丢弃。`wait=True` 保留同步路径
        （探针与必须立刻拿到结果的调用）。
        """
        cur = self._current_dir()
        view_key = self._view_key()
        dirs = [cur] if cur else config.local_dirs()
        self._scan_gen += 1
        gen = self._scan_gen
        self._play_after_gen = None     # 新一批扫描开始 → 旧的“扫描后播放”作废
        # 切到另一个目录先清空旧行，避免扫描期间「标题是新目录、内容还是旧目录」
        if cur != self._scan_filled_dir:
            self.list_files.clear()
            self._row_by_path = {}
            self._scan_filled_dir = None
        if wait:
            self._fill_files(gen, cur, self._collect_files(dirs, view_key, force))
            return

        def _run():
            try:
                files = self._collect_files(dirs, view_key, force)
            except Exception as e:  # noqa: BLE001
                write_log(f"[本地列表] 目录扫描失败：{str(e)[:120]}")
                files = []
            try:
                self._scan_sig.ready.emit(gen, cur, files)
            except RuntimeError:      # 页面已销毁
                pass

        threading.Thread(target=_run, daemon=True, name="local-scan").start()

    def _on_scan_ready(self, gen, cur, files):
        """后台扫描结果回到主线程；不是最新一批就丢弃。"""
        self._fill_files(gen, cur, files)

    def _fill_files(self, gen, cur, files):
        """主线程：按扫描结果重建列表（行控件仍由 `_file_loader` 懒挂）。"""
        if gen != self._scan_gen:
            return
        self.list_files.clear()
        self._row_by_path = {}
        for p in files:
            item = self._make_file_item(p)
            self._row_by_path[os.path.normcase(os.path.abspath(p))] = item
        # 用户 2026-11-11：item 全部先建好（播放/选中语义不变），行控件只挂前 24 行，
        # 其余滚动到视口时再挂；时长探测也跟着行控件走，不再一次排几百首。
        self._file_loader.reset()
        self._update_dir_count(cur, len(files))
        self._scan_filled_dir = cur
        self._dirty_local = False
        # 目录右键「播放此列表」等的是这批结果：填完再播，current_paths 才是新目录
        if self._play_after_gen == gen:
            self._play_after_gen = None
            self.play_all_requested.emit()

    def _make_file_item(self, path):
        """只建轻量 item（行控件由 `_attach_file_row` 按需挂）。"""
        name = os.path.basename(path)
        item = QListWidgetItem(name)          # 文本留一份：探针/无障碍读取都方便
        item.setData(Qt.UserRole, path)
        item.setToolTip(path)
        item.setSizeHint(QSize(0, _FILE_ROW_H))
        self.list_files.addItem(item)
        return item

    def _attach_file_row(self, item):
        """给一行挂控件（第一次进入视口时）；顺便补探这一首的时长。"""
        if item is None or self.list_files.itemWidget(item) is not None:
            return
        path = str(item.data(Qt.UserRole) or "")
        if not path:
            return
        name = os.path.basename(path)
        row = QWidget()
        row.setObjectName("ldFileRow")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)
        lb = _ElideLabel(name, row)
        lb.setObjectName("rowText")
        lay.addWidget(lb, 1)
        dur = QLabel(_fmt_dur(self._dur.get(path, 0)), row)
        dur.setObjectName("rowDur")
        dur.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        dur.setFixedWidth(_DUR_W)
        lay.addWidget(dur)
        size_lab = QLabel(_fmt_size(_file_size(path)), row)
        size_lab.setObjectName("rowDur")
        size_lab.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        size_lab.setFixedWidth(_SIZE_W)
        lay.addWidget(size_lab)
        item.setData(_ROLE_DUR_LABEL, dur)
        self.list_files.setItemWidget(item, row)
        # 时长按需探测：只探真正露过面的文件（滚动时再补下一批）
        if path not in self._dur:
            try:
                self._prober.probe([path])
            except Exception as e:  # noqa: BLE001
                write_log(f"[本地] 时长探测启动失败：{str(e)[:80]}")

    def _attach_task_row(self, lst, item, name, cols, dim=False):
        """下载项行：文件名（拉伸） | 若干固定列（目录/大小/进度或用时）。

        `dim=True`（文件不存在/已取消/失败）时整行压灰 —— 行控件里的标签不吃
        `item.setForeground()`，只能给行控件单设一份样式。
        """
        item.setSizeHint(QSize(0, _FILE_ROW_H))
        row = QWidget()
        row.setObjectName("ldFileRow")
        if dim:
            row.setStyleSheet("QLabel { color: %s; }"
                              % ("#8a8a8a" if self.dark_mode else "#9a9a9a"))
        lay = QHBoxLayout(row)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)
        lb = _ElideLabel(name, row)
        lb.setObjectName("rowText")
        lay.addWidget(lb, 1)
        labels = [lb]
        for text, width, align, mode in cols:
            if mode is None:
                lab = QLabel(text, row)
            else:
                lab = _ElideLabel(text, row, mode)
            lab.setObjectName("rowDur")
            lab.setAlignment(align)
            lab.setFixedWidth(width)
            lay.addWidget(lab)
            labels.append(lab)
        # AUD-017：行项已存在时只换行控件，不能重复 addItem
        if lst.row(item) < 0:
            lst.addItem(item)
        lst.setItemWidget(item, row)
        item.setData(_ROLE_TASK_LABELS, labels)
        item.setData(_ROLE_TASK_DIM, bool(dim))

    def _on_duration(self, path, sec):
        self._dur[path] = float(sec or 0)
        item = self._row_by_path.get(os.path.normcase(os.path.abspath(path)))
        if item is not None:
            lab = item.data(_ROLE_DUR_LABEL)
            if lab is not None:
                try:
                    lab.setText(_fmt_dur(self._dur[path]))
                except RuntimeError:
                    pass

    # ---------------------------------------------------------------- 文件操作
    def _selected_paths(self):
        return [str(i.data(Qt.UserRole) or "") for i in self.list_files.selectedItems()
                if i.data(Qt.UserRole)]

    def current_paths(self) -> list:
        """当前「本地」视图里的全部文件（双击时据此整目录替换当前列表）。"""
        out = []
        for i in range(self.list_files.count()):
            it = self.list_files.item(i)
            p = (it.data(Qt.UserRole) if it is not None else "") or ""
            if p:
                out.append(str(p))
        return out

    def current_label(self) -> str:
        """当前目录名（写进当前列表的来源提示）。"""
        it = self.list_dirs.currentItem() if hasattr(self, "list_dirs") else None
        name = it.text() if it is not None else ""
        return f"本地 · {name}" if name else "本地"

    def _on_file_double(self, item):
        p = str(item.data(Qt.UserRole) or "") if item is not None else ""
        if p:
            self.play_requested.emit(p)

    def _on_files_menu(self, pos):
        """本地列表右键（§2026-11-09 用户第 6 条）。"""
        item = self.list_files.itemAt(pos)
        if item is None:
            return
        if not item.isSelected():
            self.list_files.clearSelection()
            item.setSelected(True)
            self.list_files.setCurrentItem(item)
        paths = [p for p in self._selected_paths() if p]
        path = str(item.data(Qt.UserRole) or "")
        if not paths and path:
            paths = [path]
        if not paths:
            return
        menu = QMenu(self)
        act_play = menu.addAction("播放")
        act_next = menu.addAction("稍后播放")
        kw_name, kw_artist = self._search_keywords(path)
        act_s_name = act_s_artist = None
        if kw_name or kw_artist:
            menu.addSeparator()
        if kw_name:
            act_s_name = menu.addAction(f'搜索“{kw_name}”')
        if kw_artist and kw_artist != kw_name:
            act_s_artist = menu.addAction(f'搜索“{kw_artist}”')
        menu.addSeparator()
        # 2026-11-30（用户）：快捷「转换为 MP3 ➡ 原码率 / 128K / 320K」，
        # 输出到源文件夹、成功后删源文件，并由主壳把原列表的原位置指向新文件。
        mp3_menu = menu.addMenu("转换为 MP3")
        mp3_acts = {}
        for _lb, _br in (("原码率", None), ("128K", 128), ("320K", 320)):
            _a = mp3_menu.addAction(_lb)
            mp3_acts[_a] = _br
        # 2026-11-25（用户）：音频转换合并进「音频处理工作台」，右键不再单列。
        # 原来的「音乐剪辑」也换成工作台，右键选中的文件直接带进去。
        act_workbench = menu.addAction("音频工作台")
        act_workbench.setEnabled(any(os.path.isfile(p) for p in paths))
        act_lyric = menu.addAction("歌词与封面搜索")
        act_lyric.setEnabled(bool(path) and os.path.isfile(path))
        menu.addSeparator()
        all_fav = all(_fav.has("local", p) for p in paths)
        act_fav = menu.addAction(
            "取消收藏" if all_fav else
            ("收藏这首歌" if len(paths) == 1 else f"收藏选中的 {len(paths)} 首"))
        sub = menu.addMenu("添加到列表")
        clist_acts = {}
        try:
            _lists = _clist.list_meta()
        except Exception:  # noqa: BLE001
            _lists = []
        for x in _lists:
            a = sub.addAction(x["name"])
            clist_acts[a] = x["id"]
        if clist_acts:
            sub.addSeparator()
        a_new = sub.addAction("＋ 新建列表…")
        clist_acts[a_new] = "__new__"
        menu.addSeparator()
        act_open = menu.addAction("打开所在文件夹")
        # 2026-11-23（用户）：排序方式 —— 名称 / 修改日期；点同一项一次正序、再点倒序。
        sort_menu = menu.addMenu("排序方式")
        _cur_key, _cur_desc = self._view_sort()
        sort_acts = {}
        for _k, _lb in (("name", "名称"), ("mtime", "修改日期")):
            _t = _lb + (f" {'↓' if _cur_desc else '↑'}" if _cur_key == _k else "")
            a = sort_menu.addAction(_t)
            a.setCheckable(True)
            a.setChecked(_cur_key == _k)
            sort_acts[a] = _k
        # 2026-11-30（用户）：复制文件到系统剪贴板（CF_HDROP），可在资源管理器里粘贴。
        act_copy = menu.addAction("复制")
        # §8.286（用户）：本地列表右键补「删除文件」（多选显示数量）
        act_del = menu.addAction(
            "删除文件" if len(paths) <= 1 else f"删除文件（{len(paths)} 首）")
        act_refresh = menu.addAction("刷新")

        act = menu.exec(self.list_files.mapToGlobal(pos))
        if act is None:
            return
        if act is act_play:
            self.play_requested.emit(paths[0])
        elif act is act_next:
            self.play_next_requested.emit(paths)
        elif act is act_s_name:
            self.search_requested.emit(kw_name)
        elif act is act_s_artist:
            self.search_requested.emit(kw_artist)
        elif act in mp3_acts:
            self.convert_paths_to_mp3(paths, bitrate=mp3_acts[act])
        elif act is act_workbench:
            self.request_audio_workbench.emit(list(paths))
        elif act is act_lyric:
            self.request_lyric_search.emit(path)
        elif act is act_fav:
            # AUD-129：菜单只有「全部已收藏 → 取消」和「否则 → 收藏」两态，
            # 混合选中时只补未收藏的，绝不把已收藏的顺手取消掉。
            if all_fav:
                for p in paths:
                    _fav.toggle({"__local__": p, "name": os.path.basename(p),
                                 "duration": int(self._dur.get(p, 0) or 0)}, "local")
                self._status.setText(f"已取消收藏 {len(paths)} 首")
            else:
                added = 0
                for p in paths:
                    if _fav.has("local", p):
                        continue
                    _fav.toggle({"__local__": p, "name": os.path.basename(p),
                                 "duration": int(self._dur.get(p, 0) or 0)}, "local")
                    added += 1
                skipped = len(paths) - added
                self._status.setText(
                    f"已收藏 {added} 首" + (f"（{skipped} 首本来就在收藏里）" if skipped else ""))
        elif act is act_open:
            self._open_folder(paths[0])
        elif act is act_copy:
            self._copy_files_to_clipboard(paths)
        elif act in sort_acts:
            _k = sort_acts[act]
            _ck, _cd = self._view_sort()
            # 第一次点某项 → 正序；再点同一项 → 反过来
            self._set_view_sort(_k, (not _cd) if _ck == _k else False)
            self._scan_current()
        elif act is act_del:
            self._delete_files(paths)
        elif act is act_refresh:
            self._scan_current(force=True)
        elif act in clist_acts:
            self._add_paths_to_list(paths, clist_acts[act])

    def _search_keywords(self, path):
        """本地文件 → (歌名关键词, 歌手关键词)（从文件名猜，猜不到就空）。"""
        try:
            cands = _lxbridge.guess_title_artist(path) or []
            title, artist = cands[0] if cands else ("", "")
        except Exception:  # noqa: BLE001
            title, artist = os.path.splitext(os.path.basename(path or ""))[0], ""
        try:
            return (_lxbridge.name_for_search(title),
                    _lxbridge.artist_for_search(artist))
        except Exception:  # noqa: BLE001
            return (title, artist)

    def _open_folder(self, path):
        """打开所在文件夹并选中该文件（utils.open_folder 对文件走 /select）。"""
        try:
            open_folder(path)
        except Exception as e:  # noqa: BLE001
            self._status.setText(f"打开文件夹失败：{str(e)[:80]}")

    def _copy_files_to_clipboard(self, paths):
        """把选中文件放进系统剪贴板（Windows `CF_HDROP`），资源管理器可直接粘贴。

        Qt 的 `QMimeData.setUrls()` 在 Windows 上就是写 `CF_HDROP` —— 不需要额外
        调 Win32；只放真实存在的文件，避免粘出一堆空壳。
        """
        urls = []
        for p in paths or []:
            try:
                if p and os.path.isfile(p):
                    urls.append(QUrl.fromLocalFile(os.path.abspath(p)))
            except Exception:  # noqa: BLE001
                continue
        if not urls:
            self._status.setText("没有可复制的文件")
            return
        md = QMimeData()
        md.setUrls(urls)
        QApplication.clipboard().setMimeData(md)
        self._status.setText(
            f"已复制到剪贴板：{len(urls)} 个文件（可在资源管理器里粘贴）")

    # ---------------------------------------------------------------- 删除文件
    def _delete_files(self, paths):
        """删除本地文件（§8.286）：主题化确认 → 放开占用 → 删音频 → 删同名 .lrc → 刷新。

        确认框统一走 `FramelessMessageBox`（项目内不用 `QMessageBox`）：它是无边框窗，
        深浅色都跟着当前主题，按钮也是中文的「是 / 否」。
        """
        entries = [str(p) for p in (paths or []) if p and os.path.isfile(str(p))]
        if getattr(self, "_deleting", False):
            return                        # AUD-125：上一轮还没删完，屏蔽重入
        if not entries:
            self._status.setText("文件已不在磁盘上，已刷新列表")
            self._invalidate_scan_cache()
            self._scan_current(force=True)
            return
        if len(entries) == 1:
            text = (f"把「{os.path.basename(entries[0])}」从磁盘上永久删除？\n\n"
                    "此操作不可撤销（同名 .lrc 歌词一并删除）。")
        else:
            head = "\n".join("· " + os.path.basename(p) for p in entries[:8])
            more = f"\n… 共 {len(entries)} 个文件" if len(entries) > 8 else ""
            text = (f"把 {len(entries)} 个文件从磁盘上永久删除？\n\n{head}{more}"
                    "\n\n此操作不可撤销（同名 .lrc 歌词一并删除）。")
        if not FramelessMessageBox.yes_no(self, "删除文件", text):
            return
        deleted, failed = [], []
        self._deleting = True
        try:
            for p in entries:
                self._release_holders(p)
                err = self._remove_with_retry(p)
                if err is not None:
                    failed.append((os.path.basename(p), err))
                    continue
                self._remove_lyric(p)
                self._dur.pop(p, None)
                write_log(f"[本地] 已删除文件：{p}")
                deleted.append(p)
        finally:
            self._deleting = False
        if deleted:
            self._invalidate_scan_cache()
            self._scan_current(force=True)
            self._status.setText(f"已删除 {len(deleted)} 首")
        if failed:
            head = "\n".join(f"· {nm}：{e}" for nm, e in failed[:6])
            FramelessMessageBox.information(
                self, "部分文件删除失败",
                f"有 {len(failed)} 个文件删不掉：\n\n{head}\n\n"
                "若文件仍被其它程序占用，请关闭后重试。")

    def _release_holders(self, path):
        """删前放开本应用占着该文件的句柄（组合根注入；没注入就跳过）。"""
        fn = self.release_file_handles
        if not callable(fn):
            return
        try:
            if fn(path):
                write_log(f"[本地] 删前已停止占用该文件的播放：{os.path.basename(path)}")
        except Exception as e:  # noqa: BLE001
            write_log(f"[本地] 释放文件占用失败（仍会尝试删除）：{str(e)[:100]}")

    @staticmethod
    def _remove_with_retry(path, tries=30, interval=0.05):
        """删文件；被占用时重试（媒体后端卸载是异步的，句柄要等事件循环转一圈）。

        AUD-125：重试期间只转**非用户输入**事件 —— 既让媒体后端把句柄放掉，又不会
        让用户在删除过程中再点右键/切页造成重入（调用方另有 `_deleting` 标志兜底）。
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
                    QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
                    time.sleep(interval)
        return last

    @staticmethod
    def _remove_lyric(audio_path):
        """删除与音频同名的 .lrc（失败只记日志，不影响音频删除的结果）。"""
        lrc = ""
        try:
            lrc = (_lyrics.lrc_path_for(audio_path) if _lyrics is not None
                   else os.path.splitext(audio_path)[0] + ".lrc")
        except Exception:  # noqa: BLE001
            lrc = ""
        if not lrc:
            return
        try:
            if os.path.isfile(lrc):
                os.remove(lrc)
                write_log(f"[本地] 已删除同名歌词：{lrc}")
        except Exception as e:  # noqa: BLE001
            write_log(f"[本地] 删除歌词失败：{lrc} — {str(e)[:100]}")

    def _add_paths_to_list(self, paths, lid):
        paths = [p for p in (paths or []) if p]
        if not paths:
            return
        items = [_clist.item_from_local(p, os.path.basename(p), self._dur.get(p, 0))
                 for p in paths]
        if lid == "__new__":
            name = FramelessInputBox.get_text(self, "新建列表", "列表名称：")
            lid = _clist.create(name) if name else ""
            if not lid:
                self._status.setText("新建列表失败（名称为空或重名）")
                return
        if not lid:
            return
        added, skipped = _clist.add_items(lid, items)
        self._status.setText(f"已加入 {added} 首" + (f"，跳过 {skipped} 首" if skipped else ""))

    # ---------------------------------------------------------- 转换为 MP3
    def _needs_convert(self, path):
        if not path or not os.path.isfile(path):
            return False
        return path not in self._converting

    def convert_paths_to_mp3(self, paths, bitrate=None, ext=".mp3",
                             sample_rate=None, channels=None,
                             delete_original=True, add_to_list=True):
        """后台把选中的文件转换成目标格式，按用户选项清理/入列。"""
        if _audio_editor is None:
            FramelessMessageBox.information(
                self, "音频转换", "剪辑模块或 ffmpeg 不可用，无法转换。")
            return
        jobs = [p for p in (paths or []) if self._needs_convert(p)]
        if not jobs:
            FramelessMessageBox.information(
                self, "音频转换", "选中的条目里没有可转换的文件。")
            return
        self._converting.update(jobs)
        self._status.setText(f"音频转换：0/{len(jobs)}")
        write_log(f"[本地] 开始音频转换：{len(jobs)} 个文件 → {ext}"
                  f"（码率 {bitrate if bitrate else '原码率'}，"
                  f"采样率 {sample_rate or '原样'}，声道 {channels or '原样'}，"
                  f"删原文件={delete_original}，加入列表={add_to_list}）")
        self._conv_thread = _ConvertThread(
            jobs, bitrate, self._conv_sig, ext=ext, sample_rate=sample_rate,
            channels=channels, delete_original=delete_original,
            add_to_list=add_to_list)
        self._conv_thread.start()

    def _on_convert_one(self, res):
        res = res or {}
        src = res.get("src") or ""
        dst = res.get("dst") or ""
        err = res.get("error") or ""
        self._converting.discard(src)
        if err:
            write_log(f"[本地] 音频转换失败：{src} — {err}")
            self._status.setText(f"转换失败：{os.path.basename(src)}")
            return
        if dst:
            delete = bool(res.get("delete_original", True))
            add = bool(res.get("add_to_list", True))
            if delete:
                _try_remove(src)
            write_log(f"[本地] 已转换音频：{src} → {dst}")
            # 删原文件时必须同步列表里的旧路径；未删且勾选加入列表时插到原文件后一位。
            # AUD-128：先攒着，等 `all_done` 一次性通知主壳，避免每条都全量重写列表。
            if add or delete:
                self._conv_pending.append((src, dst, delete, add))

    def _on_convert_all_done(self, ok, fail):
        self._conv_thread = None
        self._status.setText(f"音频转换完成：成功 {ok}"
                             + (f"，失败 {fail}" if fail else ""))
        if self._conv_pending:
            batch = self._conv_pending
            self._conv_pending = []
            try:
                self.files_converted.emit(batch)     # 主壳按一次映射批量替换
            except Exception as e:  # noqa: BLE001
                write_log(f"[本地] 转换结果通知失败：{str(e)[:80]}")
        self._invalidate_scan_cache()
        self._scan_current(force=True)
        if fail:
            FramelessMessageBox.information(
                self, "音频转换结束",
                f"成功 {ok} 个，失败 {fail} 个。\n\n失败的文件保留原样（详见日志）。")

    # ---------------------------------------------------------------- 下载
    @staticmethod
    def _task_id(t):
        return str(t.get("id") or "")

    def _running_task_spec(self, t):
        """正在下载行 → 名称 / 行文本 / 四列 / 压灰 / 提示 / 路径。"""
        pct = int(t.get("percent") or 0)
        # §8.297（用户）：正在下载项要能看出"下到哪、多大、多快"，
        # 例：下载到 d:\music\你的样子.mp3  21.2MB  下载速度：0.8 MB/s
        path = str(t.get("path") or "")
        if not path:
            _n = str(t.get("name") or "未命名")
            path = os.path.join(str(t.get("dir") or ""), _n + ".mp3")
        size = _fmt_size(t.get("size"))
        speed = float(t.get("speed") or 0) / (1024.0 * 1024.0)
        speed_txt = f"下载速度：{speed:.1f} MB/s" if speed > 0 else "下载速度：--"
        bits = [f"下载到 {path}"]
        if size:
            bits.append(size)
        bits.append(f"{pct}%")
        bits.append(speed_txt)
        return {
            "running": True,
            "name": os.path.basename(path),
            "text": "    ".join(bits),
            "cols": [
                (os.path.dirname(path), _TASK_DIR_W, Qt.AlignLeft | Qt.AlignVCenter,
                 Qt.ElideMiddle),
                (size, _SIZE_W, Qt.AlignRight | Qt.AlignVCenter, None),
                (f"{pct}%", 42, Qt.AlignRight | Qt.AlignVCenter, None),
                (speed_txt, 112, Qt.AlignRight | Qt.AlignVCenter, None),
            ],
            "dim": False,
            "tip": path,
            "path": path,
        }

    def _done_task_spec(self, t):
        """已完成/失败/取消行 → 与正在下载同一套结构。"""
        tid = self._task_id(t)
        status = t.get("status")
        name = t.get("name") or "未命名"
        path = str(t.get("path") or "")
        dim = status != "done" or not path
        if status == "done":
            # AUD-017：同一任务的 isfile 结果缓存 5 秒，不再每拍重复 stat
            sig = (path, t.get("updated"), t.get("size"))
            now = time.time()
            cached = self._dl_done_stat.get(tid)
            if (cached is not None and cached[0] == sig
                    and (now - cached[2]) < _DL_DONE_STAT_TTL):
                exists = cached[1]
            else:
                exists = bool(path) and os.path.isfile(path)
                self._dl_done_stat[tid] = (sig, exists, now)
            if not exists:
                dim = True
            # §8.297（用户）：已下载项不再显示速度，改成「下载用时：32s」
            try:
                _elapsed = max(0.0, float(t.get("updated") or 0)
                               - float(t.get("created") or 0))
            except (TypeError, ValueError):
                _elapsed = 0.0
            _bits = [name]
            if path:
                _bits.append(path)
            _sz = _fmt_size(t.get("size"))
            if _sz:
                _bits.append(_sz)
            if _elapsed > 0:
                _bits.append(f"下载用时：{int(round(_elapsed))}s")
            if not exists:
                _bits.append("（文件不存在）")
            text = "    ".join(_bits)
            if _elapsed > 0:
                tail = f"下载用时：{int(round(_elapsed))}s"
            elif not exists:
                tail = "文件不存在"
            else:
                tail = ""
        elif status == "canceled":
            self._dl_done_stat.pop(tid, None)
            text = f"{name}    已取消"
            tail = "已取消"
        else:
            self._dl_done_stat.pop(tid, None)
            text = f"{name}    失败：{t.get('error') or ''}"
            tail = f"失败：{t.get('error') or ''}"
        return {
            "running": False,
            "name": name,
            "text": text,
            "cols": [
                (os.path.dirname(path), _TASK_DIR_W, Qt.AlignLeft | Qt.AlignVCenter,
                 Qt.ElideMiddle),
                (_fmt_size(t.get("size")), _SIZE_W, Qt.AlignRight | Qt.AlignVCenter,
                 None),
                (tail, 132, Qt.AlignRight | Qt.AlignVCenter, Qt.ElideRight),
            ],
            "dim": dim,
            "tip": path or text,
            "path": path,
        }

    def _make_task_item(self, tid, spec):
        item = QListWidgetItem(spec["text"])
        item.setData(Qt.UserRole, tid)
        if not spec.get("running"):
            item.setData(Qt.UserRole + 1, spec.get("path") or "")
        return item

    def _update_task_row(self, lst, item, spec):
        """就地更新一行；只有压灰状态变化时才重建行控件。"""
        dim = bool(spec.get("dim"))
        if dim != bool(item.data(_ROLE_TASK_DIM)):
            w = lst.itemWidget(item)
            if w is not None:
                lst.removeItemWidget(item)
                w.deleteLater()
            self._attach_task_row(lst, item, spec["name"], spec["cols"], dim=dim)
        else:
            labels = item.data(_ROLE_TASK_LABELS) or []
            texts = [spec["name"]] + [c[0] for c in spec["cols"]]
            for lab, text in zip(labels, texts):
                try:
                    if lab.text() != text:
                        lab.setText(text)
                except RuntimeError:      # 行控件已销毁
                    break
        if item.text() != spec["text"]:
            item.setText(spec["text"])
        tip = spec.get("tip") or ""
        if item.toolTip() != tip:
            item.setToolTip(tip)
        item.setData(Qt.ForegroundRole,
                     QColor("#8a8a8a" if self.dark_mode else "#9a9a9a") if dim else None)

    def _sync_task_list(self, lst, rows, specs):
        """按任务 id 增量同步一个列表（AUD-017）。

        `specs` = [(task_id, spec), …]，顺序即显示顺序（服务按 created 倒序）。
        行项复用：进度只改标签文字；新任务插入；消失的任务删除；顺序变了才搬行。
        """
        wanted = {tid for tid, _spec in specs}
        for tid in list(rows):
            if tid in wanted:
                continue
            item = rows.pop(tid)
            w = lst.itemWidget(item)
            if w is not None:
                lst.removeItemWidget(item)
                w.deleteLater()
            row = lst.row(item)
            if row >= 0:
                lst.takeItem(row)
        for pos, (tid, spec) in enumerate(specs):
            item = rows.get(tid)
            if item is not None and lst.row(item) < 0:   # 列表被外部清过
                rows.pop(tid, None)
                item = None
            if item is None:
                item = self._make_task_item(tid, spec)
                rows[tid] = item
                lst.insertItem(pos, item)
                self._attach_task_row(lst, item, spec["name"], spec["cols"],
                                      dim=bool(spec.get("dim")))
                self._update_task_row(lst, item, spec)
                continue
            cur = lst.row(item)
            if cur != pos:
                w = lst.itemWidget(item)
                if w is not None:
                    lst.removeItemWidget(item)
                lst.takeItem(cur)
                lst.insertItem(pos, item)
                if w is not None:
                    lst.setItemWidget(item, w)
            self._update_task_row(lst, item, spec)

    def refresh_downloads(self):
        """刷新下载页两个列表（AUD-017：按任务 id 增量更新，不整表重建）。"""
        svc = _dl_service.get_service()
        try:
            all_tasks = svc.tasks()
        except Exception:  # noqa: BLE001
            all_tasks = []
        # 主题切换后压灰行的内联颜色会过时：整表重建一次
        if self._dl_theme_dark != self.dark_mode:
            self._dl_theme_dark = self.dark_mode
            self.list_running.clear()
            self.list_done.clear()
            self._dl_rows = {"run": {}, "done": {}}
            self._dl_done_stat.clear()
        run_specs, done_specs = [], []
        for t in all_tasks:
            tid = self._task_id(t)
            if not tid:
                continue
            if t.get("status") == "running":
                run_specs.append((tid, self._running_task_spec(t)))
            else:
                done_specs.append((tid, self._done_task_spec(t)))
        live_done = {tid for tid, _spec in done_specs}
        for tid in list(self._dl_done_stat):
            if tid not in live_done:
                self._dl_done_stat.pop(tid, None)
        self._sync_task_list(self.list_running, self._dl_rows["run"], run_specs)
        self._sync_task_list(self.list_done, self._dl_rows["done"], done_specs)
        # §8.297（用户）：下载页的状态栏固定是「管理下载项」，这里不再改写成
        # "下载中 N 个"，下载进度看列表行即可。

    def _refresh_downloads_now(self):
        if self._seg == "down":
            self.refresh_downloads()

    def _on_task_changed(self, _tid):
        if self._seg == "down" and not self._dl_refresh_timer.isActive():
            self._dl_refresh_timer.start()

    @staticmethod
    def _in_local_dirs(path):
        """路径是否落在已配置的本地目录内（AUD-126：只有这种下载完成才需要重扫）。"""
        p = str(path or "")
        if not p:
            return False
        try:
            np = os.path.normcase(os.path.abspath(p))
            for d in config.local_dirs():
                nd = os.path.normcase(os.path.abspath(str(d or "")))
                if nd and (np == nd or np.startswith(nd + os.sep)):
                    return True
        except Exception:  # noqa: BLE001
            return False
        return False

    def _on_task_finished(self, tid):
        rec = _dl_service.get_service().get_task(tid) or {}
        done_here = (rec.get("status") == "done"
                     and (self._in_local_dirs(rec.get("path"))
                          or self._in_local_dirs(rec.get("dir"))))
        if done_here:
            self._dirty_local = True
        self._dl_refresh_timer.stop()
        if self._seg == "down":
            self.refresh_downloads()
        elif done_here:
            self._invalidate_scan_cache()
            self._scan_current(force=True)

    def _on_cancel(self):
        item = self.list_running.currentItem()
        if item is None:
            self._status.setText("先选中一个下载中的任务")
            return
        _dl_service.get_service().cancel(str(item.data(Qt.UserRole) or ""))
        self._status.setText("已请求取消…")

    def _on_retry(self):
        item = self.list_done.currentItem()
        if item is None:
            self._status.setText("先选中一个已完成/失败的任务")
            return
        tid = _dl_service.get_service().retry(str(item.data(Qt.UserRole) or ""))
        self._status.setText("已重新开始下载" if tid else "无法重试该任务")

    def _on_clear_finished(self):
        try:
            _dl_service.get_service().clear_finished()
        except Exception:  # noqa: BLE001
            pass
        self.refresh_downloads()

    def _on_done_double(self, item):
        if item is None:
            return
        p = str(item.data(Qt.UserRole + 1) or "")
        if p and os.path.isfile(p):
            self.play_requested.emit(p)

    def _on_done_menu(self, pos):
        item = self.list_done.itemAt(pos)
        if item is None:
            return
        menu = QMenu(self)
        act_play = menu.addAction("播放")
        act_open = menu.addAction("打开所在文件夹")
        act_retry = menu.addAction("重新下载")
        menu.addSeparator()
        act_del = menu.addAction("删除记录")
        act = menu.exec(self.list_done.mapToGlobal(pos))
        p = str(item.data(Qt.UserRole + 1) or "")
        tid = str(item.data(Qt.UserRole) or "")
        if act is act_play and p and os.path.isfile(p):
            self.play_requested.emit(p)
        elif act is act_open and p:
            self._open_folder(p)
        elif act is act_retry:
            self.list_done.setCurrentItem(item)
            self._on_retry()
        elif act is act_del:
            try:
                _dl_service.get_service().remove_task(tid)
            except Exception:  # noqa: BLE001
                pass
            self.refresh_downloads()
