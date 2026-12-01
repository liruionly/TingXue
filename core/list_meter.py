# -*- coding: utf-8 -*-
"""
分区列表级电平数据源（§8.23 + §8.35 拆分）：从【本分区正在播放的音频】提取实时电平与频谱。
- 通过 QMediaPlayer 的 QAudioBufferOutput（Qt6：需 setAudioBufferOutput 主动绑定）的
  audioBufferReceived 信号取得解码后、输出前的音频缓冲
- 从缓冲抽样计算峰值电平(0.0~1.0)，按来源分两组：
    * peak_video —— 视频伴音（§8.24 同源解码监听器 _video_monitor）→ 供电平表
    * peak_audio —— 音频列表播放器 _audio_player → 供频谱
  peak = max(video, audio) 保留兼容旧调用
- §2026-09-20 真频谱：音频流的同一个缓冲还会送进 `core.spectrum.SpectrumAnalyzer`
  做 FFT，产出 `bands`（各频带能量）。**频谱柱现在画的是这个真数据**，
  不再是"一个标量包络 × 正弦波"的伪动画。
- A 分区数据来自 A 列表的播放，B 分区数据来自 B 列表的播放（互不混淆）
无播放 / 探测失败时安全返回 0。
"""
import array
import time

from PySide6.QtCore import QObject, QTimer

# 双路导入：包内（core.xxx）与直跑（core/ 在 sys.path）都要能用
try:
    from spectrum import SpectrumAnalyzer
except ImportError:  # pragma: no cover
    from core.spectrum import SpectrumAnalyzer


BAND_COUNT = 24          # 频带数（与信息区频谱柱数量一致）
_PEAK_STEPS = 1024       # 峰值抽样的最大比较次数（不额外整趟遍历）


def read_buffer_mono(buffer):
    """QAudioBuffer → `(mono, rate, peak)`，**一个缓冲只解一遍**。

    §2026-09-22（用户："打包后运行占用高、卡顿、声音卡顿"）：
    原来一个缓冲被解了**三遍** —— `_buffer_peak()` 一遍、`analyzer.process()` 一遍
    （FFT 要用完整采样）、可视化那边又一遍。而**压缩格式
    （mp3/m4a）的缓冲是 PCM 的 3~4 倍密**（实测在线/本地 mp3 都是 **38 个/秒**，
    而 WAV 只有 11 个/秒），于是这三遍的代价被放大了 3.5 倍 —— 实测 `_on_buffer`
    累计 0.56~0.62s/14s（约 4% 单核）几乎全花在这些重复解码上。

    （§2026-09-23：可视化功能已整块移除，第三位消费者不存在了，所以现在是"一个缓冲
    只解一遍、给电平表与频谱共用"—— 这个合并没有白做，仍是省得最多的那一处。）

    这里合成一趟：`array` 直接从字节切出第 0 声道（C 层完成，比 Python 逐帧快得多），
    再一趟拿到峰值。返回值：
      · `mono`  —— **未抽样**的单声道 float 列表（FFT 需要完整数据）
      · `rate`  —— 采样率（拿不到为 0）
      · `peak`  —— 0~1 峰值（步进抽样，最多 `_PEAK_STEPS` 次比较）
    未知格式/异常 → `([], 0, 0.0)`。
    """
    try:
        from PySide6.QtMultimedia import QAudioFormat
        fmt = buffer.format()
        bps = int(fmt.bytesPerSample())
        chans = int(fmt.channelCount())
        rate = int(fmt.sampleRate())
        sf = fmt.sampleFormat()
        raw = bytes(buffer.constData())
    except Exception:  # noqa: BLE001
        return [], 0, 0.0
    frame = bps * chans
    if frame <= 0 or chans <= 0 or len(raw) < frame:
        return [], rate if rate > 0 else 0, 0.0
    nframes = len(raw) // frame
    SF = QAudioFormat.SampleFormat
    try:
        if sf == SF.Float:
            a = array.array("f")
            a.frombytes(raw[:nframes * frame])
            mono = a[0::chans].tolist()
        elif sf == SF.UInt8:
            # UInt8 的静音值是 128（不是 0），必须直流居中 —— 顺手修掉旧
            # `_buffer_peak` 里 `raw/255.0` 的老 bug（静音也显示半格）
            mono = [(b - 128) / 128.0 for b in raw[0:nframes * frame:frame]]
        elif bps == 2:
            a = array.array("h")
            a.frombytes(raw[:nframes * frame])
            mono = a[0::chans].tolist()
            mono = [v / 32768.0 for v in mono]
        else:
            a = array.array("i")
            a.frombytes(raw[:nframes * frame])
            mono = a[0::chans].tolist()
            mono = [v / 2147483648.0 for v in mono]
    except Exception:  # noqa: BLE001
        return [], rate if rate > 0 else 0, 0.0
    if not mono:
        return [], rate if rate > 0 else 0, 0.0
    # 峰值：步进抽样（min/max 走 C 层），避免为峰值再整趟遍历
    step = max(1, len(mono) // _PEAK_STEPS)
    seg = mono[::step]
    peak = max(max(seg), -min(seg))
    return mono, (rate if rate > 0 else 0), min(1.0, peak)


class ListMeter(QObject):
    """绑定分区音频播放列表的实时电平表。
    支持挂多个 QMediaPlayer 数据源，按 tag 区分来源（video=视频伴音 / audio=音频列表），
    分别维护 peak_video / peak_audio；peak=max 兼容旧调用。
    zone_player: ZonePlayer 实例（需含 QMediaPlayer 子对象 _audio_player / _video_monitor）。"""

    def __init__(self, zone_player, parent=None):
        super().__init__(parent)
        self._zone_player = zone_player  # §2026-09-02 残留兜底：直接引用监听器活动标志
        self._levels = {"video": 0.0, "audio": 0.0}
        self._players = []
        self._buf_outs = []
        self._tags = {}          # QAudioBufferOutput -> "video"/"audio"
        self._last_seen = {"video": time.monotonic(), "audio": time.monotonic()}
        # §2026-09-20 真频谱：频带能量（由音频流的缓冲做 FFT 得到）
        self._analyzer = SpectrumAnalyzer(bands=BAND_COUNT)
        self._bands = [0.0] * self._analyzer.bands
        self._bands_sig = tuple(self._bands)     # 供 UI 判断"变了没"，避免空转重绘
        # 看门狗：暂停/停止后不再有音频缓冲到达，超时清零电平（电平表/频谱不残留）
        self._stale_timer = QTimer(self)
        self._stale_timer.setInterval(50)
        self._stale_timer.timeout.connect(self._check_stale)
        self._stale_timer.start()
        # 默认绑定音频列表播放器 + 视频伴音电平监听器（若存在）
        player = getattr(zone_player, "_audio_player", None)
        if player is not None:
            self.add_player(player, "audio")
        monitor = getattr(zone_player, "_video_monitor", None)
        if monitor is not None:
            self.add_player(monitor, "video")

    def add_player(self, player, tag="audio"):
        """额外挂载一个 QMediaPlayer 数据源（同一播放器只挂一次，避免覆盖 setAudioBufferOutput）。
        tag: "video"（视频伴音）/ "audio"（音频列表播放），决定计入 peak_video 还是 peak_audio。"""
        if player is None or player in self._players:
            return
        self._players.append(player)
        try:
            from PySide6.QtMultimedia import QAudioBufferOutput
            # Qt6 需先 setAudioBufferOutput 绑定，audioBufferReceived 给出解码后输出前的音频缓冲
            buf = QAudioBufferOutput(player)
            player.setAudioBufferOutput(buf)
            t = "audio" if tag == "audio" else "video"
            # §8.35 修复：lambda 显式绑定 tag，不依赖 sender()（部分 Qt/PySide6 下 sender() 可能为 None，
            # 导致 tag 默认 audio，视频伴音电平（peak_video）永远不更新 → 电平表不显示）
            buf.audioBufferReceived.connect(lambda b, t=t: self._on_buffer(b, t))
            self._buf_outs.append(buf)
            self._tags[buf] = t
        except Exception:
            pass

    def _feed(self, mono, rate, lev, tag="audio"):
        """电平包络 +（音频流的）频谱 —— **Qt 与 mpv 两条路共用这一段**。

        §8.166 为什么要抽出来：mpv 后端的 PCM 来自 `pcm-tap-frame` 属性（见
        `core/pcm_tap.py`），不是 `QAudioBufferOutput`。两条路若各写一份更新逻辑，
        迟早会在 `peak_audio` / `bands` 的口径上跑偏（"换个后端频谱手感变了"这种最难查）。
        """
        self._last_seen[tag] = time.monotonic()
        cur = self._levels[tag]
        # 快速上升、缓慢回落，呈现自然包络
        if lev > cur:
            self._levels[tag] = lev
        else:
            self._levels[tag] = cur + (lev - cur) * 0.12
        if self._levels[tag] < 0.0005:
            self._levels[tag] = 0.0
        if tag != "audio" or not mono or rate <= 0:
            return
        # §2026-09-20 真频谱：只对**音频流**做 FFT（频谱本来就代表列表音乐）。
        bands = self._analyzer.process_mono(mono, rate)
        if bands:
            self._bands = bands
            self._bands_sig = tuple(bands)

    def push_pcm(self, mono, rate=0):
        """§8.166：**mpv 抽头**喂进来的 PCM（单声道 float 列表 + 采样率）。

        mpv 后端没有 `QAudioBufferOutput`，PCM 由 `MpvEngine` 从 `pcm-tap-frame`
        取来后回调到这里。走的是与 Qt 那条**同一个** `_feed`，所以两种后端下
        `peak_audio` / `bands` 口径一致。峰值按同一套"步进抽样"算（不整趟遍历）。
        """
        if not mono:
            return
        step = max(1, len(mono) // _PEAK_STEPS)
        seg = mono[::step]
        try:
            lev = min(1.0, max(max(seg), -min(seg)))
        except Exception:  # noqa: BLE001
            return
        self._feed(mono, int(rate or 0), lev, "audio")

    def _on_buffer(self, buffer, tag="audio"):
        # §2026-09-22：**一个缓冲只解一遍**（原来解三遍：峰值 / FFT / 可视化）。
        mono, rate, lev = read_buffer_mono(buffer)
        self._feed(mono, rate, lev, tag)
        # §2026-09-23：原来这里还有一段"顺带把连续 PCM 递给可视化（projectM）"。
        # 可视化功能已整块移除（代码 + `libs/projectm` 都备份到 `backup/可视化/`），
        # 所以这一个"音频流的第三位消费者"连同 `self.pcm_sink` 一起删掉了。
        # 想恢复请看那份说明文档 —— 少了它，可视化窗口**开得起来但画面是静止的**。

    def _check_stale(self):
        """暂停/停止后缓冲停止到达：超时未收到新缓冲 → 对应源电平清零（防止电平表/频谱残留）"""
        now = time.monotonic()
        for tag in ("video", "audio"):
            if now - self._last_seen[tag] > 0.25:
                self._levels[tag] = 0.0
                if tag == "audio" and any(self._bands):
                    # 频谱柱也一起落下去（真数据源断了不能留着旧柱子假装还在响）
                    self._analyzer.reset()
                    self._bands = [0.0] * self._analyzer.bands
                    self._bands_sig = tuple(self._bands)
        # §2026-09-02 音频残留兜底：即使后端 stop()/setSource() 异步未彻底停、缓冲仍在投递
        # （_last_seen 被持续刷新，上面超时分支清不掉），只要分区显式标记视频监听器不活动
        # （已切图片/停止），就把视频电平强制清零，杜绝切图片后电平表残留。
        zp = getattr(self, "_zone_player", None)
        monitor = getattr(zp, "_video_monitor", None) if zp is not None else None
        if monitor is not None and not getattr(zp, "_video_monitor_active", True):
            self._levels["video"] = 0.0

    @property
    def bands(self) -> list:
        """各频带能量 0.0~1.0（真 FFT 结果；无播放/探测失败时为全 0）"""
        return list(self._bands)

    @property
    def bands_signature(self) -> tuple:
        """频带快照（可直接比较是否变化，供 UI 避免空转重绘）"""
        return self._bands_sig

    @property
    def peak_video(self) -> float:
        """视频伴音峰值电平 0.0~1.0（无视频/静音/探测失败返回 0.0）"""
        return self._levels["video"]

    @property
    def peak_audio(self) -> float:
        """音频列表播放峰值电平 0.0~1.0（无音频播放返回 0.0）"""
        return self._levels["audio"]

    @property
    def peak(self) -> float:
        """当前峰值电平 0.0~1.0（视频伴音与音频列表取 max，兼容旧调用）"""
        return max(self._levels["video"], self._levels["audio"])
