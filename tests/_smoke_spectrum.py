# -*- coding: utf-8 -*-
"""真频谱分析：正确性验证（离线）。

"真频谱"必须能被证伪，所以这里测的是**物理正确性**，不是"有没有输出"：

  A. FFT 本身：纯音落在正确的 bin；纯 Python 实现与 numpy 结果逐点一致
  B. 采样读取：交错缓冲正确取单声道（不是把左右声道混在一起）
  C. **频率落带**（最关键）：100Hz 的纯音必须点亮最左的柱子、8kHz 必须点亮最右的，
     低频音乐不会点亮高频带 —— 这正是"伪频谱"做不到的事
  D. 静音 → 全 0；满幅 → 接近 1；单调性（能量越大柱子越高）
  E. 无 numpy 的兜底路径同样能得到正确结果（强制关掉 numpy 再跑一遍 C）
  F. 控件：按给定频带画、无数据时缓落归零、不变化不重绘
"""
import array
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtMultimedia import QAudioBuffer, QAudioFormat  # noqa: E402

app = QApplication([])

import core.spectrum as SP  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def make_buffer(samples, rate=44100, chans=2, fmt=None):
    """用真实 QAudioBuffer 包一段交错 PCM（走完整的解码后缓冲路径）"""
    fmt = fmt or QAudioFormat.SampleFormat.Int16
    if fmt == QAudioFormat.SampleFormat.Int16:
        arr = array.array("h", [int(max(-1.0, min(1.0, s)) * 32767) for s in samples])
    elif fmt == QAudioFormat.SampleFormat.Float:
        arr = array.array("f", samples)
    else:
        raise ValueError("未支持的格式")
    f = QAudioFormat()
    f.setSampleRate(rate)
    f.setChannelCount(chans)
    f.setSampleFormat(fmt)
    return QAudioBuffer(arr.tobytes(), f)


# 一次给够一整个分析窗（8192 点）的帧数。
# 为什么不能用几百帧：分析器会跨缓冲累积（见 `SpectrumAnalyzer._push`），
# 一次给不够就得靠"多次拼接 + 前面补零"，拼缝处会引入泄漏，把纯音的测量弄脏。
# 给足一窗，每次测的都是"完整窗内的纯音"，结果才干净。
FRAMES = 12288


def sine(n, freq, rate, amp=0.8, chans=2):
    """生成 chans 声道交错的正弦（两声道相同）"""
    out = []
    for i in range(n):
        v = amp * math.sin(2.0 * math.pi * freq * i / rate)
        out.extend([v] * chans)
    return out


print("=" * 74)
print("真频谱分析")
print("=" * 74)

# ---------------------------------------------------------------- A FFT 正确性
print("\n[A] FFT 落 bin 与实现一致性", flush=True)
N = 1024
sig = [math.sin(2.0 * math.pi * 64 * i / N) for i in range(N)]     # 整周期 → 正好落在 bin 64
py = SP._PyFFT(N)
mag_py = py.magnitudes(sig)
peak_bin = max(range(len(mag_py)), key=lambda k: mag_py[k])
print(f"    纯 Python FFT：峰值 bin = {peak_bin}（期望 64）", flush=True)
ck(peak_bin == 64, f"A1. 纯 Python FFT 峰值落在正确 bin（{peak_bin}）")

if SP._HAS_NUMPY:
    import numpy as np
    mag_np = np.abs(np.fft.rfft(np.asarray(sig))).tolist()
    worst = max(abs(mag_py[i] - mag_np[i]) for i in range(len(mag_np)))
    rel = worst / (max(mag_np) or 1.0)
    print(f"    与 numpy 的最大绝对偏差 = {worst:.6g}（相对 {rel:.2e}）", flush=True)
    ck(rel < 1e-9, f"A2. 纯 Python FFT 与 numpy 逐点一致（相对偏差 {rel:.1e}）")
else:
    ck(True, "A2. 无 numpy（跳过与 numpy 的一致性对比）")

# ---------------------------------------------------------------- B 采样读取
print("\n[B] 交错缓冲取单声道", flush=True)
# 左声道恒 0.5，右声道恒 -0.5 → 若取错声道会读到负值
inter = []
for _ in range(2048):
    inter.extend([0.5, -0.5])
buf = make_buffer(inter)
mono = SP._read_mono(buf, 1024)
ck(len(mono) == 1024, f"B1. 取到 1024 个采样（{len(mono)}）")
ck(all(v > 0.4 for v in mono), f"B2. 取的是第 0 声道（全为 +0.5，最小值 {min(mono):.3f}）")
ck(abs(mono[0] - 0.5) < 0.01, f"B3. 幅值正确（{mono[0]:.4f}）")

# ---------------------------------------------------------------- C 频率落带
print("\n[C] 频率落带（真频谱的核心判据）", flush=True)


def band_of(freq, bands=24, f_lo=SP.SpectrumAnalyzer.F_LO,
            f_hi=SP.SpectrumAnalyzer.F_HI):
    ratio = f_hi / f_lo
    for b in range(bands):
        lo = f_lo * (ratio ** (b / bands))
        hi = f_lo * (ratio ** ((b + 1) / bands))
        if lo <= freq < hi:
            return b
    return bands - 1


def analyze(freq, amp=0.8, rate=44100, settle=3):
    an = SP.SpectrumAnalyzer(bands=24)
    data = sine(FRAMES, freq, rate, amp=amp)
    b = make_buffer(data, rate=rate, chans=2)
    lv = None
    for _ in range(settle):
        lv = an.process(b)
    return lv, an


for freq in (100.0, 300.0, 1000.0, 4000.0, 8000.0):
    lv, an = analyze(freq)
    got = max(range(len(lv)), key=lambda i: lv[i])
    want = band_of(freq)
    print(f"    {freq:>6.0f}Hz → 能量最高的是第 {got:>2} 带"
          f"（该频率应属第 {want:>2} 带）  值={lv[got]:.3f}", flush=True)
    ck(abs(got - want) <= 1, f"C. {freq:.0f}Hz 落在第 {want} 带（实测 {got}）")

# 低频不该点亮高频带（伪频谱做不到这一点）
lv_low, _ = analyze(80.0)
print(f"    80Hz 的频带分布：{[round(v, 2) for v in lv_low]}", flush=True)
high_energy = max(lv_low[16:])          # 第 16 带以上 ≈ 3kHz+
low_energy = max(lv_low[:6])            # 第 6 带以下 ≈ 260Hz 以内
ck(low_energy > 0.5, f"C6. 80Hz 点亮低频带（{low_energy:.3f}）")
ck(high_energy < 0.15,
   f"C7. **高频带几乎无能量**（{high_energy:.3f}）—— 这是真频谱才有区分度")
ck(low_energy > high_energy * 5,
   f"C8. 低频/高频能量比 > 5（{low_energy / max(high_energy, 1e-6):.1f}）")

# 高频音同样只点亮高频带
lv_high, _ = analyze(10000.0)
print(f"    10kHz 的频带分布：{[round(v, 2) for v in lv_high]}", flush=True)
ck(max(lv_high[16:]) > 0.5 and max(lv_high[:6]) < 0.15,
   f"C9. 10kHz 只点亮高频带（高 {max(lv_high[16:]):.3f} / 低 {max(lv_high[:6]):.3f}）")

# 白噪声应该是"宽"的（多个带都有能量）
import random  # noqa: E402
random.seed(7)
noise = [random.uniform(-0.5, 0.5) for _ in range(FRAMES * 2)]
bv = make_buffer(noise)
an_n = SP.SpectrumAnalyzer(bands=24)
for _ in range(3):
    lv_n = an_n.process(bv)
spread = sum(1 for v in lv_n if v > 0.3)
print(f"    白噪声：24 带中有 {spread} 带能量 > 0.3", flush=True)
ck(spread >= 12, f"C10. 白噪声是宽带（{spread}/24 带有能量）")

# ---------------------------------------------------------------- C11 低频柱互相独立
# 用户实测："1、2、3 柱起伏是一样的"。根因是 1024 点下前三条比一个 bin(43.1Hz) 还窄、
# 取到同一组 bin；现在窗长按**时长**算（44.1kHz → 4096 点，bin 10.8Hz），
# 每条各占互不重叠的 bin，必须能分开。
print("\n[C11] 低频前 3 柱是否真的互相独立（窗长提到 4096 点后）", flush=True)
_low = []
for f in (45.0, 60.0, 75.0):
    lv_l, _ = analyze(f)
    i = max(range(24), key=lambda k: lv_l[k])
    _low.append((i, lv_l[:3]))
    print(f"    {f:>5.0f}Hz → 最响第 {i + 1} 柱｜前 3 柱 = "
          f"{[round(v, 2) for v in lv_l[:3]]}", flush=True)
ck(len({p[0] for p in _low}) == 3,
   f"C11. 45/60/75Hz 的峰值柱各不相同（{[p[0] + 1 for p in _low]}）")
ck(len({tuple(round(v, 3) for v in p[1]) for p in _low}) == 3,
   "C12. **三种低频的前 3 柱读数互不相同**（不再同步起伏）")
_r = SP.SpectrumAnalyzer(bands=24)
_n44 = _r._n_fft_for(44100)          # 窗长按采样率算（§2026-09-20：按时长定义）
_w, _ranges = _r._plan(44100, _n44)
_first = [_ranges[b][:2] for b in range(3)]
print(f"    44.1kHz 实际窗长 = {_n44} 点（{_n44 / 44100 * 1000:.0f}ms）"
      f"｜前 3 柱的 bin 区间 = {_first}", flush=True)
ck(all(_first[b][1] < _first[b + 1][0] for b in range(2)),
   f"C13. 前 3 柱的 bin 区间互不重叠（{_first}）—— 这是「不再同步」的结构性保证")
# 各采样率下窗的**时长**要一致（这正是"MP3 迟钝 / FLAC 流畅"的根因）
_spans = {r: _r._n_fft_for(r) / r * 1000.0 for r in (44100, 48000, 88200, 96000, 192000)}
print(f"    各采样率窗长（ms）：{ {k: round(v, 1) for k, v in _spans.items()} }", flush=True)
ck(max(_spans.values()) - min(_spans.values()) < 12.0,
   f"C14. 各采样率下窗的音频时长基本一致（{min(_spans.values()):.0f}~"
   f"{max(_spans.values()):.0f} ms）—— 换格式不再换手感")
# 低频柱在**每个**采样率下都要能分开（含 96kHz 这类高采样率）
_ok_all = []
for r in (44100, 48000, 96000):
    _n = _r._n_fft_for(r)
    _w2, _rg = _r._plan(r, _n)
    _f3 = [_rg[b][:2] for b in range(3)]
    _ok_all.append((r, _n, all(_f3[b][1] < _f3[b + 1][0] for b in range(2))))
print(f"    前 3 柱在各采样率下是否独立：{_ok_all}", flush=True)
ck(all(o[2] for o in _ok_all),
   "C15. 前 3 柱在 44.1k/48k/96k 下都各有独立 bin（换格式不再合并成同步柱）")

# ---------------------------------------------------------------- D 静音/满幅/单调
print("\n[D] 静音 / 满幅 / 单调性", flush=True)
an_s = SP.SpectrumAnalyzer(bands=24)
sil = make_buffer([0.0] * (FRAMES * 2))
for _ in range(3):
    lv_s = an_s.process(sil)
ck(max(lv_s) < 0.02, f"D1. 静音 → 全部接近 0（最大 {max(lv_s):.4f}）")

lv_full, _ = analyze(1000.0, amp=1.0)
# 单调性在同一档量程里比较就行。现在纵轴是**真 dBFS**（[-60, 0] dB，0dB = 满幅正弦），
# 不再有"-12dB 就顶格"的余量压缩，所以从小幅到大幅都能分出高低。
a1, _ = analyze(1000.0, amp=0.15)
a2, _ = analyze(1000.0, amp=0.10)
a3, _ = analyze(1000.0, amp=0.05)
a4, _ = analyze(1000.0, amp=0.01)
i = max(range(24), key=lambda k: lv_full[k])
print(f"    1kHz 幅值 0.15/0.10/0.05/0.01（-16.5/-20/-26/-40dB）→ 该带能量 "
      f"{a1[i]:.3f} / {a2[i]:.3f} / {a3[i]:.3f} / {a4[i]:.3f}", flush=True)
ck(a1[i] > a2[i] > a3[i] > a4[i],
   "D2. 能量随幅度单调上升（不是随便画的）")
ck(lv_full[i] > 0.95, f"D2b. 满幅单频顶到显示上限（{lv_full[i]:.3f}，0dBFS 即满格）")
ck(a4[i] < 0.4, f"D3. 很弱的音（-40dBFS 单频）柱子明显偏低（{a4[i]:.3f}）")
ck(a1[i] > 0.65, f"D3b. 较响的音（-16.5dBFS）柱子到七成上下（{a1[i]:.3f}）")

# 频带数可配
an8 = SP.SpectrumAnalyzer(bands=8)
lv8 = an8.process(make_buffer(sine(FRAMES, 1000.0, 44100)))
ck(lv8 is not None and len(lv8) == 8, f"D4. 频带数可配（band=8 → 长度 {len(lv8) if lv8 else 0}）")

# 手写边界（AVPlayer 用这条：低频合并成宽带，条数跟着 EDGES 走）
class _FewBands(SP.SpectrumAnalyzer):
    EDGES = (40.0, 85.0, 140.0, 179.0, 16000.0)


an_edges = _FewBands()
ck(an_edges.bands == 4,
   f"D5. 给了 EDGES 后条数 = len(EDGES) - 1（{an_edges.bands}）")
lv_e = an_edges.process(make_buffer(sine(FRAMES, 60.0, 44100)))
ck(lv_e is not None and len(lv_e) == 4,
   f"D6. 手写边界下也能出数据（长度 {len(lv_e) if lv_e else 0}）")

# ---------------------------------------------------------------- E 兜底路径
print("\n[E] 无 numpy 兜底路径", flush=True)
_old = SP._HAS_NUMPY
try:
    SP._HAS_NUMPY = False
    an_fb = SP.SpectrumAnalyzer(bands=24)
    ck(an_fb.using_numpy is False, "E1. 已切到纯 Python 路径（构造时读取到开关）")
    ck(an_fb.fft_size == SP.SpectrumAnalyzer._FALLBACK_N,
       f"E2. 自动降规格用 {SP.SpectrumAnalyzer._FALLBACK_N} 点窗"
       f"（实际 {an_fb.fft_size}）—— 否则会吃掉半个核")
    # 限流：**流式路径**（`process_mono(..., throttle=True)`，`ListMeter` 走这条）
    # 连续调用只有第一次真正算。§2026-09-22 起"被限流"的返回**不再是 None**，
    # 而是**当前频带值** —— 上层显示不能因为省一次 FFT 就中断；
    # 而且值没变时 `SpectrumWidget.set_bands()` 会跳过重绘，顺带省一次绘制。
    buf1 = make_buffer(sine(FRAMES, 1000.0, 44100))
    _mono = SP._read_mono(buf1)
    r1 = an_fb.process_mono(_mono, 44100)
    r2 = an_fb.process_mono(_mono, 44100)
    ck(r1 is not None, "E3. 第一次能算出结果")
    ck(r2 is not None, "E4. 紧接着的第二次被限流，但仍返回当前值（不中断显示）")
    ck(an_fb._pending_samples > 0,
       "E4b. 确实**没有重算**（被限流的采样只累加、未清零）")
    ck(list(r2) == list(an_fb._levels), "E4c. 返回的就是当前频带值")
    # `process()` 兼容入口 = "现在就算一次"，不受限流影响
    r3 = an_fb.process(make_buffer(sine(FRAMES, 1000.0, 44100)))
    ck(r3 is not None and an_fb._pending_samples == 0,
       "E4d. process() 兼容入口不被限流（每次都真算）")
    # 等过限流窗口，验证兜底路径的频率落带也正确
    import time as _t  # noqa: E402
    res = None
    for _ in range(8):
        _t.sleep(SP.SpectrumAnalyzer._FALLBACK_MIN_DT)
        res = an_fb.process(buf1)
    got = max(range(len(res)), key=lambda k: res[k])
    want = band_of(1000.0)
    print(f"    兜底路径：1kHz → 第 {got} 带（期望 {want}）", flush=True)
    ck(abs(got - want) <= 2, f"E5. 兜底路径频率落带也正确（{got} vs {want}）")
finally:
    SP._HAS_NUMPY = _old

# ---------------------------------------------------------------- F 控件
print("\n[F] 频谱柱控件", flush=True)
import main as MP  # noqa: E402

player = MP.MusicPlayerApp(app)
player.show()
app.processEvents()
w = player.player_win.info._spectrum

# 信息区有个 50ms 定时器在拿 meter.bands 喂这个控件；直接调 set_bands 会被它
# 立刻用"无数据"覆盖掉，导致断言读到被冲掉的值。测控件本身时先把它停掉。
player.player_win.info._timer.stop()

w.set_bands([0.5] * 24)
app.processEvents()
ck(len(w.bands()) == 24, f"F1. 柱数与频带数一致（{len(w.bands())}）")
ck(all(abs(v - 0.5) < 0.01 for v in w.bands()),
   f"F2. 按给定值绘制（{w.bands()[0]:.3f}）")

draws = []
_real_update = w.update


def _spy(*a, **k):
    draws.append(1)
    return _real_update(*a, **k)


w.update = _spy
try:
    w.set_bands([0.5] * 24)          # 同样的值 → 不该重绘
    ck(len(draws) == 0, f"F3. 数值没变不重绘（{len(draws)}）")
    w.set_bands([0.9] * 24)          # 变了 → 重绘
    ck(len(draws) >= 1, f"F4. 数值变了才重绘（{len(draws)}）")
    n0 = len(draws)
    w.set_bands([1.0] * 24)
    ck(len(draws) > n0, "F5. 继续变化继续重绘")
finally:
    w.update = _real_update

# 无数据 → 缓落归零（不是瞬间消失，但最终必须归零）
w.set_bands([0.8] * 24)
for _ in range(40):
    w.set_bands([])
before = max(w.bands())
ck(before < 0.02, f"F6. 无数据时缓落归零（最大 {before:.4f}）")

# 柱数跟随数据长度
w.set_bands([0.3] * 8)
ck(len(w.bands()) == 8, f"F7. 柱数跟随频带数（{len(w.bands())}）")

player.quit()
app.processEvents()

print()
print("=" * 74)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
