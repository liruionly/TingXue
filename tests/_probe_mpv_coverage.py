# -*- coding: utf-8 -*-
r"""§8.165：**两份 libmpv 的音频能力对照**（决定用谁的、要不要自己重编）。

## 为什么要做

用户（两条硬要求）：
  1. 「检查一下他们的 mpv 功能上有没有欠缺（音频部分用得上的）……如果需要就重新编译一次」
  2. 「**我不能完全依赖洛雪，如果将来我需要选用新的源，不能再重新换核心**」
     —— 所以核心一旦定下，**格式/协议覆盖必须够宽**（新源可能给 HLS/DASH、
        SMB/NFS 共享、直播流、各种冷门编码），不能事后才发现在某个源上放不了。

## 怎么量（三层，从权威到指示）

  [A] **选项存在性**：mpv 把每个选项都暴露成 `options/<name>` 属性 ——
      `mpv_get_property` 返回 **-8 = 这个选项在这个构建里不存在**。**最权威的一层。**
  [B] **名字覆盖**：直接在 DLL 字节里数 编解码器 / 解复用器 / 协议 / af 滤镜 的名字
      （ffmpeg 与 mpv 都把这些名字作为字符串放在表里）。**指示性，但面最广。**
  [C] **协议实测**：`loadfile <bogus-url>` 看 mpv 报的是「Protocol not found」（=没编进去）
      还是连接类错误（=编进去了，只是连不上）。**对着 `smb://` 这种特别有价值。**

对照对象：
  · 我们自编 `876ba7b`（`bin\libmpv-2.dll`，23.64 MB）
  · 社区 `mpv_audio_kit` 的 `libmpv-r14`（`_mpvbuild\libmpv_ak_test.dll`，8.71 MiB）★ 有 `pcm-tap-frame`
"""
import ctypes
import ctypes.wintypes as wt  # noqa: F401
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

from core.mpv_engine import _MpvLib, _mpv_event_log_message  # noqa: E402

FMT_NODE = 6
ERR_NOT_FOUND = -8

OURS = os.path.join(ROOT, "bin", "libmpv-2.dll")
THEIRS = os.path.join(ROOT, "_mpvbuild", "libmpv_ak_test.dll")

# ================================================================ [A] 选项清单
# 都是"音频播放 + 接各种源"会用得上的。值不重要 —— 只读 `options/<name>` 看它在不在。
AUDIO_OPTIONS = [
    # --- 输出 / 设备 / 独占 ---
    "ao", "ao-pcm-file", "ao-null-untimed", "audio-device", "audio-device-list",
    "audio-exclusive", "audio-client-name", "audio-buffer", "audio-wait-open",
    "audio-stream-silence", "audio-format", "audio-channels", "audio-samplerate",
    "audio-normalize-downmix", "audio-resample-filter-size", "audio-spdif",
    # --- 音量 / 增益 / 变速 ---
    "volume", "mute", "replaygain", "replaygain-preamp", "replaygain-clip",
    "replaygain-fallback", "speed", "audio-pitch-correction", "audio-delay",
    # --- 滤镜（DSP）---
    "af", "af-add", "af-command", "af-remove", "af-toggle", "af-metadata",
    # --- 无缝 / 多轨 ---
    "gapless-audio", "audio-file-auto", "audio-file-paths", "audio-file-patterns",
    "aid", "alang", "audio-display", "cover-art-auto",
    # --- 网络 / 缓存（换新源的关键）---
    "cache", "cache-secs", "cache-on-disk", "cache-dir", "demuxer-max-bytes",
    "demuxer-max-back-bytes", "demuxer-readahead-secs", "demuxer-lavf-o",
    "demuxer-thread", "network-timeout", "stream-lavf-o", "http-header-fields",
    "user-agent", "referrer", "tls-verify", "tls-ca-file", "hls-bitrate",
    "ytdl", "ytdl-format", "stream-open-filename", "stream-record",
    # --- 区间 / 循环 ---
    "ab-loop-a", "ab-loop-b", "loop-file", "loop-playlist", "start", "end",
    # --- 视频（我们不需要，但要确认它没把它们绑进来）---
    "vid", "vo", "gl", "vulkan", "d3d11",
]

CODECS = ["ape", "wavpack", "tta", "mpc7", "mpc8", "opus", "vorbis", "alac", "aac",
          "ac3", "eac3", "dts", "truehd", "mlp", "shorten", "wmav1", "wmav2",
          "wmapro", "wmalossless", "atrac3", "cook", "nellymoser", "gsm",
          "adpcm_ima_wav", "pcm_s24le", "dsd_lsbf", "dsd_msbf", "tak", "als",
          "speex", "flac", "mp3float", "mp2", "amrnb", "amrwb", "qdm2",
          "wmavoice", "imc", "mace3", "ra_144", "sipr", "xma", "sbc", "aptx"]

DEMUXERS = ["ogg", "flac", "mp3", "matroska", "mov", "asf", "wav", "w64", "ape",
            "tta", "wv", "mpc", "mpc8", "dsf", "dff", "caf", "aiff", "au", "voc",
            "ac3", "eac3", "loas", "adts", "hls", "dash", "rtsp", "sdp", "rtp",
            "concat", "image2", "mmsh", "mmst", "libsmbclient"]

PROTOCOLS = ["file", "pipe", "http", "https", "tcp", "tls", "crypto", "data",
             "cache", "udp", "rtp", "rtsp", "rtmp", "srt", "ftp", "sftp",
             "smb", "smb2", "nfs", "icy", "lavf", "memory", "slice", "hls"]

AF_FILTERS = ["equalizer", "bass", "treble", "superequalizer", "firequalizer",
              "anequalizer", "dynaudnorm", "loudnorm", "ebur128", "acompressor",
              "aecho", "chorus", "flanger", "apulsator", "areverse", "asetrate",
              "atempo", "volume", "aformat", "aresample", "amix", "pan",
              "afftdn", "anlmdn", "crossfeed", "bs2b", "crystalizer", "earwax",
              "extrastereo", "haas", "stereowiden", "surround", "vibrato",
              "tremolo", "acrusher", "alimiter", "agate", "compand", "mcompand",
              "silencedetect", "silenceremove", "astats", "aspectralstats",
              "adeclick", "asubboost", "aexciter", "arvg", "asoftclip"]

LIBS = ["libcurl", "libsmbclient", "libssl", "libcrypto", "schannel",
        "libopenmpt", "libass", "harfbuzz", "freetype", "fontconfig",
        "libplacebo", "vulkan-1", "rubberband", "soxr", "libmp3lame",
        "libfdk", "libopus", "libvorbis", "libflac", "libwavpack"]


def bytes_of(path):
    with open(path, "rb") as f:
        return f.read()


def count_in(blob, name):
    return blob.count(name.encode("latin-1").lower()) if name.isascii() else 0


def lower_blob(blob):
    """只为 ASCII 计数用（中文无关项不受影响）"""
    return blob.lower()


print("=" * 78)
print("§8.165 两份 libmpv 的音频能力对照")
print("=" * 78)

blobs = {}
for tag, path in (("ours", OURS), ("theirs", THEIRS)):
    if not os.path.isfile(path):
        print("!! 缺文件：%s" % path)
        sys.exit(1)
    blobs[tag] = lower_blob(bytes_of(path))
    print("%-7s %-46s %10.2f MiB" % (tag, os.path.basename(path),
                                     os.path.getsize(path) / 1048576.0))

# ================================================================ [A] 选项存在性
print()
print("[A] 选项存在性（读 `options/<name>`，-8 = 这个构建没有该选项）")


def option_table(dll_path):
    lib = _MpvLib.spawn(dll_path)
    h = lib.create({"config": "no", "terminal": "no", "msg-level": "all=no",
                    "vid": "no", "vo": "null", "idle": "yes"})
    if not h:
        return {}
    lib.h = h
    out = {}
    n = ctypes.c_int(0)
    for name in AUDIO_OPTIONS:
        rc = lib.dll.mpv_get_property(h, ("options/" + name).encode("utf-8"),
                                      FMT_NODE, ctypes.byref(n))
        out[name] = (rc != ERR_NOT_FOUND)
    lib.terminate(h)
    return out


opt_ours = option_table(OURS)
opt_theirs = option_table(THEIRS)
miss_theirs = [k for k, v in opt_theirs.items() if not v]
miss_ours = [k for k, v in opt_ours.items() if not v]
print("  选项总数 %d：我们缺 %d 个，他们缺 %d 个"
      % (len(AUDIO_OPTIONS), len(miss_ours), len(miss_theirs)))
if miss_ours:
    print("  我们缺：%s" % miss_ours)
if miss_theirs:
    print("  ★ 他们缺：%s" % miss_theirs)
else:
    print("  ★ 我们列的 %d 个选项，**他们一个不缺**" % len(AUDIO_OPTIONS))
only_ours = sorted(set(k for k, v in opt_ours.items() if v) -
                   set(k for k, v in opt_theirs.items() if v))
only_theirs = sorted(set(k for k, v in opt_theirs.items() if v) -
                     set(k for k, v in opt_ours.items() if v))
if only_ours:
    print("  只有我们有的：%s" % only_ours)
if only_theirs:
    print("  只有他们有的：%s" % only_theirs)

# ================================================================ [B] 名字覆盖
print()
print("[B] 名字覆盖（DLL 字节里出现次数；0 = 没有）")


def coverage(blob, names):
    return {n: count_in(blob, n) for n in names}


def show_group(title, names):
    co, ct = coverage(blobs["ours"], names), coverage(blobs["theirs"], names)
    lack = [n for n in names if ct[n] == 0]
    gained = [n for n in names if co[n] == 0 and ct[n] > 0]
    print("  · %-12s 共 %2d 项：我们缺 %2d，他们缺 %2d，他们多 %2d"
          % (title, len(names), sum(1 for n in names if co[n] == 0), len(lack),
             len(gained)))
    if lack:
        print("      他们缺：%s" % lack[:18])
    if gained:
        print("      他们多（我们没有）：%s" % gained[:18])


show_group("编解码器", CODECS)
show_group("解复用器", DEMUXERS)
show_group("协议", PROTOCOLS)
show_group("af 滤镜", AF_FILTERS)
show_group("外部库", LIBS)

# ================================================================ [C] 协议实测
print()
print("[C] 协议实测：`loadfile <伪 URL>` 看是「Protocol not found」还是连接错误")
PROBE_URLS = [
    ("http", "http://127.0.0.1:9/x.mp3"),
    ("https", "https://127.0.0.1:9/x.mp3"),
    ("rtsp", "rtsp://127.0.0.1:9/x"),
    ("rtmp", "rtmp://127.0.0.1:9/x"),
    ("smb", "smb://127.0.0.1/x.mp3"),
    ("nfs", "nfs://127.0.0.1/x.mp3"),
    ("ftp", "ftp://127.0.0.1/x.mp3"),
    ("icyx", "icyx://127.0.0.1:9/x"),
]


def proto_probe(dll_path):
    lib = _MpvLib.spawn(dll_path)
    h = lib.create({"config": "no", "terminal": "no", "msg-level": "all=info",
                    "vid": "no", "vo": "null", "idle": "yes", "ao": "null"})
    if not h:
        return {}
    lib.h = h
    lib.dll.mpv_request_log_messages(h, b"info")
    out = {}
    for tag, url in PROBE_URLS:
        lib.cmd("loadfile", url, "replace")
        msgs = []
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 1.2:
            for _ in range(200):
                eid, _e, data = lib.wait_event(0.0)
                if eid == 0:
                    break
                if eid == 2 and data:
                    try:
                        m = _mpv_event_log_message.from_address(data)
                        msgs.append(((m.level or b"?r").decode(),
                                     (m.text or b"").decode("utf-8", "replace").strip()))
                    except Exception:  # noqa: BLE001
                        pass
            time.sleep(0.05)
        blob = " ".join(t for _lv, t in msgs).lower()
        if "not found" in blob and ("protocol" in blob or "unsupported" in blob):
            out[tag] = "没有"
        elif msgs:
            out[tag] = "有（报错=%s）" % msgs[0][1][:52]
        else:
            out[tag] = "?"
        lib.cmd("stop")
        time.sleep(0.1)
    lib.terminate(h)
    return out


p_ours = proto_probe(OURS)
p_theirs = proto_probe(THEIRS)
for tag, _url in PROBE_URLS:
    print("  %-6s 我们: %-54s 他们: %s"
          % (tag, p_ours.get(tag, "?"), p_theirs.get(tag, "?")))

# ================================================================ 结论
print()
print("[结论]")
tap_ok = count_in(blobs["theirs"], "pcm-tap-frame") > 0
print("  · 他们这份带 `pcm-tap-frame` 抽头（音频版频谱的正解）：%s" % ("是" if tap_ok else "否"))
print("  · 体积：我们 %.2f MiB vs 他们 %.2f MiB"
      % (os.path.getsize(OURS) / 1048576.0, os.path.getsize(THEIRS) / 1048576.0))
print("  · 选项缺项（他们）：%s" % (miss_theirs or "无"))
