# -*- coding: utf-8 -*-
r"""Windows 播放防卡顿五件套（§8.162）。

用户点名的 5 项 Win32 措施，全是 `ctypes` 直调，**不引任何第三方依赖**：

  1. `SetPriorityClass(GetCurrentProcess(), ABOVE_NORMAL)` —— 整个进程提一档，
     对抗"别的程序（NORMAL）抢 CPU"。
  2. `SetProcessInformation(ProcessPowerThrottling, …)` —— 关掉 Win11 的 **EcoQoS**。
     这条最容易被忽略：程序**不在前台**时系统会把它的线程降频省电，
     而"后台放歌"正好长期处在"不在前台"的状态。
  3. `timeBeginPeriod(1)` —— 系统定时器精度 15.6ms → 1ms（音频回调依赖它）。
  4. MMCSS / 线程提权 —— `AvSetMmThreadCharacteristicsW(L"Pro Audio")` 必须在**音频线程
     自己**里调，而 Qt 的解码/输出线程在 DLL 内部、我们拿不到入口。替代做法：枚举本进程
     线程 → 按**起始地址落在哪个模块**挑出 `Qt6Multimedia*/avcodec*` 那条 → `OpenThread`
     + `SetThreadPriority(TIME_CRITICAL)`（跨线程只能改优先级，MMCSS 进不去）。
  5. `SetThreadExecutionState` —— 播放期间防系统休眠/省电降频。

⚠ **实测结论（§8.90.9 / §8.161.4），先记在这里免得日后误以为是"没生效"**：
  · Qt **自己**已把音频线程提到 **`TIME_CRITICAL`(15) / 14** —— 所以第 4 项在本项目上
    基本是**空转**（守卫仍留着：已经在 15 就不再动它，只做兜底）。
  · 第 1 项在 §8.90.9 里本来是**不建议**做的（"音频线程既然已在 15/14，提整进程只会让
    **界面**也去压别人，收益小、影响别人大"）。本次按用户明确要求实施，并留了逐项开关。

⚠ **只在"真实入口"生效**：`main.MusicPlayerApp` 构造时用 `_REAL_APP` 闸着（与 §8.115 同一套
思路）——测试/探针构造的 App **不动机器级设置**；探针要验证就直接调本模块的函数。

非 Windows 一律降级为 no-op（`available()` 返回 False，其余函数安全返回 False/空）。
"""
import ctypes
import os
import sys
from ctypes import wintypes

_IS_WIN = sys.platform.startswith("win")

# ====================== Win32 常量 ======================
# SetPriorityClass
ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
# SetProcessInformation / ProcessPowerThrottling
_ProcessPowerThrottling = 4
_PT_CURRENT_VERSION = 1
_PT_EXECUTION_SPEED = 0x1              # 被节流的就是"执行速度"（EcoQoS 降频）
# SetThreadExecutionState
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
# 线程枚举 / 提权
TH32CS_SNAPTHREAD = 0x00000004
THREAD_SET_INFORMATION = 0x0020
THREAD_QUERY_INFORMATION = 0x0040
THREAD_QUERY_LIMITED_INFORMATION = 0x0800
THREAD_PRIORITY_TIME_CRITICAL = 15
_ThreadQuerySetWin32StartAddress = 9
_GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS = 0x00000004
_GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT = 0x00000002

# 判定"这是音频链路线程"的模块名子串（小写匹配）——
# 依据 §8.90.9 / §8.161.4 的实测：播放时多出来、处在 15/14 的就是这几条。
_AUDIO_MODULE_HINTS = ("qt6multimedia", "avcodec", "avformat", "avutil",
                       "swresample", "swscale", "ffmpeg")

_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG),
                ("dwFlags", wintypes.DWORD)]


class _POWER_THROTTLING_STATE(ctypes.Structure):
    _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG),
                ("StateMask", wintypes.ULONG)]


# ====================== DLL / 原型（懒加载 + 只配一次） ======================
_DLLS = {}
_primed = False


def available() -> bool:
    """本平台能不能用（非 Windows 一律 no-op）。"""
    return _IS_WIN


def _dll(name):
    d = _DLLS.get(name)
    if d is None:
        # `use_last_error=True`：只有它开了，`ctypes.get_last_error()` 才读得到真错误码。
        # 本模块有好几处"调用失败要分清是哪种失败"（EcoQoS 的 87/24 就是一例），
        # 不开这个开关就只能拿到被后续调用冲掉的陈旧值。
        d = ctypes.WinDLL(name, use_last_error=True)
        _DLLS[name] = d
    return d


def _prime():
    """给所有要用的函数钉死 `restype/argtypes`。

    ⚠ 64 位下 `HANDLE` 是指针宽度：不显式设 `restype`，ctypes 按 `c_int` 截断，
    拿到的句柄就是坏值（`GetCurrentProcess()` 会变成 -1 的 32 位形式）。
    与 `ui_win_overlay.py` 里记的是同一个坑。
    """
    global _primed
    if _primed or not _IS_WIN:
        return
    _primed = True
    try:
        k = _dll("kernel32")
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.GetCurrentProcess.argtypes = []
        k.GetPriorityClass.restype = wintypes.DWORD
        k.GetPriorityClass.argtypes = [wintypes.HANDLE]
        k.SetPriorityClass.restype = wintypes.BOOL
        k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.SetProcessInformation.restype = wintypes.BOOL
        k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                            ctypes.c_void_p, wintypes.DWORD]
        k.GetProcessInformation.restype = wintypes.BOOL
        k.GetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                            ctypes.c_void_p, wintypes.DWORD]
        k.SetThreadExecutionState.restype = wintypes.DWORD
        k.SetThreadExecutionState.argtypes = [wintypes.DWORD]
        k.OpenThread.restype = wintypes.HANDLE
        k.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.Thread32First.restype = wintypes.BOOL
        k.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
        k.Thread32Next.restype = wintypes.BOOL
        k.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
        k.GetThreadPriority.restype = ctypes.c_int
        k.GetThreadPriority.argtypes = [wintypes.HANDLE]
        k.SetThreadPriority.restype = wintypes.BOOL
        k.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        k.GetModuleHandleExW.restype = wintypes.BOOL
        # 第二参在 FROM_ADDRESS 模式下是"地址"（不是字符串）→ 用 c_void_p
        k.GetModuleHandleExW.argtypes = [wintypes.DWORD, ctypes.c_void_p,
                                         ctypes.POINTER(wintypes.HMODULE)]
        k.GetModuleFileNameW.restype = wintypes.DWORD
        k.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    except Exception:  # noqa: BLE001
        pass
    try:
        w = _dll("winmm")
        w.timeBeginPeriod.restype = wintypes.UINT
        w.timeBeginPeriod.argtypes = [wintypes.UINT]
        w.timeEndPeriod.restype = wintypes.UINT
        w.timeEndPeriod.argtypes = [wintypes.UINT]
    except Exception:  # noqa: BLE001
        pass
    try:
        n = _dll("ntdll")
        # 起址查询是**未公开**接口，失败一律当"查不到"（返回 0），不影响别的功能
        n.NtQueryInformationThread.restype = ctypes.c_long
        n.NtQueryInformationThread.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                               ctypes.c_void_p, wintypes.ULONG,
                                               ctypes.POINTER(wintypes.ULONG)]
        n.NtQueryTimerResolution.restype = ctypes.c_long
        n.NtQueryTimerResolution.argtypes = [ctypes.POINTER(wintypes.ULONG),
                                             ctypes.POINTER(wintypes.ULONG),
                                             ctypes.POINTER(wintypes.ULONG)]
    except Exception:  # noqa: BLE001
        pass


def _env_on(name, default=True) -> bool:
    v = os.environ.get(name)
    if v is None:
        return bool(default)
    return str(v).strip().lower() not in ("", "0", "false", "no", "off")


def _flags() -> dict:
    """逐项开关：默认全开；`AV_WIN_BOOST=0` 总关，单项 `AV_WIN_BOOST_PRIO=0` 等可单独关。"""
    try:
        import config
        master = bool(config.win_boost_enabled())
    except Exception:  # noqa: BLE001
        master = True
    master = master and _env_on("AV_WIN_BOOST", True)
    return {
        "priority": master and _env_on("AV_WIN_BOOST_PRIO", True),
        "power": master and _env_on("AV_WIN_BOOST_POWER", True),
        "timer": master and _env_on("AV_WIN_BOOST_TIMER", True),
        "threads": master and _env_on("AV_WIN_BOOST_THREADS", True),
        "awake": master and _env_on("AV_WIN_BOOST_AWAKE", True),
    }


# ====================== 状态 ======================
_state = {
    "applied": False,
    "old_priority_class": None,     # 启动时的进程优先级类（退出还原）
    "old_power": None,              # 启动时的节能节流状态 (ControlMask, StateMask)
    "timer_held": False,            # timeBeginPeriod(1) 是否还没配对释放
    "awake_held": False,            # SetThreadExecutionState 是否还举着
    "playing": False,
    "last_threads": [],             # 上一次真正被提权的线程 [(tid, 模块, 原优先级), …]
}


# ====================== 各项实现 ======================
def set_process_priority() -> bool:
    """① 整个进程提到 ABOVE_NORMAL。返回是否成功（失败静默，保证不影响播放）。"""
    _prime()
    if not _IS_WIN:
        return False
    try:
        k = _dll("kernel32")
        h = k.GetCurrentProcess()
        if _state["old_priority_class"] is None:
            _state["old_priority_class"] = int(k.GetPriorityClass(h))
        return bool(k.SetPriorityClass(h, ABOVE_NORMAL_PRIORITY_CLASS))
    except Exception:  # noqa: BLE001
        return False


def restore_process_priority() -> bool:
    """把进程优先级类还原成启动时那个（退出时调用）。"""
    _prime()
    if not _IS_WIN:
        return False
    old = _state.get("old_priority_class")
    if old is None:
        return False
    try:
        k = _dll("kernel32")
        return bool(k.SetPriorityClass(k.GetCurrentProcess(), int(old)))
    except Exception:  # noqa: BLE001
        return False


def disable_power_throttling() -> bool:
    """② 关掉 EcoQoS（进程级"别因为不在前台就降频"）。返回是否成功。"""
    _prime()
    if not _IS_WIN:
        return False
    try:
        k = _dll("kernel32")
        h = k.GetCurrentProcess()
        if _state["old_power"] is None:
            cur = _POWER_THROTTLING_STATE()
            cur.Version = _PT_CURRENT_VERSION
            if k.GetProcessInformation(h, _ProcessPowerThrottling, ctypes.byref(cur),
                                       ctypes.sizeof(cur)):
                _state["old_power"] = (int(cur.ControlMask), int(cur.StateMask))
        st = _POWER_THROTTLING_STATE()
        st.Version = _PT_CURRENT_VERSION
        st.ControlMask = _PT_EXECUTION_SPEED
        st.StateMask = 0                     # 0 = 不节流（旧系统上整块调用会失败 → 返回 False）
        return bool(k.SetProcessInformation(h, _ProcessPowerThrottling, ctypes.byref(st),
                                            ctypes.sizeof(st)))
    except Exception:  # noqa: BLE001
        return False


def restore_power_throttling() -> bool:
    op = _state.get("old_power")
    if not op or not _IS_WIN:
        return False
    try:
        k = _dll("kernel32")
        st = _POWER_THROTTLING_STATE()
        st.Version = _PT_CURRENT_VERSION
        st.ControlMask = int(op[0])
        st.StateMask = int(op[1])
        return bool(k.SetProcessInformation(k.GetCurrentProcess(), _ProcessPowerThrottling,
                                            ctypes.byref(st), ctypes.sizeof(st)))
    except Exception:  # noqa: BLE001
        return False


def power_throttling_state():
    """读回 (ControlMask, StateMask)；**本机不支持时返回 None**。

    ⚠ 实测（Win10 19045）：`SetProcessInformation(ProcessPowerThrottling, …)` **成功**
    （返回 TRUE、`GetLastError==0`），但 `GetProcessInformation` 对**同一个 class**
    返回 `ERROR_INVALID_PARAMETER(87)` —— 也就是说 **Win10 上能设、不能读回**
    （Win11 才有）。所以外面不能把"读不回来"当成"没设上"，只能用 Set 的返回值 + errno 判定。
    """
    _prime()
    if not _IS_WIN:
        return None
    try:
        k = _dll("kernel32")
        st = _POWER_THROTTLING_STATE()
        st.Version = _PT_CURRENT_VERSION
        if not k.GetProcessInformation(k.GetCurrentProcess(), _ProcessPowerThrottling,
                                       ctypes.byref(st), ctypes.sizeof(st)):
            return None
        return (int(st.ControlMask), int(st.StateMask))
    except Exception:  # noqa: BLE001
        return None


def timer_resolution(on=True) -> bool:
    """③ `timeBeginPeriod(1)` / `timeEndPeriod(1)` —— **必须配对**（系统是按引用计数的）。"""
    _prime()
    if not _IS_WIN:
        return False
    try:
        w = _dll("winmm")
        if on:
            if _state["timer_held"]:
                return True
            r = int(w.timeBeginPeriod(1))
            _state["timer_held"] = (r == 0)
            return r == 0
        if not _state["timer_held"]:
            return True
        r = int(w.timeEndPeriod(1))
        _state["timer_held"] = False
        return r == 0
    except Exception:  # noqa: BLE001
        return False


def timer_resolution_ns():
    """当前系统定时器分辨率（100ns 单位，越小越细）；查不到返回 None。仅供自检。"""
    _prime()
    if not _IS_WIN:
        return None
    try:
        n = _dll("ntdll")
        lo, hi, cur = (wintypes.ULONG(), wintypes.ULONG(), wintypes.ULONG())
        if n.NtQueryTimerResolution(ctypes.byref(lo), ctypes.byref(hi), ctypes.byref(cur)) != 0:
            return None
        return int(cur.value)
    except Exception:  # noqa: BLE001
        return None


def prevent_sleep(on=True) -> bool:
    """⑤ 播放期间防系统休眠/降频（`ES_CONTINUOUS | ES_SYSTEM_REQUIRED`）。"""
    _prime()
    if not _IS_WIN:
        return False
    try:
        k = _dll("kernel32")
        if on:
            r = int(k.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))
            _state["awake_held"] = bool(r)
            return bool(r)
        r = int(k.SetThreadExecutionState(ES_CONTINUOUS))
        _state["awake_held"] = False
        return bool(r)
    except Exception:  # noqa: BLE001
        return False


def _module_of_address(addr):
    """某个起址落在哪个模块里（返回 DLL 文件名小写；查不到空串）。"""
    if not addr:
        return ""
    try:
        k = _dll("kernel32")
        hmod = wintypes.HMODULE()
        flags = _GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | _GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT
        if not k.GetModuleHandleExW(flags, ctypes.c_void_p(addr), ctypes.byref(hmod)):
            return ""
        buf = ctypes.create_unicode_buffer(1024)
        if int(k.GetModuleFileNameW(hmod, buf, 1024)) <= 0:
            return ""
        return os.path.basename(buf.value).lower()
    except Exception:  # noqa: BLE001
        return ""


def _thread_start_address(h):
    """线程起始地址（未公开接口 `ThreadQuerySetWin32StartAddress`）。查不到返回 0。"""
    try:
        n = _dll("ntdll")
        addr = ctypes.c_void_p(0)
        ret = wintypes.ULONG(0)
        if n.NtQueryInformationThread(h, _ThreadQuerySetWin32StartAddress,
                                      ctypes.byref(addr), ctypes.sizeof(addr),
                                      ctypes.byref(ret)) != 0:
            return 0
        return int(addr.value or 0)
    except Exception:  # noqa: BLE001
        return 0


def boost_audio_threads() -> list:
    """④ 把"属于 Qt/FFmpeg 音频模块"的**本进程**线程提到 TIME_CRITICAL。

    已经是 15 的一律**不动**（Qt 自己提过了，见 §8.90.9 / §8.161.4）——所以正常情况下
    这里返回 `[]`；它是一条**兜底守卫**，不是主力。返回本次真正改动的 `[(tid, 模块, 原值)]`。
    """
    _prime()
    if not _IS_WIN:
        return []
    k = _dll("kernel32")
    changed = []
    snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if not snap or snap == _INVALID_HANDLE:
        return []
    try:
        e = _THREADENTRY32()
        e.dwSize = ctypes.sizeof(_THREADENTRY32)
        pid = os.getpid()
        ok = bool(k.Thread32First(snap, ctypes.byref(e)))
        while ok:
            if int(e.th32OwnerProcessID) == pid and int(e.th32ThreadID) != 0:
                tid = int(e.th32ThreadID)
                h = k.OpenThread(THREAD_QUERY_INFORMATION | THREAD_SET_INFORMATION, False, tid)
                if not h:
                    h = k.OpenThread(THREAD_QUERY_LIMITED_INFORMATION | THREAD_SET_INFORMATION,
                                     False, tid)
                if h:
                    try:
                        cur = int(k.GetThreadPriority(h))
                        if cur < THREAD_PRIORITY_TIME_CRITICAL:
                            mod = _module_of_address(_thread_start_address(h))
                            if any(hint in mod for hint in _AUDIO_MODULE_HINTS):
                                if k.SetThreadPriority(h, THREAD_PRIORITY_TIME_CRITICAL):
                                    changed.append((tid, mod, cur))
                    finally:
                        k.CloseHandle(h)
            ok = bool(k.Thread32Next(snap, ctypes.byref(e)))
    except Exception:  # noqa: BLE001
        pass
    finally:
        try:
            k.CloseHandle(snap)
        except Exception:  # noqa: BLE001
            pass
    if changed:
        _state["last_threads"] = list(changed)
    return changed


# ====================== 生命周期 ======================
def _schedule_thread_rescans() -> None:
    """Qt 的音频线程是**懒创建**的：起播瞬间可能还没齐 → 补扫几拍（守卫才有意义）。"""
    def _once():
        try:
            if _flags()["threads"]:
                boost_audio_threads()
        except Exception:  # noqa: BLE001
            pass
    try:
        from PySide6.QtCore import QTimer
        for ms in (300, 1000, 2500):
            QTimer.singleShot(ms, _once)
    except Exception:  # noqa: BLE001
        pass


def on_playing() -> None:
    """开始播放：定时器精度 + 防休眠 + 线程守卫（幂等）。"""
    f = _flags()
    if f["timer"]:
        timer_resolution(True)
    if f["awake"]:
        prevent_sleep(True)
    if f["threads"]:
        try:
            boost_audio_threads()
        except Exception:  # noqa: BLE001
            pass
        _schedule_thread_rescans()
    _state["playing"] = True


def on_idle() -> None:
    """暂停/停止：把"播放期间才该举着"的两项放下。"""
    timer_resolution(False)
    prevent_sleep(False)
    _state["playing"] = False


def _on_state_changed(playing) -> None:
    if playing:
        on_playing()
    else:
        on_idle()


def attach(engine) -> None:
    """把 `engine.state_changed` 接到本模块（幂等，重复调只接一次）。"""
    try:
        if getattr(engine, "_win_boost_wired", False):
            return
        engine.state_changed.connect(_on_state_changed)
        engine._win_boost_wired = True
    except Exception:  # noqa: BLE001
        pass


def apply(engine=None) -> dict:
    """启动时套上"常驻"的两项（进程优先级 + 关 EcoQoS），并把引擎接进来。

    按开关逐项执行，任一项失败都不影响别的（返回各项成功与否，供日志/探针核对）。
    """
    if not _IS_WIN:
        return {}
    f = _flags()
    report = {}
    if f["power"]:
        report["power"] = disable_power_throttling()
    if f["priority"]:
        report["priority"] = set_process_priority()
    _state["applied"] = True
    if engine is not None:
        attach(engine)
    return report


def restore() -> None:
    """退出时全部还原 —— 配对释放，别把机器级设置留在别人的系统上。"""
    if not _IS_WIN:
        return
    try:
        timer_resolution(False)
    except Exception:  # noqa: BLE001
        pass
    try:
        prevent_sleep(False)
    except Exception:  # noqa: BLE001
        pass
    try:
        restore_process_priority()
    except Exception:  # noqa: BLE001
        pass
    try:
        restore_power_throttling()
    except Exception:  # noqa: BLE001
        pass
    _state["applied"] = False
    _state["playing"] = False


def status() -> dict:
    """当前状态快照（探针 / 日志用）。"""
    _prime()
    out = {
        "available": _IS_WIN,
        "applied": _state["applied"],
        "playing": _state["playing"],
        "timer_held": _state["timer_held"],
        "awake_held": _state["awake_held"],
        "old_priority_class": _state["old_priority_class"],
        "last_threads": list(_state["last_threads"]),
        "flags": _flags(),
    }
    if _IS_WIN:
        try:
            out["priority_class"] = int(_dll("kernel32").GetPriorityClass(
                _dll("kernel32").GetCurrentProcess()))
        except Exception:  # noqa: BLE001
            out["priority_class"] = None
        out["timer_ns"] = timer_resolution_ns()
    return out
