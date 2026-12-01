# -*- coding: utf-8 -*-
"""多本地列表（选项卡）+ 单播放流约束 —— 离线冒烟。

覆盖：
  A. 选项卡控件：默认一个「本地列表」页、「+」紧邻其右、右键菜单恰好三项
  B. 模型操作：新增 / 改名 / 删除 / 排序 / 切换（含"只剩一个不许删"）
  C. 切换语义：切页后内容整块换掉、并**停掉本地播放**（§2026-09-23：只停本地，
     **不动在线流** —— 见 [I]；单播放流约定不变）
  D. 持久化：落盘 → 重新构造 → 列表集合与当前页都恢复
  E. 单播放流：换源必先断开旧源；新源未加载时的 EndOfMedia 被丢弃；单曲循环先 seek 0
  F~H. 见正文
  I. 切页停播放：调的是 `stop_local()`；**在线流在播时切列表不许停**（用户 §2026-09-23 第 1、7 条）
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])

import config  # noqa: E402
import core.lx_bridge  # noqa: F401,E402  (保持与其他探针一致的导入顺序)
from core.playlist import Playlist  # noqa: E402
from core.playlist_book import PlaylistBook  # noqa: E402
from PySide6.QtMultimedia import QMediaPlayer  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


# ---------------------------------------------------------------- 隔离配置
# 绝不能让探针改写用户真实的 MusicPlayer_Config.json
_TMP_CFG = os.path.join(tempfile.mkdtemp(prefix="mp_multilist_"), "cfg.json")
config.AV_CONFIG_FILE_PATH = _TMP_CFG

print("=" * 74)
print("多本地列表（选项卡）")
print("=" * 74)

# ---------- 纯模型部分（先不建界面） ----------
print("\n[A] PlaylistBook 基本行为", flush=True)
live = Playlist()
book = PlaylistBook(live)
ck(book.count() == 1, f"A1. 初始只有 1 个列表（{book.count()}）")
ck(book.names() == [PlaylistBook.DEFAULT_NAME],
   f"A2. 首个叫「{PlaylistBook.DEFAULT_NAME}」（{book.names()}）")
ck(book.active_index() == 0, "A3. 当前页是 0")

i2 = book.add_list()
ck(i2 == 1 and book.count() == 2, f"A4. 新增后共 2 个（{book.names()}）")
ck(book.names()[1] == PlaylistBook.NEW_PREFIX + "2",
   f"A5. 默认名取「{PlaylistBook.NEW_PREFIX}」+序号（{book.names()[1]}）")
i3 = book.add_list()
ck(book.names()[2] == PlaylistBook.NEW_PREFIX + "3",
   f"A6. 再加一个是「{PlaylistBook.NEW_PREFIX}3」（{book.names()[2]}）")

ck(book.rename(1, "工作"), "A7. 改名成功")
ck(book.names()[1] == "工作", f"A8. 名字已变（{book.names()}）")
ck(book.rename(1, "   ") is False, "A9. 空名字被拒")

# 当前页应该在最后一个新增的（add_list 默认切过去）
ck(book.active_index() == 2, f"A10. 新增会切到新列表（当前 {book.active_index()}）")

print("\n[B] 切换：内容整块换掉", flush=True)
# 用真实存在的文件做素材（`Playlist.add_files` 会过滤不存在的路径）
srcs = []
for fn in sorted(os.listdir(r"D:\AVPlayer\download\music")) \
        if os.path.isdir(r"D:\AVPlayer\download\music") else []:
    if fn.lower().endswith((".mp3", ".m4a", ".flac")):
        srcs.append(os.path.join(r"D:\AVPlayer\download\music", fn))
ck(len(srcs) >= 2, f"B0. 找到 {len(srcs)} 个真实音频做测试素材")

# 在首个列表里放两首，并回存到槽位
book.set_active(0)
live.load(srcs[:2], 0, name=PlaylistBook.DEFAULT_NAME)
book.save_active()
ck(len(book._slots[0]["items"]) == 2,
   f"B1. 首个槽位存了 2 项（{len(book._slots[0]['items'])}）")
ck(len(live.audio_playlist) == 2, f"B2. live 当前有 2 项（{len(live.audio_playlist)}）")

book.set_active(1)                            # 「工作」是空的
ck(len(live.audio_playlist) == 0,
   f"B3. 切到空列表后 live 也空了（{len(live.audio_playlist)}）")
book.set_active(0)                            # 切回首列表
ck(len(live.audio_playlist) == 2,
   f"B4. 切回来内容还在（{len(live.audio_playlist)} 项）")
ck(live.name == PlaylistBook.DEFAULT_NAME, f"B5. live.name 同步（{live.name}）")

print("\n[C] 删除与排序", flush=True)
book.set_active(0)
ck(book.remove(0) is True, "C1. 删除首个列表成功")
ck(book.count() == 2, f"C2. 剩 2 个（{book.names()}）")
ck(book.active_index() < book.count(), f"C3. 当前页下标仍合法（{book.active_index()}）")

# 只剩一个时不许删
book.remove(0)
ck(book.count() == 1, f"C4. 再删一个只剩 1（{book.names()}）")
ck(book.remove(0) is False, "C5. 只剩一个时拒绝删除")
ck(book.count() == 1, "C6. 数量没变")

names_before = book.names()
book.add_list("甲")
book.add_list("乙")
book.add_list("丙")
ck(book.names() == names_before + ["甲", "乙", "丙"], f"C7. 三个都加上了（{book.names()}）")
n0 = book.count()
first_name = book.names()[0]
act_before = book.active_name()
book.move(0, n0 - 1)
ck(book.names()[n0 - 1] == first_name, f"C8. 第一个被移到最后（{book.names()}）")
ck(book.active_name() == act_before,
   f"C9. 当前页跟着自己那个槽位走（{act_before} → {book.active_name()}）")
ck(book.name(book.active_index()) == act_before, "C10. 当前页下标与名字一致")

# ---------- 界面 ----------
print("\n[D] 选项卡控件", flush=True)
import main as MP  # noqa: E402

player = MP.MusicPlayerApp(app)
player.show()
app.processEvents()
lw = player.list_win
bk = player.book

# 上面构造 app 时 book 会从（临时）配置恢复 → 重新布一轮场景
for _ in range(bk.count() - 1):
    bk.remove(bk.count() - 1)
bk.rename(0, PlaylistBook.DEFAULT_NAME)
player._sync_tabs()
app.processEvents()

ck(lw.tabs.count() >= 1, f"D1. 选项卡已建（{lw.tabs.count()} 个）")
ck(lw.tabs.tabText(0) == PlaylistBook.DEFAULT_NAME,
   f"D2. 第一个是「{PlaylistBook.DEFAULT_NAME}」（{lw.tabs.tabText(0)}）")
ck(hasattr(lw, "btn_new") and lw.btn_new.text() == "+", "D3. 有「+」按钮")
ck(lw.tabs.isMovable(), "D4. 选项卡可拖拽排序（movable=True）")
ck(lw.tabs.currentIndex() == bk.active_index(), "D5. 当前页与模型一致")

# 「+」是否紧邻最后一个选项卡右侧
gap = lw.btn_new.x() - (lw.tabs.x() + lw.tabs.width())
print(f"    选项卡条宽 {lw.tabs.width()}，「+」左边距 {gap}px", flush=True)
ck(0 <= gap <= 14, f"D6. 「+」紧邻选项卡右侧（间隔 {gap}px）")

# 点「+」→ 模型真的多一个列表，名字是 列表N
n_before = bk.count()
lw.btn_new.click()
app.processEvents()
ck(bk.count() == n_before + 1, f"D7. 点「+」新增了列表（{n_before} → {bk.count()}）")
ck(lw.tabs.count() == bk.count(), f"D8. 选项卡控件同步（{lw.tabs.count()}）")
ck(bk.names()[-1].startswith(PlaylistBook.NEW_PREFIX),
   f"D9. 默认名以「{PlaylistBook.NEW_PREFIX}」开头（{bk.names()[-1]}）")
ck(lw.tabs.currentIndex() == bk.active_index(), "D10. 新增后自动切到新页")

# 右键菜单三项（调 `build_tab_menu` 而不是 `_on_tab_menu`：
# 后者会 `menu.exec()` 真弹菜单并阻塞，探针没法在无人值守下点它）
print("\n[E] 右键选项卡菜单", flush=True)
menu, a_add, a_ren, a_del = lw.build_tab_menu(0)
items = [x.text() for x in menu.actions() if not x.isSeparator()]
print(f"    菜单项：{items}", flush=True)
ck(items == ["增加列表", "修改名称", "删除列表"], "E1. 恰好三项：增加/修改/删除")
ck(a_add.isEnabled(), "E2. 「增加列表」可用")
ck(a_ren.isEnabled(), "E3. 有选项卡时「修改名称」可用")
ck(a_del.isEnabled() or lw.tabs.count() <= 1,
   f"E4. 「删除列表」可用（选项卡数 {lw.tabs.count()}）")
# 只剩一个列表时 → 删除项必须置灰
_saved = lw.tabs.count()
while bk.count() > 1:
    bk.remove(bk.count() - 1)
player._sync_tabs()
app.processEvents()
_m2, _a2, _r2, _d2 = lw.build_tab_menu(0)
ck(bk.count() == 1, f"E5. 已收敛到 1 个列表（{bk.count()}）")
ck(_d2.isEnabled() is False, "E6. 只剩一个列表时「删除列表」置灰")
ck(_r2.isEnabled() is True, "E7. 但「修改名称」仍可用")

# 切换：点选项卡 → 模型当前页跟着变
print("\n[F] 点击选项卡切页", flush=True)
bk.add_list("第二")                    # E 段把列表收成 1 个了，补一个回来
bk.set_active(0)
player._sync_tabs()
app.processEvents()
ck(bk.count() >= 2, f"F0. 至少 2 个列表可供切换（{bk.count()}）")
ck(lw.tabs.currentIndex() == 0, f"F1. 先回到第 0 页（{lw.tabs.currentIndex()}）")
lw.tabs.setCurrentIndex(1)
app.processEvents()
ck(bk.active_index() == 1, f"F2. 点第 2 个选项卡 → 模型当前页=1（{bk.active_index()}）")
ck(lw.list.count() == len(player.playlist),
   f"F3. 列表窗口显示的是新页内容（{lw.list.count()} 行）")

# 拖拽排序：tabMoved 会驱动模型
print("\n[G] 拖拽排序", flush=True)
bk.add_list("末位")
player._sync_tabs()
app.processEvents()
last_name = bk.names()[-1]
n_now = bk.count()
lw.tabs.moveTab(n_now - 1, 0)          # 模拟拖动
app.processEvents()
ck(bk.names()[0] == last_name, f"G1. 模型顺序跟着变（{bk.names()}）")
ck(lw.tabs.tabText(0) == bk.names()[0], "G2. 控件与模型一致")

# ---------- 持久化 ----------
print("\n[H] 持久化（落盘 → 重新构造）", flush=True)
bk.rename(0, "测试甲")
bk.flush()
saved = config.av_load_config().get("local_lists")
ck(isinstance(saved, dict) and isinstance(saved.get("lists"), list),
   f"H1. 配置里写入了 local_lists（{len((saved or {}).get('lists', []))} 个列表）")
ck(saved.get("active") == bk.active_index(),
   f"H2. 记住了当前页（{saved.get('active')} vs {bk.active_index()}）")

live2 = Playlist()
book2 = PlaylistBook(live2)
book2.restore()
ck(book2.count() == bk.count(), f"H3. 列表数恢复（{book2.count()} vs {bk.count()}）")
ck(book2.names() == bk.names(), f"H4. 名字与顺序都恢复（{book2.names()}）")
ck(book2.active_index() == bk.active_index(),
   f"H5. 当前页恢复（{book2.active_index()} vs {bk.active_index()}）")

# 脏数据不能把界面搞崩
book3 = PlaylistBook(Playlist())
book3.restore({"active": 99, "lists": [{"name": "x", "paths": [1, None, "ok"], "index": 5}]})
ck(book3.count() == 1 and book3.active_index() == 0,
   f"H6. 脏数据退化为 1 个列表且下标归 0（{book3.count()}/{book3.active_index()}）")
book4 = PlaylistBook(Playlist())
book4.restore("这不是字典")
ck(book4.count() == 1 and book4.names() == [PlaylistBook.DEFAULT_NAME],
   f"H7. 完全非法的数据 → 退回「{PlaylistBook.DEFAULT_NAME}」")

# 旧版本的「默认」要迁移成新名字（用户 §2026-09-20："「默认」文本修改为本地列表"）
book5 = PlaylistBook(Playlist())
book5.restore({"active": 0, "lists": [
    {"name": "默认", "index": -1, "paths": []},
    {"name": "我的歌", "index": -1, "paths": []}]})
ck(book5.names() == [PlaylistBook.DEFAULT_NAME, "我的歌"],
   f"H8. 旧名「默认」迁移、自定义名保留（{book5.names()}）")

# 切页会停播放
print("\n[I] 切页停播放（单播放流）", flush=True)
stops = []
_real_stop_local = player.engine.stop_local


def _spy_stop_local():
    stops.append(1)
    return _real_stop_local()


# §2026-09-23（用户第 1、7 条）：切列表**只停本地播放**，不再直接 `engine.stop()`
# —— 因为 `stop()` 会 `_clear_online()`，会把在线流（在线音乐/收藏列表）一起打死，
# 用户"一边听在线收藏、一边新建本地列表"就断音。现在走 `stop_local()`。
player.engine.stop_local = _spy_stop_local
try:
    # 必须真的换一页（切到当前页不会触发 active_changed，也就不会有 stop）
    _cur = bk.active_index()
    _other = 1 if _cur != 1 else 0
    ck(_other != _cur, f"I0. 准备切到另一页（{_cur} → {_other}）")
    bk.set_active(_other)
    app.processEvents()
finally:
    player.engine.stop_local = _real_stop_local
ck(bool(stops), f"I1. 切页时调用了 engine.stop_local()（{len(stops)} 次）")

# §2026-09-23 新增：在线流播放中切本地列表 → **不许停**
_SAMPLE = ""
for _cand in (os.path.join(ROOT, "download", "music"), os.path.join(ROOT, "assets")):
    if os.path.isdir(_cand):
        for _fn in sorted(os.listdir(_cand)):
            if os.path.splitext(_fn)[1].lower() in (".mp3", ".wav", ".m4a", ".flac"):
                _SAMPLE = os.path.join(_cand, _fn)
                break
    if _SAMPLE:
        break
if not _SAMPLE:
    print("  ----  I2~I4. 没有样本音频，跳过真链路", flush=True)
else:
    _real_stop = player.engine.stop
    _stops2 = []

    def _spy_stop():
        _stops2.append(1)
        return _real_stop()

    player.engine.stop = _spy_stop
    player.engine.play_url(_SAMPLE, "在线诊断", allow_local=True)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    ck(player.engine.is_online_playing(), "I2. 引擎已进入在线流态")
    try:
        _cur = bk.active_index()
        bk.set_active(1 if _cur != 1 else 0)
        for _ in range(20):
            app.processEvents()
            time.sleep(0.02)
    finally:
        player.engine.stop = _real_stop
    ck(not _stops2 and player.engine.is_online_playing(),
       f"I3. **在线流播放中切本地列表 → 没有被 engine.stop() 打死**"
       f"（stop 调用 {len(_stops2)} 次）")
    ck(player.engine._audio_player.playbackState() == QMediaPlayer.PlayingState,
       "I4. 播放状态仍是 Playing（声音没断）")
    player.engine.stop()

print("\n" + "=" * 74)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
