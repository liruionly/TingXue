# -*- coding: utf-8 -*-
r"""§8.162 Windows 播放防卡顿五件套：**逐项实测**。

用户点名的 5 项（实现见 `core/win_boost.py`）：
  ① 进程提权 `ABOVE_NORMAL`   ② 关 Win11 EcoQoS   ③ timer 精度 15.6ms → 1ms
  ④ MMCSS/线程提权（Qt 的音频线程在 DLL 内部 → 只能跨线程 `SetThreadPriority`）
  ⑤ 播放期防休眠 `SetThreadExecutionState`

⚠ 全程把配置指到临时目录（不动开发机真实配置）。
⚠ 本探针会**真的**改本进程的机器级设置（这正是它的目的），但每段都成对还原，
   跑完 `restore()` 并把进程优先级类核对回原值；[E] 专门守"探针/测试进程不该被动"。
用法：python tests\_probe_win_boost.py
"""
import ctypes
import glob
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"   # 不起真窗口
os.environ["AV_HOTKEYS"] = "0"                # 别占键盘组合
os.environ["AV_LX_WARMUP"] = "0"              # 别在后台拉起 node 桥接

import config  # noqa: E402

_CFG = os.path.join(tempfile.mkdtemp(prefix="mp_winboost_"), "cfg.json")
config.AV_CONFIG_FILE_PATH = _CFG
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication  # noqa: E402

from core import win_boost as wb  # noqa: E402
from core.audio_engine import AudioEngine  # noqa: E402
from core.playlist import Playlist  # noqa: E402

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  SKIP  " + msg, flush=True)


app = QApplication([])


def pump(seconds, dt=0.003):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        app.processEvents()
        time.sleep(dt)


_ENV_KEYS = ("AV_WIN_BOOST", "AV_WIN_BOOST_PRIO", "AV_WIN_BOOST_POWER",
             "AV_WIN_BOOST_TIMER", "AV_WIN_BOOST_THREADS", "AV_WIN_BOOST_AWAKE")


def clean_env():
    for k in _ENV_KEYS:
        os.environ.pop(k, None)


# ---- 探针自用的小工具（只读，不改设置）----
def cur_priority_class():
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.GetCurrentProcess.argtypes = []
    k.GetPriorityClass.restype = ctypes.c_uint
    k.GetPriorityClass.argtypes = [ctypes.c_void_p]
    return int(k.GetPriorityClass(k.GetCurrentProcess()))


def enum_thread_prios():
    """本进程全部线程 {tid: 优先级}（进程内线程只能 OpenThread 查）。"""
    wb._prime()
    k = wb._dll("kernel32")
    out = {}
    snap = k.CreateToolhelp32Snapshot(wb.TH32CS_SNAPTHREAD, 0)
    if not snap or snap == wb._INVALID_HANDLE:
        return out
    try:
        e = wb._THREADENTRY32()
        e.dwSize = ctypes.sizeof(wb._THREADENTRY32)
        pid = os.getpid()
        ok = bool(k.Thread32First(snap, ctypes.byref(e)))
        while ok:
            if int(e.th32OwnerProcessID) == pid and int(e.th32ThreadID) != 0:
                h = k.OpenThread(wb.THREAD_QUERY_LIMITED_INFORMATION, False,
                                 int(e.th32ThreadID))
                if h:
                    try:
                        out[int(e.th32ThreadID)] = int(k.GetThreadPriority(h))
                    finally:
                        k.CloseHandle(h)
            ok = bool(k.Thread32Next(snap, ctypes.byref(e)))
    finally:
        k.CloseHandle(snap)
    return out


# ---- 样本 ----
SAMPLE = os.environ.get("TX_SAMPLE") or ""
if not SAMPLE:
    _cands = []
    for _d in (os.path.join(ROOT, "lx_audio_cache"), r"D:\AVPlayer\download\music"):
        for _pat in ("*.mp3", "*.flac", "*.m4a", "*.wav"):
            _cands += glob.glob(os.path.join(_d, _pat))
    _cands = [c for c in _cands if os.path.getsize(c) > 200 * 1024]
    if _cands:
        SAMPLE = _cands[0]

_ORIG_CLASS = cur_priority_class() if wb.available() else None

print("=" * 96)
print("[A] 开关语义：总开关 + 逐项环境开关")
print("=" * 96)
if not wb.available():
    skip("非 Windows —— 全部对照跳过")
else:
    clean_env()
    _f = wb._flags()
    ck(all(_f.values()), "A1. 默认（配置空 + 无环境变量）五项全开", repr(_f))

    os.environ["AV_WIN_BOOST"] = "0"
    _f = wb._flags()
    ck(not any(_f.values()), "A2. `AV_WIN_BOOST=0` 总关 → 五项全关", repr(_f))
    clean_env()

    os.environ["AV_WIN_BOOST_PRIO"] = "0"
    _f = wb._flags()
    ck((not _f["priority"]) and all(v for k, v in _f.items() if k != "priority"),
       "A3. `AV_WIN_BOOST_PRIO=0` 只关进程提权、其余照常", repr(_f))
    clean_env()

    config.av_save_config({"win_boost": False})
    _f = wb._flags()
    ck(not any(_f.values()), "A4. 配置里 `win_boost=false` → 五项全关", repr(_f))
    config.av_save_config({"win_boost": True})
    _f = wb._flags()
    ck(all(_f.values()), "A5. 配置里 `win_boost=true` → 五项全开", repr(_f))
    ck(bool(config.WIN_BOOST_DEFAULT) is True, "A6. `WIN_BOOST_DEFAULT` 默认就是 True")

print()
print("=" * 96)
print("[B] 五项逐项实测")
print("=" * 96)
if wb.available():
    clean_env()
    wb._prime()

    # B1 进程提权
    _before = cur_priority_class()
    _ok = wb.set_process_priority()
    _after = cur_priority_class()
    ck(_ok and _after == wb.ABOVE_NORMAL_PRIORITY_CLASS,
       "B1. 进程优先级提到 ABOVE_NORMAL", f"ok={_ok} {_before:#x}→{_after:#x}")
    _ok2 = wb.restore_process_priority()
    ck(_ok2 and cur_priority_class() == _ORIG_CLASS,
       "B1b. `restore_process_priority()` 还原回启动值",
       f"ok={_ok2} now={cur_priority_class():#x} want={_ORIG_CLASS:#x}")

    # B2 关 EcoQoS —— 本机是 **Win10 19045：能设、不能读回**（见 `wb.power_throttling_state`
    # 的说明），所以用「反证 + 正证」两步钉死，别让"读不回来"被误当成"没设上"。
    # ⚠ 注意：**成功的 Win32 调用不会把 GetLastError 清 0**（它只是不保证值有效），
    #   所以要判 err 必须自己先 `set_last_error(0)` —— 这正是第一版 B2 判错的原因：
    #   模块内部先试探性 `GetProcessInformation` 失败留下 87，随后的成功 Set 并不会把它抹掉。
    _k = wb._dll("kernel32")
    _bad = wb._POWER_THROTTLING_STATE()
    _bad.Version = wb._PT_CURRENT_VERSION
    ctypes.set_last_error(0)
    _ok_bad = bool(_k.SetProcessInformation(_k.GetCurrentProcess(), 4, ctypes.byref(_bad), 4))
    _err_bad = ctypes.get_last_error()
    ck((not _ok_bad) and _err_bad == 24,
       "B2 反证：故意传错 size → 调用失败（err=24 BAD_LENGTH），class=4 真被 API 校验、非空转",
       f"ok={_ok_bad} err={_err_bad}")

    _good = wb._POWER_THROTTLING_STATE()
    _good.Version = wb._PT_CURRENT_VERSION
    _good.ControlMask = wb._PT_EXECUTION_SPEED
    _good.StateMask = 0
    ctypes.set_last_error(0)
    _ok_good = bool(_k.SetProcessInformation(_k.GetCurrentProcess(), 4,
                                             ctypes.byref(_good), ctypes.sizeof(_good)))
    _err_good = ctypes.get_last_error()
    ck(_ok_good and _err_good == 0,
       "B2. 关 EcoQoS：正确参数下 `SetProcessInformation(…, State=不节流)` 返回 TRUE 且 err=0",
       f"ok={_ok_good} err={_err_good}")
    ck(wb.disable_power_throttling(), "B2b. 模块封装 `disable_power_throttling()` 也报成功")

    _st = wb.power_throttling_state()
    if _st is None:
        skip("B2c. 本机不支持回读该节流状态（Win10 实测 `GetProcessInformation` 返 err=87）"
             " —— Win10 能设不能读，Win11 才有回读")
    else:
        ck((_st[1] & 0x1) == 0,
           "B2c. 回读确认：执行速度节流位已清零",
           f"ControlMask={_st[0]} StateMask={_st[1]:#x}")
        wb.restore_power_throttling()
        ck(wb.power_throttling_state() is not None, "B2d. 还原节能状态（可回读）")

    # B3 定时器精度
    _t0 = wb.timer_resolution_ns()
    _ok = wb.timer_resolution(True)
    _t1 = wb.timer_resolution_ns()
    ck(_ok and _t1 is not None and _t1 <= 10000,
       "B3. `timeBeginPeriod(1)`：系统定时器精度真的到 ~1ms",
       f"ok={_ok} {_t0}→{_t1} (100ns)")
    _ok2 = wb.timer_resolution(False)
    ck(_ok2, "B3b. `timeEndPeriod(1)` 成对释放", f"{wb.timer_resolution_ns()}")

    # B4 线程守卫
    if not SAMPLE:
        skip("B4/B5/C 需要样本音频（设 TX_SAMPLE）")
    else:
        _eng = AudioEngine(Playlist())
        try:
            _eng.play_url(SAMPLE, "防卡顿自检", True)
            pump(3.0)
            _pr = enum_thread_prios()
            _top = max(_pr.values()) if _pr else -99
            ck(_top >= 14, "B4. 播放期本进程确有 TIME_CRITICAL 档位的音频线程",
               f"top={_top} 线程数={len(_pr)}")
            _changed = wb.boost_audio_threads()
            ck(isinstance(_changed, list), "B4b. 线程守卫可调用并返回改动清单",
               repr(_changed))
            if _changed:
                _pr2 = enum_thread_prios()
                ck(all(_pr2.get(t, -1) >= 15 for t, _m, _c in _changed),
                   "B4c. 被改过的线程现在确实 >= 15", repr(_changed))
            else:
                ck(True, "B4c. 无事可做（Qt 已把音频线程提到 15，守卫空转）—— 与 §8.90.9 实测一致")

            # B5 防休眠
            _ok = wb.prevent_sleep(True)
            ck(_ok, "B5. 防休眠 `SetThreadExecutionState(ES_CONTINUOUS|ES_SYSTEM_REQUIRED)` 举起")
            _ok2 = wb.prevent_sleep(False)
            ck(_ok2, "B5b. 放下（`ES_CONTINUOUS`）")

            # C 真链路接线
            print()
            print("=" * 96)
            print("[C] 真链路：engine.state_changed → 播放举手 / 空闲放手")
            print("=" * 96)
            wb.attach(_eng)
            _eng.state_changed.emit(True)
            pump(0.2)
            _s = wb.status()
            ck(_s["playing"] and _s["timer_held"] and _s["awake_held"],
               "C1. emit(True) → timer 举着 + 防休眠举着 + playing=True",
               repr({k: _s[k] for k in ("playing", "timer_held", "awake_held")}))
            _eng.state_changed.emit(True)
            pump(0.1)
            ck(wb.status()["timer_held"], "C2. 重复 emit(True) 幂等（不会重复 begin）")
            _eng.state_changed.emit(False)
            pump(0.2)
            _s = wb.status()
            ck((not _s["playing"]) and (not _s["timer_held"]) and (not _s["awake_held"]),
               "C3. emit(False) → 全部放下")
        finally:
            try:
                _eng.stop()
            except Exception:  # noqa: BLE001
                pass

print()
print("=" * 96)
print("[D] restore()：全部配对还原")
print("=" * 96)
if wb.available():
    wb.timer_resolution(True)
    wb.prevent_sleep(True)
    wb.set_process_priority()
    wb.restore()
    _s = wb.status()
    ck((not _s["timer_held"]) and (not _s["awake_held"]),
       "D1. timer / 防休眠 都放下", repr({k: _s[k] for k in ("timer_held", "awake_held")}))
    ck(cur_priority_class() == _ORIG_CLASS, "D2. 进程优先级类还原回启动值",
       f"{cur_priority_class():#x} vs {_ORIG_CLASS:#x}")
    ck((not _s["applied"]) and (not _s["playing"]), "D3. applied/playing 两个状态位复位")

print()
print("=" * 96)
print("[E] 只在真实入口生效：探针/测试构造 App **不**动机器级设置")
print("=" * 96)
if wb.available() and SAMPLE:
    import main as MP  # noqa: E402
    _cls0 = cur_priority_class()
    _player = MP.MusicPlayerApp(app)
    pump(0.4)
    ck(cur_priority_class() == _cls0,
       "E1. 构造 MusicPlayerApp **不**改进程优先级（`_REAL_APP` 闸）",
       f"{_cls0:#x}→{cur_priority_class():#x}")
    _s = wb.status()
    ck((not _s["applied"]) and (not _s["timer_held"]),
       "E2. 也**没有** apply()（applied=False、timer 未举）")
    ck(bool(getattr(MP, "_REAL_APP", False)) is False,
       "E3. `main._REAL_APP` 为 False —— 正是它闸住的")
    try:
        _player.quit()
    except Exception:  # noqa: BLE001
        pass
else:
    skip("[E] 需要样本音频")

print()
print("=" * 96)
print(f"结果：PASS {len(PASS)} / FAIL {len(FAIL)} / SKIP {len(SKIP)}")
for _m in FAIL:
    print(f"  FAIL {_m}")
print("=" * 96)
