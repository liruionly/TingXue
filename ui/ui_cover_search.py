# -*- coding: utf-8 -*-
r"""封面搜索选项卡（§2026-09-23 用户）。

用户原话："在歌词搜索那里，把歌词搜索变成一个选项卡，增加一个音乐封面搜索替换的
选项卡就叫"封面搜索"，可搜索封面预览供替换，用缩略图显示，每行 2~3 个。"

摆在「歌词搜索」窗里当**第二个选项卡** —— 两件事本来就是同一个诉求："这首歌的
歌词/封面不对，换一个"，放一个窗里比开两个入口自然。

线程模型与歌词页**刻意保持一致**（那边也是这么做的，理由相同：桥接是阻塞 HTTP）：
  · **搜索**在后台线程跑一次 → 拿到候选立刻回主线程把格子铺出来；
  · **每张图**各自在后台线程取（并发 4 路）→ 取到一张就回主线程把那一张贴上去。
所以网格是**一张张长出来**的，不是等全部取完才显示 —— 用户看到的是"陆续有图出现"，
而不是"卡住不动"。

"每行 2~3 个"是**按视口宽度算列数**（`CoverGridView.apply_cols`）：够宽 3 列、
窄了 2 列，不随窗口乱跳。缩略图统一**居中裁成方形**再显示，长短不一的封面在格子里
大小一致，看着才整齐。
"""
import threading

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QListView, QListWidget, QListWidgetItem, QPushButton,
    QVBoxLayout, QWidget,
)

try:
    from ui_frameless_dialog import ChineseLineEdit
    from utils import write_log
except ImportError:  # pragma: no cover
    from ui.ui_frameless_dialog import ChineseLineEdit
    from utils import write_log

try:
    import core.lx_bridge as lxbridge
except Exception:  # noqa: BLE001  pragma: no cover
    lxbridge = None

# 平台代号 → 中文名（与歌词页同源，各放一份避免跨 UI 模块互相 import）
_PLATFORM_NAMES = {"kw": "酷我", "wy": "网易云", "kg": "酷狗", "tx": "腾讯"}

_PER_LIMIT = 3          # 每个平台取几张候选（封面是"看图挑"，3 张足够）
_MAX_ITEMS = 12         # 候选总上限：再多就要取很多张图，等待时间不成比例地涨
_CONCURRENCY = 4        # 同时取几张图（网络请求，4 路并发足够且不打扰音源）

_MIN_CELL_W = 132       # 格子最小宽度（再窄缩略图就看不清了）
_MIN_COMFY_CELL_W = 150  # 放 3 列所需的"每格舒适宽度"（不够就退回 2 列，见 `_cols_for`）
_INNER_PAD = 16         # 图标相对格子的内缩
_TEXT_H = 38            # 格子下方留给两行文字的高度
# 状态行的"醒目"配色（用户 §2026-09-23：应用成功/失败要一眼看见；普通提示不变）
_OK_COLOR = "#3fa34d"
_ERR_COLOR = "#d9534f"


def _cols_for(viewport_w) -> int:
    """视口宽度 → 列数（**只会是 2 或 3**，用户要求"每行 2~3 个"）。

    规则按"每格够不够宽"来定，而不是写死一个像素阈值：
    能放下 3 列（每格 ≥ `_MIN_COMFY_CELL_W`）就 3 列，否则 2 列 —— 一直不会出现
    1 列（大得只剩一张）或 4 列以上（小得看不清）。
    窗口拉到很宽时仍然只给 3 列：格子再宽就只是白占地方，3 列看着最舒服。
    """
    try:
        vw = max(120, int(viewport_w))
    except Exception:  # noqa: BLE001
        return 2
    for c in (3, 2):
        if vw // c >= _MIN_COMFY_CELL_W:
            return c
    return 2


def _square_qimage(data):
    """图片字节 → **居中裁成方形**的 QImage（失败返回 None）。

    为什么裁方形：各平台封面有方有扁，直接按比例缩进格子会一张高一格矮、参差不齐。
    居中裁掉两边比"拉伸变形"好看得多（专辑封面主体几乎都在正中）。
    只裁不缩 —— 缩放交给 Qt 按当前 `iconSize` 去做，这样窗口改列数时图不用重算。
    """
    try:
        img = QImage.fromData(bytes(data))
        if img.isNull() or img.width() <= 0 or img.height() <= 0:
            return None
        s = min(img.width(), img.height())
        return img.copy((img.width() - s) // 2, (img.height() - s) // 2, s, s)
    except Exception:  # noqa: BLE001
        return None


def _placeholder_pixmap(side=96, text="…", dark=False):
    """占位图（加载中 / 无图）。

    有它才能"格子先摆出来、图后到" —— 否则取图那几秒里网格是一片空白，
    用户不知道是在忙还是坏了。
    """
    side = max(24, int(side))
    pm = QPixmap(side, side)
    pm.fill(QColor("#3a3a40") if dark else QColor("#e8e8ee"))
    p = QPainter(pm)
    try:
        p.setPen(QColor("#b8b8c2") if dark else QColor("#6a6a72"))
        f = p.font()
        f.setPointSize(max(8, side // 8))
        p.setFont(f)
        p.drawText(pm.rect(), Qt.AlignCenter, text)
    finally:
        p.end()
    return pm


class CoverGridView(QListWidget):
    """缩略图网格：按视口宽度决定 2 / 3 列。

    用 `QListWidget` 的 IconMode（而不是手摆 QGridLayout）是刻意的：
    选中、键盘导航、滚轮、双击都是现成的，而"列数"只要把 `gridSize` 按视口宽度
    重算一次就够 —— 手摆网格反而要自己实现这一整套。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # 枚举一律走 `QListView.xxx`（不用 `QListWidget.xxx`）：子类上的枚举名在不同
        # PySide6 版本里能否直接取到并不稳，而这几个值本来就是 QListView 定义的。
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)       # 宽度一变就重排
        self.setMovement(QListView.Static)         # 禁止拖动换位（只要"挑"，不要"排"）
        self.setWrapping(True)
        self.setUniformItemSizes(True)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.ElideRight)
        self.setSpacing(4)
        self.setSelectionMode(QListView.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._dark = False
        self.apply_cols()

    def set_dark(self, dark):
        self._dark = bool(dark)

    def apply_cols(self):
        """按视口宽度重算列数（2 或 3）与格子尺寸。"""
        try:
            vw = max(140, self.viewport().width())
            cols = _cols_for(vw)
            cw = max(_MIN_CELL_W, (vw - 2 * self.spacing()) // cols)
            self.setGridSize(QSize(cw, cw + _TEXT_H))
            self.setIconSize(QSize(max(48, cw - _INNER_PAD),
                                   max(48, cw - _INNER_PAD)))
            self.scheduleDelayedItemsLayout()
        except Exception:  # noqa: BLE001
            pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.apply_cols()

    def cols(self):
        """当前列数（给测试/自检用，免得去反解 gridSize）"""
        try:
            return _cols_for(self.viewport().width())
        except Exception:  # noqa: BLE001
            return 2


class CoverSearchTab(QWidget):
    """「封面搜索」选项卡：关键词 → 缩略图网格 → 挑一张替换。

    对外接口：
      · `set_keyword(kw)` / `ensure_started()`  预填关键词、首次进入本页时才开始搜
      · `selected_item()` / `apply_selected()`  当前选中的候选 / 执行替换
      · `can_apply()`                           当前选中的这张能不能替换
      · `selection_changed` 信号                选中变化（对话框据此刷新那个共用按钮）
      · `stop()`                                关窗时叫停后台线程

    不自己负责"写到哪、写完刷新谁"：那是调用方的事（`on_apply` 回调），
    本页只负责"搜、摆、挑" —— 与歌词页同一分工，都好单独测。
    """

    _searched = Signal(object)
    _one_ready = Signal(object)
    _finished = Signal()
    selection_changed = Signal()

    def __init__(self, keyword="", song_name="", on_apply=None, parent=None):
        super().__init__(parent)
        self._on_apply = on_apply
        self._items = []            # 与格子一一对应的候选 dict
        self._rows = {}             # key → QListWidgetItem
        self._stop = False
        self._running = False
        self._started = False       # 本页是否已经发起过搜索（懒启动用）
        self._keyword = (keyword or "").strip()
        self._song = song_name or ""
        self._dark = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 6, 0, 0)
        root.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.edit = ChineseLineEdit(self._keyword)
        self.edit.setPlaceholderText("曲名、或者 曲名 + 歌手（可改）")
        self.edit.setToolTip("想找哪首歌的封面就搜什么；搜不到就改一改再搜"
                             "（例如去掉「(DJ版)」这类后缀）")
        self.edit.returnPressed.connect(self._on_search)
        row.addWidget(self.edit, 1)
        self.btn_search = QPushButton("搜索封面")
        self.btn_search.setCursor(Qt.PointingHandCursor)
        self.btn_search.clicked.connect(self._on_search)
        row.addWidget(self.btn_search)
        root.addLayout(row)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        self.grid = CoverGridView()
        self.grid.setToolTip("点一张选中、双击即可替换当前歌曲的封面")
        self.grid.currentItemChanged.connect(lambda *_: self.selection_changed.emit())
        self.grid.itemDoubleClicked.connect(lambda _it: self.apply_selected())
        root.addWidget(self.grid, 1)

        hint = QLabel("提示：替换会把封面写进音频文件的标签里（本地曲 / 已缓存的在线曲都能写）。")
        hint.setWordWrap(True)
        root.addWidget(hint)
        self.lbl_hint = hint

        self._searched.connect(self._on_searched)
        self._one_ready.connect(self._on_one_ready)
        self._finished.connect(self._on_finished)

        self._apply_theme()
        self._sync_status_idle()

    # ---------------------------------------------------------------- 主题
    def set_dark(self, dark):
        self._dark = bool(dark)
        self._apply_theme()

    def _apply_theme(self):
        sub = "#b8b8c2" if self._dark else "#6a6a72"
        if hasattr(self, "lbl_status"):
            self.lbl_status.setStyleSheet(f"font-size:12px; color:{sub};")
        if hasattr(self, "lbl_hint"):
            self.lbl_hint.setStyleSheet(f"font-size:11px; color:{sub};")
        if hasattr(self, "grid"):
            self.grid.set_dark(self._dark)

    def _sync_status_idle(self):
        if not self._items:
            self._set_status("点「搜索封面」按当前曲名找封面。")

    def set_status(self, text, kind="info"):
        """外部改这一页的状态行（例如"已替换成 xxx"）。

        为什么不用弹窗告诉用户"换好了"：换封面是**可以反复试**的动作（挑一张看看、
        不满意再挑一张），每换一次弹一个必须点掉的模态框很烦。所以成功就写在状态行上，
        只有**失败**才弹（那需要用户注意）。

        `kind`：`"ok"` → 醒目绿、`"err"` → 醒目红、其余 → 主题灰
        （用户 §2026-09-23："应用成功/失败时用醒目的绿色/红色字体"）。
        """
        self._set_status(text, kind)

    def _sub_color(self):
        return "#b8b8c2" if bool(self._dark) else "#6a6a72"

    def _set_status(self, text, kind="info"):
        """状态行统一入口：每次都**显式设色**（否则上次的绿/红会残留到下一条提示）。"""
        if kind == "ok":
            style = f"font-size:12px; color:{_OK_COLOR}; font-weight:bold;"
        elif kind == "err":
            style = f"font-size:12px; color:{_ERR_COLOR}; font-weight:bold;"
        else:
            style = f"font-size:12px; color:{self._sub_color()};"
        try:
            self.lbl_status.setStyleSheet(style)
            self.lbl_status.setText(text or "")
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 懒启动
    def set_keyword(self, kw):
        kw = (kw or "").strip()
        if kw and not self.edit.text().strip():
            self.edit.setText(kw)
        self._keyword = self.edit.text().strip() or kw

    def ensure_started(self):
        """第一次真正进入本页时才发起搜索（用户只想要歌词时就不必付这份网络开销）。"""
        if self._started or self._running:
            return
        self._started = True
        if self.edit.text().strip():
            self._on_search()

    # ---------------------------------------------------------------- 搜索
    def _on_search(self):
        if self._running or lxbridge is None:
            if lxbridge is None:
                self._set_status("封面桥接不可用，无法搜索。", "err")
            return
        kw = self.edit.text().strip()
        if not kw:
            self._set_status("请先填关键词。")
            return
        self._keyword = kw
        self._started = True
        self._rows.clear()
        self._items = []
        self.grid.clear()
        self._stop = False
        self._running = True
        self.btn_search.setEnabled(False)
        self._set_status(f"正在搜索「{kw}」的封面…")
        self.selection_changed.emit()
        threading.Thread(target=self._worker, args=(kw,), daemon=True).start()

    def _worker(self, kw):
        """后台线程：先搜候选（立刻铺格子），再并发送图（取到一张回一张）。"""
        try:
            items = lxbridge.search_cover_candidates(kw, per_limit=_PER_LIMIT)
        except Exception as e:  # noqa: BLE001
            write_log(f"[封面搜索] 搜索失败：{str(e)[:100]}")
            items = []
        items = [it for it in (items or []) if it.get("id")][:_MAX_ITEMS]
        if self._stop or not self._safe_emit(self._searched, items):
            self._safe_emit(self._finished)
            return
        # 并发送图：最多 `_CONCURRENCY` 张同时取，取到一张就发一次信号
        sem = threading.Semaphore(_CONCURRENCY)

        def one(it):
            with sem:
                if self._stop:
                    return
                try:
                    lxbridge.enrich_cover_candidate(it)
                except Exception as e:  # noqa: BLE001
                    it["error"] = f"取封面失败：{str(e)[:60]}"
                self._safe_emit(self._one_ready, it)

        ths = [threading.Thread(target=one, args=(it,), daemon=True) for it in items]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        self._safe_emit(self._finished)

    @staticmethod
    def _safe_emit(sig, *args) -> bool:
        """发信号但容忍窗口已销毁（与歌词页同一套：关窗后后台线程不该抛崩）。"""
        try:
            sig.emit(*args)
            return True
        except RuntimeError:
            return False
        except Exception:  # noqa: BLE001
            return True

    def _on_searched(self, items):
        self._items = list(items or [])
        self._fill_grid()
        n = len(self._items)
        self._set_status(
            f"找到 {n} 个候选，正在加载缩略图…" if n else "没搜到，换个关键词试试。",
            "info" if n else "err")

    def _fill_grid(self):
        self.grid.clear()
        self._rows.clear()
        side = max(48, self.grid.iconSize().width())
        for it in self._items:
            key = it.get("key") or id(it)
            row = QListWidgetItem()
            row.setData(Qt.UserRole, key)
            row.setText(self._cell_text(it))
            row.setToolTip(self._cell_tip(it))
            row.setIcon(QIcon(_placeholder_pixmap(side, "…", self._dark)))
            self._rows[key] = row
            self.grid.addItem(row)
        if self.grid.count():
            self.grid.setCurrentRow(0)

    def _on_one_ready(self, item):
        """一张图取回来了（主线程）→ 原地贴到它的格子上"""
        row = self._rows.get(item.get("key") or id(item))
        if row is None:
            return
        img = _square_qimage(item.get("data")) if item.get("data") else None
        if img is not None:
            row.setIcon(QIcon(QPixmap.fromImage(img)))
        else:
            row.setIcon(QIcon(_placeholder_pixmap(
                max(48, self.grid.iconSize().width()), "无图", self._dark)))
        row.setText(self._cell_text(item))
        row.setToolTip(self._cell_tip(item))
        if item is self.selected_item():
            self.selection_changed.emit()

    def _on_finished(self):
        self._running = False
        self.btn_search.setEnabled(True)
        total = len(self._items)
        if total:
            got = sum(1 for i in self._items if i.get("data"))
            self._set_status(
                f"共 {total} 个候选，已加载 {got} 张缩略图。"
                "点一张选中，再按「用这张替换」（或双击）。")
        self.selection_changed.emit()

    # ---------------------------------------------------------------- 呈现
    @staticmethod
    def _cell_text(it):
        name = (it.get("name") or "(无题)").strip()
        artist = (it.get("artist") or "").strip()
        plat = _PLATFORM_NAMES.get(it.get("platform") or "", it.get("platform") or "")
        second = artist or plat
        if artist and plat:
            second = f"{artist} · {plat}"
        return f"{name}\n{second}" if second else name

    @staticmethod
    def _cell_tip(it):
        lines = [f"{it.get('name') or '(无题)'}"]
        if it.get("artist"):
            lines.append(f"歌手：{it['artist']}")
        plat = _PLATFORM_NAMES.get(it.get("platform") or "", it.get("platform") or "")
        if plat:
            lines.append(f"来源：{plat}")
        if it.get("album"):
            lines.append(f"专辑：{it['album']}")
        if it.get("error"):
            lines.append(f"⚠ {it['error']}")
        elif it.get("data"):
            lines.append(f"图片 {len(it['data']) // 1024 or 1} KB")
        return "\n".join(lines)

    # ---------------------------------------------------------------- 选中/替换
    def selected_item(self):
        row = self.grid.currentItem()
        if row is None:
            return None
        key = row.data(Qt.UserRole)
        for it in self._items:
            if (it.get("key") or id(it)) == key:
                return it
        return None

    def can_apply(self):
        it = self.selected_item()
        if it is None or self._running:
            return False
        if lxbridge is None:
            return False
        try:
            return bool(lxbridge.cover_candidate_usable(it))
        except Exception:  # noqa: BLE001
            return False

    def apply_selected(self):
        """把选中的封面交给调用方替换（返回是否成功，失败原因由调用方提示）"""
        it = self.selected_item()
        if it is None or not callable(self._on_apply):
            return
        data = it.get("data")
        if not data:
            return
        self._on_apply(bytes(data), it)

    def stop(self):
        """叫停后台线程（关窗时调）"""
        self._stop = True
