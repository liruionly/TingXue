# -*- coding: utf-8 -*-
r"""§8.166：mpv 的 **PCM 抽头**（`pcm-tap-frame` 属性）—— 频谱的 PCM 来源。

## 背景（详见文档 §8.164.7 / §8.165）

Qt 后端靠 `QAudioBufferOutput` 白拿解码后的 PCM；而 libmpv 的客户端 API **没有** PCM 回调
（按符号**枚举**证实过：60 个 `mpv_*` 导出里只有 `mpv_render_context_*`，没有任何 audio/pcm 相关）。

正解来自社区实现（`ales-drnz/mpv_audio_kit`）：**mpv 暴露一个 `pcm-tap-frame` 属性**，
30fps 轮询它就能拿到"解码后、交给音频驱动之前"的 PCM ——
**不插 `af`、不注册 `analyzer-taps`、不占管道、不建第二实例**。
这个属性**不在 mpv 上游**（本机自编那份与上游 master 都没有），
是那份社区构建自带的（`libmpv-r27` = 现在的 `bin\libmpv-2.dll`）。

## 属性结构（照抄社区源码 `lib/src/dsp/spectrum_pipeline.dart`）

`pcm-tap-frame` 是 `MPV_FORMAT_NODE` 的 **MAP**，四个键：

| 键 | 类型 | 说明 |
|---|---|---|
| `sample_rate` | int | 采样率（Hz） |
| `channels` | int | 声道数 |
| `pts_ns` | int | **单调捕获时间戳**（ns，来自 mpv 的 `mp_time_ns()`，**不是播放 PTS**） |
| `samples` | BYTE_ARRAY | **交错、小端 float32**，范围 [-1, 1]，布局 `L,R,L,R,…` |

**去重靠 `pts_ns`**：与上次相同 = 这一段没有新音频（暂停 / 播完 / 还没起播），直接丢弃。
所以"暂停时频谱自己落下去"是**免费**的，不需要额外判断播放态。

## 三条设计约束（都是踩过坑的）

1. **绝不阻塞**：一次 `mpv_get_property` + 一次 `array.frombytes` 就结束；
   FFT 交给调用方（`SpectrumAnalyzer.process_mono` 自己会按显示率节流）。
2. **能力探测 + 静默降级**：属性不存在就**就地关掉自己** —— 只是频谱不亮，
   **绝不影响播放**。这是"核心 DLL 可替换"的前提（§8.165 结论第 3 条）：
   将来换成不带这个属性的上游 mpv，只是没频谱，不会把播放一起搞崩。
3. **失败只记一次**：`mpv_get_property` 每次 tick 都调，出错日志不能刷屏。
"""
import array
import ctypes

MPV_FORMAT_NODE = 6
_FMT_NODE_MAP = 8
_FMT_BYTE_ARRAY = 9
_ERR_PROPERTY_NOT_FOUND = -8

_KEY_RATE = b"sample_rate"
_KEY_CHANS = b"channels"
_KEY_PTS = b"pts_ns"
_KEY_SAMPLES = b"samples"


class _u(ctypes.Union):
    _fields_ = [("string", ctypes.c_char_p), ("flag", ctypes.c_int),
                ("int64", ctypes.c_int64), ("double_", ctypes.c_double),
                ("list", ctypes.c_void_p), ("ba", ctypes.c_void_p)]


class _mpv_node(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("u", _u), ("format", ctypes.c_int)]


class _mpv_node_list(ctypes.Structure):
    _fields_ = [("num", ctypes.c_int),
                ("values", ctypes.POINTER(_mpv_node)),
                ("keys", ctypes.POINTER(ctypes.c_char_p))]


class _mpv_byte_array(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("size", ctypes.c_size_t)]


class PcmTap:
    """读 `pcm-tap-frame` 的抽头。**一个引擎一个**，用法：`probe()` → 循环 `poll()`。

    刻意不自己起定时器：由 `MpvEngine._on_tick()`（已有 33ms 定时器）顺带调 `poll()`，
    省一个定时器、也不会两处并发读同一个 mpv 句柄。
    """

    def __init__(self, lib, handle):
        self._lib = lib
        self._h = handle
        self._last_pts = 0
        self._available = None          # None=没探过 / True / False
        self._warned = False
        self.polls = 0                  # 诊断用：调了几次、出过几帧
        self.frames = 0

    # ---------------------------------------------------------------- 能力探测
    def _free_node(self, n):
        """释放 `MPV_FORMAT_NODE` 读取**分配**出来的内存 —— §8.173 的**必修**一步。

        mpv 的契约：`mpv_get_property(..., MPV_FORMAT_NODE, ...)` 返回的 node 内容是
        mpv 侧 malloc 的，调用方**必须** `mpv_free_node_contents()`。
        漏了它会**每帧漏一整块**（含 `samples` 那几 KB~几十 KB），本探针实测
        本地播放 ~43 MB/分钟、在线 1 小时 3GB —— 这个 bug 当初就是这么来的。

        对全零（`MPV_FORMAT_NONE`）的 node 调用是**安全空操作**，所以无论 rc 正负都能调。
        """
        try:
            fn = getattr(self._lib.dll, "mpv_free_node_contents", None)
            if fn is not None:
                fn(ctypes.byref(n))
        except Exception:  # noqa: BLE001
            pass

    def available(self) -> bool:
        """本构建有没有 `pcm-tap-frame`（-8 = 没有；-10 = 有但现在没数据）。

        ⚠ 判据必须是 **"不等于 -8"** 而不是 ">=0"：mpv 对"属性存在但当前取不到值"
        返回 **-10 (property unavailable)**，空闲时正是这个码 —— 当成"没有"就永远不启用。
        """
        if self._available is not None:
            return self._available
        if not (self._lib and self._h):
            self._available = False
            return False
        try:
            n = _mpv_node()
            rc = self._lib.dll.mpv_get_property(
                self._h, b"pcm-tap-frame", MPV_FORMAT_NODE, ctypes.byref(n))
            self._free_node(n)                    # ★ 读了就还（§8.173）
            self._available = (int(rc) != _ERR_PROPERTY_NOT_FOUND)
        except Exception:  # noqa: BLE001
            self._available = False
        if not self._available:
            self._log_once("[频谱抽头] 本版 libmpv 没有 `pcm-tap-frame`，"
                           "频谱将保持静默（播放不受影响）")
        return self._available

    def _log_once(self, msg):
        if self._warned:
            return
        self._warned = True
        try:
            from utils import log_once
            log_once("pcm_tap.unavailable", msg)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 取帧
    def poll(self):
        """取一帧 → `(mono_float_list, sample_rate)`；没有新数据/不可用时返回 `None`。

        返回的 `mono` 是**单声道**（取第 0 声道，与 Qt 后端 `read_buffer_mono` 口径一致）。

        ⚠ **解析放在 `try/finally` 里，`finally` 必释放 node**（§8.173）：
        解析路上有很多 `return None`，漏掉任何一条都是"每帧漏一块"。
        而且解析**必须先做**（`string_at` 会把字节**拷出来**）—— 释放之后 `data_ptr` 就悬空了。
        """
        if self._h is None or not self.available():
            return None
        self.polls += 1
        try:
            n = _mpv_node()
            rc = self._lib.dll.mpv_get_property(
                self._h, b"pcm-tap-frame", MPV_FORMAT_NODE, ctypes.byref(n))
        except Exception:  # noqa: BLE001
            return None
        try:
            return self._parse(n, rc)
        finally:
            self._free_node(n)                 # ★ 读了就还（§8.173）

    def _parse(self, n, rc):
        """把刚读到的 node 解成 `(mono, rate)`（不含释放；释放由 `poll()` 的 finally 做）。"""
        if rc < 0 or int(n.format) != _FMT_NODE_MAP or not n.u.list:
            return None
        rate = chans = pts = 0
        data_ptr = 0
        data_len = 0
        try:
            nl = _mpv_node_list.from_address(n.u.list)
            for i in range(nl.num):
                key = nl.keys[i] if nl.keys else None
                if not key:
                    continue
                v = nl.values[i]
                if key == _KEY_RATE and int(v.format) == 4:       # INT64
                    rate = int(v.u.int64)
                elif key == _KEY_CHANS and int(v.format) == 4:
                    chans = int(v.u.int64)
                elif key == _KEY_PTS and int(v.format) == 4:
                    pts = int(v.u.int64)
                elif key == _KEY_SAMPLES and int(v.format) == _FMT_BYTE_ARRAY and v.u.ba:
                    ba = _mpv_byte_array.from_address(v.u.ba)
                    data_ptr, data_len = ba.data, int(ba.size)
        except Exception:  # noqa: BLE001
            return None
        if rate <= 0 or chans <= 0 or data_len < 4:
            return None
        if pts == self._last_pts:            # ★ 去重：没有新音频（暂停/播完/还没起播）
            return None
        self._last_pts = pts
        if not data_ptr:
            return None
        try:
            # ★ 关键：这里把字节**拷进 Python**（释放 node 之后仍然有效）
            raw = ctypes.string_at(data_ptr, data_len)
            a = array.array("f")
            a.frombytes(raw[: (len(raw) // 4) * 4])
        except Exception:  # noqa: BLE001
            return None
        if not a:
            return None
        mono = a[0::chans].tolist() if chans > 1 else a.tolist()
        if not mono:
            return None
        self.frames += 1
        return mono, rate

    # ---------------------------------------------------------------- 收尾
    def reset(self, drop_pts=True):
        """换源/停止时调：丢掉 pts 记忆（否则新歌第一帧若 pts 恰好相同会被误丢）。"""
        if drop_pts:
            self._last_pts = 0

    def close(self):
        self._h = None
        self._lib = None
