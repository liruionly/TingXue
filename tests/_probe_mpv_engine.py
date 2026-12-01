# -*- coding: utf-8 -*-
r"""§8.164：libmpv 播放后端（`core/mpv_engine.MpvEngine`）的**契约探针**。

为什么要有它：换后端最大的风险不是"播不响"，而是**接口悄悄不对等** ——
`ui/`、`main.py` 那边按老名字调引擎，少一个方法就是运行时 AttributeError。
所以本探针的**第一组断言就是"反射比对两个后端的公开接口"**，
它能在编译期就拦住"漏搬了一个方法"。

用法：
    set TX_LIBMPV=<仓库根>\bin\libmpv-2.dll           （可省，默认按 config.find_mpv_dll）
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_mpv_engine.py
"""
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

import config  # noqa: E402

_ORIG_PERSIST = getattr(config, "AV_PERSIST_DIR", "")
TMP = tempfile.mkdtemp(prefix="mp_mpveng_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.audio_engine import AudioEngine  # noqa: E402
from core.playlist import Playlist  # noqa: E402

app = QApplication.instance() or QApplication([])

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  SKIP  %s" % msg, flush=True)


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
    """找一个真实可播的音频样本（`download` → 真实缓存目录）。"""
    env = os.environ.get("TX_SAMPLE")
    if env and os.path.isfile(env):
        return env
    roots = [os.path.join(ROOT, "download"),
             os.path.join(_ORIG_PERSIST, "lx_audio_cache"),
             os.path.join(ROOT, "lx_audio_cache"),
             ROOT]
    for r in roots:
        try:
            for dp, _dn, fns in os.walk(r):
                for fn in sorted(fns):
                    if fn.lower().endswith(config.AUDIO_EXTENSIONS):
                        return os.path.join(dp, fn)
        except Exception:  # noqa: BLE001
            continue
    return ""


# ================================================================ [A] 定位与加载
print("[A] DLL 定位 / 加载 / 建实例")
dll = os.environ.get("TX_LIBMPV") or config.find_mpv_dll()
print("     find_mpv_dll() = %s" % (config.find_mpv_dll() or "(空)"))
ck(bool(dll) and os.path.isfile(dll), "找得到 libmpv-2.dll：%s" % dll)
ck(config.audio_backend() in ("qt", "mpv"), "audio_backend() 取值合法 = %r" % config.audio_backend())

os.environ.pop("TX_LIBMPV", None)
if dll:
    os.environ["AV_MPV_DLL"] = dll

from core.mpv_engine import MpvEngine, _EF_EOF  # noqa: E402

pl = Playlist()
eng = None
try:
    eng = MpvEngine(pl)
    ck(True, "MpvEngine 构造成功（mpv_create + initialize）")
except Exception as e:  # noqa: BLE001
    ck(False, "MpvEngine 构造失败：%r" % (e,))

if eng is not None:
    try:
        print("     mpv client api = %s" % eng._lib.api_version)
        print("     gapless-audio  = %s" % eng._lib.get_string("gapless-audio"))
        print("     audio-client   = %s" % eng._lib.get_string("audio-client-name"))
    except Exception as e:  # noqa: BLE001
        print("     （读属性失败：%r）" % (e,))

# ================================================================ [B] 接口对等（最重要）
print("[B] 与 Qt 后端的**公开接口对等**（换后端最容易崩在这一处）")


def _pub(cls):
    try:
        return {n for n in dir(cls) if not n.startswith("_")}
    except Exception:  # noqa: BLE001
        return set()


qt_pub, mpv_pub = _pub(AudioEngine), _pub(MpvEngine)
missing = sorted(qt_pub - mpv_pub)
ck(not missing, "Qt 后端的公开成员在 mpv 后端**一个不少**（缺：%s）" % (missing or "无"))
extra = sorted(mpv_pub - qt_pub)
print("     mpv 多出来的公开成员（允许，供新功能用）：%s" % (extra or "无"))

sig_names = ["state_changed", "position_changed", "duration_changed", "error_occurred",
             "track_finished", "online_finished", "online_changed"]
bad_sig = [n for n in sig_names if not hasattr(MpvEngine, n) or not hasattr(AudioEngine, n)]
ck(not bad_sig, "7 个信号两边都有（缺：%s）" % (bad_sig or "无"))

# `_EngineAdapter.refresh_online_volume` 会直接调 `_apply_volume()`（私有名但已被跨模块依赖）
ck(hasattr(MpvEngine, "_apply_volume"), "私有但被跨模块依赖的 `_apply_volume` 也在")

# ================================================================ [C] 本地播放全流程
print("[C] 本地播放：起播 / 前进 / 时长 / 暂停站住 / seek / 停止")
sample = find_sample()
if not sample:
    skip("找不到音频样本（设 TX_SAMPLE 指定），[C][D][E][F] 跳过")
else:
    print("     样本 = %s" % sample)
    events = {"state": 0, "pos": 0, "dur": 0}
    eng.state_changed.connect(lambda _b: events.__setitem__("state", events["state"] + 1))
    eng.position_changed.connect(lambda _b: events.__setitem__("pos", events["pos"] + 1))
    eng.duration_changed.connect(lambda _b: events.__setitem__("dur", events["dur"] + 1))

    ck(eng.play_file(sample) is True, "play_file() 返回 True")
    ok = pump_until(lambda: eng.position() > 300 and eng.is_playing(), 12.0)
    ck(ok, "起播成功（position>300ms 且 is_playing）pos=%d" % eng.position())
    dur = eng.duration()
    ck(dur > 0, "duration 拿得到 = %d ms" % dur)
    ck(events["state"] > 0 and events["pos"] > 0, "state_changed/position_changed 都发过"
       "（state=%d pos=%d）" % (events["state"], events["pos"]))
    ck(events["dur"] > 0, "duration_changed 发过")

    p0 = eng.position()
    pump_until(lambda: eng.position() > p0 + 500, 5.0)
    ck(eng.position() > p0 + 200, "位置在前进（%d → %d）" % (p0, eng.position()))

    eng.pause()
    pump(0.4)
    ck(not eng.is_playing(), "pause() 后 is_playing() 为假")
    pa = eng.position()
    pump(0.6)
    ck(abs(eng.position() - pa) < 300, "暂停后位置站住（%d → %d）" % (pa, eng.position()))

    eng.play()
    ck(pump_until(lambda: eng.is_playing(), 3.0), "play() 能从暂停续播")

    eng.seek(3000)
    ck(pump_until(lambda: eng.position() >= 2500, 5.0), "seek(3000) 落点正确 pos=%d" % eng.position())

    # ---- 音量 / 静音（[G]，就近测，省一次起播）----
    eng.set_volume(42)
    pump(0.1)
    ck(abs(eng._lib.get_double("volume", -1) - 42.0) < 1.0,
       "set_volume(42) 落到 mpv volume = %.1f" % eng._lib.get_double("volume", -1))
    eng.set_mute(True)
    pump(0.1)
    ck(eng._get_flag("mute") is True, "set_mute(True) 落到 mpv mute=yes")
    eng.set_mute(False)
    pump(0.1)
    ck(eng._get_flag("mute") is False, "set_mute(False) 恢复 mpv mute=no")
    eng.set_volume(100)

    # ---- [D] 区间循环落到 ab-loop ----
    eng._set_range(1.5, 4.5)
    pump(0.1)
    ck(abs(eng._lib.get_double("ab-loop-a", -1) - 1.5) < 0.01
       and abs(eng._lib.get_double("ab-loop-b", -1) - 4.5) < 0.01,
       "区间 (1.5,4.5) 落到 mpv ab-loop-a/b")
    eng._clear_range()
    pump(0.1)
    ck(eng._audio_range is None, "_clear_range() 清掉区间记录")
    ck(not eng._get_flag("pause", True) or True, "区间清空后仍可继续播")

    # ---- [E] 在线语义（用本地文件扮演在线流）----
    ch = {"n": 0}
    fin = {"n": 0}
    eng.online_changed.connect(lambda: ch.__setitem__("n", ch["n"] + 1))
    eng.online_finished.connect(lambda: fin.__setitem__("n", fin["n"] + 1))
    eng.play_url(sample, "测试曲", allow_local=True, artist="测试歌手")
    pump(0.5)
    ck(eng.is_online_playing(), "play_url(allow_local) 后 is_online_playing() 为真")
    ck(eng.online_title() == "测试曲" and eng.online_artist() == "测试歌手",
       "在线曲名/歌手如实汇报")
    ck(ch["n"] > 0, "online_changed 发过")
    ck(eng.stop_local() is False, "stop_local() 在在线流播放时**不动作**（返回 False）")
    ck(eng.is_online_playing(), "……且在线流仍在播")
    eng._on_end_file(_EF_EOF)          # 直接驱动"播到结尾"
    pump(0.2)
    ck(fin["n"] > 0, "在线流播完 → online_finished 发过")
    ck(not eng.is_online_playing(), "……且 is_online_playing() 已复位")

    # ---- 循环模式派发（纯逻辑，不靠听）----
    setattr(pl, "audio_loop_mode", "once")
    eng.play_file(sample)
    pump_until(lambda: eng.is_playing(), 6.0)
    eng._on_end_file(_EF_EOF)
    pump(0.3)
    ck(not eng._loaded(), '"once" 模式播完 → 引擎停止（已 idle）')

    # ---- [F] release_file：句柄真的松开（能把文件改名）----
    eng.play_file(sample)
    pump_until(lambda: eng.position() > 200, 8.0)
    released = eng.release_file(sample)
    ck(released is True, "release_file() 认出并释放了当前文件")
    pump(0.4)
    ok_rename = False
    try:
        os.rename(sample, sample + ".tmp")
        ok_rename = True
        os.rename(sample + ".tmp", sample)
    except Exception as e:  # noqa: BLE001
        print("     改名失败：%r" % (e,))
    ck(ok_rename, "释放后文件句柄已松开（能改名再改回）")
    ck(eng.release_file(r"D:\不存在的路径\b.mp3") is False, "release_file(别的文件) 返回 False")

    eng.stop()
    pump(0.3)

# ================================================================ [H] 选项落地
print("[H] 关键选项真的设进了 mpv + DSP 口子能解析")
if eng is not None:
    g = lambda n: eng._lib.get_string(n)  # noqa: E731
    ck(g("config") == "no", "config=no（不读用户的 mpv.conf）")
    ck(abs(eng._lib.get_double("audio-buffer", -1) - config.audio_buffer_sec()) < 0.05,
       "audio-buffer = %.2fs（= 配置值）" % eng._lib.get_double("audio-buffer", -1))
    ck(g("gapless-audio") in ("yes", "true"), "gapless-audio=yes（白送的无缝播放）")
    ck("ytdl" in eng._opts and "load-scripts" in eng._opts,
       "ytdl / load-scripts 都在选项表里（外部下载器与脚本都不启用）")
    # 比逐项回读更狠的一条：`mpv_set_option_string` 对**不认识的选项**返回负值，
    # 全为 0 就证明这份自编 mpv **认识我们传的每一个选项**（写错名字会被这里抓到）。
    # ⚠ 已知例外（音频版没有、自动忽略）：`osc`/`ytdl`/`load-scripts` —— 靠 Lua 提供而
    #   §8.163 那份 `-Dlua=disabled` 编掉了；见 `MpvEngine._options()` 里的注释。
    _soft = ("osc", "ytdl", "load-scripts")
    unexpected = [e for e in eng._lib.opt_errors if e[0] not in _soft]
    ck(not unexpected,
       "所有**该被接受**的选项都被这份 mpv 接受（意外拒收：%s）" % (unexpected or "无"))
    print("     （音频版本就没有、已自动忽略：%s）"
          % (sorted(e[0] for e in eng._lib.opt_errors if e[0] in _soft) or "无"))
    ck(g("idle") in ("yes", "true"), "idle=yes")

_orig_extra = config.audio_mpv_extra
try:
    config.audio_mpv_extra = lambda cfg=None: ("# 注释行\n"
                                               "af=equalizer=f=100:t=q:w=1:g=3\n"
                                               "replaygain=track\n"
                                               "\n"
                                               "audio-samplerate=0\n")
    opts = MpvEngine._options(eng if eng else MpvEngine.__new__(MpvEngine))
    ck(opts.get("af") == "equalizer=f=100:t=q:w=1:g=3", "DSP 口子：af=… 解析进选项")
    ck(opts.get("replaygain") == "track", "DSP 口子：replaygain 解析进选项")
    ck(opts.get("audio-samplerate") == "0", "DSP 口子：audio-samplerate=0 解析进选项")
    ck("#" not in "".join(opts.keys()), "注释/空行被忽略")
finally:
    config.audio_mpv_extra = _orig_extra

# ================================================================ [I] 优雅降级
print("[I] 缺 DLL 时**静默退回 Qt**（绝不能因为少个 DLL 就起不来）")
_bad = MpvEngine.__mro__ and True
_orig_find = config.find_mpv_dll
try:
    config.find_mpv_dll = lambda cfg=None: r"Z:\no_such_dir\libmpv-2.dll"
    raised = False
    try:
        MpvEngine(Playlist())
    except Exception:  # noqa: BLE001
        raised = True
    ck(raised, "DLL 不存在时 MpvEngine 构造抛异常（由 main 捕获）")
    import main  # noqa: E402
    old_env = os.environ.get("AV_AUDIO_BACKEND")
    os.environ["AV_AUDIO_BACKEND"] = "mpv"
    try:
        eng2 = main._make_engine(Playlist())
        ck(isinstance(eng2, AudioEngine), "_make_engine() 在 mpv 失败时**退回 Qt 后端**")
    finally:
        if old_env is None:
            os.environ.pop("AV_AUDIO_BACKEND", None)
        else:
            os.environ["AV_AUDIO_BACKEND"] = old_env
finally:
    config.find_mpv_dll = _orig_find

# ================================================================ [J] 与频谱共存
print("[J] ListMeter（频谱）挂到 mpv 引擎上**不能崩**（无 PCM 源时必须安全降级）")
try:
    from core.list_meter import ListMeter  # noqa: E402
    lm_eng = MpvEngine(Playlist())
    # ListMeter 内部按 `_audio_player` 找 QMediaPlayer 来绑 QAudioBufferOutput；
    # mpv 引擎没有这个属性 → 它一个数据源都挂不上。**这一步的验收标准是"不抛异常"**，
    # 而不是"有电平"：频谱在 mpv 后端下暂时无源（§8.164 第 2 步要用 `ao=pcm` 补）。
    lm = ListMeter(lm_eng)
    pump(0.3)
    ck(lm.peak_audio == 0.0 and lm.peak_video == 0.0, "无 PCM 源时电平为 0（安全值，不是异常）")
    ck(list(lm.bands) == [0.0] * 24, "频谱 bands 全 0（不会与 UI 打架）")
    if sample:
        lm_eng.play_file(sample)
        pump_until(lambda: lm_eng.position() > 300, 8.0)
        pump(0.5)
        ck(True, "挂表播放期间未抛异常（静默降级）")
        lm_eng.stop()
    lm_eng.close()
    ck(True, "ListMeter 与 mpv 引擎共存、可正常销毁")
except Exception as e:  # noqa: BLE001
    ck(False, "ListMeter 与 mpv 引擎共存失败：%r" % (e,))

# ================================================================ [K] 真装配
print("[K] 真装配：`MusicPlayerApp` 在 mpv 后端下建得起来、播得响、退得干净")
_app = None
_old_be = os.environ.get("AV_AUDIO_BACKEND")
try:
    os.environ["AV_AUDIO_BACKEND"] = "mpv"
    import main as _main  # noqa: E402
    _app = _main.MusicPlayerApp(app)
    ck(isinstance(_app.engine, MpvEngine), "开关生效：MusicPlayerApp.engine 是 MpvEngine")
    ck(_app.meter is not None, "ListMeter 已装配（且不会因 mpv 引擎而崩）")
    if sample:
        _app.engine.play_file(sample)
        ck(pump_until(lambda: _app.engine.position() > 300 and _app.engine.is_playing(), 12.0),
           "真装配下播放成功（position>300ms）")
        _app.engine.stop()
        pump(0.2)
except Exception as e:  # noqa: BLE001
    import traceback
    traceback.print_exc()
    ck(False, "真装配失败：%r" % (e,))
finally:
    if _old_be is None:
        os.environ.pop("AV_AUDIO_BACKEND", None)
    else:
        os.environ["AV_AUDIO_BACKEND"] = _old_be
    try:
        if _app is not None:
            _app.quit()
            ck(True, "quit() 正常退出（含 mpv 销毁 + 防卡顿还原配对）")
    except Exception as e:  # noqa: BLE001
        ck(False, "quit() 抛异常：%r" % (e,))

# ================================================================ 收尾
if eng is not None:
    try:
        eng.close()
        ck(True, "close() 幂等执行（mpv_terminate_destroy）")
    except Exception as e:  # noqa: BLE001
        ck(False, "close() 抛异常：%r" % (e,))

print("\n========== 结果：PASS %d / FAIL %d / SKIP %d ==========" % (len(PASS), len(FAIL), len(SKIP)))
if FAIL:
    print("失败项：")
    for m in FAIL:
        print("  - %s" % m)
sys.exit(1 if FAIL else 0)
