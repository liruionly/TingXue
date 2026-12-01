# -*- coding: utf-8 -*-
"""Windows 系统媒体控件（SMTC）集成。

作用：把「听雪」注册成系统级媒体会话 —— 锁屏、音量键弹层、耳机线控、蓝牙耳机
上一首/下一首都能控制播放；系统媒体面板也能看到曲名/歌手/进度。

实现走 WinRT：
    winrt.windows.media.interop.get_for_window(hwnd) → SystemMediaTransportControls
依赖 PyWinRT 的四个小包（winrt-runtime / winrt-Windows.Media /
winrt-Windows.Media.Interop / winrt-Windows.Foundation 等）。任一缺失时本模块
自动降级为不可用，绝不影响播放。

线程：按钮回调由 WinRT 线程触发，这里只发 Qt 信号（自动排队回主线程），
真正的播放操作仍在主线程执行。
"""
import datetime
import sys

from PySide6.QtCore import QObject, Signal

_AVAILABLE = False
_IMPORT_ERROR = ""

if sys.platform == "win32":
    try:
        from winrt.windows.media import (
            MediaPlaybackStatus, MediaPlaybackType,
            SystemMediaTransportControlsButton as _Button,
            SystemMediaTransportControlsTimelineProperties as _Timeline,
        )
        from winrt.windows.media.interop import get_for_window as _get_for_window
        _AVAILABLE = True
    except Exception as e:  # noqa: BLE001
        _IMPORT_ERROR = repr(e)

_BUTTONS = {}
if _AVAILABLE:
    _BUTTONS = {
        _Button.PLAY: "play",
        _Button.PAUSE: "pause",
        _Button.NEXT: "next",
        _Button.PREVIOUS: "previous",
        _Button.STOP: "stop",
    }


def _stream_ref(png: bytes):
    """PNG 字节 → SMTC 缩略图用的 RandomAccessStreamReference。

    只在**换歌/封面变化**时调用一次；内部跑一个极短的 asyncio 循环等
    `DataWriter.store_async()` 完成（实测几毫秒）。
    """
    import asyncio

    from winrt.windows.storage.streams import (
        DataWriter, InMemoryRandomAccessStream, RandomAccessStreamReference,
    )

    async def _build():
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream.get_output_stream_at(0))
        writer.write_bytes(png)
        await writer.store_async()
        writer.detach_stream()
        stream.seek(0)
        return RandomAccessStreamReference.create_from_stream(stream)

    return asyncio.run(_build())


def available() -> bool:
    """当前环境能否使用 SMTC（非 Windows / 缺 winrt 包时为 False）。"""
    return _AVAILABLE


def import_error() -> str:
    """不可用时的原因（写日志用）。"""
    return _IMPORT_ERROR


class WindowsSmtc(QObject):
    """一个窗口一条系统媒体会话；生命周期跟随主窗口。"""

    # 系统按钮 → "play"/"pause"/"next"/"previous"/"stop"
    button_pressed = Signal(str)
    # 系统面板拖进度 → 目标秒数
    seek_requested = Signal(float)

    def __init__(self, hwnd: int, parent=None):
        super().__init__(parent)
        self._smtc = None
        self._error = ""
        self._meta_key = None
        self._cover_key = None
        self._state = None
        self._last_pos = -1000.0
        self._last_dur = -1.0
        if not _AVAILABLE:
            return
        try:
            smtc = _get_for_window(int(hwnd))
            smtc.is_enabled = True
            smtc.is_play_enabled = True
            smtc.is_pause_enabled = True
            smtc.is_next_enabled = True
            smtc.is_previous_enabled = True
            smtc.is_stop_enabled = True
            smtc.playback_status = MediaPlaybackStatus.STOPPED
            smtc.add_button_pressed(self._on_button)
            smtc.add_playback_position_change_requested(self._on_seek)
            self._smtc = smtc
        except Exception as e:  # noqa: BLE001
            self._error = repr(e)
            self._smtc = None

    # ---------------------------------------------------------------- 回调
    def is_ready(self) -> bool:
        return self._smtc is not None

    def error(self) -> str:
        return self._error

    def _on_button(self, _sender=None, args=None):
        try:
            name = _BUTTONS.get(args.button) if args is not None else None
        except Exception:  # noqa: BLE001
            name = None
        if name:
            self.button_pressed.emit(name)

    def _on_seek(self, _sender=None, args=None):
        try:
            td = args.requested_playback_position
            sec = float(td.total_seconds())
        except Exception:  # noqa: BLE001
            return
        if sec >= 0:
            self.seek_requested.emit(sec)

    # ---------------------------------------------------------------- 状态
    def update(self, title: str, artist: str, album: str, playing: bool,
               position_s: float, duration_s: float, has_track: bool = True,
               cover_png: bytes = None, cover_key=None):
        """主线程 5Hz/1Hz 调进来；内部按变化去重，只有变时才碰 WinRT。"""
        if self._smtc is None:
            return
        title = str(title or "")
        artist = str(artist or "")
        album = str(album or "")
        if not has_track or not title:
            title = artist = album = ""
            cover_png = None
            cover_key = None
        key = (title, artist, album)
        cover_changed = cover_key != self._cover_key
        if key != self._meta_key or cover_changed:
            self._meta_key = key
            self._cover_key = cover_key
            try:
                upd = self._smtc.display_updater
                upd.type = MediaPlaybackType.MUSIC
                music = upd.music_properties
                music.title = title
                music.artist = artist
                music.album_title = album
                if cover_changed:
                    try:
                        upd.thumbnail = _stream_ref(cover_png) if cover_png else None
                    except Exception:  # noqa: BLE001
                        pass
                upd.update()
            except Exception:  # noqa: BLE001
                pass

        state = (bool(playing), bool(title))
        if state != self._state:
            self._state = state
            try:
                if not title:
                    self._smtc.playback_status = MediaPlaybackStatus.STOPPED
                elif playing:
                    self._smtc.playback_status = MediaPlaybackStatus.PLAYING
                else:
                    self._smtc.playback_status = MediaPlaybackStatus.PAUSED
            except Exception:  # noqa: BLE001
                pass

        # 进度：位置每变 1 秒或时长变化才更新（系统面板本身也只按秒显示）
        try:
            pos = max(0.0, float(position_s or 0))
            dur = max(0.0, float(duration_s or 0))
        except Exception:  # noqa: BLE001
            return
        if not title or dur <= 0:
            return
        if abs(dur - self._last_dur) < 0.5 and abs(pos - self._last_pos) < 1.0:
            return
        self._last_pos = pos
        self._last_dur = dur
        try:
            tl = _Timeline()
            tl.start_time = datetime.timedelta(0)
            tl.end_time = datetime.timedelta(seconds=dur)
            tl.position = datetime.timedelta(seconds=min(pos, dur))
            tl.min_seek_time = datetime.timedelta(0)
            tl.max_seek_time = datetime.timedelta(seconds=dur)
            self._smtc.update_timeline_properties(tl)
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        """窗口关闭：撤掉会话，避免系统面板留一条“幽灵”媒体。"""
        smtc, self._smtc = self._smtc, None
        if smtc is None:
            return
        try:
            smtc.remove_button_pressed(self._on_button)
            smtc.remove_playback_position_change_requested(self._on_seek)
        except Exception:  # noqa: BLE001
            pass
        try:
            smtc.is_enabled = False
            smtc.playback_status = MediaPlaybackStatus.CLOSED
        except Exception:  # noqa: BLE001
            pass
