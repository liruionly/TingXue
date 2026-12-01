# -*- coding: utf-8 -*-
r"""音频输出设备「热插拔跟随」回归（§2026-09-23，DB 提交的修复）。

要修的 bug：启动时音频设备还没就绪（或默认设备是个禁用设备），`QAudioOutput` 构造时
就把自己绑死在那个**无效设备**上，之后插上耳机/音箱**不会自动切** →
用户观感"打包到别的电脑没声音"。

修法（`core/audio_engine.py`）：监听 `QMediaDevices.audioOutputsChanged`，在
"用系统默认设备"模式下重新 `setDevice(defaultAudioOutput())`。

本探针守五件事（**不能用"拔插耳机"来测**，所以用"把输出强制绑到空设备 + 手动 emit
那根信号"来复现，这也是唯一可重复的做法）：

  [A] **接线真的通**：`QMediaDevices.audioOutputsChanged` → 处理函数（emit 一次即可验）
  [B] **真的能救回来**：输出被绑到空设备后，一次设备变化事件就重绑到系统默认
  [C] **不打扰手动选择**：`bind_audio_device_id` 非空时不自动切
  [D] `set_audio_device()` 三条分支（"" / 有效 id / 不存在的 id）
  [E] **播放中切设备不会播不动**（这正是热插拔时会发生的事：正在放歌，插上耳机）

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_audio_device.py
"""
import os
import sys
import tempfile
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtMultimedia import QAudioDevice, QMediaDevices  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_audiodev_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")
config.UI_SHELL = True

from core.audio_engine import AudioEngine, _dev_text  # noqa: E402
from core.playlist import Playlist  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


app = QApplication([])


def pump(sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


# 槽里抛异常的捕获器：Qt/PySide6 对"信号槽里的 Python 异常"是**打印 traceback 然后继续**
# 的（不像普通调用那样往上抛），所以光看流程走没走完是**发现不了**的 —— 必须抓
# `sys.excepthook`。这正是原修复能"看着正常、其实失效"的原因之一。
_caught = []
_real_hook = sys.excepthook


def _hook(t, v, tb):
    _caught.append(f"{t.__name__}: {v}")
    _real_hook(t, v, tb)


sys.excepthook = _hook


default_dev = QMediaDevices.defaultAudioOutput()
all_devs = QMediaDevices.audioOutputs()
print("=" * 88)
print(f"本机默认输出: {default_dev.description()!r}  共 {len(all_devs)} 个输出设备", flush=True)

pl = Playlist()
eng = AudioEngine(pl)
pump(0.2)

# ---------------------------------------------------------------- [0] 前置
print("\n[0] 前置：默认绑定状态", flush=True)
_before = eng._audio_output.device()
ck(not _before.isNull(),
   f"0a. 启动时输出绑的是**有效设备**（{_before.description()!r}）")
ck(isinstance(default_dev.isNull(), bool),
   f"0b. `QAudioDevice.isNull()` 返回的是真 bool（`is False` 那种写法才可靠；"
   f"实测 {type(default_dev.isNull()).__name__}）")
ck(pl.bind_audio_device_id == "",
   "0c. `bind_audio_device_id` 初始为空（=「用系统默认设备」模式）")


def _force_null_device():
    """把输出强制绑到一个**空设备**。

    ⚠ 实测结论（第一版探针就栽在这儿）：**Qt 把 `setDevice(QAudioDevice())` 当成
    "恢复默认设备"**，所以这么调之后 `device().isNull()` 仍然是 False —— 根本模拟不出
    "绑死在无效设备"那个状态。真要复现只发生在"启动时一台设备都没有"那一刻，
    在已经枚举出设备的机器上**无法人为构造**。
    于是本探针改用等价的强判据：**把输出故意绑到"非默认"设备**（=引用了错误的设备），
    看一次设备变化事件能不能把它纠回系统默认 —— 这正是修复要保证的语义。
    """
    eng._audio_output.setDevice(QAudioDevice())
    return eng._audio_output.device()


def _non_default_device():
    """找一台**不是系统默认**的输出设备（找不到返回 None）。"""
    for d in all_devs:
        try:
            if not d.isNull() and d.id() != default_dev.id():
                return d
        except Exception:  # noqa: BLE001
            continue
    return None


# ---------------------------------------------------------------- [A]+[B] 接线 + 能纠回来
print("\n[A/B] 把输出绑到**非默认**设备 → 一次设备变化事件能否纠回系统默认", flush=True)
print("      （同时验证两件事：信号接线成立 + 处理函数确实会重绑默认）", flush=True)

# ⚠ 这里必须用**引擎自己那个 QMediaDevices 实例**来 emit。
# 为什么不能在类上 emit：`QMediaDevices.audioOutputsChanged`（类级）是未绑定的
# `Signal` 描述符，**没有 `.emit` 也没有 `.connect`** —— 那正是原修复静默失效的原因
# （类级 connect 抛 AttributeError，被 try/except 吞掉）—— 见下面 A1 那条留证。
_md = getattr(eng, "_media_devices", None)
ck(_md is not None,
   "A0. 引擎**持有一个 QMediaDevices 实例**（类级 connect 是错的，必须用实例；"
   "没有它说明「监听设备变化」这条线根本没接上）")
if _md is None:
    print("  ----  没有 _media_devices 实例 → 后续 A/B/C 段无法验证", flush=True)

_wrong = _non_default_device()
if _md is None or _wrong is None:
    print("  ----  前置不满足（无实例 或 本机只有一台输出设备）→ A/B 段跳过", flush=True)
else:
    # 先证明"类级 connect 是坏的"（这是原修复失效的直接证据，也防止将来有人改回去）
    try:
        from PySide6.QtCore import Signal as _Sig
        _cls_sig = QMediaDevices.audioOutputsChanged
        ck(isinstance(_cls_sig, _Sig) and not hasattr(_cls_sig, "connect"),
           "A1. 留证：**类级** `QMediaDevices.audioOutputsChanged` 没有 `.connect`"
           f"（类型 {type(_cls_sig).__name__}）—— 所以类级 connect 必然抛异常、"
           "被 try/except 静默吞掉")
    except Exception as e:  # noqa: BLE001
        print(f"  ----  A1 留证失败：{e!r}", flush=True)

    eng._audio_output.setDevice(_wrong)
    pump(0.2)
    ck(eng._audio_output.device().id() == _wrong.id(),
       f"Aa. 已把输出故意绑到非默认设备（{_wrong.description()!r}）")

    # **只 emit 信号**，绝不直接调用处理函数 —— 这样才验证得到"接线"
    _caught.clear()
    _md.audioOutputsChanged.emit()
    pump(0.3)
    _now = eng._audio_output.device()
    ck(_now.id() == default_dev.id(),
       f"Ab. **只发信号就已经纠回系统默认**（{_now.description()!r}）"
       " —— 证明①信号确实接到了处理函数②它确实重绑了默认设备")
    ck(_now.id() != _wrong.id(),
       "Ac. 不再是那台绑错的设备")
    ck(not _caught,
       f"Ad. 槽里没有抛异常（异常会被 Qt 打成 traceback 然后**继续**，"
       f"光看流程根本发现不了；这里显式守住）{_caught}")

# 顺带记一笔：`setDevice(空设备)` 的语义（上面那段注释的依据）
_force_null_device()
pump(0.2)
ck(not eng._audio_output.device().isNull(),
   "Ae. 附注：`setDevice(QAudioDevice())` 被 Qt 当成「恢复默认」（isNull 仍为 False）"
   " —— 所以「无效设备」这个状态在已枚举出设备的机器上**无法人为构造**，"
   "本探针才改用上面那条等价判据")

# ---------------------------------------------------------------- [C] 不打扰手动选择
print("\n[C] 不打扰用户手动指定的设备", flush=True)
if _md is None or _wrong is None:
    print("  ----  前置不满足，C 段跳过", flush=True)
else:
    # 用**最自然的调用方式**：把 `QAudioDevice.id()`（**QByteArray**，不是 str）交给
    # `set_audio_device`。原代码会把 QByteArray 原样存进 playlist，随后
    # `_on_audio_devices_changed` 里的 `.strip()` 直接抛
    # `AttributeError: 'QByteArray' object has no attribute 'strip'`（实测踩过）。
    eng.set_audio_device(default_dev.id())
    ck(isinstance(pl.bind_audio_device_id, str),
       f"C1. 传 `QAudioDevice.id()`（QByteArray）后被**归一成 str** 存下来"
       f"（实测类型 {type(pl.bind_audio_device_id).__name__}）")
    ck(pl.bind_audio_device_id == _dev_text(default_dev.id()),
       "C2. 归一后的值与设备 id 一致（没有变成 `b'...'` 那种带前缀的字符串）")

    # 再故意把输出绑错 → 发信号 → 应当**不被改写**（用户手动选过就不打扰）
    eng._audio_output.setDevice(_wrong)
    pump(0.2)
    _caught.clear()
    _md.audioOutputsChanged.emit()
    pump(0.3)
    ck(eng._audio_output.device().id() == _wrong.id(),
       f"C3. 有手动指定时，设备变化事件**不改写输出**（仍是 {_wrong.description()!r}"
       f"，没有被自动切到默认 {default_dev.description()!r}）")
    ck(not _caught,
       f"C4. 而且**槽里没有抛任何异常**（守卫是靠 return 实现的，不是靠崩溃）{_caught}")
    pl.bind_audio_device_id = ""

# ---------------------------------------------------------------- [D] set_audio_device
print("\n[D] `set_audio_device()` 三条分支", flush=True)
if _md is not None:
    _md.audioOutputsChanged.emit()      # 先恢复到有效状态
    pump(0.2)

eng.set_audio_device("")
ck(pl.bind_audio_device_id == "" and not eng._audio_output.device().isNull(),
   f"D1. 传空串 → 记为空（走默认）且输出有效"
   f"（{eng._audio_output.device().description()!r}）")

if len(all_devs) >= 2:
    _other = all_devs[1]
    eng.set_audio_device(_other.id())
    ck(pl.bind_audio_device_id == _dev_text(_other.id())
       and eng._audio_output.device().id() == _other.id(),
       f"D2. 传有效 id → 输出切到那台设备（{_other.description()!r}），"
       "且记录值已归一成 str")

eng.set_audio_device("__不存在的设备__")
_kept = eng._audio_output.device()
ck(pl.bind_audio_device_id == "__不存在的设备__"
   and _kept.id() == QMediaDevices.defaultAudioOutput().id(),
   f"D3. 传不存在的 id → 回退系统默认并保留偏好值（AUD-041）"
   f"（当前 {_kept.description()!r}，记录 {pl.bind_audio_device_id!r}）")

dd = QMediaDevices.defaultAudioOutput()
eng.set_audio_device(dd.description())        # 按 description 也要能匹配上
ck(eng._audio_output.device().id() == dd.id(),
   "D4. 也能按**设备名**（description）匹配，不要求必须是 id 串")

eng.set_audio_device("")
pl.bind_audio_device_id = ""

# ---------------------------------------------------------------- [E] 播放中切设备
print("\n[E] 播放中切换设备（热插拔真实场景：正在放歌，插上耳机）", flush=True)
wav = os.path.join(TMP, "dev_probe.wav")
with wave.open(wav, "wb") as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(44100)
    import math
    import struct
    buf = bytearray()
    for i in range(44100 * 20):
        v = int(9000 * math.sin(2 * 3.14159 * 440 * i / 44100))
        buf += struct.pack("<hh", v, v)
    w.writeframes(bytes(buf))

pl.clear_audio()
pl.add_files([wav])
pl.set_current_index(0)
eng.play_index(0)
pump(2.0)
_p0 = eng.position()
ck(eng.is_playing() and _p0 > 0,
   f"E1. 起播正常（pos={_p0}ms）作为对照基线")

# 播放中改设备两次（等价于插入 → 系统改默认 → 跟随）
for _tag in ("第一次", "第二次"):
    if len(all_devs) >= 2:
        eng._audio_output.setDevice(all_devs[1] if _tag == "第一次" else all_devs[0])
    else:
        eng._audio_output.setDevice(default_dev)
    pump(0.4)
    if _md is not None:
        _md.audioOutputsChanged.emit()         # 热插拔会让这里触发
    pump(1.2)
    ck(eng.is_playing(),
       f"E2-{_tag}. 切设备后**仍在播放**（未被打断成停止态）"
       f"（当前 {eng._audio_output.device().description()!r}）")

_p1 = eng.position()
pump(1.5)
_p2 = eng.position()
ck(_p2 > _p1,
   f"E3. **切设备后进度仍在推进**（{_p1}ms → {_p2}ms）—— 说明音频链路真的活着，"
   "不是「界面显示在播、实际已经哑了」")
ck(not eng._audio_output.device().isNull(),
   f"E4. 结束时输出仍是有效设备（{eng._audio_output.device().description()!r}）")

eng.stop()
pump(0.3)

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
import shutil  # noqa: E402
shutil.rmtree(TMP, ignore_errors=True)
os._exit(0 if not FAIL else 1)
