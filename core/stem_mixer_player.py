# -*- coding: utf-8 -*-
"""音频工作台的试听器：每轨一个 QMediaPlayer + QAudioOutput。

· 支持 1~4 轨，各自独立增益/静音；
· 每轨按「时间线位置 + 源内起止」映射播放位置，到裁剪末端自动停；
· 100ms 时钟负责进度、等待启动与漂移校正；试听是近似同步，导出才是采样级精确。
"""
from PySide6.QtCore import QElapsedTimer, QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

MAX_DRIFT = 0.12


class MultiTrackPlayer(QObject):
    ready = Signal(float)                 # 总时长就绪（秒）
    error = Signal(str)
    state_changed = Signal(bool)
    position_changed = Signal(int)        # 时间线绝对位置（毫秒）
    duration_changed = Signal(int)        # 时间线总长（毫秒）
    track_duration = Signal(str, float)   # uid, 秒

    def __init__(self, parent=None):
        super().__init__(parent)
        self._p = {}
        self._out = {}
        self._st = {}
        self._range = None
        self._last_abs = 0.0
        self._anchor_abs = 0.0
        self._timeline_total = 0.0
        self._settle_ticks = 0
        self._clock = QElapsedTimer()
        self._clock.start()
        self._volume = 1.0
        self._tick = QTimer(self)
        self._tick.setInterval(100)
        self._tick.timeout.connect(self._on_tick)

    # ---------- 音轨结构 ----------
    def _make(self, uid):
        player = QMediaPlayer(self)
        out = QAudioOutput(self)
        player.setAudioOutput(out)
        player.playbackStateChanged.connect(self._on_state)
        player.errorOccurred.connect(
            lambda _e, msg, u=uid: self.error.emit(f"{u[:4]}: {str(msg)[:150]}"))
        player.durationChanged.connect(
            lambda ms, u=uid: self._on_duration(u, ms))
        self._p[uid] = player
        self._out[uid] = out
        return player

    def set_tracks(self, entries, keep_playback=False):
        """entries: [{uid, path, offset, trim_start, trim_end, gain_db, mute}]

        `keep_playback=True`（AUD-157）：加歌/换源/删轨/分离完成时**不打断试听** ——
        只对新增/移除的轨启停，仍在播放的轨保持当前位置；暂停状态也一样保留进度。
        """
        was_playing = self._playing()
        if not keep_playback:
            self.stop()
        keep = set()
        for it in entries or []:
            uid = str(it.get("uid") or "")
            if not uid:
                continue
            keep.add(uid)
            path = str(it.get("path") or "")
            st = self._st.get(uid)
            if st is None:
                self._make(uid)
                st = {"path": "", "dur": 0.0}
                self._st[uid] = st
            if st["path"] != path:
                st["path"] = path
                st["dur"] = 0.0
                player = self._p[uid]
                player.setSource(QUrl.fromLocalFile(path) if path else QUrl())
            st.update({
                "offset": max(0.0, float(it.get("offset") or 0.0)),
                "trim_start": max(0.0, float(it.get("trim_start") or 0.0)),
                "trim_end": float(it.get("trim_end") or 0.0),
                "gain_db": float(it.get("gain_db") or 0.0),
                "mute": bool(it.get("mute")),
            })
        for uid in list(self._p.keys()):
            if uid in keep:
                continue
            p = self._p.pop(uid)
            out = self._out.pop(uid, None)
            self._st.pop(uid, None)
            try:
                p.stop()
                p.setSource(QUrl())
                p.deleteLater()
                if out is not None:
                    out.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self._apply_volumes()
        if keep_playback:
            # 新轨按当前时间线位置摆好；在播就继续放，暂停就只定位不出声
            if was_playing:
                self._settle_ticks = 5
                self._place(self._current_abs(), True)
            else:
                self._place(float(self._last_abs), False)
        total = self.duration()
        if total > 0:
            self.duration_changed.emit(int(total * 1000))

    def update_track(self, uid, **params):
        st = self._st.get(str(uid))
        if st is None:
            return
        moved = any(k in params for k in ("offset", "trim_start", "trim_end"))
        for key in ("offset", "trim_start", "trim_end", "gain_db"):
            if key in params:
                st[key] = float(params[key] or 0.0)
        if "mute" in params:
            st["mute"] = bool(params["mute"])
        st["offset"] = max(0.0, st.get("offset", 0.0))
        st["trim_start"] = max(0.0, st.get("trim_start", 0.0))
        self._apply_volumes()
        if moved and self._playing():
            self._place(self._current_abs(), True)
        total = self.duration()
        if total > 0:
            self.duration_changed.emit(int(total * 1000))

    def remove_track(self, uid):
        uid = str(uid)
        p = self._p.pop(uid, None)
        out = self._out.pop(uid, None)
        self._st.pop(uid, None)
        if p is None:
            return
        try:
            p.stop()
            p.setSource(QUrl())
            p.deleteLater()
            if out is not None:
                out.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        total = self.duration()
        self.duration_changed.emit(int(total * 1000) if total > 0 else 0)

    # ---------- 参数 ----------
    def _trim_len(self, st):
        dur = float(st.get("dur") or 0.0)
        start = float(st.get("trim_start") or 0.0)
        end = float(st.get("trim_end") or 0.0)
        if dur <= 0:
            return 0.0
        if end <= 0 or end > dur:
            end = dur
        return max(0.0, end - start)

    def duration(self):
        total = 0.0
        for st in self._st.values():
            if not st.get("path"):
                continue
            total = max(total, float(st.get("offset") or 0.0) + self._trim_len(st))
        return total

    def _active(self):
        return [u for u, st in self._st.items()
                if st.get("path") and self._trim_len(st) > 0]

    def _playing(self):
        """时间轴是否在推进（灰色区间没有播放器在放，也算播放）。"""
        return self._tick.isActive()

    def _end_abs(self):
        """普通播放的终点：保留内容末端与可视时间轴末端取大（灰色尾部也能走完）。"""
        return max(self.duration(), float(self._timeline_total or 0.0))

    def set_timeline_total(self, seconds):
        """UI 传入可视时间轴长度（含置灰源尾部），让进度线能落在灰色区域。"""
        try:
            self._timeline_total = max(0.0, float(seconds or 0.0))
        except (TypeError, ValueError):
            self._timeline_total = 0.0

    def _current_abs(self):
        if self._tick.isActive():
            return self._anchor_abs + self._clock.elapsed() / 1000.0
        return self._last_abs

    def _on_duration(self, uid, ms):
        st = self._st.get(uid)
        if st is None:
            return
        st["dur"] = max(0.0, float(ms or 0) / 1000.0)
        self.track_duration.emit(uid, st["dur"])
        total = self.duration()
        if total > 0:
            self.duration_changed.emit(int(total * 1000))
            self.ready.emit(total)

    def _apply_volumes(self):
        for uid, st in self._st.items():
            out = self._out.get(uid)
            if out is None:
                continue
            if st.get("mute"):
                v = 0.0
            else:
                v = self._volume * (10.0 ** (float(st.get("gain_db") or 0.0) / 20.0))
            out.setVolume(max(0.0, min(1.0, v)))

    def set_volume(self, value):
        self._volume = max(0.0, min(1.0, float(value)))
        self._apply_volumes()

    # ---------- 播放 ----------
    def play(self):
        keys = self._active()
        if not keys:
            return
        end = self._end_abs()
        start = float(self._last_abs)
        if end > 0 and start >= end - 0.05:
            start = 0.0          # 已经在末尾：从头开始
        self._anchor_abs = max(0.0, start)
        self._last_abs = self._anchor_abs
        self._settle_ticks = 5
        self._clock.restart()
        self._place(self._anchor_abs, True)
        self._tick.start()
        self.state_changed.emit(True)

    def _place(self, t_abs, autoplay):
        for uid in self._active():
            st = self._st[uid]
            p = self._p[uid]
            start = float(st.get("offset") or 0.0)
            end = start + self._trim_len(st)
            t0 = float(st.get("trim_start") or 0.0)
            if t_abs < start - 0.02:
                p.pause()
                p.setPosition(int(t0 * 1000))
            elif t_abs >= end - 0.02:
                p.pause()
                p.setPosition(int((t0 + self._trim_len(st)) * 1000))
            else:
                p.setPosition(int((t0 + t_abs - start) * 1000))
                if autoplay:
                    p.play()

    def pause(self):
        if self._tick.isActive():
            self._last_abs = self._current_abs()
        for p in self._p.values():
            p.pause()
        self._tick.stop()
        self.state_changed.emit(False)

    def toggle(self):
        if self._playing():
            self.pause()
        else:
            self.play()

    def stop(self):
        for p in self._p.values():
            p.stop()
            p.setPosition(0)
        self._tick.stop()
        self._range = None
        self._anchor_abs = 0.0
        self._last_abs = 0.0
        self.position_changed.emit(0)
        self.state_changed.emit(False)

    def seek_to(self, t_abs):
        keys = self._active()
        if not keys:
            return
        new = max(0.0, float(t_abs))
        end = self._end_abs()
        if end > 0:
            new = min(new, end)
        self._last_abs = new
        self._settle_ticks = 5
        if self._tick.isActive():
            self._anchor_abs = new
            self._clock.restart()
            self._place(new, True)
        else:
            self._place(new, False)
            self.position_changed.emit(int(new * 1000))

    def seek_by(self, delta_sec):
        cur = self._current_abs() if self._tick.isActive() else self._last_abs
        self.seek_to(cur + float(delta_sec))

    def set_play_range(self, start=None, end=None):
        """区间播放范围（秒）；传 None 或非法区间则清除。到终点即停，不循环。"""
        try:
            if start is None or end is None:
                self._range = None
                return
            s = max(0.0, float(start))
            e = max(0.0, float(end))
            self._range = (s, e) if e - s >= 0.02 else None
        except (TypeError, ValueError):
            self._range = None

    def _on_tick(self):
        if not self._tick.isActive():
            return
        # 虚拟时间轴：灰色/空白区间也能正常走；有音频时再用音频时钟校偏
        t_abs = self._anchor_abs + self._clock.elapsed() / 1000.0
        settle = self._settle_ticks > 0
        if settle:
            self._settle_ticks -= 1
        keys = self._active()
        playing = [u for u in keys
                   if self._p[u].playbackState() == QMediaPlayer.PlayingState]
        if playing and not settle:
            clock = min(playing, key=lambda u: float(self._st[u].get("offset") or 0.0))
            st = self._st[clock]
            audio_abs = (self._p[clock].position() / 1000.0
                         + float(st.get("offset") or 0.0)
                         - float(st.get("trim_start") or 0.0))
            if abs(audio_abs - t_abs) > 0.20:
                self._anchor_abs = max(0.0, audio_abs)
                self._clock.restart()
                t_abs = self._anchor_abs
        end = self._range[1] if self._range is not None else self._end_abs()
        if end > 0 and t_abs >= end - 0.02:
            self._last_abs = end
            self.position_changed.emit(int(end * 1000))
            self.pause()
            self._last_abs = end
            return
        self._last_abs = t_abs
        self.position_changed.emit(int(t_abs * 1000))
        for uid in keys:
            s = self._st[uid]
            p = self._p[uid]
            start = float(s.get("offset") or 0.0)
            tend = start + self._trim_len(s)
            t0 = float(s.get("trim_start") or 0.0)
            if t_abs < start - 0.02:
                if p.playbackState() == QMediaPlayer.PlayingState:
                    p.pause()
                    p.setPosition(int(t0 * 1000))
                continue
            if t_abs >= tend - 0.02:
                if p.playbackState() == QMediaPlayer.PlayingState:
                    p.pause()
                continue
            target = t0 + t_abs - start
            if p.playbackState() != QMediaPlayer.PlayingState:
                p.setPosition(int(target * 1000))
                p.play()
            elif not settle and abs(p.position() / 1000.0 - target) > MAX_DRIFT:
                p.setPosition(int(target * 1000))

    def stop_and_release(self):
        self.stop()
        for uid, p in list(self._p.items()):
            try:
                p.setSource(QUrl())
            except Exception:  # noqa: BLE001
                pass
            st = self._st.get(uid)
            if st is not None:
                st["path"] = ""
                st["dur"] = 0.0

    def _on_state(self, _state):
        self.state_changed.emit(self._playing())
