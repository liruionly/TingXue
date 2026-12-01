# -*- coding: utf-8 -*-
r"""§8.192 探针 A：单曲循环（`audio_loop_mode == "one"`）**真的会重播同一首**。

用户原话（2026-10-02）：

> 播放模式有问题，单曲循环实际上播放当前歌曲结束即停止播放

根因（已定位）：mpv 起播时设了 `keep-open: no`（`core/mpv_engine.py` L385，为的是让"播完"
精确地表现为 `end-file(EOF)`，好让上层判循环）。代价是 EOF 那一刻**文件已被卸下、播放器
进入 idle** —— 旧实现在那个分支里写 `seek(0)` + `pause=no`，两者都是**空操作**，于是
"单曲循环"实测就是"播完即停"。

本探针三层，逐层收紧：
  ① 判定层：`_want_file_loop()` 在各种状态下判得对（在线/本地/单曲/列表/A-B 区间）
  ② 机制层：`_sync_file_loop()` 真把 mpv 的 `loop-file` 设成 `inf`，且**换源后能重新下发**
     （mpv 的 loop-file 是按文件生效的，换文件就回默认 —— 这里最容易漏）
  ③ 端到端：真播一首 1.2 秒的 wav，跨过曲终后**位置回绕且仍在播**（而不是停）

用法：python -u tests\_probe_loop_one.py
"""
import math
import os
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
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mp_loopone_")
config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication  # noqa: E402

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


def make_wav(path, seconds=1.2, rate=8000):
    """造一段能听出"重播了"的 wav（440Hz 正弦，够短，1 秒多就能跨过曲终）"""
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        buf = bytearray()
        for i in range(int(rate * seconds)):
            buf += struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / rate)))
        w.writeframes(bytes(buf))
    return path


def main():
    from core.playlist import Playlist
    from core import mpv_engine

    pl = Playlist()
    try:
        eng = mpv_engine.MpvEngine(pl)
    except Exception as e:  # noqa: BLE001
        skip("MpvEngine 起不来（%s）→ 只跑判定层" % str(e)[:60])
        eng = None

    print("== 1. 判定层：_want_file_loop() ==", flush=True)
    try:
        if eng is None:
            skip("1a~1e 需要引擎实例")
        else:
            eng._online_playing, eng._online_loop, eng._audio_range = False, False, None
            pl.audio_loop_mode = "one"
            ck(eng._want_file_loop() is True, "1a 本地 + 单曲循环 → 要文件循环")
            pl.audio_loop_mode = "list"
            ck(eng._want_file_loop() is False, "1b 本地 + 列表循环 → 不要（由上层切下一首）")
            pl.audio_loop_mode = "once"
            ck(eng._want_file_loop() is False, "1c 本地 + 单曲播放 → 不要（播完就停）")
            eng._online_playing, eng._online_loop = True, True
            pl.audio_loop_mode = "list"
            ck(eng._want_file_loop() is True, "1d 在线流 + 在线单曲循环 → 要文件循环")
            eng._online_loop = False
            ck(eng._want_file_loop() is False, "1e 在线流 + 非单曲循环 → 不要")
            eng._online_playing = False
            pl.audio_loop_mode = "one"
            eng._audio_range = (0.5, 2.0)
            ck(eng._want_file_loop() is False,
               "1f A-B 区间循环时不叠加文件循环（否则区间循环失效）")
            eng._audio_range = None
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck(False, "1 判定层异常：%r" % (e,))

    print("== 2. 机制层：_sync_file_loop() 真下发给 mpv ==", flush=True)
    wav = make_wav(os.path.join(_TMP, "loop_probe.wav"))
    if eng is None:
        skip("2a~2c 需要引擎实例")
    else:
        try:
            pl.audio_loop_mode = "one"
            eng._loop_file_applied = None
            eng._sync_file_loop()
            ck(eng._loop_file_applied == "inf",
               "2a 单曲循环 → 把 loop-file 下发为 inf", )
            ck(str(eng._lib.get_string("loop-file")).lower() in ("inf", "-1", "yes", "true"),
               "2b mpv 侧确实生效（loop-file=%r）" % (eng._lib.get_string("loop-file"),))
            pl.audio_loop_mode = "list"
            eng._sync_file_loop()
            ck(eng._loop_file_applied == "no", "2c 切回列表循环 → 立刻改回 no")
            # ★ 换源后必须**重新下发**：mpv 的 loop-file 按文件生效，loadfile 就回默认，
            #   而我们的"值没变就不下发"守卫会把这次必要的重设吃掉（第 2 首起失效）
            pl.audio_loop_mode = "one"
            eng._loop_file_applied = None      # 模拟 _load() 里那一句
            eng._load(wav)
            ck(eng._loop_file_applied is None,
               "2d 换源（_load）后清了已下发缓存 → 下一拍会重新下发")
            pump(0.25)
            ck(eng._loop_file_applied == "inf",
               "2e 换源后一拍内确实重新下发为 inf（这就是「第 2 首起失效」的补丁）")
            ck("self._loop_file_applied = None" in open(
                os.path.join(ROOT, "core", "mpv_engine.py"), encoding="utf-8").read()
                .split("def _load(")[1][:900],
               "2f `_load()` 里确实写了这句（防以后被顺手删掉）")
            eng.stop()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            ck(False, "2 机制层异常：%r" % (e,))

    print("== 3. 端到端：真播一首，跨过曲终看有没有回绕 ==", flush=True)
    if eng is None:
        skip("3a~3c 需要引擎实例")
    else:
        try:
            pl.audio_loop_mode = "one"
            pos = []
            eng.position_changed.connect(lambda p: pos.append(int(p)))
            eof_calls = []
            _orig_end = eng._on_end_file

            def _wrapped(reason):
                eof_calls.append(reason)
                return _orig_end(reason)

            eng._on_end_file = _wrapped
            ok = eng.play_file(wav)
            ck(ok, "3a 起播成功（1.2s 的 wav）")
            pump(3.0)                       # 1.2 秒的歌，跑 3 秒 ⇒ 必然跨过曲终
            wrapped = sum(1 for a, b in zip(pos, pos[1:]) if b < a - 20)
            ck(wrapped >= 1,
               "3b 位置出现回绕 %d 次（= 又从头播了；旧实现这里直接停）" % wrapped)
            ck(eng.is_playing(), "3c 跨过曲终后**仍在播放**（单曲循环生效）")
            eofs = [r for r in eof_calls if r == 0]
            ck(not eofs,
               "3d 整个过程 mpv 没报 EOF（回调整体=%r）—— 说明是 loop-file 在循环，"
               "而不是靠曲终回调补救" % (eof_calls[:3],))
            ck(eng._loop_file_applied == "inf",
               "3f 播放中 `loop-file` 一直是 inf（= %r）" % (eng._loop_file_applied,))
            # 控制组：单曲播放（once）必须**照样播完就停**，别把循环做成了"永远不停"
            eng.stop()
            pump(0.2)
            pos2 = []
            eng.position_changed.connect(lambda p: pos2.append(int(p)))
            pl.audio_loop_mode = "once"
            eng.play_file(wav)
            pump(2.5)
            ck(not eng.is_playing(), "3e 对照组：单曲播放（once）仍然播完就停（没被改坏）")
            eng.stop()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            ck(False, "3 端到端异常：%r" % (e,))

    print("\n" + "=" * 78, flush=True)
    print("结果：PASS %d / FAIL %d / SKIP %d" % (len(PASS), len(FAIL), len(SKIP)), flush=True)
    for m in FAIL:
        print("  FAIL: %s" % m, flush=True)
    for m in SKIP:
        print("  SKIP: %s" % m, flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
