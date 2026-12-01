# -*- coding: utf-8 -*-
r"""CPU 归因探针（§2026-09-22 用户报"打包后卡顿、声音卡顿"）。

回答两个问题：
  1. 播放时 CPU 到底多高？**开发版 vs 打包版**是否同量级（打包版实测 ~100% 单核）。
  2. 这些 CPU 花在**哪个回调**上（逐回调计时归因，而不是猜）。

分三态测量：**空闲 → 本地播放 → 在线播放**，每态同时给出
`time.process_time()` 增量（=整进程 CPU 秒数）与各热点回调的累计耗时。

用法：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_cpu_playback.py
"""
import os
import shutil
import struct
import sys
import tempfile
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_cpu_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP                          # noqa: E402
from core import list_meter as lm          # noqa: E402
from core import lx_bridge as lb           # noqa: E402
from core import spectrum as sp            # noqa: E402

app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()


def pump(sec, on_tick=None):
    """跑事件循环 `sec` 秒（每 tick 回调一次，用于采样）。"""
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        if on_tick:
            on_tick(time.monotonic() - t0)
        time.sleep(0.02)


pump(0.8)


# ---------------------------------------------------------------- 逐回调计时
_STATS = {}


def _wrap(cls, name, label):
    orig = getattr(cls, name, None)
    if orig is None:
        return
    st = _STATS.setdefault(label, {"n": 0, "t": 0.0})
    if getattr(orig, "_cpu_wrapped", False):
        return

    def wrapper(*a, **k):
        t = time.perf_counter()
        try:
            return orig(*a, **k)
        finally:
            st["n"] += 1
            st["t"] += time.perf_counter() - t

    wrapper._cpu_wrapped = True
    setattr(cls, name, wrapper)


_wrap(lm.ListMeter, "_on_buffer", "_on_buffer(音频线程·每缓冲)")
_wrap(lm.ListMeter, "_check_stale", "_check_stale(看门狗 50ms)")
_wrap(lm, "read_buffer_mono", "read_buffer_mono(解 PCM·唯一一趟)")
# §2026-09-22 **再次踩到同一个坑**：`list_meter` 里是**裸导入**的 `spectrum` 模块
# （`from spectrum import SpectrumAnalyzer`），而本探针 `from core import spectrum as sp`
# 拿到的是**另一个类对象** —— 插桩插在没人用的那一份上，于是 FFT 一直是 0 次调用，
# 让人误以为"FFT 不要钱"。从**活对象**反查类才不会错（同 §8.90 记的那条）。
_SPA = type(player.meter._analyzer)
_print_note = f"  插桩分析器: {_SPA.__module__}.{_SPA.__name__}"
_wrap(_SPA, "process_mono", "Spectrum.process_mono(FFT)")
_wrap(_SPA, "_push_mono", "Spectrum._push_mono(环形缓冲)")
# 兼容入口（正常路径不再走这两个；若计数>0 说明还有人在重解）
_wrap(_SPA, "process", "Spectrum.process(旧·兼容入口)")
_wrap(_SPA, "_push", "Spectrum._push(旧·兼容入口)")
# 注：`_buffer_peak` / `buffer_to_mono_floats` 已于 §2026-09-22 从 list_meter 删除
# （生产路径早已不走它们），所以这里不再插桩。
# 外壳：阴影现在是**缓存位图**，绘制期只该有 paintEvent 的位块传输，
# `_rebuild_shadow` 只在轮廓变时被调（正常播放期应为 0 次 —— 若每帧都有，说明缓存没生效）
_Shell = type(player.player_win.window())
_wrap(_Shell, "paintEvent", "Shell.paintEvent(阴影位图 blit)")
_wrap(_Shell, "_rebuild_shadow", "Shell._rebuild_shadow(烘阴影·应≈0)")

# §2026-09-22 关键修正：**必须从活对象取类**再插桩。
# 本项目是"双路导入"（`ui/ui_info_panel.py` 既能当 `ui.ui_info_panel` 又能当裸
# `ui_info_panel` 导入），应用用的是**裸导入**那一份。我原来写
# `from ui.ui_info_panel import InfoPanel` 拿到的是**另一个类对象**，插桩插在
# 没人用的那份上 —— 于是 `_tick_spectrum` / `set_bands` / `paintEvent` 全报 0 次调用
# （正是文档 §8.72.4 记的那个坑）。从实例反查类就不会错。
_InfoPanel = type(player.player_win.info)
_SpectrumWidget = type(player.player_win.info._spectrum)
_PlayerWindow = type(player.player_win)
_wrap(_InfoPanel, "_tick_spectrum", "_tick_spectrum(20Hz)")
_wrap(_SpectrumWidget, "set_bands", "SpectrumWidget.set_bands")
_wrap(_SpectrumWidget, "paintEvent", "SpectrumWidget.paintEvent")
_wrap(_InfoPanel, "paintEvent", "InfoPanel.paintEvent")
_wrap(_PlayerWindow, "_refresh", "PlayerWindow._refresh(5Hz)")
print(f"  插桩类: InfoPanel={_InfoPanel.__module__}.{_InfoPanel.__name__}  "
      f"SpectrumWidget={_SpectrumWidget.__module__}{_print_note}", flush=True)


def measure(label, sec, on_tick=None):
    for s in _STATS.values():
        s["n"] = 0
        s["t"] = 0.0
    c0 = time.process_time()
    pump(sec, on_tick)
    cpu = time.process_time() - c0
    print(f"\n===== {label} =====", flush=True)
    print(f"  CPU: {cpu / sec * 100:.1f}% 单核（{cpu:.2f}s / {sec}s）", flush=True)
    rows = sorted(_STATS.items(), key=lambda kv: -kv[1]["t"])
    for name, s in rows[:10]:
        pct = (s["t"] / sec) * 100
        if s["n"] == 0 and s["t"] == 0:
            continue
        print(f"    {name:<34} 调用 {s['n']:>7} 次  累计 {s['t'] * 1000:>9.1f} ms"
              f"  = {pct:>6.2f}% 单核", flush=True)
    return cpu


# ---------------------------------------------------------------- 素材
music = tempfile.mkdtemp(prefix="mp_cpu_music_")
wav = os.path.join(music, "cpu_probe.wav")
with wave.open(wav, "wb") as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(44100)
    n = 44100 * 45
    buf = bytearray()
    for i in range(n):
        v = int(9000 * (0.62 * __import__("math").sin(2 * 3.14159 * 440 * i / 44100)
                        + 0.28 * __import__("math").sin(2 * 3.14159 * 1379 * i / 44100)))
        buf += struct.pack("<hh", v, v)
    w.writeframes(bytes(buf))

# ---------------------------------------------------------------- ① 空闲
measure("① 空闲（没在播）", 12)

# ---------------------------------------------------------------- ② 本地播放
player.playlist.add_files([wav])
player.playlist.set_current_index(0)
player.engine.play_index(0)
pump(2.0)
print(f"\n[本地] playing={player.engine.is_playing()}  "
      f"pos={player.engine.position()}ms", flush=True)


def _guard(t):
    if t > 8 and not player.engine.is_playing():
        player.engine.play_index(0)


measure("② 本地播放", 14, _guard)
player.engine.stop()
pump(1.5)

# ---------------------------------------------------------------- ③ 在线播放
print("\n[在线] 取直链…", flush=True)
ok_online = False
try:
    for plat in ("kw", "wy", "tx"):
        try:
            songs = lb.search(plat, "爱情主演", limit=5, page=1)
        except Exception:  # noqa: BLE001
            songs = []
        if not songs:
            continue
        s = songs[0]
        r = lb.resolve_url(plat, s.get("id"), quality=(s.get("qualitys") or [None])[0],
                           name=s.get("name", ""), refresh=True)
        url = (r or {}).get("url") or ""
        if not url:
            continue
        print(f"  [{plat}] {s.get('name')} -> {url[:60]}…", flush=True)
        if player.engine.play_url(url, s.get("name") or ""):
            ok_online = True
            break
except Exception as e:  # noqa: BLE001
    print(f"  取址异常：{str(e)[:120]}", flush=True)

if ok_online:
    pump(3.0)
    measure("③ 在线播放（HTTP 流）", 14)
    player.engine.stop()
    # ④ 同一首歌**下载到本地**再放：用来判定"HTTP 流式播放"本身是不是 CPU 大头
    try:
        import urllib.request
        ext = ".m4a" if ".m4a" in url.lower() else ".mp3"
        local = os.path.join(music, "same_song" + ext)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as r, open(local, "wb") as f:
            shutil.copyfileobj(r, f, 262144)
        print(f"\n  已下载同曲到本地：{os.path.getsize(local) / 1e6:.2f} MB", flush=True)
        player.playlist.add_files([local])
        idx = len(player.playlist.audio_playlist) - 1
        player.playlist.set_current_index(idx)
        player.engine.play_index(idx)
        pump(3.0)
        measure("④ 同一首·本地文件播放", 14)
        player.engine.stop()
    except Exception as e:  # noqa: BLE001
        print(f"  [skip] 本地对照失败：{str(e)[:120]}", flush=True)
else:
    print("  [skip] 在线取址失败，跳过该态", flush=True)

print("\n" + "=" * 78, flush=True)
sys.stdout.flush()
player.quit()
shutil.rmtree(music, ignore_errors=True)
shutil.rmtree(_PERSIST_TMP, ignore_errors=True)
os._exit(0)
