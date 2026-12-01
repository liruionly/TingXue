# -*- coding: utf-8 -*-
r"""在线音乐「歌手」选项卡回归（§8.250，用户 2026-11-07）。

用户口径：
> 「歌手」选项卡其实最终是按「歌手」搜索歌曲……完全可以一次把歌手在线缓存到本地，
> 每次打开软件联网时更新一次就行。歌手的内容只会增加，现有内容是不会变的。
> 头像：在线取头像 + 热门歌曲封面 + 字母兜底。展示：头像网格 + 字母索引。

分段守这些：
  [A] 页签：6 个，顺序「在线音乐 → 歌单 → 排行榜 → 歌手 → 收藏 → 历史」，页键/下标/stack 一致。
  [B] 网格：切进歌手页才建；条数 = 缓存条数；按 (首字母, 名字) 排序；item 的 4 个 role 齐备。
  [C] 搜索框：子串过滤（大小写不敏感）、无匹配显示空提示、清空恢复。
  [D] 字母索引：跳到该字母第一位；不存在的字母不动、不抛。
  [E] 头像：字母兜底图 86×86、圆角方形、候选链；**换平台刷新**（屏蔽当前来源）。
  [F] 双击歌手 → 就地切"该歌手热歌"列表（不跳选项卡）、后退回网格、三家都失败才退回按名搜；
      热歌页里往搜索框输入 → 自动回网格并按词过滤。
  [G] 主题：亮/暗两套 `_apply_theme` 都不抛，且字母兜底图按新配色重建。
  [H] 刷新：自动刷新的成功/失败分支；启动后台头像同步线程。
  [I] 平台轮换顺序、头像来源旁注（`artist_cover.source_of`）。

**全程离线**：缓存文件预先种进临时目录（`updated` = 现在 → 不是 stale），
刷新接口被换成桩，不拉起 node 桥接。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_artist_page.py
"""
import io
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["AV_LX_AUDIO_CACHE"] = "0"

from PySide6.QtCore import Qt, QObject, Signal, QBuffer, QIODevice, QSize  # noqa: E402
from PySide6.QtGui import QPixmap, QColor, QImage, QPainter                     # noqa: E402
from PySide6.QtWidgets import QApplication, QListWidgetItem                 # noqa: E402

import config                                                                # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_artistprobe_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")

import ui.ui_online_music as om                                              # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


app = QApplication([])

# 全程离线：头像下载 / 搜歌手 / 搜歌都换成桩 —— 否则后台池里的真实网络请求
# 会在断言之间偷偷往磁盘写缓存（E9 就是这么飘的）。
om._artist_cover.fetch = lambda *a, **k: b""
om.lxbridge.artist_search = lambda *a, **k: {"list": []}
om.lxbridge.search = lambda *a, **k: []


def pump(sec, dt=0.01):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(dt)


AC = om._artist_cache

# ==================================================== [0] 种缓存（离线）
SEED = [
    {"name": "周杰伦", "cover": "", "platform": "wy", "id": "1", "songCount": 900},
    {"name": "林俊杰", "cover": "", "platform": "wy", "id": "2", "songCount": 700},
    {"name": "陈奕迅", "cover": "", "platform": "tx", "id": "3", "songCount": 800},
    {"name": "Adele", "cover": "", "platform": "tx", "id": "4", "songCount": 300},
    {"name": "Zara Larsson", "cover": "", "platform": "wy", "id": "5", "songCount": 100},
    {"name": "邓紫棋", "cover": "", "platform": "wy", "id": "6", "songCount": 600},
]
AC.merge(SEED)
AC._updated = time.time()          # 标记为"刚更新过" → 不会触发后台刷新
AC.save()
ck(len(AC.artists()) == 6, f"A0. 种子缓存 6 位歌手（实际 {len(AC.artists())}）")
ck(not AC.is_stale(), "A0b. 刚更新过 → 不是 stale（不会自动联网）")


# ---------------------------------------------------------------- 假主窗（只够构造对话框）
class _FakeAdapter(QObject):
    def __init__(self):
        super().__init__()
        self.loop_on = None
        self.online_running = False
        self.dur = 200000

    def play_audio_url(self, url, title="", allow_local=False, artist=""):
        self.online_running = True
        return True

    def connect_online_finished(self, fn):
        pass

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


class _StubWorker:
    calls = []

    def __init__(self, token, kind, **kw):
        self._token, self._kind, self._kw = token, kind, kw

    def start(self):
        _StubWorker.calls.append((self._kind, dict(self._kw)))


om._SimpleWorker = _StubWorker

dlg = om.OnlineMusicDialog(main_window=_FakeMW(), parent=None)
dlg.resize(560, 620)
dlg.show()
pump(0.2)

# ==================================================== [A] 页签
print("\n[A] 页签：歌手在最后（§2026-11-07 第五轮把收藏/历史合并成「我的列表」）", flush=True)
_t = [dlg.tab_bar.tabText(i) for i in range(dlg.tab_bar.count())]
ck(dlg.tab_bar.count() == 5, f"A1. 标题栏 5 个页签（实际 {dlg.tab_bar.count()} 个）")
ck(_t == ["在线音乐", "我的列表", "歌单", "排行榜", "歌手"],
   f"A2. 顺序：在线音乐 → 我的列表 → 歌单 → 排行榜 → **歌手**（{_t}）")
ck(dlg.stack.count() == 5 and dlg._page_index("artist") == 4,
   f"A3. 内容区 5 页且「歌手」下标 = 4（{dlg.stack.count()} 页）")
ck(dlg._pages["artist"] is dlg._artist_page, "A4. `_pages['artist']` 指向歌手页")

# ==================================================== [B] 网格
print("\n[B] 网格：进页才建，条数/排序/role", flush=True)
ck(dlg.artist_grid.count() == 0, "B1. 未进页时网格为空（懒建）")
dlg.tab_bar.setCurrentIndex(dlg._page_index("artist"))
pump(0.25)
ck(dlg._cur_page() == "artist", "B2. 切到「歌手」页 → 当前页键 = artist")
ck(dlg.artist_grid.count() == 6, f"B3. 网格 6 项（实际 {dlg.artist_grid.count()}）")
_names = [dlg.artist_grid.item(i).text() for i in range(dlg.artist_grid.count())]
# §2026-11-08：默认排序改为「知名歌手置顶（`artist_cache._KNOWN_ARTISTS` 顺序）+ 其余按曲库数」
# —— 名单里这 5 位按名单顺序，Zara Larsson 不在名单 → 排在最后。
ck(_names == ["周杰伦", "林俊杰", "陈奕迅", "邓紫棋", "Adele", "Zara Larsson"],
   f"B4. 知名歌手置顶、其余按曲库数（{_names}）")
ck(_names[0] == "周杰伦" and dlg.artist_grid.item(0).data(Qt.UserRole + 1) == "Z",
   f"B5. 置顶第一位 = 周杰伦（{_names[0]}）")
_it = dlg.artist_grid.item(0)
ck(_it.data(Qt.UserRole + 1) == "Z" and _it.data(Qt.UserRole + 2) in (True, False),
   "B6. item role 齐备（+1 首字母、+2 是否已装图标）")
ck("共 6 位歌手" in dlg.lbl_artist_status.text(),
   f"B7. 状态行统计（{dlg.lbl_artist_status.text()!r}）")
ck(not hasattr(dlg, "btn_artist_refresh"),
   "B8. 「刷新歌手库」按钮已移除（缓存随包 + 启动后台同步）")

# ==================================================== [C] 搜索过滤
print("\n[C] 搜索框：子串过滤 / 空提示 / 清空", flush=True)
dlg.edit_artist.setText("杰")
pump(0.1)
_vis = [dlg.artist_grid.item(i).text() for i in range(dlg.artist_grid.count())
        if not dlg.artist_grid.item(i).isHidden()]
ck(_vis == ["周杰伦", "林俊杰"], f"C1. 过滤「杰」→ {_vis}（组内仍按热度）")
ck("筛选出 2 位" in dlg.lbl_artist_status.text(),
   f"C2. 状态行带筛选数（{dlg.lbl_artist_status.text()!r}）")
dlg.edit_artist.setText("zzz")
pump(0.1)
ck(dlg.lbl_artist_empty.isVisible(), "C3. 无匹配 → 空提示可见")
dlg.edit_artist.setText("")
pump(0.1)
ck(not dlg.lbl_artist_empty.isVisible()
   and sum(0 if dlg.artist_grid.item(i).isHidden() else 1
           for i in range(dlg.artist_grid.count())) == 6,
   "C4. 清空 → 全部恢复、空提示隐藏")

# ==================================================== [D] 字母过滤
print("\n[D] 字母过滤", flush=True)
_ok = True
try:
    dlg._filter_artist_letter("L")
except Exception as e:  # noqa: BLE001
    _ok = False
    print(f"    [异常] {e!r}", flush=True)
ck(_ok, "D1. 点字母不抛")
_vis = [dlg.artist_grid.item(i).text() for i in range(dlg.artist_grid.count())
        if not dlg.artist_grid.item(i).isHidden()]
ck(_vis == ["林俊杰"], f"D2. 只看 L → {_vis}")
ck(dlg._artist_letter == "L" and dlg._artist_letter_btns["L"].isChecked(),
   "D3. 当前字母 = L，按钮处于选中态")
dlg._filter_artist_letter("Q")       # 没有 Q 开头
_vis = [dlg.artist_grid.item(i).text() for i in range(dlg.artist_grid.count())
        if not dlg.artist_grid.item(i).isHidden()]
ck(_vis == [], "D4. 空字母 → 一位都不显示（空提示可见）")
ck(dlg.lbl_artist_empty.isVisible(), "D5. 空字母 → 空提示可见")
dlg._filter_artist_letter("ALL")
_vis = [dlg.artist_grid.item(i).text() for i in range(dlg.artist_grid.count())
        if not dlg.artist_grid.item(i).isHidden()]
ck(len(_vis) == 6 and dlg._artist_letter_btns["ALL"].isChecked(),
   f"D6. 「全部」恢复 6 位、按钮选中（{len(_vis)}）")
# 用户 2026-11-07："当点击歌手分类字母时，自动清空搜索栏显示该分类歌手"
dlg.edit_artist.setText("杰")
pump(0.05)
dlg._filter_artist_letter("L")
ck(dlg.edit_artist.text() == "", f"D7. 点字母 → 搜索框自动清空（{dlg.edit_artist.text()!r}）")
_vis = [dlg.artist_grid.item(i).text() for i in range(dlg.artist_grid.count())
        if not dlg.artist_grid.item(i).isHidden()]
ck(_vis == ["林俊杰"], f"D8. 清空后按 L 分类显示（{_vis}）")
dlg._filter_artist_letter("ALL")

# ==================================================== [E] 头像
print("\n[E] 头像：字母兜底 / 圆角方形 / 候选链", flush=True)
_p = dlg._letter_pix("Z")
ck(not _p.isNull() and _p.size() == QSize(86, 86), f"E1. 字母兜底图 86×86（{_p.size()}，+20%）")
ck(_p.toImage().pixelColor(1, 1).alpha() < 255,
   "E2. 兜底图是圆角方形（四角透明）")

_src = QPixmap(100, 60)
_src.fill(QColor("#ff0000"))
_c = dlg._avatar_pix(_src)
ck(not _c.isNull() and _c.size() == QSize(86, 86)
   and _c.toImage().pixelColor(1, 1).alpha() < 255
   and _c.toImage().pixelColor(43, 43).alpha() == 255,
   "E3. 任意比例 → 圆角方形 86×86（四角透明、中心实心）")
ck(dlg.artist_grid.item(0).sizeHint() == QSize(108, 132),
   f"E3b. item 固定 sizeHint 108×132（{dlg.artist_grid.item(0).sizeHint()}）"
   " —— 否则头像会被裁成一窄条")

# §2026-11-08（用户："截图的范围有点小，很多头像只能看到半个头"）：方图必须整幅入画。
# 100×100 的图顶部 8 行是绿色；旧实现缩到 172 再居中画进 86，只取中间 50%（源 y 25~75），
# 绿色带被裁掉；新实现直接缩到 86，绿色带应出现在顶部。
_sq = QPixmap(100, 100)
_sq.fill(QColor("#ff0000"))
_pnt = QPainter(_sq)
_pnt.fillRect(0, 0, 100, 8, QColor("#00ff00"))
_pnt.end()
_sqc = dlg._avatar_pix(_sq).toImage()
ck(_sqc.pixelColor(43, 2).green() > 200 and _sqc.pixelColor(43, 43).red() > 200,
   "E3c. 方图不放大裁中心：整幅入画（顶部绿边保留）")

_buf = QBuffer()
_buf.open(QIODevice.WriteOnly)
_src.save(_buf, "PNG")
_png = bytes(_buf.data())
_buf.close()
_name = dlg.artist_grid.item(0).text()
dlg._on_artist_cover(_name, _png)
ck(dlg._artist_pix.get(_name) is not None, "E4. 真实 PNG 字节 → 按名字缓存出图标")
ck(not dlg.artist_grid.item(0).icon().isNull(), "E5. 对应行的图标已装")
dlg._on_artist_cover("无名氏", b"")
ck("无名氏" not in dlg._artist_pix, "E6. 空字节/坏图不崩、不写缓存")

# 候选链：① 列表头像 → ② 搜歌手同名 → ③ 搜歌第一首封面（去重且保序）
_orig_as, _orig_srch = om.lxbridge.artist_search, om.lxbridge.search
try:
    om.lxbridge.artist_search = lambda *a, **k: {
        "list": [{"name": "别的", "cover": "http://c/other.jpg"},
                 {"name": "周杰伦", "cover": "http://c/wy.jpg"}]}
    om.lxbridge.search = lambda *a, **k: [{"cover": "http://c/song.jpg"}]
    _cand = om._artist_cover_candidates("周杰伦", "http://c/list.jpg", "wy")
    ck(_cand == ["http://c/list.jpg", "http://c/wy.jpg", "http://c/song.jpg"],
       f"E7. 候选链顺序：列表 → 同名搜歌手 → 最热歌曲封面（{_cand}）")
    _cand2 = om._artist_cover_candidates("周杰伦", "http://c/list.jpg", "tx")
    ck(_cand2[0] == "http://c/list.jpg" and "http://c/wy.jpg" in _cand2,
       f"E8. 原平台头像失败仍会换源找同名（{_cand2}）")
finally:
    om.lxbridge.artist_search, om.lxbridge.search = _orig_as, _orig_srch

# 右键刷新（用户 2026-11-07 第三轮）：**已有头像 → 屏蔽当前来源平台、换下一个平台取**，
# 不删旧图（取不到就保留原图），也不下降到"热歌封面/字母"。
_key = om._artist_cover.name_key(_name)
om._artist_cover.write(_key, _png, source="kg")
dlg.artist_grid.item(0).setData(Qt.UserRole + 2, True)
_queued = []
_orig_start = dlg._artist_pool.start
dlg._artist_pool.start = lambda task: _queued.append(task)   # 不真的联网
try:
    dlg._refresh_artist_cover(dlg.artist_grid.item(0))
finally:
    dlg._artist_pool.start = _orig_start
ck(bool(om._artist_cover.read(_key)), "E9. 换平台刷新 → 旧头像保留（取不到不降级）")
ck(len(_queued) == 1 and isinstance(_queued[0], om._ArtistCoverRotateTask),
   f"E10. 已入队的是「换平台刷新」任务（{type(_queued[0]).__name__ if _queued else '无'}）")
ck(_queued and _queued[0]._current == "kg",
   f"E11. 任务记住了「当前来源=酷狗」，本轮屏蔽它（{_queued[0]._current if _queued else ''}）")
ck(om._artist_rotate_order("kg") == ["wy", "tx", "kw"],
   f"E12. 来源酷狗 → 先试 网易云/腾讯/酷我（{om._artist_rotate_order('kg')}）")
ck(om._artist_rotate_order("kw") == ["kg", "wy", "tx"],
   f"E13. 来源酷我（最后一个）→ 转回酷狗（{om._artist_rotate_order('kw')}）")
# 还没有头像 → 仍走完整候选链（列表头像 → 换源 → 热歌封面 → 字母）
om._artist_cover.delete(_key)
dlg._artist_pix.pop(_name, None)
dlg.artist_grid.item(0).setData(Qt.UserRole + 2, False)
_queued2 = []
dlg._artist_pool.start = lambda task: _queued2.append(task)
try:
    dlg._refresh_artist_cover(dlg.artist_grid.item(0))
finally:
    dlg._artist_pool.start = _orig_start
ck(any(isinstance(t, om._ArtistCoverTask) for t in _queued2),
   "E14. 没头像时刷新 → 走完整候选链（_ArtistCoverTask）")

# ==================================================== [F] 双击 → 就地块内切热歌列表
print("\n[F] 双击歌手 → 歌手页内切热歌列表", flush=True)
_seen = []
dlg.search_with_keyword = lambda kw: _seen.append(kw)
_calls = []
dlg._start_artist_songs = lambda name: _calls.append(name)   # 线程真实取歌换桩
_first = next(dlg.artist_grid.item(i) for i in range(dlg.artist_grid.count())
              if dlg.artist_grid.item(i).text() == "周杰伦")
dlg._on_artist_activated(_first)
ck(_seen == [], "F1. 双击歌手 → **不再**跳去在线搜索选项卡")
ck(dlg._artist_view == "songs" and dlg.artist_stack.currentIndex() == 1,
   f"F2. 就地切到热歌页（view={dlg._artist_view}，stack={dlg.artist_stack.currentIndex()}）")
ck("周杰伦" in dlg.lbl_artist_song_title.text()
   and "网易云" in dlg.lbl_artist_status.text(),
   f"F3. 标题/状态行提示按 网易→腾讯→酷狗 取（{dlg.lbl_artist_song_title.text()!r}）")
ck(_calls == ["周杰伦"], f"F4. 已发起取热歌（{_calls}）")
ck(dlg.lbl_artist_cover.pixmap() is not None
   and not dlg.lbl_artist_cover.pixmap().isNull()
   and dlg.lbl_artist_cover.x() < dlg.lbl_artist_song_title.x(),
   "F4b. 歌手名左侧有封面（2026-11-08 新增），且在文本左边")
ck(dlg.btn_artist_back.isEnabled(), "F5. 「后退」此时可用（有一步可回）")
ck(not dlg._artist_letters_wrap.isVisible(), "F6. 热歌页隐藏字母条")
dg = dlg._artist_nav[-1]
ck(dg.get("view") == "grid", f"F7. 后退栈里记的是「网格」状态（{dg}）")
# 取歌完成（离线桩）
_songs = [{"platform": "wy", "id": "1001", "name": "晴天", "artist": "周杰伦",
           "album": "叶惠美", "duration": 269000, "qualitys": ["128k"], "cover": ""},
          {"platform": "wy", "id": "1002", "name": "七里香", "artist": "周杰伦",
           "album": "七里香", "duration": 299000, "qualitys": ["128k"], "cover": ""}]
dlg._on_artist_songs_done(dlg._artist_song_token, "周杰伦",
                          {"platform": "wy", "songs": _songs})
ck(dlg.artist_song_list.count() == 2,
   f"F8. 热歌列表已填充（{dlg.artist_song_list.count()} 首）")
ck("共 2 首" in dlg.lbl_artist_status.text() and "网易云" in dlg.lbl_artist_status.text(),
   f"F9. 状态行给出数量与来源（{dlg.lbl_artist_status.text()!r}）")
# §2026-11-08 第七轮（用户："跟歌单一样，在右上增加播放/收藏/返回，封面改到 80*80"）
ck(dlg.lbl_artist_cover.width() == 80 and dlg.lbl_artist_cover.height() == 80,
   f"F9b. 热歌页封面 80×80（{dlg.lbl_artist_cover.size()}）")
ck([b.text() for b in (dlg.btn_artist_play_all, dlg.btn_artist_fav,
                       dlg.btn_artist_back2)] == ["播放", "收藏", "返回"],
   "F9c. 信息行右上三个按钮：播放 / 收藏 / 返回")
dlg._on_artist_play_all()
ck(dlg.current_queue_list.currentRow() == 0 and dlg._sess_source == "current",
   f"F9d. 「播放」清空当前列表并从第 1 首起播（{dlg.current_queue_list.currentRow()}, "
   f"{dlg._sess_source!r}）")
dlg._on_artist_fav()
_lists = om._plsave.all_lists()
ck(any(x.get("key") == "artist:周杰伦" and x.get("name") == "周杰伦" for x in _lists),
   f"F9e. 「收藏」在「我的列表」新建以歌手名命名的列表（{[x.get('name') for x in _lists]}）")
ck(dlg.btn_artist_fav.text() == "已收藏",
   f"F9f. 收藏后按钮转「已收藏」（{dlg.btn_artist_fav.text()!r}）")
# 会话：双击热歌行 → 会话源 = artist（曲终按主窗循环模式续播）
_src, _row = dlg._session_of_item(dlg.artist_song_list.item(0))
ck(_src == "artist" and _row == 0, f"F10. 热歌行是独立会话（{_src}, {_row}）")
ck(dlg._active_list() is dlg.artist_song_list, "F11. 歌手页的「当前列表」= 热歌列表")
# 后退 → 回网格
dlg._on_artist_back()
ck(dlg._artist_view == "grid" and dlg.artist_stack.currentIndex() == 0,
   f"F12. 「后退」回到歌手网格（view={dlg._artist_view}）")
ck(dlg._artist_letters_wrap.isVisible(), "F13. 回到网格 → 字母条恢复可见")
ck(not dlg.btn_artist_back.isEnabled(), "F14. 栈空 → 「后退」置灰")
# 三家都失败 → 用户指定的兜底：切去在线搜索按名字搜
dlg._on_artist_activated(_first)
dlg._on_artist_songs_done(dlg._artist_song_token, "周杰伦", None)
ck(_seen == ["周杰伦"], f"F15. 三家都没歌 → 退回 search_with_keyword（{_seen}）")
ck(dlg._artist_view == "grid", "F16. 兜底时先退回网格（不留空热歌页）")
# 搜索框回车仍是"用框内文本搜"
dlg.edit_artist.setText("陈奕迅")
dlg._search_current_artist()
ck(_seen[-1] == "陈奕迅", f"F17. 搜索框回车 → 用框内文本搜（{_seen}）")
# 热歌页里一输入搜索词 → 自动回网格并过滤（第三轮新增 `_on_artist_search_text`）
dlg._on_artist_activated(_first)
ck(dlg._artist_view == "songs", "F18. 再次进入热歌页（准备测搜索框回退）")
dlg.edit_artist.setText("周")
_shown = [dlg.artist_grid.item(i).text() for i in range(dlg.artist_grid.count())
          if not dlg.artist_grid.item(i).isHidden()]
ck(dlg._artist_view == "grid" and dlg.artist_stack.currentIndex() == 0
   and _shown == ["周杰伦"],
   f"F19. 热歌页输入搜索词 → 自动回网格并按词过滤（{_shown}）")
dlg.edit_artist.setText("")
# 搜索栏右侧的「搜索」按钮（第四轮：用户第 1 条后半句）
ck(hasattr(dlg, "btn_artist_search") and dlg.btn_artist_search.isEnabled(),
   "F20. 歌手列表搜索栏右侧有「搜索」按钮")
dlg.edit_artist.setText("林俊杰")
dlg.btn_artist_search.click()
ck(_seen[-1] == "林俊杰",
   f"F20b. 点「搜索」→ 用框内文本搜歌（{_seen[-1]!r}）")
dlg.edit_artist.setText("")

# ==================================================== [G] 主题
print("\n[G] 主题切换", flush=True)
_p_dark = dlg._letter_pix("Z")
dlg.mw.dark_mode = False                        # `_theme_colors` 从主窗读主题
_ok2 = True
try:
    om.OnlineMusicDialog._apply_theme(dlg)
    om.OnlineMusicDialog._apply_theme(dlg)
except Exception as e:  # noqa: BLE001
    _ok2 = False
    print(f"    [异常] {e!r}", flush=True)
ck(_ok2, "G1. 亮/暗两套 `_apply_theme` 都不抛")
_p_light = dlg._letter_pix("Z")
ck(_p_light.toImage().pixelColor(10, 36) != _p_dark.toImage().pixelColor(10, 36),
   "G2. 亮/暗两套兜底图配色不同（按新主题重建）")
ck(dlg.edit_artist.styleSheet() != "", "G3. 搜索框局部样式已刷")
dlg.mw.dark_mode = True
om.OnlineMusicDialog._apply_theme(dlg)

# ==================================================== [H] 自动刷新 / 后台同步
print("\n[H] 自动刷新与后台头像同步", flush=True)
_orig_refresh = om._artist_cache.refresh
om._artist_cache.refresh = lambda **kw: (1, 1, [])
try:
    dlg._start_artist_refresh(True)
    ck(dlg._artist_refreshing, "H1. 进页自动刷新：标志置位")
    ck("正在更新歌手库" in dlg.lbl_artist_status.text(),
       f"H2. 状态行提示更新中（{dlg.lbl_artist_status.text()!r}）")
    pump(0.5)
    ck(not dlg._artist_refreshing, "H3. 回调后标志复位")
    ck(dlg.artist_grid.count() == 6, "H4. 回调后按缓存重建网格")
    # 失败分支：只更新状态行里的失败计数，不动已有数据
    om._artist_cache.refresh = lambda **kw: (0, 0, ["wy/A: 超时"])
    dlg._start_artist_refresh(True)
    pump(0.5)
    ck("1 项更新失败" in dlg.lbl_artist_status.text()
       and dlg.artist_grid.count() == 6,
       f"H5. 失败只记状态行、网格不变（{dlg.lbl_artist_status.text()!r}）")
finally:
    om._artist_cache.refresh = _orig_refresh

dlg._start_artist_cover_sync()
ck(dlg._artist_sync is not None, "H6. 启动后有后台头像同步线程")

# ==================================================== [I2] 单文件缓存 + 旧文件迁移
print("\n[I2] 头像缓存单文件化（2026-11-12）", flush=True)
_db = os.path.join(TMP, "cache", "artist_covers.db")
ck(os.path.isfile(_db), f"I1. 头像写进单文件数据库（{_db}）")
_legacy_dir = os.path.join(TMP, "cache", "artist_covers")
os.makedirs(_legacy_dir, exist_ok=True)
_old_key = om._artist_cover.name_key("旧头像歌手")
_old_img = os.path.join(_legacy_dir, om._artist_cover._key(_old_key) + ".img")
with open(_old_img, "wb") as _f:
    _f.write(b"z" * 300)
with open(_old_img + ".src", "w", encoding="utf-8") as _f:
    json.dump({"platform": "tx"}, _f)
om._artist_cover._migrate_legacy()
ck(om._artist_cover.read(_old_key) == b"z" * 300
   and om._artist_cover.source_of(_old_key) == "tx",
   "I2. 旧 `.img/.src` 迁入数据库后读写正常")
ck(not os.path.exists(_old_img)
   and (not os.path.isdir(_legacy_dir) or not os.listdir(_legacy_dir)),
   "I3. 迁移成功后旧文件已删除（文件数 8000+ → 1）")

# ==================================================== 汇总
print("\n" + "=" * 60)
print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
if FAIL:
    for m in FAIL:
        print("  FAIL:", m)
print("=" * 60)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
