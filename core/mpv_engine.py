# -*- coding: utf-8 -*-
"""音频播放引擎（§8.164：**libmpv 后端**）。

与 `core/audio_engine.py`（QtMediaPlayer 后端）**公开接口完全一致** —— 同样的 7 个信号、
同样的方法名与语义。`main.py` 按 `config.audio_backend()` 二选一，`qt` 时本文件根本不加载。

为什么值得换（§8.161 实测）：Qt 侧**没有任何**可调缓冲的旋钮；libmpv 有 `audio-buffer`
（实测 0.2→3s 预读真多 2.8s）。用户那个"关显示器再点亮 / 切分辨率就卡一下"是
**百毫秒级的主线程/GPU 停顿**，几百毫秒的输出缓冲正好能整个吞掉。顺带白拿：
WASAPI 独占、无缝播放（gapless）、EQ/响度均衡（`--af`，§8.163 那 23 个音频滤镜）、
`replaygain`、可用源采样率避免重采样。

## 实现要点（都是"不这么做就会塌"的地方）

1. **一个 QTimer 轮询，不另起线程**。libmpv 的 `mpv_wait_event` 是阻塞的，标准做法是
   后台线程转发事件；但那样要处理跨线程回调、退出竞态。这里改成
   **33ms 的 QTimer 在 GUI 线程里 `mpv_wait_event(h, 0)` 抽干事件队列 + 主动读属性**
   —— 单线程、无锁、退出就是 `close()` 一次调用。代价是位置精度到 30Hz，
   而 mpv 自身的 `time-pos` 本来也是 ~30ms 一跳，够用。
2. **`mpv_wait_event` 只能由同一个线程调用**（libmpv 的硬约束）。本文件所有 mpv 调用
   都在 GUI 线程，没有例外。
3. **只需要读 `event_id` 前两个字段**：属性变化（property-change）那套要走
   `mpv_event_property` 结构、且值在事件返回后即失效，很脆。所以**位置/时长/暂停一律
   主动 `mpv_get_property` 轮询**，事件队列只用来拿 `end-file` / `file-loaded` / 错误日志。
4. **`end-file` 的 `reason` 是关键**：只有 `EOF(0)` 才算"自然播完"，
   `STOP(2)`/`QUIT(3)` 是换源或停止造成的。Qt 那边得靠 `_src_ready` + 时间窗两道
   启发式护栏去猜（`audio_engine.py` 里那一大段注释），mpv 这里**由协议直接给出**，
   不用猜 —— 这是换后端在"正确性"上的净收益。
5. **`config=no`**：绝不读用户的 `mpv.conf`。否则用户机器上任何一份 mpv 配置都能
   悄悄改变听雪的行为（`--ao`/`--af`/`--speed` 都可能被塞进来），排障会变成噩梦。
6. **HTTP(S) 主路由 libcurl**（mpv 自带 `stream_lavf` 之外的首选），与音频版的 ffmpeg
   只留 `file/http/https` 协议相配。
"""
import ctypes
import json
import os
import time

from PySide6.QtCore import QObject, QTimer, Signal

import config

# 双路导入：包内（core.xxx）与直跑（core/ 在 sys.path）都要能用
try:
    from pcm_tap import PcmTap
except ImportError:  # pragma: no cover
    from core.pcm_tap import PcmTap

# ---------------- libmpv 常量（只用到的这些） ----------------
_FMT_DOUBLE = 5

EV_NONE = 0
EV_SHUTDOWN = 1
EV_LOG_MESSAGE = 2
EV_END_FILE = 7
EV_FILE_LOADED = 8

# MPV_END_FILE_REASON_*：只有 EOF / ERROR 被使用；其余保留作协议文档。
_EF_EOF = 0
_EF_STOP = 2
_EF_QUIT = 3
_EF_ERROR = 4
_EF_REDIRECT = 5

# 轮询周期（ms）。见文件头第 1 条。
_TICK_MS = 33
# AUD-034：暂停/空闲时的慢拍（200ms）。播放中仍用 33ms；起播/seek/恢复播放时
# `_kick_tick()` 会立刻切回快拍并保持一小段，避免 file-loaded/end-file 被慢拍拖住。
_IDLE_TICK_MS = 200


def _safe_float(v, default=0.0):
    """安全转 float（AUD-036）：`"03:45"` 之类脏值回退默认值，绝不抛。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


def _same_local_path(a, b) -> bool:
    """`file:///D:/x.mp3` 与 `D:\\x.mp3` 是否同一个文件（AUD-032）。

    `release_file()` 与 `play()` 的同曲判断共用这一份口径，不再用子串匹配。
    """
    if not a or not b:
        return False
    try:
        from PySide6.QtCore import QUrl
        if str(a).startswith("file:"):
            a = QUrl(str(a)).toLocalFile()
    except Exception:  # noqa: BLE001
        pass
    try:
        return (os.path.normcase(os.path.abspath(str(a)))
                == os.path.normcase(os.path.abspath(str(b))))
    except Exception:  # noqa: BLE001
        return False


class _mpv_event(ctypes.Structure):
    """只声明到 `data` 为止 —— 后面的事件体按需另建结构覆盖 `data`。"""
    _fields_ = [("event_id", ctypes.c_int),
                ("error", ctypes.c_int),
                ("reply_userdata", ctypes.c_uint64),
                ("data", ctypes.c_void_p)]


class _mpv_event_end_file(ctypes.Structure):
    _fields_ = [("reason", ctypes.c_int),
                ("error", ctypes.c_int),
                ("playlist_entry_id", ctypes.c_int64),
                ("playlist_insert_id", ctypes.c_int64),
                ("playlist_insert_num_entries", ctypes.c_int)]


class _mpv_event_log_message(ctypes.Structure):
    _fields_ = [("prefix", ctypes.c_char_p),
                ("level", ctypes.c_char_p),
                ("text", ctypes.c_char_p),
                ("log_level", ctypes.c_int)]


class _MpvLib:
    """`libmpv-2.dll` 的极简 ctypes 绑定（够用就好，不引第三方依赖）。

    每个引擎用 `spawn()` 持有**独立实例**（`h` 是实例属性）。
    """

    _failed = ""

    @classmethod
    def spawn(cls, dll_path: str):
        """再开一个**独立实例**（各自持有自己的 `h`）。

        为什么需要：§8.164 的频谱要走"双实例"——实例 1 正常放音、实例 2 当
        `ao=pcm` 分析抽头。若共用一个 `_MpvLib`，`MpvEngine` 的 `h` 会被抽头覆盖掉
        （表现是"放了几个音之后命令发错实例"，极难查）。实测（`_probe_mpv_pcm.py`）
        两个实例各自持句柄互不干扰。
        `ctypes.WinDLL` 对同一路径本来返回同一个已加载模块，所以"多开"不多占内存。
        """
        try:
            return cls(dll_path)
        except Exception as e:  # noqa: BLE001
            cls._failed = f"{type(e).__name__}: {e}"
            return None

    @classmethod
    def last_error(cls) -> str:
        return cls._failed

    def __init__(self, dll_path):
        self.path = dll_path
        d = ctypes.WinDLL(dll_path)
        self.dll = d
        d.mpv_client_api_version.restype = ctypes.c_ulong
        d.mpv_create.restype = ctypes.c_void_p
        d.mpv_initialize.argtypes = [ctypes.c_void_p]
        d.mpv_initialize.restype = ctypes.c_int
        d.mpv_set_option_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        d.mpv_set_option_string.restype = ctypes.c_int
        d.mpv_set_property_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        d.mpv_set_property_string.restype = ctypes.c_int
        d.mpv_get_property.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                                       ctypes.c_void_p]
        d.mpv_get_property.restype = ctypes.c_int
        d.mpv_get_property_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        d.mpv_get_property_string.restype = ctypes.c_void_p
        d.mpv_command.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p)]
        d.mpv_command.restype = ctypes.c_int
        d.mpv_wait_event.argtypes = [ctypes.c_void_p, ctypes.c_double]
        d.mpv_wait_event.restype = ctypes.POINTER(_mpv_event)
        d.mpv_request_log_messages.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        d.mpv_request_log_messages.restype = ctypes.c_int
        d.mpv_error_string.argtypes = [ctypes.c_int]
        d.mpv_error_string.restype = ctypes.c_char_p
        d.mpv_free.argtypes = [ctypes.c_void_p]
        d.mpv_terminate_destroy.argtypes = [ctypes.c_void_p]
        # §8.173 ★★ **必须声明它，否则内存一直涨**：`mpv_get_property(..., MPV_FORMAT_NODE, ...)`
        # 会把整棵 node（含 `samples` 那块 BYTE_ARRAY）**在 mpv 侧 malloc 出来**，按 mpv 的
        # 契约必须由调用方 `mpv_free_node_contents()` 释放。PCM 抽头（`core/pcm_tap.py`）
        # 每帧读一次、30 帧/秒 → 不释放就每帧漏一整块。实测：本地播 ~43 MB/分钟，
        # 每帧漏 ≈33.8 KB，而单帧正好 4096 采样 ×2 声道 ×4 字节 = 32 KB（+node 开销）。
        # 用 `getattr` 兜底：万一换成不带这符号的 DLL（那也不会有 `pcm-tap-frame`），
        # 不能让它把整个引擎构造搞崩。
        try:
            d.mpv_free_node_contents.argtypes = [ctypes.c_void_p]
            d.mpv_free_node_contents.restype = None
            self.can_free_node = True
        except AttributeError:  # pragma: no cover
            self.can_free_node = False
        self.api_version = d.mpv_client_api_version()
        # 建实例时 mpv **拒收**的选项（返回负值）。丢掉它会很难查：
        # 表现只是"这个选项没生效"，一点痕迹都没有。
        self.opt_errors = []

    # ---------------- 对外 ----------------
    def create(self, options=None):
        h = self.dll.mpv_create()
        if not h:
            return None
        self.opt_errors = []
        for k, v in (options or {}).items():
            try:
                rc = self.dll.mpv_set_option_string(h, str(k).encode("utf-8"),
                                                    str(v).encode("utf-8"))
                if rc < 0:
                    self.opt_errors.append((str(k), str(v), self.err(rc)))
            except Exception as e:  # noqa: BLE001
                self.opt_errors.append((str(k), str(v), repr(e)))
        if self.dll.mpv_initialize(h) != 0:
            try:
                self.dll.mpv_terminate_destroy(h)
            except Exception:  # noqa: BLE001
                pass
            return None
        return h

    def terminate(self, h):
        if h:
            try:
                self.dll.mpv_terminate_destroy(h)
            except Exception:  # noqa: BLE001
                pass

    def cmd(self, *args):
        h = getattr(self, "h", None)
        if not h:
            return -1
        arr = (ctypes.c_char_p * (len(args) + 1))()
        for i, a in enumerate(args):
            arr[i] = str(a).encode("utf-8")
        arr[len(args)] = None
        return self.dll.mpv_command(h, arr)

    def set_str(self, name, value):
        h = getattr(self, "h", None)
        if not h:
            return -1
        return self.dll.mpv_set_property_string(
            h, str(name).encode("utf-8"), str(value).encode("utf-8"))

    def get_double(self, name, default=0.0):
        h = getattr(self, "h", None)
        if not h:
            return float(default)
        buf = ctypes.c_double(0.0)
        rc = self.dll.mpv_get_property(h, str(name).encode("utf-8"), _FMT_DOUBLE,
                                       ctypes.byref(buf))
        return float(buf.value) if rc >= 0 else float(default)

    def get_double_opt(self, name):
        """同 `get_double`，但属性不可读时返回 `None` —— 必须区分"值是 0"与"没有这个属性"。

        §8.310：`demuxer-cache-time` 在网络流刚起播时读不到，这时若当成 0 会把
        "可 seek 上限"算成当前位置，用户一拖就被钳死。
        """
        h = getattr(self, "h", None)
        if not h:
            return None
        buf = ctypes.c_double(0.0)
        try:
            rc = self.dll.mpv_get_property(h, str(name).encode("utf-8"),
                                           _FMT_DOUBLE, ctypes.byref(buf))
        except Exception:  # noqa: BLE001
            return None
        return float(buf.value) if rc >= 0 else None

    def get_flag(self, name, default=False):
        """布尔属性。mpv 里它们是 `no/yes`，用字符串读最省事（不用管 int64 布局）。"""
        s = self.get_string(name)
        if not s:
            return bool(default)
        return s.strip().lower() in ("yes", "true", "1")

    def get_string(self, name):
        h = getattr(self, "h", None)
        if not h:
            return ""
        p = self.dll.mpv_get_property_string(h, str(name).encode("utf-8"))
        if not p:
            return ""
        try:
            v = ctypes.cast(p, ctypes.c_char_p).value or b""
            return v.decode("utf-8", "replace")
        finally:
            self.dll.mpv_free(p)

    def err(self, rc) -> str:
        try:
            s = self.dll.mpv_error_string(int(rc))
            return (s or b"").decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return str(rc)

    def wait_event(self, timeout_s=0.0):
        """返回 `(event_id, error, data_ptr)`；队列空时 event_id == 0。"""
        ev = self.dll.mpv_wait_event(self.h, float(timeout_s))
        if not ev:
            return 0, 0, None
        e = ev.contents
        return int(e.event_id), int(e.error), e.data


def _dev_norm(s) -> str:
    return str(s or "").strip().lower()


class MpvEngine(QObject):
    """libmpv 后端的单条音频播放引擎（§8.164）。

    信号与 `core/audio_engine.AudioEngine` 逐一同名同义，见那个文件的类文档。
    """

    state_changed = Signal(bool)
    position_changed = Signal(int)
    duration_changed = Signal(int)
    error_occurred = Signal(str)
    track_finished = Signal()
    online_finished = Signal()
    online_changed = Signal()

    # ================================================== 构造 / 销毁
    def __init__(self, playlist, parent=None):
        super().__init__(parent)
        self.playlist = playlist
        self._lib = None
        self._h = None
        self._closed = False

        dll = config.find_mpv_dll()
        self._dll_path = dll
        # ★ 用 `spawn()` 而不是 `get()`：每个引擎**独占一个 `_MpvLib`**，
        #   否则将来加了 PCM 抽头（第二个 mpv 实例）会互相覆盖 `h`（见 `_MpvLib.spawn`）。
        self._lib = _MpvLib.spawn(dll) if dll else None
        if self._lib is None:
            raise RuntimeError(f"libmpv 不可用：{_MpvLib.last_error() or '未找到 libmpv-2.dll'}")

        opts = self._options()
        self._opts = opts                      # 留一份，排障时直接看"到底设了什么"
        self._h = self._lib.create(opts)
        if not self._h:
            raise RuntimeError("mpv_create()/mpv_initialize() 失败"
                               "（常见原因：LC_NUMERIC 不是 \"C\"，或 DLL 缺依赖）")
        self._lib.h = self._h
        if self._lib.opt_errors:
            # 不抛（缺个可选项不该拦住播放），但**必须留痕** —— 否则就是
            # "某个选项静默没生效"这种最难查的 bug。
            try:
                from utils import log_once
                log_once("mpv_engine.opt_errors",
                         "[播放后端] mpv 拒收以下选项（已忽略）：%r" % (self._lib.opt_errors,))
            except Exception:  # noqa: BLE001
                pass
        try:
            # 只收 warn 以上（错误判据），且用回调拿走、不往控制台打（terminal=no）
            self._lib.dll.mpv_request_log_messages(self._h, b"warn")
        except Exception:  # noqa: BLE001
            pass

        # §8.166 频谱的 PCM 来源：`pcm-tap-frame` 抽头。
        # 它自己会做能力探测 —— 属性不在（换成上游 mpv 就没有）时静默降级，
        # **只影响频谱、不影响播放**（§8.165 结论第 3 条：核心可替换的前提）。
        self._tap = PcmTap(self._lib, self._h)
        self._pcm_sink = None

        # ---------------- 播放区间 / 待定位 ----------------
        self._audio_range = None            # (start, end|None) 秒
        self._pending_seek_ms = None        # 等 file-loaded 后补 seek
        # §8.310：(seek 时刻, seek 前位置, seek 前时长) —— 用来识别"越界 seek 造成的假 EOF"
        self._seek_probe = None
        # §8.202 左右声道平衡（−1 全左 … +1 全右）。由 EQ 面板下发，拼进 `af` 链
        # （`stereotools=balance_out`）—— 本机的 libmpv **没有** `balance` 属性。
        self._balance = 0.0

        # ---------------- 在线流状态 ----------------
        self._online_playing = False
        self._online_url = ""
        self._online_err = ""
        self._online_loop = False
        # §8.192 单曲循环：**已下发给 mpv 的 `loop-file` 值**（None = 还没设过）。
        # 为什么要记：`_on_tick` 每 33ms 校一次"现在该不该文件循环"，只在**值变了**才
        # `_set()`（与位置/时长那几处的"变了才发信号"同一个取向，避免每帧写 mpv 属性）。
        self._loop_file_applied = None
        self._online_title = ""
        self._online_artist = ""

        # ---------------- 缓存上次上报值（只在变化时发信号） ----------------
        self._last_pos = -1
        self._last_dur = -1
        self._playing = False
        self._cur_path = ""                 # 当前加载的文件/URL（release_file 判据）
        self._dev_cache = []                # [(name, description)]
        self._dev_cache_ts = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()
        # AUD-034：高速轮询保持到何时（起播/seek 后短暂强制 33ms）
        self._fast_until = 0.0

        self._apply_volume()

    def _options(self) -> dict:
        """建实例时的选项目。**都在这里，别散到别处** —— 排障先看它。"""
        cfg = None
        try:
            cfg = config.av_load_config()
        except Exception:  # noqa: BLE001
            cfg = None
        opts = {
            "config": "no",             # ★ 见文件头第 5 条：绝不读用户的 mpv.conf
            "terminal": "no",
            "msg-level": "all=warn",
            "input-default-bindings": "no",
            "input-vo-keyboard": "no",
            # ⚠ 实测（`_probe_mpv_engine.py` 的"选项全被接受"那条断言抓出来的）：
            # `osc` / `ytdl` / `load-scripts` 在**音频版里不存在**（`option not found`）——
            # 它们都靠 Lua/脚本提供，而 §8.163 那份是 `-Dlua=disabled`，整块编掉了。
            # 照样传：万一换成带 Lua 的官方 mpv，这三条就得生效（尤其 `ytdl`——
            # 不关掉的话 mpv 会去调 yt-dlp 解析 URL，对我们只有坏处）。
            # 传了不认也不报错：`_MpvLib.create` 会把拒收项记进 `opt_errors` 并留日志。
            "osc": "no",
            "ytdl": "no",
            "load-scripts": "no",
            "vid": "no",
            "vo": "null",
            "audio-display": "no",
            "idle": "yes",
            "keep-open": "no",          # 播完就 end-file(EOF) → 正好是我们需要的信号
            "gapless-audio": "yes",     # ★ 白送的好处：曲间不留缝
            "audio-client-name": "TingXue",
            "volume": "100",
            "ao": "wasapi,auto",
            # §8.170 起播/换曲**去爆音**：曲间**不让声卡关掉**。
            # "咔"那一声基本就是"关声卡 → 再开声卡"两下产生的；保持常开就没了。
            # 代价：暂停时声卡仍开着（轻微占电），换整条播放过程无爆音，值。
            "audio-stream-silence": "yes",
        }
        try:
            opts["audio-buffer"] = "%.3f" % config.audio_buffer_sec(cfg)
        except Exception:  # noqa: BLE001
            pass
        try:
            sec = config.audio_cache_sec(cfg)
            if sec > 0:
                # §8.174 ★ 这里是 **auto，不是 yes**。
                # 原来硬写 `cache=yes`，而 mpv 一旦 cache=yes 就**对所有输入**开解复用缓存 ——
                # **本地文件也一样**：整首被读一遍进缓存，还被 `cache-on-disk` 抄一份进磁盘目录
                # （白烧一遍 IO，且与 §8.170 那句"只对网络流生效"其实不符）。
                # mpv 的 `cache` 默认就是 `auto`：**网络流才开、本地文件不开** —— 正是我们要的。
                # 实测（`_probe_audio_extras` 的 [D]/[D3]）：auto 下网络流照旧有 `file-cache-bytes`，
                # 本地文件的该字段**不存在**（= 完全没开缓存）。
                opts["cache"] = "auto"
                opts["cache-secs"] = "%.1f" % sec
                opts["demuxer-readahead-secs"] = "%.1f" % max(1.0, sec)
        except Exception:  # noqa: BLE001
            pass
        try:
            if config.audio_exclusive(cfg):
                opts["audio-exclusive"] = "yes"
        except Exception:  # noqa: BLE001
            pass
        # §8.170 网络流**边播边落盘**：往回拖 / 重听同一首不再重下。
        # ⚠ §8.174 更正：**不是**"本地文件 mpv 本来就不缓存"—— 那是把 `cache` 硬设成 `yes`
        #   之后的**后果**（yes = 对所有输入都开）。现在改回 `auto`（见上），
        #   **缓存的启用与否交给 mpv 判网络流**，本地文件不再被缓存/抄盘。
        # ⚠ 选项名是 **`demuxer-cache-dir`**（mpv 里的新名；写 `cache-dir` 会被拒收 ——
        #   实测 `opt_errors` 里是 `('cache-dir', …, 'option not found')`，于是缓存悄悄落到
        #   mpv 的默认临时目录，我们的目录一直是空的：**这种做法"看着配了其实没配"最难查**）。
        # 目录放在持久化目录下的 `stream_cache/`，临时文件由 mpv 负责清理。
        # ⚠ 这个目录**必须自己建**：指个不存在的目录 mpv 不会建、会**静默放弃落盘**
        #   （实测 `file-cache-bytes` 直接消失），`stream_cache_dir()` 里的 makedirs 就是干这个的。
        try:
            if config.stream_cache_on_disk(cfg):
                opts["cache-on-disk"] = "yes"
                opts["demuxer-cache-dir"] = config.stream_cache_dir()
        except Exception:  # noqa: BLE001
            pass
        # 额外选项（DSP 口子）。一行一个 `key=value`，`#` 开头忽略。
        try:
            for line in (config.audio_mpv_extra(cfg) or "").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip()
                if k:
                    opts[k] = v
        except Exception:  # noqa: BLE001
            pass
        return opts

    def close(self):
        """退出时释放 mpv（`main.quit()` 调）。幂等。"""
        if self._closed:
            return
        self._closed = True
        try:
            self._timer.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._tap is not None:
                self._tap.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._lib is not None and self._h:
                self._lib.terminate(self._h)
        except Exception:  # noqa: BLE001
            pass
        self._h = None
        # AUD-029：`_MpvLib` 的命令/属性读写用的是 `_lib.h`，这里必须同步置空，
        # 否则退出流程中窗口的关闭/刷新再碰引擎方法，就会对已释放的 mpv 句柄发命令。
        try:
            if self._lib is not None:
                self._lib.h = None
        except Exception:  # noqa: BLE001
            pass
        self._tap = None
        self._pcm_sink = None

    # ================================================== 设备
    def _ensure_devices(self, force=False):
        """缓存一份 mpv 的设备表：`[(name, description)]`。

        怎么读出来的：`audio-device-list` 是个 node（列表）。**新版 libmpv（0.41）**
        的 `mpv_get_property_string()` 直接给 **JSON 数组**：
        `[{"name":"auto","description":"Autoselect device"}, …]`；
        而旧版给的是 mpv 自己**文本化**的缩进块（`name\n    description`）。
        两种都要认 —— 只按文本行扫的话，整段 JSON 会被当成"一个设备名"，
        设置页里的设备列表就只剩一条乱码（用户报的"切换不生效"根因之一）。
        """
        if self._h is None or self._closed:
            return list(self._dev_cache or [])
        now = time.monotonic()
        if not force and self._dev_cache and (now - self._dev_cache_ts) < 30.0:
            return self._dev_cache
        out = []
        try:
            raw = self._lib.get_string("audio-device-list") or ""
        except Exception:  # noqa: BLE001
            raw = ""
        s = raw.strip()
        if s.startswith("["):
            try:
                for item in json.loads(s):
                    if isinstance(item, dict):
                        name = str(item.get("name") or "").strip()
                        desc = str(item.get("description") or "")
                        if name:
                            out.append((name, desc))
            except Exception:  # noqa: BLE001
                out = []
        if not out:
            pending = None
            for line in raw.splitlines():
                t = line.strip()
                if not t:
                    continue
                # 名字行：`auto` 或含 `/` 的驱动限定名（wasapi/{GUID}、openal/..）
                if ("/" in t and not t.startswith("{")) or t == "auto":
                    if pending:
                        out.append((pending, ""))
                    pending = t
                elif pending is not None:
                    out.append((pending, t))
                    pending = None
            if pending:
                out.append((pending, ""))
        self._dev_cache = out
        self._dev_cache_ts = now
        return out

    def audio_devices(self) -> list:
        """`[(name, description)]`（供设置页/排障看）"""
        return list(self._ensure_devices())

    def set_audio_device(self, device_id: str):
        """切换输出设备（""=系统默认）。

        ⚠ 与 Qt 后端的**已知差异**：设置页里的设备列表来自 Qt
        （`QMediaDevices`），拿到的是 `QAudioDevice.id()`/`description()`；
        而 mpv 要的是它自己的名字（`wasapi/{GUID}`）。两者**不是一回事**，
        所以这里做的是**尽力而为的映射**：
          1. 值本身就是 mpv 的名字（`auto` / 含 `/`）→ 直接用；
          2. 否则在 mpv 设备表里按**描述串**做包含匹配（两边都源自 Windows
             端点名，通常能对上）；
          3. 都对不上 → `auto`（宁可出声，也不要"选了个不存在的设备然后彻底没声音"）。
        """
        want = str(device_id or "").strip()
        try:
            self.playlist.bind_audio_device_id = want
        except Exception:  # noqa: BLE001
            pass
        target = "auto"
        if want:
            low = _dev_norm(want)
            if want == "auto" or "/" in want:
                target = want
            else:
                for name, desc in self._ensure_devices():
                    if low and (low in _dev_norm(desc) or low in _dev_norm(name)):
                        target = name
                        break
        self._set("audio-device", target)

    # ================================================== 音量
    def _effective_volume(self):
        item = self.playlist.current_audio
        if item is not None:
            v = getattr(item, "audio_volume", None)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return int(v)
        return int(self.playlist.audio_volume)

    def _apply_volume(self):
        """把当前有效音量写给输出 —— **尊重静音标志**（语义同 Qt 后端）。

        用 mpv 的 `volume` + `mute` 两个属性而不是"静音时把音量设 0"：
        `mute` 是独立的，解除静音时音量自动回到原值，不需要我们再记一份。
        """
        try:
            muted = bool(self.playlist.audio_mute)
        except Exception:  # noqa: BLE001
            muted = False
        vol = max(0, min(100, self._effective_volume()))
        self._set("volume", "%.2f" % float(vol))
        self._set("mute", "yes" if muted else "no")

    def set_volume(self, value: int):
        self.playlist.set_volume(value)
        self._apply_volume()

    def set_balance(self, value: float):
        """§8.202：左右声道平衡（−1 全左 … +1 全右，0 = 居中）。

        ⚠ **不能**写 mpv 的 `balance` 属性 —— 本机的 `libmpv-2.dll` 没有这个属性
        （`mpv_set_property_string` 返回 −8，静默丢弃，用户看到的就是"拖了没反应"）。
        平衡是拼进 `af` 链里的 `stereotools=balance_out`（见 `config.audio_chain`），
        所以这里要**重下整条链**，而不是像音量那样改一个属性。
        """
        self.apply_filters(balance=value)

    def set_mute(self, on: bool):
        self.playlist.audio_mute = bool(on)
        self._apply_volume()

    # ================================================== 频谱抽头（§8.166）
    def set_pcm_sink(self, fn):
        """挂一个"拿到 PCM 就回调"的接收者：`fn(mono_float_list, sample_rate)`。

        由 `main` 把 `ListMeter.push_pcm` 挂上来。**挂不上 / 属性不存在都无害** ——
        抽头保持静默，只是频谱不动，**播放完全不受影响**。
        """
        self._pcm_sink = fn if callable(fn) else None

    def pcm_tap_available(self) -> bool:
        """本版 libmpv 有没有 `pcm-tap-frame`（诊断/探针用）"""
        return bool(self._tap and self._tap.available())

    def pcm_tap_stats(self) -> dict:
        """抽头诊断：探测结果 / 轮询次数 / 出帧数（探针用）"""
        if not self._tap:
            return {"available": False, "polls": 0, "frames": 0}
        return {"available": bool(self._tap.available()),
                "polls": self._tap.polls, "frames": self._tap.frames}

    # ================================================== 均衡器（§8.169）
    def eq_supported(self) -> bool:
        """本后端有没有 EQ 能力。mpv 有（`af` → libavfilter 的 `equalizer`）。"""
        return True

    def apply_filters(self, gains=None, with_eq=None, balance=None) -> bool:
        """§8.170/§8.202：把 **动态归一 + 均衡 + 声道平衡 + 起播淡入** **一次**下发。

        为什么要收成这一个方法：`af` 是**一个**属性 —— EQ 设一次、淡入再设一次，
        后设的会把先设的**整条覆盖**（表现是"开了 EQ 就没有淡入"，最难查）。
        所以链的拼装统一在 `config.audio_chain()`，这里只负责下发 + 摆 `replaygain`。

        `balance is None` 时按配置现值（启动恢复就走这条路）；显式给值则立刻重下。
        **链被 mpv 拒收时的兜底**：宁可没有平衡，也不能把 EQ/淡入一起搞没 ——
        去掉平衡再来一次，并留一条日志（静默失败是最难查的）。
        """
        if self._h is None:
            return False
        try:
            if gains is None:
                gains = config.eq_gains()
            if with_eq is None:
                with_eq = config.eq_enabled()
            try:
                _mode = config.normalize_mode()
                self._set("replaygain", "track" if _mode == "replaygain" else "no")
            except Exception:  # noqa: BLE001
                pass
            if balance is None:
                try:
                    balance = config.eq_balance()
                except Exception:  # noqa: BLE001
                    balance = 0.0
            try:
                self._balance = max(-1.0, min(1.0, float(balance)))
            except Exception:  # noqa: BLE001
                self._balance = 0.0
            chain = config.audio_chain(gains, with_eq, balance=self._balance)
            rc = self._lib.cmd("af", "set", chain)
            if rc < 0 and abs(self._balance) > 0:
                # 平衡滤镜不被本版 libmpv 接受 → 退回"无平衡"的链，保住 EQ/淡入
                first_rc = rc
                chain = config.audio_chain(gains, with_eq, balance=0.0)
                rc = self._lib.cmd("af", "set", chain)
                self._balance = 0.0
                try:
                    from utils import log_once
                    log_once("mpv_engine.balance_unsupported",
                             "[均衡器] 本版 libmpv 不支持声道平衡滤镜，已退回居中：%s"
                             % self._lib.err(first_rc))
                except Exception:  # noqa: BLE001
                    pass
            # AUD-030：返回值必须代表"滤镜真的挂上了"——命令被拒收时不能报成功；
            # 空链（没有任何滤镜）也按"未挂滤镜"返回 False。
            return bool(chain) and rc >= 0
        except Exception:  # noqa: BLE001
            return False

    def apply_eq(self, gains=None, enabled=None, balance=None) -> bool:
        """§8.169 的入口 —— **保留**，等价于 `apply_filters()`（含淡入/归一/平衡）。"""
        return self.apply_filters(gains, enabled, balance)

    def eq_chain_now(self) -> str:
        """回读 mpv 当前实际挂着的 `af`（探针/排障用：证明命令真生效了）。"""
        if self._h is None or self._closed:
            return ""
        try:
            return self._lib.get_string("af")
        except Exception:  # noqa: BLE001
            return ""

    # ================================================== 内部小工具
    def _set(self, name, value) -> bool:
        if self._h is None:
            return False
        try:
            rc = self._lib.set_str(name, value)
            return rc >= 0
        except Exception:  # noqa: BLE001
            return False

    def _set_range(self, start: float, end):
        """把播放区间落到 mpv 的 A-B 循环上。

        `ab-loop-a`/`ab-loop-b` 正是"在 [a,b] 之间循环"—— 与 Qt 后端
        `_on_position` 里手工 `setPosition(rng[0])` 的语义完全一致，
        但由播放器自己完成（不会在边界丢样本）。`end is None` 时只记起点、不设 B。
        """
        self._audio_range = (start, end) if end is not None else (start, None)
        if start and start > 0:
            self._set("ab-loop-a", "%.3f" % start)
        else:
            self._set("ab-loop-a", "no")
        if end is not None:
            self._set("ab-loop-b", "%.3f" % float(end))
        else:
            self._set("ab-loop-b", "no")

    def _clear_range(self):
        self._audio_range = None
        self._set("ab-loop-a", "no")
        self._set("ab-loop-b", "no")

    def _kick_tick(self, hold_s=1.0):
        """起播/seek/恢复播放时把 33ms 快拍重新拉起（AUD-034）。

        `hold_s` 内即使还没进入"播放中"（`loadfile` 是异步的）也保持快拍，
        免得 file-loaded/end-file 要等一个 200ms 的慢拍才被处理。
        """
        try:
            self._fast_until = max(self._fast_until, time.monotonic() + float(hold_s))
            if self._timer.interval() != _TICK_MS:
                self._timer.start(_TICK_MS)
        except Exception:  # noqa: BLE001
            pass

    def _load(self, target: str):
        """换源：`loadfile <target> replace`。

        `replace` 让 mpv **立刻卸掉旧源**再装新的 —— Qt 那边"两首歌同时响"的
        根因（`stop()` 异步、旧解码器还在出声）在 mpv 这里不存在，一个命令搞定。
        """
        # ⚠ 这里**不能**清 `_pending_seek_ms`：`play_file()` / `play_url()` 都是先写好
        # 待定位值再调本函数，清掉会让 `file-loaded` 时的补 seek 永远拿到 None
        # （AUD-027：audio_start / start_ms 起播 seek 全部失效）。清空由 `stop()`
        # 和每次起播的调用方各自负责，避免跨曲残留。
        if self._h is None or self._closed:
            return
        # AUD-031：换源必须作废上一首的 seek 快照，否则新曲立刻 EOF 时会被误判成假 EOF
        self._seek_probe = None
        # §8.192：mpv 的 `loop-file` 是**按文件**生效的选项 —— 换源（loadfile）之后它会
        # 回到默认（no），而我们缓存里那个 `_loop_file_applied` 还写着上次的 "inf"，
        # 于是"值没变就不下发"的守卫会把**必要的那次重设**吃掉 → 单曲循环第 2 首起失效。
        self._loop_file_applied = None
        self._last_pos = -1
        self._last_dur = -1
        self._cur_path = target
        if self._tap is not None:
            self._tap.reset()          # 换源要丢掉 pts 记忆（否则新歌首帧可能被误去重）
        self._lib.cmd("loadfile", target, "replace")

    def _load_local(self, file_path: str):
        """本地文件交给 mpv 时用 `file://` URL 最稳（盘符/中文/空格都不用手工转义）。"""
        try:
            from PySide6.QtCore import QUrl
            self._load(QUrl.fromLocalFile(file_path).toString())
        except Exception:  # noqa: BLE001
            self._load(file_path)

    # ================================================== 播放（本地）
    def play_file(self, file_path: str) -> bool:
        if self._h is None or self._closed:
            return False
        if not file_path or not os.path.exists(file_path):
            return False
        self._clear_online()
        item = self.playlist.current_audio
        self._apply_volume()
        start, end = 0.0, None
        if item is not None:
            # AUD-036：剪辑字段脏值（"03:45"/"abc"）回退 0/不设，别中断起播
            start = max(0.0, _safe_float(getattr(item, "audio_start", 0.0) or 0.0))
            e = getattr(item, "audio_end", None)
            end = _safe_float(e, None) if e is not None else None
        self._set_range(start, end)
        # 每次起播前重置，避免上一首没等到 file-loaded 时残留的待定位值串台
        self._pending_seek_ms = int(start * 1000) if start > 0 else None
        self._load_local(file_path)
        self._set("pause", "no")
        self._kick_tick()
        return True

    def play_index(self, index: int) -> bool:
        if 0 <= index < len(self.playlist.audio_playlist):
            self.playlist.current_audio_index = index
            self.playlist.current_changed.emit(index)
            item = self.playlist.current_audio
            if item and item.file_path and os.path.exists(item.file_path):
                return self.play_file(item.file_path)
        return False

    # ================================================== 播放（在线流 / 本地缓存）
    def play_url(self, url: str, title: str = "", allow_local: bool = False,
                 artist: str = "", start_ms: int = 0) -> bool:
        if self._h is None or self._closed:
            return False
        local = bool(allow_local) and bool(url) and os.path.isfile(url)
        if not local and not (url or "").startswith(("http://", "https://")):
            return False
        # §8.310：`start_ms > 0` 时起播后自动 seek 到该位置（缓存切本地源时保持进度）
        self._pending_seek_ms = int(start_ms) if int(start_ms or 0) > 0 else None
        self._clear_range()
        self._apply_volume()
        self._online_title = title or ""
        self._online_artist = artist or ""
        try:
            self.playlist.online_track_title = title or ""
        except Exception:  # noqa: BLE001
            pass
        self._online_playing = True
        self._online_url = url
        self._online_err = ""
        if local:
            self._load_local(url)
        else:
            self._load(url)
        self._set("pause", "no")
        self._kick_tick()
        self.online_changed.emit()
        return True

    # ================================================== 播放控制
    def play(self):
        """播放/续播：暂停后从暂停点续播（不重设 source）；否则播当前曲"""
        if self._loaded() and self._get_flag("pause"):
            self._set("pause", "no")
            self._kick_tick()
            return
        item = self.playlist.current_audio
        if item is None and self.playlist.audio_playlist:
            self.playlist.current_audio_index = 0
            self.playlist.current_changed.emit(0)
            item = self.playlist.current_audio
        if item and item.file_path and os.path.exists(item.file_path):
            # 同曲停止态：源仍在（mpv 的 stop 会卸载，所以这里看路径是否还是它）
            # AUD-032：用 file:// → 本地路径的规范化比较，不再用子串匹配
            if self._loaded() and _same_local_path(self._cur_path, item.file_path):
                self._set("pause", "no")
                self._kick_tick()
                return
            self.play_file(item.file_path)
        else:
            self._set("pause", "no")
            self._kick_tick()

    def pause(self):
        self._set("pause", "yes")

    def play_pause(self):
        if self._playing_now():
            self.pause()
        else:
            self.play()

    def stop(self):
        if self._h is not None:
            try:
                self._lib.cmd("stop")
            except Exception:  # noqa: BLE001
                pass
        self._clear_range()
        self._pending_seek_ms = None
        # AUD-031：停止时同样作废 seek 快照（否则重新起播后第一拍可能误用旧快照）
        self._seek_probe = None
        self._cur_path = ""
        if self._tap is not None:
            self._tap.reset()
        self._clear_online()

    def stop_local(self):
        """只停**本地**播放：正在播在线流时什么都不做（语义同 Qt 后端）"""
        if self._online_playing:
            return False
        self.stop()
        return True

    def release_file(self, file_path: str) -> bool:
        """若当前正持有 `file_path` → 停止并卸载，把文件句柄还给系统。

        判据用 `_cur_path`（我们加载时记下的那条）做 normcase/abspath 比较。
        mpv 的 `stop` 会真的把源卸掉（不像 Qt 的 `stop()` 只改状态、
        还得再 `setSource(QUrl())` 才松手）。
        """
        if not file_path or not self._cur_path:
            return False
        # AUD-032：与 `play()` 共用同一份 file:// ↔ 本地路径比较
        if not _same_local_path(self._cur_path, file_path):
            return False
        try:
            self.stop()
        except Exception:  # noqa: BLE001
            pass
        return True

    def seek(self, position_ms: int):
        # AUD-029：close() 之后不能再写 seek 快照/发命令（`_lib.h` 已置空）
        if self._h is None or self._closed:
            return
        # §8.310：记下"这次 seek 之前/目标的进度与时长"。越界 seek 会被 mpv 钳到缓冲
        # 末尾并立刻发 EOF，`_on_end_file` 靠这份快照把假 EOF 认出来并回到原位。
        try:
            self._seek_probe = (time.monotonic(), self.position(), self.duration(),
                                int(position_ms))
        except Exception:  # noqa: BLE001
            self._seek_probe = None
        try:
            self._lib.cmd("seek", "%.3f" % (float(position_ms) / 1000.0), "absolute+exact")
        except Exception:  # noqa: BLE001
            pass
        self._kick_tick()

    def next(self):
        items = self.playlist.audio_playlist
        if not items:
            return
        idx = self.playlist.current_audio_index
        if idx < 0:
            idx = 0
        self.play_index((idx + 1) % len(items))

    def prev(self):
        items = self.playlist.audio_playlist
        if not items:
            return
        idx = self.playlist.current_audio_index
        if idx < 0:
            idx = len(items)
        self.play_index((idx - 1) % len(items))

    def shuffle(self):
        import random
        n = len(self.playlist.audio_playlist)
        if n == 0:
            return
        if n == 1:
            self.play_index(0)
            return
        idx = self.playlist.current_audio_index
        self.play_index(random.choice([i for i in range(n) if i != idx]))

    # ================================================== 状态查询
    def _loaded(self) -> bool:
        """当前是否真的加载着一条媒体（不是 idle）。"""
        if self._h is None:
            return False
        try:
            return not self._lib.get_flag("idle-active", True)
        except Exception:  # noqa: BLE001
            return False

    def _get_flag(self, name, default=False) -> bool:
        if self._h is None:
            return bool(default)
        try:
            return self._lib.get_flag(name, default)
        except Exception:  # noqa: BLE001
            return bool(default)

    def _playing_now(self) -> bool:
        return self._loaded() and (not self._get_flag("pause", True))

    def is_playing(self) -> bool:
        return self._playing_now()

    def is_stopped(self) -> bool:
        """是否处于停止态（没有已加载的源）；暂停不算停止。与 Qt 后端同名同义。"""
        return not self._loaded()

    def position(self) -> int:
        if self._h is None:
            return 0
        try:
            return int(self._lib.get_double("time-pos", 0.0) * 1000.0)
        except Exception:  # noqa: BLE001
            return 0

    def duration(self) -> int:
        if self._h is None:
            return 0
        try:
            return int(self._lib.get_double("duration", 0.0) * 1000.0)
        except Exception:  # noqa: BLE001
            return 0

    def is_online_playing(self) -> bool:
        return bool(self._online_playing)

    def buffer_end_ms(self):
        """§8.310：当前**可 seek 到的最远位置**（毫秒）。

        三种返回值语义（两个引擎必须一致，UI 靠它决定画不画缓冲层/钳不钳制）：
          · `None` —— 在线流但此刻读不到缓冲信息（刚起播/属性缺失）→ 不画、不钳；
          · `< 0`  —— 无需限制：本地文件，或整首已缓存的本地源 → 整条都算"已缓存"；
          · `>= 0` —— 已缓冲到的绝对毫秒（当前位置 + mpv 的 `demuxer-cache-time`）。
        """
        if not self._online_playing:
            return -1
        if self._online_url and os.path.isfile(self._online_url):
            return -1                       # 播的是本地缓存文件：任意位置都能 seek
        if self._h is None:
            return None
        ahead = self._lib.get_double_opt("demuxer-cache-time")
        if ahead is None:
            return None
        try:
            return int(self.position() + max(0.0, float(ahead)) * 1000.0)
        except Exception:  # noqa: BLE001
            return None

    def online_title(self) -> str:
        return self._online_title

    def online_artist(self) -> str:
        return self._online_artist

    def online_url(self) -> str:
        return self._online_url

    def online_error(self) -> str:
        return self._online_err

    def set_online_loop(self, on: bool):
        self._online_loop = bool(on)

    def online_state(self) -> dict:
        """起播校验快照（形状与 Qt 后端**逐键一致**，调用方零改动）。

        `media_status` / `invalid` 两个键是 Qt 的概念，mpv 没有对应物：
        这里给 `media_status=None`、`invalid=` "加载完了但既没时长也没位置、
        而且有过错误"—— 让老判据仍然能识别"这条链播不了"。
        """
        playing = self._playing_now()
        dur, pos = self.duration(), self.position()
        loaded = self._loaded()
        invalid = bool(loaded and dur <= 0 and pos <= 0 and self._online_err)
        return {"playing": playing, "dur": dur, "pos": pos, "err": self._online_err,
                "media_status": None, "invalid": invalid, "url": self._online_url}

    # ================================================== 事件泵
    def _drain_events(self):
        """抽干 mpv 的事件队列（见文件头第 3 条：只读 event_id/error/reason）。"""
        for _ in range(200):
            try:
                eid, _err, data = self._lib.wait_event(0.0)
            except Exception:  # noqa: BLE001
                return
            if eid == EV_NONE:
                return
            if eid == EV_END_FILE:
                reason = _EF_EOF
                if data:
                    try:
                        reason = _mpv_event_end_file.from_address(data).reason
                    except Exception:  # noqa: BLE001
                        pass
                self._on_end_file(int(reason))
            elif eid == EV_FILE_LOADED:
                self._on_file_loaded()
            elif eid == EV_LOG_MESSAGE:
                self._on_log(data)
            elif eid == EV_SHUTDOWN:
                return

    def _on_log(self, data):
        """把 mpv 的 warn/error 日志变成 `error_occurred`（在线换源判据之一）。"""
        if not data:
            return
        try:
            m = _mpv_event_log_message.from_address(data)
            level = (m.level or b"").decode("utf-8", "replace")
            text = (m.text or b"").decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001
            return
        if not text or level not in ("error", "fatal", "warn"):
            return
        # AUD-028：`online_error()` 只代表**在线流**的错误；本地文件的解码告警
        # 不该写进这个字段（否则本地播放报错后在线诊断会看到串台信息）。
        if self._online_playing:
            self._online_err = text
        # 只把 error/fatal 往上抛；warn 常常是"cue 里没有封面"之类的噪声
        if level in ("error", "fatal"):
            self.error_occurred.emit(text)

    def _on_file_loaded(self):
        """源加载完成 → 补一次"起播 seek"（对应 Qt 后端 `_on_status(LoadedMedia)`）。"""
        pos = self._pending_seek_ms
        self._pending_seek_ms = None
        if pos and pos > 0:
            self.seek(pos)

    def _on_end_file(self, reason: int):
        """`end-file`：**只有 EOF 才算自然播完**（见文件头第 4 条）。

        这段是 Qt 后端 `_on_status` 那段"播完处理"的等价物，
        但少了 `_src_ready`/`_switch_ts` 那两道启发式护栏 —— mpv 直接告诉我们原因。

        AUD-035：`ERROR(4)` 不再静默丢弃 —— 没有更具体的错误日志时补一条通用错误，
        在线流同时走 `online_finished`，界面不会停在"播放中"。
        """
        if reason == _EF_ERROR:
            # AUD-035：`_on_log` 已给出具体错误时不再重复上报；否则补一条通用错误
            msg = self._online_err
            if not msg:
                msg = "播放失败（mpv end-file：ERROR）"
                if self._online_playing:
                    self._online_err = msg
                try:
                    self.error_occurred.emit(msg)
                except Exception:  # noqa: BLE001
                    pass
            if self._online_playing:
                self.stop()
                self.online_finished.emit()
                self.track_finished.emit()
            return
        if reason != _EF_EOF:
            return
        # §8.310：越界 seek 的**假 EOF**。HTTP 流只能顺序读，seek 到缓冲之外时 mpv 会
        # 钳到缓冲末尾 → 立刻 EOF。这时若按"自然播完"处理，就会顺手切下一首（用户报的
        # "点未缓冲区域直接跳到下一首"）。判据：seek 后 1s 内 EOF，且离真结尾还远。
        probe = self._seek_probe
        self._seek_probe = None
        # AUD-028：只在**在线播放**时走假 EOF 回退 —— 本地文件没有"重新拿 _online_url
        # 起播"这回事，否则异常时长/截断的本地曲目可能把上一首在线歌放回来。
        if (self._online_playing and probe is not None
                and (time.monotonic() - probe[0]) < 1.0):
            prev_pos, dur_before, target = int(probe[1] or 0), int(probe[2] or 0), int(probe[3] or 0)
            # 目标本身就在结尾（用户往后拖到末尾）→ 这是真播完，不许回退
            if (dur_before > 0 and prev_pos > 0 and prev_pos < dur_before - 2000
                    and target < dur_before - 2000):
                url = self._online_url
                if url and self.play_url(url, self._online_title or "",
                                         allow_local=os.path.isfile(url),
                                         artist=self._online_artist or "",
                                         start_ms=prev_pos):
                    return      # 回到 seek 前的位置继续放 ⇒ 当这次 EOF 没发生
        if self._online_playing:
            if self._online_loop:
                # §8.192 同款坑：`keep-open=no` ⇒ EOF 时在线源已卸下，`seek(0)` 是空操作。
                # 正常路径走不到这儿（`_on_tick` 已把 `loop-file` 设为 inf、mpv 自己循环），
                # 走到这儿说明属性没设上 —— 那就**重新加载同一个直链**回放。
                # （`allow_local` 按当前源是不是本地缓存文件判断：§项 I 缓存命中时
                #  `_online_url` 就是那个本地文件路径。）
                _url = self._online_url
                if _url and self.play_url(_url, self._online_title or "",
                                          allow_local=os.path.isfile(_url),
                                          artist=self._online_artist or ""):
                    return      # 重新开播了 ⇒ 不算"播完"，不发 online_finished
                self.stop()
                self.online_finished.emit()
                self.track_finished.emit()
                return
            self.stop()
            self.online_finished.emit()
            self.track_finished.emit()
            return
        rng = self._audio_range
        if rng and rng[1] is not None:
            # 区间循环本该由 ab-loop 完成、根本到不了 EOF；真到了就退回起点再放
            self.seek(int(rng[0] * 1000))
            self._set("pause", "no")
            return
        mode = getattr(self.playlist, "audio_loop_mode", "list")
        if mode == "one":
            # §8.192 单曲循环：**这里原先写的是 `seek(0)` + 解除暂停 —— 那是空操作**。
            # 本引擎起 mpv 时设了 `keep-open: no`（L385，为了让"播完"精确地表现为
            # `end-file(EOF)`，好让上层判断循环），代价是 EOF 那一刻文件已被卸下、
            # 播放器进入 idle：此时 `seek(0)` 无处可 seek，`pause=no` 也无处可放，
            # 于是"单曲循环"实测表现为**播完即停**（用户 2026-10-02 报的正是这个）。
            # 正常情况根本走不到这里 —— `_on_tick` 已经把这个文件的 `loop-file` 设成
            # `inf`，mpv 自己就循环了、压根不会发 EOF。能走到这儿说明属性没设上
            # （模式刚改/写入失败），那就用**重新加载同一项**来回放（本地源，不依赖网络）。
            idx = getattr(self.playlist, "current_audio_index", -1)
            if self.play_index(idx):
                return          # 重新开播了 ⇒ 不算"播完"，不发 track_finished
            self.stop()
        elif mode == "list":
            self.next()
        elif mode == "shuffle":
            self.shuffle()
        elif mode == "none":
            items = self.playlist.audio_playlist
            idx = self.playlist.current_audio_index
            if items and 0 <= idx < len(items) and idx + 1 < len(items):
                self.play_index(idx + 1)
            else:
                self.stop()
        else:      # once：单曲播放，播完停止
            self.stop()
        self.track_finished.emit()

    def _want_file_loop(self) -> bool:
        """§8.192：此刻**该不该让 mpv 把这个文件自己循环起来**（= 单曲循环）。

        为什么要让 mpv 自己循环、而不是"曲终再回放"：
        `keep-open: no` 决定了 EOF 那一刻文件已被卸下，上层拿着 `seek(0)` 是空操作
        （旧实现就栽在这里，"单曲循环"表现为"播完即停"）。交给 mpv 的 `loop-file`
        则根本不会到达 EOF —— 既没有那一下卸下/重载的缝隙（听感更连续），
        也不用再依赖"曲终回调"这条链路的时序。

        只认两种情况：
          · **在线流**：`set_online_loop(True)`（在线音乐窗的"单曲循环"）；但若正在**播放
            本地缓存文件**且用户也在主窗开了单曲循环，同样只循环这一个文件，语义一致。
          · **本地**：`playlist.audio_loop_mode == "one"`。
        A-B 区间循环（`ab-loop`）时不叠加文件循环 —— 两者一起开会让区间循环失效。
        """
        try:
            rng = self._audio_range
            if rng and rng[1] is not None:
                return False
            if self._online_playing:
                return bool(self._online_loop)
            return getattr(self.playlist, "audio_loop_mode", "") == "one"
        except Exception:  # noqa: BLE001
            return False

    def _sync_file_loop(self):
        """把 `_want_file_loop()` 的结果**在变化时**下发给 mpv（由 33ms 的 `_on_tick` 驱动）。

        放在 tick 而不是只放在"起播/改模式"那两个点上，是因为**改模式的入口有好几处**
        （主窗口循环按钮、在线音乐窗循环按钮、右键菜单…），与其到处记得通知引擎，
        不如在引擎里每拍自校一次：`_loop_file_applied` 记着上次下发的值，
        值没变就一个布尔比较（33ms 一次，开销可忽略）。
        """
        want = "inf" if self._want_file_loop() else "no"
        if want == self._loop_file_applied:
            return
        if self._set("loop-file", want):
            self._loop_file_applied = want

    def _on_tick(self):
        """33ms 定时器：抽事件 + 轮询位置/时长/播放态（见文件头第 1、3 条）。"""
        if self._closed or self._h is None:
            return
        self._drain_events()
        try:
            pos = self.position()
        except Exception:  # noqa: BLE001
            pos = 0
        if pos != self._last_pos and (pos or self._last_pos > 0):
            self._last_pos = pos
            self.position_changed.emit(int(pos))
        else:
            self._last_pos = pos
        dur = self.duration()
        if dur != self._last_dur:
            self._last_dur = dur
            self.duration_changed.emit(int(dur))
        playing = self._playing_now()
        if playing != self._playing:
            self._playing = playing
            self.state_changed.emit(bool(playing))
        # AUD-034：按播放态自适应轮询间隔（播放中 33ms，暂停/空闲 200ms）。
        # `_kick_tick()` 在起播/seek/恢复播放后会临时保持快拍，保证异步事件及时处理。
        try:
            fast = bool(playing) or time.monotonic() < self._fast_until
            interval = _TICK_MS if fast else _IDLE_TICK_MS
            if self._timer.interval() != interval:
                self._timer.setInterval(interval)
        except Exception:  # noqa: BLE001
            pass
        # §8.192：每拍自校一次"该不该文件循环"（值没变就是一个布尔比较）。
        # ⚠ 必须放在 tick 里：mpv 的 `loop-file` 按文件生效、换源后会被重置，
        #   而改模式的入口有好几处，靠"谁改谁通知引擎"迟早漏一个。
        self._sync_file_loop()
        # §8.166 顺带取一帧频谱 PCM：没有新音频时 `poll()` 自己返回 None（靠 pts_ns 去重），
        # 所以暂停/空闲时这里几乎不花钱。FFT 由 sink 那侧按显示率节流。
        if self._pcm_sink is not None and self._tap is not None:
            try:
                got = self._tap.poll()
                if got is not None:
                    self._pcm_sink(got[0], got[1])
            except Exception:  # noqa: BLE001
                pass

    # ================================================== 在线状态清理
    def _clear_online(self):
        # AUD-028：除播放态/曲名外，`_online_url/_online_err` 也必须清 ——
        # 否则"先播在线、再播本地"之后 `online_url()` 仍返回上一首在线直链：
        # 假 EOF 分支可能拿它重新起播，当前队列反查也会误匹配旧缓存文件。
        # 这里无条件清空（本地播放时这些字段本来就该是空），只在状态确有变化时发信号。
        had = bool(self._online_playing or getattr(self.playlist, "online_track_title", ""))
        self._online_playing = False
        self._online_title = ""
        self._online_artist = ""
        self._online_url = ""
        self._online_err = ""
        try:
            self.playlist.online_track_title = ""
        except Exception:  # noqa: BLE001
            pass
        if had:
            self.online_changed.emit()
