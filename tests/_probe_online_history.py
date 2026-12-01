# -*- coding: utf-8 -*-
r"""§8.189 在线音乐「历史」选项卡（用户 2026-09-29）。

用户原话：
> 增加"历史"选项卡，放在"收藏"的右侧，保存播放过的在线歌曲列表，100首，
> 同样有时长显示、收藏、加入列表和下载按钮。

定案（用户选）：**最新在前 · 重播置顶；双击即播、播完即停**（不参与按列表续播）。

判据分四组：
  [A] 存储层（`core/play_history.py`）：最新在前、重播置顶不重复、**上限 100 淘汰最旧**、
      重播时旧字段补位、`set_duration` 只补不覆盖、remove/clear、落盘、条目形状与收藏同构、
      **与界面用的是同一份模块对象**（防双路导入）。
  [B] 页签：标题栏 **5 个**页签、「历史」在「收藏」**右侧**；内容区 5 页；历史页的
      `_active_list()` / `_list_of()` 都指向 `history_list`。
  [C] 行控件：与搜索/收藏同一套 —— 曲名-歌手 + **时长** + 收藏 + 加入列表 + 下载。
  [D] 记录时机（真链路、离线桩）：**起播成功才记**（取址失败不记）；再播一首 → 最新在前；
      从历史起播 = **播完即停**（`_fav_session` 为假）；「清空历史」清空且提示。

**全程离线**：`_SimpleWorker` 换成录制桩、`AV_LX_AUDIO_CACHE=0`（不碰真实缓存目录）。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_online_history.py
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
os.environ["AV_LX_AUDIO_CACHE"] = "0"      # 只走"网络取址"这条路，不碰真实整首缓存

from PySide6.QtCore import QObject, Qt, Signal          # noqa: E402
from PySide6.QtWidgets import QApplication              # noqa: E402

import config                                            # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_histprobe_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")

import play_history as H                                 # noqa: E402（与 ui 同一份）
import online_favorites as fav                           # noqa: E402
import ui.ui_online_music as om                          # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


app = QApplication([])


def pump(sec, dt=0.01):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(dt)


# ---------------------------------------------------------------- 录制桩（离线）
_E = om._EMITTER


def _emit(kind, token, result):
    if kind == "url":
        _E.url_done.emit(token, result)
    elif kind in ("sources", "reload"):
        _E.sources_done.emit(result)
    elif kind == "search":
        _E.search_done.emit(token, result)
    elif kind == "prefetch":
        _E.prefetch_done.emit(token, result)


class _StubWorker:
    calls = []
    provider = None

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


def _ok_provider(kind, kw):
    """取址成功"""
    if kind == "url":
        return ({"url": f"http://x/{kw.get('id')}.mp3", "viaSource": "srcA",
                 "quality": "320k", "fromCache": False}, True)
    return (None, False)


def _fail_provider(kind, kw):
    """取址失败（不是限流 —— 那种走另一条分支，这里要的是"压根没播起来"）"""
    if kind == "url":
        return (om.lxbridge.BridgeError("探针：取址失败"), True)
    return (None, False)


def reset_calls():
    _StubWorker.calls.clear()


om._SimpleWorker = _StubWorker
_StubWorker.provider = _ok_provider


class _FakeBox:
    @staticmethod
    def yes_no(*_a, **_k):
        return True


om.FramelessMessageBox = _FakeBox


# ---------------------------------------------------------------- 假主窗
class _FakeAdapter(QObject):
    def __init__(self):
        super().__init__()
        self.loop_on = None
        self.online_running = False
        self.dur = 218000
        self.seek_calls = []
        self._finished_slots = []

    def play_audio_url(self, url, title="", allow_local=False, artist=""):
        self.online_running = True
        return True

    def connect_online_finished(self, fn):
        self._finished_slots.append(fn)

    def audio_is_playing(self):
        return self.online_running

    def is_online_playing(self):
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
        self.seek_calls.append(int(ms))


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


def song(i, **kw):
    d = {"platform": "kw", "id": f"s{i}", "name": f"曲目{i}", "artist": f"歌手{i}",
         "album": f"专辑{i}", "duration": 65000 * i + 1000,
         "qualitys": ["320k"], "cover": f"http://c/{i}.jpg", "extra": {"album_id": f"al{i}"}}
    d.update(kw)
    return d


# ==================================================== [A] 存储层
print("\n[A] `core/play_history.py`：最新在前 / 重播置顶 / 上限 1000 / 落盘", flush=True)
ck(H.MAX_ITEMS == 1000, f"A1. 数据上限 = 1000（实际 {H.MAX_ITEMS}）")
ck(H.UI_LIMIT == 100, f"A1b. 历史页只显示 100 条（实际 {H.UI_LIMIT}）")
ck(H._fav is fav, "A2. 借用的是**同一份** `online_favorites`（防双路导入）")
H.clear()
for i in (1, 2, 3):
    H.add(song(i), "kw")
ck([x["name"] for x in H.all_items()] == ["曲目3", "曲目2", "曲目1"],
   f"A3. **最新在前**（{[x['name'] for x in H.all_items()]}）")
H.add(song(2), "kw")
_names = [x["name"] for x in H.all_items()]
ck(_names == ["曲目2", "曲目3", "曲目1"] and H.count() == 3,
   f"A4. 重播同一首 → **移到最前**且不重复（{_names}，共 {H.count()} 条）")
H.clear()
# 直接铺 1000 条（最新 曲目1005 → 最旧 曲目6），再加一条验证淘汰，避免 1000 次落盘
H._state["items"] = [H._fav.item_from(song(i), "kw")
                     for i in range(1005, 5, -1)]
H.add(song(1006), "kw")
_items = H.all_items()
ck(H.count() == 1000 and _items[0]["name"] == "曲目1006" and _items[-1]["name"] == "曲目7",
   f"A5. 超过上限 → **淘汰最旧的**（共 {H.count()} 条，最新 {_items[0]['name']}，"
   f"最旧保留 {_items[-1]['name']}）")
# 重播时旧字段补位
H.clear()
H.add(song(1), "kw")
H.add({"platform": "kw", "id": "s1", "name": "曲目1", "qualitys": ["320k"]}, "kw")  # 没 cover
ck((H.all_items()[0].get("cover") or "") == "http://c/1.jpg",
   f"A6. 重播时新字典缺的字段用旧的补上（cover={H.all_items()[0].get('cover')!r}）")
ck(H.set_duration("kw:s1", 123456) is False,
   "A7. `set_duration` 不覆盖已有真实时长")
H.add({"platform": "kw", "id": "s9", "name": "曲目9", "qualitys": ["320k"]}, "kw")
ck(H.set_duration("kw:s9", 999000) is True and H.all_items()[0]["duration"] == 999000,
   "A8. 但会把 0 补上（曲目9 → 999000ms）")
ck(H.remove("kw:s9") is True and H.count() == 1, "A9. `remove` 按 key 删一条")
_ks = sorted(H.to_song(H.all_items()[0]).keys())
_fs = sorted(fav.to_song({"platform": "kw", "id": "x", "quality": "320k"}).keys())
ck(_ks == _fs,
   f"A10. `to_song` 形状与收藏**逐键一致**（{_ks}）")
ck(os.path.isfile(os.path.join(TMP, "online_history.json")),
   "A11. 落盘到 AV_PERSIST_DIR/online_history.json")
H.clear()
H.add(song(1), "kw")

# ==================================================== [B] 页签
print("\n[B] 页签：「历史试听」是「我的列表」左栏第 2 项（§2026-11-07 第五轮合并）", flush=True)
dlg = om.OnlineMusicDialog(main_window=_FakeMW(), parent=None)
dlg.resize(560, 620)
dlg.show()
pump(0.2)
_t = [dlg.tab_bar.tabText(i) for i in range(dlg.tab_bar.count())]
ck(dlg.tab_bar.count() == 5, f"B1. 标题栏 5 个页签（实际 {dlg.tab_bar.count()} 个）")
ck(_t == ["在线音乐", "我的列表", "歌单", "排行榜", "歌手"],
   f"B2. 顺序：在线音乐 → **我的列表** → 歌单 → 排行榜 → 歌手（{_t}）")
ck(dlg.stack.count() == 5 and dlg._page_index("mylist") == 1,
   f"B3. 内容区 5 页且「我的列表」下标 = 1（{dlg.stack.count()} 页）")
dlg.stack.setCurrentIndex(dlg._page_index("mylist"))
dlg._mylist_show_current("hist")
dlg._refresh_history_list()
pump(0.1)
ck(dlg._cur_page() == "mylist" and dlg._active_list() is dlg.history_list,
   f"B4. 左栏选中「历史试听」时 `_active_list()` = `history_list`"
   f"（{dlg._cur_page()!r} / {dlg._active_list() is dlg.history_list}）")
ck(dlg.history_list.objectName() == "historyList",
   f"B5. 列表 objectName = historyList（吃 `#historyList::item` 那份 QSS）")

# ==================================================== [C] 行控件
print("\n[C] 行控件：时长 + 收藏 + 加入列表 + 下载（与搜索/收藏同一套）", flush=True)
H.clear()
H.add(song(1), "kw")          # duration = 66000ms = 01:06
H.add(song(2), "kw")
dlg._refresh_history_list()
pump(0.1)
ck(dlg.history_list.count() == 2, f"C1. 历史页渲染出 {dlg.history_list.count()} 行")
_it0 = dlg.history_list.item(0)
ck(_it0.data(Qt.UserRole + 1) == "02:11",
   f"C2. 最新那条（曲目2）时长列 = 02:11（实际 {_it0.data(Qt.UserRole + 1)!r}）")
ck(_it0.data(om._ROLE_DL_BTN) is not None,
   "C3. 行里保留「下载」按钮（收藏/加列表已收进右键菜单，2026-11-09）")
ck(dlg._list_of(_it0) is dlg.history_list,
   "C4. `_list_of` 认得历史行（否则行控件会挂错列表）")
ck(dlg.lbl_hist_empty.isVisible() is False,
   "C5. 有记录时空提示隐藏")
# 2026-11-17（用户）：存储可留 1000 条，但列表只画最近 100 条
H.clear()
H._state["items"] = [H._fav.item_from(song(i), "kw") for i in range(120, 0, -1)]
dlg._refresh_history_list()
pump(0.1)
ck(dlg.history_list.count() == H.UI_LIMIT,
   f"C6. 120 条历史只渲染 {dlg.history_list.count()} 行（UI_LIMIT={H.UI_LIMIT}）")

# ==================================================== [D] 记录时机（真链路）
print("\n[D] 记录时机：听满 30s 才记；90s 才算喜欢；历史起播 = 播完即停", flush=True)


def _listen_for(dlg, ms):
    """探针：直接给当前这首灌入"已听时长"，再跑一次 tick 触发阈值。"""
    dlg._listen_tick()                 # 第一遍只记基线
    if getattr(dlg, "_listen", None) is None:
        return False
    dlg._listen["listened"] = int(ms)
    dlg._listen["last_pos"] = 0
    dlg._listen_tick()
    return True


def _wait_until(pred, timeout=2.0):
    """2026-11-23：历史写盘已挪到后台线程，断言前等它落定（避免偶发抢跑）。"""
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        pump(0.02)
    return bool(pred())


dlg._populate_song_list(dlg.list, [song(7), song(8)])
pump(0.1)
H.clear()
fav.add(song(7), "kw")                        # 曲目7 先收藏 → 历史行的心形应亮着
_StubWorker.provider = _ok_provider
reset_calls()
dlg._on_play(dlg.list.item(0))                # 曲目7
pump(0.3)
ck(getattr(dlg, "_listen", None) is not None and H.count() == 0,
   f"D0. 起播不立刻写历史，先开始计时（历史 {H.count()} 条）")
_listen_for(dlg, 30000)
_wait_until(lambda: H.count() == 1)
ck(H.count() == 1 and H.all_items()[0]["name"] == "曲目7",
   f"D1. 听满 30s → 记进历史（{H.count()} 条，最新 {H.all_items()[0]['name'] if H.count() else '—'}）")
dlg._on_play(dlg.list.item(1))                # 曲目8
pump(0.3)
_listen_for(dlg, 30000)
_wait_until(lambda: [x["name"] for x in H.all_items()] == ["曲目8", "曲目7"])
ck([x["name"] for x in H.all_items()] == ["曲目8", "曲目7"],
   f"D2. 再播一首 → 最新在前（{[x['name'] for x in H.all_items()]}）")
dlg._on_play(dlg.list.item(0))                # 重播曲目7 → 置顶
pump(0.3)
_listen_for(dlg, 30000)
_wait_until(lambda: [x["name"] for x in H.all_items()] == ["曲目7", "曲目8"])
ck([x["name"] for x in H.all_items()] == ["曲目7", "曲目8"] and H.count() == 2,
   f"D3. 重播 → 置顶且不重复（{[x['name'] for x in H.all_items()]}，共 {H.count()} 条）")
# 90s → 打 liked 标记（「猜你喜欢」画像用）
_listen_for(dlg, 90000)
_wait_until(lambda: bool(H.all_items()[0].get("liked")))
_it = H.all_items()[0]
ck(bool(_it.get("liked")) and int(_it.get("listened_ms") or 0) >= 90000,
   f"D3b. 听满 90s → 历史条目标记 liked（listened_ms={_it.get('listened_ms')}）")
# 不足 30s → 不写历史
_n_before = H.count()
dlg._on_play(dlg.list.item(1))                # 曲目8
pump(0.3)
_listen_for(dlg, 29000)
pump(0.3)                                     # 给（不应发生的）后台写入留时间
ck(H.count() == _n_before,
   f"D3c. 只听了 29s → **不写历史**（仍 {H.count()} 条）")
# 取址失败 → 不进历史
_n_before = H.count()
_StubWorker.provider = _fail_provider
reset_calls()
dlg._on_play(dlg.list.item(1))
pump(0.3)
ck(H.count() == _n_before,
   f"D4. **取址失败不记历史**（仍 {H.count()} 条，未变成 {_n_before + 1}）")
_StubWorker.provider = _ok_provider
# 从历史起播 = 播完即停
dlg._refresh_history_list()
pump(0.1)
_h0 = dlg.history_list.item(0)
dlg._on_history_play(_h0)
pump(0.2)
ck(dlg._fav_session is True and dlg._sess_source == "current",
   f"D5. 从历史起播 → 加入当前列表并按当前列表续播（`_fav_session`={dlg._fav_session}，"
   f"`_sess_source`={dlg._sess_source!r}）")
# 清空历史
dlg._on_history_clear_btn()
pump(0.2)
ck(H.count() == 0 and dlg.history_list.count() == 0
   and "已清空历史" in dlg.lbl_status.text(),
   f"D6. 「清空历史」清空列表并提示（{dlg.lbl_status.text()!r}）")
dlg._mylist_show_current("hist")
pump(0.1)
ck(dlg.lbl_hist_empty.isVisible() is True,
   "D7. 清空后空提示又出现")

# ==================================================== [E] 手动拖进度 → 切整首缓存
print("\n[E] 手动调整进度时优先切整首缓存（平时缓存完成不切，避免重头播）", flush=True)
_cache_path = os.path.join(TMP, "cached_s7.mp3")
with open(_cache_path, "wb") as f:
    f.write(b"0" * 2048)
_orig_cache_get = om._audio_cache.get
om._audio_cache.get = lambda plat, sid: (
    _cache_path if (str(plat), str(sid)) == ("kw", "s7") else "")
dlg._fo_pending = None
dlg._pending_song = ("kw", "s7", "320k")
dlg._last_url = "http://x/s7.mp3"
dlg._current_song = {"platform": "kw", "id": "s7", "name": "曲目7",
                     "artist": "歌手7", "qualitys": ["320k"]}
_ok = dlg.switch_to_cached_at(45000)
ck(bool(_ok) and os.path.normcase(dlg._last_url) == os.path.normcase(_cache_path),
   f"E1. 手动 seek → 切本地整首缓存（ok={_ok}, url={dlg._last_url!r}）")
pump(0.35)
_ad = dlg.mw.adapter
ck(45000 in _ad.seek_calls and _ad.online_running,
   f"E1b. 切缓存后能 seek 到目标并恢复播放（seek={_ad.seek_calls}，"
   f"playing={_ad.online_running}）")
ck(dlg.switch_to_cached_at(50000) is False,
   "E2. 已经在放缓存文件 → 不重复切")
om._audio_cache.get = _orig_cache_get

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
