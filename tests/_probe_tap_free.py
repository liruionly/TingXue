# -*- coding: utf-8 -*-
r"""§8.173：**PCM 抽头每帧必须释放 mpv 的 node** —— 否则内存一直涨。

用户报："在线播放时内存不停增长…… 另一台电脑长时间（超1小时）在线播放，内存 3000M 左右"，
补充"本地播放也涨，每秒 2M 左右"。

根因：`mpv_get_property(..., MPV_FORMAT_NODE, ...)` 的内容是 **mpv 侧 malloc** 的，
按契约必须由调用方 `mpv_free_node_contents()` 释放。抽头每帧读一次、30 帧/秒，
不释放就是每帧漏一整块 `samples`。

  [A] 能力在位：DLL 有 `mpv_free_node_contents`、`_MpvLib` 已声明它
  [B] ★ **确定性**：抽头每读一帧就**真的调了一次**释放（用 spy 包住那个 C 函数计数）
  [C] ★ **内存上界**：连续播 30s，RSS 增长必须远小于"没释放"时的量级
      （修复前实测 0.71 MB/s ⇒ 30s 约 21MB；修复后 <2MB。阈值取 8MB：
       两边都留足余量，不会假阴也不会假阳）
  [D] 抽头功能本身没被改坏：仍能取到帧、采样率/单声道口径不变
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

_TMP = tempfile.mkdtemp(prefix="mp_tapfree_")
import config  # noqa: E402

config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config.save_audio_opts(normalize="off", fade_in=0.0)      # 本探针只验抽头

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])
PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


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
    _k32.K32GetProcessMemoryInfo(_k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return c.WorkingSetSize / 1048576.0


def pump(sec):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < sec:
        app.processEvents()
        time.sleep(0.005)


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
if not SAMPLE:
    print("没有样本，跳过（该探针需要一首长一点的本地音频）")
    sys.exit(0)
note("样本：%s (%.1f MB)" % (SAMPLE, os.path.getsize(SAMPLE) / 1e6))

from core.mpv_engine import MpvEngine  # noqa: E402
from core.pcm_tap import PcmTap  # noqa: E402
from core.playlist import Playlist  # noqa: E402

# ================================================================ [A] 能力在位
print("[A] 释放能力在位")
eng = MpvEngine(Playlist())
ck(getattr(eng._lib, "can_free_node", False) is True,
   "A1. `_MpvLib.can_free_node` 为真（DLL 有 `mpv_free_node_contents` 且已声明 argtypes）")
ck(callable(getattr(eng._lib.dll, "mpv_free_node_contents", None)),
   "A2. DLL 真的导出 `mpv_free_node_contents`")
ck(hasattr(PcmTap, "_free_node") and hasattr(PcmTap, "_parse"),
   "A3. `PcmTap` 有 `_free_node` / `_parse`（读-解-还 三段分开了）")

# ================================================================ [B][C] 播放实测
print()
print("[B][C] 真播 30s：每帧都释放 + 内存不涨")
STAT = {"frames": 0, "samples": 0, "freed": 0, "polls": 0}
eng.set_pcm_sink(lambda mono, rate: STAT.update(frames=STAT["frames"] + 1,
                                                samples=STAT["samples"] + len(mono)))

# ★ spy 包住那个 C 函数：既计数、又真的转发给原函数（不改变行为）
_orig_free = eng._lib.dll.mpv_free_node_contents


def _spy(ptr):
    STAT["freed"] += 1
    return _orig_free(ptr)


eng._lib.dll.mpv_free_node_contents = _spy

ck(eng.play_file(SAMPLE), "B0. 起播本地文件")
pump(2.0)
import gc  # noqa: E402
gc.collect()
base = rss_mb()
# ⚠ 三个计数器**必须一起清零**：上一版只清了 `freed` 没清 `frames`，
#   于是 `frames` 多算了起播后那 2 秒的约 35 帧 → 假红（B2）。
STAT.update(frames=0, samples=0, freed=0)
t0 = time.time()
while time.time() - t0 < 30.0:
    pump(5.0)
    print("    t=%4.0fs RSS=%7.1f (+%6.1f) frames=%5d freed=%5d"
          % (time.time() - t0, rss_mb(), rss_mb() - base, STAT["frames"], STAT["freed"]),
          flush=True)
grow = rss_mb() - base
polls = getattr(eng._tap, "polls", 0)

ck(STAT["frames"] > 100, "B1. 真取到帧（frames=%d）" % STAT["frames"])
ck(STAT["freed"] >= STAT["frames"],
   "B2. ★★ **每取一帧都释放了一次**（freed=%d ≥ frames=%d）—— 这正是泄漏的修法"
   % (STAT["freed"], STAT["frames"]))
ck(grow < 8.0,
   "C1. ★★ 播 30s 内存增长 %.1f MB < 8 MB（修复前这一条必红：0.71MB/s ⇒ 约 21MB）" % grow)
note("对照：修复前 43 MB/分钟；本次实测 %.1f MB / 30s" % grow)

# ================================================================ [D] 功能没坏
print()
print("[D] 抽头功能本身没被改坏")
got = eng._tap.poll()
ck(got is not None and len(got) == 2 and len(got[0]) > 0 and got[1] > 0,
   "D1. 仍能取到 `(mono, rate)`（帧长 %s、采样率 %s）"
   % (len(got[0]) if got else "-", got[1] if got else "-"))
ck(all(isinstance(v, float) for v in (got[0][:50] if got else [])),
   "D2. mono 仍是 float 列表（口径没变）")
r1 = eng._tap.poll()
ck(r1 is None, "D3. 同一帧不会重复投递（pts 去重仍在）")

eng.stop()
pump(0.3)
eng.close()

print()
print("=" * 74)
print("结果：PASS %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
