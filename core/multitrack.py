# -*- coding: utf-8 -*-
"""音频工作台（单页多轨）的数据模型与离线渲染。

一轨 = 一个文件 + 四个参数：源内起止、时间线位置、增益、静音。
不做分割/多片段/效果器，渲染就是「按 trim 切片 → 按位置补零 → 乘增益 → 叠加」。
"""
import os
import uuid
import wave
from dataclasses import dataclass, field

import config

try:
    from core import stem_separator
except ImportError:  # pragma: no cover
    import stem_separator  # type: ignore

try:
    from editor import audio_editor as _audio_editor
except ImportError:  # pragma: no cover
    try:
        import audio_editor as _audio_editor  # type: ignore
    except ImportError:
        _audio_editor = None

SAMPLE_RATE = 44100
MAX_TRACKS = 4


@dataclass
class Track:
    """一条音轨（一个文件）。trim_end<=0 表示到文件尾。"""

    path: str = ""
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    duration: float = 0.0
    trim_start: float = 0.0
    trim_end: float = 0.0
    offset: float = 0.0
    gain_db: float = 0.0
    mute: bool = False
    peaks: list = field(default_factory=list)

    def trim_end_eff(self):
        if self.duration <= 0:
            return max(0.0, self.trim_end)
        if self.trim_end <= 0:
            return self.duration
        return min(self.trim_end, self.duration)

    def trim_length(self):
        end = self.trim_end_eff()
        if end <= 0:
            return 0.0
        return max(0.0, end - max(0.0, self.trim_start))

    def timeline_end(self):
        return self.offset + self.trim_length()

    def is_trimmed(self):
        if self.trim_start > 0.001:
            return True
        return self.trim_end > 0 and self.duration > 0 and \
            self.trim_end < self.duration - 0.001


def _write_wav16(path, data):
    import numpy as np
    x = np.clip(data, -1.0, 1.0)
    pcm = (x.T * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def _unique_path(directory, stem, ext):
    p = os.path.join(directory, f"{stem}{ext}")
    n = 1
    while os.path.exists(p):
        p = os.path.join(directory, f"{stem}({n}){ext}")
        n += 1
    return p


def _mmss(sec):
    sec = max(0, int(float(sec or 0)))
    return f"{sec // 60:02d}{sec % 60:02d}"


def default_output_path(tracks, ext=".wav", out_dir=None):
    """按 v2 规则给导出文件起名：
    单轨整段 → 歌名.ext；单轨有裁剪 → 歌名_剪MMSS-MMSS.ext；
    多轨（或单轨带位置）→ 歌名 - 合成.ext。
    """
    tracks = [t for t in (tracks or []) if getattr(t, "path", "")]
    if not tracks:
        return ""
    first = tracks[0]
    base = os.path.splitext(os.path.basename(first.path))[0]
    if len(tracks) == 1 and first.is_trimmed():
        base += f"_剪{_mmss(first.trim_start)}-{_mmss(first.trim_end_eff())}"
    elif len(tracks) > 1 or first.offset > 0.001:
        for suffix in (" - 伴奏", " - 人声", "-伴奏", "-人声", "伴奏", "人声"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        base += " - 合成"
    directory = out_dir or os.path.dirname(first.path) or config.editor_output_dir()
    return _unique_path(directory, base, ext)


class RenderCancelled(Exception):
    """用户取消导出（AUD-156）。调用方据此区分"取消"与真正失败。"""


def render_tracks(items, dst_path, out_format="wav", bitrate=None,
                  sample_rate=None, channels=None, on_progress=None,
                  should_stop=None):
    """把多轨渲染成一个文件。

    items: 可迭代对象，每项是 dict：
        {path, trim_start, trim_end, offset, gain_db, mute}
    `trim_end<=0` 表示到文件尾。
    内部统一按 44.1kHz 立体声叠加；需要其它格式/采样率/声道时再交给 ffmpeg 转码。

    `should_stop`（AUD-156）：每读完一轨/叠加一段就查询一次，返回真则抛
    `RenderCancelled`；写出采用"临时文件 + `os.replace`"原子落盘，取消/失败不会
    留下半截文件，也不会破坏同名旧文件。
    """
    def _stopped():
        try:
            return bool(should_stop is not None and should_stop())
        except Exception:  # noqa: BLE001
            return False

    import numpy as np
    active = []
    for it in items or []:
        p = str(it.get("path") or "")
        if not p or not os.path.isfile(p) or it.get("mute"):
            continue
        active.append(it)
    if not active:
        raise ValueError("没有可导出的音轨")

    def _cb(pct, text):
        if on_progress is not None:
            try:
                on_progress(int(pct), text)
            except Exception:  # noqa: BLE001
                pass

    clips = []
    total_t = len(active)
    for idx, it in enumerate(active, 1):
        if _stopped():
            raise RenderCancelled()
        path = str(it["path"])
        _cb(int((idx - 1) / total_t * 75), f"读取 {os.path.basename(path)}")
        # 采样率/位深统一在 stem_separator 内完成
        data = stem_separator._read_audio_float(path)
        dur = data.shape[1] / float(SAMPLE_RATE)
        try:
            s0 = int(round(max(0.0, float(it.get("trim_start") or 0.0)) * SAMPLE_RATE))
        except (TypeError, ValueError):
            s0 = 0
        try:
            end = float(it.get("trim_end") or 0.0)
        except (TypeError, ValueError):
            end = 0.0
        s1 = int(round((end if end > 0 else dur) * SAMPLE_RATE))
        s1 = max(0, min(data.shape[1], s1))
        if s1 <= s0:
            continue
        try:
            off = int(round(max(0.0, float(it.get("offset") or 0.0)) * SAMPLE_RATE))
        except (TypeError, ValueError):
            off = 0
        try:
            gain = 10.0 ** (float(it.get("gain_db") or 0.0) / 20.0)
        except (TypeError, ValueError):
            gain = 1.0
        clips.append((data[:, s0:s1], off, gain))
    if not clips:
        raise ValueError("没有可导出的音轨内容")

    n = max(off + seg.shape[1] for seg, off, _g in clips)
    # 2026-11-26（用户）：导出不保留“所有音轨开始之前”的静音。
    # 例如单轨设定 1:00-3:00：时间线把片段放在 1:00，导出应从第一段有效音频开始，
    # 结果就是 2 分钟，而不是 1 分钟静音 + 2 分钟音频。
    start_off = min(off for _seg, off, _g in clips)
    n -= start_off
    mixed = np.zeros((2, max(0, n)), dtype=np.float32)
    for i, (seg, off, gain) in enumerate(clips, 1):
        if _stopped():
            raise RenderCancelled()
        dst = off - start_off
        mixed[:, dst:dst + seg.shape[1]] += seg * gain
        _cb(75 + int(i / len(clips) * 15), "叠加音轨…")
    peak = float(np.abs(mixed).max()) if mixed.size else 0.0
    if peak > 0.999:
        mixed = mixed * (0.999 / peak)
    _cb(92, "写出文件…")

    fmt = str(out_format or "wav").lower().lstrip(".")
    sr = int(sample_rate or SAMPLE_RATE)
    ch = int(channels or 2)
    if _stopped():
        raise RenderCancelled()
    # AUD-156：先写到同目录临时文件（保留扩展名让 ffmpeg 认格式），成功后原子替换。
    _base, _ext = os.path.splitext(dst_path)
    part = f"{_base}.part{_ext or '.wav'}"
    try:
        if fmt == "wav" and sr == SAMPLE_RATE and ch == 2:
            _write_wav16(part, mixed)
        else:
            if _audio_editor is None:
                raise RuntimeError("转码模块不可用，无法输出该格式")
            import tempfile
            import shutil
            tmp_dir = tempfile.mkdtemp(prefix="tingxue_render_")
            tmp = os.path.join(tmp_dir, "mix.wav")
            try:
                _write_wav16(tmp, mixed)
                _audio_editor.convert_audio(
                    tmp, part, bitrate=bitrate,
                    sample_rate=None if sr == SAMPLE_RATE else sr,
                    channels=None if ch == 2 else ch)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
        if _stopped():
            raise RenderCancelled()
        os.replace(part, dst_path)
    except BaseException:
        try:
            if os.path.isfile(part):
                os.remove(part)
        except OSError:
            pass
        raise
    _cb(100, "完成")
    return dst_path
