# -*- coding: utf-8 -*-
r"""§8.236 封面写入安全探针 —— "小码率歌曲写封面把文件写坏"的回归。

用户实测（2026-11-06）：`D:\Music\来世不再邂逅 (现场版) - 彭妃妃.mp3` 写封面后
不能播放。根因不是"小码率"，而是**扩展名与真实容器不符**：文件真身是 MP4(mp42)，
名字却叫 .mp3。旧实现按扩展名走 `_embed_mp3()`，往 MP4 前面硬塞了一个 52 KB 的
ID3v2 头，`ftyp`/`moov` 整体后移，播放器找不到 moov 就认为文件坏了。

本探针覆盖：
  [A] 容器嗅探：真 mp3 / MP4 伪装 .mp3 / flac / 跳过前置 ID3
  [B] MP4 伪装 .mp3 写封面后**仍可解码**（旧实现必挂）
  [C] 真 mp3 写封面后仍可解码
  [D] `has_cover` / `read_cover` 对伪装文件也能读到
  [E] 不支持容器被拒绝（wav）
  [F] 坏容器（截断 mp4）写入失败时**原文件字节一个不变**
  [G] 不残留 `.txcover.tmp`

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_pic_embed_guard.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from core import pic_embed as pe          # noqa: E402

PASS, FAIL = [], []
_NOWIN = 0x08000000 if os.name == "nt" else 0


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def ffmpeg_make(path, codec, extra=()):
    """用项目自带 ffmpeg 生成一段 2 秒静音样本"""
    exe = os.path.join(ROOT, "bin", "ffmpeg.exe")
    cmd = [exe, "-y", "-hide_banner", "-v", "error",
           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "2",
           "-c:a", codec, *extra, path]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       creationflags=_NOWIN)
    return r.returncode == 0 and os.path.isfile(path) and os.path.getsize(path) > 1000


def dur(path, kind):
    return pe._audio_length(path, kind)


def bytes_of(path):
    with open(path, "rb") as f:
        return f.read()


# 一张"够长"的最小 JPEG（写入时不校验像素，只要 > 64 字节且头像 JPEG）
IMG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\x00" * 512

tmp = tempfile.mkdtemp(prefix="mp_guard_")
print("=" * 88)
print("§8.236 封面写入安全：容器嗅探 + 绝不写坏原文件")
print("=" * 88)
print(f"临时目录：{tmp}", flush=True)

# 样本
mp3 = os.path.join(tmp, "真实.mp3")
m4a = os.path.join(tmp, "真实.m4a")
flac = os.path.join(tmp, "真实.flac")
wav = os.path.join(tmp, "真实.wav")
made_mp3 = ffmpeg_make(mp3, "libmp3lame", ("-b:a", "32k"))
made_m4a = ffmpeg_make(m4a, "aac", ("-b:a", "32k"))
made_flac = ffmpeg_make(flac, "flac")
made_wav = ffmpeg_make(wav, "pcm_s16le")
print(f"样本：mp3={made_mp3} m4a={made_m4a} flac={made_flac} wav={made_wav}", flush=True)

# ---- A. 容器嗅探 ----
print("\n[A] 容器嗅探（不看扩展名）", flush=True)
ck(pe.sniff_container(mp3) == "mp3", f"A1. 真 mp3 → {pe.sniff_container(mp3)}")
ck(pe.sniff_container(m4a) == "mp4", f"A2. 真 m4a → {pe.sniff_container(m4a)}")
ck(pe.sniff_container(flac) == "flac", f"A3. 真 flac → {pe.sniff_container(flac)}")

mask = os.path.join(tmp, "伪装成mp3.mp3")
shutil.copyfile(m4a, mask)
ck(pe.sniff_container(mask) == "mp4",
   f"A4. **MP4 内容 + .mp3 扩展名 → {pe.sniff_container(mask)}**（这正是用户那首的结构）")
ck(pe.resolved_kind(mask) == "mp4", f"A5. resolved_kind 也认 mp4 → {pe.resolved_kind(mask)}")

# 跳过前置 ID3 再嗅探：手工拼一个 "ID3 头 + 512 字节空标签 + mp3"
fake_id3 = bytearray(10 + 512)
fake_id3[0:3] = b"ID3"
fake_id3[3] = 4
fake_id3[6:10] = bytes([0, 0, (512 >> 7) & 0x7F, 512 & 0x7F])
with open(mp3, "rb") as f:
    body = f.read()
with open(os.path.join(tmp, "前置ID3.mp3"), "wb") as f:
    f.write(bytes(fake_id3) + body)
ck(pe.sniff_container(os.path.join(tmp, "前置ID3.mp3")) == "mp3",
   f"A6. 跳过前置 ID3v2 后仍认 mp3 → "
   f"{pe.sniff_container(os.path.join(tmp, '前置ID3.mp3'))}")

# ---- B. MP4 伪装 .mp3 写封面（用户踩坑场景）----
print("\n[B] MP4 伪装 .mp3：写封面后必须仍可解码", flush=True)
d0 = dur(mask, "mp4")
ok, why = pe.embed_cover_bytes_ex(mask, IMG)
ck(ok, f"B1. 写入成功（理由：{why or '无'}）")
d1 = dur(mask, "mp4")
ck(d1 > 0 and abs(d1 - d0) < 0.2,
   f"B2. 写入后音频时长不变：{d0:.2f}s → {d1:.2f}s")
head = bytes_of(mask)[:12]
ck(head[4:8] == b"ftyp", f"B3. 文件头仍是 MP4（没有被塞 ID3）：{head.hex(' ')}")
ck(bytes_of(mask)[:3] != b"ID3", "B4. **文件开头不再是 ID3**（旧实现必挂在这儿）")
ck(dur(mask, "mp3") == 0,
   "B5. 反向确认：按 mp3 解析确实读不出（说明它从来就不是 mp3）")

# 第二次写（覆盖已有封面）也要稳
ok2, why2 = pe.embed_cover_bytes_ex(mask, IMG + b"\x01" * 32)
ck(ok2 and abs(dur(mask, "mp4") - d0) < 0.2,
   f"B6. 重复写入（覆盖封面）后时长仍 {dur(mask, 'mp4'):.2f}s（{why2 or '无'}）")

# ---- C. 真 mp3 ----
print("\n[C] 真 mp3 写封面", flush=True)
p0 = dur(mp3, "mp3")
ok, why = pe.embed_cover_bytes_ex(mp3, IMG)
ck(ok, f"C1. 写入成功（{why or '无'}）")
ck(abs(dur(mp3, "mp3") - p0) < 0.2,
   f"C2. 时长不变：{p0:.2f}s → {dur(mp3, 'mp3'):.2f}s")
ck(bytes_of(mp3)[:3] == b"ID3", "C3. 真 mp3 确实写了 ID3v2")
ck(pe.sniff_container(mp3) == "mp3", "C4. 写完仍被识别为 mp3")

# ---- D. 读封面 ----
print("\n[D] has_cover / read_cover 对伪装文件也有效", flush=True)
ck(pe.has_cover(mask), "D1. 伪装 .mp3 的 has_cover = True")
cov = pe.read_cover(mask)
ck(bool(cov) and len(cov) > 64, f"D2. 伪装 .mp3 的 read_cover 取到 {len(cov) if cov else 0} 字节")
ck(pe.has_cover(mp3), "D3. 真 mp3 的 has_cover = True")

# ---- E. 不支持容器 ----
print("\n[E] 不支持容器", flush=True)
if made_wav:
    okw, whyw = pe.embed_cover_bytes_ex(wav, IMG)
    ck(not okw and "不支持" in whyw, f"E1. wav 被拒绝：{whyw}")

# ---- F. 坏容器写入失败时原文件不变 ----
print("\n[F] 坏容器：失败也绝不能动原文件", flush=True)
broken = os.path.join(tmp, "截断.mp3")
with open(m4a, "rb") as f:
    head_part = f.read(1200)          # 只有 ftyp/moov 头，没有完整数据
with open(broken, "wb") as f:
    f.write(head_part)
ck(pe.sniff_container(broken) == "mp4", f"F0. 截断样本仍嗅探为 {pe.sniff_container(broken)}")
before = bytes_of(broken)
okb, whyb = pe.embed_cover_bytes_ex(broken, IMG)
after = bytes_of(broken)
ck(not okb, f"F1. 写入被判定失败（{whyb}）")
ck(before == after, "F2. **原文件字节完全未变**（旧实现会直接写坏）")

# ---- G. 临时副本不残留 ----
print("\n[G] 不残留临时副本", flush=True)
left = [n for n in os.listdir(tmp) if n.endswith(".txcover.tmp")]
ck(not left, "G1. 目录里没有 .txcover.tmp", str(left))

print()
print("=" * 88)
print(f"结果：通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()

try:
    shutil.rmtree(tmp, ignore_errors=True)
except Exception:  # noqa: BLE001
    pass
os._exit(0 if not FAIL else 1)
