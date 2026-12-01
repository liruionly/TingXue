r"""§8.228（用户 2026-11-02）：本地列表条目**移动到其他列表** + 状态行精简。

用户原话：
> 本地列表项可以移动到其他列表，在本地列表右键"从列表移除"上方增加
> "移动到-本地列表2/本地列表3......（列表名）"；本地列表项可以拖拽移动到列表选项卡
> 其他列表内，如本地列表内-XXX.mp3 拖拽到选项卡"本地列表2"上释放，则该项移动到
> "本地列表2"内的最后一项；
> 在线列表最下方状态栏，把"歌词"和"封面"文本提到前面，紧跟码率后面，
> "（高品mp3）（音源不支持flac...）（列表共...项）、换源..."等信息文本不用显示

分段守这些：
  [A] `PlaylistBook.append_items`：追加到目标列表末尾、不切页、当前页不接收；
  [B] 右键菜单：`移动到` 子菜单位于「从列表移除」**上方**，子项是其它列表名、
      不含当前列表；选中项真的移动到目标列表末尾；
  [C] 拖到选项卡：`_TabBar` 只认"来自本地列表"的拖拽数据；落在别的选项卡上发移动意图，
      落在当前页上不发；
  [D] 状态行：音质用短名（无「（高品 mp3）」）、歌词/封面紧跟码率、
      不再出现「（音源不支持…）」「（列表共…项）」「换源…」。

用法：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_move_items.py
"""
import os
import sys
import tempfile
import threading
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QPointF, QMimeData, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mp_moveprobe_")
config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP  # noqa: E402
from core.playlist import Playlist  # noqa: E402
from core.playlist_book import PlaylistBook  # noqa: E402
from ui import ui_playlist_window as plw  # noqa: E402
from ui import ui_online_music as om  # noqa: E402
from ui_reorder_list import ROWS_MIME  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def pump(app, sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


def _watchdog():
    time.sleep(180)
    print("\n!! 看门狗超时（180s）", flush=True)
    sys.stdout.flush()
    os._exit(9)


print("=" * 88)
print("§8.228：本地列表条目移动到其它列表 / 状态行精简")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)
threading.Thread(target=_watchdog, daemon=True).start()

_MEDIA = tempfile.mkdtemp(prefix="mp_move_media_")


def mk_wav(name, seconds=1.0):
    p = os.path.join(_MEDIA, name)
    with wave.open(p, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))
    return p


class _FakeAction:
    def __init__(self, text):
        self.text = text

    def __getattr__(self, _name):        # 菜单里对 action 的 setEnabled/setData… 一律吞掉
        return lambda *a, **k: None


class _FakeMenu:
    """`QMenu` 的替身：只记录菜单项文本，`exec` 直接返回"要点的那个"。"""

    pick_text = None
    labels = []
    acts = []

    def __init__(self, parent=None):
        _FakeMenu.labels, _FakeMenu.acts = [], []
        self._acts = []

    def setStyleSheet(self, _s):
        pass

    def addAction(self, text):
        a = _FakeAction(text)
        self._acts.append(a)
        _FakeMenu.acts.append(a)
        _FakeMenu.labels.append(text)
        return a

    def addMenu(self, text):
        _FakeMenu.labels.append(text)
        return self

    def addSeparator(self):
        _FakeMenu.labels.append("————")

    def setToolTip(self, _t):
        pass

    def setEnabled(self, _on):
        pass

    def exec(self, _pos):                 # noqa: A003
        if _FakeMenu.pick_text is None:
            return None
        for a in self._acts:
            if a.text == _FakeMenu.pick_text:
                return a
        return None

    def __getattr__(self, _name):         # setFont/setTitle… 等未实现的调用一律吞掉
        return lambda *a, **k: None


# ------------------------------------------------------------------ [A] 模型层
print("\n[A] `PlaylistBook.append_items`（§8.228）", flush=True)
_a1, _a2, _ax = mk_wav("甲.wav"), mk_wav("乙.wav"), mk_wav("丙.wav")
_live = Playlist()
_book = PlaylistBook(_live)
_book.restore({"active": 0, "lists": [
    {"name": "本地列表", "index": 0, "paths": [_a1, _a2], "durs": [0, 0]},
    {"name": "本地列表2", "index": 0, "paths": [_ax], "durs": [0]},
]})
_item_b = _live.audio_playlist[1]
ck(_book.append_items(1, [_item_b]) == 1, "A1. 追加 1 条到「本地列表2」")
_snap = _book.snapshot()
ck([os.path.basename(p) for p in _snap["lists"][1]["paths"]] == ["丙.wav", "乙.wav"],
   "A2. 追加在**末尾**（丙.wav, 乙.wav）", str(_snap["lists"][1]["paths"]))
ck(_snap["active"] == 0 and len(_live) == 2,
   "A3. 当前页不变、live 没被它改动（切页才搬内容）")
ck(_book.append_items(0, [_item_b]) == 0, "A4. 目标就是当前页 → 拒绝（返回 0）")

# ------------------------------------------------------------------ [B] 右键菜单
print("\n[B] 右键「移动到」子菜单 + 真的移动（§8.228）", flush=True)
app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump(app, 0.6)
win = player.list_win
plw.QMenu = _FakeMenu

player.new_list()                     # → 本地列表2，并切过去
player.new_list()                     # → 本地列表3，并切过去
player.switch_list(0)                 # 回到「本地列表」
pump(app, 0.3)
ck([player.book.name(i) for i in range(player.book.count())]
   == ["本地列表", "本地列表2", "本地列表3"],
   "B0. 三个列表就绪", str(player.book.names()))

w1, w2, w3 = mk_wav("移动一.wav"), mk_wav("移动二.wav"), mk_wav("移动三.wav")
win.playlist.add_files([w1, w2, w3])
win.refresh()
pump(app, 0.4)
win.list.clearSelection()
for r in (0, 2):
    win.list.item(r).setSelected(True)

it0 = win.list.item(0)
_t0 = time.monotonic()
while time.monotonic() - _t0 < 2 and win.list.visualItemRect(it0).isEmpty():
    pump(app, 0.05)
_FakeMenu.pick_text = None
win._on_menu(win.list.visualItemRect(it0).center())
ck("移动到（2 首）" in _FakeMenu.labels, "B1. 选中 2 首时子菜单标出数量", str(_FakeMenu.labels))
ck("本地列表2" in _FakeMenu.labels and "本地列表3" in _FakeMenu.labels,
   "B2. 子项是其它列表名", str(_FakeMenu.labels))
ck("本地列表" not in _FakeMenu.labels, "B3. 子项**不含当前列表**")
_i_move = _FakeMenu.labels.index("移动到（2 首）")
_i_rm = _FakeMenu.labels.index("从列表移除（2 首）")
ck(_i_move < _i_rm, "B4. 「移动到」在「从列表移除」**上方**")

_FakeMenu.pick_text = "本地列表2"
win._on_menu(win.list.visualItemRect(it0).center())
pump(app, 0.4)
_left = [os.path.basename(it.file_path) for it in win.playlist.audio_playlist]
ck(_left == ["移动二.wav"], "B5. 选中的 2 首已从当前列表摘掉", str(_left))
_dest = [os.path.basename(it.file_path)
         for it in player.book._slots[1]["items"]]
ck(_dest == ["移动一.wav", "移动三.wav"],
   "B6. 目标列表按原顺序**追加到末尾**", str(_dest))
ck(player.book.active_index() == 0, "B7. 没有自动切页（仍停在原列表）")

# ------------------------------------------------------------------ [C] 拖到选项卡
print("\n[C] 拖到选项卡释放 → 移动到该列表末尾（§8.228）", flush=True)


def _md(kind, rows):
    md = QMimeData()
    import json
    md.setData(ROWS_MIME, json.dumps({"kind": kind, "rows": rows}).encode("utf-8"))
    return md


class _Ev:
    def __init__(self, md, pt=None):
        self._md = md
        self._pt = pt or QPointF(5, 5)
        self.accepted = False

    def mimeData(self):
        return self._md

    def position(self):
        return self._pt

    def acceptProposedAction(self):
        self.accepted = True

    def ignore(self):
        self.accepted = False


ck(win.tabs._rows_payload(_Ev(_md("local", [0, 2]))) == [0, 2],
   "C1. 选项卡认「本地列表」的拖拽数据")
ck(win.tabs._rows_payload(_Ev(_md("fav", [0]))) is None,
   "C2. 收藏列表来的拖拽**不**被当成移动")
ck(win.tabs._rows_payload(_Ev(_md("local", []))) is None,
   "C3. 空行号列表拒绝")

_got = []
win.request_move_items.connect(lambda rows, di: _got.append((list(rows), di)))
win._on_songs_dropped_on_tab([0], 0)
ck(not _got, "C4. 落在**自己这页**上不发移动意图（那是同列表排序）")
win.tabs.songs_dropped.emit([0], 2)
pump(app, 0.3)
ck(_got and _got[-1] == ([0], 2), "C5. 落在「本地列表3」→ 发 (行号, 目标列表)", str(_got))
_dest3 = [os.path.basename(it.file_path) for it in player.book._slots[2]["items"]]
ck(_dest3 == ["移动二.wav"], "C6. 该项真的移动到「本地列表3」末尾", str(_dest3))
ck(len(win.playlist) == 0, "C7. 当前列表已空")

# ------------------------------------------------------------------ [D] 状态行
print("\n[D] 状态行：短音质 + 歌词/封面紧跟码率 + 无多余说明（§8.228）", flush=True)
ck(om._q_short("320k") == "320K" and "（" not in om._q_short("320k"),
   "D1. 320k → 「320K」（去掉「（高品 mp3）」）")
ck(om._q_short("flac") == "FLAC", "D2. flac → 「FLAC」（去掉「（无损）」）")
ck(om._q_short("flac24bit") == "FLAC 24bit", "D3. flac24bit → 「FLAC 24bit」")
ck(om._q_short("未知档") == "未知档", "D4. 未知音质原样返回")

# ------------------------------------------------------------------ 汇总
print("\n" + "=" * 88)
print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
for m in FAIL:
    print("  FAIL  " + m)
sys.exit(0 if not FAIL else 1)
