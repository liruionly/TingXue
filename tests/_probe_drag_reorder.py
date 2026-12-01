# -*- coding: utf-8 -*-
r"""§8.199 拖拽排序（本地列表项 / 收藏列表项）。

用户原话：
> 本地列表项与收藏列表项应能拖拽顺序

分段守这些：
  [A] 模型层 `Playlist.move_many`：单行/多行块搬、当前曲按**对象身份**跟着走、
      原地放回不算"动过"。
  [B] 模型层 `online_favorites.move`：顺序即用户数据 → **立刻落盘**，重读一致。
  [C] 控件层 `ReorderListWidget` 的落点算法：落在某行**下半截**=插到它后面、
      空白处=追加末尾、拖到最上=插到 0；**Qt 模型一动不动**（不能让它自己搬行）。
  [D] 本地列表窗端到端：拖完顺序变、显示序号重排 1..N、正在播的那首**不换歌**。
  [E] 收藏页端到端：拖完收藏仓顺序变并落盘、会话下标 `_fav_index` 跟着当前这首走。

**全程离线**：不起真实拖拽（离屏平台跑不了 `QDrag`），直接调 `perform_drop(rows, pos)`
—— 那正是 `dropEvent` 里算完落点之后调的那个函数。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_drag_reorder.py
"""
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

from PySide6.QtCore import QObject, QPoint, Qt, Signal   # noqa: E402
from PySide6.QtWidgets import QApplication               # noqa: E402

import config                                            # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_drag_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")

import online_favorites as fav                           # noqa: E402
from core.playlist import MediaItem, Playlist            # noqa: E402
from ui.ui_playlist_window import PlaylistWindow, _ROLE_INDEX   # noqa: E402
from ui_reorder_list import ReorderListWidget            # noqa: E402
import ui.ui_online_music as om                          # noqa: E402


class _NoopWorker:
    """把后台 worker 换成空壳：本探针不联网（起播/搜索/取址一概不需要）。"""

    def __init__(self, token, kind, **kw):
        pass

    def start(self):
        pass


om._SimpleWorker = _NoopWorker

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


app = QApplication([])


def pump(sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


# ==================================================== [A] Playlist.move_many
print("\n[A] 本地模型：move_many 的顺序与「当前曲不换歌」", flush=True)

pl = Playlist()
pl.load([MediaItem(file_path=f"F:/fake/{c}.mp3") for c in "ABCDE"], 2)
names = lambda: [it.file_name for it in pl.audio_playlist]   # noqa: E731
ck(names() == ["A.mp3", "B.mp3", "C.mp3", "D.mp3", "E.mp3"], f"A0. 起始顺序正确（{names()}）")
ck(pl.current_audio_index == 2, "A1. 起始当前曲下标 = 2（C）")

ck(pl.move_many([0], 3) is True, "A2. 把第 1 行挪到第 4 位 → 算动过")
ck(names() == ["B.mp3", "C.mp3", "D.mp3", "A.mp3", "E.mp3"], f"A3. 顺序（{names()}）")
ck(pl.current_audio_index == 1 and pl.current_audio.file_name == "C.mp3",
   f"A4. ★ 当前曲仍是 C，下标跟着变成 1（实际 {pl.current_audio_index} / "
   f"{pl.current_audio.file_name}）")

ck(pl.move_many([2, 3], 0) is True, "A5. 多选整块 [2,3] 拖到最前 → 算动过")
ck(names() == ["D.mp3", "A.mp3", "B.mp3", "C.mp3", "E.mp3"], f"A6. 顺序（{names()}）")
ck(pl.current_audio.file_name == "C.mp3" and pl.current_audio_index == 3,
   f"A7. ★ 当前曲还是 C（下标 {pl.current_audio_index}）")

_before = names()
ck(pl.move_many([1], 1) is False, "A8. 原地放回 → 返回 False（不触发刷新）")
ck(names() == _before, "A9. 顺序没变")
ck(pl.move_many([], 0) is False and pl.move_many([0, 1, 2, 3, 4], 0) is False,
   "A10. 空选择 / 全选 都不算动过")

pl.move_many([0], 4)
ck(names() == ["A.mp3", "B.mp3", "C.mp3", "E.mp3", "D.mp3"], f"A11. 拖到末尾（{names()}）")

# ==================================================== [B] online_favorites.move
print("\n[B] 收藏仓：move 落盘（顺序就是顺序播放的顺序）", flush=True)


def song(i):
    return {"id": f"s{i}", "name": f"曲目{i}", "artist": "某歌手", "duration": 1000 * i,
            "qualitys": ["320k"], "extra": {}} 


for i in (1, 2, 3, 4):
    fav.add(song(i), "kw")
keys = lambda: [it["key"] for it in fav.all_items()]          # noqa: E731
ck(keys() == ["kw:s1", "kw:s2", "kw:s3", "kw:s4"], f"B0. 收藏顺序（{keys()}）")

ck(fav.move([0], 3) is True, "B1. 把第 1 首拖到末尾 → 算动过")
ck(keys() == ["kw:s2", "kw:s3", "kw:s4", "kw:s1"], f"B2. 内存顺序（{keys()}）")

_path = os.path.join(TMP, "online_favorites.json")
_disk = json.load(open(_path, encoding="utf-8"))
ck([i["key"] for i in _disk["items"]] == keys(),
   "B3. ★ 已经落盘（不是只改了内存）")

fav._state = None                     # 逼它从磁盘重读，验持久化
ck(keys() == ["kw:s2", "kw:s3", "kw:s4", "kw:s1"],
   f"B4. ★ 重读磁盘顺序一致（{keys()}）")

ck(fav.move([1, 2], 0) is True, "B5. 多选 [1,2] 拖到最前")
ck(keys() == ["kw:s3", "kw:s4", "kw:s2", "kw:s1"], f"B6. 顺序（{keys()}）")
ck(fav.move([0], 0) is False, "B7. 原地放回 → False（不白写盘）")

# ==================================================== [C] 落点算法
print("\n[C] ReorderListWidget：落点算得对，而且**不动 Qt 模型**", flush=True)

lw = ReorderListWidget()
for i in range(6):
    lw.addItem(f"行{i}")
lw.resize(240, 320)
lw.show()
pump(0.2)

got = []
lw.rows_dropped.connect(lambda rows, dst: got.append((list(rows), dst)))


def rect(row):
    return lw.visualRect(lw.model().index(row, 0))


def bottom_of(row):
    r = rect(row)
    return QPoint(r.center().x(), r.bottom())


def top_of(row):
    r = rect(row)
    return QPoint(r.center().x(), r.top())


ck(lw.dragEnabled() and lw.acceptDrops() and lw.showDropIndicator(),
   "C1. 控件开了拖动 / 接收拖放 / 插入位置横线")

lw.perform_drop([0], bottom_of(2))
ck(got and got[-1] == ([0], 2),
   "C2. ★ 落在第 3 行下半截 → (rows=[0], dst=2)（拿出去之后的下标）" f" 实际 {got[-1:]}")
ck(lw.count() == 6 and lw.item(0).text() == "行0",
   "C3. ★ Qt 模型完全没动（我们自己搬，不让它重建行 —— 否则序号/行控件都会坏）")

lw.perform_drop([4], bottom_of(5))
ck(got[-1] == ([4], 5), f"C4. 拖到最后一行的下半截 → dst=5（实际 {got[-1]}）")

n_before = len(got)
lw.perform_drop([1, 2], QPoint(10, rect(5).bottom()))
ck(len(got) == n_before + 1 and got[-1] == ([1, 2], 4),
   f"C5. ★ 多选 [1,2] 拖到末尾 → dst=4（6 行拿掉 2 行）实际 {got[-1]}")

lw.perform_drop([3], top_of(0))
ck(got[-1] == ([3], 0), f"C6. 拖到最上面 → dst=0（实际 {got[-1]}）")

n_before = len(got)
ck(lw.perform_drop([2], top_of(2)) is False and len(got) == n_before,
   "C7. 落在自己上半截 → 不算动过、也不发信号")
ck(lw.perform_drop([], QPoint(10, 10)) is False, "C8. 空行号列表 → False")

# --- dropEvent 真路径：落库**推迟一轮**（避免在拖放过程中重建列表） ---
from PySide6.QtCore import QMimeData, QPointF, QUrl            # noqa: E402
from PySide6.QtGui import QDropEvent                            # noqa: E402

_md = QMimeData()
_md.setData("application/x-qabstractitemmodeldatalist", b"\x00")
n_before = len(got)
lw._drag_rows = [0]
lw.dropEvent(QDropEvent(QPointF(bottom_of(2)), Qt.MoveAction, _md,
                        Qt.LeftButton, Qt.NoModifier))
ck(len(got) == n_before, "C9. ★ dropEvent 当场**不发信号**（推到下一轮事件才落地）")
pump(0.05)
ck(len(got) == n_before + 1 and got[-1] == ([0], 2),
   f"C10. ★ 下一轮事件里落地，落点仍是 (rows=[0], dst=2)（实际 {got[-1:]}）")
ck(lw.count() == 6, "C11. 全程没让 Qt 搬行")

_src = open(os.path.join(ROOT, "ui", "ui_reorder_list.py"), encoding="utf-8").read()
ck("i.row() for i in indexes" in _src
   and "self.row(i) for i in" not in _src and "self.row(i)" not in _src,
   "C13. ★ startDrag 从 QModelIndex 上取行号（`QListWidget.row()` 只收 item，"
   "传 index 会抛 TypeError → 拖拽整个失效）")

_fd = []
lw.files_dropped.connect(lambda paths: _fd.append(list(paths)))
_md2 = QMimeData()
_md2.setUrls([QUrl.fromLocalFile("F:/x/歌.mp3")])
lw.dropEvent(QDropEvent(QPointF(10, 10), Qt.CopyAction, _md2,
                        Qt.LeftButton, Qt.NoModifier))
ck(_fd == [["F:/x/歌.mp3"]], f"C12. 外部文件拖进来 → files_dropped（{_fd}）")
lw.close()

# ==================================================== [D] 本地列表窗端到端
print("\n[D] 本地列表窗：拖完顺序 / 显示序号 / 当前曲", flush=True)

pl2 = Playlist()
pl2.load([MediaItem(file_path=f"F:/fake/{c}.mp3") for c in "ABCDE"], 2)
win = PlaylistWindow(pl2)
win.resize(340, 440)
win.show()
pump(0.25)


def win_names():
    return [win.list.item(i).data(Qt.UserRole) for i in range(win.list.count())]


def win_index_numbers():
    return [win.list.item(i).data(_ROLE_INDEX) for i in range(win.list.count())]


ck(win_names() == ["A.mp3", "B.mp3", "C.mp3", "D.mp3", "E.mp3"],
   f"D0. 列表显示顺序（{win_names()}）")
ck(win_index_numbers() == [1, 2, 3, 4, 5], "D1. 显示序号 1..5")

r3 = win.list.visualRect(win.list.model().index(3, 0))
win.list.perform_drop([0], QPoint(r3.center().x(), r3.bottom()))
pump(0.1)
ck(win_names() == ["B.mp3", "C.mp3", "D.mp3", "A.mp3", "E.mp3"],
   f"D2. ★ 拖拽落地后列表顺序（{win_names()}）")
ck([it.file_name for it in pl2.audio_playlist] == win_names(),
   "D3. 模型与显示一致（不是只挪了界面）")
ck(win_index_numbers() == [1, 2, 3, 4, 5], "D4. ★ 显示序号已重排 1..5（Qt 自己搬行的话这里是乱的）")
ck(pl2.current_audio.file_name == "C.mp3" and pl2.current_audio_index == 1,
   f"D5. ★ 正在播的还是 C（模型下标 {pl2.current_audio_index}）")
ck(win.playing_row() == 1, f"D6. 高亮行跟着当前曲（{win.playing_row()}）")

win.close()

# ==================================================== [E] 收藏页端到端
print("\n[E] 收藏页：拖完收藏仓顺序 / 会话下标跟着当前这首", flush=True)


class _FakeMW(QObject):
    theme_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.players = {}
        self.zone_a = None
        self.dark_mode = True


fav.clear()
for i in (1, 2, 3, 4):
    fav.add(song(i), "kw")

dlg = om.OnlineMusicDialog(main_window=_FakeMW(), parent=None)
dlg.resize(560, 620)
dlg.show()
pump(0.3)

ck(dlg.fav_list.count() == 4, f"E0. 收藏页 4 行（{dlg.fav_list.count()}）")
ck(dlg.fav_list.dragEnabled() and dlg.fav_list.acceptDrops(),
   "E1. 收藏列表开了拖拽排序")


def fav_names():
    return [fav.all_items()[i]["name"] for i in range(fav.count())]


def fav_row_names():
    return [dlg.fav_list.item(i).data(Qt.UserRole).get("name")
            for i in range(dlg.fav_list.count())]


# 模拟"正在播第 2 首收藏"（真实场景：双击播放后 _on_play 会置这几个值）
dlg._fav_session = True
dlg._sess_source = "fav"
dlg._fav_index = 1
dlg._refresh_fav_list()
pump(0.1)
ck(dlg._fav_now_key() == "kw:s2", f"E2. 当前会话曲是 kw:s2（{dlg._fav_now_key()}）")

r = dlg.fav_list.visualRect(dlg.fav_list.model().index(3, 0))
dlg.fav_list.perform_drop([1], QPoint(r.center().x(), r.bottom()))
pump(0.15)

ck(fav_names() == ["曲目1", "曲目3", "曲目4", "曲目2"],
   f"E3. ★ 收藏仓顺序已重排（{fav_names()}）")
ck(fav_row_names() == fav_names(), f"E4. 收藏页显示与仓一致（{fav_row_names()}）")
ck(dlg._fav_index == 3 and dlg._fav_now_key() == "kw:s2",
   f"E5. ★ 会话下标跟着当前这首走（_fav_index={dlg._fav_index}，"
   f"键={dlg._fav_now_key()}）")
ck(dlg.fav_list.currentRow() == 3,
   f"E6. 正在播的那一行仍高亮（currentRow={dlg.fav_list.currentRow()}）")

_disk = json.load(open(os.path.join(TMP, "online_favorites.json"), encoding="utf-8"))
ck([i["key"] for i in _disk["items"]] == ["kw:s1", "kw:s3", "kw:s4", "kw:s2"],
   "E7. ★ 拖完立刻落盘（关程序也不丢顺序）")

# ==================================================== [F] 拖拽图 30% 不透明度
print("\n[F] 拖拽图：被抓取的那块要半透明（用户原话：30%）", flush=True)

lw_f = dlg.fav_list
r1 = lw_f.visualRect(lw_f.model().index(0, 0))
r2 = lw_f.visualRect(lw_f.model().index(1, 0))
rect_f = r1.united(r2)
shot_f = lw_f.viewport().grab(rect_f)
ghost_f = lw_f._ghost_pixmap(rect_f)
ck(ghost_f.size() == shot_f.size(),
   f"F1. 拖拽图尺寸与截图一致（{ghost_f.size()} vs {shot_f.size()}）")
ck(abs(ghost_f.devicePixelRatio() - shot_f.devicePixelRatio()) < 1e-6,
   f"F2. ★ DPR 与原图一致（{ghost_f.devicePixelRatio()}）—— 不一致高 DPI 下会缩到左上角")

_img_s, _img_g = shot_f.toImage(), ghost_f.toImage()
_ratios = []
for _y in range(2, _img_s.height(), max(1, _img_s.height() // 10)):
    for _x in range(2, _img_s.width(), max(1, _img_s.width() // 10)):
        _a = _img_s.pixelColor(_x, _y).alpha()
        if _a >= 200:
            _ratios.append(_img_g.pixelColor(_x, _y).alpha() / _a)
ck(bool(_ratios), "F3. 能取到不透明像素用来比透明度")
_avg = (sum(_ratios) / len(_ratios)) if _ratios else 0.0
ck(bool(_ratios) and abs(_avg - 0.3) <= 0.05,
   f"F4. ★ 不透明度≈30%（实测 {_avg * 100:.1f}%，样本 {len(_ratios)} 个）")
ck(rect_f.height() >= r1.height() + r2.height() - 2,
   f"F5. 多选整块时拖拽图是两行并集（高 {rect_f.height()} vs 单行 {r1.height()}）")

_src_f = open(os.path.join(ROOT, "ui", "ui_reorder_list.py"), encoding="utf-8").read()
ck("p.setOpacity(0.3)" in _src_f, "F6. 源码里写的就是 0.3")
ck("super().startDrag(actions)" not in _src_f,
   "F7. ★ 不再调 Qt 默认起拖（那张不透明图会盖掉我们的）")
ck("drag.setPixmap(self._ghost_pixmap(rect))" in _src_f, "F8. 起拖用的是半透明图")
ck("ghost.setDevicePixelRatio(shot.devicePixelRatio())" in _src_f,
   "F9. 防回退：新画布设了与原图相同的 DPR")

# 收藏页每行挂着行内控件按钮，点中心会落到子控件上；这里用干净的列表点一次
_lw_p = ReorderListWidget()
for _t in ("甲", "乙", "丙"):
    _lw_p.addItem(_t)
_lw_p.resize(200, 120)
_lw_p.show()
pump(0.15)
_pt = _lw_p.visualRect(_lw_p.model().index(1, 0)).center()
_lw_p._press_pos = None
# 真实鼠标事件是先给 viewport 再由 QAbstractScrollArea 转进来的；直接发给 viewport
from PySide6.QtCore import QEvent, QPointF                # noqa: E402
from PySide6.QtGui import QMouseEvent                     # noqa: E402
QApplication.sendEvent(_lw_p.viewport(), QMouseEvent(
    QEvent.MouseButtonPress, QPointF(_pt), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
ck(_lw_p._press_pos is not None
   and (_lw_p._press_pos - _pt).manhattanLength() <= 3,
   f"F10. 按下位置被记下（拖拽图抓取点用它，{_lw_p._press_pos}）")
_lw_p.close()

dlg.close()

# ==================================================== 汇总
print("\n" + "=" * 70)
print(f"PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
if FAIL:
    print("FAIL 明细：")
    for m in FAIL:
        print("  - " + m)
print("=" * 70)
sys.exit(0 if not FAIL else 1)
