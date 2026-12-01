# -*- coding: utf-8 -*-
"""音频分离（人声 / 伴奏）核心：MDX-Net 离线推理 + 双轨 WAV 读写 + 合成导出。

验证记录见《音频分离功能可行性论证.md》第 10 节（2026-11-25 实机实测）：
· 4:33 的 44.1kHz 立体声歌曲，18 线程 CPU 约 3.4 分钟，峰值内存约 1.7GB；
· 输入/输出都是波形（STFT/iSTFT 在 ONNX 图内），Python 侧只做分块 + 重叠相加。

设计约束（对齐项目现有习惯）：
- 不引入 torch / soundfile / librosa：只用 numpy + onnxruntime + 标准库 wave；
- 输入先用随包 ffmpeg 统一转成 44.1kHz / 立体声 / PCM16 WAV（顺便兼容 48k、单声道、各种容器）；
- 推理串行、可取消，进度按分块回调；输出两轨 PCM16 WAV（每首约 46MB × 2）。

对外接口：
    find_model_path() -> str
    separate_to_stems(src, out_dir=None, model_path="", want_vocals=True,
                      want_inst=True, on_progress=None, should_stop=None) -> dict
"""
import os
import shutil
import tempfile
import time
import wave

import config

try:
    from editor import audio_editor as _audio_editor
except ImportError:  # pragma: no cover
    try:
        import audio_editor as _audio_editor
    except ImportError:
        _audio_editor = None

MODEL_NAME = "UVR-MDX-NET-Inst_HQ_3.onnx"
SAMPLE_RATE = 44100
N_FFT = 7680
HOP = 1024
DIM_F = 3072
SEGMENT = 256
OVERLAP = 0.25
COMPENSATE = 1.035


class StemError(RuntimeError):
    """分离不可用/失败（消息可直接展示给用户）。"""


class StemCancelled(Exception):
    """用户取消。"""


# ====================== 模型定位 ======================
def model_candidates():
    """模型搜索顺序：配置项 → bin/models（随包） → 数据目录/models（用户放置）。"""
    out = []
    try:
        cfg = config.av_load_config() or {}
        p = str(cfg.get("stem_model_path") or "")
        if p:
            out.append(p)
    except Exception:  # noqa: BLE001
        pass
    out.append(os.path.join(config.BIN_DIR, "models", MODEL_NAME))
    out.append(os.path.join(config.AV_PERSIST_DIR, "models", MODEL_NAME))
    return out


def find_model_path() -> str:
    """返回可用的模型文件；没找到返回空串。"""
    for p in model_candidates():
        try:
            if p and os.path.isfile(p) and os.path.getsize(p) > 1024 * 1024:
                return p
        except OSError:
            continue
    return ""


# ====================== WAV 读写 ======================
def _read_wav_float(path):
    import numpy as np
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise StemError("内部临时 WAV 不是 16bit，无法读取")
        ch = w.getnchannels()
        n = w.getnframes()
        raw = w.readframes(n)
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).T[:2]
        if data.shape[0] == 1:
            data = np.vstack([data, data])
    else:
        data = data[None, :]
        data = np.vstack([data, data])
    return data


def _write_wav_int16(path, data):
    import numpy as np
    x = np.clip(data, -1.0, 1.0)
    pcm = (x.T * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def _unique_path(directory, stem, ext=".wav"):
    p = os.path.join(directory, f"{stem}{ext}")
    n = 1
    while os.path.exists(p):
        p = os.path.join(directory, f"{stem}({n}){ext}")
        n += 1
    return p


# ====================== 推理 ======================
def _hann_periodic(n):
    import numpy as np
    return (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / n)).astype(np.float32)


def _stft_chunk(x, window):
    import numpy as np
    pad = N_FFT // 2
    xp = np.pad(x, ((0, 0), (pad, pad)), mode="reflect")
    frames = 1 + (xp.shape[1] - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(frames)[:, None]
    spec = np.fft.rfft(xp[:, idx] * window, axis=-1)[..., :DIM_F]
    spec = np.transpose(spec, (0, 2, 1))
    out = np.empty((4, DIM_F, frames), dtype=np.float32)
    out[0] = spec[0].real
    out[1] = spec[0].imag
    out[2] = spec[1].real
    out[3] = spec[1].imag
    return out


def _istft_chunk(spec4, window):
    import numpy as np
    n_bins = N_FFT // 2 + 1
    frames_n = spec4.shape[-1]
    full = np.zeros((2, n_bins, frames_n), dtype=np.complex64)
    full[:, :DIM_F, :] = spec4[0] + 1j * spec4[1], spec4[2] + 1j * spec4[3]
    frames = np.fft.irfft(full, N_FFT, axis=1) * window[None, :, None]
    out_len = (frames_n - 1) * HOP + N_FFT
    y = np.zeros((2, out_len), dtype=np.float32)
    wsum = np.zeros(out_len, dtype=np.float32)
    for t in range(frames_n):
        s = t * HOP
        y[:, s:s + N_FFT] += frames[:, :, t]
        wsum[s:s + N_FFT] += window ** 2
    y /= np.maximum(wsum, 1e-11)
    trim = N_FFT // 2
    return y[:, trim:trim + (frames_n - 1) * HOP]


def _create_session(model_path):
    """每次任务新建会话并在结束后释放 —— 会话本身常驻约 1.4GB，
    不能为了省 0.2 秒加载时间让它一直占着内存。"""
    try:
        import onnxruntime as ort
    except Exception as e:  # noqa: BLE001
        raise StemError(f"缺少 onnxruntime，无法进行分离：{str(e)[:120]}")
    try:
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, min(8, os.cpu_count() or 4))
        so.inter_op_num_threads = 1
        # 实测：默认内存池峰值约 2.7GB，关掉后约 1.4~1.7GB，速度只慢约 8%
        so.enable_cpu_mem_arena = False
        so.enable_mem_pattern = False
        so.log_severity_level = 3
        return ort.InferenceSession(
            model_path, sess_options=so, providers=["CPUExecutionProvider"])
    except Exception as e:  # noqa: BLE001
        raise StemError(f"加载分离模型失败：{str(e)[:160]}")


def _separate_wave(sess, mix, on_progress=None, should_stop=None):
    """mix: (2, N) float32 → (vocals, instrumental)。"""
    import numpy as np
    window = _hann_periodic(N_FFT)
    trim = N_FFT // 2
    chunk_size = HOP * (SEGMENT - 1)
    gen_size = chunk_size - 2 * trim
    n = mix.shape[1]
    pad = gen_size + trim - (n % gen_size)
    mix_p = np.concatenate(
        [np.zeros((2, trim), np.float32), mix,
         np.zeros((2, pad), np.float32)], axis=1)
    total = mix_p.shape[1]
    step = int((1 - OVERLAP) * chunk_size)
    result = np.zeros((2, total), np.float32)
    divider = np.zeros((2, total), np.float32)
    starts = list(range(0, total, step))
    count = len(starts)
    t0 = time.time()
    for i, start in enumerate(starts):
        if should_stop is not None and should_stop():
            raise StemCancelled()
        end = min(start + chunk_size, total)
        actual = end - start
        chunk = mix_p[:, start:end]
        if actual < chunk_size:
            chunk = np.concatenate(
                [chunk, np.zeros((2, chunk_size - actual), np.float32)], axis=1)
        spec = _stft_chunk(chunk, window)
        spec[:, :3, :] = 0
        out = sess.run(None, {"input": spec[None]})[0][0]
        wave_out = _istft_chunk(out, window)
        win = np.hanning(actual).astype(np.float32)
        result[:, start:end] += wave_out[:, :actual] * win
        divider[:, start:end] += win
        if on_progress is not None:
            on_progress(i + 1, count, time.time() - t0)
    result /= np.maximum(divider, 1e-8)
    inst = result[:, trim:trim + n]
    voc = mix - inst * COMPENSATE
    return voc, inst


# ====================== 对外：分离一首 ======================
def _prepare_wav(src, dst):
    if _audio_editor is None:
        raise StemError("剪辑/转码模块不可用，无法准备分离输入")
    _audio_editor.convert_audio(src, dst, sample_rate=SAMPLE_RATE, channels=2)


def separate_to_stems(src, out_dir=None, model_path="", want_vocals=True,
                      want_inst=True, out_format="wav", start=0.0, end=None,
                      on_progress=None, should_stop=None):
    """把 `src` 分离成人声/伴奏两轨。

    `out_format`：`wav`（默认，无损）或 `mp3`（码率跟随源文件，上限 320k）。
    `start` / `end`：只分离这一段（秒）；不传就是整首。

    返回：{"instrumental": 路径, "vocals": 路径, "duration": 秒, "elapsed": 秒}
    进度回调：`on_progress(percent: int, text: str)`。
    """
    src = str(src or "")
    if not src or not os.path.isfile(src):
        raise StemError("文件不存在")
    if not (want_vocals or want_inst):
        raise StemError("至少要选择输出人声或伴奏其中之一")
    model_path = model_path or find_model_path()
    if not model_path:
        raise StemError(
            f"未找到分离模型 {MODEL_NAME}。\n"
            "请把模型放到 bin/models/ 或程序数据目录的 models/ 下。")

    out_dir = out_dir or os.path.dirname(src) or config.editor_output_dir()
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(src))[0]
    ext = ".mp3" if str(out_format).lower() == "mp3" else ".wav"
    inst_path = _unique_path(out_dir, f"{base} - 伴奏", ext)
    voc_path = _unique_path(out_dir, f"{base} - 人声", ext)

    def _cb(pct, text):
        if on_progress is not None:
            try:
                on_progress(int(max(0, min(100, pct))), text)
            except Exception:  # noqa: BLE001
                pass

    tmp_dir = tempfile.mkdtemp(prefix="tingxue_stem_")
    tmp_wav = os.path.join(tmp_dir, "input.wav")
    t0 = time.time()
    written = []                # 本次真正写出/覆盖的文件（失败时只清理这些，不动旧产物）
    try:
        _cb(2, "转码为 44.1kHz 立体声…")
        _prepare_wav(src, tmp_wav)
        if should_stop is not None and should_stop():
            raise StemCancelled()

        _cb(5, "读取音频…")
        mix = _read_wav_float(tmp_wav)
        # 起止时间：只分离选中的片段（与剪辑页一致的语义）
        try:
            start_s = max(0, int(float(start or 0) * SAMPLE_RATE))
            end_s = int(float(end) * SAMPLE_RATE) if end else mix.shape[1]
            end_s = min(end_s, mix.shape[1])
            if end_s > start_s and (start_s > 0 or end_s < mix.shape[1]):
                mix = mix[:, start_s:end_s]
        except (TypeError, ValueError):
            pass
        duration = mix.shape[1] / float(SAMPLE_RATE)

        mp3_kbps = None
        if ext == ".mp3":
            # 「MP3 使用源文件码率参数」：读源文件实际码率，夹在 32~320k
            try:
                bps = int((_audio_editor.probe_info(src) or {}).get("bitrate") or 0)
            except Exception:  # noqa: BLE001
                bps = 0
            mp3_kbps = max(32, min(320, int(round(bps / 1000.0)) or 192))

        sess = _create_session(model_path)

        def _p(done, total, elapsed):
            pct = 5 + int(85 * done / max(1, total))
            eta = ""
            if done > 2 and elapsed > 0:
                left = elapsed / done * (total - done)
                eta = f"，剩余约 {int(left // 60)}:{int(left % 60):02d}"
            _cb(pct, f"分离中 {done}/{total} 块{eta}")

        try:
            voc, inst = _separate_wave(sess, mix, on_progress=_p,
                                       should_stop=should_stop)
        finally:
            sess = None  # 释放约 1.4GB 的推理会话

        _cb(92, "写入音轨…")
        result = {"instrumental": "", "vocals": "",
                  "duration": duration, "elapsed": 0.0}

        def _save(data, final_path, label):
            if ext == ".wav":
                _write_wav_int16(final_path, data)
                if os.path.isfile(final_path):
                    written.append(final_path)
                return
            tmp = os.path.join(tmp_dir, label + ".wav")
            _write_wav_int16(tmp, data)
            _cb(96, "编码 MP3…")
            _audio_editor.convert_audio(tmp, final_path, bitrate=mp3_kbps)
            if os.path.isfile(final_path):
                written.append(final_path)

        if want_inst:
            _save(inst, inst_path, "inst")
            result["instrumental"] = inst_path
        if want_vocals:
            _save(voc, voc_path, "voc")
            result["vocals"] = voc_path
        result["elapsed"] = time.time() - t0
        _cb(100, "完成")
        return result
    except BaseException:       # AUD-158：取消与普通失败都清理本次写出的半成品
        for p in written:
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ====================== 对外：读取任意音频（供多轨渲染） ======================
def _wav_is_ready(path):
    """WAV 是否已是 44.1kHz / 16bit / 单双声道，可直接按 44.1k 读取。

    2026-11-26（用户）：混音统一采样率 —— 48k、24bit 之类必须先交给 ffmpeg 重采样，
    否则会按 44.1k 写回导致变速变调，24bit 更是直接读不了。
    """
    try:
        with wave.open(path, "rb") as w:
            return (w.getsampwidth() == 2
                    and w.getframerate() == SAMPLE_RATE
                    and 1 <= w.getnchannels() <= 2)
    except Exception:  # noqa: BLE001
        return False


def _read_audio_float(path):
    """读任意 ffmpeg 能解的音频为 (2, N) float32，统一 44.1kHz / 16bit / 立体声。

    自家分离产物（44.1k/16bit WAV）直接读；其余格式（mp3、flac、48k/24bit WAV…）
    先转成 44.1k 立体声 16bit 临时 WAV 再读。
    """
    p = str(path)
    if p.lower().endswith(".wav") and _wav_is_ready(p):
        return _read_wav_float(p)
    tmp_dir = tempfile.mkdtemp(prefix="tingxue_mix_")
    tmp = os.path.join(tmp_dir, "in.wav")
    try:
        _prepare_wav(p, tmp)
        return _read_wav_float(tmp)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

