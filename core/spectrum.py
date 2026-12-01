# -*- coding: utf-8 -*-
r"""真频谱分析：把 PCM 缓冲变成一组频带能量。

与原来的"伪频谱"的区别
----------------------
旧实现（`SpectrumWidget` 里那套）只拿一个**标量**电平当包络，再乘上几条正弦波
假装柱子在动 —— 柱子高低与"实际有没有这个频率的声音"完全无关。

这里做真正的事：**对解码后的 PCM 做 FFT**，把频谱按**对数等分**成 N 个频带
（音乐是按倍频程分布的，线性等分会让低频挤成一根、高频一片空白），
每个频带取带内峰值 → 转 dB → 归一到 0~1 → 加"快起慢落"包络。

为什么 numpy 是可选依赖
----------------------
实机基准（本机 Python 3.13，1024 点）：

    numpy  rfft      0.018 ms/次   → 20Hz 刷新占单核 0.04%
    纯 Python FFT    2.81  ms/次   → 20Hz 刷新占单核 56%

纯 Python 直接做 1024 点会吃掉半个核，不能接受。所以：
  · **有 numpy 就走快路**（实测它已安装，性能差 150 倍）；
  · **没有 numpy 也能用** —— 退化成纯 Python radix-2 FFT，但**自动降规格**
    （256 点窗 + 限制刷新率），把开销压到 ~5% 单核以内。
这样既不破坏本项目"只装 PySide6 就能跑"的前提，又能在正常环境里拿到高质量频谱。

窗长与分辨率（§2026-09-20 修正）
--------------------------------
用户实测："1、2、3 柱起伏是一样的"。原因不是聚合方式，而是**分辨率不够**：

    44.1kHz / 1024 点 → 每个 bin 43.1Hz
    柱 1 = 40.0~51.3Hz  →  落在 bin1
    柱 2 = 51.3~65.9Hz  →  也落在 bin1      ← 三条取到的是**同一组 bin**
    柱 3 = 65.9~84.6Hz  →  还是 bin1

以 40Hz 为起点、24 条对数等分时，前三条比一个 bin 还窄，全都只能取到 bin1，
所以画出来完全同步。这是分辨率问题，**不是**"只取中心 bin"的聚合 bug，
也不是换个聚合方式（RMS/平均）能修的 —— 三条的 bin 集合完全相同，
换成 RMS 得到的是同一个数。唯一的解法是把 bin 变窄。

有 numpy 时窗长按**目标时长**定（`TARGET_WINDOW_SEC = 0.1s`，44.1kHz → 4096 点、
96kHz → 8192 点），这样 bin 宽与时间响应都跟采样率无关。纯 Python 兜底仍是 256 点
—— 大窗的纯 Python FFT 要几百毫秒，不能接受。

**跨缓冲累积**：0.1s 的窗在 44.1kHz 下是 4410 个采样，而解码器一次只给几十毫秒的缓冲。
只从单个缓冲里取尾部，实际窗长就是那个小缓冲，分辨率一点没提高（列看着细了，
其实全是补零插出来的假细节）。所以这里把连续缓冲拼进一个环形缓冲，
凑满一整窗再算，拿到的才是真分辨率。

包络快慢也按**时间**走（`ATTACK_TAU` / `RELEASE_TAU`，见 `_smooth`）：按"每次调用"
固定系数会让手感取决于缓冲大小，于是同一份设定在 MP3（26ms/次）和 FLAC（10.7ms/次）上
快慢差一倍多。

增益补偿（§2026-09-20 按用户决定去掉）
--------------------------------------
原先按 +3dB/倍频程做倾斜，把粉噪声"拉平"。用户决定**跟主流播放器一致**：
Winamp / VLC / foobar2000 都显示**原始 FFT 幅度**，不做频率相关增益，
纵轴统一按 dBFS 看。所以 `TILT_DB_PER_OCT` 置 0（保留这个旋钮，置回去即可复原）。
"""
import math
import time

try:
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None

_HAS_NUMPY = _np is not None


# ====================================================== 纯 Python FFT（兜底用）
class _PyFFT:
    """固定点数的迭代 radix-2 FFT：位反转表 + 逐级旋转因子**预计算一次**。

    只为"没有 numpy"的环境准备；调用方会配合较小的点数与较低的刷新率使用。
    """

    def __init__(self, n):
        if n < 2 or (n & (n - 1)) != 0:
            raise ValueError("n 必须是 2 的幂")
        self.n = n
        levels = n.bit_length() - 1
        rev = [0] * n
        for i in range(n):
            r, x = 0, i
            for _ in range(levels):
                r = (r << 1) | (x & 1)
                x >>= 1
            rev[i] = r
        self._rev = rev
        tw = []
        length = 2
        while length <= n:
            ang = -2.0 * math.pi / length
            tw.append([complex(math.cos(ang * k), math.sin(ang * k))
                       for k in range(length >> 1)])
            length <<= 1
        self._tw = tw

    def magnitudes(self, buf):
        """实输入 → 幅度谱（长度 n//2+1）"""
        n = self.n
        rev, tw = self._rev, self._tw
        a = [complex(v, 0.0) for v in buf]
        for i in range(n):
            j = rev[i]
            if i < j:
                a[i], a[j] = a[j], a[i]
        length, li = 2, 0
        while length <= n:
            half = length >> 1
            w = tw[li]
            for i in range(0, n, length):
                for k in range(half):
                    t = w[k] * a[i + k + half]
                    a[i + k + half] = a[i + k] - t
                    a[i + k] = a[i + k] + t
            length <<= 1
            li += 1
        return [abs(a[i]) for i in range((n >> 1) + 1)]


# ====================================================== 采样读取
def _read_mono(buffer, want=None):
    """从 QAudioBuffer 取**单声道** float 采样（默认全部；给 want 就取最新 want 个）。

    返回 list[float]（-1~1）或 []。
    交错缓冲用 `array` 的步长切片取第 0 声道 —— 切片在 C 层完成，比 Python 循环快得多。
    """
    try:
        from array import array
        from PySide6.QtMultimedia import QAudioFormat

        fmt = buffer.format()
        chans = max(1, int(fmt.channelCount()))
        sf = fmt.sampleFormat()
        raw = bytes(buffer.constData())
        SF = QAudioFormat.SampleFormat

        if sf == SF.Float:
            arr = array("f")
            arr.frombytes(raw[:len(raw) - (len(raw) % 4)])
            mono = arr[0::chans]
            scale = 1.0
        elif sf == SF.Int16:
            arr = array("h")
            arr.frombytes(raw[:len(raw) - (len(raw) % 2)])
            mono = arr[0::chans]
            scale = 1.0 / 32768.0
        elif sf == SF.Int32:
            arr = array("i")
            arr.frombytes(raw[:len(raw) - (len(raw) % 4)])
            mono = arr[0::chans]
            scale = 1.0 / 2147483648.0
        elif sf == SF.UInt8:
            arr = array("B")
            arr.frombytes(raw)
            mono = arr[0::chans]
            scale = 1.0 / 128.0
            if want is not None:
                mono = mono[-want:]
            return [((v - 128) * scale) for v in mono]
        else:
            return []
        n = len(mono)
        if n == 0:
            return []
        if want is not None and n > want:
            mono = mono[-want:]
        return [v * scale for v in mono]
    except Exception:  # noqa: BLE001
        return []


# ====================================================== 分析器
class SpectrumAnalyzer:
    """PCM 缓冲 → N 个对数等分频带的能量（0~1）。

    用法：
        an = SpectrumAnalyzer()
        levels = an.process(audio_buffer)   # 拿不到有效数据时返回 None
    """

    F_LO = 40.0          # 最低频带下沿（Hz）—— 40Hz 以下多为房间噪声/直流漂移
    F_HI = 16000.0       # 最高频带上沿（Hz）—— 覆盖到镲片/齿音
    # 显示动态范围 [DB_FLOOR, DB_TOP]（dB，0dB = 单频满幅正弦 = dBFS 的 0）。
    #
    # §2026-09-20：**去掉倾斜补偿后重新实测定的**。0dB 就是满幅，纵轴按 dBFS 看，
    # 与主流播放器一致。历史值 [-66,0] → [-45,-12] 是"带 +3dB/倍频程倾斜"时代的
    # 经验值（倾斜把高频抬、低频压，分布被搬过一遍），倾斜一去掉就不适用了。
    DB_FLOOR = -60.0
    DB_TOP = 0.0
    TILT_DB_PER_OCT = 0.0   # 显示用频谱倾斜：**已按用户决定置 0 = 显示原始 FFT 幅度**
    #   历史上取 +3dB/倍频程，把音乐能量的粉噪声斜率"拉平"，让高频柱不至于一直贴地。
    #   但 Winamp / VLC / foobar2000 这类主流播放器显示的都是**未经频率相关增益**的
    #   原始幅度，纵轴就是 dBFS 本身。用户决定跟主流一致，所以置 0。
    #   这不是删功能，是把旋钮归零 —— 想要原来的观感置回 3.0 即可。

    ATTACK = 0.72        # 起（向上）快（**兜底**用：`ATTACK_TAU` 为 0 时才按"每次调用"固定系数）
    RELEASE = 0.13       # 落（向下）慢，看起来更像硬件表（同上）

    # ---- 时间常数（秒）：包络按**真实时间**走，而不是按"第几次调用" ----
    #
    # §2026-09-20：用户实测"MP3 有些迟钝，FLAC 就很流畅"。查下来是两处"按样本/按次数"
    # 的设定在作怪，而不同格式的采样率与缓冲大小都不一样：
    #   · 窗长按**点数**固定 → 44.1kHz 下 8192 点 = 186ms，96kHz 下只有 85ms，
    #     高采样率反而更跟手（同一个窗"看"的时间更短）；实测爬升到 0.9 差 93ms。
    #   · 包络按**每次调用**固定系数 → 44.1kHz/1152 帧的 MP3 每 26ms 调一次，
    #     96kHz/1024 帧的 FLAC 每 10.7ms 调一次，同样"22 次调用"落到 0.1，
    #     一个是 575ms、一个是 235ms。
    #
    # 所以两者都改成按**时间**定义：窗长 = 目标时长 × 采样率（频域分辨率与时间响应
    # 都跟采样率无关了），包络系数 = 1 - exp(-dt/tau)，dt 取这次缓冲的音频时长。
    # 数值按"MP3 与 FLAC 都快且一致"实测扫出来的（见下），不是拍脑袋：
    #   MP3（44.1kHz/1152帧）爬升到 0.9 用 87.0ms、停声落到 0.1 用 261.0ms;
    #   FLAC（96kHz/1024帧）分别是 85.3ms / 234.7ms —— 两者基本一致，
    #   而改之前 MP3 是 156.7ms / 574.7ms、FLAC 是 64.0ms / 234.7ms（差一倍多）。
    ATTACK_TAU = 0.012
    RELEASE_TAU = 0.090

    _FALLBACK_N = 256        # 无 numpy 时的窗长
    _FALLBACK_MIN_DT = 1 / 12.0   # 无 numpy 时的最短分析间隔（≈12Hz）

    # 目标窗长（秒）。0 = 用固定的 `fft_size`。
    # 0.09s 的含义：44.1kHz → 4096 点（93ms，bin 10.8Hz）、48kHz → 4096 点（85ms）、
    # 96kHz → 8192 点（85ms）、192kHz → 16384 点（85ms）—— 各采样率下窗的**时长**一致
    # （这才是"换格式不换手感"的关键）。
    #
    # 这个值是**实测扫出来的可行点**，两侧都有硬约束（`sweep2.py`）：
    #   · 再短就退化：0.05s（2048 点）时 75Hz 会跑到第 2 柱上、且 48k/96k 下前 3 柱并 bin
    #     —— 也就是上一轮刚修好的"几根柱子同步"会复发。
    #   · 再长就迟钝：0.15s（8192 点）爬升要 118~131ms。
    #   · 0.09s 是同时满足"前 3 柱在 44.1k/48k/96k 下都各有独立 bin"的最短窗。
    # 代价说明：比"旧 FLAC"（96kHz/8192 恰好 85ms 窗，但 MP3 是 186ms）稍慢一点点
    # （爬升 75ms vs 64ms），换来的是两格式手感一致、且低频柱真正分开。
    TARGET_WINDOW_SEC = 0.09
    _MIN_N = 2048
    _MAX_N = 16384

    # 频带边界（Hz）。`None` = 从 F_LO 到 F_HI **对数等分** `bands` 份（默认）。
    # 想手写边界（例如低频那几条必须宽到至少盖住一个 FFT bin）就给一个
    # 递增序列，条数 = len(EDGES) - 1。
    EDGES = None

    def __init__(self, bands=24):
        self.bands = max(4, int(bands))
        if self.EDGES:
            self._edges = [float(v) for v in self.EDGES]
            self.bands = len(self._edges) - 1
        else:
            ratio = self.F_HI / self.F_LO
            self._edges = [self.F_LO * (ratio ** (i / self.bands))
                           for i in range(self.bands + 1)]
        self._levels = [0.0] * self.bands
        self._cache = {}                 # (rate, n_fft, chans) -> (window, ranges)
        self._pyfft = None
        self._pyfft_n = 0
        self._last_ts = 0.0
        self._ring = []                  # 跨缓冲累积的采样（见 `_push`）
        self._ring_rate = 0
        self.using_numpy = _HAS_NUMPY
        self.fft_size = 8192 if _HAS_NUMPY else self._FALLBACK_N
        # §2026-09-22：FFT 节流（见 `process_mono`）。显示端只有 20Hz，而压缩格式的
        # 解码缓冲有 ~38 个/秒 —— 多出来的分析纯属白烧。无 numpy 时纯 Python FFT
        # 太贵，沿用原来的更慢档（`_FALLBACK_MIN_DT`，≈12Hz）。
        self._min_analyze_dt = (self._FALLBACK_MIN_DT if not _HAS_NUMPY else (1.0 / 25.0))
        self._last_fft_ts = 0.0
        self._pending_samples = 0

    # ---------------------------------------------------------------- 内部
    def _n_fft_for(self, rate):
        """按**时长**定窗长（而不是固定的点数）。

        为什么不能固定点数：8192 点在 44.1kHz 下是 186ms 的音频、在 96kHz 下只有 85ms。
        同一个"点数"在不同采样率下代表的时间长度不同，于是**同一份设定在不同格式上
        表现不一样**（用户实测：MP3 迟钝、FLAC 流畅）。改成"目标时长 × 采样率"之后：

          · 时间响应一致（窗长都是 ~90ms）；
          · 频域分辨率也一致（bin 宽 = 1/时长 ≈ 10.8Hz，与采样率无关）；
          · 低频前 3 条在 4096 点（44.1kHz）下仍各占互不重叠的 bin。

        取 2 的幂（radix-2 / rfft 友好），取**最接近**目标时长的那个，并夹在 [_MIN_N, _MAX_N]。
        取最接近而不是"不小于"：目标 0.1s 在 44.1kHz 下是 4410 点，
        向上取整会跳到 8192（186ms，比目标长一倍），向下最接近才是 4096（93ms）。
        """
        if not _HAS_NUMPY or not self.TARGET_WINDOW_SEC:
            return self.fft_size
        want = max(1.0, rate * self.TARGET_WINDOW_SEC)
        lo = 1
        while lo * 2 <= want:
            lo *= 2
        hi = lo * 2
        # 几何中点作分界（在 log 尺度上等距）
        n = lo if want < math.sqrt(lo * hi) else hi
        return int(max(self._MIN_N, min(n, self._MAX_N)))

    def _push(self, buffer, rate, n_fft):
        """把这次缓冲的采样并进累积窗（自己解缓冲）。"""
        return self._push_mono(_read_mono(buffer), rate, n_fft)

    def _push_mono(self, samples, rate, n_fft):
        """把**已解好的**单声道采样并进累积窗，返回长度恰为 n_fft 的一段（不够则前置补零）。

        为什么必须跨缓冲累积：窗长 8192 点在 44.1kHz 下是 186ms 音频，而解码器一次
        只给几十毫秒。只从单个缓冲取尾部，实际参与 FFT 的就只有那个小缓冲 ——
        bin 看着变细了，其实细出来的是补零插值出来的假细节，前三条柱依然同步。
        拼起来凑满一整窗，拿到的才是**真分辨率**。

        返回 None 表示这次没有可用数据（交给调用方 `return None` 保留上次结果）；
        否则返回 `(长度恰为 n_fft 的一段, 这次新进来的采样数)`——后者用来算包络的 dt。
        """
        if not samples:
            return None
        if self._ring_rate != rate:
            # 采样率变了（换歌/换设备）：旧数据的时间基准不同，直接丢掉重来
            self._ring = []
            self._ring_rate = rate
        new_n = len(samples)
        self._ring.extend(samples)
        if len(self._ring) > 2 * n_fft:
            # 只留最近两窗：够本次使用，也够下次继续往后滑（不必每帧都做一次拷贝）
            del self._ring[:len(self._ring) - n_fft]
        if len(self._ring) < 64:
            # 攒得还太少，等下次。**注意判断的是"累积窗"而不是"本次缓冲"**：
            # 小缓冲单独看永远不够 64，若在这里就丢，那串小缓冲会全部被丢掉、
            # 频谱直接冻住（AVPlayer 侧实测最小缓冲只有 47 帧，正好命中这个坑）。
            return None
        if len(self._ring) >= n_fft:
            return self._ring[-n_fft:], new_n
        # 启动后第一窗还没凑满：前面补零，把最新音频留在末尾
        return [0.0] * (n_fft - len(self._ring)) + self._ring, new_n

    def _plan(self, rate, n_fft):
        """缓存：汉宁窗 + 每个频带覆盖的 FFT bin 区间"""
        key = (int(rate), int(n_fft))
        got = self._cache.get(key)
        if got is not None:
            return got
        # 汉宁窗：抑制截断带来的频谱泄漏（不加窗时纯音会在邻带"漏"出一片）
        win = [0.5 - 0.5 * math.cos(2.0 * math.pi * i / (n_fft - 1))
               for i in range(n_fft)]
        bin_hz = float(rate) / float(n_fft)
        ranges = []
        for b in range(self.bands):
            lo, hi = self._edges[b], self._edges[b + 1]
            # 归属规则：**bin 的中心频率落在频带内**的 bin 才算这个频带（DFT 的标准归属）。
            #   rfft 的第 k 个 bin 代表的频率 = k * bin_hz（k=fs/N 的整数倍，**不是** (k+0.5)）
            #   ⇒ 该 bin 覆盖的频率范围是 [(k−0.5)·bin_hz, (k+0.5)·bin_hz]
            # 不能用 floor(lo/bin_hz) ~ floor(hi/bin_hz)：那样相邻频带的 bin 集合会
            # **互相包含**（窄带整个落在宽带里），而聚合取的是带内峰值 ——
            # 大集合那一条必然 ≥ 小集合那一条，画出来就是"中间那根永远最高"。
            # 按中心归属则各带互不包含，低频那几条才真正独立。
            k_lo = max(1, int(math.ceil(lo / bin_hz)))
            k_hi = max(k_lo, int(math.ceil(hi / bin_hz)) - 1)
            k_hi = min(k_hi, (n_fft >> 1))
            f_center = math.sqrt(lo * hi)
            tilt = self.TILT_DB_PER_OCT * math.log2(max(f_center, 1.0) / 1000.0)
            ranges.append((k_lo, k_hi, tilt))
        got = (win, ranges)
        self._cache[key] = got
        return got

    @staticmethod
    def _db_to_unit(db):
        """dB → 0~1（[DB_FLOOR, DB_TOP] 线性映射，两端夹紧）"""
        span = SpectrumAnalyzer.DB_TOP - SpectrumAnalyzer.DB_FLOOR
        if span <= 0:
            return 0.0
        v = (db - SpectrumAnalyzer.DB_FLOOR) / span
        return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)

    def _smooth(self, target, dt=0.0):
        """快起慢落的包络。

        §2026-09-20：系数按**这次缓冲的音频时长**算，而不是固定"每次调用"一个数。
        固定系数的坏处是"包络快慢取决于每秒被调用几次"，而那个次数由缓冲大小决定：
        44.1kHz/1152 帧的 MP3 每 26ms 调一次、96kHz/1024 帧的 FLAC 每 10.7ms 调一次，
        同样 22 次调用，一个走了 575ms、一个只走 235ms —— 用户看到的"MP3 迟钝、
        FLAC 流畅"正是这个。

        改成 `k = 1 - exp(-dt/tau)`：不管每秒调 40 次还是 100 次，衰减到的位置只跟
        **真实经过的时间**有关，两种格式手感一致。dt 拿不到（或时间常数为 0）时
        退回原来的固定系数，行为与旧版一致。
        """
        ka = self._coef(self.ATTACK, self.ATTACK_TAU, dt)
        kr = self._coef(self.RELEASE, self.RELEASE_TAU, dt)
        for i, t in enumerate(target):
            cur = self._levels[i]
            k = ka if t > cur else kr
            self._levels[i] = cur + (t - cur) * k
        return list(self._levels)

    @staticmethod
    def _coef(fixed, tau, dt):
        """固定系数 / 时间常数二选一（tau > 0 且给了 dt 就用时间常数）"""
        if tau and tau > 0.0 and dt and dt > 0.0:
            v = 1.0 - math.exp(-dt / tau)
            return v if 0.0 < v < 1.0 else 1.0
        return fixed

    # ---------------------------------------------------------------- 对外
    def process(self, buffer):
        """分析一个缓冲（自己解格式），返回 N 个 0~1 的频带值；不可分析时返回 None。

        兼容入口；新代码（`ListMeter`）请用 `process_mono()` —— 它接收**已解好的**
        单声道数据，避免同一个缓冲被上层再解一遍（§2026-09-22 性能修复）。
        """
        try:
            fmt = buffer.format()
            rate = int(fmt.sampleRate())
            if rate <= 0:
                return None
        except Exception:  # noqa: BLE001
            return None
        return self.process_mono(_read_mono(buffer), rate, throttle=False)

    def process_mono(self, mono, rate, throttle=True):
        """用**已解好的**单声道 float 做一帧分析。返回 N 个 0~1 频带值或 None。

        §2026-09-22（用户："打包后运行占用高、卡顿"）两处优化：

        ① **不再重复解缓冲**：采样由调用方（`ListMeter.read_buffer_mono`）一次解好传进来。
        ② **按显示率节流**（`throttle=True`，流式路径默认开）：显示端是 20Hz
           （`InfoPanel` 50ms 定时器），而压缩格式（mp3/m4a）的解码缓冲是 **38 个/秒**
           —— 原来每个缓冲都做一次 8192 点 FFT，多出来那十几次/秒纯属白烧。
           节流时仍**每个缓冲都喂进滑窗**（窗连续、不断档），只是不重算 FFT，
           并**返回当前频带值**（而不是 None）——这样上层拿到的值没变，
           `SpectrumWidget.set_bands()` 会因"数值未变"而跳过重绘，顺带省掉一次重绘。
          传 `throttle=False` = "现在就算一次"（`process()` 兼容入口与测试走这条）。
        """
        if not mono or rate <= 0:
            return None
        n_fft = self._n_fft_for(rate)
        pushed = self._push_mono(mono, rate, n_fft)
        if pushed is None:
            return None
        seg, new_samples = pushed
        # 节流用的累计：距上次 FFT 之间的**所有**采样都算进 dt，包络推进才不失真
        self._pending_samples += new_samples
        if throttle:
            now = time.monotonic()
            if (now - self._last_fft_ts) < self._min_analyze_dt:
                return list(self._levels)          # 当前值（不是 None）：上层显示不中断
            self._last_fft_ts = now
        mono = seg
        new_samples = self._pending_samples
        self._pending_samples = 0
        # 这次缓冲覆盖的音频时长（包络按它推进，见 `_smooth`）
        dt = new_samples / float(rate)

        win, ranges = self._plan(rate, n_fft)
        try:
            if _HAS_NUMPY:
                import numpy as _n
                seg = _n.asarray(mono, dtype=_n.float32)
                mags = _n.abs(_n.fft.rfft(seg * _n.asarray(win, dtype=_n.float32)))
                # 汉宁窗单边峰值 ≈ A*n/4 → 除以它让满幅正弦映射到 0dB
                mags = mags / (n_fft * 0.25)
                mags_l = mags.tolist()
            else:
                if self._pyfft is None or self._pyfft_n != n_fft:
                    self._pyfft = _PyFFT(n_fft)
                    self._pyfft_n = n_fft
                mags_l = self._pyfft.magnitudes([m * w for m, w in zip(mono, win)])
                mags_l = [m / (n_fft * 0.25) for m in mags_l]
        except Exception:  # noqa: BLE001
            return None

        target = []
        for k_lo, k_hi, tilt in ranges:
            if k_hi <= k_lo:
                peak = mags_l[k_lo] if k_lo < len(mags_l) else 0.0
            else:
                peak = 0.0
                for k in range(k_lo, min(k_hi, len(mags_l) - 1) + 1):
                    v = mags_l[k]
                    if v > peak:
                        peak = v
            db = 20.0 * math.log10(peak + 1e-9) + tilt
            target.append(self._db_to_unit(db))
        return self._smooth(target, dt)

    def reset(self):
        """清零（停止/暂停时用，避免柱子残留）

        累积窗要一起丢掉：留着的话下次起播第一帧就会拿"上一首 + 新一首"拼起来的一窗
        去算（听感上是切歌瞬间闪一下旧的频谱）。
        """
        self._levels = [0.0] * self.bands
        self._ring = []
        self._ring_rate = 0

    @property
    def levels(self):
        return list(self._levels)
