r"""§8.230（用户 2026-11-05）：切换本地列表时播放**不中断**。

用户原话：
> 本地列表中，切换列表时，播放要求不中断，依然按照循环模式播放，直到播放另一个列表文件时才切换；

分段守这些：
  [A] 影子播放队列：切页前把引擎队列摘成独立 Playlist；切页不停播；
      自动下一首仍留在原列表；切回原列表自动对齐；点播当前列表才换回 live；
      在线流/已停止状态不摘。
  [B] 窗口侧：`_queue()` 取值、`_on_list_changed` 的空列表停播守卫、`_on_loop` 轮转影子队列。
  [C] 真 App + mpv 冒烟：播放中切列表 → 队列脱离且不停播；点播新列表 → 队列换回。

用法：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_list_switch_play.py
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
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mp_qswitch_")
config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication  # noqa: E402

import main as MP  # noqa: E402
from core.playlist import Playlist  # noqa: E402
from core.playlist_book import PlaylistBook  # noqa: E402
from ui import ui_player_window as pwmod  # noqa: E402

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


def wait_until(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return True
        app.processEvents()
        time.sleep(0.02)
    return bool(cond())


def _watchdog():
    time.sleep(180)
    print("\n!! 看门狗超时（180s）", flush=True)
    sys.stdout.flush()
    os._exit(9)


print("=" * 88)
print("§8.230：切换本地列表时播放不中断（影子播放队列）")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)
threading.Thread(target=_watchdog, daemon=True).start()

_MEDIA = tempfile.mkdtemp(prefix="mp_qswitch_media_")


def mk_wav(name, seconds=1.0):
    p = os.path.join(_MEDIA, name)
    with wave.open(p, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))
    return p


class _FakeEngine:
    """引擎替身：只实现 `_detach_play_queue` 用到的读数 + 播放推进。"""

    def __init__(self, playlist):
        self.playlist = playlist
        self._online = False
        self.playing = False
        self.dur = 0
        self.stop_local_calls = 0
        self.played = []

    def is_online_playing(self):
        return bool(self._online)

    def is_playing(self):
        return bool(self.playing)

    def duration(self):
        return int(self.dur)

    def play_index(self, index):
        self.played.append(int(index))
        self.playlist.current_audio_index = int(index)
        self.playlist.current_changed.emit(int(index))
        return True

    def next(self):
        items = self.playlist.audio_playlist
        if not items:
            return
        idx = self.playlist.current_audio_index
        if idx < 0:
            idx = 0
        self.play_index((idx + 1) % len(items))

    def stop_local(self):
        self.stop_local_calls += 1

    def stop(self):
        self.stop_local_calls += 1


class _FakeWin:
    def __init__(self):
        self.track_calls = 0

    def _on_track_changed(self, *_a):
        self.track_calls += 1


class _Host:
    """把 `MusicPlayerApp` 的队列方法绑到一个轻量宿主上（不建窗口/引擎）。"""

    _play_queue_idle = MP.MusicPlayerApp._play_queue_idle
    _same_as_play_queue = MP.MusicPlayerApp._same_as_play_queue
    _detach_play_queue = MP.MusicPlayerApp._detach_play_queue
    _attach_play_queue = MP.MusicPlayerApp._attach_play_queue
    _maybe_reattach_play_queue = MP.MusicPlayerApp._maybe_reattach_play_queue
    _sync_play_queue_mode = MP.MusicPlayerApp._sync_play_queue_mode
    _on_list_switched = MP.MusicPlayerApp._on_list_switched
    switch_list = MP.MusicPlayerApp.switch_list
    new_list = MP.MusicPlayerApp.new_list
    delete_list = MP.MusicPlayerApp.delete_list
    _play_index = MP.MusicPlayerApp._play_index

    def __init__(self, live, book, engine):
        self.playlist = live
        self.book = book
        self.engine = engine
        self._play_queue = None
        self.player_win = _FakeWin()
        self.tabs_calls = 0

    def _sync_tabs(self):
        self.tabs_calls += 1


# ------------------------------------------------------------------ [A] 影子队列
print("\n[A] 影子播放队列（切页不停播、循环留在原列表）", flush=True)
_a, _b, _c, _d = mk_wav("甲.wav"), mk_wav("乙.wav"), mk_wav("丙.wav"), mk_wav("丁.wav")
live = Playlist()
book = PlaylistBook(live)
book.restore({"active": 0, "lists": [
    {"name": "本地列表", "index": 0, "paths": [_a, _b], "durs": [0, 0]},
    {"name": "本地列表2", "index": 0, "paths": [_c], "durs": [0]},
    {"name": "本地列表3", "index": 0, "paths": [_d], "durs": [0]},
]})
live.audio_loop_mode = "one"
live.audio_volume = 55
live.audio_mute = True
live.bind_audio_device_id = "dev-x"
_items0 = list(live.audio_playlist)
_engine = _FakeEngine(live)
_engine.playing, _engine.dur = True, 1200
host = _Host(live, book, _engine)

host.switch_list(1)
_q = host._play_queue
ck(_engine.playlist is not live and _q is not None,
   "A1. 播放中切列表 → 引擎队列脱离 live（换成影子队列）")
ck([os.path.basename(it.file_path) for it in live.audio_playlist] == ["丙.wav"],
   "A1b. 可见列表已换成「本地列表2」", str([it.file_name for it in live.audio_playlist]))
ck(_engine.stop_local_calls == 0, "A1c. 切页**没有**调 stop_local（R1 不中断）")
ck(all(x is y for x, y in zip(_q.audio_playlist, _items0)),
   "A2. 影子队列与 list0 是**同一批 MediaItem 对象**")
ck(_q.current_audio_index == 0, "A2b. 当前下标复制（0）", str(_q.current_audio_index))
ck(_q.audio_loop_mode == "one", "A2c. 循环模式复制（单曲循环）", _q.audio_loop_mode)
ck(_q.audio_volume == 55 and _q.audio_mute is True,
   "A2d. 音量/静音复制", f"{_q.audio_volume}/{_q.audio_mute}")
ck(_q.bind_audio_device_id == "dev-x", "A2e. 输出设备 id 复制")
ck(_q.name == "本地列表", "A2f. 影子队列记住来源列表名", _q.name)

_engine.next()                        # 模拟"当前曲播完 → 列表循环下一首"
ck(_q.current_audio_index == 1
   and os.path.basename(_q.current_audio.file_path) == "乙.wav",
   "A3. 自动下一首仍在**原列表**推进（乙.wav）",
   f"{_q.current_audio_index}/{_q.current_audio.file_name if _q.current_audio else '-'}")
ck(len(live.audio_playlist) == 1
   and os.path.basename(live.audio_playlist[0].file_path) == "丙.wav",
   "A3b. 可见列表完全没被播放推进影响")
ck(host.player_win.track_calls >= 1, "A3c. 影子队列换曲 → 窗口收到 track_changed 通知",
   str(host.player_win.track_calls))

host.switch_list(2)
ck(host._play_queue is _q, "A4. 影子播放中再切第 3 个列表 → 不重复摘取（同一个影子）")
ck([os.path.basename(it.file_path) for it in live.audio_playlist] == ["丁.wav"],
   "A4b. 可见列表已换成「本地列表3」")

host.switch_list(0)
ck(_engine.playlist is live and host._play_queue is None,
   "A5. 切回原列表 → 自动换回 live")
ck(live.current_audio_index == 1, "A5b. live 下标同步到正在播的那首（1）",
   str(live.current_audio_index))

host._play_index(0)
ck(_engine.playlist is live and _engine.played[-1] == 0,
   "A6. 点播当前列表 → 换回 live 并按该下标播放（R3）")

_engine.playlist = live
_engine._online, _engine.playing, _engine.dur = True, True, 1000
host.switch_list(1)
ck(_engine.playlist is live and host._play_queue is None,
   "A7. 在线流播放中切列表 → 不摘队列（旧行为不变）")

_engine._online, _engine.playing, _engine.dur = False, False, 0
_engine.playlist = live
host.switch_list(2)
ck(_engine.playlist is live and host._play_queue is None,
   "A8. 已停止（无时长/未播放）→ 不摘队列")

_n = _engine.stop_local_calls
host._on_list_switched(2)
ck(_engine.stop_local_calls == _n, "A9. `_on_list_switched` 本身不再停播")

# ------------------------------------------------------------------ [B] 窗口侧
print("\n[B] 主窗口读取「播放队列」", flush=True)
app = QApplication([])


class _BWin:
    _queue = pwmod.PlayerWindow._queue
    _on_list_changed = pwmod.PlayerWindow._on_list_changed
    _on_loop = pwmod.PlayerWindow._on_loop

    def __init__(self, playlist, engine):
        self.playlist = playlist
        self.engine = engine
        self.reloads = 0
        self.refreshes = 0

    def reload_lyric(self):
        self.reloads += 1

    def _refresh(self, force_icons=False):
        self.refreshes += 1


class _NoPlaylistEngine:
    pass


_live_b = Playlist()
_shadow_b = Playlist()
_fake_b = _FakeEngine(_shadow_b)
_fake_b.playing, _fake_b.dur = True, 1000
w = _BWin(_live_b, _NoPlaylistEngine())
ck(w._queue() is _live_b, "B1a. 引擎没有 `playlist` 属性 → 回退 live")
w.engine = _fake_b
ck(w._queue() is _shadow_b, "B1b. 引擎有 `playlist` → 返回它（即影子队列）")

_empty_live = Playlist()
_fake_empty = _FakeEngine(_shadow_b)
_fake_empty.playing, _fake_empty.dur = True, 1000
w2 = _BWin(_empty_live, _fake_empty)
_n0 = _fake_empty.stop_local_calls
w2._on_list_changed()
ck(_fake_empty.stop_local_calls == _n0 and w2.reloads == 0,
   "B2a. 脱离状态 + 可见列表为空 → **不停播**",
   f"{_fake_empty.stop_local_calls}/{w2.reloads}")
_fake_empty.playlist = _empty_live
w2._on_list_changed()
ck(_fake_empty.stop_local_calls == _n0 + 1 and w2.reloads == 1,
   "B2b. 队列就是 live 且为空 → 仍然停播（旧行为未回归）")

_live_m = Playlist()
_shadow_m = Playlist()
_shadow_m.add_files([_a])
_shadow_m.audio_loop_mode = "list"
_live_m.audio_loop_mode = "list"
_fake_m = _FakeEngine(_shadow_m)
w3 = _BWin(_live_m, _fake_m)
w3._on_loop()
ck(_shadow_m.audio_loop_mode != "list"
   and _live_m.audio_loop_mode == _shadow_m.audio_loop_mode,
   "B3. 脱离时循环按钮轮转影子队列，并把 live 模式回写一致",
   f"{_shadow_m.audio_loop_mode}/{_live_m.audio_loop_mode}")

# ------------------------------------------------------------------ [C] 真 App 冒烟
print("\n[C] 真 App + mpv：切列表不断播 / 点播换回", flush=True)
_w0, _w1 = mk_wav("C1.wav", 2.0), mk_wav("C2.wav", 2.0)
player = MP.MusicPlayerApp(app)
pump(app, 0.4)
player.playlist.add_files([_w0])
player.new_list()
player.playlist.add_files([_w1])
player.switch_list(0)
pump(app, 0.2)
ck([os.path.basename(it.file_path) for it in player.playlist.audio_playlist] == ["C1.wav"],
   "C0. 两个列表各就绪 1 首", str([it.file_name for it in player.playlist.audio_playlist]))

player._play_index(0)
_ok = wait_until(app, lambda: player.engine.duration() > 0, 6.0)
ck(_ok, "C1. 本地曲真的起播（引擎有总时长）",
   f"dur={player.engine.duration()} playing={player.engine.is_playing()}")

_orig_stop = player.engine.stop_local
_stops = []


def _count_stop():
    _stops.append(1)
    return _orig_stop()


player.engine.stop_local = _count_stop
player.switch_list(1)
pump(app, 0.5)
ck(player.engine.playlist is not player.playlist and player._play_queue is not None,
   "C2. 播放中切列表 → 引擎队列脱离 live")
ck(len(_stops) == 0, "C2b. 切页**没有**停播（R1）", f"stop_local={len(_stops)}")
ck([os.path.basename(it.file_path) for it in player.playlist.audio_playlist] == ["C2.wav"],
   "C2c. 可见列表已换成「本地列表2」")

player._play_index(0)
pump(app, 0.5)
ck(player.engine.playlist is player.playlist and player._play_queue is None,
   "C3. 点播新列表 → 播放队列换回 live（R3）")
ck(len(_stops) == 0, "C3b. 换队列时也没有停播", f"stop_local={len(_stops)}")

try:
    player.book.flush()
except Exception:  # noqa: BLE001
    pass

print("\n" + "=" * 88)
print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
if FAIL:
    for m in FAIL:
        print("  FAIL  " + m)
print("=" * 88, flush=True)
sys.exit(1 if FAIL else 0)
