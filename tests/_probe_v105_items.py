# -*- coding: utf-8 -*-
r"""§8.214~§8.219（用户 2026-11-01 六条需求）实机验证。

  [A] 删本地方件时连带删同名 .lrc（§8.214）
  [B] 右键「从列表移除 / 删除文件」作用于**选中项**、支持多选（§8.215）
  [C] 多选删除文件：每个文件 + 同名歌词都删掉（§8.215）
  [D] 右键「转换为 MP3」：原位替换、删原文件、歌词保留、码率按选项（§8.219）
  [E] 下载校验 `_check_downloaded`：时长相符 / 不符 / 坏文件 / 过小（§8.217）
  [F] 在线播放起播后**时长校验**，不符就换源（§8.218）
  [G] 剪辑导出码率下拉（原码率 / 128K / 320K，默认原码率，在音量右侧）（§8.216）
  [H] 本地列表右键「歌词与封面搜索」：按**鼠标指向的那一行**开窗（§8.220）

用法：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_v105_items.py
"""
import array
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_v105_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP                                   # noqa: E402
from ui import ui_playlist_window as plw            # noqa: E402
from ui import ui_online_music as om                # noqa: E402
from editor import audio_editor                     # noqa: E402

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
    time.sleep(240)
    print("\n!! 看门狗超时（240s）", flush=True)
    sys.stdout.flush()
    os._exit(9)


print("=" * 88)
print("§8.214~§8.219：删歌词 / 多选 / 转换为 MP3 / 下载与播放校验 / 导出码率")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)
threading.Thread(target=_watchdog, daemon=True).start()

_MEDIA = tempfile.mkdtemp(prefix="mp_v105_media_")


def mk_wav(name, seconds=30.0, rate=44100, freq=440.0):
    p = os.path.join(_MEDIA, name)
    n = int(seconds * rate)
    amp = 0.4 * 32767
    buf = array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / rate))
                            for i in range(n)))
    with wave.open(p, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(buf.tobytes())
    return p


def mk_lrc(audio_path, text="[00:00.00]测试歌词"):
    p = os.path.splitext(audio_path)[0] + ".lrc"
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


class _FakeBox:
    yes = True
    msgs = []

    @staticmethod
    def yes_no(_p, title, text):
        _FakeBox.msgs.append(("yes_no", title))
        return _FakeBox.yes

    @staticmethod
    def information(_p, title, text):
        _FakeBox.msgs.append(("info", f"{title}｜{text}"))

    @staticmethod
    def warning(_p, title, text):
        _FakeBox.msgs.append(("warn", f"{title}｜{text}"))


class _FakeAction:
    def __init__(self, text):
        self.text = text
        self.enabled = True
        self.tooltip = ""

    def setToolTip(self, t):
        self.tooltip = t

    def setEnabled(self, on):
        self.enabled = bool(on)


class _FakeMenu:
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


def _norm(p):
    try:
        return os.path.normcase(os.path.abspath(p))
    except Exception:  # noqa: BLE001
        return p or ""


app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump(app, 0.6)

win = player.list_win
plw.FramelessMessageBox = _FakeBox


def load(paths, settle=True):
    """清空并重新装一批文件，等布局稳定后返回。

    `settle`：等启动补探跑完（它回填时长后会 `refresh()` 整表，**会清掉选择**）。
    """
    win.playlist.clear_audio()
    win.playlist.add_files(list(paths))
    win.refresh()
    pump(app, 0.35)
    if settle:
        _t0 = time.monotonic()
        while time.monotonic() - _t0 < 20 and getattr(player.prober, "_running", False):
            pump(app, 0.1)
        pump(app, 0.3)


def select(rows):
    win.list.clearSelection()
    for r in rows:
        it = win.list.item(r)
        if it is not None:
            it.setSelected(True)
    return win.selected_indexes()


# ------------------------------------------------------------------ [A] 歌词
print("\n[A] 删本地文件时连带删同名 .lrc（§8.214）", flush=True)
a1 = mk_wav("带歌词的这首.wav", 6.0)
l1 = mk_lrc(a1)
load([a1])
ck(os.path.isfile(l1), "A0. 前置：同名 .lrc 已存在")
_FakeBox.msgs = []
win._delete_files([0])
pump(app, 0.5)
ck(not os.path.isfile(a1), "A1. 音频文件被删掉")
ck(not os.path.isfile(l1), "A2. **同名歌词也一并删掉**")
ck(len(win.playlist) == 0, f"A3. 列表该条已移除（{len(win.playlist)}）")

# ------------------------------------------------------------------ [B] 多选
print("\n[B] 右键作用于选中项 + 多选（§8.215）", flush=True)
b1 = mk_wav("第一首.wav", 4.0, freq=330)
b2 = mk_wav("第二首.wav", 4.0, freq=550)
b3 = mk_wav("第三首.wav", 4.0, freq=770)
load([b1, b2, b3])
ck(select([0, 2]) == [0, 2], "B1. 列表支持多选（选中 0/2 行）")
plw.QMenu = _FakeMenu
_FakeMenu.pick_text = None
# 右键落在已选中的第 0 行 → 菜单应按**选中项**（2 首）来
it0 = win.list.item(0)
_t0 = time.monotonic()
while time.monotonic() - _t0 < 2 and win.list.visualItemRect(it0).isEmpty():
    pump(app, 0.05)
win._on_menu(win.list.visualItemRect(it0).center())
ck("从列表移除（2 首）" in _FakeMenu.labels,
   "B2. 菜单文案显示选中数量", str(_FakeMenu.labels))
ck("删除文件（2 首）" in _FakeMenu.labels, "B3. 「删除文件」同样按选中数量")
ck("转换为 MP3" in _FakeMenu.labels, "B4. 菜单里有「转换为 MP3」子菜单")

_FakeMenu.pick_text = "从列表移除（2 首）"
win._on_menu(win.list.visualItemRect(it0).center())
pump(app, 0.4)
ck(len(win.playlist) == 1 and _norm(win.playlist.audio_playlist[0].file_path) == _norm(b2),
   "B5. **只移除选中的那 2 首**，未选中的留下",
   str([os.path.basename(x.file_path) for x in win.playlist.audio_playlist]))
ck(os.path.isfile(b1) and os.path.isfile(b3), "B6. 「从列表移除」不碰磁盘文件")
ck(os.path.isfile(b2), "B7. 未选中的那首文件当然还在")

# 右键落在**未选中**的行 → 先把选择切到该行（否则会误删别处已选的）
load([b1, b2, b3])
select([1, 2])
ck(win.selected_indexes() == [1, 2], "B8. 前置：已选中 1/2 两行")
_FakeMenu.pick_text = None
it0 = win.list.item(0)
_t0 = time.monotonic()
while time.monotonic() - _t0 < 2 and win.list.visualItemRect(it0).isEmpty():
    pump(app, 0.05)
win._on_menu(win.list.visualItemRect(it0).center())
ck(win.selected_indexes() == [0], "B9. 右键未选中行 → 选择切到该行",
   str(win.selected_indexes()))
ck("从列表移除" in _FakeMenu.labels and "从列表移除（2 首）" not in _FakeMenu.labels,
   "B10. 菜单按新的单选状态出文案（不是「2 首」）", str(_FakeMenu.labels))

# ------------------------------------------------------------------ [C] 多选删除
print("\n[C] 多选「删除文件」：文件 + 歌词都删（§8.215）", flush=True)
c1 = mk_wav("待删1.wav", 5.0, freq=660)
c2 = mk_wav("待删2.wav", 5.0, freq=880)
lc1, lc2 = mk_lrc(c1), mk_lrc(c2)
load([c1, mk_wav("留下的.wav", 5.0), c2])
ck(select([0, 2]) == [0, 2], "C0. 选中 0/2 两行（中间那首不选）")
_FakeBox.msgs = []
win._delete_files(win.selected_indexes())
pump(app, 0.5)
ck(not os.path.isfile(c1) and not os.path.isfile(c2), "C1. 两个文件都被删掉")
ck(not os.path.isfile(lc1) and not os.path.isfile(lc2), "C2. 两个同名歌词也被删掉")
ck(len(win.playlist) == 1, f"C3. 只移除被删的 2 条（剩 {len(win.playlist)}）")
ck(os.path.isfile(win.playlist.audio_playlist[0].file_path), "C4. 未选中的那首文件还在")
ck(not [m for m in _FakeBox.msgs if m[0] == "info"], "C5. 没有弹删除失败", str(_FakeBox.msgs))

# ------------------------------------------------------------------ [D] 转换 MP3
print("\n[D] 右键「转换为 MP3」：原位替换 + 删原文件 + 歌词保留（§8.219）", flush=True)
d1 = mk_wav("待转换.wav", 8.0, freq=523)
ld1 = mk_lrc(d1)
d2 = mk_wav("后面那首.wav", 6.0, freq=784)
load([d1, d2])
for it in win.playlist.audio_playlist:      # 先写时长，便于校验"设置跟着走"
    if _norm(it.file_path) == _norm(d1):
        it.duration = 8.0
win.refresh()
pump(app, 0.2)
ck(win.playlist.audio_playlist[0].file_path == d1, "D0. 前置：待转换的排在第 0 行")
_FakeBox.msgs = []
win._convert_to_mp3([0], 128)
_t0 = time.monotonic()
while time.monotonic() - _t0 < 60 and win._conv_thread is not None:
    pump(app, 0.1)
pump(app, 0.3)
ck(win._conv_thread is None, "D1. 转换跑完（后台线程已收尾）")
p0 = win.playlist.audio_playlist[0]
ck(p0.file_path.lower().endswith(".mp3"), "D2. 第 0 行换成了 .mp3", p0.file_path)
ck(os.path.isfile(p0.file_path), "D3. 转换出的 mp3 真的存在")
ck(not os.path.isfile(d1), "D4. 原文件已删除")
ck(win.playlist.audio_playlist[1].file_path == d2, "D5. **仍排在原位置**（第 1 行没被顶走）")
ck(os.path.isfile(os.path.splitext(d1)[0] + ".lrc"), "D6. 同名歌词保留（换了扩展名仍同名）")
ck(abs(p0.duration - 8.0) < 1e-6, f"D7. 用户设置的时长跟着走（{p0.duration}）")
_br = audio_editor.probe_info(p0.file_path).get("bitrate") or 0
ck(112000 <= _br <= 144000, f"D8. 码率按 128K 导出（实测 {_br / 1000:.0f}kbps）")

# ------------------------------------------------------------------ [E] 下载校验
print("\n[E] 下载校验（§8.217）", flush=True)
e1 = mk_wav("校验用.wav", 30.0)
ok, act, why = om._check_downloaded(e1, 30000)
ck(ok and abs(act - 30.0) < 0.5, f"E1. 时长一致 → 通过（实测 {act:.1f}s）")
ok2, _act2, why2 = om._check_downloaded(e1, 60000)
ck(not ok2 and "时长不符" in why2, "E2. 时长差太多 → 判「版本不对」", why2)
bad = os.path.join(_MEDIA, "坏文件.mp3")
with open(bad, "wb") as f:
    f.write(b"\0" * (100 * 1024))
ok3, _a3, why3 = om._check_downloaded(bad, 30000)
ck(not ok3 and "坏文件" in why3, "E3. 读不出时长 → 判坏文件", why3)
tiny = os.path.join(_MEDIA, "过小.mp3")
with open(tiny, "wb") as f:
    f.write(b"\0" * 1024)
ok4, _a4, why4 = om._check_downloaded(tiny, 30000)
ck(not ok4 and "过小" in why4, "E4. 文件过小 → 判坏文件", why4)
ok5, _a5, _w5 = om._check_downloaded(e1, 0)
ck(ok5, "E5. 没有元数据时长 → 只做坏文件校验（放行）")
ck(om._duration_tolerance(10.0) == 5.0 and om._duration_tolerance(300.0) == 15.0,
   "E6. 容差 = max(5 秒, 5%)")

# ------------------------------------------------------------------ [F] 播放时长校验
print("\n[F] 在线播放起播后时长校验（§8.218）", flush=True)


class _FakePlayer:
    def __init__(self, dur):
        self._dur = dur

    def online_play_state(self):
        return {"dur": self._dur, "pos": 1200, "err": "", "invalid": False,
                "media_status": "Loaded", "playing": True}


ow = player.online_win
_calls = []
_orig_fail = ow._fo_fail_off
ow._fo_fail_off = lambda pend, reason: _calls.append(reason)
# 起播成功分支还会连带"整首缓存 / 收藏计时"两个副作用：探针里全部哑掉（不联网）
ow._cache_after_play = lambda pend: None
ow._fav_heal_duration = lambda dur: None
ow._fav_on_play_ok = lambda: None
ow._current_song = ow._current_song if hasattr(ow, "_current_song") else {}


def tick(dur_ms, expect_ms):
    _calls.clear()
    ow._play_token = 11
    ow._fo_pending = {"token": 11, "player": _FakePlayer(dur_ms),
                      "label": "播放中：测试", "duration": expect_ms}
    ow._fo_tick()
    return list(_calls)


_c = tick(130000, 130000)
ck(not _c and ow._fo_pending is None, "F1. 时长一致 → 校验通过（状态落「播放中」）")
_c = tick(40000, 130000)
ck(bool(_c) and "不符" in _c[0], "F2. **时长不符 → 换源**", str(_c))
_c = tick(129000, 130000)
ck(not _c, "F3. 差 1 秒（容差内）→ 不换源")
ow._fo_pending = None
ow._fo_fail_off = _orig_fail

# 本地缓存那条路径也要带上元数据时长（否则校验形同虚设）
try:
    import inspect
    src = inspect.getsource(om.OnlineMusicDialog._play_local_cached)
    inspect_ok = '"duration"' in src
except Exception:  # noqa: BLE001
    inspect_ok = False
ck(inspect_ok, "F4. 本地缓存播放也把元数据时长放进了起播校验")

# ------------------------------------------------------------------ [G] 码率下拉
print("\n[G] 剪辑导出码率下拉（§8.216）", flush=True)
try:
    from PySide6.QtCore import QPoint
    from editor.ui_audio_player_widget import AudioPlayerWidget
    wdg = AudioPlayerWidget()
    wdg.resize(600, 300)
    wdg.show()
    pump(app, 0.3)
    items = [(wdg.combo_bitrate.itemText(i), wdg.combo_bitrate.itemData(i))
             for i in range(wdg.combo_bitrate.count())]
    ck(items == [("原码率", None), ("128K", 128), ("320K", 320)],
       "G1. 三个选项与顺序正确", str(items))
    ck(wdg.combo_bitrate.currentData() is None, "G2. 默认「原码率」")
    x_vol = wdg.lbl_volume_pct.mapTo(wdg, QPoint(0, 0)).x()
    x_cb = wdg.combo_bitrate.mapTo(wdg, QPoint(0, 0)).x()
    ck(x_cb > x_vol, f"G3. 就在音量百分比**右侧**（{x_vol} → {x_cb}）")
    wdg.close()
except Exception as e:  # noqa: BLE001
    ck(False, "G1~G3. 剪辑控件构建失败", str(e)[:120])

# ------------------------------------------------------------------ [H] 歌词与封面搜索
print("\n[H] 右键「歌词与封面搜索」= 针对**鼠标指向的那一行**（§8.220）", flush=True)
from ui import ui_lyric_search as lys          # noqa: E402

h1 = mk_wav("要搜词的那首 - 某歌手.wav", 7.0, freq=880)
h2 = mk_wav("别的那首.wav", 5.0, freq=660)
load([h1, h2])


class _StubDlg:
    """替身：真窗一开就联网搜，探针不能让它跑起来。只记下**开窗参数**。"""
    last = None

    def __init__(self, **kw):
        _StubDlg.last = kw

    def exec(self):            # noqa: A003
        return 0


_orig_dlg = lys.LyricSearchDialog
lys.LyricSearchDialog = _StubDlg
it0 = win.list.item(0)
_t0 = time.monotonic()
while time.monotonic() - _t0 < 2 and win.list.visualItemRect(it0).isEmpty():
    pump(app, 0.05)
select([1])                     # 故意让**另一行**处于选中：菜单必须按"鼠标指向"走
_FakeMenu.pick_text = None
win._on_menu(win.list.visualItemRect(it0).center())
ck("歌词与封面搜索" in _FakeMenu.labels, "H1. 菜单里有「歌词与封面搜索」")

got = []
win.request_lyric_search_item.connect(lambda r: got.append(r))
_FakeMenu.pick_text = "歌词与封面搜索"
win._on_menu(win.list.visualItemRect(it0).center())
pump(app, 0.3)
ck(got == [0], f"H2. 发出的是**鼠标指向那一行**的下标（{got}）")

kw = _StubDlg.last or {}
ck(kw.get("song_name") == "要搜词的那首", "H3. 曲名按那一行的文件算",
   repr(kw.get("song_name")))
ck(kw.get("keyword") == "要搜词的那首 某歌手", "H4. 关键词 = 曲名 + 歌手",
   repr(kw.get("keyword")))
ck(kw.get("song_key") == _norm(h1), "H5. 歌词记忆身份键 = 那一行的路径",
   repr(kw.get("song_key")))
_ms = int(kw.get("target_duration") or 0)
ck(6500 <= _ms <= 7500, f"H6. 排候选用的是那一行的时长（{_ms}ms ≈ 7s）")

lrc1 = os.path.splitext(h1)[0] + ".lrc"
lrc2 = os.path.splitext(h2)[0] + ".lrc"
ok, msg = kw["on_apply"]("[00:01.00]新搜的歌词", {"key": "k1", "name": "n1",
                                                  "platform": "wy"})
ck(ok, "H7. 歌词写入成功", msg)
ck(os.path.isfile(lrc1), "H8. **写到指向那一首**的同名 .lrc")
if os.path.isfile(lrc1):
    with open(lrc1, encoding="utf-8") as f:
        ck("新搜的歌词" in f.read(), "H9. 写入内容正确")
ck(not os.path.isfile(lrc2), "H10. 没动列表里另一首")

_fake_png = b"\x89PNG\r\n\x1a\n" + b"x" * 200
okc, msgc = kw["on_apply_cover"](_fake_png, {"name": "c1", "platform": "wy"})
ck(okc, "H11. 封面应用成功", msgc)
try:
    from core import cover_memory as _cm
    ck(_cm.get(_cm.keys_for(path=h1, title=kw.get("song_name"))) is not None,
       "H12. 封面记忆落在**指向那一首**的路径键上")
    ck(_cm.get(_cm.keys_for(path=h2, title="别的那首")) is None,
       "H13. 没写到另一首")
except Exception as e:  # noqa: BLE001
    ck(False, "H12~H13. 封面记忆检查失败", str(e)[:120])

lys.LyricSearchDialog = _orig_dlg

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
player.quit()
shutil.rmtree(_MEDIA, ignore_errors=True)
shutil.rmtree(_PERSIST_TMP, ignore_errors=True)
os._exit(0 if not FAIL else 1)
