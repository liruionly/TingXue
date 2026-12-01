# -*- coding: utf-8 -*-
r"""AUD-027 回归：`audio_start` / `play_url(start_ms=...)` 的**起播 seek** 必须生效。

原缺陷：`_load()` 无条件清空 `_pending_seek_ms`，而 `play_file()` / `play_url()`
都是**先写待定位值再调 `_load()`**，于是 `file-loaded` 时读到永远是 None，
首次起播总是从 0 开始（剪辑起点、切源保持进度、假 EOF 回原位全部失效）。

本探针用 10 秒静音 WAV 实测首拍位置：
  [A] `audio_start=5.0` → 起播后位置应 ≈5s（而不是 0）
  [B] `play_url(start_ms=5000)`（本地缓存路径）→ 同样 ≈5s
  [C] 下一首 `audio_start=0` → 从 0 起播（不能残留上一首的待定位值）

用法：python tests\_probe_mpv_start_seek.py
"""
import os
import sys
import tempfile
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_startseek_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.playlist import MediaItem, Playlist  # noqa: E402

app = QApplication.instance() or QApplication([])

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def pump(sec=0.0):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def pump_until(cond, timeout=8.0):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        app.processEvents()
        try:
            if cond():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.02)
    app.processEvents()
    try:
        return bool(cond())
    except Exception:  # noqa: BLE001
        return False


def make_wav(sec=10):
    path = os.path.join(TMP, "silence_%ds.wav" % sec)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\x00\x00" * 44100 * sec)
    return path


def first_pos(eng, expect_ms):
    """等起播并前进 ~1.2s，返回此刻位置（毫秒）。"""
    pump_until(lambda: eng.is_playing() and eng.position() > 0, 6.0)
    pump(1.2)
    return eng.position()


wav = make_wav(10)
dll = config.find_mpv_dll()
print("     libmpv = %s" % (dll or "(空)"))
if not dll or not os.path.isfile(dll):
    print("  SKIP  libmpv 不可用，跳过")
    raise SystemExit(0)

from core.mpv_engine import MpvEngine  # noqa: E402

pl = Playlist()
pl.audio_playlist = [MediaItem(file_path=wav)]
pl.current_audio_index = 0
eng = None
try:
    eng = MpvEngine(pl)
except Exception as e:  # noqa: BLE001
    print("  SKIP  MpvEngine 构造失败：%r" % (e,))
    raise SystemExit(0)

print("[A] audio_start=5.0 → 首拍位置 ≈ 5 秒")
pl.audio_playlist[0].audio_start = 5.0
try:
    eng.play_file(wav)
    pos = first_pos(eng, 5000)
    print("     time-pos = %d ms" % pos)
    ck(pos >= 4800, "首拍确实从 5s 开始（不是从头播）：%d ms" % pos)
    ck(pos < 8000, "位置没有越过起点太多（说明只在起播时补了一次 seek）：%d ms" % pos)
finally:
    eng.stop()
    pump(0.2)

print("[B] play_url(start_ms=5000)（本地缓存路径）→ 首拍 ≈ 5 秒")
try:
    eng.play_url(wav, title="t", allow_local=True, start_ms=5000)
    pos = first_pos(eng, 5000)
    print("     time-pos = %d ms" % pos)
    ck(pos >= 4800, "缓存切源后保持了进度：%d ms" % pos)
    ck(pos < 8000, "位置没有越过起点太多：%d ms" % pos)
finally:
    eng.stop()
    pump(0.2)

print("[C] 下一首 audio_start=0 → 从 0 起播（无跨曲残留）")
pl.audio_playlist[0].audio_start = 0.0
try:
    eng.play_file(wav)
    pump_until(lambda: eng.is_playing() and eng.position() > 0, 6.0)
    pump(0.4)
    pos = eng.position()
    print("     time-pos = %d ms" % pos)
    ck(pos >= 0 and pos < 2000, "没有残留上一首的待定位值：%d ms" % pos)
finally:
    try:
        eng.close()
    except Exception:  # noqa: BLE001
        pass

print("\n========== 结果：PASS %d / FAIL %d ==========" % (len(PASS), len(FAIL)))
raise SystemExit(1 if FAIL else 0)
