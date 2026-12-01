# -*- coding: utf-8 -*-
r"""MP3 与 FLAC 的频谱响应快慢是否一致（用户实测："MP3 有些迟钝，FLAC 就很流畅"）。

为什么要单独一个探针：这个现象**看不出代码问题** —— 两句设定单独看都合理
（窗长按点数、包络按每次调用固定系数），只有把"不同格式的采样率与缓冲大小"
摆在一起才暴露。所以这里直接测"手感"：给一个阶跃（静音 → 1kHz 纯音 → 静音），
量出该频带爬升到 0.9、停声后落到 0.1 各要多少**音频毫秒**。

判据：两种典型输入下这两个时间都要接近，且都在合理量级（不能退化成"很迟钝"）。
    MP3 型：44.1kHz、每缓冲 1152 帧（26ms）
    FLAC 型：96kHz、每缓冲 1024 帧（10.7ms）

历史对照（修之前）：MP3 156.7 / 574.7 ms、FLAC 64.0 / 234.7 ms —— 差一倍多。

用法：
    python tests\_probe_spectrum_timing.py
"""
import array
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtMultimedia import QAudioBuffer, QAudioFormat   # noqa: E402
from PySide6.QtWidgets import QApplication                     # noqa: E402

app = QApplication([])
import core.spectrum as SP                                     # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


TONE = 1000.0
BAND = 12          # 24 条对数分带里 1kHz 落在第 13 条（下标 12）


def chunk(values, rate):
    arr = array.array("f")
    for v in values:
        arr.append(v)
        arr.append(v)
    f = QAudioFormat()
    f.setSampleRate(rate)
    f.setChannelCount(2)
    f.setSampleFormat(QAudioFormat.SampleFormat.Float)
    return QAudioBuffer(arr.tobytes(), f)


def measure(rate, frames):
    """返回 (爬升到0.9的ms, 落到0.1的ms, 实际窗长, 窗长ms)"""
    an = SP.SpectrumAnalyzer(bands=24)
    n_fft = an._n_fft_for(rate)
    step_ms = frames / rate * 1000.0

    for _ in range(int(0.8 * rate / frames) + 2):
        an.process(chunk([0.0] * frames, rate))

    up = None
    ph = 0
    for i in range(1, int(1.4 * rate / frames) + 1):
        vals = [0.7 * math.sin(2.0 * math.pi * TONE * (ph + k) / rate)
                for k in range(frames)]
        ph += frames
        an.process(chunk(vals, rate))
        if up is None and an.levels[BAND] >= 0.9:
            up = i * step_ms

    down = None
    for j in range(1, int(2.4 * rate / frames) + 1):
        an.process(chunk([0.0] * frames, rate))
        if an.levels[BAND] <= 0.1:
            down = j * step_ms
            break
    return up, down, n_fft, n_fft / rate * 1000.0


print("=" * 76)
print("频谱响应快慢：MP3 型 vs FLAC 型")
print("=" * 76)

mp3 = measure(44100, 1152)
flac = measure(96000, 1024)
print(f"  MP3 型（44.1kHz/1152帧）：爬升到 0.9 = {mp3[0]:.1f} ms"
      f"｜停声落到 0.1 = {mp3[1]:.1f} ms"
      f"｜窗 {mp3[2]} 点 = {mp3[3]:.0f} ms")
print(f"  FLAC 型（96kHz/1024帧）：爬升到 0.9 = {flac[0]:.1f} ms"
      f"｜停声落到 0.1 = {flac[1]:.1f} ms"
      f"｜窗 {flac[2]} 点 = {flac[3]:.0f} ms")

# ① 窗长按"时长"算 → 两种输入下窗的时长一致（这是手感一致的前提）
ck(abs(mp3[3] - flac[3]) < 15.0,
   f"① 两种输入的窗长时长一致（{mp3[3]:.0f} ms vs {flac[3]:.0f} ms）"
   f"—— 修之前 186 ms vs 85 ms")

# ② 爬升一致（修之前 156.7 vs 64.0，差 2.4 倍）
_r_up = max(mp3[0], flac[0]) / min(mp3[0], flac[0])
ck(_r_up < 1.35,
   f"② 两者起音快慢基本一致（{mp3[0]:.1f} vs {flac[0]:.1f} ms，比 {_r_up:.2f}）"
   f"—— 修之前是 2.4 倍")

# ③ 回落一致（修之前 574.7 vs 234.7，差 2.4 倍）
_r_dn = max(mp3[1], flac[1]) / min(mp3[1], flac[1])
ck(_r_dn < 1.35,
   f"③ 两者停声回落基本一致（{mp3[1]:.1f} vs {flac[1]:.1f} ms，比 {_r_dn:.2f}）"
   f"—— 修之前是 2.4 倍")

# ④ 量级本身要合理：起音不能退化成"很迟钝"
ck(mp3[0] < 130.0 and flac[0] < 130.0,
   f"④ 起音都在合理量级（{mp3[0]:.1f} / {flac[0]:.1f} ms < 130ms）")
ck(mp3[1] < 420.0 and flac[1] < 420.0,
   f"⑤ 回落都在合理量级（{mp3[1]:.1f} / {flac[1]:.1f} ms < 420ms）")

# ⑥ 更高采样率也要一致（192kHz 不该忽然变快或变慢）
h = measure(192000, 2048)
print(f"  192kHz/2048帧：爬升 {h[0]:.1f} ms｜回落 {h[1]:.1f} ms"
      f"｜窗 {h[2]} 点 = {h[3]:.0f} ms")
ck(abs(h[3] - mp3[3]) < 15.0,
   f"⑥ 192kHz 下窗长时长同样一致（{h[3]:.0f} ms）")
ck(max(h[0], mp3[0]) / min(h[0], mp3[0]) < 1.35,
   f"⑦ 192kHz 的起音也一致（{h[0]:.1f} vs {mp3[0]:.1f} ms）")

print()
print("=" * 76)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 76)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
