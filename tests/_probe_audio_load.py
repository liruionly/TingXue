# -*- coding: utf-8 -*-
r"""播放流畅度压力探针（§2026-09-23）：外部应用把机器压满时，声音还跟不跟得上？

回答用户的问题："实际应用场景下，如果整体其他应用负载过高，能否保证声音流畅？"

量四件事（前两件是"结构性事实"，后两件是"卡不卡"的直接证据）：

1. **`_on_buffer` 跑在哪个线程** —— 决定"我们自己"会不会威胁音频。
   如果它跑在 **Qt 的解码/音频线程**上，那它就要抢 GIL；主线程只要长时间握着 GIL
   （例如以前那个每次 ~22ms 的整窗离屏模糊重绘 × 20Hz），音频回调就会被拖住。
   如果是**主线程**（跨线程 queued 投递），则主线程再忙也只在"延后分析"层面影响
   频谱，不直接作用于出声。

2. **缓冲到达的间隔抖动** —— 解码器必须稳定按实时速度交货。间隔出现"长空洞"
   说明解码掉队了（这时听感就是卡顿/断续）。

3. **`QMediaPlayer.mediaStatusChanged` → `StalledMedia`** —— **最直接的欠载证据**：
   Qt 自己判定"数据供不上、播放停住了"。它出现一次就是一次真实的卡顿，
   不依赖人耳也不依赖我猜。

4. **播放位置推进 vs 墙钟** —— 位置推进明显慢于经过时间 = 正在卡。

用法：
    # 基线（不吃满机器，很快）
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_audio_load.py
    # 压力：额外起 N 个独立进程把 CPU 灌满（N 建议 = 逻辑核数）
    "..." tests\_probe_audio_load.py --load 36
    # **模拟低配机器**：先把本进程限制到 N 个逻辑核，再在那 N 个核上加压力
    "..." tests\_probe_audio_load.py --cores 2 --load 2

> 为什么压力用**独立进程**而不是本进程线程：本进程内开 Python 线程会一起抢 GIL，
> 那是在测"我们自己"，不是测"其他应用"。真实场景里别家应用是别的进程。

> 为什么要 `--cores`（§2026-09-22 用户："这软件会在多台电脑上用"）：
> 开发机是 **36 核**，"还有 35 个核空着"的余量在 2~4 核的低配机/笔记本上**完全不成立**。
> `SetProcessAffinityMask` 把本进程锁到 N 个核上，就得到一个可复现的"低配机器"，
> 而且**子进程会继承掩码** —— 另起的占用进程正好落在同几颗核上，
> 这就是"低配 + 那几颗核被别家占满"的真实处境。
"""
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

from PySide6.QtMultimedia import QMediaPlayer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_audioload_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP  # noqa: E402

_LOAD_N = 0
if "--load" in sys.argv:
    try:
        _LOAD_N = int(sys.argv[sys.argv.index("--load") + 1])
    except Exception:  # noqa: BLE001
        _LOAD_N = 0

_CORES = 0
if "--cores" in sys.argv:
    try:
        _CORES = int(sys.argv[sys.argv.index("--cores") + 1])
    except Exception:  # noqa: BLE001
        _CORES = 0


def _pin_cores(n):
    """把本进程限制到 n 个逻辑核（模拟低配机器）。返回实际生效的掩码，失败返回 None。

    `SetProcessAffinityMask` 对该进程**所有线程**生效，且**子进程会继承**这个掩码 ——
    所以后面起的 CPU 占用进程会自动落在同一批核上，"低配 + 被占满"就复现出来了。
    """
    if n <= 0:
        return None
    try:
        import ctypes
        k = ctypes.windll.kernel32
        # 必须显式声明签名：`GetCurrentProcess()` 返回的是**伪句柄 -1**，
        # 而 ctypes 默认按 C `int` 取返回值 —— 在 64 位下会变成 0x00000000FFFFFFFF，
        # 不是合法的 HANDLE，于是 `SetProcessAffinityMask` 直接失败
        # （第一版就是这样：一路报"限制失败，按全核跑"，测试其实根本没生效）。
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        k.SetProcessAffinityMask.restype = ctypes.c_int
        k.GetProcessAffinityMask.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(ctypes.c_size_t)]
        k.GetProcessAffinityMask.restype = ctypes.c_int

        h = k.GetCurrentProcess()
        want = (1 << n) - 1
        if not k.SetProcessAffinityMask(h, want):
            return None
        got = ctypes.c_size_t(0)
        sysm = ctypes.c_size_t(0)
        if not k.GetProcessAffinityMask(h, ctypes.byref(got), ctypes.byref(sysm)):
            return None
        return int(got.value)
    except Exception:  # noqa: BLE001
        return None


_mask = _pin_cores(_CORES)
print(f"机器逻辑核: {os.cpu_count()}" +
      (f"   已把本进程限制到 {_CORES} 核（掩码 0x{_mask:x}）" if _mask else
       (f"   ⚠ 限制到 {_CORES} 核失败，按全核跑" if _CORES else "")), flush=True)

app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()

_MAIN_TID = threading.get_ident()


_PRIO_NAME = {15: "TIME_CRITICAL", 2: "HIGHEST", 1: "ABOVE_NORMAL", 0: "NORMAL",
              -1: "BELOW_NORMAL", -2: "LOWEST"}
_PRIO_ERR = 0x7FFFFFFF          # GetThreadPriority 失败时的返回值
_CLASS_NAME = {0x40: "IDLE", 0x4000: "BELOW_NORMAL", 0x20: "NORMAL",
               0x8000: "ABOVE_NORMAL", 0x80: "HIGH", 0x100: "REALTIME"}


def dump_thread_priorities(label):
    """枚举本进程**所有线程**的优先级（Win32 Toolhelp32）—— 回答"解码/音频线程有没有被提权"。

    `GetThreadPriority` 返回的是**相对于进程优先级类**的偏移：
    15=TIME_CRITICAL、2=HIGHEST、1=ABOVE_NORMAL、0=NORMAL、-1=BELOW_NORMAL、-2=LOWEST。
    所以：如果音频渲染线程被提过权，这里会出现 15 或 2；**全是 0 就说明没人提过**。
    Qt 内部线程不是 Python 线程，从 Python 侧枚举不到，只能用 Win32 快照。
    """
    try:
        import ctypes
        from ctypes import wintypes

        class THREADENTRY32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ThreadID", wintypes.DWORD),
                        ("th32OwnerProcessID", wintypes.DWORD),
                        ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD)]

        k = ctypes.windll.kernel32
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k.Thread32First.argtypes = [ctypes.c_void_p, ctypes.POINTER(THREADENTRY32)]
        k.Thread32Next.argtypes = [ctypes.c_void_p, ctypes.POINTER(THREADENTRY32)]
        k.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenThread.restype = ctypes.c_void_p
        k.GetThreadPriority.argtypes = [ctypes.c_void_p]
        k.GetThreadPriority.restype = ctypes.c_int
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.GetCurrentProcessId.restype = wintypes.DWORD
        k.GetPriorityClass.argtypes = [ctypes.c_void_p]
        k.GetPriorityClass.restype = wintypes.DWORD
        k.GetCurrentProcess.restype = ctypes.c_void_p

        pid = k.GetCurrentProcessId()
        h = k.CreateToolhelp32Snapshot(0x4, pid)      # TH32CS_SNAPTHREAD
        if h == ctypes.c_void_p(-1).value or not h:
            print("  (线程快照失败)", flush=True)
            return
        e = THREADENTRY32()
        e.dwSize = ctypes.sizeof(THREADENTRY32)
        counts = {}
        top = []
        ok = k.Thread32First(h, ctypes.byref(e))
        while ok:
            if e.th32OwnerProcessID == pid:
                th = k.OpenThread(0x40, False, e.th32ThreadID)   # THREAD_QUERY_INFORMATION
                if th:
                    pr = k.GetThreadPriority(th)
                    k.CloseHandle(th)
                    if pr != _PRIO_ERR:
                        counts[pr] = counts.get(pr, 0) + 1
                        top.append((pr, e.th32ThreadID))
            ok = k.Thread32Next(h, ctypes.byref(e))
        k.CloseHandle(h)

        cls = k.GetPriorityClass(k.GetCurrentProcess())
        n_threads = sum(counts.values())
        print(f"\n  [线程优先级·{label}] 进程优先级类 = "
              f"{_CLASS_NAME.get(cls, hex(cls))}   共 {n_threads} 个线程", flush=True)
        for pr in sorted(counts, reverse=True):
            print(f"      {_PRIO_NAME.get(pr, str(pr)):<14} × {counts[pr]}", flush=True)
        raised = [t for t in top if t[0] > 0]
        print(f"      被提过权的线程（>NORMAL）: {len(raised)}"
              + (f"  最高 = {max(t[0] for t in top)}" if top else ""), flush=True)
    except Exception as ex:  # noqa: BLE001
        print(f"  (线程优先级枚举失败: {ex!r})", flush=True)


def pump(sec, sample=False):
    """跑事件循环 `sec` 秒。`sample=True` 时顺带采位置样本（只用于算推进比例）。

    注意：位置采样必须在本线程（主线程）做 —— 从别的 Python 线程调 Qt 是有风险的。
    """
    t_end = time.monotonic() + sec
    while time.monotonic() < t_end:
        app.processEvents()
        if sample:
            _stat["pos"].append((time.monotonic(), player.engine.position()))
        time.sleep(0.005)


pump(1.0)

# 素材：优先用用户真实在听的本地缓存整首（就是他抱怨卡顿时那种编码），
# 没有就退回任意本地音频。
cands = (glob.glob(r"D:\GreenSoft\TingXue\lx_audio_cache\*.m4a")
         + glob.glob(r"D:\GreenSoft\TingXue\lx_audio_cache\*.mp3")
         + glob.glob(os.path.join(ROOT, "tests", "*.mp3")))
if not cands:
    print("没有可用音频素材，退出", flush=True)
    os._exit(2)
track = cands[0]
print(f"素材: {track}  {os.path.getsize(track) / 1e6:.2f} MB", flush=True)

qmp = player.engine._audio_player

# ---------------------------------------------------------------- 统计容器
_stat = {
    "n": 0,                      # _on_buffer 调用次数
    "tids": set(),               # 都在哪个线程
    "ts": [],                    # 每个缓冲的到达时刻
    "stalled": 0,                # StalledMedia 次数
    "status_seq": [],            # 状态迁移序列
    "pos": [],                   # (墙钟, position ms)
    "errors": 0,
}

_orig_on_buffer = type(player.meter)._on_buffer


def _wrapped_on_buffer(self, buffer, tag="audio"):
    _stat["n"] += 1
    _stat["tids"].add(threading.get_ident())
    _stat["ts"].append(time.monotonic())
    return _orig_on_buffer(self, buffer, tag)


player.meter._on_buffer = _wrapped_on_buffer.__get__(player.meter, type(player.meter))


def _on_status(st):
    name = {
        QMediaPlayer.NoMedia: "NoMedia", QMediaPlayer.LoadingMedia: "LoadingMedia",
        QMediaPlayer.LoadedMedia: "LoadedMedia", QMediaPlayer.BufferingMedia: "Buffering",
        QMediaPlayer.BufferedMedia: "Buffered", QMediaPlayer.EndOfMedia: "EndOfMedia",
        QMediaPlayer.InvalidMedia: "Invalid", QMediaPlayer.StalledMedia: "STALLED",
    }.get(st, str(st))
    _stat["status_seq"].append(name)
    if st == QMediaPlayer.StalledMedia:
        _stat["stalled"] += 1
    if st == QMediaPlayer.InvalidMedia:
        _stat["errors"] += 1


qmp.mediaStatusChanged.connect(_on_status)
qmp.errorOccurred.connect(lambda *_: _stat.__setitem__("errors", _stat["errors"] + 1))


def reset():
    _stat["n"] = 0
    _stat["tids"] = set()
    _stat["ts"] = []
    _stat["stalled"] = 0
    _stat["status_seq"] = []
    _stat["pos"] = []
    _stat["errors"] = 0


def measure(label, sec):
    """清空统计 → 跑 `sec` 秒（边跑边采位置）→ 出报告。返回这段窗口的 CPU 秒数。

    坑（第一版就踩了）：`report()` 只负责**格式化已有统计**，测量窗口得靠这里的
    `pump(sec, sample=True)` 撑起来。少了这一步，窗口长度是 0 —— 于是报出
    "0 次缓冲 / CPU 0% / 位置推进 0%"，看着像播放器没起播，其实是探针自己没测。
    """
    reset()
    c0 = time.process_time()
    pump(sec, sample=True)
    cpu = time.process_time() - c0
    report(label, sec)
    return cpu


def report(label, sec):
    ts = _stat["ts"]
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    # 位置推进
    pos = [p for p in _stat["pos"] if p[1] > 0]
    advance = (pos[-1][1] - pos[0][1]) / 1000.0 if len(pos) >= 2 else 0.0
    wall = (pos[-1][0] - pos[0][0]) if len(pos) >= 2 else 0.0
    ratio = (advance / wall) if wall > 0 else 0.0

    tid = next(iter(_stat["tids"])) if _stat["tids"] else None
    where = ("**主线程**" if tid == _MAIN_TID
             else f"**非主线程**（tid={tid}）" if tid else "（没收到缓冲）")

    print(f"\n===== {label} =====", flush=True)
    print(f"  _on_buffer 调用 {_stat['n']} 次（{_stat['n'] / sec:.1f} 次/秒），跑在：{where}",
          flush=True)
    if gaps:
        gaps_sorted = sorted(gaps)
        p50 = gaps_sorted[len(gaps_sorted) // 2]
        p99 = gaps_sorted[min(len(gaps_sorted) - 1, int(len(gaps_sorted) * 0.99))]
        print(f"  缓冲间隔: 中位 {p50 * 1000:.1f}ms  最大 {max(gaps) * 1000:.1f}ms  "
              f"p99 {p99 * 1000:.1f}ms", flush=True)
        # "空洞" = 间隔超过中位的 3 倍（解码明显掉队）
        holes = [g for g in gaps if p50 > 0 and g > 3 * p50]
        print(f"  长空洞(>3×中位): {len(holes)} 次"
              + (f"  最大 {max(holes) * 1000:.0f}ms" if holes else "  —— 无"), flush=True)
    print(f"  **StalledMedia 次数: {_stat['stalled']}**   InvalidMedia: {_stat['errors']}",
          flush=True)
    print(f"  状态迁移: {' → '.join(_stat['status_seq'][:12]) or '(无)'}", flush=True)
    print(f"  位置推进 {advance:.2f}s / 墙钟 {wall:.2f}s = **{ratio * 100:.1f}%**"
          f"（<95% 即出现停住/卡顿）", flush=True)


# ---------------------------------------------------------------- ① 基线
dump_thread_priorities("播放前·空闲")     # 与下面"播放中"对比，差集就是播放相关的线程

player.playlist.add_files([track])
_idx = len(player.playlist.audio_playlist) - 1
player.playlist.set_current_index(_idx)
player.engine.play_index(_idx)
pump(3.0)
print(f"[起播自检] playing={player.engine.is_playing()}  status={qmp.mediaStatus()}  "
      f"src={qmp.source().toString()[:70] or '(空)'}  "
      f"meter挂载={len(player.meter._players)} 条  "
      f"numpy={getattr(player.meter._analyzer, 'using_numpy', '?')}"
      f"(fft={getattr(player.meter._analyzer, 'fft_size', '?')})", flush=True)
dump_thread_priorities("播放中")          # 新增的线程 = 解码/音频输出线程，看它们的优先级

_cpu_base = measure("① 基线（无额外负载）", 16)
print(f"  进程 CPU: {_cpu_base / 16 * 100:.1f}% 单核", flush=True)

# ---------------------------------------------------------------- ② 压力
if _LOAD_N > 0:
    print(f"\n[压力] 启动 {_LOAD_N} 个独立 CPU 占用进程…", flush=True)
    burners = []
    try:
        for _ in range(_LOAD_N):
            burners.append(subprocess.Popen(
                [sys.executable, "-c", "while True: pass"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(3.0)          # 让负载起来
        print(f"  （占用进程继承亲和掩码，与播放器抢同 {_CORES or os.cpu_count()} 个核）",
              flush=True)
        _cpu_load = measure(f"② 压力中（{_LOAD_N} 个占满 CPU 的独立进程）", 20)
        print(f"  进程 CPU: {_cpu_load / 20 * 100:.1f}% 单核", flush=True)
        print(f"\n  ⇒ 基线 {_cpu_base / 16 * 100:.1f}% → 压力中 "
              f"{_cpu_load / 20 * 100:.1f}% 单核", flush=True)
    finally:
        for p in burners:
            try:
                p.terminate()
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.5)
        for p in burners:
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass
        print(f"[压力] 已结束 {len(burners)} 个占用进程", flush=True)
else:
    print("\n[提示] 未加压力。加 --load <N>（N≈逻辑核数）可测极端负载下的表现。", flush=True)

player.engine.stop()
pump(0.5)
print("\n" + "=" * 70, flush=True)
sys.stdout.flush()
player.quit()
shutil.rmtree(_PERSIST_TMP, ignore_errors=True)
os._exit(0)
