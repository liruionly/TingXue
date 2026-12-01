# -*- coding: utf-8 -*-
r"""§8.166：**mpv 抽头 → 频谱** 的契约探针。

分层验证，从部件到端到端：

  [A] **能力探测**：r14 那份 `pcm_tap_available()` 为真；换回我们自编那份（没有该属性）为假。
  [B] **真出帧**：播放中抽头能取到帧，采样率/声道/样本范围都对。
  [C] **pts 去重**：连读两次不会重复出帧；**暂停后不再出新帧**（天然实现"暂停频谱落下去"）。
  [D] ★ **端到端**：`MusicPlayerApp`（mpv 后端）播放时 `meter.peak_audio > 0` 且
      `bands` 里有非零 —— **这条才是"频谱真的活了"**。
  [E] **静默降级**：把 DLL 换成没有该属性的那份 → 抽头自认不可用、
      **播放照常**、meter 保持 0（不崩、不抛）。

用法：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_pcm_tap.py
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

_ORIG_PERSIST = getattr(config, "AV_PERSIST_DIR", "")

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.playlist import Playlist  # noqa: E402

app = QApplication.instance() or QApplication([])
PASS, FAIL, SKIP = [], [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


def pump(sec=0.0):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def pump_until(cond, timeout=10.0):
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


def find_sample():
    env = os.environ.get("TX_SAMPLE")
    if env and os.path.isfile(env):
        return env
    for r in (os.path.join(ROOT, "download"), os.path.join(ROOT, "lx_audio_cache")):
        for dp, _dn, fns in os.walk(r):
            for fn in sorted(fns):
                if fn.lower().endswith(config.AUDIO_EXTENSIONS):
                    return os.path.join(dp, fn)
    return ""


NO_TAP_DLL = os.path.join(ROOT, "_mpvbuild", "libmpv-2-ours-876ba7b.dll")
sample = find_sample()
print("[前置] 当前默认 DLL = %s" % config.find_mpv_dll())
print("[前置] 无抽头对照 DLL = %s（存在=%s）" % (NO_TAP_DLL, os.path.isfile(NO_TAP_DLL)))
print("[前置] 样本 = %s" % sample)

from core.mpv_engine import MpvEngine  # noqa: E402
from core.list_meter import ListMeter  # noqa: E402

# ================================================================ [A] 能力探测
print("[A] 能力探测")
eng = MpvEngine(Playlist())
ck(eng.pcm_tap_available() is True, "r14 那份：`pcm-tap-frame` 可用")
note("stats = %s" % eng.pcm_tap_stats())
eng.close()

os.environ["AV_MPV_DLL"] = NO_TAP_DLL
try:
    eng2 = MpvEngine(Playlist())
    ck(eng2.pcm_tap_available() is False, "自编那份：`pcm-tap-frame` 不可用（探测正确）")
    eng2.close()
finally:
    os.environ.pop("AV_MPV_DLL", None)

# ================================================================ [B] 真出帧
print("[B] 真出帧 + 样本范围")
frames = []
eng = MpvEngine(Playlist())
eng.set_pcm_sink(lambda mono, rate: frames.append((mono, rate)))
if sample:
    eng.play_file(sample)
    ck(pump_until(lambda: eng.position() > 300 and eng.is_playing(), 12.0),
       "起播成功（position>300ms）")
    # ★ 跳到 30 秒再量：歌曲开头常是极轻的前奏/淡入，在头 1~2 秒量峰值会得出
    #   "1e-4、频带全 0"的假象（第一版就是这么误判的）。
    eng.seek(30000)
    ck(pump_until(lambda: eng.position() >= 29500, 8.0), "seek 到 30s（挑一个肯定在放音的位置）")
    frames.clear()
    pump(1.5)
    ck(len(frames) > 3, "抽头出了 %d 帧" % len(frames))
    if frames:
        mono, rate = frames[-1]
        ck(rate > 0, "采样率 = %d（★ 抽头给的是**输出**采样率、不是源采样率 —— 这就是送进声卡前的那些样本）" % rate)
        ck(len(mono) > 64, "单帧样本数 = %d" % len(mono))
        mx = 0.0
        for m, _r in frames:
            if m:
                mx = max(mx, max(max(m), -min(m)))
        ck(0.0 <= mx <= 1.0001, "样本都在 [-1,1] 内（整段峰值 %.4f）" % mx)
        ck(mx > 0.01, "**整段峰值 %.4f > 0.01**（确实在放音，不是静音段）" % mx)
        nz = sum(1 for v in mono if v != 0.0)
        ck(nz > 0, "样本不是全零（非零 %d/%d）" % (nz, len(mono)))
    stats = eng.pcm_tap_stats()
    note("stats = %s" % stats)
    ck(stats["frames"] >= len(frames), "stats 里的出帧数与回调次数对得上")

    # ---- [C] pts 去重 + 暂停不再出帧 ----
    print("[C] pts 去重 / 暂停后不再出新帧")
    before = len(frames)
    pump(0.35)
    grew_playing = len(frames) - before
    ck(grew_playing >= 1, "播放中 0.35s 至少出一帧（实际 %d）" % grew_playing)
    eng.pause()
    pump(0.4)
    base = len(frames)
    pump(0.8)
    grew_paused = len(frames) - base
    ck(grew_paused == 0, "暂停后 0.8s **一帧都没出**（实际 %d）—— 频谱会自然落下" % grew_paused)
    eng.stop()
    pump(0.2)
else:
    skip("没有样本，[B][C] 跳过")
eng.close()

# ================================================================ [D] 端到端
print("[D] ★ 端到端：`MusicPlayerApp`（mpv 后端）里频谱真的活了吗")
app_ok = False
if sample:
    os.environ["AV_AUDIO_BACKEND"] = "mpv"
    try:
        import main as _main  # noqa: E402
        _app = _main.MusicPlayerApp(app)
        ck(isinstance(_app.engine, MpvEngine), "后端是 MpvEngine")
        ck(_app.engine.pcm_tap_available() is True, "App 里的引擎抽头可用")
        _app.engine.play_file(sample)
        ck(pump_until(lambda: _app.engine.position() > 400, 12.0), "App 里起播成功")
        # 同样跳到 30s 再量（避开极轻的前奏，否则会误判成"频谱没活"）
        _app.engine.seek(30000)
        ck(pump_until(lambda: _app.engine.position() >= 29500, 8.0), "App 里 seek 到 30s")
        pump(1.5)
        peak = _app.meter.peak_audio
        bands = _app.meter.bands
        nz = [i for i, b in enumerate(bands) if b > 0.02]
        note("peak_audio = %.4f，非零频带 %d/%d（%s）" % (peak, len(nz), len(bands), nz[:10]))
        ck(peak > 0.01, "**meter.peak_audio = %.4f > 0**（PCM 真的喂进来了）" % peak)
        ck(len(nz) >= 3, "**%d 个频带非零**（真 FFT 而不是空数组）" % len(nz))
        ck(len(bands) == 24, "频带数仍是 24（口径未变）")
        app_ok = True
        _app.engine.stop()
        pump(0.2)
        _app.quit()
        ck(True, "quit() 正常退出")
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck(False, "端到端失败：%r" % (e,))
    finally:
        os.environ.pop("AV_AUDIO_BACKEND", None)
else:
    skip("没有样本，[D] 跳过")

# ================================================================ [E] 静默降级
print("[E] 静默降级：换成没有该属性的 DLL")
if sample:
    os.environ["AV_MPV_DLL"] = NO_TAP_DLL
    try:
        e3 = MpvEngine(Playlist())
        lm = ListMeter(e3)
        e3.set_pcm_sink(lm.push_pcm)
        ck(e3.pcm_tap_available() is False, "抽头自认不可用")
        e3.play_file(sample)
        ck(pump_until(lambda: e3.position() > 400 and e3.is_playing(), 12.0),
           "**播放照常**（没有抽头也不影响放音）")
        pump(0.6)
        ck(lm.peak_audio == 0.0, "meter 保持 0（不崩、不抛）")
        ck(lm.peak_video == 0.0, "视频电平也为 0")
        note("stats = %s" % e3.pcm_tap_stats())
        e3.stop()
        pump(0.2)
        e3.close()
        ck(True, "降级路径收尾正常")
    except Exception as e:  # noqa: BLE001
        ck(False, "降级路径抛异常：%r" % (e,))
    finally:
        os.environ.pop("AV_MPV_DLL", None)
else:
    skip("没有样本，[E] 跳过")

print("\n========== 结果：PASS %d / FAIL %d / SKIP %d =========="
      % (len(PASS), len(FAIL), len(SKIP)))
for m in FAIL:
    print("  FAIL: %s" % m)
sys.exit(1 if FAIL else 0)
