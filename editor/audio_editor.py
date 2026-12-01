# -*- coding: utf-8 -*-
"""
音乐剪辑共享核心（§8.207 从懒图 `core/audio_editor.py` / 独立剪辑版搬入听雪）

封装 ffmpeg 音频处理常用能力：
- 时长/属性读取（直接解析 ffmpeg -i 输出，不依赖 ffprobe）
- 起止剪辑 + 音量（淡入/淡出走 afade，当前精简构建未编入）
- 格式转换（mp3/wav/aac/flac/ogg/m4a 互转）
- 试听指定片段（ffplay 播放，非阻塞；随包精简版不含 ffplay，该接口仅供外部按需调用）

与独立版的差别：程序路径改走听雪 `config.BIN_DIR`（`bin/ffmpeg.exe`），
不再依赖独立版自己的 `config.py`；其余算法一行未动。

随包 ffmpeg 是**音频专用精简构建**（8.2MB，见 §8.207.6）：没有 `afade` 滤镜，
所以 `cut_audio(..., fade_in/fade_out)` 这两个参数在当前构建下不可用
（剪辑窗 UI 从未传过它们，实际功能不受影响）。
"""
import os
import json
import re
import shutil
import subprocess
import threading
import time
from typing import Optional, Tuple

import config


def _exe(name: str) -> str:
    """解析可执行文件绝对路径：优先 bin/ 目录，其次应用目录内自带的 ffmpeg/ffprobe/ffplay"""
    for base in (config.BIN_DIR, config.app_path, os.path.dirname(__file__)):
        path = os.path.join(base, name)
        if os.path.isfile(path):
            return path
    return name  # 回退到 PATH


def ffmpeg_exe() -> str:
    return _exe("ffmpeg.exe" if os.name == "nt" else "ffmpeg")


def _hide_windows():
    """Windows 下隐藏 ffmpeg/ffplay 的控制台窗口"""
    if os.name != "nt":
        return None, 0
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return startupinfo, subprocess.CREATE_NO_WINDOW


def _run(cmd, **kwargs):
    """统一执行外部命令：Windows 下**绝不弹控制台黑框**（§8.229）。

    程序平时由 pythonw 启动，自身没有控制台；ffmpeg 是控制台程序，若不加
    `CREATE_NO_WINDOW`，Windows 会为它新建一个黑框 —— 用户反馈"转换为 MP3 时
    会弹出黑色窗口"，而转换前还要跑一次 `ffmpeg -i` 探测码率，所以会闪两次。
    """
    startupinfo, creationflags = _hide_windows()
    return subprocess.run(cmd, startupinfo=startupinfo,
                          creationflags=creationflags, **kwargs)


# ====================== 时长/属性读取（ffmpeg -i 解析，无需 ffprobe） ======================
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_INPUT_FMT_RE = re.compile(r"Input\s*#\d+,\s*([^,\s]+)")
_AUDIO_STREAM_RE = re.compile(
    r"Stream\s*#\d+:\d+(?:\([^)]*\))?:\s*Audio:\s*([^,\s]+)")
_KBPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*kb/s")
_HZ_RE = re.compile(r"(\d+)\s*Hz")
_CHANNEL_MAP = {"mono": 1, "stereo": 2, "5.1": 6, "7.1": 8}


def _probe_lines(path: str) -> list:
    """运行 ffmpeg -i 返回 stderr 行（探测用；ffmpeg -i 正常退出码为 1）"""
    cmd = [ffmpeg_exe(), "-hide_banner", "-i", path]
    result = _run(cmd, capture_output=True, text=True,
                  encoding="utf-8", errors="replace")
    return (result.stderr or "").splitlines()


def _probe_cache_key(path: str):
    """探测缓存键：路径 + mtime + 大小（AUD-160）。

    同一文件在打开/切歌/导出时会被 `probe_duration`、`probe_info`、
    `resolve_bitrate` 各调一次，每次都是一次 `ffmpeg -i` 进程。按
    `(路径, mtime_ns, 大小)` 缓存后，一次打开只真正跑一次；文件被外部
    改动（mtime/大小变）自然失效。
    """
    try:
        st = os.stat(path)
        return (os.path.normcase(os.path.abspath(path)),
                int(st.st_mtime_ns), int(st.st_size))
    except Exception:  # noqa: BLE001
        return None


_probe_cache = {}          # key → info dict
_probe_lock = threading.Lock()
_PROBE_CACHE_MAX = 32


def probe_duration(path: str) -> float:
    """返回音频/视频时长（秒）；读取失败抛 RuntimeError。

    与 `probe_info` 共用同一份缓存 —— 先调 `probe_info` 的调用方不会让这里
    再跑一次 ffmpeg。
    """
    dur = float(probe_info(path).get("duration") or 0.0)
    if dur <= 0:
        raise RuntimeError("无法读取音频时长")
    return dur


def decode_ok(path: str, seconds: float = 2.0, timeout: float = 30.0) -> bool:
    """真解码前 N 秒（`-v error -f null`），识别"头正常但音频流损坏"的文件（§8.224）。

    为什么不能只靠 `probe_duration`：`ffmpeg -i` 只解析头部，截断/坏帧的文件照样能报出
    时长；只有真解码才会暴露。返回 True = 能解码；任何异常/超时按 False（按坏文件处理，
    调用方只在无损档位使用，误杀成本低）。

    ⚠ `-xerror` 不能省：实测这本 ffmpeg 遇到坏帧只往 stderr 报 `decode_frame() failed`，
    退出码**仍是 0**，不看 stderr 就永远判"通过"；加上它之后坏帧才会让进程非零退出。
    """
    try:
        cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-v", "error", "-xerror",
               "-i", path, "-t", f"{max(0.1, float(seconds)):g}",
               "-vn", "-sn", "-dn", "-f", "null", "-"]
        startupinfo, creationflags = _hide_windows()
        result = subprocess.run(cmd, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout,
                                startupinfo=startupinfo, creationflags=creationflags)
        return int(result.returncode or 0) == 0
    except Exception:  # noqa: BLE001
        return False


def probe_info(path: str) -> dict:
    """返回音频文件属性：格式、编码、时长、采样率、声道、码率。失败时字段置空/0。

    AUD-160：结果按 `(路径, mtime, 大小)` 缓存，重复探测不再起 ffmpeg 进程。
    """
    ckey = _probe_cache_key(path)
    if ckey is not None:
        with _probe_lock:
            got = _probe_cache.get(ckey)
        if got is not None:
            return dict(got)
    info = {"format": "", "codec": "", "duration": 0.0,
            "sample_rate": 0, "channels": 0, "bitrate": 0}
    audio_line = None
    for line in _probe_lines(path):
        if not info["format"]:
            m = _INPUT_FMT_RE.search(line)
            if m:
                info["format"] = m.group(1)
        if not info["duration"]:
            m = _DURATION_RE.search(line)
            if m:
                info["duration"] = (int(m.group(1)) * 3600
                                    + int(m.group(2)) * 60
                                    + float(m.group(3)))
        if audio_line is None and "Audio:" in line:
            audio_line = line
    if audio_line:
        m = _AUDIO_STREAM_RE.search(audio_line)
        if m:
            info["codec"] = m.group(1).split("(")[0].strip()
        m = _HZ_RE.search(audio_line)
        if m:
            info["sample_rate"] = int(m.group(1))
        found_ch = 0
        for key, n in _CHANNEL_MAP.items():
            if re.search(rf"\b{re.escape(key)}\b", audio_line):
                found_ch = n
                break
        info["channels"] = found_ch
        m = _KBPS_RE.search(audio_line)
        if m:
            info["bitrate"] = int(float(m.group(1)) * 1000)
    # 只缓存"探到了东西"的结果：ffmpeg 缺失/文件暂不可读时返回全空，
    # 别把这种失败结果钉死，否则插上移动盘/装好 ffmpeg 后仍然读不到。
    if ckey is not None and info["duration"] > 0:
        with _probe_lock:
            if len(_probe_cache) >= _PROBE_CACHE_MAX:
                _probe_cache.pop(next(iter(_probe_cache)), None)
            _probe_cache[ckey] = dict(info)
    return info


def waveform_peaks(path: str, width: int = 500, cancel=None) -> list:
    """解码音频为 8kHz 单声道浮点 PCM，返回每列峰值（0.0-1.0），用于绘制波形图。
    失败/取消抛 RuntimeError。

    §8.207：换成音频专用精简版 ffmpeg 后，它只保留 `f32le` 原始输出（没有 `s16le`
    muxer）。这里统一走 `f32le` —— 老版/新版都支持，还省掉 32768 归一化。
    `array('f')` 依赖小端序（Windows 目标环境）。

    AUD-161：改用 Popen 轮询，`cancel()` 返回真时直接 `kill()` 掉 ffmpeg，
    删文件/切歌时不再让解码线程拖住文件句柄。
    """
    from array import array
    cmd = [ffmpeg_exe(), "-v", "quiet", "-i", path,
           "-f", "f32le", "-ac", "1", "-ar", "8000", "-"]
    # AUD-161 / 用户 2026-11-27：波形解码也在后台跑，Popen 同样要隐藏控制台，
    # 否则「工作台添加文件」时 ffmpeg 会闪一个黑框。
    startupinfo, creationflags = _hide_windows()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL,
                            startupinfo=startupinfo,
                            creationflags=creationflags)
    deadline = time.time() + 30.0
    while True:
        try:
            data, _err = proc.communicate(timeout=0.2)
            rc = proc.returncode
            break
        except subprocess.TimeoutExpired:
            stopped = False
            try:
                stopped = bool(cancel is not None and cancel())
            except Exception:  # noqa: BLE001
                stopped = False
            if stopped or time.time() > deadline:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    proc.communicate(timeout=1)
                except Exception:  # noqa: BLE001
                    pass
                raise RuntimeError("波形解码已取消" if stopped else "波形解码超时")
    if rc != 0 or not data:
        raise RuntimeError("波形解码失败")
    samples = array("f")
    samples.frombytes(data)
    total = len(samples)
    if total == 0:
        return []
    width = max(1, int(width))
    spc = max(1, total // width)
    peaks = []
    for col in range(width):
        lo = col * spc
        hi = min((col + 1) * spc, total)
        if lo >= hi:
            peaks.append(0.0)
            continue
        seg = samples[lo:hi]
        mx = max(seg)
        mn = min(seg)
        peak = max(abs(mx), abs(mn))
        peaks.append(min(1.0, float(peak)))
    return peaks


# ====================== 剪辑 / 导出 ======================
def clamp_range(duration: float, start: float, end: Optional[float]):
    """把用户输入的开始/结束时间规范化到合法区间。
    返回 (start, end)；end 为 None 表示剪辑到文件末尾。"""
    start = max(0.0, float(start))
    if end is None:
        return start, None
    end = min(float(end), duration)
    if end <= start:
        return start, None
    return start, end


def resolve_bitrate(input_path: str, bitrate=None, cap: int = 320,
                    default: int = 192) -> int:
    """把码率参数解析成具体 kbps（§8.216 用户：「原码率」= 跟随源文件码率）。

    `bitrate`：
      · None / "" / "orig" —— **原码率**：读源文件实际码率（bps → kbps），
        读不到时用 `default`；
      · 数字或 "128k" / "320k" 这类字符串 —— 按给定值。
    结果统一夹在 [32, cap]（MP3 最高 320k，超过封顶）。
    """
    kbps = 0
    try:
        if isinstance(bitrate, str):
            b = bitrate.strip().lower().rstrip("k")
            if b and b not in ("orig", "source", "auto"):
                kbps = int(float(b))
        elif bitrate is not None:
            kbps = int(float(bitrate))
    except Exception:  # noqa: BLE001
        kbps = 0
    if kbps <= 0:
        try:
            kbps = int(round((probe_info(input_path).get("bitrate") or 0) / 1000.0))
        except Exception:  # noqa: BLE001
            kbps = 0
    if kbps <= 0:
        kbps = int(default)
    return max(32, min(int(cap), kbps))


def _encode_bitrate(input_path: str, bitrate=None, encoder: str = "",
                    default: int = 192) -> int:
    """按编码器/声道把码率夹到"这台编码器真吃得下"的范围（§8.216/§8.219）。

    唯一的特例是 libvorbis：它**单声道**的码率上限比 MP3 低得多（实测 256k/320k
    直接 `Could not open encoder before EOF`，192k 正常），立体声 320k 则没问题。
    这里按源文件声道数把上限收到 192k，避免用户一选「320K」导出 ogg 就失败。
    """
    cap = 320
    if encoder == "libvorbis":
        try:
            ch = int(probe_info(input_path).get("channels") or 0)
        except Exception:  # noqa: BLE001
            ch = 0
        if ch == 1:
            cap = 192
    return resolve_bitrate(input_path, bitrate, cap=cap, default=default)


def build_cut_ffmpeg_cmd(
    input_path: str,
    output_path: str,
    start: float = 0.0,
    end: Optional[float] = None,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    volume: float = 1.0,
    bitrate=None,
    sample_rate=None,
    channels=None,
) -> list:
    """构建剪辑命令：可同时包含起止、淡入、淡出、音量。
    编码器按输出扩展名选择（mp3→libmp3lame、wav→pcm_s16le 等），
    仅 m4a/mp4/mov 容器追加 faststart。

    `bitrate`（§8.216）：None=原码率（读源文件实际码率），也可给 128/320 等 kbps。"""
    duration = None
    try:
        duration = probe_duration(input_path)
    except Exception:
        duration = None

    start, eff_end = clamp_range(duration if duration else 0.0, start, end)
    if duration and eff_end and (eff_end - start) <= 0:
        raise ValueError("剪辑结束时间必须大于开始时间")

    afilter = []
    if start > 0 or eff_end is not None:
        if eff_end is not None:
            afilter.append(f"atrim=start={start:.3f}:end={eff_end:.3f}")
        else:
            afilter.append(f"atrim=start={start:.3f}")
        # atrim 后时间戳会被重置，需要 asetpts 校正
        afilter.append("asetpts=PTS-STARTPTS")
    if fade_in > 0:
        afilter.append(f"afade=t=in:st=0:d={fade_in:.3f}")
    if fade_out > 0 and eff_end is not None:
        out_dur = eff_end - start
        f_out_dur = min(fade_out, out_dur)
        afilter.append(f"afade=t=out:st={out_dur - f_out_dur:.3f}:d={f_out_dur:.3f}")
    if fade_out > 0 and eff_end is None and duration:
        out_dur = duration - start
        f_out_dur = min(fade_out, out_dur)
        afilter.append(f"afade=t=out:st={out_dur - f_out_dur:.3f}:d={f_out_dur:.3f}")
    if volume != 1.0:
        afilter.append(f"volume={volume:.3f}")

    ext = os.path.splitext(output_path)[1].lower()
    encoder = _FORMAT_ENCODER.get(ext, "aac")
    cmd = [ffmpeg_exe(), "-y", "-i", input_path]
    if afilter:
        cmd += ["-af", ",".join(afilter)]
    cmd += ["-c:a", encoder]
    if encoder in ("libmp3lame", "aac", "libvorbis"):
        # §8.216：码率下拉（原码率 / 128K / 320K）。原码率按**源文件实际码率**走。
        kbps = _encode_bitrate(input_path, bitrate, encoder)
        cmd += ["-b:a", f"{kbps}k"]
    cmd += ["-vn"]
    if sample_rate:
        cmd += ["-ar", str(sample_rate)]
    if channels:
        cmd += ["-ac", str(channels)]
    if ext in (".m4a", ".mp4", ".mov"):
        cmd += ["-movflags", "+faststart"]
    cmd.append(output_path)
    return cmd


def cut_audio(
    input_path: str,
    output_path: str,
    start: float = 0.0,
    end: Optional[float] = None,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    volume: float = 1.0,
    bitrate=None,
    sample_rate=None,
    channels=None,
) -> None:
    """执行剪辑/导出（阻塞）。成功返回，失败抛 RuntimeError。

    `bitrate`（§8.216）：None=原码率，或 128/320（kbps）；
    `sample_rate` / `channels`：转换格式时可选重采样与声道转换。"""
    cmd = build_cut_ffmpeg_cmd(
        input_path, output_path, start, end, fade_in, fade_out, volume, bitrate,
        sample_rate, channels
    )
    result = _run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0 or not os.path.isfile(output_path):
        raise RuntimeError(result.stderr.strip() or f"ffmpeg 退出码 {result.returncode}")


# ====================== 格式转换 ======================
# 目标扩展名 -> 音频编码
_FORMAT_ENCODER = {
    ".mp3": "libmp3lame",
    ".wav": "pcm_s16le",
    ".aac": "aac",
    ".flac": "flac",
    ".ogg": "libvorbis",
    ".m4a": "aac",
}

# 2026-11-25：转换/剪辑合并后，格式选项由剪辑窗与「本地与下载」共用这一份。
CONV_FORMATS = (
    ("MP3（.mp3）", ".mp3"),
    ("AAC / M4A（.m4a）", ".m4a"),
    ("FLAC 无损（.flac）", ".flac"),
    ("WAV 无损（.wav）", ".wav"),
    ("OGG Vorbis（.ogg）", ".ogg"),
)
CONV_BITRATES = (("原码率", None), ("128 kbps", 128),
                 ("192 kbps", 192), ("320 kbps", 320))
CONV_SAMPLE_RATES = (("保持原样", None), ("44100 Hz", 44100),
                     ("48000 Hz", 48000))
CONV_CHANNELS = (("保持原样", None), ("单声道", 1), ("立体声", 2))
CONV_LOSSLESS_EXT = (".flac", ".wav")


def build_convert_cmd(
    input_path: str,
    output_path: str,
    bitrate: Optional[str] = None,
    sample_rate: Optional[int] = None,
    channels: Optional[int] = None,
) -> list:
    """构建格式转换命令

    `bitrate`（§8.219）：None/"" 表示**原码率**（跟随源文件实际码率、MP3 封顶 320k），
    也可给 128 / 320 / "128k" 这类具体值。
    """
    ext = os.path.splitext(output_path)[1].lower()
    encoder = _FORMAT_ENCODER.get(ext, "copy")
    cmd = [ffmpeg_exe(), "-y", "-i", input_path]
    if encoder == "pcm_s16le":
        cmd += ["-c:a", encoder, "-vn"]
    elif encoder == "copy":
        cmd += ["-vn"]
    else:
        cmd += ["-c:a", encoder]
        if encoder in ("libmp3lame", "aac", "libvorbis"):
            kbps = _encode_bitrate(input_path, bitrate, encoder)
            cmd += ["-b:a", f"{kbps}k"]
        elif bitrate:
            cmd += ["-b:a", bitrate]
    if sample_rate:
        cmd += ["-ar", str(sample_rate)]
    if channels:
        cmd += ["-ac", str(channels)]
    cmd.append(output_path)
    return cmd


def convert_audio(
    input_path: str,
    output_path: str,
    bitrate: Optional[str] = None,
    sample_rate: Optional[int] = None,
    channels: Optional[int] = None,
) -> None:
    """执行格式转换（阻塞）"""
    cmd = build_convert_cmd(input_path, output_path, bitrate, sample_rate, channels)
    result = _run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0 or not os.path.isfile(output_path):
        raise RuntimeError(result.stderr.strip() or f"ffmpeg 退出码 {result.returncode}")


def ffmpeg_available() -> Tuple[bool, str]:
    """检测 ffmpeg 是否可用；返回 (是否可用, 提示)"""
    exe = ffmpeg_exe()
    if not shutil.which(exe) and not os.path.isfile(exe):
        return False, "未找到 ffmpeg，请在程序目录放置 ffmpeg.exe"
    return True, ""