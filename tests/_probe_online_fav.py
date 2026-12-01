# -*- coding: utf-8 -*-
r"""在线音乐「收藏」回归（§2026-09-23 用户第 4 条）。

用户原话：
> 在线音乐：把在线音乐标题改成选项卡，右侧增加"收藏"选项卡。在线列表增加"收藏"功能
> （此列表保存在线链接，点击播放，主窗口的循环模式对此列表生效。），在搜索到的每个歌曲
> 最右边增加"下载"和"收藏"按钮。搜索到的歌曲点击"收藏"按钮，收藏按钮点亮并加入收藏列表。
> 收藏列表循环或顺序或随机播放时，需能提前缓存下首歌曲链接，重试3次，如失效则跳过。

分段守这些：
  [A] 标题栏变成**选项卡**（搜索 | 收藏），窗口标题仍是「在线音乐」；
      搜索页的控件一个没少（老探针摸的属性都在）。
  [B] 搜索结果每行最右有**收藏 + 下载**两个按钮；点心形 → **点亮**并进收藏列表；
      再点 → 取消（心形复原）；行控件不吞列表行为（点行仍选中、双击仍播放）。
  [C] 收藏页：内容与顺序、点「取消收藏」、点「清空收藏」（确认框走 stub）。
  [D] 播放归属：从收藏页播 → `_fav_session` 为真；从搜索页播 → 为假（仍是"播完即停"）。
  [E] 循环模式推进：list/none/shuffle/once/one 各自算出的下一首。
  [F] 引擎「在线流播完」→ 收藏会话按模式续播；失效曲目**跳过**；手动点播失败不跳。
  [G] 提前解析下一首：重试 **3 次**（第 1 次走缓存、其后强制 refresh）、
      成功后记成"可取址"、失败记成失效并让续播跳过。
  [H] 主题切换 → 行内心形换黑/白变体。
  [I] 持久化：写盘 / 重读一致（跨会话不丢）。
  [K] 收藏条目**存住 cover**（否则从收藏页播放就丢了封面，见 §2026-09-23 用户第 2 条）。
  [L] 收藏会话 → 主窗口播放控件改控收藏列表（用户第 1 条：`fav_transport_*`）。
  [M] 行内**时长**显示在「收藏」按钮左侧（用户："能否搜索时取得时长"）：
      搜索结果与收藏列表都要有；无时长显示 `--:--`；定宽右对齐。
  [N] 滚动条配色走主题表 + **亮/暗两套 `_apply_theme` 都不抛**（用户报的"启动即崩"：
      `UnboundLocalError: dark` —— QSS 里引用了后面才赋值的局部变量）。
  [O] **聚合搜索**（`all`）：下拉里排**最后**、切过去只发一次 `platform='all'` 的搜索、
      `_last_platform` 不被 'all' 污染、混平台结果**每行标出源平台**（定宽短名 chip）、
      行 tooltip 用歌曲自己的平台、状态行是聚合文案、单平台搜索不显示该 chip。
      （桥接侧的合并规则另由 `tests/_probe_search_all.js` 守，node 离线跑。）

**全程离线**：`_SimpleWorker` 被换成录制桩（只记录调用、由探针投递结果），
`AV_LX_AUDIO_CACHE=0` 关掉整首缓存那条支路（它有自己的目录，探针不该动）。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_online_fav.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["AV_LX_AUDIO_CACHE"] = "0"      # 不碰真实的整首缓存目录

from PySide6.QtCore import Qt, QEvent, QObject, QPoint, Signal  # noqa: E402
from PySide6.QtGui import QMouseEvent                     # noqa: E402
from PySide6.QtTest import QTest                        # noqa: E402
from PySide6.QtWidgets import QApplication, QListWidgetItem, QListView, QWidget  # noqa: E402

import config                                            # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_favprobe_")
config.AV_PERSIST_DIR = TMP                              # 收藏/缓存都落临时目录
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")

import online_favorites as fav                           # noqa: E402（与 ui 同一份）
import ui.ui_online_music as om                          # noqa: E402
import theme as _theme                                   # noqa: E402

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  ----  " + msg, flush=True)


app = QApplication([])


def pump(sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


# ---------------------------------------------------------------- 录制桩
_E = om._EMITTER


def _emit(kind, token, result):
    if kind == "prefetch":
        _E.prefetch_done.emit(token, result)
    elif kind == "url":
        _E.url_done.emit(token, result)
    elif kind in ("sources", "reload"):
        _E.sources_done.emit(result)
    elif kind == "search":
        _E.search_done.emit(token, result)
    elif kind == "cache":
        _E.cache_done.emit(token, result)
    elif kind == "charts":
        _E.boards_done.emit(token, result)
    elif kind == "chart":
        _E.chart_done.emit(token, result)


class _StubWorker:
    """替掉 `_SimpleWorker`：不联网、不落盘，只记录调用并（可编程地）投递结果。"""
    calls = []          # [(kind, kw)]
    provider = None     # callable(kind, kw) → (result, do_emit)

    def __init__(self, token, kind, **kw):
        self._token, self._kind, self._kw = token, kind, kw

    def start(self):
        _StubWorker.calls.append((self._kind, dict(self._kw)))
        p = _StubWorker.provider
        if p is None:
            return
        try:
            res, do_emit = p(self._kind, self._kw)
        except Exception as e:  # noqa: BLE001
            print(f"    [桩异常] {self._kind}: {e!r}", flush=True)
            return
        if do_emit:
            _emit(self._kind, self._token, res)


def _default_provider(kind, kw):
    """默认：取址/预取都成功；其余不投递（音源状态查询交给轮询兜底）"""
    if kind == "url":
        return ({"url": f"http://x/{kw.get('id')}.mp3", "viaSource": "srcA",
                 "quality": "320k", "fromCache": False}, True)
    if kind == "prefetch":
        return ({"ok": True, "attempts": 1, "url": "http://x/next.mp3", "reason": ""}, True)
    return (None, False)


om._SimpleWorker = _StubWorker
_StubWorker.provider = _default_provider

# §8.218：起播校验会拿"引擎报的时长"与"元数据时长"比对，差 > max(5s, 5%) 判别的版本并
# 立刻换源。假引擎拿不到元数据，所以在**每次点播前**把这首的时长记进来（`_on_play` 的统一
# 入口，收藏/历史/排行榜/歌单的播放都经过它），由 `_FakeAdapter.play_audio_url` 按 URL 里的
# id 取回 —— 等价于"真实引擎播这首歌时报出它自己的时长"。
# （不改这条的话，旧的固定 218017 与探针里的 200000 差 18s，会被判"别的版本"→ 秒换源 20 次。）
_DUR_BY_ID = {}
_orig_on_play = om.OnlineMusicDialog._on_play


def _on_play_with_dur(self, item, *a, **k):
    try:
        song = item.data(Qt.UserRole) if item is not None else None
        if song:
            _DUR_BY_ID[str(song.get("id") or "")] = int(song.get("duration") or 0)
    except Exception:  # noqa: BLE001
        pass
    return _orig_on_play(self, item, *a, **k)


om.OnlineMusicDialog._on_play = _on_play_with_dur


def calls_of(kind):
    return [kw for k, kw in _StubWorker.calls if k == kind]


def reset_calls():
    _StubWorker.calls.clear()


# ---------------------------------------------------------------- 假主窗
class _FakeAdapter(QObject):
    """扮演 `_EngineAdapter`：提供在线音乐窗需要的那几个名字 + 曲终通路。"""

    def __init__(self):
        super().__init__()
        self.loop_on = None
        self.online_running = False
        self.dur = 0
        self._finished_slots = []

    # 在线相关
    def play_audio_url(self, url, title="", allow_local=False, artist=""):
        self.online_running = True
        # §8.218 起播校验会拿「引擎报的时长」和「元数据时长」比对（差 > max(5s, 5%) 判别的
        # 版本并换源）。真实引擎报的当然是这首歌自己的时长，所以这里按 URL 里的歌曲 id 从
        # 注册表取（见下方 `_DUR_BY_ID`）；取不到才退回旧的固定值（非 0 = 起播校验通过）。
        sid = os.path.splitext(os.path.basename(str(url).split("?")[0]))[0]
        self.dur = int(_DUR_BY_ID.get(sid, 0) or 0) or 218017
        return True

    def online_play_state(self):
        return {"dur": self.dur, "pos": 0, "err": "", "invalid": False,
                "media_status": "BufferedMedia", "playing": True}

    def is_online_playing(self):
        return self.online_running

    def online_url(self):
        return ""

    def online_play_error(self):
        return ""

    def set_online_loop(self, on):
        self.loop_on = bool(on)

    def connect_online_finished(self, slot):
        self._finished_slots.append(slot)

    def refresh_online_volume(self):
        pass

    def fire_online_finished(self):
        """模拟引擎：在线流放到结尾 → 停 + 清在线态 + 发信号"""
        self.online_running = False
        for s in list(self._finished_slots):
            s()

    # 通用播放
    def audio_is_playing(self):
        return self.online_running

    def audio_play(self):
        self.online_running = True

    def audio_pause(self):
        self.online_running = False

    def audio_stop(self):
        self.online_running = False

    def audio_position(self):
        return 0

    def audio_duration(self):
        return self.dur

    def seek_audio(self, ms):
        pass


class _FakeZone:
    zone_id = "A"
    display_name = "分区A"
    audio_loop_mode = "list"
    audio_volume = 80
    audio_mute = False


class _FakeMW(QObject):
    theme_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.zone_a = _FakeZone()
        self.zone_b = None
        self.active_zone = self.zone_a
        self.adapter = _FakeAdapter()
        self.players = {self.zone_a.zone_id: self.adapter}
        self.audio_panel_a = None
        self.audio_panel_b = None
        self.dark_mode = True
        self.audio_vol_sliders = {}
        self.on_add_audio = None

    def _set_audio_volume(self, zid, value):
        self.zone_a.audio_volume = int(value)


def make_dialog():
    dlg = om.OnlineMusicDialog(main_window=_FakeMW(), parent=None)
    dlg.resize(560, 620)
    dlg.show()
    pump(0.15)
    return dlg


def songs(n=3, platform="kw"):
    out = []
    for i in range(n):
        out.append({"platform": platform, "id": f"s{i + 1}", "name": f"曲目{i + 1}",
                    "artist": f"歌手{i + 1}", "album": f"专辑{i + 1}", "duration": 200000 + i,
                    "qualitys": ["320k"], "extra": {"album_id": f"al{i + 1}"}})
    return out


def settle(dlg, n=3):
    """把「起播校验」推进到确定状态（不等 500ms 定时器）"""
    for _ in range(n):
        dlg._fo_tick()
        pump(0.03)


def set_fav(items):
    """重置收藏内容 + 本窗的会话态（每次"新会话"都从这里开始，避免上一段的残留）"""
    fav.clear()
    for s in items:
        fav.add(s, s["platform"])
    dlg._refresh_fav_list()
    dlg._fav_ready.clear()
    dlg._fav_failed.clear()
    dlg._fav_inflight.clear()
    dlg._prefetch_pending.clear()
    dlg._fav_session = False
    dlg._fav_index = -1
    dlg._fav_auto_cur = False
    dlg._fav_skip_left = len(items)
    # §2026-09-23 第 2 轮：会话状态现在也含"列表来自哪一页"，一并复位
    dlg._sess_source = ""
    dlg._sess_keys = []


def enter_fav_session(idx=0):
    """探针里"手工进收藏会话"。

    真实入口是 `_on_play`（它会自己判定来源并记 `_sess_source`），但 F/G 段要精确控制
    下标与"自动续播"标记，所以直接把会话状态摆好 —— §2026-09-23 第 2 轮起会话多了
    "列表来自哪一页"（`_sess_source`），不摆它 `_fav_play_index` 找不到列表。
    """
    dlg._sess_source = "fav"
    dlg._fav_session = True
    dlg._fav_index = int(idx)
    items = fav.all_items()
    dlg._fav_skip_left = max(1, len(items))
    dlg._sess_keys = [fav.key_for(i.get("platform"), i.get("id")) for i in items]


def icon_sig(btn):
    """按钮图标的**像素指纹**（用于判断图标真的换了）。

    为什么不用 `QIcon.cacheKey()`：每次 `setIcon(QIcon(path))` 都是新对象，
    cacheKey 必然不同 —— 那样"换了图标"这条断言等于没测（同一张图也会通过）。
    """
    im = btn.icon().pixmap(20, 20).toImage()
    return bytes(im.constBits())


fav.clear()

# ---------------------------------------------------------------- A 结构
print("=" * 88)
print("[A] 标题栏 = 选项卡（搜索 | 收藏）；搜索页控件一个没少", flush=True)
dlg = make_dialog()

ck(hasattr(dlg, "tab_bar"), "A1. 标题栏有选项卡条 `tab_bar`")
ck(not hasattr(dlg, "lbl_title"), "A2. 老的那个静态标题标签已撤掉（标题变成了选项卡）")
ck(dlg.tab_bar.count() == 5, f"A3. 五个选项卡（{dlg.tab_bar.count()} 个）")
_t = [dlg.tab_bar.tabText(i) for i in range(dlg.tab_bar.count())]
ck(_t == ["在线音乐", "我的列表", "歌单", "排行榜", "歌手"],
   f"A4. 页签是「在线音乐」「我的列表」「歌单」「排行榜」「歌手」（{_t}）"
   f"—— §2026-11-07 第五轮：收藏与历史合并成「我的列表」并放到「歌单」左侧")
ck(dlg.tab_bar.currentIndex() == 0, "A5. 默认停在「搜索」页（老习惯不变）")
ck(dlg.windowTitle() == "在线音乐", f"A6. 窗口标题仍是「在线音乐」（{dlg.windowTitle()!r}）")
ck(dlg.tab_bar.parent() is dlg.title_bar, "A7. 选项卡条装在标题栏里（不是另起一行）")
ck(dlg.tab_bar.x() < dlg.btn_min.x(), "A8. 选项卡在左、窗口按钮在右")

for attr in ("combo_platform", "edit_kw", "btn_search", "btn_back", "list",
             "btn_first_page", "btn_prev_page", "btn_next_page",
             "lbl_target", "lbl_status", "lbl_src"):
    ck(hasattr(dlg, attr), f"A9-{attr}. `dlg.{attr}` 仍在（老探针不会崩）")
# §2026-11-09（用户）：「伴奏」勾选项已删除
ck(not hasattr(dlg, "cb_inst"), "A9-inst. 「伴奏」勾选项已删除")
# §2026-09-23 第 6 轮（用户第 3 条）：右下角那个「下载」按钮已删除
ck(not hasattr(dlg, "btn_download"),
   "A9-dl. 右下角的「下载」按钮已删除（用户第 6 轮第 3 条）")
ck(dlg.list.parent() is dlg._search_page, "A10. 结果列表住进了「搜索」页里")
ck(dlg.fav_list.parent() is dlg._fav_page, "A11. 收藏列表住进了「我的列表」的收藏子页里")

# §2026-11-07 第五轮：页序为 在线音乐 → 我的列表 → 歌单 → 排行榜 → 歌手。
# 测试**一律按页键取下标**（`_page_index`），免得下次插页又要满文件改数字。
_FI = dlg._page_index("mylist")
dlg.tab_bar.setCurrentIndex(_FI)
pump(0.05)
ck(dlg.stack.currentIndex() == _FI, "A12. 点「我的列表」页签 → 内容区切到我的列表")
ck(dlg.stack.currentWidget() is dlg._mylist_page, "A13. 切过去的确实是「我的列表」页")
ck(dlg._mylist_stack.currentWidget() is dlg._fav_page,
   "A13b. 默认子页是「我的收藏」（左栏第 1 项）")
dlg.tab_bar.setCurrentIndex(dlg._page_index("search"))
pump(0.05)
ck(dlg.stack.currentIndex() == dlg._page_index("search"), "A14. 切回「搜索」页也正常")

# ---------------------------------------------------------------- B 行内按钮
print("\n[B] 搜索结果每行最右：收藏 + 添加到本地列表 + 下载", flush=True)
dlg._search_token = 100
dlg._on_search_done(100, songs(3))
pump(0.15)

ck(dlg.list.count() == 3, f"B1. 三行结果都在（{dlg.list.count()}）")
_row0 = dlg.list.item(0)
_b_fav = _row0.data(om._ROLE_FAV_BTN)
_b_add = _row0.data(om._ROLE_ADD_BTN)
_b_dl = _row0.data(om._ROLE_DL_BTN)
ck(_b_fav is None and _b_add is None and _b_dl is not None,
   "B2. 行内只留下载按钮（收藏 / 添加到本地列表已按用户第 4 条删除）")
_w0 = dlg.list.itemWidget(_row0)
ck(_w0 is not None, "B3. 行控件装上了（setItemWidget）")
if _w0 is not None:
    _vp = dlg.list.viewport().width()
    ck(_w0.width() >= _vp - 4,
       f"B4. 行控件铺满整行（控件 {_w0.width()} / 视口 {_vp}）—— 否则按钮会被挤在左边")
    ck(_w0.height() >= om._ROW_H,
       f"B5. 行控件高度没被压扁（{_w0.height()} ≥ {om._ROW_H}）"
       "—— `::item` 的通用内边距会把它压到 18px、把 22px 按钮裁掉上下边")
    # §8.308：下载按钮现在装在"定宽 64 的行尾列"里并右对齐 —— 视觉位置不变，
    # 但 `x()` 是相对那个盒子算的，必须换算到行控件坐标再比。
    _b_right = _b_dl.mapTo(_w0, QPoint(_b_dl.width(), 0)).x()
    ck(_b_right >= _w0.width() - 6,
       f"B7. 下载贴右边缘（右边界 {_b_right} / 行宽 {_w0.width()}）")
ck(_b_dl.iconSize().width() == 15, f"B8. 行内图标 15px（{_b_dl.iconSize().width()}）")
ck(not _b_dl.icon().isNull(), "B9. 下载图标**建行时就有**（不是等切主题才补）")
ck(not _b_dl.icon().pixmap(20, 20).isNull() and
   _b_dl.icon().pixmap(20, 20).toImage().pixelColor(2, 2).alpha() >= 0,
   "B10. 下载图标能渲染出像素（用户第 2 条：以前这里是空的）")
for _p in ("heart_on_white.png", "heart_off_white.png", "list_plus_white.png",
           "list_plus_black.png", "download_white.png", "download_black.png"):
    ck(os.path.isfile(os.path.join(ROOT, "assets", "Icons", _p)),
       f"B11-{_p}. 图标资源在位")

_k1 = fav.key_for("kw", "s1")
ck(_k1 not in dlg._fav_keys, "B10. 初始状态：s1 未收藏")
dlg._toggle_favorite_item(_row0)
pump(0.1)
ck(_k1 in fav.keys(), "B11. 收藏（右键 / 菜单那条路）→ 真的进了收藏（落盘模块里有它）")
ck(_k1 in dlg._fav_keys, "B12. 本窗的收藏集合也跟着更新")
ck("已收藏" in dlg.lbl_status.text(), f"B13. 状态行如实反馈（{dlg.lbl_status.text()}）")
dlg._toggle_favorite_item(_row0)
pump(0.1)
ck(_k1 not in fav.keys(), "B16. 再收藏一次 → 取消收藏")
ck("已取消收藏" in dlg.lbl_status.text(), f"B18. 状态行提示取消（{dlg.lbl_status.text()}）")

_asked = []
dlg._ask_download_target = lambda s: (_asked.append(s) or None)
QTest.mouseClick(_b_dl, Qt.LeftButton)
pump(0.1)
ck(len(_asked) == 1 and _asked[0].get("id") == "s1",
   "B19. 点行内下载按钮 → 用**这一行**的歌打开了下载对话框（与当前选中项无关）")
ck("已取消下载" in dlg.lbl_status.text(), f"B20. 取消后有提示（{dlg.lbl_status.text()}）")

dlg.list.setCurrentRow(-1)
_rect = dlg.list.visualItemRect(dlg.list.item(1))
QTest.mouseClick(dlg.list.viewport(), Qt.LeftButton, pos=_rect.center())
pump(0.08)
ck(dlg.list.currentRow() == 1, f"B21. 点行空白仍会选中该行（currentRow={dlg.list.currentRow()}）")
reset_calls()
QTest.mouseDClick(dlg.list.viewport(), Qt.LeftButton, pos=_rect.center())
pump(0.15)
ck(len(calls_of("url")) == 1,
   f"B22. 双击行仍会触发播放（发起取址 {len(calls_of('url'))} 次）")
ck(dlg._busy_play is False, "B23. 取址回调回来后忙标志已释放（不会卡住后续点播）")

# 收尾：B22 那次点播还挂着"起播校验"的定时器，几百毫秒后它会往状态行写一次
# "播放中：…" —— 不关掉它，下面 [C] 段的状态行断言就会被这个迟到的写入盖掉
# （实测偶发：C7 拿到的是"播放中：曲目2"而不是"已取消收藏"）。这里显式停掉。
dlg._on_stop()
pump(0.25)

# ---------------------------------------------------------------- C 收藏页
print("\n[C] 收藏页：内容/顺序 + 取消收藏 + 清空", flush=True)
dlg.tab_bar.setCurrentIndex(dlg._page_index("mylist"))   # 切到我的列表：下面的 isVisible() 才有意义
pump(0.08)
dlg._mylist_show_current("fav")                          # 左栏第 1 项 = 我的收藏
pump(0.08)
_f3 = songs(3, platform="wy")
_f3[0]["id"], _f3[1]["id"], _f3[2]["id"] = "f1", "f2", "f3"
set_fav(_f3)
pump(0.08)
ck(dlg.fav_list.count() == 3, f"C1. 收藏页列出 3 首（{dlg.fav_list.count()}）")
_fw = dlg.fav_list.itemWidget(dlg.fav_list.item(0))
ck(_fw is not None, "C2. 收藏页的行也是**自定义控件**（与搜索结果同一套）")
if _fw is not None:
    _txts = [c.text() for c in _fw.findChildren(om._ElideLabel)]
    ck(bool(_txts) and "曲目1" in _txts[0],
       f"C2b. 行内文字是「曲名 - 歌手」（{_txts[:1]}）")
ck(dlg.fav_list.item(0).data(om._ROLE_FAV_KEY) == "wy:f1",
   f"C3. 行里存了自己的收藏键（{dlg.fav_list.item(0).data(om._ROLE_FAV_KEY)}）")
_d0 = dlg.fav_list.item(0).data(Qt.UserRole)
ck(isinstance(_d0, dict) and _d0.get("platform") == "wy",
   "C4. 行里存的是「歌曲字典」（与搜索结果同一套结构，播放链路可复用）")
# 用户第 3 条："收藏列表也应有同样的图标项"
_c_fav = dlg.fav_list.item(0).data(om._ROLE_FAV_BTN)
_c_add = dlg.fav_list.item(0).data(om._ROLE_ADD_BTN)
_c_dl = dlg.fav_list.item(0).data(om._ROLE_DL_BTN)
ck(_c_fav is None and _c_add is None and _c_dl is not None,
   "C4b. 收藏页的行同样只留下载按钮（收藏 / 添加到本地列表已删除）")
ck(_c_dl is not None and not _c_dl.icon().isNull(),
   "C4c. 下载图标有图")
ck("下载" in _c_dl.toolTip(), f"C4d. 下载按钮提示正常（{_c_dl.toolTip()}）")
ck(not dlg.lbl_fav_empty.isVisible(), "C5. 有收藏时空提示不显示")

dlg.fav_list.setCurrentRow(1)
dlg._on_fav_remove_btn()
pump(0.08)
ck(dlg.fav_list.count() == 2 and "wy:f2" not in fav.keys(),
   f"C6. 「取消收藏」移掉了第 2 首（剩 {dlg.fav_list.count()}）")
ck("已取消收藏" in dlg.lbl_status.text(), f"C7. 状态行提示（{dlg.lbl_status.text()}）")

# §2026-11-09：收藏页行内的心形按钮已删除，改走右键菜单 / `_toggle_favorite_item`。
# 这里仍守"取消收藏后列表要延后重建、不能把正在发信号的控件删掉"那条路。
set_fav(_f3)
pump(0.08)
_heart_item = dlg.fav_list.item(1)
ck(_heart_item is not None, "C7b. 收藏页第 2 行存在")
if _heart_item is not None:
    dlg._toggle_favorite_item(_heart_item)
pump(0.15)
ck("wy:f2" not in fav.keys() and dlg.fav_list.count() == 2,
   f"C7c. 取消收藏第 2 首 → 列表重建且没有崩（剩 {dlg.fav_list.count()}）")
ck("已取消收藏" in dlg.lbl_status.text(), f"C7d. 状态行提示（{dlg.lbl_status.text()}）")

_orig_q = om.FramelessMessageBox.yes_no
om.FramelessMessageBox.yes_no = staticmethod(lambda *a, **k: True)
dlg._on_fav_clear_btn()
pump(0.08)
ck(fav.count() == 0 and dlg.fav_list.count() == 0, "C8. 「清空收藏」把列表清空了")
ck(dlg.lbl_fav_empty.isVisible(), "C9. 清空后空提示出现")

om.FramelessMessageBox.yes_no = staticmethod(lambda *a, **k: False)
set_fav(_f3)
dlg._on_fav_clear_btn()
pump(0.05)
om.FramelessMessageBox.yes_no = _orig_q
ck(fav.count() == 3, f"C10. 确认框选「否」→ 收藏原样不动（{fav.count()}）")
with open(os.path.join(ROOT, "ui", "ui_online_music.py"), encoding="utf-8") as f:
    _src = f.read()
ck("FramelessMessageBox.yes_no" in _src and "QMessageBox." not in _src,
   "C11. 确认框走本项目的无边框消息框（中文按钮），源码里不再用 QMessageBox")

# ---------------------------------------------------------------- D 播放归属
print("\n[D] 播放归属：收藏页 → 跟随主窗循环；搜索页 → 播完即停", flush=True)
set_fav(songs(3))
reset_calls()
dlg.fav_list.setCurrentRow(0)
dlg._on_fav_play_btn()
settle(dlg)
ck(dlg._fav_session is True, "D1. 从收藏页播放 → 进入「收藏会话」")
ck(dlg._fav_index == 0, f"D2. 记下播的是第 0 首（{dlg._fav_index}）")
ck(dlg._current_song.get("id") == "s1", "D3. 取的地址是收藏列表第 1 首")
ck(dlg._list_of(dlg.fav_list.item(0)) is dlg.fav_list,
   "D4. 收藏行的归属列表 = 收藏列表（`_list_of` 口径）")
ck(dlg.mw.adapter.loop_on is False,
   "D5. list 模式下不下发「引擎自己重播」（重播/切歌由本窗按模式决定）")
dlg.mw.zone_a.audio_loop_mode = "one"
dlg._apply_loop_to_players()
ck(dlg.mw.adapter.loop_on is True, "D6. 单曲循环模式下才让引擎自己重播")
dlg.mw.zone_a.audio_loop_mode = "list"

reset_calls()
dlg.tab_bar.setCurrentIndex(0)
dlg.list.setCurrentRow(0)
dlg._on_play(dlg.list.item(0))
settle(dlg)
ck(dlg._fav_session is True, "D7. 从搜索结果播放 → 进入当前列表会话（按循环模式续播）")
ck(dlg.mw.adapter.loop_on is False, "D8. 搜索结果点播不下发重播")
dlg._on_stop()
ck(dlg._fav_session is False and dlg._fav_auto_cur is False,
   "D9. 按停止 → 收藏会话一并结束（否则停了之后曲终还会自己续播）")

# ---------------------------------------------------------------- E 循环模式推进
print("\n[E] 收藏列表续播：主窗口循环模式各算各的", flush=True)
set_fav(songs(3))
ck(dlg._loop_mode() == "list", f"E1. 主窗口循环模式读得到（{dlg._loop_mode()}）")

dlg.mw.zone_a.audio_loop_mode = "list"
ck(dlg._fav_next_index(0, 3) == 1, "E2. 列表循环：0 → 1")
ck(dlg._fav_next_index(2, 3) == 0, "E3. 列表循环：末尾 → 回到第一首")
dlg.mw.zone_a.audio_loop_mode = "none"
ck(dlg._fav_next_index(0, 3) == 1, "E4. 顺序播放：0 → 1")
ck(dlg._fav_next_index(2, 3) is None, "E5. 顺序播放：到末尾 → 停（不回头）")
dlg.mw.zone_a.audio_loop_mode = "once"
ck(dlg._fav_next_index(0, 3) is None, "E6. 单曲播放：播完就停")
dlg.mw.zone_a.audio_loop_mode = "one"
ck(dlg._fav_next_index(0, 3) is None, "E7. 单曲循环：不由本窗推进（引擎自己重播）")
dlg.mw.zone_a.audio_loop_mode = "shuffle"
_r = {dlg._fav_next_index(0, 3) for _ in range(60)}
ck(_r == {1, 2}, f"E8. 随机播放：只在另外两首里取（取到过 {sorted(_r)}）")
ck(dlg._fav_next_index(0, 1) == 0, "E9. 只有一首时随机 → 永远是它自己（不会死循环）")
dlg.mw.zone_a.audio_loop_mode = "list"

# ---------------------------------------------------------------- F 曲终续播
print("\n[F] 引擎报「在线流播完」→ 按模式续播；失效的跳过", flush=True)
set_fav(songs(3))
reset_calls()
dlg.mw.adapter.fire_online_finished()      # 还没进收藏会话 → 应当毫无反应
pump(0.05)
ck(len(calls_of("url")) == 0, "F1. 不在收藏会话里时，曲终什么都不做（不误触发）")

reset_calls()
enter_fav_session(0)
dlg._fav_play_index(0)
settle(dlg)
ck(len(calls_of("url")) == 1, f"F2. 第 1 首起播（取址 {len(calls_of('url'))} 次）")
ck(dlg._fav_auto_cur is True, "F3. 自动续播点起来的这首标成了「自动」")
reset_calls()
dlg.mw.adapter.fire_online_finished()
settle(dlg)
ck(len(calls_of("url")) == 1, "F4. 曲终 → 自动接着取下一首的地址")
ck(dlg._fav_index == 1, f"F5. 推进到第 2 首（{dlg._fav_index}）")
ck(dlg.fav_list.currentRow() == 1, "F6. 收藏页的当前行也跟着走到第 2 首")

dlg._fav_failed = {"kw:s3"}                # 第 3 首失效
dlg._fav_skip_left = 3
reset_calls()
dlg.mw.adapter.fire_online_finished()      # 第 2 首播完
settle(dlg)
ck(dlg._fav_index == 0, f"F7. 跳过失效的第 3 首 → 回到第 1 首（列表循环，{dlg._fav_index}）")
ck(len(calls_of("url")) == 1, "F8. 跳过一次后照样发起取址")

dlg._fav_failed = {"kw:s1", "kw:s2", "kw:s3"}
enter_fav_session(0)
dlg._fav_skip_left = 3
reset_calls()
dlg._fav_advance()
pump(0.1)
ck(dlg._fav_session is False, "F9. 全部失效 → 停止续播（不会 A→B→A 无限转）")
ck("没有还能播放" in dlg.lbl_status.text(), f"F10. 状态行说明原因（{dlg.lbl_status.text()}）")
dlg._fav_failed = set()

# 自动续播的这首"彻底播不了" → 自己记失效并跳下一首
set_fav(songs(3))
reset_calls()
enter_fav_session(0)
dlg._fav_play_index(0)
settle(dlg)
dlg._fav_skip_left = 3
reset_calls()
dlg._fav_give_up_cur()
settle(dlg)
ck("kw:s1" in dlg._fav_failed, "F11. 自动续播的这首彻底失败 → 自己记成失效")
ck(dlg._fav_index == 1, f"F12. 并接着去放下一首（{dlg._fav_index}）")

# 手动点的那一首失败 → 不跳（避免「点了 A 响起 B」）
set_fav(songs(3))
dlg._on_fav_play(dlg.fav_list.item(0))
settle(dlg)
ck(dlg._fav_auto_cur is False, "F13. 手动点播标成「非自动续播」")
_before = dlg._fav_index
reset_calls()
dlg._fav_give_up_cur()
settle(dlg)
ck(dlg._fav_index == _before and len(calls_of("url")) == 0,
   "F14. 手动点的那首失败 → 不自动跳下一首")

# ---------------------------------------------------------------- G 提前解析
print("\n[G] 提前解析下一首：重试 3 次 / 记可取址 / 失败记失效", flush=True)
ck(om._FAV_PREFETCH_TRIES == 3, f"G1. 重试次数就是用户要求的 3（{om._FAV_PREFETCH_TRIES}）")

_orig_resolve = om.lxbridge.resolve_url


class _FakeBridge:
    def __init__(self, ok_at):
        self.ok_at = ok_at
        self.calls = []

    def resolve_url(self, **kw):
        self.calls.append(dict(kw))
        if len(self.calls) < self.ok_at:
            raise RuntimeError("音源全挂")
        return {"url": "http://x/ok.mp3"}


_fb = _FakeBridge(ok_at=2)
om.lxbridge.resolve_url = _fb.resolve_url
_res = om._prefetch_url("kw", {"id": "p1", "name": "预取", "qualitys": ["320k"]})
ck(_res.get("ok") and _res.get("attempts") == 2,
   f"G2. 头一次失败、第二次成功 → attempts=2（{_res}）")
ck(_fb.calls[0].get("refresh") in (False, None) and _fb.calls[1].get("refresh") is True,
   "G3. 第 1 次走缓存；其后强制 refresh 重新解析（不然重试等于白试）")
_fb2 = _FakeBridge(ok_at=99)
om.lxbridge.resolve_url = _fb2.resolve_url
_res2 = om._prefetch_url("kw", {"id": "p2", "name": "必挂"})
ck(_res2.get("ok") is False and _res2.get("attempts") == 3,
   f"G4. 一直失败 → 正好试满 3 次就收手（{_res2}）")
om.lxbridge.resolve_url = _orig_resolve

set_fav(songs(2))
reset_calls()
enter_fav_session(0)
dlg._fav_play_index(0)
settle(dlg)
_ps = calls_of("prefetch")
ck(len(_ps) == 1, f"G5. 第 1 首起播校验通过 → 自动提前解析下一首（{len(_ps)} 次）")
ck(_ps and _ps[0].get("song", {}).get("id") == "s2",
   f"G6. 解析的正是**下一首**（{_ps[0].get('song', {}).get('id') if _ps else None}）")
ck("kw:s2" in dlg._fav_ready, "G7. 解析成功 → 记进「已知可取址」，不重复解析")
reset_calls()
dlg._fav_on_play_ok()
pump(0.05)
ck(len(calls_of("prefetch")) == 0, "G8. 已经解析过的下一首不再重复发起")

dlg._fav_ready.clear()
dlg._fav_inflight.clear()
dlg._prefetch_pending.clear()
dlg._prefetch_token += 1
dlg._prefetch_pending[dlg._prefetch_token] = "kw:s2"
_E.prefetch_done.emit(dlg._prefetch_token,
                      {"ok": False, "attempts": 3, "url": "", "reason": "音源全挂"})
pump(0.05)
ck("kw:s2" in dlg._fav_failed, "G9. 提前解析失败 → 记成失效（续播时会跳过它）")

# ---------------------------------------------------------------- H 主题切换
print("\n[H] 切换主题：行内下载图标跟着换黑白变体", flush=True)
_row2 = dlg.list.item(2)           # kw:s3
ck(_row2 is not None, "H0. 拿一行做主题基线")
dlg.mw.dark_mode = True
om.OnlineMusicDialog._apply_theme(dlg)
pump(0.05)
_dark_dl = icon_sig(_row2.data(om._ROLE_DL_BTN))
ck(bool(_dark_dl), "H1. 下载按钮有图标（基线）")
dlg.mw.dark_mode = False
om.OnlineMusicDialog._apply_theme(dlg)
pump(0.05)
ck(icon_sig(_row2.data(om._ROLE_DL_BTN)) != _dark_dl,
   "H2. 白天模式下下载图标换了变体（不换的话白图标贴浅底几乎看不见）")
dlg.mw.dark_mode = True
om.OnlineMusicDialog._apply_theme(dlg)
pump(0.05)
ck(icon_sig(_row2.data(om._ROLE_DL_BTN)) == _dark_dl, "H3. 切回夜晚模式 → 回到原变体")
ck(dlg.tab_bar.count() == 5, "H5. 切主题后选项卡条仍在（重建样式不影响结构）")

# §8.288（用户）：铺背景图时列表底色 = 主底色（透明），不再压一层面板色
_wp_prev = _theme.wallpaper_on()
_theme.set_runtime_wallpaper(True)
om.OnlineMusicDialog._apply_theme(dlg)
_qss_wp = dlg.styleSheet()
ck("QListWidget { background:transparent;" in _qss_wp,
   "H6. 铺图时列表容器透明（和周围主底色一致）")
ck("QListWidget#mylistNav { background:transparent;"
   in (dlg.mylist_nav.styleSheet() or ""),
   "H7. 「我的列表」左栏同样透明")
_theme.set_runtime_wallpaper(False)
om.OnlineMusicDialog._apply_theme(dlg)
_qss_solid = dlg.styleSheet()
ck("QListWidget { background:transparent;" not in _qss_solid,
   "H8. 关闭背景图 → 列表回到实色面板")
_theme.set_runtime_wallpaper(_wp_prev)
om.OnlineMusicDialog._apply_theme(dlg)

# ---------------------------------------------------------------- I 持久化
print("\n[I] 持久化：跨会话不丢", flush=True)
set_fav(songs(2, platform="kg"))
_path = os.path.join(TMP, "online_favorites.json")
ck(os.path.isfile(_path), "I1. 落盘到 AV_PERSIST_DIR/online_favorites.json")
fav._state = None                      # 模拟重启：丢掉内存态，从盘上重读
ck(fav.count() == 2, f"I2. 重读后仍是 2 首（{fav.count()}）")
ck([i["id"] for i in fav.all_items()] == ["s1", "s2"],
   "I3. 顺序 = 收藏先后（这也是「顺序播放」的顺序）")
ck(fav.keys() == {"kg:s1", "kg:s2"}, f"I4. 键是「平台:id」（{sorted(fav.keys())}）")
_s1 = fav.all_items()[0]
ck(_s1.get("name") == "曲目1" and _s1.get("duration") and _s1.get("quality") == "320k",
   "I5. 条目里留着展示与再次解析所需的信息（曲名/时长/音质）")
ck(om._fav is fav, "I6. UI 用的就是这一份模块（双路导入不会各存一份）")
ck(_path == fav._index_path(), "I7. 路径每次现算（测试改 AV_PERSIST_DIR 就跟着走）")

# ---------------------------------------------------------------- J 真实引擎的新信号
print("\n[J] 真实引擎：`online_finished` 只在**在线流**播完时发", flush=True)
try:
    from PySide6.QtMultimedia import QMediaPlayer     # noqa: E402
    from core.audio_engine import AudioEngine         # noqa: E402
    from core.playlist import Playlist                # noqa: E402
    _pl = Playlist()
    _eng = AudioEngine(_pl)
    _got = []
    _eng.online_finished.connect(lambda: _got.append("online"))
    _eng.track_finished.connect(lambda: _got.append("track"))

    # ① 在线流播到结尾
    _eng._online_playing = True
    _eng._src_ready = True
    _eng._on_status(QMediaPlayer.EndOfMedia)
    pump(0.05)
    ck(_got == ["online", "track"],
       f"J1. 在线流播完 → 发 online_finished（老 track_finished 也照旧发）：{_got}")
    ck(_eng.is_online_playing() is False,
       "J2. 信号发出时在线态**已经清了**（槽里去查才能看到「停了」）")

    # ② 本地曲播到结尾（单曲播放 → 停）
    _pl.audio_loop_mode = "once"
    _got.clear()
    _eng._src_ready = True
    _eng._on_status(QMediaPlayer.EndOfMedia)
    pump(0.05)
    ck("online" not in _got and "track" in _got,
       f"J3. 本地曲播完**不发** online_finished（这正是必须另开一条信号的原因）：{_got}")

    # ③ 本地单曲循环：引擎自己重播（只发 track_finished，与"在线"无关）
    _pl.audio_loop_mode = "one"
    _got.clear()
    _eng._src_ready = True
    _eng._on_status(QMediaPlayer.EndOfMedia)
    pump(0.05)
    ck("online" not in _got,
       f"J4. 本地单曲循环也**不发** online_finished（它只说明「该重播了」）：{_got}")

    # ④ 在线 + 单曲循环：引擎自己重播并**提前 return** —— 连 track_finished 都不发，
    #    所以本窗根本不会被唤起（这正是 one 模式下"本窗不插手"的实现方式）
    _eng.set_online_loop(True)
    _eng._online_playing = True
    _got.clear()
    _eng._src_ready = True
    _eng._on_status(QMediaPlayer.EndOfMedia)
    pump(0.05)
    ck(_got == [],
       f"J5. 在线+单曲循环：引擎自己重播、两条都不发 → 本窗不该插手：{_got}")
    _eng.set_online_loop(False)
    _pl.audio_loop_mode = "list"

    # ⑤ 适配层把这条通路转发出来（界面层不去摸 `_e` 私有成员）
    _ad = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    ck("def connect_online_finished" in _ad,
       "J6. `_EngineAdapter` 提供了 `connect_online_finished`（界面层不直接摸引擎私有成员）")
    ck(om._fav is fav and hasattr(_eng, "online_finished"),
       "J7. `online_finished` 是引擎上的真信号（不是界面层自己编的）")
except Exception as e:  # noqa: BLE001
    skip(f"J. 真实引擎段无法运行（{e!r}）")

# ---------------------------------------------------------------- K 收藏保留封面
print("\n[K] 收藏条目要**存住封面**（否则从收藏页播放就丢了封面）", flush=True)
_K_COVER = "https://img.example.com/kg/cover480.jpg"
_ksong = dict(songs(1, platform="kg")[0])
_ksong["cover"] = _K_COVER
set_fav([_ksong])
_it = fav.all_items()[0]
ck(_it.get("cover") == _K_COVER,
   f"K1. 收藏条目里存下了搜索结果自带的 cover（{_it.get('cover')!r}）")
ck(fav.to_song(_it).get("cover") == _K_COVER,
   "K2. `to_song` 把 cover 原样带回（收藏页播放与搜索页一致）")
ck((dlg.fav_list.item(0).data(Qt.UserRole) or {}).get("cover") == _K_COVER,
   "K3. 收藏列表行里存的歌曲字典也带 cover")

dlg.fav_list.setCurrentRow(0)
reset_calls()
dlg._on_fav_play_btn()
settle(dlg)
ck((dlg._current_song or {}).get("cover") == _K_COVER,
   "K4. 收藏页播放后 `_current_song` 带 cover（信息区据此显示封面）")
ck(str((dlg.current_cover_context() or {}).get("cover") or "") == _K_COVER,
   "K5. `current_cover_context()` 把 cover 交给信息区")

_kg = dict(songs(1, platform="kg")[0])
_kg.pop("cover", None)
set_fav([_kg])
ck(fav.all_items()[0].get("cover") == "",
   "K6. 搜索没给 cover 时存空串（不崩，也不会串上一首的封面）")

# ---------------------------------------------------------------- L 播放控件路由
print("\n[L] 收藏会话 → 主窗口播放控件改控收藏列表", flush=True)
set_fav(songs(3))
dlg.fav_list.setCurrentRow(0)
dlg._on_fav_play_btn()
settle(dlg)
ck(dlg.fav_transport_active() is True,
   "L1. 从收藏页播放后 → `fav_transport_active()` 为真（控件该交给本窗）")
ck(dlg._transport_player() is dlg.mw.adapter,
   "L2. `_transport_player()` 取到的正是当前分区的播放器适配器")
try:
    _adp = open(os.path.join(ROOT, "ui", "ui_player_window.py"), encoding="utf-8").read()
    ck("def set_online_transport" in _adp and "def _transport" in _adp,
       "L2b. 主窗口提供了 `set_online_transport` / `_transport`（控件不再硬接线到 engine）")
except Exception as e:  # noqa: BLE001
    skip(f"L2b. 读主窗口源码失败（{e!r}）")

dlg.mw.adapter.online_running = True
dlg.fav_transport_play_pause()
ck(dlg.mw.adapter.online_running is False, "L3. 正在播 → 控件「播放/暂停」执行的是暂停")
dlg.fav_transport_play_pause()
ck(dlg.mw.adapter.online_running is True, "L4. 再按一次 → 继续播放（不是重头播）")

dlg.mw.zone_a.audio_loop_mode = "list"
dlg._fav_index = 0
reset_calls()
dlg.fav_transport_step(1)
settle(dlg)
ck(dlg._fav_index == 1, f"L5. 控件「下一首」→ 收藏列表往后走一首（{dlg._fav_index}）")
ck(len(calls_of("url")) == 1, "L5b. 切歌真的发起了取址（不是只改下标）")
dlg.fav_transport_step(-1)
settle(dlg)
ck(dlg._fav_index == 0, f"L6. 控件「上一首」→ 往回走（{dlg._fav_index}）")

dlg.mw.zone_a.audio_loop_mode = "once"
dlg._fav_index = 1
reset_calls()
dlg.fav_transport_step(1)
pump(0.08)
ck(dlg._fav_index == 1 and len(calls_of("url")) == 0,
   "L6b. 单曲播放模式下控件不切歌（与曲终续播同一口径）")
dlg.mw.zone_a.audio_loop_mode = "list"

dlg.mw.adapter.online_running = True
dlg.fav_transport_stop()
ck(dlg.mw.adapter.online_running is False, "L7. 控件「停止」→ 停播")
ck(dlg._fav_session is False and dlg.fav_transport_active() is False,
   "L8. 停止同时**结束收藏会话**（控件交还本地列表；曲终不再续播）")

set_fav(songs(2))
ck(dlg.fav_transport_active() is False,
   "L9. 非收藏会话 → `fav_transport_active()` 为假（控件仍归本地列表）")

# ---------------------------------------------------------------- M 行内时长
print("\n[M] 行内时长（显示在「收藏」按钮左侧，§2026-09-23 用户）", flush=True)
from PySide6.QtWidgets import QLabel as _QLabel                  # noqa: E402


def _dur_label(item):
    """取该行里的时长标签（`objectName == rowDur`）；没有返回 None"""
    w = dlg.list.itemWidget(item)
    if w is None:
        return None
    for c in w.findChildren(_QLabel):
        if c.objectName() == "rowDur":
            return c
    return None


dlg._search_token = 200
_m_songs = songs(3)                                  # duration = 200000/200001/200002 ms
_m_songs[1]["duration"] = 0                          # 第 2 首：音源没给时长
_m_songs[2]["duration"] = 3671000                    # 第 3 首：>1 小时，看会不会溢出
dlg._on_search_done(200, _m_songs)
pump(0.15)

_l0 = _dur_label(dlg.list.item(0))
ck(_l0 is not None, "M1. 搜索结果行里有时长标签（`rowDur`）")
ck(_l0 is not None and _l0.text() == "03:20",
   f"M2. 200000ms → 「03:20」（{_l0.text() if _l0 else None}）")
if _l0 is not None:
    _b = dlg.list.item(0).data(om._ROLE_DL_BTN)
    _row0w = dlg.list.itemWidget(dlg.list.item(0))
    # §8.308：时长与按钮现在分属不同父控件，统一换算到行控件坐标再比
    _l_right = _l0.mapTo(_row0w, QPoint(_l0.width(), 0)).x()
    _b_left = _b.mapTo(_row0w, QPoint(0, 0)).x() if _b is not None else -1
    ck(_b is not None and _l_right <= _b_left,
       f"M3. 时长在下载按钮**左侧**（{_l_right} ≤ {_b_left}）")
    ck(_l0.x() > 0 and _l0.width() > 0, f"M4. 真的排在行内（x={_l0.x()} w={_l0.width()}）")

_l1 = _dur_label(dlg.list.item(1))
ck(_l1 is not None and _l1.text() == "--:--",
   f"M5. 音源没给时长 → 「--:--」（{_l1.text() if _l1 else None}）")
ck(_l0 is not None and _l1 is not None and _l0.width() == _l1.width(),
   "M6. 定宽：有没有时长都是同一列宽（数字列不参差不齐/不抖动）")
_l2 = _dur_label(dlg.list.item(2))
ck(_l2 is not None and _l2.text() == "61:11",
   f"M7. 超长时长也不截断（3671000ms → {_l2.text() if _l2 else None}）")

# 收藏列表用的是**同一个行控件**，所以时长同样在（用户要求两个列表都要）
_f_m = songs(2, platform="wy")
set_fav(_f_m)
pump(0.1)
_fw = dlg.fav_list.itemWidget(dlg.fav_list.item(0))
_f_lbs = [c.text() for c in _fw.findChildren(_QLabel) if c.objectName() == "rowDur"] if _fw else []
ck(_f_lbs == ["03:20"], f"M8. 收藏列表行里也有时长（{_f_lbs}）")
_f_b = dlg.fav_list.item(0).data(om._ROLE_DL_BTN)
_f_l0 = next((c for c in _fw.findChildren(_QLabel)
              if c.objectName() == "rowDur"), None) if _fw else None
ck(_f_l0 is not None and _f_b is not None
   and _f_l0.mapTo(_fw, QPoint(_f_l0.width(), 0)).x()
   <= _f_b.mapTo(_fw, QPoint(0, 0)).x(),
   "M9. 收藏列表里时长也在下载按钮左侧")

# ---------------------------------------------------------------- N 滚动条 / 主题安全
print("\n[N] 滚动条配色走主题表 + `_apply_theme` 两主题都不抛（§2026-09-23 用户报启动崩）", flush=True)
_cd = om.OnlineMusicDialog._theme_colors(dlg)
ck("scroll" in _cd and "scroll_hover" in _cd,
   "N1. 主题色表里有 `scroll` / `scroll_hover`（不再在 QSS 里现算亮暗）")
ck(_cd["scroll"].name() != _cd["scroll_hover"].name(),
   f"N2. 滑块常态/悬停是两个色（{_cd['scroll'].name()} / {_cd['scroll_hover'].name()}）")

_ths = []
for _dark in (True, False):
    dlg.mw.dark_mode = _dark
    try:
        om.OnlineMusicDialog._apply_theme(dlg)
        dlg._search_token = 300
        dlg._on_search_done(300, songs(1))
        pump(0.05)
        _ths.append((_dark, None))
    except Exception as e:  # noqa: BLE001
        _ths.append((_dark, f"{type(e).__name__}: {e}"))
ck(all(err is None for _d, err in _ths),
   f"N3. 亮/暗两套 `_apply_theme` 都不抛异常（本轮「启动即崩」的回归网）：{_ths}")
dlg.mw.dark_mode = True
om.OnlineMusicDialog._apply_theme(dlg)
_q_dark = dlg.styleSheet()
dlg.mw.dark_mode = False
om.OnlineMusicDialog._apply_theme(dlg)
_q_light = dlg.styleSheet()
ck(_cd is not None and _q_dark != _q_light, "N4. 切主题后本窗 QSS 真的变了")
_cd_d = om.OnlineMusicDialog._theme_colors(dlg)          # 此刻 dark_mode=False
ck(_cd_d["scroll"].name() == "#c0c0c0",
   f"N5. 浅色主题下滑块是浅灰（{_cd_d['scroll'].name()}）")
dlg.mw.dark_mode = True
_cd_k = om.OnlineMusicDialog._theme_colors(dlg)
ck(_cd_k["scroll"].name() == "#555555",
   f"N6. 深色主题下滑块是深灰（{_cd_k['scroll'].name()}）")
ck("QScrollBar" in _q_dark and _cd_k["scroll"].name() in _q_dark
   and "QScrollBar" in _q_light and _cd_d["scroll"].name() in _q_light,
   "N7. 两份 QSS 各自写进了对应主题表里的滚动条色（不是写死的字面量）")
ck("if dark else" not in dlg.styleSheet(),
   "N8. QSS 字符串里没有 `if dark else` 残留（本轮崩溃的根因）")

# ---------------------------------------------------------------- O 聚合搜索
print("\n[O] 聚合搜索（用户：「洛雪还有个聚合」→ 同款实现）", flush=True)
_AGG = om._AGG_KEY
# 模拟"音源列表回来了"：重填下拉。四平台可用 → 聚合应**排在最后**（与洛雪 sources.push('all') 一致）
dlg._update_platform_combo({"kw", "wy", "kg", "tx"})
pump(0.05)
_items = [(dlg.combo_platform.itemText(i), dlg.combo_platform.itemData(i))
          for i in range(dlg.combo_platform.count())]
ck(_items[-1][1] == _AGG, f"O1. 「聚合搜索」在下拉里且**排最后**（{_items[-1]}）")
ck(_items[-1][0] == om._AGG_LABEL, f"O2. 它的显示名是「{om._AGG_LABEL}」（{_items[-1][0]}）")
ck(sum(1 for _t, d in _items if d == _AGG) == 1,
   f"O3. 只有一个聚合项、没重复（{_items}）")
# §2026-09-23 第 2 轮（用户）：平台顺序改为 酷狗 → 网易 → 酷我 → 腾讯。
ck([d for _t, d in _items if d != _AGG] == ["kg", "wy", "kw", "tx"],
   f"O4. 平台项按新顺序排在它前面（{[d for _t, d in _items if d != _AGG]}）")

# 切到聚合 → 有词就自动重搜；**只发一次** worker 调用，platform='all'
dlg.edit_kw.setText("笑纳")
_a0 = len(calls_of("search"))
_idx_agg = [i for i in range(dlg.combo_platform.count())
            if dlg.combo_platform.itemData(i) == _AGG][0]
dlg.combo_platform.setCurrentIndex(_idx_agg)
pump(0.15)
_calls = calls_of("search")
ck(len(_calls) == _a0 + 1, f"O5. 切到聚合触发**一次**搜索（{len(_calls) - _a0} 次）")
ck(_calls and _calls[-1].get("platform") == _AGG,
   f"O6. 这次搜索的 platform 就是 'all'（{_calls[-1].get('platform') if _calls else None}）")
ck(dlg._search_source == _AGG, f"O7. 记住本次搜索源是聚合（{dlg._search_source}）")
_prev_real = dlg._last_platform
ck(_prev_real != _AGG,
   f"O8. `_last_platform` **没被 'all' 污染**（仍是真实平台 {_prev_real!r}）")
ck("聚合搜索中" in dlg.lbl_status.text(), f"O9. 有聚合的搜索提示（{dlg.lbl_status.text()}）")

# 回一个"四平台混排"的结果（桥接聚合后的形状：每首歌自带 platform，顺序 = 平台顺序）
_tok = dlg._search_token
_mixed = [
    {"platform": "kg", "id": "g1", "name": "笑纳", "artist": "古月",
     "duration": 234000, "qualitys": ["128k"], "extra": {}},
    {"platform": "wy", "id": "w1", "name": "笑纳", "artist": "方来",
     "duration": 235000, "qualitys": ["flac"], "extra": {}},
    {"platform": "kw", "id": "k1", "name": "笑纳", "artist": "花僮",
     "duration": 272000, "qualitys": ["320k"], "extra": {}},
    {"platform": "tx", "id": "t1", "name": "笑纳", "artist": "可迪",
     "duration": 271000, "qualitys": ["320k"], "extra": {}},
]
dlg._on_search_done(_tok, _mixed)
pump(0.15)
ck(dlg.list.count() == 4, f"O10. 四平台各一条都在（{dlg.list.count()}）")


def _plat_chip(item):
    w = dlg.list.itemWidget(item)
    if w is None:
        return None
    for c in w.findChildren(_QLabel):
        if c.objectName() == "rowPlat":
            return c
    return None


_chips = [_plat_chip(dlg.list.item(i)) for i in range(4)]
ck(all(c is not None for c in _chips), "O11. **每行都有平台小标签**（聚合时必须能分清来源）")
ck([c.text() for c in _chips] == ["酷狗", "网易", "酷我", "腾讯"],
   f"O12. 标签是短名且逐行对应（{[c.text() for c in _chips]}）")
ck(all(c.width() == 34 for c in _chips), "O13. 标签定宽（竖着排成一列，便于扫）")
ck(all(_plat_chip(dlg.list.item(i)).x() < _dur_label(dlg.list.item(i)).x() for i in range(4)),
   "O14. 标签排在时长**左边**（顺序：曲名-歌手 … [平台] 时长 ♡ ≡ ⤓）")
_tt = dlg.list.item(0).toolTip()
ck("酷狗音乐" in _tt and "腾讯音乐" not in _tt,
   f"O15. 行 tooltip 用的是**这首歌自己的**平台名（{_tt.splitlines()[1] if _tt else ''}）")
ck("聚合搜索" in dlg.lbl_status.text() and "4 首" in dlg.lbl_status.text(),
   f"O16. 状态行说明是聚合结果（{dlg.lbl_status.text()}）")
# 每行的 song.platform 各自保留 → 播放/收藏/下载会走各自平台（老链路本来就按它取）
ck([dlg.list.item(i).data(Qt.UserRole)["platform"] for i in range(4)] == ["kg", "wy", "kw", "tx"],
   "O17. 每行的歌曲字典各自保留自己的 platform（收藏/取址按它走，不会张冠李戴）")

# 换回单平台：**不该有**平台标签（保持用户看惯的版式）
dlg.combo_platform.setCurrentIndex(0)
pump(0.15)
dlg._on_search_done(dlg._search_token, songs(2, platform="kw"))
pump(0.1)
ck(_plat_chip(dlg.list.item(0)) is None,
   "O18. 单平台搜索**不显示**平台标签（不是聚合就不加噪音）")
ck(dlg._last_platform == "kg",
   f"O19. 换回第一项（新顺序下是酷狗）后 `_last_platform` 与下拉一致（{dlg._last_platform}）")

# 收藏列表的行仍然是**不带**平台标签的（没顺手改掉收藏页版式）
set_fav(songs(1, platform="wy"))
pump(0.1)
_fw2 = dlg.fav_list.itemWidget(dlg.fav_list.item(0))
ck(not [c for c in _fw2.findChildren(_QLabel) if c.objectName() == "rowPlat"] if _fw2 else True,
   "O20. 收藏列表行不受影响（默认不显示平台标签）")

# ---------------------------------------------------------------- P 排行榜
print("\n[P] 「排行榜」页（§2026-09-23 用户第 1 条：各平台榜单；第 2 轮改名为排行榜）",
      flush=True)

# 左栏宽度契约：用户"右栏为现在的尺寸" —— 左栏 130 + 间距 8 = 138，
# 正好抵掉旧抽屉宽度从 450 涨到 588 的量，右栏因此仍是原来的宽度。
ck(om._CHART_LEFT_W == 130,
   f"P1. 排行榜左栏宽 = 130px（右栏保持原宽度；现 {om._CHART_LEFT_W}）")

_CI = dlg._page_index("chart")
dlg.tab_bar.setCurrentIndex(_CI)
pump(0.1)
ck(dlg.stack.currentIndex() == _CI, "P2. 点「排行榜」页签 → 内容区切到排行榜页")
ck(dlg.stack.currentWidget() is dlg._chart_page, "P3. 切过去的确实是排行榜页")
ck(dlg._chart_page.isAncestorOf(dlg.chart_list),
   "P4. 歌曲列表装进排行榜页里（独立于搜索结果列表）")
ck(getattr(dlg, "chart_stack", None) is not None and dlg.chart_stack.count() == 2,
   "P5. 排行榜是两层：榜单网格 + 某榜歌曲（2026-11-11 用户改版）")
ck(dlg.chart_board_list.width() > om._CHART_LEFT_W * 2,
   f"P6. 榜单网格占满内容区（{dlg.chart_board_list.width()}px），不再是 130px 左栏")
ck(dlg.chart_board_list.textElideMode() == Qt.ElideRight,
   "P7. 左栏长名字按右端省略（用户：太长的截断即可）")
ck(dlg.chart_board_list.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded,
   "P8. 左栏竖滚动条常备（几十张榜必须能滚）")

_cp = dlg.combo_chart_platform
ck(_cp is not None and _cp.objectName() == "platformCombo",
   "P9. 左栏顶部是平台下拉，且与搜索页**同名** platformCombo（吃同一套外观）")
_ck_plats = [_cp.itemData(i) for i in range(_cp.count())]
ck(_ck_plats == ["kg", "wy", "kw", "tx"],
   f"P10. 平台下拉只有真实平台、**没有聚合**、且按用户第 2 轮的新顺序：{_ck_plats}")
ck(dlg._chart_source == _ck_plats[0],
   f"P10b. `_chart_source` 与下拉初值一致（{dlg._chart_source} / 下拉 {_ck_plats[0]}）"
   "—— 平台顺序一改，写死的 kw 就会变成「显示酷狗、实际拉酷我」")

# ---- 左栏数据：切进来后自动拉清单 ----
reset_calls()
dlg.chart_board_list.clear()
dlg._refresh_chart_boards()
pump(0.05)
_ch = calls_of("charts")
ck(len(_ch) == 1 and _ch[0].get("platform") == _ck_plats[0],
   f"P11. 切到排行榜页会去拉清单，平台取自下拉（{_ch}）")

BOARDS = [{"id": "93", "name": "飙升榜"},
          {"id": "16", "name": "热歌榜"},
          {"id": "7325478166", "name": "编辑推荐榜VOL.44 天才女子摇滚乐队boygenius剖白卑微心迹"}]
dlg._on_boards_done(dlg._boards_token, BOARDS)
pump(0.1)
ck(dlg.chart_board_list.count() == 3,
   f"P12. 左栏填了 3 张榜（{dlg.chart_board_list.count()}）")
_it0 = dlg.chart_board_list.item(0)
ck(_it0.text() == "飙升榜" and _it0.data(Qt.UserRole) == "93",
   f"P13. 左栏项 = 名字 + id（{_it0.text()!r} / {_it0.data(Qt.UserRole)!r}）")
_it2 = dlg.chart_board_list.item(2)
ck(_it2.toolTip() == _it2.text() and len(_it2.text()) > 8,
   "P14. 长名字（>8 字）有悬浮提示兜底（tooltip 就是全名）")

# ---- 自动选中第一张并取歌 ----
_ch2 = calls_of("chart")
ck(len(_ch2) == 1 and _ch2[0].get("board") == "93"
   and _ch2[0].get("platform") == _ck_plats[0],
   f"P15. 填完清单**自动选第一张并取歌**（切进来就有内容）：{_ch2}")
ck(_ch2[0].get("limit") == om._CHART_LIMIT,
   f"P16. 取歌带上 limit={om._CHART_LIMIT}")

dlg._on_chart_done(dlg._chart_token, songs(3, platform="wy"))
pump(0.15)
ck(dlg.chart_list.count() == 3, f"P17. 右栏填了 3 首（{dlg.chart_list.count()}）")
_r0 = dlg.chart_list.item(0)
ck(_r0.data(om._ROLE_FAV_BTN) is None
   and _r0.data(om._ROLE_ADD_BTN) is None
   and _r0.data(om._ROLE_DL_BTN) is not None,
   "P18. 榜单行用的是同一个行控件（只留下载按钮）")
_w0 = dlg.chart_list.itemWidget(_r0)
_durs = [c for c in _w0.findChildren(_QLabel) if c.objectName() == "rowDur"]
ck(len(_durs) == 1 and _durs[0].width() == 40,
   f"P19. 行内时长与搜索/收藏同款（{_durs[0].text() if _durs else '—'}，定宽 40）")
ck(not [c for c in _w0.findChildren(_QLabel) if c.objectName() == "rowPlat"],
   "P20. 单平台榜单**不显示**平台小标签（与单平台搜索同一口径）")
ck(_r0.toolTip().count("\n") == 3,
   f"P21. 行 tooltip 与搜索页同格式：{_r0.toolTip().splitlines()[-1]!r}")

# ---- 归属：切到榜单页后，"当前列表"就是右栏 ----
ck(dlg._active_list() is dlg.chart_list,
   "P22. 榜单页的 `_active_list()` = 右栏（主窗口播放控件/下载按钮据此取当前项）")
ck(dlg._list_of(_r0) is dlg.chart_list,
   "P23. `_list_of(榜单行)` = 右栏（行号不能与搜索结果混用）")
ck(dlg._list_of(dlg.list.item(0)) is dlg.list if dlg.list.count() else True,
   "P24. 搜索列表里的行仍归属搜索列表（没被榜单抢走）")

# ---- 点榜：换榜重新取歌、重复点不重取 ----
reset_calls()
dlg.chart_board_list.setCurrentRow(1)          # 真实点击会顺带选中该项，这里照做
dlg._on_board_clicked(dlg.chart_board_list.item(1))
pump(0.05)
ck(len(calls_of("chart")) == 1 and calls_of("chart")[0].get("board") == "16",
   f"P25. 点另一张榜 → 用新 board 取歌（{calls_of('chart')}）")
ck(dlg._chart_board_name() == "热歌榜",
   f"P26. 状态栏/标题用的榜名跟着走（{dlg._chart_board_name()!r}）")
reset_calls()
dlg._on_board_clicked(dlg.chart_board_list.item(1))
dlg._on_board_clicked(dlg.chart_board_list.item(1))
pump(0.05)
ck(not calls_of("chart"),
   "P27. 同一张榜重复点**不重取**（itemClicked 与 itemActivated 都会来）")

# ---- 切平台：清空两栏、重新拉清单 ----
reset_calls()
dlg.combo_chart_platform.setCurrentIndex(1)      # 网易
pump(0.1)
ck(dlg._chart_source == "wy", f"P28. 切平台 → `_chart_source` 跟着变（{dlg._chart_source}）")
ck(dlg.chart_board_list.count() == 0 and dlg.chart_list.count() == 0,
   "P29. 切平台把左右两栏都清空（不给旧平台的残留）")
_ch3 = calls_of("charts")
ck(len(_ch3) == 1 and _ch3[0].get("platform") == "wy",
   f"P30. 用新平台重新拉清单（{_ch3}）")

# ---- 失败/空结果不能崩、也不能静默 ----
dlg._on_boards_done(dlg._boards_token, Exception("boom"))
pump(0.05)
ck("boom" in dlg.lbl_status.text() or "失败" in dlg.lbl_status.text(),
   f"P31. 清单取失败会报在状态栏（{dlg.lbl_status.text()!r}）")
dlg._on_chart_done(dlg._chart_token, Exception("boom2"))
pump(0.05)
ck("boom2" in dlg.lbl_status.text() or "失败" in dlg.lbl_status.text(),
   f"P32. 取歌失败会报在状态栏（{dlg.lbl_status.text()!r}）")
dlg._on_boards_done(dlg._boards_token, [])
pump(0.05)
ck(dlg.chart_board_list.count() == 0, "P33. 空清单不崩、左栏保持空")

# ---- 过期响应不能顶掉新结果（令牌守卫）----
dlg._on_chart_done(dlg._chart_token - 1, songs(5))
pump(0.05)
ck(dlg.chart_list.count() == 0,
   "P34. 过期令牌的响应被丢弃（切榜途中回来的旧结果不会灌进右栏）")

# ---- 主题切换把榜单行的图标也刷了 ----
from PySide6.QtGui import QIcon as _QIcon                      # noqa: E402
dlg._on_chart_done(dlg._chart_token, songs(2))
pump(0.1)
ck(dlg.chart_list.count() == 2, f"P35. 右栏重新填了 2 首（{dlg.chart_list.count()}）")
_blanks = 0
for _i in range(dlg.chart_list.count()):
    _b = dlg.chart_list.item(_i).data(om._ROLE_DL_BTN)
    if _b is not None:
        _b.setIcon(_QIcon())            # 先把图标清空，再看"刷图标"是否覆盖到这一列
        _blanks += 1
dlg._sync_row_btn_icons()
_ok = []
for _i in range(dlg.chart_list.count()):
    _b = dlg.chart_list.item(_i).data(om._ROLE_DL_BTN)
    if _b is not None:
        _ok.append(not _b.icon().isNull())
ck(_blanks == 2 and all(_ok) and len(_ok) == 2,
   f"P36. 清空后 `_sync_row_btn_icons()` 把榜单行的下载图标都补回来了"
   f"（{sum(_ok)}/{len(_ok)}）")

dlg.tab_bar.setCurrentIndex(dlg._page_index("search"))
pump(0.05)

# ---------------------------------------------------------------- Q 排行榜会话
print("\n[Q] 排行榜的播放逻辑与收藏一致（§2026-09-23 第 2 轮）", flush=True)
set_fav([])                                   # 收藏清空 → 确保起播的不是"收藏会话"
dlg.tab_bar.setCurrentIndex(dlg._page_index("chart"))
pump(0.05)
dlg._on_chart_done(dlg._chart_token, songs(3, platform="kg"))
pump(0.15)
ck(dlg.chart_list.count() == 3, f"Q1. 右栏 3 首（{dlg.chart_list.count()}）")

reset_calls()
dlg.mw.zone_a.audio_loop_mode = "list"
# 2026-11-10（用户）：单曲只加入当前列表；先清空队列让断言确定
dlg._fill_current_queue([], "", "")
dlg.chart_list.setCurrentRow(0)
dlg._on_play(dlg.chart_list.item(0))
settle(dlg)
ck(dlg._fav_session is True and dlg._sess_source == "current",
   f"Q2. 从排行榜点单曲 → 加入当前列表并按它续播（{dlg._sess_source!r}）")
ck(dlg._fav_index == 0, f"Q3. 记下播的是第 0 首（{dlg._fav_index}）")
ck(dlg.fav_transport_active() is True, "Q4. 主窗口播放控件**立刻接手**（与收藏同一判据）")
ck(dlg._fav_now_key() == "",
   "Q5. 当前列表会话不会去收藏仓里取键（否则收藏页会误亮正在播的那一行）")
ck(dlg._sess_keys == ["kg:s1"],
   f"Q6. 单曲点播只把这一首放进当前列表（{dlg._sess_keys}）")

# 右上角「播放」= 清空当前列表 → 整单加入 → 从第一首起播
dlg.btn_chart_play.click()
settle(dlg)
ck(dlg.current_queue_list.count() == 3 and dlg._sess_source == "current"
   and dlg._fav_index == 0,
   f"Q6b. 榜单「播放」整单入列并从头起播（{dlg.current_queue_list.count()} / "
   f"{dlg._sess_source!r} / {dlg._fav_index}）")

# 曲终 → 按主窗口循环模式续播下一首
reset_calls()
dlg.mw.adapter.fire_online_finished()
settle(dlg)
ck(dlg._current_song.get("id") == "s2",
   f"Q7. 曲终自动续播下一首（现 {dlg._current_song.get('id')}）")
ck(dlg._fav_index == 1, f"Q8. 下标推进到 1（{dlg._fav_index}）")
ck(dlg.current_queue_list.currentRow() == 1,
   f"Q9. 当前列表高亮跟着走（{dlg.current_queue_list.currentRow()}）")

# 主窗口控件切上/下一首
dlg.fav_transport_step(1)
settle(dlg)
ck(dlg._current_song.get("id") == "s3",
   f"Q10. 点「下一首」→ 第 3 首（{dlg._current_song.get('id')}）")
dlg.fav_transport_step(-1)
settle(dlg)
ck(dlg._current_song.get("id") == "s2",
   f"Q11. 点「上一首」→ 回到第 2 首（{dlg._current_song.get('id')}）")

# §8.297（用户）：当前列表拖动排序后，会话不能断、下一首照常播
_entries, _idx, _label = dlg.current_queue_items()
ck(len(_entries) == 3, f"Q11a. 拖排序前当前列表 3 首（{len(_entries)}）")
dlg.reorder_current_queue([_entries[1], _entries[0], _entries[2]])   # 正在播的挪到最前
settle(dlg)
ck(dlg._fav_session is True and dlg._sess_source == "current",
   f"Q11b. 拖动排序后播放会话还在（{dlg._sess_source!r} / {dlg._fav_session}）")
ck(dlg._sess_keys == ["kg:s2", "kg:s1", "kg:s3"] and dlg._fav_index == 0,
   f"Q11c. 会话快照与下标跟着新顺序（{dlg._sess_keys} / {dlg._fav_index}）")
reset_calls()
dlg.mw.adapter.fire_online_finished()
settle(dlg)
ck(dlg._current_song.get("id") == "s1",
   f"Q11d. 排序后「下一首」照常播放（现 {dlg._current_song.get('id')}）")
# 还原成 s1/s2/s3，后面的断言仍按原顺序写
_entries2, _idx2, _label2 = dlg.current_queue_items()
dlg.reorder_current_queue([_entries2[1], _entries2[0], _entries2[2]])
settle(dlg)

# 停止 → 会话结束
dlg.fav_transport_stop()
ck(dlg._fav_session is False and dlg._sess_source == "",
   f"Q12. 点停止 → 会话结束（{dlg._sess_source!r}）")
ck(dlg.fav_transport_active() is False, "Q13. 会话结束后控件交还本地列表")

# 提前解析下一首：排行榜会话里同样发起，且带的是排行榜那份字典
reset_calls()
dlg._fav_ready.clear()          # 清掉上一轮已解析的标记，否则"不重复解析"会把它挡掉
dlg._fav_inflight.clear()
dlg.chart_list.setCurrentRow(0)
dlg._on_play(dlg.chart_list.item(0))
settle(dlg)
_pf = calls_of("prefetch")
ck(len(_pf) == 1 and (_pf[0].get("song") or {}).get("id") == "s2",
   f"Q14. 起播后提前解析下一首（{_pf}）")
ck(bool((_pf[0].get("song") or {}).get("qualitys")),
   "Q15. 解析用的是排行榜那份字典（`qualitys` 没被丢掉 —— 走过 `_fav.to_song` 就会丢）")

# 换榜 → 续播会话结束（新榜条数一样也能发现，靠键序列快照）
dlg._on_chart_done(dlg._chart_token, songs(3, platform="wy"))
pump(0.1)
reset_calls()
dlg._on_online_finished()
settle(dlg)
ck(dlg._fav_session is True and dlg._sess_source == "current"
   and dlg._current_song.get("id") == "s2",
   f"Q16. 换榜不影响当前列表续播（{dlg._sess_source!r} / "
   f"{dlg._current_song.get('id')}）")
ck(dlg.current_queue_list.count() == 3,
   f"Q17. 当前列表仍是原队列 3 首（{dlg.current_queue_list.count()}）")

# 搜索结果仍然"播完即停"
dlg.tab_bar.setCurrentIndex(dlg._page_index("search"))
pump(0.05)
dlg.list.setCurrentRow(0)
dlg._on_play(dlg.list.item(0))
settle(dlg)
ck(dlg._fav_session is True and dlg.fav_transport_active() is True,
   "Q18. 搜索结果点播 → 进当前列表会话并接管主窗口控件（按循环模式续播）")
dlg._on_stop()

# 收藏会话没被这次改造改坏
set_fav(songs(3))
dlg.tab_bar.setCurrentIndex(dlg._page_index("mylist"))
pump(0.05)
dlg._mylist_show_current("fav")
pump(0.05)
dlg.fav_list.setCurrentRow(0)
dlg._on_fav_play_btn()
settle(dlg)
ck(dlg._sess_source == "current" and dlg.fav_transport_active() is True,
   f"Q19. 收藏页「播放」整单入列并按当前列表续播（来源 {dlg._sess_source!r}）")
ck(dlg.current_queue_list.count() == 3,
   f"Q20. 当前列表 = 收藏全部 3 首（{dlg.current_queue_list.count()}）")
dlg._on_stop()
set_fav([])
dlg.tab_bar.setCurrentIndex(dlg._page_index("search"))
pump(0.05)

# ---------------------------------------------------------------- R 歌单
print("\n[R] 「歌单」页（§2026-09-23 第 3 轮：三层 + 多个页号选择）", flush=True)
_PI = dlg._page_index("playlist")
ck(_PI >= 0 and dlg.stack.currentWidget() is not None,
   f"R1. 「歌单」页键可查（下标 {_PI}），且在标题栏页序里")

dlg.tab_bar.setCurrentIndex(_PI)
pump(0.1)
ck(dlg.stack.currentIndex() == _PI, "R2. 点「歌单」页签 → 内容区切到歌单页")
ck(dlg.stack.currentWidget() is dlg._pl_page, "R3. 切过去的确实是歌单页")

ck(dlg.pl_grid.viewMode() == QListView.IconMode
   and dlg.pl_grid.gridSize().width() == om._PL_CELL_W
   and dlg.pl_grid.gridSize().height() == om._PL_CELL_H,
   f"R4. 歌单列表是**网格**（IconMode，格子 {dlg.pl_grid.gridSize().width()}×"
   f"{dlg.pl_grid.gridSize().height()}）")
ck(dlg.combo_pl_platform.objectName() == "platformCombo",
   "R5. 平台下拉与搜索页同名（吃同一套外观），且排在第二行最右侧")
_ck_pl = [dlg.combo_pl_platform.itemData(i) for i in range(dlg.combo_pl_platform.count())]
ck(_ck_pl == ["kg", "wy", "kw", "tx"],
   f"R6. 平台下拉只有真实平台、按用户第 2 轮顺序、**无聚合**：{_ck_pl}")
ck(dlg._pl_platform == _ck_pl[0],
   f"R7. `_pl_platform` 与下拉初值一致（{dlg._pl_platform} / {_ck_pl[0]}）")

# 左栏底部的紧凑页码：‹ [n][n+1][n+2] › —— 130px 里放 5 个 22px 按钮
_pbtns = [dlg.btn_pl_prev] + list(dlg._pl_page_btns) + [dlg.btn_pl_next]
ck(len(_pbtns) == om._PL_PAGER_WINDOW + 2,
   f"R8. 页码行有 {len(_pbtns)} 个按钮（前后各 1 + {om._PL_PAGER_WINDOW} 个页码）")
ck(all(b.width() == 22 for b in _pbtns), "R9. 22px 见方（与搜索页同一套按钮）")
ck(dlg.pl_grid.textElideMode() == Qt.ElideRight, "R10. 卡片标题超长按右端省略")

# 右栏顶部一行：分类抽屉按钮（§2026-11-07 第五轮：两个下拉合成一个抽屉）
ck(dlg.btn_pl_cat.parent() is dlg._pl_filter_row,
   "R11. 分类选择是**一个按钮**（点它弹抽屉），在第二行最左侧")
ck(dlg.btn_pl_cat.text() == "默认" and dlg.btn_pl_cat.isVisibleTo(dlg),
   f"R11b. 抽屉按钮初始文案「默认」（{dlg.btn_pl_cat.text()!r}）")
ck(not dlg._pl_cat_popup.isVisible(), "R11c. 抽屉默认是收起的")
# ---- 切进来会拉分类 ----
reset_calls()
dlg._pl_ready = False
dlg.tab_bar.setCurrentIndex(0)
pump(0.05)
dlg.tab_bar.setCurrentIndex(_PI)
pump(0.05)
_tg = calls_of("pltags")
ck(len(_tg) == 1 and _tg[0].get("platform") == _ck_pl[0],
   f"R14. 首次切进来会拉分类分组（{_tg}）")

PL_TAGS = {"groups": [
    {"name": "热门推荐", "list": [{"id": "", "name": "热门歌单"}]},
    {"name": "专区", "list": [{"id": "211-43", "name": "经典老歌专区"},
                              {"id": "87-43", "name": "网红专区"}]},
    {"name": "心情", "list": [{"id": "146-10000", "name": "伤感"}]},
], "sorts": [{"id": "hot", "name": "最热"}, {"id": "new", "name": "最新"}]}
reset_calls()
dlg._on_pl_tags_done(dlg._pltags_token, PL_TAGS)
pump(0.1)
_grp = [g for _b, g, _t in dlg._pl_cat_widgets if g]
_dedup = []
for _g in _grp:
    if _g not in _dedup:
        _dedup.append(_g)
ck(_dedup == ["热门推荐", "专区", "心情"],
   f"R15. 抽屉里按分组铺好了 chips：{_dedup}")
ck(len(dlg._pl_cat_widgets) == 1 + 1 + 2 + 1,
   f"R15b. chips 数 = 默认 1 + 各分组标签数（{len(dlg._pl_cat_widgets)} 个）")
ck(dlg._pl_group == "热门推荐" and dlg._pl_tag == "",
   f"R16. 首次落在「热门推荐」（tag 为空 = 不带分类）：{dlg._pl_group!r}/{dlg._pl_tag!r}")
ck(dlg.btn_pl_cat.text() == "热门歌单",
   f"R16b. 抽屉按钮显示当前分类名（{dlg.btn_pl_cat.text()!r}）")
_ll = calls_of("pllist")
ck(len(_ll) == 1 and _ll[0].get("group") == "热门推荐" and _ll[0].get("tag") == ""
   and _ll[0].get("sort") == "hot" and _ll[0].get("page") == 1,
   f"R17. 分类填完就自动拉第 1 页（{_ll}）")
ck(_ll and _ll[0].get("limit") == dlg._pl_page_size(),
   f"R17-limit. 请求带上按视口算的每页条数（limit={_ll[0].get('limit') if _ll else None}）")
# 排序按钮是**分类回来之后**按平台声明建的（平台给几个就画几个）
ck(len(dlg._pl_sort_btns) == 2 and all(b.isCheckable() for b, _s in dlg._pl_sort_btns),
   f"R17b. 排序按钮按平台声明建出来了（{len(dlg._pl_sort_btns)} 个，都可勾选）")
ck(dlg._pl_sort_btns[0][0].isChecked() and dlg._pl_sort == "hot",
   f"R17c. 默认排序 = 排序表第一项（{dlg._pl_sort}）")

PL_LIST = {"total": 1754, "page": 1, "limit": 30, "list": [
    {"id": "p1", "name": "国风热歌来袭｜100首诗意旋律", "author": "带我走",
     "song_count": 102, "play_count": "12.3万"},
    {"id": "p2", "name": "华语怀旧老歌", "author": "某人", "song_count": 25, "play_count": "1.2万"},
]}
reset_calls()
dlg._on_pl_list_done(dlg._pllist_token, PL_LIST)
pump(0.1)
ck(dlg.pl_grid.count() == 2, f"R18. 网格里填了 2 张歌单卡（{dlg.pl_grid.count()}）")
_i0 = dlg.pl_grid.item(0)
_c0 = dlg.pl_grid.itemWidget(_i0)
_T0 = _c0.findChild(_QLabel, "plCardTitle") if _c0 is not None else None
ck(_T0 is not None and _T0.text().startswith("国风热歌来袭"),
   f"R19. 卡片第一行是歌单名（超长按右端省略，{_T0.text() if _T0 else None!r}）")
ck(dlg.pl_grid.itemWidget(_i0).findChild(_QLabel, "plCover") is not None,
   "R19b. 卡片有封面位（用户第 2 条：列表改用网格显示）")
ck(_i0.data(Qt.UserRole).get("id") == "p1", "R20. 卡里存了歌单字典（点它才知道要拉哪个）")
ck("歌曲数：102" in _c0.toolTip() and "作者：" in _c0.toolTip(),
   f"R21. 歌曲数/作者进卡片 tooltip（不在卡片上挤）")
ck(dlg._pl_pages == (1754 + 29) // 30, f"R22. 总页数按 total/每页算出来（{dlg._pl_pages}）")
ck([b.text() for b in dlg._pl_page_btns] == ["1", "2", "3", "4", "5"],
   f"R23. 页码窗口（5 格）= {[b.text() for b in dlg._pl_page_btns]}")
ck(dlg._pl_page_btns[0].isChecked() and not dlg.btn_pl_prev.isEnabled()
   and dlg.btn_pl_next.isEnabled(),
   "R24. 第 1 页：页码 1 高亮、「‹」禁用、「›」可用")

ck(not calls_of("plsongs"),
   "R25. 列出来**不会**自动打开第一个歌单（第五轮起：双击卡片才进详情）")

# 双击第一张卡 → 同一页切到「这个歌单的歌」
reset_calls()
dlg.pl_grid.setCurrentRow(0)
dlg._on_pl_open(dlg.pl_grid.item(0))
pump(0.05)
_so = calls_of("plsongs")
ck(len(_so) == 1 and _so[0].get("id") == "p1"
   and dlg._pl_view == "songs" and dlg.pl_stack.currentIndex() == 1,
   f"R25b. 双击卡片 → 取这个歌单的歌并切到详情页（{_so}，view={dlg._pl_view}）")
ck("正在加载" in dlg.lbl_pl_detail.text(),
   f"R25c. 详情页标题先提示加载中（{dlg.lbl_pl_detail.text()!r}）")

reset_calls()
dlg._on_pl_songs_done(dlg._plsongs_token, {"info": {"name": "国风热歌来袭｜100首诗意旋律"},
                                           "total": 102, "songs": songs(3, platform="kw")})
pump(0.15)
ck(dlg.pl_song_list.count() == 3, f"R26. 详情页填了 3 首（{dlg.pl_song_list.count()}）")
_s0 = dlg.pl_song_list.item(0)
ck(_s0.data(om._ROLE_FAV_BTN) is None and _s0.data(om._ROLE_ADD_BTN) is None
   and _s0.data(om._ROLE_DL_BTN) is not None,
   "R27. 歌单行用的是同一个行控件（只留下载按钮）")
_w0 = dlg.pl_song_list.itemWidget(_s0)
ck(len([c for c in _w0.findChildren(_QLabel) if c.objectName() == "rowDur"]) == 1,
   "R28. 行内时长与搜索/收藏/排行榜同款")
ck("共 102 首" in dlg.lbl_status.text(), f"R29. 状态栏报歌单里的总数（{dlg.lbl_status.text()}）")

# ---- §2026-11-07 第五轮：详情页信息行（封面 + 文本 + 三个按钮）----
_info = dlg.lbl_pl_cover.parentWidget()
ck(_info.objectName() == "plInfoRow" and _info.height() == 100,
   f"R29b. 信息行高 100（{_info.height()}）")
ck((dlg.lbl_pl_cover.width(), dlg.lbl_pl_cover.height()) == (128, 72),
   f"R29c. 封面保持歌单列表的 16:9 横版比例、128×72（{dlg.lbl_pl_cover.width()}×"
   f"{dlg.lbl_pl_cover.height()}）")
ck(dlg.lbl_pl_detail.text().startswith("《国风热歌来袭"),
   f"R29d. 封面右侧是歌单信息文本（{dlg.lbl_pl_detail.text()!r}）")
ck(dlg.lbl_pl_cover.x() < dlg.lbl_pl_detail.x()
   < dlg.btn_pl_play_all.x() < dlg.btn_pl_fav.x() < dlg.btn_pl_back2.x(),
   "R29e. 从左到右：封面 → 文本 →「播放」「收藏」「返回」")
ck((dlg.btn_pl_play_all.text(), dlg.btn_pl_fav.text(), dlg.btn_pl_back2.text())
   == ("播放", "收藏", "返回"),
   f"R29f. 三个按钮文案（{dlg.btn_pl_play_all.text()}/"
   f"{dlg.btn_pl_fav.text()}/{dlg.btn_pl_back2.text()}）")
ck(not dlg._pl_filter_row.isVisible(),
   "R29g. 进入歌单后上一行（分类/排序/平台）整行隐藏")
ck(dlg.btn_pl_play_all.toolTip() and dlg.btn_pl_back2.toolTip(),
   "R29h. 三个按钮都有 tooltip（说明各自作用）")

# 「播放」= 从第一首开始播这个歌单
reset_calls()
dlg.btn_pl_play_all.click()
settle(dlg)
ck(dlg.current_queue_list.currentRow() == 0
   and dlg.current_queue_list.count() == 3
   and dlg._current_song.get("id") == "s1"
   and dlg._sess_source == "current",
   f"R29i. 点「播放」→ 清空当前列表、整单入列并从第 1 首起播（"
   f"{dlg.current_queue_list.count()} / {dlg._current_song.get('id')} / "
   f"{dlg._sess_source!r}）")
dlg._on_stop()

# 「收藏」= 在「我的列表」里新建一个同名列表
import online_playlists as plsave                             # noqa: E402
plsave.clear()
reset_calls()
dlg.btn_pl_fav.click()
pump(0.1)
_lists = plsave.all_lists()
ck(len(_lists) == 1 and _lists[0].get("name") == "国风热歌来袭｜100首诗意旋律"
   and len(_lists[0].get("songs") or []) == 3,
   f"R29j. 点「收藏」→ 新建一个同名列表（{[(x['name'], x['song_count']) for x in _lists]}）")
ck(dlg.btn_pl_fav.text() == "已收藏",
   f"R29k. 按钮进入「已收藏」态（{dlg.btn_pl_fav.text()!r}）")
ck(dlg.mylist_nav.count() == 2 + len(_lists) + 1,
   f"R29l. 「我的列表」左栏 = 收藏 + 历史 + 歌单收藏 + 「＋ 新建列表」"
   f"（{dlg.mylist_nav.count()} 项）")

# ---- 归属 ----
ck(dlg._active_list() is dlg.pl_song_list,
   "R30. 歌单页的 `_active_list()` = 右栏（主窗口控件据此取当前项）")
ck(dlg._list_of(_s0) is dlg.pl_song_list, "R31. `_list_of(歌单行)` = 右栏")
ck(dlg._session_of_item(_s0)[0] == "playlist",
   f"R32. `_session_of_item` 认得出歌单（{dlg._session_of_item(_s0)}）")

# ---- 换分类（抽屉里点 chip） / 换排序 / 翻页 ----
reset_calls()
dlg._on_pl_cat_pick("专区", "211-43", "经典老歌专区")     # 抽屉里点「经典老歌专区」
pump(0.1)
ck(dlg._pl_group == "专区" and dlg._pl_tag == "211-43"
   and dlg.btn_pl_cat.text() == "经典老歌专区",
   f"R33. 点分类 chip → 组/标签/按钮文案一起换（{dlg._pl_group}/"
   f"{dlg._pl_tag}/{dlg.btn_pl_cat.text()}）")
ck(not dlg._pl_cat_popup.isVisible(), "R33b. 选中后抽屉自动收起")
ck(len(calls_of("pllist")) == 1 and calls_of("pllist")[0].get("tag") == "211-43"
   and calls_of("pllist")[0].get("page") == 1,
   f"R35. 换分类立刻按新 tag 重拉、页码归 1（{calls_of('pllist')}）")

reset_calls()
dlg._on_pl_cat_pick("专区", "87-43", "网红专区")           # 同组下一个标签
pump(0.1)
ck(len(calls_of("pllist")) == 1 and calls_of("pllist")[0].get("tag") == "87-43",
   f"R36. 同组换标签也重拉（{calls_of('pllist')}）")

reset_calls()
dlg._on_pl_sort("new")
pump(0.1)
ck(dlg._pl_sort == "new"
   and [b.isChecked() for b, _s in dlg._pl_sort_btns] == [False, True],
   f"R37. 点「最新」→ 排序切过去、按钮互斥（{[b.isChecked() for b,_s in dlg._pl_sort_btns]}）")
ck(len(calls_of("pllist")) == 1 and calls_of("pllist")[0].get("sort") == "new",
   f"R38. 换排序重拉且带上新 sort（{calls_of('pllist')}）")

reset_calls()
dlg._on_pl_next_page()
pump(0.1)
ck(dlg._pl_page == 2 and calls_of("pllist")[0].get("page") == 2,
   f"R39. 点「›」→ 翻到第 2 页（{dlg._pl_page}）")
reset_calls()
dlg._pl_page = 1
dlg._on_pl_prev_page()
pump(0.1)
ck(dlg._pl_page == 1 and not calls_of("pllist"),
   "R40. 第 1 页点「‹」不动（也不发请求）")

# ---- 重复点同一个歌单不重拉 ----
reset_calls()
dlg._pl_view = "grid"                    # 回到网格（`_on_pl_open` 在详情页里会直接 return）
dlg._pl_playlist = "p1"
dlg.pl_grid.setCurrentRow(0)
dlg._on_pl_open(dlg.pl_grid.item(0))
pump(0.05)
ck(not calls_of("plsongs"), "R41. 同一个歌单重复点**不重拉**")

# ---- 过期令牌 ----
before = dlg.pl_grid.count()
dlg._on_pl_list_done(dlg._pllist_token - 1, PL_LIST)
pump(0.05)
ck(dlg.pl_grid.count() == before, "R42. 过期令牌的响应被丢弃（不覆盖当前列表）")

# ---- 歌单搜索（第四轮：与「搜歌」彻底解耦，歌单页自带搜索行） ----
reset_calls()
dlg.edit_pl_search.setText("青花瓷")
dlg.btn_pl_search.click()
pump(0.1)
_pq = calls_of("plsearch")
ck(len(_pq) == 1 and _pq[0].get("q") == "青花瓷" and _pq[0].get("page") == 1,
   f"R42b. 点「搜索」→ 按歌单名搜、从第 1 页开始（{_pq}）")
dlg._on_pl_search_done(dlg._pllist_token,
                       {"total": 90, "page": 1, "limit": 30, "list": [
                           {"id": "q1", "name": "青花瓷歌单", "author": "某人",
                            "song_count": 12, "play_count": "9万"}]})
pump(0.1)
ck(dlg.pl_grid.count() == 1 and dlg._pl_pages == 3
   and "歌单搜索" in dlg.lbl_status.text(),
   f"R42c. 结果画进同一个网格（{dlg.pl_grid.count()} 张 / {dlg._pl_pages} 页 / "
   f"{dlg.lbl_status.text()!r}）")
dlg._on_pl_back()
pump(0.1)
ck(dlg._pl_kind == "browse" and not dlg._pl_nav and not dlg.btn_pl_back.isEnabled(),
   f"R42d. 「后退」退回搜索前那一屏（kind={dlg._pl_kind}、栈{len(dlg._pl_nav)}）")
reset_calls()
dlg.edit_pl_search.setText("   ")
dlg._on_pl_search()
pump(0.05)
ck(not calls_of("plsearch") and "关键词" in dlg.lbl_status.text(),
   f"R42e. 空关键词只提示、不发请求（{dlg.lbl_status.text()!r}）")
dlg.edit_pl_search.setText("")

# ---- 失败 / 空 ----
dlg._on_pl_tags_done(dlg._pltags_token, Exception("tagboom"))
pump(0.05)
ck("tagboom" in dlg.lbl_status.text() or "失败" in dlg.lbl_status.text(),
   f"R43. 分类取失败报状态栏（{dlg.lbl_status.text()!r}）")
dlg._on_pl_list_done(dlg._pllist_token, Exception("listboom"))
pump(0.05)
ck("listboom" in dlg.lbl_status.text() or "失败" in dlg.lbl_status.text(),
   f"R44. 列表取失败报状态栏（{dlg.lbl_status.text()!r}）")
dlg._on_pl_songs_done(dlg._plsongs_token, Exception("songboom"))
pump(0.05)
ck("songboom" in dlg.lbl_status.text() or "失败" in dlg.lbl_status.text(),
   f"R45. 详情取失败报状态栏（{dlg.lbl_status.text()!r}）")
dlg._on_pl_list_done(dlg._pllist_token, {"total": 0, "page": 1, "limit": 30, "list": []})
pump(0.05)
ck(dlg.pl_grid.count() == 0 and "没有歌单" in dlg.lbl_status.text()
   and dlg.lbl_pl_empty.isVisible(),
   f"R46. 空列表不崩、网格里给空提示（{dlg.lbl_status.text()} / "
   f"{dlg.lbl_pl_empty.text()!r}）")

# ---- 歌单会话（与收藏/排行榜同一套）----
set_fav([])
reset_calls()
dlg._on_pl_songs_done(dlg._plsongs_token, {"info": {"name": "测"}, "total": 3,
                                           "songs": songs(3, platform="kg")})
pump(0.15)
dlg.mw.zone_a.audio_loop_mode = "list"
# 2026-11-10（用户）：单曲只加入当前列表；先清空队列让断言确定
dlg._fill_current_queue([], "", "")
dlg.pl_song_list.setCurrentRow(0)
dlg._on_play(dlg.pl_song_list.item(0))
settle(dlg)
ck(dlg._fav_session is True and dlg._sess_source == "current",
   f"R47. 从歌单点单曲 → 加入当前列表并按它续播（{dlg._sess_source!r}）")
ck(dlg.fav_transport_active() is True, "R48. 主窗口播放控件**立刻接手**（与收藏/排行榜同一判据）")
ck(dlg._sess_keys == ["kg:s1"],
   f"R49. 单曲点播只把这一首放进当前列表（{dlg._sess_keys}）")
# 右上角「播放」→ 整单入列后再验曲终续播
dlg.btn_pl_play_all.click()
settle(dlg)
reset_calls()
dlg.mw.adapter.fire_online_finished()
settle(dlg)
ck(dlg._current_song.get("id") == "s2",
   f"R50. 歌单「播放」后曲终自动续播下一首（现 {dlg._current_song.get('id')}）")

# 翻页 / 换分类 → 当前列表与列表解耦 → 会话不中断
reset_calls()
dlg._pl_page = 2
dlg._pl_load_list()                 # 真实入口：翻页时先 `_pl_drop_session()` 再发请求
pump(0.1)
dlg._on_pl_list_done(dlg._pllist_token, {"total": 1754, "page": 2, "limit": 30,
                                         "list": [{"id": "p9", "name": "另一页的歌单"}]})
pump(0.1)
reset_calls()
dlg._on_online_finished()
settle(dlg)
ck(dlg._fav_session is True and dlg._sess_source == "current",
   f"R51. 翻页/换分类不影响当前列表续播（{dlg._sess_source!r}）")
# 结束的"原因"由 `_pl_drop_session` 给出。真实路径里它紧接着会被"正在加载歌单…"覆盖
# （那是下一件事的状态，正常），所以这里直接验那句话本身。
dlg._sess_source = "playlist"
dlg._fav_session = True
dlg.lbl_status.setText("x")
dlg._pl_drop_session()
ck("续播已停止" in dlg.lbl_status.text() and dlg._sess_source == "" and not dlg._fav_session,
   f"R52. 换列表时给出「续播已停止」的原因（{dlg.lbl_status.text()!r}）")

# ---- 排序按钮"平台给几个就画几个"（§2026-09-23 第 4 轮） ----
dlg._on_pl_tags_done(dlg._pltags_token,
                     {"groups": PL_TAGS["groups"], "sorts": [{"id": "hot", "name": "最热"}]})
pump(0.1)
ck(len(dlg._pl_sort_btns) == 1 and dlg._pl_sort == "hot",
   f"R53. 平台只声明一个排序时只画一个按钮（网易就是这样，{len(dlg._pl_sort_btns)} 个）")
_KG_SORTS = [{"id": "5", "name": "推荐"}, {"id": "6", "name": "最热"}, {"id": "7", "name": "最新"},
             {"id": "3", "name": "热藏"}, {"id": "8", "name": "飙升"}]
dlg._on_pl_tags_done(dlg._pltags_token, {"groups": PL_TAGS["groups"], "sorts": _KG_SORTS})
pump(0.1)
_btxt = [b.text() for b, _s in dlg._pl_sort_btns]
_bids = [s for _b, s in dlg._pl_sort_btns]
ck(_btxt == ["推荐", "最热", "最新", "热藏", "飙升"] and _bids == ["5", "6", "7", "3", "8"],
   f"R54. 酷狗 5 个排序：名字与取值都对齐洛雪（{_btxt} / {_bids}）")
ck(dlg._pl_sort == "5", f"R55. 排序默认取第一项「推荐」（{dlg._pl_sort}）")
ck(dlg._pl_sorts == _KG_SORTS, "R56. `sorts` 表就是平台声明的那份（界面不自己编）")
# 5 个按钮 + 分类按钮 + 平台下拉要能在第二行里放得下（用户："放置缺少的这三个按钮空间应该够"）
_right = dlg._pl_filter_row                   # 第二行那个容器
_last = dlg._pl_sort_btns[-1][0]
_x = _last.mapTo(_right, _last.rect().bottomRight()).x()
ck(_x <= _right.width(),
   f"R57. 5 个排序按钮放进第二行（最右 {_x} ≤ 页宽 {_right.width()}）")

# ---- 抽屉按钮要能显示 4 个完整汉字（用户第 4 轮第 1 条；第五轮改成抽屉按钮） ----
_fm = dlg.btn_pl_cat.fontMetrics()
_w4 = max(_fm.horizontalAdvance(s) for s in ("热门推荐", "热门歌单"))
ck(dlg.btn_pl_cat.width() > _w4 + 14,
   f"R58. 分类按钮容得下 4 个完整汉字（宽 {dlg.btn_pl_cat.width()} > 4 字 {_w4} + 14）")
ck(dlg.btn_pl_cat.minimumWidth() > _w4,
   "R59. 而且写进了 minimumWidth（换字体/换文案后也不会又切掉）")

# ---- 进程内缓存（用户第 4 轮第 3 条："榜单列表应能缓存……软件关闭清空"） ----
ck(dlg._mem_cache == {} or isinstance(dlg._mem_cache, dict),
   f"R60. 缓存是**进程内字典**（不放配置、退出即清空），当前 {len(dlg._mem_cache)} 条")
# 前置：把排行榜左栏喂回 3 张榜（前面几段来回切页签/换平台，探针里桩不会自动补数据）
dlg._on_boards_done(dlg._boards_token, [{"id": "93", "name": "飙升榜"},
                                        {"id": "16", "name": "热歌榜"}])
pump(0.05)
ck(dlg.chart_board_list.count() == 2, f"R60b. 左栏就绪（{dlg.chart_board_list.count()} 张榜）")
# 切走再切回：左栏应当还在（不该被清空）
_before = dlg.chart_board_list.count()
dlg.tab_bar.setCurrentIndex(dlg._page_index("search"))
pump(0.05)
dlg.tab_bar.setCurrentIndex(dlg._page_index("chart"))
pump(0.1)
ck(dlg.chart_board_list.count() == _before,
   f"R60c. 切走再切回排行榜，左栏还在（{dlg.chart_board_list.count()} / 原 {_before}）—— 不白清一次")
dlg._mem_cache.clear()
reset_calls()
dlg._chart_source = "kg"
for _row in (0, 1, 0):
    dlg._chart_board = ""
    dlg.chart_board_list.setCurrentRow(_row)
    dlg._on_board_clicked(dlg.chart_board_list.item(_row))
    pump(0.05)
    dlg._on_chart_done(dlg._chart_token, songs(2, platform="kg"))   # 结果回来（同时写缓存）
ck(len(calls_of("chart")) == 2,
   f"R61. 点回上面的榜**命中缓存不再发请求**（共发起 {len(calls_of('chart'))} 次，"
   f"左栏 {dlg.chart_board_list.count()} 张榜）")
ck(dlg._mem_get(("chart", "kg", "93")) is not None, "R62. 榜单的歌确实进了缓存")
dlg._mem_cache.clear()
for _i in range(om._MEM_CACHE_MAX + 5):
    dlg._mem_put(("t", _i), _i)
ck(len(dlg._mem_cache) == om._MEM_CACHE_MAX and dlg._mem_get(("t", 0)) is None,
   f"R63. 缓存有上限、超出按先进先出淘汰（{len(dlg._mem_cache)} ≤ {om._MEM_CACHE_MAX}）")
dlg._mem_cache.clear()

# ---- 平台不给总数（酷狗那条列表接口就没有 total）：乐观翻页 ----
dlg._pl_page = 1
dlg._on_pl_list_done(dlg._pllist_token,
                     {"page": 1, "limit": 20,
                      "list": [{"id": "k%d" % i, "name": "酷狗歌单%d" % i} for i in range(20)]})
pump(0.05)
ck(dlg._pl_pages == 2 and dlg.btn_pl_next.isEnabled(),
   f"R64. 平台不给总数时按「本页满 = 后面还有」乐观翻页（页数 {dlg._pl_pages}）")
dlg._pl_page = 2
dlg._on_pl_list_done(dlg._pllist_token, {"page": 2, "limit": 20, "list": []})
pump(0.05)
ck(dlg._pl_pages == 1 and "没有更多歌单" in dlg.lbl_status.text(),
   f"R65. 翻到空页 → 把乐观那一页收回来（页数 {dlg._pl_pages}，{dlg.lbl_status.text()!r}）")

# ---- §2026-11-08：每页条数按网格视口算「整行整列」，窗口缩放后自动重排 ----
print("\n[R+] 每页条数按窗口尺寸实时计算", flush=True)
dlg.tab_bar.setCurrentIndex(dlg._page_index("playlist"))   # 网格得真的显示出来才有视口尺寸
pump(0.15)
_vp = dlg.pl_grid.viewport()
_sp = max(0, dlg.pl_grid.spacing())
_cols = max(1, _vp.width() // (om._PL_CELL_W + _sp))
_rows = max(1, min(max(1, _vp.height() // (om._PL_CELL_H + _sp)), om._PL_PAGE_MAX // _cols))
ck(dlg._pl_page_size() == _cols * _rows,
   f"R66. 每页条数 = 列 × 行（视口 {_vp.width()}×{_vp.height()} → {_cols}×{_rows}"
   f" = {_cols * _rows}，实际 {dlg._pl_page_size()}）")
ck(dlg._pl_page_size() % _cols == 0 and dlg._pl_page_size() <= om._PL_PAGE_MAX,
   f"R67. 每页条数是列数的整数倍（{dlg._pl_page_size()} % {_cols} = "
   f"{dlg._pl_page_size() % _cols}）且不超过上限 {om._PL_PAGE_MAX}")

reset_calls()
dlg._pl_page = 1
dlg._pl_kind = "browse"
dlg._mem_cache.clear()              # 别命中前面几段留下的同 key 结果
dlg._pl_load_list()
pump(0.05)
_pll = calls_of("pllist")
ck(_pll and _pll[-1].get("limit") == dlg._pl_page_size(),
   f"R68. 列表请求把 `limit` 一起发给桥接（{_pll[-1] if _pll else None}）")

_old_limit = dlg._pl_limit
_old_page = 2
dlg._pl_page = _old_page
dlg._on_pl_list_done(dlg._pllist_token,
                     {"total": 400, "page": _old_page, "limit": _old_limit,
                      "list": [{"id": "z%d" % i, "name": "缩放前的歌单%d" % i}
                               for i in range(_old_limit)]})
pump(0.05)
reset_calls()
dlg.resize(900, 700)                 # 变大 → 列/行都变
pump(0.5)                            # 等过防抖（260ms）
_new_limit = dlg._pl_limit
_vp2 = dlg.pl_grid.viewport()
_cols2 = max(1, _vp2.width() // (om._PL_CELL_W + _sp))
ck(_new_limit != _old_limit and _new_limit % _cols2 == 0,
   f"R69. 窗口变大 → 每页条数重算（{_old_limit} → {_new_limit}，新列数 {_cols2}）")
_after = calls_of("pllist")
ck(_after and _after[-1].get("limit") == _new_limit
   and _after[-1].get("page") == dlg._pl_page,
   f"R70. 自动按新条数重拉（{_after[-1] if _after else None}）")
ck(dlg._pl_page == ((_old_page - 1) * _old_limit) // _new_limit + 1,
   f"R71. 页码按「换尺寸前这一页的第一张」反推（{_old_page} → {dlg._pl_page}）")

# 用户实测"还是 20 个"的那种时序：请求发出后抽屉才展开完（视口变宽），旧条数的结果回来了
reset_calls()
_cur = dlg._pl_page_size()
dlg._pl_req_limit = _old_limit       # 装作这一页是按旧条数发的
dlg._pl_limit = _old_limit
dlg._pl_fixed = False
dlg._on_pl_list_done(dlg._pllist_token,
                     {"total": 400, "page": dlg._pl_page, "limit": _old_limit,
                      "list": [{"id": "s%d" % i, "name": "旧条数歌单%d" % i}
                               for i in range(_old_limit)]})
pump(0.05)
_fix = calls_of("pllist")
ck(_cur != _old_limit and _fix and _fix[-1].get("limit") == _cur,
   f"R72. 响应回来发现视口已变宽 → 按当前条数自动重拉（{_old_limit} → {_cur}，"
   f"{_fix[-1] if _fix else None}）")
ck(dlg._pl_limit == _cur and dlg._pl_fixed,
   f"R73. 自愈后 `_pl_limit` 跟到当前视口（{dlg._pl_limit}），且只自愈一次（防循环）")

dlg.resize(560, 620)                 # 还原，别影响后面几段
pump(0.5)
reset_calls()

dlg._end_fav_session()
dlg.tab_bar.setCurrentIndex(dlg._page_index("search"))
pump(0.05)

# ---------------------------------------------------------------- S 解耦
print("\n[S] 「歌曲/歌单」解耦（§2026-11-07 第四轮：搜索页只管搜歌）", flush=True)

ck(not hasattr(dlg, "btn_search_mode"), "S1. 搜索页的「歌曲/歌单」切换按钮已删除")
ck(not hasattr(dlg, "_on_toggle_search_mode"), "S2. 对应的切换槽函数一并删除")
ck(not hasattr(om, "_SEARCH_MODE_PLAYLIST"),
   "S3. `_SEARCH_MODE_PLAYLIST` 常量已移除（只留 `_SEARCH_MODE_SONG`）")
ck(hasattr(om, "_SEARCH_MODE_SONG"), "S4. 仍保留 `_SEARCH_MODE_SONG`（兼容旧判定）")
ck(hasattr(dlg, "edit_pl_search") and hasattr(dlg, "btn_pl_search")
   and hasattr(dlg, "btn_pl_back"),
   "S5. 歌单搜索搬进「歌单」页自己的搜索行（搜索框 / 搜索 / 后退）")
ck(hasattr(dlg, "btn_artist_search"),
   "S6. 歌手列表搜索栏右侧有「搜索」按钮（用户第 1 条后半句）")

# 搜索页只发搜歌请求（不会误发 plsearch）
dlg.tab_bar.setCurrentIndex(dlg._page_index("search"))
pump(0.1)
dlg.edit_kw.setText("青花瓷")
reset_calls()
dlg.btn_search.click()
pump(0.1)
ck(bool(calls_of("search")) and not calls_of("plsearch"),
   f"S7. ⭐ 搜索页「搜索」只发 `search`，不再有歌单分支（{_StubWorker.calls}）")
dlg.edit_kw.setText("")
dlg.list.clear()
dlg._search_songs = []
dlg._nav_stack = []
dlg._sync_search_extra_ui()
pump(0.05)

# ---------------------------------------------------------------- T 第 5 轮（用户 8 条）
print("\n[T] 下拉宽度/选中色/图标/切换按钮底色/收藏时长"
      "（§2026-09-23 第 5 轮）", flush=True)

# 用户第 1、2 条：四个列表的选中行背景要画出来。
# 根因（第 5 轮）：QSS 里 `QLabel#rowSub { color:{c['sub']} }` 漏了 `.name()`，
# 插值出 `PySide6.QtGui.QColor.fromRgbF(...)` —— **非法 CSS 颜色**，Qt 解析到它就把
# 后面整段丢掉（紧跟着的就是 `QListWidget::item:selected`）→ 选中色全没了。
_qss = dlg.styleSheet()
ck("QColor.fromRgbF" not in _qss and "PySide6.QtGui.QColor" not in _qss,
   "T1. QSS 里没有「裸 QColor」插值（第 5 轮根因：非法色值会废掉它**后面整段**规则）")
ck("QListWidget::item:selected" in _qss,
   "T2. 选中行规则仍在样式表里（没被前面某段吞掉）")

dlg.list.clear()
dlg._populate_song_list(dlg.list, songs(3, platform="kw"))
pump(0.15)
dlg.list.setCurrentRow(1)
pump(0.2)
# 期望色不看"当前是哪套主题"（本段前面 [H]/[N] 切过主题，`dlg.dark` 与
# `mw.dark_mode` 这时可能不一致）—— 两套 row_sel 都算出来，命中任一套即算对。
_d0, _d1 = dlg.mw.dark_mode, dlg.dark
dlg.mw.dark_mode = True
_sel_set = {dlg._theme_colors()["row_sel"].name()}
dlg.mw.dark_mode = False
_sel_set.add(dlg._theme_colors()["row_sel"].name())
dlg.mw.dark_mode, dlg.dark = _d0, _d1
_im = dlg.list.grab().toImage()
_r = dlg.list.visualItemRect(dlg.list.item(1))
_px = _im.pixelColor(min(250, _im.width() - 30), _r.y() + _r.height() // 2).name()
ck(_px in _sel_set,
   f"T3. 选中行的背景**真的画出来**了（像素 {_px} ∈ row_sel {sorted(_sel_set)}）")
_r0 = dlg.list.visualItemRect(dlg.list.item(0))
_px0 = _im.pixelColor(min(250, _im.width() - 30), _r0.y() + _r0.height() // 2).name()
ck(_px0 not in _sel_set,
   f"T4. 没选中的那一行**不是**选中色（{_px0} ∉ {sorted(_sel_set)}）"
   "—— 选中是「看得见的差别」")

# 用户第 2 条：「歌单」页**左栏**（歌单名，纯文本行）选中项在亮色下是白字、看不清。
# 第四轮起左栏变成封面网格，选中底由 `QListWidget#plGrid::item:selected` 给。
dlg.tab_bar.setCurrentIndex(dlg._page_index("playlist"))
pump(0.15)
dlg._pl_render_grid([{"id": str(_i), "name": "歌单名 %d" % _i, "author": "某人"}
                     for _i in range(3)])
pump(0.15)
dlg.pl_grid.setCurrentRow(0)
pump(0.2)
_im2 = dlg._pl_filter_row.parent().grab().toImage()
_rp = dlg.pl_grid.visualItemRect(dlg.pl_grid.item(0))
_off = dlg.pl_grid.mapTo(dlg._pl_filter_row.parent(), _rp.topLeft())
_pxp = _im2.pixelColor(max(1, _off.x() + 2),
                       _off.y() + _rp.height() // 2).name()
ck(_pxp in _sel_set,
   f"T4b. 「歌单」页网格选中卡也画了选中底（像素 {_pxp} ∈ {sorted(_sel_set)}）"
   "—— 用户第 2 条（亮色白字看不见）的根因同为那条被废掉的规则")
dlg.tab_bar.setCurrentIndex(dlg._page_index("search"))
pump(0.1)

# §2026-11-09（用户）：搜索按钮浮进输入框内部右端（「伴奏」已删除）
ck(dlg.btn_search.parent() is dlg.edit_kw,
   "T5. 搜索按钮的父控件是**输入框本身**（不再占搜索栏那一行）")

# 用户第 5、6 条：搜索 / 返回 都用上了图标资产。
ck(not dlg.btn_search.icon().isNull() and not dlg.btn_back.icon().isNull(),
   "T6. 「搜索」「返回」都是**图标按钮**（`bx_search` / `arrow_back_up`）")
ck(("btn_search", "bx_search", True) in om.OnlineMusicDialog._ICON_BTNS
   and ("btn_back", "arrow_back_up", True) in om.OnlineMusicDialog._ICON_BTNS,
   "T7. 两个图标按钮都登记进 `_ICON_BTNS`（切主题才会换黑白变体）")

# 用户第 7 条：「歌曲/歌单」切换按钮不给底色 —— 第四轮起该按钮**整体取消**
# （搜歌与搜歌单解耦，见 [S]），这条随之退休。
ck("searchModeBtn" not in _qss,
   "T8. 样式表里已经没有 `#searchModeBtn`（切换按钮在第四轮被删除）")

# 用户第 8 条：收藏要能显示时长（老条目缺时长时，听过一次补回来）。
fav.clear()
fav.add({"platform": "kg", "id": "new1", "name": "新收藏", "artist": "a",
         "album": "", "duration": 195000, "qualitys": ["320k"], "extra": {}}, "kg")
ck(fav.all_items()[0].get("duration") == 195000,
   "T9. **加入收藏时时长一并存下**（用户第 8 条前半句）")

fav.clear()
fav.add({"platform": "kw", "id": "old1", "name": "老收藏", "artist": "a",
         "album": "", "duration": 0, "qualitys": ["128k"], "extra": {}}, "kw")
ck(fav.all_items()[0].get("duration") == 0, "T10. 造一条「老收藏」（duration=0，早期入库）")
dlg._fav_keys = fav.keys()
dlg._refresh_fav_list()
pump(0.1)
_row = dlg.fav_list.item(0).data(om._ROLE_ROW)
_durs = [w.text() for w in _row.findChildren(_QLabel) if w.objectName() == "rowDur"]
ck(_durs == ["--:--"], f"T11. 缺时长时如实显示 `--:--`（{_durs}）")

dlg._current_song = {"platform": "kw", "id": "old1", "name": "老收藏"}
dlg._fav_dur_fixed.clear()
dlg._fav_heal_duration(0)          # 拿不到时长 → 不许写
ck(fav.all_items()[0].get("duration") == 0, "T12. 引擎没报时长 → **不写**（不编造）")
dlg._fav_heal_duration(213000)     # 起播校验通过时报回真实时长
pump(0.1)
ck(fav.all_items()[0].get("duration") == 213000,
   "T13. 听过一次 → **时长补回收藏**（用户第 8 条：收藏的歌曲要能显示时长）")
_row = dlg.fav_list.item(0).data(om._ROLE_ROW)
_durs = [w.text() for w in _row.findChildren(_QLabel) if w.objectName() == "rowDur"]
ck(_durs == ["03:33"], f"T14. 那一行**立刻**显示时长（{_durs}）")
# 用户 2026-11-11："我的收藏全是 0 秒" —— 本地收藏存的是秒，显示必须折算成毫秒
ck(om._dur_ms_of_song({"platform": "local", "duration": 240}) == 240000,
   "T14b. 本地收藏时长按秒→毫秒折算（240 → 04:00）")
ck(om._fmt_dur(om._dur_ms_of_song({"platform": "wy", "duration": 270888})) == "04:31",
   "T14c. 在线收藏时长不重复折算（270888ms → 04:31）")
fav.set_duration("kw:old1", 999000)
ck(fav.all_items()[0].get("duration") == 213000,
   "T15. 已有真实时长的条目**不会被改写**（只补 0）")

fav.clear()
dlg._refresh_fav_list()
pump(0.05)

# ---------------------------------------------------------------- U 第 6 轮（用户 3 条）
print("\n[U] 返回历史 / 搜索按钮浮层 / 删除下载按钮（§2026-09-23 第 6 轮 + 2026-11-09）", flush=True)

# ---- §2026-11-09：「伴奏」删除，搜索按钮浮在输入框内部右端 ----
ck(not hasattr(dlg, "cb_inst"), "U1. 「伴奏」勾选项已删除")
ck(dlg.btn_search.parent() is dlg.edit_kw,
   "U2. 搜索按钮是**输入框的子控件**（浮在框内）")
dlg._layout_search_btn()
_bx = dlg.btn_search.x()
ck(_bx > dlg.edit_kw.width() // 2
   and _bx + dlg.btn_search.width() <= dlg.edit_kw.width(),
   f"U3. 它贴在输入框**右端**且在框内（x={_bx}，按钮宽 "
   f"{dlg.btn_search.width()}，框宽 {dlg.edit_kw.width()}）")
ck(dlg.edit_kw.textMargins().right() >= dlg.btn_search.width(),
   f"U3b. 输入框右边留了不小于按钮宽度的**文字内边距**"
   f"（{dlg.edit_kw.textMargins().right()} ≥ {dlg.btn_search.width()}）—— 文字不会被压住")

# ---- 搜索栏顺序 = 搜索 < 返回（歌曲/歌单 按钮已在第四轮取消） ----
_bx_s = dlg.btn_search.mapTo(dlg, dlg.btn_search.rect().topLeft()).x()
_bx_b = dlg.btn_back.mapTo(dlg, dlg.btn_back.rect().topLeft()).x()
ck(_bx_s < _bx_b,
   f"U4. 搜索栏顺序：搜索({_bx_s}) < 返回({_bx_b})")

# ---- 用户第 1 条：历史栈 ----
dlg._nav_stack = []
dlg._search_mode = om._SEARCH_MODE_SONG
dlg._search_drill = None
dlg._last_keyword = ""
dlg._search_songs = []
dlg._sync_search_extra_ui()
ck(dlg.btn_back.isVisible() and not dlg.btn_back.isEnabled(),
   "U5. **没有记录时「返回」是灰的**（可见但不可点）")

dlg.edit_kw.setText("AAA")
reset_calls()
dlg._on_search()
pump(0.05)
ck(len(calls_of("search")) == 1, "U6. 发起第一次搜索（AAA）")
SONGS_A = songs(3, platform="kw")
dlg._on_search_done(dlg._search_token, SONGS_A)
pump(0.1)
ck(not dlg.btn_back.isEnabled(),
   "U7. 第一次搜索后**仍无可返回**（它前面没有任何一屏）→ 返回保持灰")

dlg.edit_kw.setText("BBB")
reset_calls()
dlg._on_search()
pump(0.05)
ck(dlg.btn_back.isEnabled(), "U8. 第二次搜索后「返回」变**可用**")
SONGS_B = songs(2, platform="kg")
dlg._on_search_done(dlg._search_token, SONGS_B)
pump(0.1)
ck(dlg.list.count() == 2, f"U9. 当前显示 B 的结果（{dlg.list.count()} 首）")
_snap_songs = dlg._nav_stack[-1].get("songs") or []
ck(bool(_snap_songs) and _snap_songs[0] is SONGS_A[0],
   "U10. 历史栈里存的是**同一批歌曲对象**（引用，不深拷贝）"
   "→ 多一层几乎不占内存（用户问的「占用不大」就是这条）")

reset_calls()
dlg._on_search_back()
pump(0.1)
ck(not calls_of("search"),
   "U11. 「返回」**不联网**（0 次搜索请求）—— 结果直接从内存里还原")
ck(dlg.edit_kw.text() == "AAA" and dlg._last_keyword == "AAA",
   f"U12. 搜索框与「当前关键词」都回到上一次（{dlg.edit_kw.text()!r}）")
ck(dlg.list.count() == 3 and dlg.list.item(0).data(Qt.UserRole).get("id") == "s1",
   f"U13. 列表换回 A 的 3 首（{dlg.list.count()}）")
ck(not dlg.btn_back.isEnabled(), "U14. 退到底 → 「返回」又变回灰的")

# 翻页也进历史（返回＝上一页）
dlg._nav_stack = []
dlg._search_source = "kw"
dlg._last_keyword = "PAGE"
dlg._page = 1
dlg._search_songs = songs(20, platform="kw")
dlg._on_search(page=2)
pump(0.05)
ck(len(dlg._nav_stack) == 1 and dlg._nav_stack[-1].get("page") == 1,
   f"U15. 翻页也进历史 → 「返回」等于回上一页（栈里记的是第 1 页）")

# 栈深有上限
dlg._nav_stack = []
for _i in range(om._NAV_STACK_MAX + 5):
    dlg._last_keyword = "K%d" % _i
    dlg._page = 1
    dlg._search_songs = []
    dlg._nav_push()
ck(len(dlg._nav_stack) == om._NAV_STACK_MAX,
   f"U16. 历史栈有上限，不会无限涨（{len(dlg._nav_stack)} = _NAV_STACK_MAX）")

# 歌单搜索的「返回」历史由 [R] 段（R42b~R42e）覆盖 —— 第四轮起歌单页自带一套
# `_pl_nav`，与搜索页的 `_nav_stack` 互不相干。
dlg._nav_stack = []
dlg._search_mode = om._SEARCH_MODE_SONG
dlg._sync_search_extra_ui()
ck(not dlg.btn_back.isEnabled(), "U26. 退无可退 → 「返回」变灰")

# 灰态图标确实是"另画的一张"
_ic_on = dlg._icon("arrow_go_back_fill", main=True)
_ic_off = dlg._grayed_icon(_ic_on)
ck(not _ic_off.isNull()
   and bytes(_ic_off.pixmap(16, 16).toImage().constBits())
   != bytes(_ic_on.pixmap(16, 16).toImage().constBits()),
   "U27. 禁用态是**重新画的灰度图标**（QSS 改不动 PNG 的明暗）")

# ---- 用户第 3 条：右下角「下载」按钮已删除 ----
for _attr in ("btn_download", "_on_download_btn"):
    ck(not hasattr(dlg, _attr), f"U28-{_attr}. 右下角的下载按钮/回调已删除")
_pager_btns = [dlg.btn_first_page, dlg.btn_prev_page, dlg.btn_next_page] + list(dlg._page_btns)
ck(all(b is not None for b in _pager_btns) and not hasattr(dlg, "btn_download"),
   "U29. 翻页行只剩「第一页/上一页/页码/下一页」，右下角空出来了")

# 还原成"歌曲模式 + 干净历史"，免得影响后面的收尾
dlg._nav_stack = []
dlg._search_mode = om._SEARCH_MODE_SONG
dlg._search_drill = None
dlg._search_songs = []
dlg.list.clear()
dlg._sync_search_extra_ui()
pump(0.05)

# ---------------------------------------------------------------- V 窗口控制按钮（第 7 轮）
print("\n[V] 在线音乐窗的 —/□/× **真画出图标**（§8.126，第 7 轮）", flush=True)
# 根因回顾：本窗有一条窗口级的 `QToolButton { padding:5px 12px }`（AVPlayer 遗留），
# 而 `#tileCtrl` 只声明了颜色/边框、**没声明 padding** —— 于是 22×22 的窗口按钮被塞进
# 12px 的左右内边距，内容区宽度 22−24 < 0，Qt **干脆不画图标**（按钮只剩一个圆角框）。
# 用户看到的就是"右上角的 × 一片空，像颜色反了"。图标本身一直是好的，所以只查
# `btn.icon()` 是抓不到的 —— 必须查**渲染出来的按钮里有没有图标像素**。
_qss2 = dlg.styleSheet()
_tile = _qss2.split("#tileCtrl", 1)[1][:220] if "#tileCtrl" in _qss2 else ""
ck("#tileCtrl" in _qss2 and "padding:0px" in _tile,
   "V1. `#tileCtrl` 显式声明了 `padding:0px`（不再被泛 `QToolButton` 的内边距挤掉）")


def _glyph_px(theme_dark):
    """切到指定主题，抓整窗后量关闭按钮区域：返回 (底色, 离底色最远的像素)。"""
    _bak = dlg.mw.dark_mode
    dlg.mw.dark_mode = bool(theme_dark)
    dlg._apply_theme()
    pump(0.2)
    im = dlg.grab().toImage()
    b = dlg.btn_close
    p = b.mapTo(dlg, b.rect().topLeft())
    cnt = {}
    for y in range(p.y(), p.y() + b.height()):
        for x in range(p.x(), p.x() + b.width()):
            c = im.pixelColor(x, y)
            k = (c.red(), c.green(), c.blue())
            cnt[k] = cnt.get(k, 0) + 1
    _bg = max(cnt, key=cnt.get)
    _far = max(cnt, key=lambda k: abs(sum(k) / 3 - sum(_bg) / 3))
    dlg.mw.dark_mode = _bak
    dlg._apply_theme()
    pump(0.1)
    return _bg, _far


_bg_l, _far_l = _glyph_px(False)
_bg_d, _far_d = _glyph_px(True)
ck(sum(_far_l) / 3 < 90,
   f"V2. 亮模式：关闭按钮里画出了**深色**的 ×（底 {_bg_l} → 图形 {_far_l}）")
ck(sum(_far_d) / 3 > 180,
   f"V3. 暗模式：关闭按钮里画出了**浅色**的 ×（底 {_bg_d} → 图形 {_far_d}）")
# 与用户说的那套映射逐字对齐（window_x_black → 亮、window_x_white → 暗）
from utils import _icon_path as _ipath                              # noqa: E402
ck(_ipath("", "window_x", False).endswith("window_x_black.png")
   and _ipath("", "window_x", True).endswith("window_x_white.png"),
   "V4. 映射就是用户说的那套：window_x_black → 亮模式、window_x_white → 暗模式")

# ---------------------------------------------------------------- W 第五轮
print("\n[W] 单击选中/双击进入 · 分类抽屉 · 详情三按钮 · 「我的列表」合并"
      "（§2026-11-07 第五轮）", flush=True)

# ---- W1 单击只选中（状态栏显示歌单信息），双击才进详情 ----
dlg.tab_bar.setCurrentIndex(dlg._page_index("playlist"))
pump(0.1)
dlg._pl_render_grid([{"id": "w1", "name": "周杰伦精选", "author": "阿杰",
                      "song_count": 42, "play_count": "9.9万"}])
pump(0.1)
dlg._pl_playlist = ""
dlg._pl_view = "grid"
dlg.pl_stack.setCurrentIndex(0)
_it = dlg.pl_grid.item(0)
reset_calls()
dlg.pl_grid.itemClicked.emit(_it)
pump(0.05)
ck(dlg._pl_view == "grid" and not calls_of("plsongs"),
   f"W1. 单击卡片**不进详情**、也不发请求（view={dlg._pl_view}）")
ck("周杰伦精选" in dlg.lbl_status.text()
   and "作者：阿杰" in dlg.lbl_status.text()
   and "42 首" in dlg.lbl_status.text()
   and "9.9万" not in dlg.lbl_status.text()
   and "双击进入歌单" not in dlg.lbl_status.text(),
   f"W2. 单击 → 状态栏只显示名称/作者/首数（{dlg.lbl_status.text()!r}）")

reset_calls()
dlg.pl_grid.itemDoubleClicked.emit(_it)
pump(0.05)
ck(dlg._pl_view == "songs" and len(calls_of("plsongs")) == 1,
   f"W3. 双击卡片 → 进详情并取歌（{calls_of('plsongs')}）")
ck(not dlg._pl_filter_row.isVisible(),
   "W4. 进歌单后上一行（分类/排序/平台）隐藏")
dlg._on_pl_back()
pump(0.05)
ck(dlg._pl_view == "grid" and dlg._pl_filter_row.isVisible(),
   "W5. 「返回」回到歌单列表，分类/排序/平台行重新出现")
reset_calls()
dlg.pl_grid.itemDoubleClicked.emit(dlg.pl_grid.item(0))
pump(0.05)
ck(dlg._pl_view == "songs" and len(calls_of("plsongs")) == 1,
   f"W5b. 返回后再双击**同一个**歌单仍能进入（2026-11-08 修复的回归，{calls_of('plsongs')}）")
dlg._on_pl_back()
pump(0.05)

# ---- W2 分类抽屉：点开 → 弹层可见 → 选中后收起 ----
# §8.293（用户）：分类按钮文字右侧带下拉箭头，抽屉打开时箭头翻成朝上
from PySide6.QtGui import QIcon as _IconW                          # noqa: E402
dlg._pl_cat_popup.hide()
pump(0.05)
_W_DARK = bool(getattr(dlg, "dark", True))


def _arrow_img():
    return dlg.btn_pl_cat.icon().pixmap(10, 10).toImage()


_ICON_DOWN = _IconW(_ipath("", "chevron_down", _W_DARK)).pixmap(10, 10).toImage()
_ICON_UP = _IconW(_ipath("", "chevron_up", _W_DARK)).pixmap(10, 10).toImage()
ck(dlg.btn_pl_cat.layoutDirection() == Qt.RightToLeft
   and dlg.btn_pl_cat.iconSize().width() == 10
   and dlg.btn_pl_cat.iconSize().height() == 10,
   "W7g. 分类按钮的箭头排在文字右侧（RTL + 10×10）")
ck(_arrow_img() == _ICON_DOWN, "W7h. 抽屉收起时箭头朝下（chevron_down）")
dlg._on_pl_tags_done(dlg._pltags_token, PL_TAGS)
pump(0.1)
dlg._on_pl_cat_open()
pump(0.1)
ck(_arrow_img() == _ICON_UP, "W7i. 抽屉弹出时箭头换成 chevron_up")
dlg._pl_cat_popup.hide()
pump(0.05)
ck(_arrow_img() == _ICON_DOWN, "W7j. 收起（含点外面）后箭头翻回朝下")
dlg._on_pl_cat_open()
pump(0.1)
ck(dlg._pl_cat_popup.isVisible(), "W6. 点分类按钮 → 抽屉弹出（Qt.Popup）")
_inner = dlg._pl_cat_scroll.widget()
ck(dlg._pl_cat_popup.width() >= _inner.sizeHint().width() + 20
   and dlg._pl_cat_popup.height() >= _inner.sizeHint().height() + 18,
   f"W7. 抽屉按内容撑开、不再截断（弹层 {dlg._pl_cat_popup.width()}×"
   f"{dlg._pl_cat_popup.height()} / 内容 {_inner.sizeHint().width()}×"
   f"{_inner.sizeHint().height()}）")
ck(dlg.btn_pl_cat.focusPolicy() == Qt.NoFocus
   and all(b.focusPolicy() == Qt.NoFocus for b, _g, _t in dlg._pl_cat_widgets),
   "W7b. 分类按钮与 chip 都不接受焦点（两端半圆与中间之间不再出现虚线缝隙）")

# ---- 2026-11-08 第七轮：分类 chip 每满 8 个换行（抽屉收窄、高度随内容增长） ----
_BIG = [{"id": f"x{i}", "name": f"语种{i}"} for i in range(1, 21)]
dlg._pl_groups = list(PL_TAGS["groups"]) + [{"name": "语种", "list": _BIG}]
dlg._pl_rebuild_cat_popup()
pump(0.05)
_line_counts = []
for _i in range(dlg._pl_cat_body.count()):
    _row = dlg._pl_cat_body.itemAt(_i).widget()
    if _row is None or _row.layout() is None or _row.layout().count() < 2:
        continue
    _col = _row.layout().itemAt(1).layout()
    if _col is None:
        continue
    _cnts = []
    for _j in range(_col.count()):
        _line = _col.itemAt(_j).layout()
        _cnts.append(sum(1 for _k in range(_line.count())
                         if _line.itemAt(_k).widget() is not None))
    _line_counts.append(_cnts)
ck(bool(_line_counts) and all(n <= 8 for cnts in _line_counts for n in cnts),
   f"W7c. 每个分组每行最多 8 个 chip（{_line_counts}）")
ck(_line_counts and _line_counts[-1] == [8, 8, 4],
   f"W7d. 20 个 chip 的分组 → 8 / 8 / 4 三行（{_line_counts[-1] if _line_counts else None}）")
dlg._on_pl_cat_open()
pump(0.1)
ck(dlg._pl_cat_popup.width() <= 760,
   f"W7e. 抽屉宽度收敛、不再接近屏幕边缘（{dlg._pl_cat_popup.width()}px）")
dlg._pl_cat_popup.hide()
dlg._pl_groups = list(PL_TAGS["groups"])
dlg._pl_rebuild_cat_popup()
pump(0.05)
_chip = None
for _b, _g, _t in dlg._pl_cat_widgets:
    if _g == "心情":
        _chip = _b
        break
ck(_chip is not None, "W8. 抽屉里按分组铺好了分类 chips（能找到「心情」组）")
reset_calls()
if _chip is not None:
    _chip.click()
pump(0.1)
ck(not dlg._pl_cat_popup.isVisible(), "W9. 选中一个分类后抽屉自动收起")
ck(dlg._pl_group == "心情" and dlg._pl_tag == "146-10000" and dlg.btn_pl_cat.text() == "伤感",
   f"W10. 选中项生效并显示在按钮上（{dlg._pl_group}/{dlg._pl_tag}/"
   f"{dlg.btn_pl_cat.text()}）")
ck(len(calls_of("pllist")) == 1 and calls_of("pllist")[0].get("tag") == "146-10000",
   f"W11. 选分类立刻重拉第 1 页（{calls_of('pllist')}）")

# ---- W3 「我的列表」：左栏 2 项 + 第三项起是歌单收藏 ----
fav.clear()
for _s in songs(2, platform="kw"):
    fav.add(_s, "kw")
plsave.clear()
plsave.save("kg", "wp1", "国风热歌", songs(3, platform="kg"), author="阿杰")
dlg._mylist_kind = "fav"
dlg._plsave_key = ""
dlg._refresh_mylist_nav()
pump(0.05)
_nav = dlg.mylist_nav
ck(_nav.count() == 4,
   f"W12. 左栏 = 我的收藏 / 历史试听 / 歌单收藏 / ＋新建列表（{_nav.count()} 项）")
ck(_nav.item(0).text().startswith("我的收藏") and _nav.item(1).text().startswith("历史试听"),
   f"W13. 前两项固定是「我的收藏」「历史试听」（{_nav.item(0).text()} / "
   f"{_nav.item(1).text()}）")
ck(_nav.item(2).text() == "国风热歌",
   f"W14. 第三项是收藏的歌单、名称 = 歌单名（{_nav.item(2).text()!r}）")
ck(dlg.mylist_nav.width() == om._MYLIST_LEFT_W,
   f"W15. 左栏宽 {om._MYLIST_LEFT_W}px（{dlg.mylist_nav.width()}）")
ck(dlg.mylist_nav.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
   and dlg.mylist_nav.textElideMode() == Qt.ElideRight,
   "W15b. 左栏不出横向滚动条，过长的名称用「...」截断（用户 2026-11-08）")

# 点歌单收藏 → 第三子页，标题 + 歌
dlg.tab_bar.setCurrentIndex(dlg._page_index("mylist"))
pump(0.05)
dlg._on_mylist_nav_clicked(_nav.item(2))
pump(0.05)
ck(dlg._mylist_stack.currentIndex() == 2,
   f"W16. 点歌单收藏 → 右栏第 3 个子页（{dlg._mylist_stack.currentIndex()}）")
ck("国风热歌" in dlg.lbl_plsave_title.text() and dlg.plsave_list.count() == 3,
   f"W17. 右栏列出这个歌单的歌（{dlg.lbl_plsave_title.text()!r} / "
   f"{dlg.plsave_list.count()} 首）")
ck(dlg._active_list() is dlg.plsave_list,
   "W18. `_active_list()` 跟着左栏选中的列表走")
ck(dlg._session_of_item(dlg.plsave_list.item(0))[0] == "plsave",
   f"W19. 歌单收藏的行认得出会话来源（{dlg._session_of_item(dlg.plsave_list.item(0))}）")

# 播放整个收藏歌单（2026-11-10：入口移到「我的列表」标题行右上角）
reset_calls()
dlg.btn_mylist_play.click()
settle(dlg)
ck(dlg.current_queue_list.currentRow() == 0 and dlg._sess_source == "current"
   and dlg._current_song is not None,
   f"W20. 「播放」清空当前列表并从第 1 首起播（来源 {dlg._sess_source!r}）")
dlg._on_stop()

# 移除这个列表（确认框走 stub）
_old_q = om.FramelessMessageBox.yes_no
om.FramelessMessageBox.yes_no = staticmethod(lambda *a, **k: True)
try:
    dlg.btn_plsave_remove.click()
    pump(0.05)
finally:
    om.FramelessMessageBox.yes_no = _old_q
ck(plsave.count() == 0 and dlg.mylist_nav.count() == 3,
   f"W21. 「移除这个列表」→ 左栏只剩收藏/历史/＋新建列表（{dlg.mylist_nav.count()} / "
   f"plsave {plsave.count()}）")

# 收藏/历史计数跟着刷新
fav.add(songs(1, platform="wy")[0], "wy")
dlg._refresh_fav_list()
pump(0.05)
ck(dlg.mylist_nav.item(0).text() == f"我的收藏（{fav.count()}）",
   f"W22. 收藏数变化 → 左栏文案同步（{dlg.mylist_nav.item(0).text()}）")

# ---------------------------------------------------------------- M 封面不能延后一首
print("\n[M] 封面上下文必须=当下点播的新曲（§8.275）", flush=True)
# 直接口径：`_current_song` 已换新，`_pending_song`/`_last_title` 仍是上一首
dlg._current_song = {"platform": "kg", "id": "new2", "name": "春不晚",
                     "artist": "新歌手", "cover": "https://x/new2.jpg",
                     "album": "", "extra": {}}
dlg._pending_song = ("kw", "old1", "320k")
dlg._last_title = "笑纳"
_ctx = dlg.current_cover_context() or {}
ck(_ctx.get("platform") == "kg" and str(_ctx.get("id")) == "new2"
   and _ctx.get("title") == "春不晚" and _ctx.get("cover") == "https://x/new2.jpg",
   f"M1. 以 `_current_song` 为准（{_ctx.get('platform')}/{_ctx.get('id')}/"
   f"{_ctx.get('title')}）")

# 端到端：本地缓存起播 → `play_audio_url()` 回调当下读上下文，必须已是新曲
_new = dict(songs(1, platform="kg")[0])
_new.update({"id": "new3", "name": "笑纳", "artist": "新歌手",
             "cover": "https://x/new3.jpg"})
set_fav([_new])
_item = dlg.fav_list.item(0)
_song = _item.data(Qt.UserRole)


class _CtxProbePlayer:
    def __init__(self):
        self.seen = []

    def play_audio_url(self, url, title="", allow_local=False, artist=""):
        self.seen.append(dict(dlg.current_cover_context() or {}))
        return True

    def set_online_loop(self, on):
        pass


_zid = dlg._active_zone().zone_id
_orig_player = dlg.mw.players.get(_zid)
_probe_player = _CtxProbePlayer()
dlg.mw.players[_zid] = _probe_player
try:
    dlg._current_song = _song
    dlg._pending_song = ("kw", "old1", "320k")
    dlg._last_title = "上一首"
    dlg._last_url = ""
    _ok = dlg._play_local_cached(_item, _song, os.path.join(TMP, "cache_new3.mp3"),
                                 _song.get("platform") or "kg")
finally:
    if _orig_player is not None:
        dlg.mw.players[_zid] = _orig_player
ck(_ok and _probe_player.seen
   and str(_probe_player.seen[0].get("id")) == "new3"
   and _probe_player.seen[0].get("title") == "笑纳",
   f"M2. 本地缓存起播当下上下文已是新曲（{_probe_player.seen[:1]}）")

# ---------------------------------------------------------------- Z 搜索框点击/双击（2026-11-23）
print("\n[Z] 搜索框：点击不弹下拉、双击正常选词、打字仍有在线联想（2026-11-23）", flush=True)
dlg.edit_kw.setText("")
dlg._hide_kw_popup()
pump(0.05)


def _kw_event(_type, _pos):
    QApplication.sendEvent(dlg.edit_kw, QMouseEvent(
        _type, _pos, dlg.edit_kw.mapToGlobal(_pos),
        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))


_kw_event(QEvent.MouseButtonPress, dlg.edit_kw.rect().center())
pump(0.05)
ck(not dlg._kw_completer.popup().isVisible(),
   "Z1. 空框点击搜索框 → 不弹任何下拉（历史搜索已删除）")

dlg.edit_kw.setText("青花瓷 周杰伦")
dlg._hide_kw_popup()
pump(0.05)
_pos = QPoint(14, dlg.edit_kw.rect().center().y())
_kw_event(QEvent.MouseButtonPress, _pos)
_kw_event(QEvent.MouseButtonDblClick, _pos)
pump(0.05)
ck(bool(dlg.edit_kw.selectedText()),
   f"Z2. 双击搜索框 → 原生选中文本（现 {dlg.edit_kw.selectedText()!r}）")
ck(not dlg._kw_completer.popup().isVisible(),
   "Z3. 双击后下拉不弹、不闪")

# 在线关联搜索保留：打字（textEdited）→ 走平台建议词
_tip_calls = []
_orig_sched = dlg._schedule_kw_tip
dlg._schedule_kw_tip = lambda: _tip_calls.append(1)
try:
    dlg.edit_kw.setText("青花瓷")
    dlg.edit_kw.textEdited.emit("青花瓷")
    # `_after_kw_typed` 是 `singleShot(0)` 里跑的，桩必须等这一轮事件循环跑完再撤
    pump(0.05)
finally:
    dlg._schedule_kw_tip = _orig_sched
ck(len(_tip_calls) == 1,
   f"Z4. 打字仍触发在线关联联想（{len(_tip_calls)} 次）")
dlg.edit_kw.setText("")
dlg._hide_kw_popup()

# ---------------------------------------------------------------- Y 状态栏页级文案（§8.297）
print("\n[Y] 各页进入时的状态栏文案", flush=True)
for _key, _txt in (("search", "搜索你想听的歌"),
                   ("playlist", "网友分享的歌单"),
                   ("chart", "各大平台排行榜"),
                   ("artist", "搜索你喜欢的歌手")):
    # `_on_page_tab_changed` 是同步的：切页当场就把页级文案写上。这里**不等事件循环**
    # 再断言 —— 之前 `pump(0.05)` 后断言，恰好撞上更早那首歌的「起播校验」定时器
    # （它会把状态栏改成「播放中：…（本地缓存…）」），测的就不只是页级文案了。
    dlg.tab_bar.setCurrentIndex(dlg._page_index(_key))
    ck(dlg.lbl_status.text() == _txt,
       f"Y1.{_key}. 进入页面 → 状态栏「{_txt}」（现 {dlg.lbl_status.text()!r}）")
    pump(0.05)

dlg.tab_bar.setCurrentIndex(dlg._page_index("mylist"))
pump(0.05)
dlg._mylist_show_current("fav")
pump(0.05)
ck(dlg.lbl_status.text() == "我的收藏：你收藏的歌曲",
   f"Y2. 我的收藏 → 状态栏文案（{dlg.lbl_status.text()!r}）")
dlg._mylist_show_current("hist")
pump(0.05)
ck(dlg.lbl_status.text().startswith("历史试听：最近 100 条"),
   f"Y3. 历史试听 → 状态栏文案（{dlg.lbl_status.text()!r}）")

# ---------------------------------------------------------------- Z 收藏混本地项（§8.308）
print("\n[Z] 收藏页本地项：时长 + 大小（不是下载按钮），且与在线项时长列对齐（§8.308）", flush=True)
_z_dir = tempfile.mkdtemp(prefix="fav_local_")
_z_path = os.path.join(_z_dir, "本地曲目.flac")
with open(_z_path, "wb") as _zf:
    _zf.write(b"\0" * (3 * 1024 * 1024))          # 3.00MB，大小列有个确定值

fav.clear()
fav.add({"platform": "kw", "id": "z1", "name": "在线曲目", "artist": "在线歌手",
         "duration": 200000, "qualitys": ["320k"]}, "kw")
fav.add({"__local__": _z_path, "name": "本地曲目", "duration": 123000}, "local")
dlg._refresh_fav_list()
pump(0.15)
ck(dlg.fav_list.count() == 2, f"Z1. 收藏里在线 + 本地各一条（{dlg.fav_list.count()}）")

_z_online = dlg.fav_list.item(0)
_z_local = dlg.fav_list.item(1)
ck(bool((_z_local.data(Qt.UserRole) or {}).get("__local__")),
   "Z2. 本地条目带 `__local__`（播放走本地分支）")
_z_lo_w = dlg.fav_list.itemWidget(_z_local)
_z_on_w = dlg.fav_list.itemWidget(_z_online)
ck(_z_lo_w is not None and _z_on_w is not None, "Z3. 两行控件都挂上了")


def _tail_labels(w):
    return [c for c in w.findChildren(_QLabel) if c.objectName() == "rowDur"]


ck(_z_local.data(om._ROLE_DL_BTN) is None,
   "Z4. 本地项**没有**下载按钮（本地文件没什么可下的）")
ck(any(c.text() == "3.00MB" for c in _tail_labels(_z_lo_w)),
   f"Z5. 本地项第三列是文件大小 3.00MB（{[c.text() for c in _tail_labels(_z_lo_w)]}）")
ck(_z_online.data(om._ROLE_DL_BTN) is not None,
   "Z6. 在线项仍有下载按钮")
ck(not any(c.text().endswith("MB") for c in _tail_labels(_z_on_w)),
   "Z7. 在线项没有大小列（只有时长 + 下载）")

_vp = dlg.fav_list.viewport()
_z_lon = next(c for c in _tail_labels(_z_on_w) if c.text() == "03:20")
_z_llo = next(c for c in _tail_labels(_z_lo_w) if c.text() == "02:03")
_z_r_on = _z_lon.mapTo(_vp, QPoint(_z_lon.width(), 0)).x()
_z_r_lo = _z_llo.mapTo(_vp, QPoint(_z_llo.width(), 0)).x()
ck(abs(_z_r_on - _z_r_lo) <= 1,
   f"Z8. 本地项/在线项的时长列右边缘对齐（{_z_r_lo} / {_z_r_on}）")

_z_tail_boxes = [c for c in _z_on_w.findChildren(QWidget)
                 if c.width() == om._ROW_TAIL_W]
ck(bool(_z_tail_boxes), f"Z9. 在线项的行尾列定宽 {om._ROW_TAIL_W}（对齐靠它）")
ck(_z_on_w.width() >= _z_lo_w.width() - 2,
   f"Z10. 两种行宽度一致（{_z_lo_w.width()} / {_z_on_w.width()}）")

# ---------------------------------------------------------------- 收尾
print("\n" + "=" * 88)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}", flush=True)
for m in FAIL:
    print("  FAIL  " + m, flush=True)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
