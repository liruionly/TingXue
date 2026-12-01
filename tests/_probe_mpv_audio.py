# -*- coding: utf-8 -*-
r"""libmpv vs 现有 Qt 引擎：**系统负载下谁更不卡**（§8.161 实验，探索性）。

为什么写这个：用户的核心诉求是"系统负载大时别卡"。听雪现在用 QMediaPlayer（Qt Multimedia
的 FFmpeg 后端），音频喂数据的线程在 Qt 里、我们控制不到；而 libmpv 是现成的完整播放后端、
支持 WASAPI 独占模式。**换不换后端，先用数字回答。**

客观指标（不靠耳朵）：播放中按 50Hz 采 `position()`，看它是不是**停滞**。
`QMediaPlayer` 的 position 与 mpv 的 `time-pos` 都是"已播到哪"，音频出现 underrun 时
系统会先放一段静音、时钟**不再前进** → 表现为"一段时间里位置一动不动"，之后继续。
量两件事：**最长停滞**（毫秒，占播放时长的百分比）与**最大单步跳变**。

四（五）组对照，同一首本地文件、同一个默认设备（WASAPI 共享模式）：
  [Qt 空载] / [Qt 满载] / [mpv 共享 空载] / [mpv 共享 满载] / [mpv 独占 满载]

"满载"＝起 N 个**忙进程**（不是线程！线程会被 Python 的 GIL 拖住、量不准）。

另外顺手验两个**真实集成风险**（真做起来一定会撞到）：
  · Qt/PySide6 会不会把 `LC_NUMERIC` 改掉 —— mpv 要求它是 "C"，否则 `mpv_create()` 直接返回 NULL
  · WASAPI 独占模式在这台机器上能不能真的起播（`--audio-exclusive=yes`）

用法：
    set TX_LIBMPV=D:\AVPLAYER\bin\libmpv-2.dll
    set TX_SAMPLE=D:\path\to\song.flac
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_mpv_audio.py
环境变量都可省：DLL 默认找 `D:\AVPLAYER\bin\libmpv-2.dll`；样本默认从本地音频缓存里挑。
"""
import ctypes
import glob
import locale
import os
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

_ORIG_PERSIST = getattr(config, "AV_PERSIST_DIR", "")     # 覆盖之前先记住（用来找样本）
TMP = tempfile.mkdtemp(prefix="mp_mpvexp_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.audio_engine import AudioEngine  # noqa: E402
from core.playlist import Playlist  # noqa: E402

DLL = os.environ.get("TX_LIBMPV") or r"D:\AVPLAYER\bin\libmpv-2.dll"
DUR_S = float(os.environ.get("TX_DUR", "12"))
LOAD_N = int(os.environ.get("TX_LOAD", "0")) or max(2, (os.cpu_count() or 4) - 1)
SAMPLE = os.environ.get("TX_SAMPLE") or ""
RATE_HZ = 50.0

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  SKIP  %s" % msg, flush=True)


# ================================================================ mpv 极简 ctypes 绑定
MPV_FORMAT_DOUBLE = 5


class Mpv:
    """够用就好的 libmpv 绑定（create / option / init / command / get / set / destroy）。"""

    def __init__(self, dll_path):
        self.dll = ctypes.WinDLL(dll_path)
        d = self.dll
        d.mpv_create.restype = ctypes.c_void_p
        d.mpv_initialize.argtypes = [ctypes.c_void_p]
        d.mpv_initialize.restype = ctypes.c_int
        d.mpv_set_option_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        d.mpv_set_option_string.restype = ctypes.c_int
        d.mpv_set_property_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        d.mpv_set_property_string.restype = ctypes.c_int
        d.mpv_command.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p)]
        d.mpv_command.restype = ctypes.c_int
        d.mpv_get_property.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                                       ctypes.c_void_p]
        d.mpv_get_property.restype = ctypes.c_int
        d.mpv_get_property_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        d.mpv_get_property_string.restype = ctypes.c_void_p
        d.mpv_free.argtypes = [ctypes.c_void_p]
        d.mpv_terminate_destroy.argtypes = [ctypes.c_void_p]
        self.h = None

    def create(self, opts=None):
        self.h = self.dll.mpv_create()
        if not self.h:
            return False
        for k, v in (opts or {}).items():
            self.dll.mpv_set_option_string(self.h, k.encode(), str(v).encode())
        return self.dll.mpv_initialize(self.h) == 0

    def command(self, *args):
        arr = (ctypes.c_char_p * (len(args) + 1))()
        for i, a in enumerate(args):
            arr[i] = str(a).encode("utf-8")
        arr[len(args)] = None
        return self.dll.mpv_command(self.h, arr) == 0

    def get_double(self, prop):
        v = ctypes.c_double(0.0)
        r = self.dll.mpv_get_property(self.h, prop.encode(), MPV_FORMAT_DOUBLE,
                                      ctypes.byref(v))
        return v.value if r == 0 else None

    def get_str(self, prop):
        r = self.dll.mpv_get_property_string(self.h, prop.encode())
        if not r:
            return None
        s = ctypes.c_char_p(r).value.decode("utf-8", "replace")
        self.dll.mpv_free(r)
        return s

    def set_str(self, prop, val):
        return self.dll.mpv_set_property_string(self.h, prop.encode(),
                                                str(val).encode()) == 0

    def close(self):
        if self.h:
            self.dll.mpv_terminate_destroy(self.h)
            self.h = None


# ================================================================ 量"时钟停滞"
def sample_clock(getter, dur_s, pump=None):
    """按 50Hz 采 `getter()`（秒），返回统计字典。`pump` = 每次采样前要跑的（Qt 要泵事件！）。"""
    t0 = time.perf_counter()
    rows = []
    while time.perf_counter() - t0 < dur_s:
        if pump is not None:
            pump()
        p = getter()
        rows.append((time.perf_counter() - t0, p))
        time.sleep(1.0 / RATE_HZ)
    ok = [(t, p) for t, p in rows if p is not None and p >= 0]
    if len(ok) < 10:
        return None
    # 最长"位置不动"的墙钟时长：从第一次有效位置起算
    longest_stall = 0.0
    run_start = None
    last_p = None
    deltas = []
    for t, p in ok:
        if last_p is None:
            run_start, last_p = t, p
            continue
        if p > last_p + 1e-6:
            deltas.append(p - last_p)
            if run_start is not None:
                longest_stall = max(longest_stall, t - run_start)
            run_start, last_p = t, p
    span = ok[-1][1] - ok[0][1]
    med = statistics.median(deltas) if deltas else 0.0
    return {
        "n": len(ok), "span": span,
        "stall_ms": longest_stall * 1000.0,
        "stall_pct": (longest_stall / span * 100.0) if span > 0 else 0.0,
        # ★ 关键：两个引擎的 position 更新粒度不同（Qt ~100ms、mpv ~30ms），
        #   直接比"停滞毫秒"会天然偏袒更新更密的那方。所以再给一个**除以自身中位步长**的倍数，
        #   它和粒度无关，才是能横向比的数（1.x 倍 ≈ 正常抖动，几十倍 = 真的停住了）。
        "stall_x": (longest_stall / med) if med > 0 else 0.0,
        "max_jump_ms": (max(deltas) * 1000.0) if deltas else 0.0,
        "med_ms": med * 1000.0,
        "coverage": span / dur_s * 100.0,
    }


def busy_procs(n):
    """起 n 个忙**进程**造系统负载（不用线程：GIL 会把量测搅乱）。"""
    code = "x=0\nwhile True:\n    x+=1\n"
    out = []
    for _ in range(n):
        try:
            out.append(subprocess.Popen([sys.executable, "-c", code],
                                        stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL))
        except Exception:  # noqa: BLE001
            pass
    return out


def kill_all(ps):
    for p in ps:
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
    for p in ps:
        try:
            p.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass


def fmt(r):
    if not r:
        return "（没量到——起播失败或没声卡）"
    return ("停滞 %6.0fms = %5.1f×中位步长   最长跳变 %5.0fms  中位步长 %4.0fms  "
            "覆盖 %4.1f%%  样本 %d" % (r["stall_ms"], r["stall_x"], r["max_jump_ms"],
                                     r["med_ms"], r["coverage"], r["n"]))


print("=" * 96)
print("[A] 环境：DLL / 样本 / 声卡 / LC_NUMERIC")
print("=" * 96)
print("  DLL    = %s" % DLL)
if not os.path.isfile(DLL):
    skip("找不到 libmpv-2.dll（设 TX_LIBMPV 指过去）—— 后面全跳过")
    print()
    print("结果：PASS %d / FAIL %d / SKIP %d" % (len(PASS), len(FAIL), len(SKIP)))
    sys.exit(0)

if not SAMPLE:
    _pats = ("flac", "mp3", "m4a", "wav", "ape", "ogg")
    _cands = []
    for _pat in _pats:
        _cands += glob.glob(os.path.join(_ORIG_PERSIST or "", "lx_audio_cache", "*." + _pat))
    _cands = [c for c in _cands if os.path.getsize(c) > 200 * 1024]
    if _cands:
        SAMPLE = max(_cands, key=os.path.getsize)
print("  样本   = %s  (%s MB)"
      % (SAMPLE or "（没有！请设 TX_SAMPLE）",
         ("%.1f" % (os.path.getsize(SAMPLE) / 1048576.0)) if SAMPLE else "-"))
app = QApplication.instance() or QApplication([])

import ctypes.wintypes as _wt  # noqa: E402

_k32 = ctypes.WinDLL("kernel32")
_TH32CS_SNAPTHREAD = 0x4
_THREAD_QUERY_LIMITED = 0x0800


class _THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", _wt.DWORD), ("cntUsage", _wt.DWORD), ("th32ThreadID", _wt.DWORD),
                ("th32OwnerProcessID", _wt.DWORD), ("tpBasePri", _wt.LONG),
                ("tpDeltaPri", _wt.LONG), ("dwFlags", _wt.DWORD)]


def threads_now():
    """本进程全部线程 {tid: 当前优先级}。进程内线程只能 OpenThread 查。"""
    out = {}
    snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if not snap or snap == -1:
        return out
    try:
        e = _THREADENTRY32()
        e.dwSize = ctypes.sizeof(_THREADENTRY32)
        ok = _k32.Thread32First(snap, ctypes.byref(e))
        pid = os.getpid()
        while ok:
            if e.th32OwnerProcessID == pid and e.th32ThreadID != 0:
                h = _k32.OpenThread(_THREAD_QUERY_LIMITED, False, e.th32ThreadID)
                if h:
                    out[e.th32ThreadID] = int(_k32.GetThreadPriority(h))
                    _k32.CloseHandle(h)
            ok = _k32.Thread32Next(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return out


# ★ 基线：**任何引擎都还没起播**（此刻进程里只有 PySide6/Qt 自己起的线程）。
#   引擎"新起"的线程 = 它播放时的线程集合 − 基线。这样优先级才能**归因到具体引擎**；
#   否则两次运行都看到的同一个 tid（例如 Qt/COM 的常驻线程 38212）会被误认成"引擎的音频线程"。
_BASE0 = threads_now()
BASE_TIDS = set(_BASE0)
print("  基线（任何引擎起播前）线程数 = %d，最高优先级 = %d"
      % (len(_BASE0), max(_BASE0.values()) if _BASE0 else 0))


def _fmt_t(d):
    if not d:
        return "（没有新线程）"
    return ", ".join("%d:%d" % t for t in sorted(d.items(), key=lambda x: -x[1])[:10])


# ★ 单引擎隔离：主探针里 Qt 与 mpv 在**同一个进程**里先后跑，常驻线程会互相污染
#   （实测那个 15 优先级的线程两次都出现、tid 归属含糊）。设 TX_THREAD_ISOLATE=qt|mpv
#   就只跑一个引擎、别的什么都不做，把"哪个线程是它起的、优先级多少"**干净归因**。
_iso = (os.environ.get("TX_THREAD_ISOLATE") or "").strip().lower()
if _iso in ("qt", "mpv") and SAMPLE:
    print()
    print("  [隔离] 只跑 %s（起播后再等 3s 取它新起的线程）" % _iso)
    if _iso == "qt":
        _pl3 = Playlist()
        _e3 = AudioEngine(_pl3)
        try:
            _e3.play_url(SAMPLE, "隔离", allow_local=True)
            _t0 = time.perf_counter()
            while time.perf_counter() - _t0 < 6.0:
                app.processEvents()
                if (_e3.position() or 0) > 0:
                    break
                time.sleep(0.05)
            time.sleep(3.0)
            print("    Qt  新起线程：%s" % _fmt_t(
                {t: p for t, p in threads_now().items() if t not in BASE_TIDS}))
        finally:
            try:
                _e3.stop()
            except Exception:  # noqa: BLE001
                pass
    else:
        _m3 = Mpv(DLL)
        if _m3.create({"config": "no", "terminal": "no", "msg-level": "all=no", "vid": "no",
                       "vo": "null", "idle": "yes", "audio-client-name": "TingXueMpvExp"}):
            try:
                _m3.command("loadfile", SAMPLE, "replace")
                _t0 = time.perf_counter()
                while time.perf_counter() - _t0 < 6.0:
                    if (_m3.get_double("time-pos") or -1) > 0:
                        break
                    time.sleep(0.1)
                time.sleep(3.0)
                print("    mpv 新起线程：%s" % _fmt_t(
                    {t: p for t, p in threads_now().items() if t not in BASE_TIDS}))
            finally:
                _m3.close()
    sys.exit(0)

# ---- A2/A3：LC_NUMERIC 是真实集成风险，一定要在"Qt 已经起来"之后测
print("  LC_NUMERIC（导入 PySide6 + 造 App 之后）= %r" % (locale.getlocale(locale.LC_NUMERIC),))
m0 = Mpv(DLL)
_made = m0.create({
    "config": "no", "terminal": "no", "msg-level": "all=no", "vid": "no", "vo": "null",
    "audio-display": "no", "idle": "yes", "keep-open": "no",
    "audio-client-name": "TingXueMpvExp", "volume": "100",
})
ck(_made, "A1. libmpv 能在 **PySide6 起来之后** 正常 create+initialize（%s）"
          % ("LC_NUMERIC 被 Qt 改了也不会崩" if _made else "↑ 若这里是 NULL，就是 LC_NUMERIC 的问题"))
if _made:
    print("    mpv-version = %s" % m0.get_str("mpv-version"))
    print("    ffmpeg      = %s" % (m0.get_str("ffmpeg-version") or "")[:60])
    print("    ao 可用     = %s" % (m0.get_str("ao") or "")[:100])
    _devs = m0.get_str("audio-device-list") or ""
    print("    设备数      = %d（前 200 字）%s" % (_devs.count("name"), _devs[:200]))
m0.close()

if not SAMPLE:
    skip("没有可播的样本文件（设 TX_SAMPLE）—— 播放对照跳过")
    print()
    print("结果：PASS %d / FAIL %d / SKIP %d" % (len(PASS), len(FAIL), len(SKIP)))
    sys.exit(0)

# ================================================================ [F] 「自定义缓存」可配置性
print()
print("=" * 96)
print("[F] libmpv 的「自定义缓存」：音频缓冲 + 网络预读（Qt 引擎**没有**这些旋钮）")
print("=" * 96)


def _dump_opts(m, names):
    for n in names:
        print("    options/%-24s = %s" % (n, m.get_str("options/" + n)))


def _fnum(s):
    """mpv 回读数值选项时给的是 `"3.000000"` 这种 float 字符串 —— 不能直接跟 `"3"` 比。"""
    try:
        return float(s)
    except Exception:  # noqa: BLE001
        return None


_OPT_NAMES = ("audio-buffer", "cache", "cache-secs", "demuxer-max-bytes",
              "demuxer-max-back-bytes", "demuxer-readahead-secs",
              "audio-exclusive", "audio-samplerate", "audio-channels")

_f = Mpv(DLL)
if _f.create({"config": "no", "terminal": "no", "msg-level": "all=no", "vid": "no",
              "vo": "null", "idle": "yes", "audio-client-name": "TingXueMpvExp",
              "audio-buffer": "3"}):
    _dump_opts(_f, _OPT_NAMES)
    ck(_fnum(_f.get_str("options/audio-buffer")) == 3.0,
       "F1. 建实例时就能指定 `audio-buffer=3`（＝用户说的那种「自定义 3 秒缓存」）"
       "；回读=%s" % repr(_f.get_str("options/audio-buffer")))
    ck(_f.set_str("options/audio-buffer", "1")
       and _fnum(_f.get_str("options/audio-buffer")) == 1.0,
       "F2. 运行期还能改（0.2 / 1 / 3 / … 随心调）；回读=%s"
       % repr(_f.get_str("options/audio-buffer")))
    _f.close()
else:
    skip("F. 带 audio-buffer 的实例建不起来")

# 真播同一首，只差 audio-buffer —— 看解码预读量是否随之变大（客观量，不靠猜）
_cache_nums = {}
if SAMPLE:
    for _buf in ("0.2", "3"):
        _m = Mpv(DLL)
        if not _m.create({"config": "no", "terminal": "no", "msg-level": "all=no", "vid": "no",
                          "vo": "null", "idle": "yes", "audio-client-name": "TingXueMpvExp",
                          "audio-buffer": _buf}):
            continue
        try:
            _m.command("loadfile", SAMPLE, "replace")
            _t0 = time.perf_counter()
            while time.perf_counter() - _t0 < 6.0:
                if (_m.get_double("time-pos") or -1) > 0:
                    break
                time.sleep(0.1)
            time.sleep(2.0)
            _dc = _m.get_double("demuxer-cache-duration")
            _dt = _m.get_double("demuxer-cache-time")
            _cache_nums[_buf] = (_dc, _dt)
            print("    audio-buffer=%-5s → 起播 OK；demuxer-cache-duration=%s  demuxer-cache-time=%s"
                  % (_buf, _dc, _dt))
            ck((_m.get_double("time-pos") or 0) > 0,
               "F. audio-buffer=%s 时能正常解码起播（缓冲设置不影响可用性）" % _buf)
        finally:
            _m.close()
    _a, _b = _cache_nums.get("0.2"), _cache_nums.get("3")
    if _a and _b and _a[1] is not None and _b[1] is not None:
        _gain = _b[1] - _a[1]
        ck(_gain > 1.0,
           "F3. 缓冲越大**真的**预读越多：`audio-buffer` 0.2→3 让 demuxer-cache-time 多约 %.1fs"
           "（%.2f → %.2f）" % (_gain, _a[1], _b[1]))

# ================================================================ [B] 对照
print()
print("=" * 96)
print("[B] 负载对照：同一首、同一默认设备（WASAPI 共享），`stall` 越小越不卡")
print("    时长 %.0fs/组，满载 = %d 个忙进程（本机 %d 逻辑核）"
      % (DUR_S, LOAD_N, os.cpu_count() or 0))
print("=" * 96)
results = {}


def run_qt(label, loaded):
    pl = Playlist()
    eng = AudioEngine(pl)
    pump = lambda: app.processEvents()        # noqa: E731
    try:
        if not eng.play_url(SAMPLE, "压测样本", allow_local=True):
            print("    %-22s 起播失败" % label)
            return
        # ⚠ Qt 的 QMediaPlayer 是**异步**的：必须泵事件它才会从 LoadingMedia 走到 Playing。
        #   第一版我用裸 `time.sleep`，它永远停在 LoadingMedia（pos/dur 恒为 0）→ 一个样本都量不到。
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 8.0:
            pump()
            if (eng.position() or 0) > 0:
                break
            time.sleep(0.05)
        if (eng.position() or 0) <= 0:
            print("    %-22s 8s 内没起播（pos 一直为 0）" % label)
            return
        ps = busy_procs(LOAD_N) if loaded else []
        try:
            r = sample_clock(lambda: (eng.position() / 1000.0), DUR_S, pump=pump)
        finally:
            kill_all(ps)
        results[label] = r
        print("    %-22s %s" % (label, fmt(r)))
    finally:
        try:
            eng.stop()
        except Exception:  # noqa: BLE001
            pass


def run_mpv(label, loaded, extra=None):
    m = Mpv(DLL)
    opts = {"config": "no", "terminal": "no", "msg-level": "all=no", "vid": "no",
            "vo": "null", "audio-display": "no", "idle": "yes",
            "audio-client-name": "TingXueMpvExp", "volume": "100"}
    opts.update(extra or {})
    if not m.create(opts):
        print("    %-22s create/initialize 失败" % label)
        return
    try:
        m.command("loadfile", SAMPLE, "replace")
        # 等它真的开始走
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 6.0:
            if (m.get_double("time-pos") or -1) > 0:
                break
            time.sleep(0.1)
        ps = busy_procs(LOAD_N) if loaded else []
        try:
            r = sample_clock(lambda: m.get_double("time-pos"), DUR_S)
        finally:
            kill_all(ps)
        results[label] = r
        print("    %-22s %s" % (label, fmt(r)))
    finally:
        m.close()


if sys.platform == "win32":
    run_qt("Qt 空载", False)
    run_qt("Qt 满载", True)
    run_mpv("mpv 共享 空载", False)
    run_mpv("mpv 共享 满载", True)
    run_mpv("mpv 独占 满载", True, {"audio-exclusive": "yes"})
else:
    skip("非 Windows，跳过播放对照")

# ================================================================ [D] 线程优先级对照
print()
print("=" * 96)
print("[D] 谁的**音频线程优先级**更高（用户的核心诉求就是「别被系统抢」）")
print("=" * 96)


def _new_only(snap):
    return {t: p for t, p in snap.items() if t not in BASE_TIDS}


_qt_t = _mp_t = None
if sys.platform == "win32" and SAMPLE:
    # Qt 播放中
    _pl2 = Playlist()
    _e2 = AudioEngine(_pl2)
    try:
        _e2.play_url(SAMPLE, "线程对照", allow_local=True)
        _t0 = time.perf_counter()
        while time.perf_counter() - _t0 < 6.0:
            app.processEvents()
            if (_e2.position() or 0) > 0:
                break
            time.sleep(0.05)
        time.sleep(1.5)
        _qt_t = _new_only(threads_now())
    except Exception as _ex2:  # noqa: BLE001
        print("  Qt 线程枚举失败：%s" % _ex2)
    finally:
        try:
            _e2.stop()
        except Exception:  # noqa: BLE001
            pass
    # mpv 播放中
    _m2 = Mpv(DLL)
    if _m2.create({"config": "no", "terminal": "no", "msg-level": "all=no", "vid": "no",
                   "vo": "null", "idle": "yes", "audio-client-name": "TingXueMpvExp"}):
        try:
            _m2.command("loadfile", SAMPLE, "replace")
            _t0 = time.perf_counter()
            while time.perf_counter() - _t0 < 6.0:
                if (_m2.get_double("time-pos") or -1) > 0:
                    break
                time.sleep(0.1)
            time.sleep(1.5)
            _mp_t = _new_only(threads_now())
        finally:
            _m2.close()


def _fmt_t(d):
    if not d:
        return "（没量到新线程）"
    return ", ".join("%d:%d" % t for t in sorted(d.items(), key=lambda x: -x[1])[:8])


print("  %-26s %s" % ("Qt 引擎**新起**线程（tid:prio）", _fmt_t(_qt_t or {})))
print("  %-26s %s" % ("mpv 引擎**新起**线程（tid:prio）", _fmt_t(_mp_t or {})))
_qt_max = max(_qt_t.values()) if _qt_t else None
_mp_max = max(_mp_t.values()) if _mp_t else None
if _qt_max is not None and _mp_max is not None:
    print("  ★ 引擎自己线程的最高优先级：Qt %d  vs  mpv %d   （GetThreadPriority 刻度："
          "Normal=0、Above=1、Highest=2、TimeCritical=15，负数更低；MMCSS 提过的会 >15）"
          % (_qt_max, _mp_max))

# ================================================================ [C] 结论
print()
print("=" * 96)
print("[C] 结论")
print("=" * 96)
_qt_i = results.get("Qt 空载")
_qt_l = results.get("Qt 满载")
_mp_i = results.get("mpv 共享 空载")
_mp_l = results.get("mpv 共享 满载")
_ex = results.get("mpv 独占 满载")
for _lab, _r in (("Qt 空载", _qt_i), ("Qt 满载", _qt_l), ("mpv 共享 空载", _mp_i),
                 ("mpv 共享 满载", _mp_l), ("mpv 独占 满载", _ex)):
    print("  %-16s %s" % (_lab, fmt(_r)))
if _qt_l and _mp_l:
    print()
    print("  ★ 满载下「停滞 ÷ 自身更新周期」（与粒度无关，越小越稳）：Qt %.1f×  vs  mpv %.1f×  →  %s"
          % (_qt_l["stall_x"], _mp_l["stall_x"],
             "mpv 更稳" if _mp_l["stall_x"] < _qt_l["stall_x"] else "Qt 更稳或持平"))
    print("  ★ 有效覆盖（时钟真在走的时间占比）：Qt %.1f%%  vs  mpv %.1f%%"
          % (_qt_l["coverage"], _mp_l["coverage"]))
    print("  ★ 负载带来的劣化：Qt %.1f → %.1f×（+%.1f）；mpv %.1f → %.1f×（+%.1f）"
          % ((_qt_i or {}).get("stall_x", 0), _qt_l["stall_x"],
             _qt_l["stall_x"] - (_qt_i or {}).get("stall_x", 0),
             (_mp_i or {}).get("stall_x", 0), _mp_l["stall_x"],
             _mp_l["stall_x"] - (_mp_i or {}).get("stall_x", 0)))
    if _ex:
        print("  ★ 独占 vs 共享（都满载）：%.1f× vs %.1f×  →  %s"
              % (_ex["stall_x"], _mp_l["stall_x"],
                 "独占还有额外收益" if _ex["stall_x"] < _mp_l["stall_x"] * 0.8
                 else "这台机器上差别不明显"))
else:
    print("  （对照没跑全，看上面哪一组起播失败）")

print()
print("=" * 96)
print("结果：PASS %d / FAIL %d / SKIP %d" % (len(PASS), len(FAIL), len(SKIP)))
for _m in FAIL:
    print("  FAIL %s" % _m)
print("=" * 96)
