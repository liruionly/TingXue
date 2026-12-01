# -*- coding: utf-8 -*-
"""音频播放引擎（从 AVPlayer 的 `ZonePlayer` 抽出音频那一半）。

只做一件事：用 **QtMultimedia 的 QMediaPlayer** 播放**一条**音频——本地文件或在线直链，
并把播放状态、位置、时长、错误、在线流状态暴露给上层。

刻意保留的东西（都是踩过坑换来的，不要"顺手简化"）：
  1. **同一 URL 重设必须先把 source 清空**：QMediaPlayer 在出错态（InvalidMedia）下
     `setSource()` 传入与当前**相同**的 URL 会被静默忽略 → 表现为"换源后还是播不了"。
     详见 `play_url()` 注释。
  2. **`allow_local`**：本地音频缓存命中时走"在线流语义"（播完即停、曲名进 online_track_title）
     但数据源是本地文件，零网络。
  3. **区间循环**：`audio_start/audio_end` 支持"只播某一段并循环"（条目级参数，起播时读取）。
  4. **首次加载补 seek**：`setSource()` 后立刻 `setPosition()` 是无效的，必须等 LoadedMedia。

不做的事：视频、mpv、大屏输出、图片、多分区路由——这些在 AVPlayer 里，本项目不需要。

属性名刻意保持 `_audio_player`，因为 `core/list_meter.py`（频谱/电平数据源）按这个名字
绑 QAudioBufferOutput 取 PCM。
"""
import os
import time

from PySide6.QtCore import QObject, QUrl, Signal

from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QMediaDevices

# 换源后到"愿意相信 EndOfMedia"的最短时间（秒）。
# 见 `_on_status`：新源还没加载过就报"播完"，只可能是上一个源迟到的通知。
_STALE_END_FLOOR_S = 0.8
# AUD-038：新源已经 Loaded 后，仍可能在换源后短时间内收到旧源的 EndOfMedia。
# 这段时间内若位置离结尾还远，视为旧源迟到通知（超过该窗口则相信是真播完）。
_STALE_END_READY_S = 5.0


def _log_once(key, msg):
    """本模块的"只记一次"日志（§2026-09-23）。

    为什么非要有：本模块那个"监听设备变化"的 connect 原来被 `try/except: pass` 包着，
    **失败时一点痕迹都没有**，结果修复代码静默失效、谁也没发现。
    `utils` 延迟导入（本模块要保持"只管播放"、不绑上层依赖），导入失败就放弃日志。
    """
    try:
        from utils import log_once
        log_once(key, msg)
    except Exception:  # noqa: BLE001
        pass


def _dev_text(v) -> str:
    """设备标识 → `str`（并去掉首尾空白）。

    ⚠ 必须归一：`QAudioDevice.id()` 返回的是 **QByteArray**，而 `description()`
    返回 `str` —— 两者都可能被存进 `playlist.bind_audio_device_id`。
    不归一的话后面 `.strip()` 会直接抛
    `AttributeError: 'QByteArray' object has no attribute 'strip'`，
    而且那个 `.strip()` 写在 `try` **之外**，异常会从槽里抛出去
    （实测：`_on_audio_devices_changed` 整段因此中断，"不打扰手动选择"那条守卫
    看似成立了、其实是靠崩溃实现的）。
    """
    try:
        if isinstance(v, str):
            s = v
        elif isinstance(v, (bytes, bytearray)):
            s = bytes(v).decode("utf-8", "replace")
        else:
            s = bytes(v).decode("utf-8", "replace")   # QByteArray 支持 buffer 协议
    except Exception:  # noqa: BLE001
        s = str(v or "")
    return s.strip()


class AudioEngine(QObject):
    """单条音频的播放引擎（单分区）。

    信号：
      state_changed(bool)   —— 是否正在播放（图标/按钮据此刷新）
      position_changed(int) —— 播放位置(ms)
      duration_changed(int) —— 时长(ms)
      error_occurred(str)   —— 播放器错误（在线换源判据之一）
      track_finished()      —— 本地曲自然播完（上层/内部按循环模式处理后的通知）
      online_finished()     —— **在线流**自然播完（不含单曲循环那种引擎自己重播的情况）。

        §2026-09-23 为什么另开一条而不用 `track_finished`：在线音乐窗的收藏列表要
        "按主窗口循环模式接着播下一首"，但 `track_finished` 本地曲播完也会发 ——
        用户听完收藏里的一首后去主窗口放本地歌，本地歌播完就会被误当成"该续播收藏了"。
        这条只在"在线流真的放到结尾"时发，判据精确、不会误触发。
      online_changed()      —— 在线流开始/结束（曲名显示据此切换）
    """

    state_changed = Signal(bool)
    position_changed = Signal(int)
    duration_changed = Signal(int)
    error_occurred = Signal(str)
    track_finished = Signal()
    online_finished = Signal()
    online_changed = Signal()

    def __init__(self, playlist, parent=None):
        super().__init__(parent)
        self.playlist = playlist

        # ---------------- 播放器与输出 ----------------
        self._audio_player = QMediaPlayer(self)
        self._audio_output = QAudioOutput(self)
        self._audio_player.setAudioOutput(self._audio_output)
        self._audio_player.mediaStatusChanged.connect(self._on_status)
        self._audio_player.positionChanged.connect(self._on_position)
        self._audio_player.durationChanged.connect(self._on_duration)
        self._audio_player.errorOccurred.connect(self._on_error)
        self._audio_player.playbackStateChanged.connect(self._on_playback_state)
        try:
            self._audio_output.setVolume(max(0, min(100, playlist.audio_volume)) / 100.0)
        except Exception:  # noqa: BLE001
            pass
        # AUD-041：用户手选的设备被拔掉时临时回退默认；设备重新插上后据此恢复偏好。
        self._device_fell_back = False
        self._bind_audio_device()
        # 设备热插拔：启动时若音频设备未就绪（或默认设备是个禁用设备），QAudioOutput
        # 会绑死在那个无效设备上，之后插上耳机/音箱也不自动切。监听设备列表变化，
        # 在"用系统默认设备"模式下自动跟随新的默认输出。
        #
        # ⚠ **必须持有一个 QMediaDevices 实例再 connect**（§2026-09-23 修）：
        # `QMediaDevices.audioOutputsChanged` 从**类**上取到的是未绑定的 `Signal`
        # 描述符，它**没有 `.connect`** —— 写类级 connect 会抛
        # `AttributeError: 'Signal' object has no attribute 'connect'`。
        # 而这里原来把 connect 包在 `try/except: pass` 里，于是"连接失败"被**静默吞掉**：
        # 代码看着齐全、注释也写了，但处理函数**从来没被调用过一次**，bug 照旧。
        # 实测（`tests/_probe_audio_device.py` 的 A0/A1：类上 `hasattr(.connect) == False`、
        # 实例上为 True 且 emit 能命中）—— 那条断言留在回归里，防止将来有人改回类级写法。
        self._media_devices = QMediaDevices(self)
        try:
            self._media_devices.audioOutputsChanged.connect(self._on_audio_devices_changed)
        except Exception as e:  # noqa: BLE001
            # 仍然不抛（没有设备跟随不该拦住播放器启动），但**必须留下痕迹** ——
            # 静默失败正是这次要修的东西。
            _log_once("audio_engine.devices_changed_connect",
                      f"[音频设备] 监听设备变化失败，插拔耳机不会自动切换输出：{e!r}")

        # ---------------- 播放区间 / 待定位 ----------------
        self._audio_range = None            # (start, end|None) 秒
        self._pending_audio_start = None    # ms，等 LoadedMedia 后补 seek
        # §8.310：(seek 时刻, seek 前位置, seek 前时长) —— 识别"越界 seek 的假 EOF"
        self._seek_probe = None

        # ---------------- 单播放流保障 ----------------
        # 本程序是**单流播放器**：任何时刻只允许一首在响。这两个状态是为此加的：
        #   `_src_ready`    —— 本次换源是否已经真正加载过（用来识别"上一个源迟到的播完通知"）
        #   `_switch_ts`    —— 换源时刻，配合 `_STALE_END_FLOOR_S` 兜住极端情况
        # 背景：Qt FFmpeg 后端 `stop()` 是异步的，`setSource()` 换文件时旧解码器
        # 可能还在出声 → 听感就是"两个歌曲同时播放"。所以换源一律先彻底断开旧源
        # （见 `_detach_source()`）。
        self._src_ready = False
        self._switch_ts = 0.0

        # ---------------- 在线流状态 ----------------
        self._online_playing = False
        self._online_url = ""
        self._online_err = ""
        self._online_loop = False           # 单曲循环（在线流播完是否重播）
        self._online_title = ""
        self._online_artist = ""            # §8.158：在线曲目的歌手（信息区显示"文件名 - 歌手"用）

    # ================================================== 设备
    def _find_output_device(self, want):
        """按 id/description 找设备；找不到返回 None。AUD-041 的统一查表入口。"""
        for d in QMediaDevices.audioOutputs():
            if _dev_text(d.id()) == want or d.description() == want:
                return d
        return None

    def _use_default_output(self, why=""):
        """回退系统默认输出并记一次日志；返回是否回退成功。AUD-041。"""
        out = QMediaDevices.defaultAudioOutput()
        if out and not out.isNull():
            try:
                self._audio_output.setDevice(out)
                if why:
                    _log_once("audio_engine.device_fallback",
                              f"[音频设备] 已选设备不可用，临时回退默认输出：{why}")
                return True
            except Exception as e:  # noqa: BLE001
                _log_once("audio_engine.device_fallback_fail",
                          f"[音频设备] 回退默认输出失败：{e!r}")
        return False

    def _bind_audio_device(self):
        """按 playlist.bind_audio_device_id 选输出设备（空/找不到则用系统默认）"""
        want = _dev_text(getattr(self.playlist, "bind_audio_device_id", ""))
        if not want:
            return
        try:
            dev = self._find_output_device(want)
            if dev is not None:
                self._audio_output.setDevice(dev)
                return
            # AUD-041：启动时保存的设备已不存在（换了机器/拔了设备）→ 回退默认，
            # 不能继续绑在已移除的设备上（否则全程无声）。
            if self._use_default_output(want):
                self._device_fell_back = True
        except Exception:  # noqa: BLE001
            pass

    def _on_audio_devices_changed(self):
        """音频设备列表变化（插入/拔出耳机、HDMI 热插拔等）。

        只在"用系统默认设备"模式下跟随——用户手动选过设备的不打扰。
        启动时没设备 → 插上设备后这里重新绑默认，解决"打包到别的电脑没声音"。

        AUD-041：用户手选的设备被拔掉后回退默认；该设备重新出现时再恢复用户选择
        （`_device_fell_back` 记录"当前默认只是临时回退"）。

        ⚠ 本方法全程不能让它抛出去：它是**信号槽**，抛异常只会打到控制台
        （打包成无控制台程序就彻底看不见），并且会跳过后面所有逻辑。
        所以 `.strip()` 那条（超容易踩 `QByteArray`）也放进 try 里。
        """
        try:
            want = _dev_text(getattr(self.playlist, "bind_audio_device_id", ""))
            if want:
                dev = self._find_output_device(want)
                if dev is not None:
                    # 设备仍在：不打扰用户当前选择；但若是拔掉后临时回退过，
                    # 现在设备回来了就顺手恢复偏好。
                    if self._device_fell_back:
                        self._audio_output.setDevice(dev)
                        self._device_fell_back = False
                        _log_once("audio_engine.device_restore",
                                  "[音频设备] 已选设备重新可用，恢复该输出")
                    return
                if self._use_default_output(want):
                    self._device_fell_back = True
                return
            dev = QMediaDevices.defaultAudioOutput()
            if dev and not dev.isNull():
                self._audio_output.setDevice(dev)
        except Exception as e:  # noqa: BLE001
            _log_once("audio_engine.devices_changed",
                      f"[音频设备] 跟随默认输出失败（插拔耳机可能不自动切换）：{e!r}")

    def set_audio_device(self, device_id: str):
        """切换输出设备（""=默认）

        传进来的可能是 `QAudioDevice.id()`（**QByteArray**）或 `description()`（str），
        统一归一成 str 再存 —— 否则后面 `.strip()` 会炸（见 `_dev_text`）。
        """
        want = _dev_text(device_id)
        self.playlist.bind_audio_device_id = want
        try:
            if not want:
                self._audio_output.setDevice(QMediaDevices.defaultAudioOutput())
                self._device_fell_back = False
                return
            dev = self._find_output_device(want)
            if dev is not None:
                self._audio_output.setDevice(dev)
                self._device_fell_back = False
                return
            # AUD-041：选了一个当前不存在的设备 → 回退默认并保留偏好，等它出现再恢复。
            if self._use_default_output(want):
                self._device_fell_back = True
        except Exception as e:  # noqa: BLE001
            _log_once("audio_engine.set_device",
                      f"[音频设备] 切换输出设备失败：{e!r}")

    # ================================================== 音量
    def _effective_volume(self):
        """实际音量：item 级优先（绝对值），否则分区总音量"""
        item = self.playlist.current_audio
        if item is not None:
            v = getattr(item, "audio_volume", None)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return int(v)
        return int(self.playlist.audio_volume)

    def _apply_volume(self):
        """把当前有效音量写给输出 —— **尊重静音标志**。

        §2026-09-21 代码审查修复：原来这里直接写 `_effective_volume()`，完全不看
        `playlist.audio_mute`。于是"点了静音之后"，只要再拖一次音量滑块、换一首歌、
        或在在线面板调一次音量（四处都会调本方法），**声音就重新出来了**，而界面仍
        显示静音图标 —— 听感与 UI 相反，再点静音按钮又会把"已在出声"切成静音。
        """
        if self.playlist.audio_mute:
            vol = 0.0
        else:
            vol = max(0, min(100, self._effective_volume())) / 100.0
        try:
            self._audio_output.setVolume(vol)
        except Exception:  # noqa: BLE001
            pass

    def set_volume(self, value: int):
        """改**总音量**（滑块/滚轮走这里；不改 item 级设置）"""
        self.playlist.set_volume(value)
        self._apply_volume()

    def set_mute(self, on: bool):
        self.playlist.audio_mute = bool(on)
        self._apply_volume()        # 静音的写盘与"非静音"的恢复走同一条通路

    def set_balance(self, value: float):
        """§8.202 左右声道平衡 —— Qt 后端**做不到**（`QAudioSink` 不暴露声道平衡）。

        与 `apply_eq` 同一个取向：接口保留、空实现，调用方不用特判后端
        （默认后端是 mpv，这条只在用户手动切到 qt 时走到）。
        """
        return None

    # ================================================== 均衡器（§8.169）
    def eq_supported(self) -> bool:
        """Qt 后端**没有** EQ 能力（`QMediaPlayer` 不暴露任何滤镜接口）。

        为什么明知没有还留这个方法：两个后端的**公开接口必须逐一对等**，
        否则"换个后端就 AttributeError"只会漏到运行期
        （`tests/_probe_mpv_engine.py` 里有专门的接口对等断言盯着这条）。
        UI 侧据此把 EQ 按钮置灰 + 给提示，而不是让用户点了没反应。
        """
        return False

    def apply_eq(self, gains=None, enabled=None, balance=None) -> bool:
        """Qt 后端不支持 EQ / 声道平衡 —— 空实现，恒返回 False（调用方不用特判后端）。

        `balance` 只是接口对等（与 `mpv_engine.apply_eq` 同签名），本后端做不到，
        真正的空实现在 `set_balance`。
        """
        return False

    # ================================================== 单播放流：换源
    def _detach_source(self):
        """**彻底断开当前源**，为换源做准备。

        为什么不能只 `stop()`：Qt FFmpeg 后端的 `stop()` 是异步的，紧接着
        `setSource(新文件)` 时旧解码器可能还没释放、仍在往输出推音频 ——
        用户听到的就是**两首歌同时在放**。显式把 source 置空，能强制后端
        走完整的卸载流程（这套"先清空再设"的做法在本项目里早已被
        `play_url()` 的同 URL 分支验证过是有效的）。
        """
        try:
            self._audio_player.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._audio_player.setSource(QUrl())
        except Exception:  # noqa: BLE001
            pass
        self._src_ready = False
        self._switch_ts = time.monotonic()
        # AUD-040：换源入口统一作废旧 seek 快照
        self._seek_probe = None

    # ================================================== 播放（本地）
    def play_file(self, file_path: str) -> bool:
        """播放本地音频文件（区间/音量按 item 级设置走）"""
        if not file_path or not os.path.exists(file_path):
            return False
        self._detach_source()
        self._clear_online()
        item = self.playlist.current_audio
        self._apply_volume()
        # 区间：item 级条目参数（起播时读取）
        start, end = 0.0, None
        if item is not None:
            start = max(0.0, float(getattr(item, "audio_start", 0.0) or 0.0))
            e = getattr(item, "audio_end", None)
            end = float(e) if e is not None else None
        self._audio_range = (start, end) if end is not None else (start, None)
        self._pending_audio_start = int(start * 1000) if start > 0 else None
        self._audio_player.setSource(QUrl.fromLocalFile(file_path))
        self._audio_player.play()
        # 源已在缓存时立即生效；首次加载由 LoadedMedia 补 seek
        if start > 0:
            try:
                self._audio_player.setPosition(int(start * 1000))
            except Exception:  # noqa: BLE001
                pass
        return True

    def play_index(self, index: int) -> bool:
        """按列表下标播放"""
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
        """播放在线直链；`allow_local=True` 时也接受**本地文件路径**（缓存命中）。

        返回 True 表示已发起播放。

        **同一 URL 必须先清空 source**：QMediaPlayer 在出错态（InvalidMedia）下
        `setSource()` 传入与当前相同的 URL 会被直接忽略（实测：坏链首播 InvalidMedia →
        再 setSource(同一 URL) 仍是 InvalidMedia/dur=0；而 `setSource(QUrl())` 清空后
        设同一可用链立即 BufferingMedia/218017ms）。换源重试若拿回同一条链，不清空就是
        **空操作**，表现为"永远播不了"。

        §2026-09-20 单播放流：现在**无论 URL 是否相同都先 `_detach_source()`**。
        原先只在"同 URL"时才清空，而"本地文件 → 在线直链"这类不同 URL 的切换是直接
        `setSource(新链)`，旧解码器可能还在出声 → 听到两首歌一起放。
        """
        local = bool(allow_local) and bool(url) and os.path.isfile(url)
        if not local and not (url or "").startswith(("http://", "https://")):
            return False
        new_src = QUrl.fromLocalFile(url) if local else QUrl(url)
        self._detach_source()
        self._audio_range = None
        self._pending_audio_start = None
        # §8.310：起播后补 seek（缓存切本地源时保持进度），LoadedMedia 时消费
        if int(start_ms or 0) > 0:
            self._pending_audio_start = int(start_ms)
        self._apply_volume()
        self._online_title = title or ""
        self._online_artist = artist or ""      # §8.158：信息区显示"文件名 - 歌手"
        self.playlist.online_track_title = title or ""
        self._online_playing = True
        self._online_url = url
        self._online_err = ""
        self._audio_player.setSource(new_src)
        self._audio_player.play()
        self.online_changed.emit()
        return True

    # ================================================== 播放控制
    def play(self):
        """播放/续播：暂停后从暂停点续播（不重设 source）；否则播当前曲"""
        st = self._audio_player.playbackState()
        src = self._audio_player.source()
        if st == QMediaPlayer.PausedState and src.isValid():
            self._audio_player.play()
            return
        item = self.playlist.current_audio
        if item is None and self.playlist.audio_playlist:
            self.playlist.current_audio_index = 0
            self.playlist.current_changed.emit(0)
            item = self.playlist.current_audio
        if item and item.file_path and os.path.exists(item.file_path):
            # 同曲停止态：源仍在 → 直接 play（stop 已归零位置）
            if (st == QMediaPlayer.StoppedState and src.isValid()
                    and src == QUrl.fromLocalFile(item.file_path)):
                self._audio_player.play()
                return
            self.play_file(item.file_path)
        else:
            self._audio_player.play()

    def pause(self):
        self._audio_player.pause()

    def play_pause(self):
        if self._audio_player.playbackState() == QMediaPlayer.PlayingState:
            self._audio_player.pause()
        else:
            self.play()

    def stop(self):
        self._audio_player.stop()
        self._audio_range = None
        self._pending_audio_start = None
        self._clear_online()
        # §2026-09-21 代码审查修复：停止时把"源已就绪"标记复位，并刷新换源时间戳。
        # 为什么必须做：`_on_status` 里那条"迟到 EndOfMedia"的护栏判据是
        # `not _src_ready and 距今 < 0.8s`，而 `_src_ready` 原来只在 `_detach_source()`
        # 里复位 —— 用户**按停止**（不换源）时它仍是 True，护栏失效 →
        # 后端异步送来的"播完"会被当成真的播完，自动 `next()` 切下一首，
        # 表现就是"按了停止，过一会儿自己又响了/自己跳曲"。
        self._src_ready = False
        self._switch_ts = time.monotonic()
        self._seek_probe = None

    def stop_local(self):
        """只停**本地**播放：正在播在线流时**什么都不做**。返回是否真的执行了停止。

        §2026-09-23（用户："增加本地列表为什么会中断收藏列表播放？"）：
        `stop()` 会 `_clear_online()`，把在线流一并打死。而"切换/新增**本地**列表"这件事
        与在线流毫无关系 —— 在线流压根不属于任何本地列表。原来那两处 UI 都直接调
        `stop()`，于是用户一边听在线收藏、一边新建一个本地列表，音乐就断了
        （实测调用栈：`new_list → PlaylistBook.set_active → Playlist.load → changed →
        _on_list_changed → stop()`，以及 `active_changed → _on_list_switched → stop()`）。

        所以把"停本地播放"独立出来：需要在线流继续响的地方一律调它。在线流的停止
        只有两个合法来源 —— 在线音乐窗的「停止」按钮、以及退出程序（两者都走 `stop()`）。
        """
        if self._online_playing:
            return False
        self.stop()
        return True

    def release_file(self, file_path: str) -> bool:
        """若引擎当前正**持有** `file_path`，就停播并**彻底断开源**，把文件句柄还给系统。

        为什么删文件前必须做这一步（§2026-09-21 用户报"正在播放的曲子右键删不掉、报占用"）：
        Windows 下 QMediaPlayer 仍把该文件当 source 时，`os.remove` 会直接
        `PermissionError [WinError 32]`（"另一个程序正在使用此文件"）。而**单纯
        `stop()` 并不够** —— 它只改播放状态，source 还挂在解码器上（本项目换源时早就
        踩过这个坑：`stop()` 是异步的，必须 `setSource(QUrl())` 才真正卸载，见
        `_detach_source()`）。

        只在"当前源就是这个文件"时动手：正在播在线直链 / 别的本地曲时不去打扰它。
        返回 True = 确实停并释放了（调用方据此知道句柄回收是异步的、可能要稍等一会）。
        """
        hit = False
        if file_path:
            try:
                src = self._audio_player.source()
                if src.isValid() and src.isLocalFile():
                    hit = (os.path.normcase(os.path.abspath(src.toLocalFile()))
                           == os.path.normcase(os.path.abspath(file_path)))
            except Exception:  # noqa: BLE001
                hit = False
        if not hit:
            return False
        try:
            self.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._detach_source()
        except Exception:  # noqa: BLE001
            pass
        return True

    def seek(self, position_ms: int):
        # §8.310：记下 seek 前的位置/时长 + 目标位置，供 `_on_status(EndOfMedia)` 识别假 EOF
        try:
            self._seek_probe = (time.monotonic(), self.position(), self.duration(),
                                int(position_ms))
        except Exception:  # noqa: BLE001
            self._seek_probe = None
        try:
            self._audio_player.setPosition(int(position_ms))
        except Exception:  # noqa: BLE001
            pass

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
        """随机播一首（避开刚播完的那首）"""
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
    def is_playing(self) -> bool:
        return self._audio_player.playbackState() == QMediaPlayer.PlayingState

    def is_stopped(self) -> bool:
        """是否处于 **Stopped** 态（停止，或尚未加载源）；暂停不算停止。

        AUD-037：Qt 的 `stop()` 只改播放状态、不卸载源，`duration()` 仍返回上一首的
        时长。上层（`main._play_queue_idle/_detach_play_queue`）原先用
        "`not is_playing() and duration() <= 0`" 判断空闲，于是停止后永远判不空闲、
        影子队列无法回收。改为直接问播放器状态。
        """
        try:
            return self._audio_player.playbackState() == QMediaPlayer.StoppedState
        except Exception:  # noqa: BLE001
            return True

    def position(self) -> int:
        try:
            return int(self._audio_player.position() or 0)
        except Exception:  # noqa: BLE001
            return 0

    def duration(self) -> int:
        try:
            return int(self._audio_player.duration() or 0)
        except Exception:  # noqa: BLE001
            return 0

    def is_online_playing(self) -> bool:
        return bool(self._online_playing)

    def buffer_end_ms(self):
        """§8.310：可 seek 到的最远位置（语义与 mpv 后端**完全一致**）：

        `None` = 在线流但读不到缓冲信息（不画、不钳）；`< 0` = 无需限制（本地/已整首
        缓存）；`>= 0` = 已缓冲到的绝对毫秒。

        Qt 只有 `bufferProgress`（整首百分比，按网络缓冲估算），精度不如 mpv 的
        `demuxer-cache-time`，所以只在它给出 1~99 之间时才敢用它钳制；0/100 视为未知
        （0 往往是"刚开始还没算"，100 是"整首已就绪"）。
        """
        if not self._online_playing:
            return -1
        if self._online_url and os.path.isfile(self._online_url):
            return -1
        try:
            prog = int(self._audio_player.bufferProgress() or 0)
            dur = self.duration()
        except Exception:  # noqa: BLE001
            return None
        if prog <= 0 or dur <= 0:
            return None
        if prog >= 100:
            return -1
        return int(dur * prog / 100.0)

    def online_title(self) -> str:
        return self._online_title

    def online_artist(self) -> str:
        """§8.158：当前在线曲目的歌手（信息区显示"文件名 - 歌手"用；没有就是空串）。"""
        return self._online_artist

    def online_url(self) -> str:
        return self._online_url

    def online_error(self) -> str:
        return self._online_err

    def set_online_loop(self, on: bool):
        self._online_loop = bool(on)

    def online_state(self) -> dict:
        """起播校验快照：仅看 playbackState 会误判（网络流出错时 Qt 也可能短暂给
        PlayingState）；可靠判据是 dur>0 或 pos>0（真的拿到流并出声）。"""
        try:
            playing = self._audio_player.playbackState() == QMediaPlayer.PlayingState
            st = self._audio_player.mediaStatus()
        except Exception:  # noqa: BLE001
            playing, st = False, None
        invalid = False
        try:
            invalid = (st == QMediaPlayer.InvalidMedia)
        except Exception:  # noqa: BLE001
            pass
        return {"playing": playing, "dur": self.duration(), "pos": self.position(),
                "err": self._online_err, "media_status": st, "invalid": invalid,
                "url": self._online_url}

    # ================================================== 内部回调
    def _clear_online(self):
        # AUD-039：与 mpv 后端同构 —— URL/错误字段也要清，否则本地播放后
        # `online_url()`/`online_error()` 仍返回上一首在线流的信息。
        had = bool(self._online_playing or self.playlist.online_track_title)
        self._online_playing = False
        self._online_title = ""
        self._online_artist = ""
        self._online_url = ""
        self._online_err = ""
        self.playlist.online_track_title = ""
        if had:
            self.online_changed.emit()

    def _on_playback_state(self, state):
        self.state_changed.emit(state == QMediaPlayer.PlayingState)

    def _on_position(self, pos_ms: int):
        self.position_changed.emit(int(pos_ms or 0))
        # 区间循环：播到区间末尾回到区间起点
        rng = self._audio_range
        if rng and rng[1] is not None and pos_ms >= rng[1] * 1000:
            try:
                self._audio_player.setPosition(int(rng[0] * 1000))
            except Exception:  # noqa: BLE001
                pass

    def _on_duration(self, dur_ms: int):
        self.duration_changed.emit(int(dur_ms or 0))

    def _on_error(self, err, errstr):
        """错误回调：在线流换源判据之一（旧实现不接此信号会"静默 InvalidMedia"）。

        AUD-039：只有**在线播放**时的错误才写进 `_online_err`；本地文件出错不能污染
        在线诊断字段（否则播完在线再播本地出错，`online_error()` 会串台）。
        """
        try:
            text = str(errstr or err or "") or "播放器错误"
        except Exception:  # noqa: BLE001
            text = "播放器错误"
        if self._online_playing:
            self._online_err = text
        self.error_occurred.emit(text)

    def _on_status(self, status):
        """源加载完成补 seek；播完按循环模式/在线语义处理。

        §2026-09-20 单播放流护栏见下面 `EndOfMedia` 分支的注释。
        """
        # 记录"本次换的源真的加载起来了" —— 判断后面那个 EndOfMedia 属不属于当前源
        if status in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia,
                      QMediaPlayer.BufferingMedia):
            self._src_ready = True
        # 首次加载时 setSource 后立即 seek 无效 → 等 LoadedMedia 再补
        if status == QMediaPlayer.LoadedMedia and self._pending_audio_start is not None:
            pos = self._pending_audio_start
            self._pending_audio_start = None
            try:
                self._audio_player.setPosition(pos)
            except Exception:  # noqa: BLE001
                pass
            return
        if status != QMediaPlayer.EndOfMedia:
            return
        # **单播放流护栏**：刚换过源、新源还没加载起来，却收到"播完" —— 这条通知
        # 只可能来自**上一个源**（后端异步卸载时迟到的）。此时若照常切下一首，
        # 就会出现"重复起播/跳曲"，极端情况下新旧两首一起响。
        # 判据用"新源是否加载过"为主、"换源后已过多久"为辅（兜住极短音频的边缘情况）。
        if not self._src_ready and (time.monotonic() - self._switch_ts) < _STALE_END_FLOOR_S:
            return
        # AUD-038：新源先加载完成（`_src_ready=True`）时，旧源迟到的 EndOfMedia 仍会穿透。
        # 追加"位置离真结尾还远 + 刚换源不久"判据：真播完时 position 必然接近 duration；
        # 若当前源才起播几秒、位置还在开头，只可能是旧源留下的通知。直播流（dur<=0）跳过。
        try:
            _dur, _pos = self.duration(), self.position()
        except Exception:  # noqa: BLE001
            _dur, _pos = 0, 0
        if (_dur > 0 and _pos < _dur - 2000
                and (time.monotonic() - self._switch_ts) < _STALE_END_READY_S):
            return
        # §8.310：越界 seek 的**假 EOF** —— Qt 后端在只能顺序读的流上也会"seek 到缓冲
        # 末尾就报播完"。判据：seek 后 1s 内、且离真结尾还远 → 回到 seek 前的位置继续放，
        # 不当作播完（与 mpv 后端 `_on_end_file` 同一口径）。
        probe = self._seek_probe
        self._seek_probe = None
        if probe is not None and (time.monotonic() - probe[0]) < 1.0:
            prev_pos, dur_before = int(probe[1] or 0), int(probe[2] or 0)
            target = int(probe[3] or 0)
            if (self._online_playing and dur_before > 0 and prev_pos > 0
                    and prev_pos < dur_before - 2000 and target < dur_before - 2000):
                url = self._online_url
                if url and self.play_url(url, self._online_title or "",
                                         allow_local=os.path.isfile(url),
                                         artist=self._online_artist or "",
                                         start_ms=prev_pos):
                    return
        # 在线流（含本地缓存扮演的"在线流"）：播完即停，不进列表循环
        if self._online_playing:
            if self._online_loop:
                try:
                    self._audio_player.setPosition(0)
                    self._audio_player.play()
                except Exception:  # noqa: BLE001
                    pass
                return
            self._audio_player.stop()
            self._clear_online()
            # §2026-09-23：在线流真的放到结尾了（收藏列表据此按主窗口循环模式续播）。
            # 顺序要紧：先 `_clear_online()` 再发信号 —— 槽里若去查 `is_online_playing()`
            # 必须已经看到"停了"，否则会把刚放完的这首当成还在播。
            self.online_finished.emit()
            self.track_finished.emit()
            return
        # 区间播放：回区间起点循环，不切下一首
        rng = self._audio_range
        if rng and rng[1] is not None:
            try:
                self._audio_player.setPosition(int(rng[0] * 1000))
            except Exception:  # noqa: BLE001
                pass
            self._audio_player.play()
            return
        # 按循环模式决定
        mode = getattr(self.playlist, "audio_loop_mode", "list")
        if mode == "one":
            # 单曲循环：**必须先 seek 回 0 再播**。直接 `play()` 时后端可能仍停在末尾，
            # 于是立刻又报一次 EndOfMedia → 反复起播，听感像"卡着/叠着响"。
            # （对照：上面在线流的单曲循环分支一直是 setPosition(0) 再 play，这里原先漏了。）
            try:
                self._audio_player.setPosition(0)
            except Exception:  # noqa: BLE001
                pass
            self._audio_player.play()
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
                self._audio_player.stop()
        else:      # once：单曲播放，播完停止
            self._audio_player.stop()
        self.track_finished.emit()
