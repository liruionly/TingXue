# -*- coding: utf-8 -*-
r"""诊断：**播放时内存不停增长**（用户：本地 ~2MB/s、在线 1h ~3GB）。

三段bisect（同一首本地文件，各跑一段，量 RSS 斜率 + Python 对象块数）：
  [A] 抽头开 + **空 sink**（只计数）      → 泄漏在 引擎/抽头 本身？
  [B] 抽头开 + **真 ListMeter.push_pcm**  → 泄漏在 FFT/电平那条？
  [C] 抽头关（对照）                      → 应该不涨

RSS 用 kernel32.K32GetProcessMemoryInfo（上一版用 psapi.GetProcessMemoryInfo 返回 0 = 没调起来）。
另外 `sys.getallocatedblocks()` 区分"Python 侧持有"还是"原生(ctypes/mpv/Qt)分配"。
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

_TMP = tempfile.mkdtemp(prefix="mp_mem_")
import config  # noqa: E402

config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])


class _PMC(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.K32GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PMC), wt.DWORD]
_k32.K32GetProcessMemoryInfo.restype = wt.BOOL
_k32.GetCurrentProcess.restype = wt.HANDLE


def rss_mb():
    c = _PMC()
    c.cb = ctypes.sizeof(c)
    if not _k32.K32GetProcessMemoryInfo(_k32.GetCurrentProcess(), ctypes.byref(c), c.cb):
        raise OSError("GetProcessMemoryInfo failed: %s" % ctypes.get_last_error())
    return c.WorkingSetSize / 1048576.0


print("[sanity] RSS = %.1f MB  (应 ≈ 150~300)" % rss_mb(), flush=True)


def find_sample():
    cands = []
    for r in (os.path.join(ROOT, "download"), os.path.join(ROOT, "lx_audio_cache")):
        for dp, _dn, fns in os.walk(r):
            for fn in sorted(fns):
                if fn.lower().endswith(config.AUDIO_EXTENSIONS):
                    cands.append((os.path.getsize(os.path.join(dp, fn)), os.path.join(dp, fn)))
    cands.sort(reverse=True)
    return cands[0][1] if cands else ""


SAMPLE = find_sample()
print("样本：%s (%.1f MB)" % (SAMPLE, os.path.getsize(SAMPLE) / 1e6), flush=True)

from core.mpv_engine import MpvEngine  # noqa: E402
from core.playlist import Playlist  # noqa: E402


def pump(sec):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < sec:
        app.processEvents()
        time.sleep(0.005)


STAT = {"frames": 0, "samples": 0, "maxs": 0}


def cnt_sink(mono, rate):
    STAT["frames"] += 1
    STAT["samples"] += len(mono)
    STAT["maxs"] = max(STAT["maxs"], len(mono))


def phase(label, seconds, mode, step=10.0):
    """mode: 'engine' | 'meter' | 'off'"""
    STAT.update(frames=0, samples=0, maxs=0)
    eng = MpvEngine(Playlist())
    if mode == "engine":
        eng.set_pcm_sink(cnt_sink)
    elif mode == "meter":
        from core.list_meter import ListMeter
        meter = ListMeter(object())          # 只有 push_pcm 会被用到
        eng.set_pcm_sink(meter.push_pcm)
    else:
        eng.set_pcm_sink(cnt_sink)
        eng._tap._available = False          # 就地判为"不可用" → poll 直接 None
    eng.play_file(SAMPLE)
    pump(2.0)
    import gc
    gc.collect()
    base, bblk = rss_mb(), sys.getallocatedblocks()
    print("\n=== [%s] mode=%s  RSS=%.1f MB  py-blocks=%d" % (label, mode, base, bblk), flush=True)
    t0 = time.time()
    last = base
    while time.time() - t0 < seconds:
        pump(step)
        now = rss_mb()
        print("  t=%4.0fs RSS=%7.1f (+%7.1f) py-blocks=%9d(Δ%+8d) frames=%5d max/帧=%5d"
              % (time.time() - t0, now, now - base, sys.getallocatedblocks(),
                 sys.getallocatedblocks() - bblk, STAT["frames"], STAT["maxs"]), flush=True)
        last = now
    el = max(1e-9, time.time() - t0)
    rate = (last - base) / el * 60.0
    per_frame = ((last - base) * 1048576.0 / STAT["frames"]) if STAT["frames"] else 0
    print("  >>> [%s] %.1f MB/分钟 (%.2f MB/s)  frames=%d  每帧≈%d B  单帧≈%d 采样"
          % (label, rate, rate / 60.0, STAT["frames"], per_frame, STAT["maxs"]), flush=True)
    eng.stop()
    pump(0.3)
    eng.close()
    return rate, per_frame, STAT["maxs"]


_A = float(os.environ.get("MEM_A_SEC", "35"))
_B = float(os.environ.get("MEM_B_SEC", "35"))
_C = float(os.environ.get("MEM_C_SEC", "20"))
a = phase("A 引擎+抽头", _A, "engine") if _A > 0 else (0.0, 0, 0)
b = phase("B +ListMeter", _B, "meter") if _B > 0 else (0.0, 0, 0)
c = phase("C 抽头关", _C, "off") if _C > 0 else (0.0, 0, 0)

print("\n" + "#" * 76, flush=True)
print("A 引擎+抽头 ：%.1f MB/分钟  每帧≈%d B（单帧 %d 采样）" % (a[0], a[1], a[2]), flush=True)
print("B +ListMeter：%.1f MB/分钟  每帧≈%d B" % (b[0], b[1]), flush=True)
print("C 抽头关    ：%.1f MB/分钟" % c[0], flush=True)
print("#" * 76, flush=True)
sys.stdout.flush()
os._exit(0)
