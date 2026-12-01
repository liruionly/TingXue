# -*- coding: utf-8 -*-
r"""搜歌词 → 挑一版替换（§2026-09-21 用户第 1 条）。

用户原话："歌词显示栏右侧增加一个透明背景刷新小按钮，当歌词不符（或者因关键词原因
搜索不到）时，点击弹出搜索歌词列表，搜索栏自动填入原搜索关键字（可修改），
下面是搜索到的可替换歌词列表（含时间信息），点击可替换。"

为什么要"人工挑"而不能全靠自动：自动那条路（`lx_bridge.fetch_lyric_any`）是按
"曲名+歌手"打分挑**最像**的，关键词本身不对时它挑不出来 —— 用户遇到的正是这种。
所以这里的思路是"把候选都摆出来、让人一眼看出哪条对"，顺手把**时间信息**
（行数 / 首句 / 有没有时间轴）显示出来，因为"能不能当字幕用"全看这个。

线程模型：搜索与逐条取词都在后台线程做（桥接是阻塞 HTTP），每取到一条就发一个信号
回主线程刷新那一行 —— 所以列表是**流式长出来**的，不是等全部取完才显示。

§2026-09-23（用户）本窗改成**选项卡**，加了第二页「封面搜索」：
"把歌词搜索变成一个选项卡，增加一个音乐封面搜索替换的选项卡就叫"封面搜索"，
可搜索封面预览供替换，用缩略图显示，每行 2~3 个。"
两页共用底部那一个按钮（文案随当前页变），封面页见 `ui/ui_cover_search.py`。
"""
import threading

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QTabWidget, QVBoxLayout, QWidget,
)

try:
    from ui_frameless_dialog import ChineseLineEdit, FramelessDialog
    from ui_frameless_msgbox import FramelessMessageBox
    from utils import write_log
except ImportError:  # pragma: no cover
    from ui.ui_frameless_dialog import ChineseLineEdit, FramelessDialog
    from ui.ui_frameless_msgbox import FramelessMessageBox
    from utils import write_log

# §2026-09-23（用户）：本窗第二个选项卡「封面搜索」。
# 与其它 UI 模块同款双路导入 —— 用**裸导入**那一份（应用走的就是它）。
try:
    from ui_cover_search import CoverSearchTab
except ImportError:  # pragma: no cover
    from ui.ui_cover_search import CoverSearchTab

try:
    import core.lx_bridge as lxbridge
except Exception:  # noqa: BLE001  pragma: no cover
    lxbridge = None

try:
    import core.lyric_search_cache as lscache
except Exception:  # noqa: BLE001  pragma: no cover
    lscache = None

# 平台代号 → 中文名（与在线音乐窗口那份同源，这里自己放一份避免跨 UI 模块互相 import）
_PLATFORM_NAMES = {"kw": "酷我音乐", "wy": "网易云音乐", "kg": "酷狗音乐", "tx": "腾讯音乐",
                   # §2026-09-23：专业歌词库兜底源（见 core/lrclib.py）。它不是音乐平台、
                   # 没有音频，只提供按录音版本登记的歌词，所以单列一个显示名。
                   "lrclib": "LRCLIB 歌词库"}
# 状态行的"醒目"配色（用户 §2026-09-23：应用成功/失败要一眼看见；普通提示不变）
_OK_COLOR = "#3fa34d"
_ERR_COLOR = "#d9534f"

_ROW_H = 52                 # 两行文字的最小行高（实际按当前字体行距自适应）
_MAX_ITEMS = 24             # 候选上限（再多取词就太慢了）


def fmt_duration(ms) -> str:
    """时长 → mm:ss。**入参是毫秒**（桥接搜索返回的 `duration` 就是毫秒：

    实测「赤伶」返回 270888，即 4:31 —— 与真实曲长一致；按"秒"解释会显示成 4514:48
    （第一版就把它显示成了 651:40 这种荒唐值）。单位与在线音乐窗口的 `_fmt_dur(ms)` 一致。
    """
    try:
        v = float(ms or 0)
    except Exception:  # noqa: BLE001
        return ""
    if v <= 0:
        return ""
    sec = int(round(v / 1000.0))
    if sec <= 0:
        return ""
    return f"{sec // 60:02d}:{sec % 60:02d}"


class LyricSearchDialog(FramelessDialog):
    """歌词搜索窗。

    用法::

        dlg = LyricSearchDialog(parent=win, dark_mode=True, keyword="笑纳 花僮",
                                song_name="笑纳", on_apply=fn)
        dlg.exec()

    `on_apply(lyric_text, item) -> (ok: bool, msg: str)`：由调用方负责"写到哪、写完刷新谁"
    —— 对话框只负责挑，不碰文件与播放状态（那样才好单独测）。

    §2026-09-21（用户）两条本地记忆：
      · 开窗时若该关键词**搜过**（`lyric_search_cache`），直接把上次那批候选铺出来、
        **不联网**；只有点「搜索」才重新联网刷新。
      · `current_key`（这首歌上次**手动替换**选中的候选）+ `song_key`：拿它把"当前使用项"
        排到第一行并**默认选中**；用户手工替换成功后由本窗写回记忆。
    """

    _searched = Signal(object)      # 整批搜索结果（含未取词的候选）
    _item_ready = Signal(object)    # 某一条取到歌词了（流式刷新）
    _finished = Signal()

    def __init__(self, parent=None, dark_mode=False, keyword="", song_name="",
                 on_apply=None, target_duration=0, current_key="", song_key="",
                 on_apply_cover=None):
        super().__init__(parent, title="搜索歌词 / 封面", min_width=480, min_height=420,
                         geometry_key="lyric_search", default_size=(566, 566),
                         show_pin=False)
        self.dark_mode = bool(dark_mode)
        self._on_apply = on_apply
        # §2026-09-23（用户）：封面替换的回调。与 `on_apply`（歌词）同款分工 ——
        # 本窗只负责"搜、摆、挑"，写到哪/写完刷新谁由调用方决定（好单独测）。
        self._on_apply_cover = on_apply_cover
        self._items = []            # 与列表行一一对应的候选 dict
        self._rows = {}             # id(item) → QListWidgetItem（流式刷新用）
        self._stop = False
        self._song = song_name or ""
        self._running = False
        self._keyword = (keyword or "").strip()
        # 当前曲目时长（毫秒）：取词结束后排序的一键（越接近越前）。
        # 拿不到就是 0，这一键整体失效（见 `lx_bridge.sort_lyric_candidates`）。
        try:
            self._target_ms = max(0, int(target_duration or 0))
        except Exception:  # noqa: BLE001
            self._target_ms = 0
        # "当前使用项"：这首歌上次**手动替换**选中的候选 key（排第一 + 默认选中），
        # 以及这首歌的身份键（替换成功后据此写回记忆）。
        self._current_key = (current_key or "").strip()
        self._song_key = (song_key or "").strip()

        root = self.content_layout

        _t = fmt_duration(self._target_ms)
        head = QLabel((f"正在为《{self._song}》换歌词 / 封面"
                       + (f"（本曲 {_t}）" if _t else "")) if self._song
                      else "搜索歌词 / 封面")
        head.setWordWrap(True)
        head.setStyleSheet("font-size:13px;")
        root.addWidget(head)
        self.lbl_head = head

        # ---------------------------------------------------------------- 选项卡
        # §2026-09-23（用户）："把歌词搜索变成一个选项卡，增加一个"封面搜索"的选项卡"。
        # 两个页**共用底部那一个按钮**（文案随当前页变："用这一版替换" / "用这张替换"）——
        # 各页各带一条按钮既占地方、又让人以为"这张卡上的按钮只管这一页"。
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # ---------------- 页 1：歌词搜索（原内容整体搬进来，逻辑一行未改）----------------
        self.lyric_page = QWidget()
        lv = QVBoxLayout(self.lyric_page)
        lv.setContentsMargins(0, 6, 0, 0)
        lv.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.edit = ChineseLineEdit(self._keyword)
        self.edit.setPlaceholderText("曲名、或者 曲名 + 歌手（可改）")
        self.edit.setToolTip("默认用当前曲目名；搜不到就改一改再搜"
                            "（例如去掉「(DJ版)」这类后缀）")
        self.edit.returnPressed.connect(self._on_search)
        row.addWidget(self.edit, 1)
        self.btn_search = QPushButton("搜索")
        self.btn_search.setCursor(Qt.PointingHandCursor)
        self.btn_search.clicked.connect(self._on_search)
        row.addWidget(self.btn_search)
        lv.addLayout(row)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("font-size:12px;")
        lv.addWidget(self.lbl_status)

        self.list = QListWidget()
        self.list.setUniformItemSizes(True)
        self.list.setToolTip(
            "双击一行即可用它替换当前歌词\n"
            "带「逐字歌词」标记的候选支持真逐字填充\n"
            "排序（取词完成后）：当前使用项 → 能当字幕用的 → 与当前曲目时长最接近的 → 曲名相似度高的")
        self.list.currentRowChanged.connect(self._sync_buttons)
        self.list.itemDoubleClicked.connect(lambda _it: self._apply_lyric())
        lv.addWidget(self.list, 1)

        self.tabs.addTab(self.lyric_page, "歌词搜索")

        # ---------------- 页 2：封面搜索 ----------------
        # **懒启动**：只有用户真的切到这一页才联网搜（只想要歌词的人不必付这份开销）。
        self.cover_page = CoverSearchTab(keyword=self._keyword, song_name=self._song,
                                         on_apply=self._on_cover_applied)
        self.tabs.addTab(self.cover_page, "封面搜索")
        self.cover_page.selection_changed.connect(self._sync_buttons)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # ---------------------------------------------------------------- 共用底部按钮
        br = QHBoxLayout()
        br.addStretch(1)
        self.btn_apply = QPushButton("用这一版替换")
        self.btn_apply.setCursor(Qt.PointingHandCursor)
        self.btn_apply.setMinimumWidth(120)
        self.btn_apply.clicked.connect(self._on_apply_clicked)
        br.addWidget(self.btn_apply)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        br.addWidget(self.btn_cancel)
        root.addLayout(br)

        self._searched.connect(self._on_searched)
        self._item_ready.connect(self._on_item_ready)
        self._finished.connect(self._on_finished)

        self._apply_theme()
        self._finalize_frameless()
        self._sync_buttons()
        # 开窗：**先看缓存**，有就直接铺出来（不联网）；没有才自动搜一次。
        if self._keyword:
            self._load_cached_or_search()

    # ---------------------------------------------------------------- 主题
    def _apply_theme(self):
        super()._apply_theme()
        dark = bool(self.dark_mode)
        sub = self._sub_color()
        if hasattr(self, "lbl_status"):
            self.lbl_status.setStyleSheet(f"font-size:12px; color:{sub};")
        # 封面页自己那两行说明文字也要跟着主题（它的配色由它自己管）
        if hasattr(self, "cover_page"):
            self.cover_page.set_dark(dark)

    def _sub_color(self):
        """普通提示用的"次要文字"色（跟随主题）。"""
        return "#b8b8c2" if bool(self.dark_mode) else "#6a6a72"

    def _set_status(self, text, kind="info"):
        """状态行统一入口：成功=**醒目绿**、失败=**醒目红**、其余=主题灰。

        用户 §2026-09-23："应用成功/失败时，窗口上的提示文本使用醒目的绿色/红色字体
        （正常提示不变）"。

        为什么要统一走这里而不是各自 `setText`：颜色是**留在 QLabel 上**的，
        只 `setText` 的话上一次的绿/红会残留到下一条普通提示上。所以每次显式设色。
        """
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

    # ---------------------------------------------------------------- 选项卡切换
    def _current_is_cover(self):
        """当前显示的是不是「封面搜索」页"""
        try:
            return self.tabs.currentWidget() is self.cover_page
        except Exception:  # noqa: BLE001
            return False

    def _on_tab_changed(self, _idx):
        """切页：**首次**进封面页才联网搜（懒启动），并刷新共用的那个按钮。"""
        if self._current_is_cover():
            try:
                # 显式重算一次列数：Qt 的 QStackedWidget **只给当前页做布局**，非当前页
                # 在别人调 resize 时不会被重排（实测：在歌词页拉窗口，封面页宽度纹丝不动）。
                # 虽然切过来时通常会补一次 resizeEvent，但"通常会"不该拿来当保证 ——
                # 这里点一下，保证**踩上这一页的瞬间列数就是对的**。
                self.cover_page.grid.apply_cols()
                self.cover_page.set_keyword(self._keyword or self.edit.text().strip())
                self.cover_page.ensure_started()
            except Exception as e:  # noqa: BLE001
                write_log(f"[封面搜索] 启动失败：{str(e)[:100]}")
        self._sync_buttons()

    # ---------------------------------------------------------------- 搜索
    def _on_search(self):
        if self._running or lxbridge is None:
            if lxbridge is None:
                self._set_status("歌词桥接不可用，无法搜索。", "err")
            return
        kw = self.edit.text().strip()
        if not kw:
            self._set_status("请先填关键词。")
            return
        self._keyword = kw
        self._rows.clear()
        self._items = []
        self.list.clear()
        self._stop = False
        self._running = True
        self.btn_search.setEnabled(False)
        self._set_status(f"正在搜索「{kw}」…")
        self._sync_buttons()
        threading.Thread(target=self._worker, args=(kw,), daemon=True).start()

    def _worker(self, kw):
        """后台线程：先搜出候选（立刻回主线程铺列表），再**逐条原地**取词并流式刷新。

        "原地"很重要：列表行是按候选 dict 绑定的，脚本里若另起一次搜索拿到新对象，
        就再也贴不回原来那一行了（第一版就是这个缺陷）。
        """
        try:
            # `target_duration` 传下去：LRCLIB 候选（§2026-09-23）按**时长**决胜排序 ——
            # 同名多版本（DJ版/现场版）只靠曲名分不开，时长是最有效的判据。
            items = lxbridge.search_lyric_candidates(
                kw, per_limit=6, target_duration=self._target_ms)
        except Exception as e:  # noqa: BLE001
            write_log(f"[歌词搜索] 搜索失败：{str(e)[:100]}")
            items = []
        if self._stop or not self._safe_emit(self._searched, items):
            self._safe_emit(self._finished)
            return
        for it in items[:_MAX_ITEMS]:
            if self._stop:
                break
            if not it.get("id"):
                continue
            try:
                lxbridge.enrich_lyric_candidate(it)
            except Exception as e:  # noqa: BLE001
                it["error"] = f"取词失败：{str(e)[:60]}"
            if not self._safe_emit(self._item_ready, it):
                return
        self._safe_emit(self._finished)

    @staticmethod
    def _safe_emit(sig, *args) -> bool:
        """发信号，但**容忍窗口已经被销毁**。

        为什么必须包一层：搜索/取词都在后台线程跑，而用户随时可能把窗口关掉 ——
        窗口是 `WA_DeleteOnClose`，关掉后 C++ 对象就没了，此时再 `emit()` 会抛
        `RuntimeError: Signal source has been deleted`（实测：后台线程直接带着
        异常退出，日志里留一条难看的 Traceback）。返回 False 表示"对方没了，别再干了"。
        """
        try:
            sig.emit(*args)
            return True
        except RuntimeError:
            return False
        except Exception:  # noqa: BLE001
            return True

    def _on_searched(self, items):
        # AUD-138：与 `_worker` 的取词范围保持一致 —— 只展示真正会去取词的那前 `_MAX_ITEMS`
        # 条，否则末尾几条永远停在占位符“…”且双击才被告知没时间轴。
        self._items = list(items or [])[:_MAX_ITEMS]
        self._fill_list()
        n = len(self._items)
        self._set_status(
            f"找到 {n} 条候选，正在逐条取歌词…" if n else "没搜到，换个关键词试试。",
            "info" if n else "err")

    def _load_cached_or_search(self):
        """开窗时的默认行为：该关键词**搜过**就直接铺缓存（不联网），否则才搜一次。

        用户："本次软件运行时搜索过，则保存到缓存，下次直接打开，点击搜索才会重新
        刷新搜索。" —— 所以「搜索」按钮始终是**强制重查**这条路（见 `_on_search`）。
        """
        items = []
        if lscache is not None:
            try:
                items = lscache.load_search(self._keyword)
            except Exception as e:  # noqa: BLE001
                write_log(f"[歌词搜索] 读缓存失败（改为联网搜索）：{str(e)[:100]}")
                items = []
        if not items:
            self._on_search()
            return
        self._items = list(items)
        # 缓存里存的是"上次搜完并排好的"顺序，但**当前使用项**可能已经变了
        # （用户后来又手工换了一版）→ 重新排一次，保证它仍在第一行。
        if lxbridge is not None:
            try:
                lxbridge.sort_lyric_candidates(self._items, self._target_ms,
                                               self._current_key)
            except Exception:  # noqa: BLE001
                pass
        self._fill_list()
        with_time = sum(1 for i in self._items if i.get("has_time"))
        with_word = sum(1 for i in self._items if i.get("has_word"))
        self._set_status(
            f"来自缓存：{len(self._items)} 条候选，其中 {with_time} 条带时间轴（可当字幕用）"
            + (f"，{with_word} 条含逐字歌词" if with_word else "")
            + "。点「搜索」可重新联网获取。")
        self._sync_buttons()

    def _fill_list(self, keep_key=None):
        """按 `self._items` 的当前顺序重建列表（首次铺列表、取词后重排都走这里）。

        默认选中优先级：**当前使用项**（若在列表里）→ `keep_key`（原选中那条）→ 第一行。
        当前使用项排在最前，所以第一行通常就是它；这里再显式选一次，
        是为了"重排前后选中项不跳走"与"一开窗就落在当前那版上"两个诉求都成立。
        """
        self.list.clear()
        self._rows.clear()
        # 用户 2026-11-11：默认界面字号改成 14px 后，固定 44px 行高装不下两行
        # （微软雅黑 14px 的 lineSpacing=19，两行 + 内边距要 46px）→ 第二行
        # "时长 · N 行 · 首句"被裁掉。行高改为按当前字体行距自适应。
        _fm = self.list.fontMetrics()
        _row_h = max(_ROW_H, _fm.lineSpacing() * 2 + 16)
        for it in self._items:
            key = it.get("key") or id(it)
            row = QListWidgetItem(self._row_text(it))
            row.setSizeHint(QSize(10, _row_h))
            row.setData(Qt.UserRole, key)
            self._rows[key] = row
            self.list.addItem(row)
        pick = None
        if self._current_key and self._current_key in self._rows:
            pick = self._rows[self._current_key]
        elif keep_key is not None and keep_key in self._rows:
            pick = self._rows[keep_key]
        if pick is not None:
            self.list.setCurrentItem(pick)
        elif self.list.count():
            self.list.setCurrentRow(0)

    def _on_item_ready(self, item):
        """某条候选的歌词取回来了（主线程）→ 原地刷新那一行"""
        row = self._rows.get(item.get("key") or id(item))
        if row is not None:
            row.setText(self._row_text(item))
        if item is self._selected():
            self._sync_buttons()

    def _on_finished(self):
        self._running = False
        self.btn_search.setEnabled(True)
        if self._stop:
            # AUD-139：窗口正在关闭时的迟到完成信号：只复位按钮，不排序、不写缓存 ——
            # 否则会把“只取到一部分词”的候选列表存进缓存，下次开窗这些行都是半成品。
            self._sync_buttons()
            return
        # **全部取词结束后**才排序（用户："歌词测试完成后做一次排序"）。必须等到这一步：
        # "有效"这一键依赖取词填出来的 `has_time / line_count`，边取词边排会拿半成品去比。
        if lxbridge is not None and self._items:
            try:
                cur = self.list.currentItem()
                keep = cur.data(Qt.UserRole) if cur is not None else None
                lxbridge.sort_lyric_candidates(self._items, self._target_ms,
                                               self._current_key)
                self._fill_list(keep_key=keep)
            except Exception as e:  # noqa: BLE001
                # 排序失败不该毁掉已经取到的歌词：记一笔、保持原顺序继续。
                write_log(f"[歌词搜索] 排序失败（保持原顺序）：{str(e)[:100]}")
        # 这次是**真实搜索**（本方法只由后台线程的 `_finished` 触发）→ 存进缓存，
        # 下次开窗就能直接铺出来、不必联网（用户要求）。
        if lscache is not None and self._items:
            try:
                lscache.save_search(self._keyword, self._items)
            except Exception as e:  # noqa: BLE001
                write_log(f"[歌词搜索] 写缓存失败（不影响本次使用）：{str(e)[:100]}")
        with_time = sum(1 for i in self._items if i.get("has_time"))
        with_word = sum(1 for i in self._items if i.get("has_word"))
        total = len(self._items)
        if total:
            self._set_status(
                f"共 {total} 条，其中 {with_time} 条带时间轴（可当字幕用）"
                + (f"，{with_word} 条含逐字歌词" if with_word else "")
                + "。已按「当前使用 → 有效 → 时长 → 相似度」排序，双击某一行即可替换。")
        self._sync_buttons()

    # ---------------------------------------------------------------- 呈现
    def _row_text(self, it) -> str:
        plat = _PLATFORM_NAMES.get(it.get("platform") or "", it.get("platform") or "?")
        name = it.get("name") or "(无题)"
        artist = it.get("artist") or ""
        dur = fmt_duration(it.get("duration"))
        t1 = f"[{plat}] {name}" + (f" — {artist}" if artist else "")
        parts = []
        if dur:
            parts.append(f"时长 {dur}")
        parts.append(lxbridge._lyric_line_label(it) if lxbridge is not None
                     else (it.get("error") or "…"))
        if it.get("score"):
            parts.append(f"相似 {it['score']}")
        return t1 + "\n" + " · ".join(parts)

    def _sync_buttons(self):
        """刷新底部那个**共用**按钮：文案与可用性都随当前页变。

        · 歌词页：与后端 `lx_bridge.lyric_candidate_usable` 同一套判据（取到词 + 有时间轴
          + 有行），免得出现"列表里看着有效、点替换却被拦"；
        · 封面页：与 `lx_bridge.cover_candidate_usable` 同一套判据（图已取到且不像垃圾图）。
        """
        if self._current_is_cover():
            self.btn_apply.setText("用这张替换")
            try:
                self.btn_apply.setEnabled(self.cover_page.can_apply())
            except Exception:  # noqa: BLE001
                self.btn_apply.setEnabled(False)
            return
        self.btn_apply.setText("用这一版替换")
        it = self._selected()
        usable = bool(it and lxbridge is not None
                      and lxbridge.lyric_candidate_usable(it))
        self.btn_apply.setEnabled(bool(usable and not self._running))

    def _selected(self):
        row = self.list.currentItem()
        if row is None:
            return None
        key = row.data(Qt.UserRole)
        for it in self._items:
            if (it.get("key") or id(it)) == key:
                return it
        return None

    # ---------------------------------------------------------------- 应用
    def _on_apply_clicked(self):
        """底部那个共用按钮：**按当前页分派**（歌词页换词 / 封面页换图）"""
        if self._current_is_cover():
            try:
                self.cover_page.apply_selected()
            except Exception as e:  # noqa: BLE001
                try:
                    self.cover_page.set_status(f"替换出错：{str(e)[:120]}", "err")
                except Exception:  # noqa: BLE001
                    pass
                FramelessMessageBox.warning(self, "替换失败", f"替换出错：{str(e)[:120]}")
            return
        self._apply_lyric()

    def _on_cover_applied(self, data, item=None):
        """封面页选中了一张 → 交给调用方写入。

        两处刻意的取舍：
          · **成功后不关窗**：换封面是可以反复试的（挑一张看看、不满意再挑一张），
            关掉反而要重新开一遍；
          · **成功不弹框**：只把结果写在封面页的状态行上。弹一个必须点掉的模态框，
            在"想连试几张"的用法下很烦。**失败**才弹（那个需要用户注意）。
        """
        if not callable(self._on_apply_cover):
            return
        name = (item or {}).get("name") or ""
        plat = (item or {}).get("platform") or ""
        try:
            ok, msg = self._on_apply_cover(bytes(data), item)
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"替换出错：{str(e)[:120]}"
        if ok:
            write_log(f"[封面搜索] 已替换封面：{name}（{plat}）")
            # `msg` 是"成功了但有区别"的说明（例如"这个格式不支持嵌入，已记住封面"）。
            # 有就一起说清楚 —— 否则用户会以为封面进了文件、换播放器却发现没有。
            _tail = (f"（{msg}）" if msg else "")
            try:
                self.cover_page.set_status(
                    f"已应用「{name}」的封面{_tail}。可以再挑一张，或关掉这个窗口。", "ok")
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                self.cover_page.set_status(f"替换失败：{msg or '未知原因'}", "err")
            except Exception:  # noqa: BLE001
                pass
            FramelessMessageBox.warning(self, "替换失败", msg or "未知原因")

    def _apply_lyric(self):
        it = self._selected()
        if it is None:
            return
        # AUD-137：与按钮可用性用**同一套判据**（有词 + 有时间轴 + 有有效行），
        # 避免“按钮是灰的，双击却把空歌词替换进去”。
        try:
            usable = bool(lxbridge is not None
                          and lxbridge.lyric_candidate_usable(it))
        except Exception:  # noqa: BLE001
            usable = bool(it.get("has_time")
                          and (it.get("lyric") or "").strip()
                          and int(it.get("line_count") or 0) > 0)
        if not usable:
            if not it.get("has_time"):
                _why = ("这一条没有时间轴，替换后字幕仍然不会动"
                        "（歌词需要 [mm:ss.xx] 这类时间标签）。\n换一条带时间轴的试试。")
            else:
                _why = "这一条虽然探到了时间轴，但没有解析出有效歌词行。\n换一条试试。"
            FramelessMessageBox.warning(self, "不能替换", _why)
            return
        if not callable(self._on_apply):
            self.accept()
            return
        try:
            ok, msg = self._on_apply(it.get("lyric") or "", it)
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"替换出错：{str(e)[:120]}"
        if ok:
            # 记下"这首歌当前用的是哪条" → 下次开窗（含重启后）它排第一并默认选中
            if lscache is not None and self._song_key:
                try:
                    lscache.put_current(self._song_key, it.get("key") or "",
                                        it.get("name") or "")
                except Exception as e:  # noqa: BLE001
                    write_log(f"[歌词搜索] 记住当前项失败（不影响本次替换）：{str(e)[:100]}")
            write_log(f"[歌词搜索] 已替换：{it.get('name')}（{it.get('platform')}）")
            # 用户 §2026-09-23：与封面页**统一** —— 应用后**不关窗**（正常软件的应用按钮
            # 就是这个逻辑：换一版看看、不满意再换一版），成功只在状态行给**醒目绿字**。
            _tail = (f"（{msg}）" if msg else "")
            self._set_status(f"已应用「{it.get('name') or ''}」的歌词{_tail}。"
                             "可以再挑一版，或关掉这个窗口。", "ok")
        else:
            self._set_status(f"替换失败：{msg or '未知原因'}", "err")
            FramelessMessageBox.warning(self, "替换失败", msg or "未知原因")

    def closeEvent(self, e):
        self._stop = True           # 通知后台线程别再取词了
        try:
            self.cover_page.stop()  # 封面页的取图线程同样叫停
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(e)
