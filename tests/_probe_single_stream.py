# -*- coding: utf-8 -*-
"""单播放流约束：本播放器任何时刻只允许一首在响。

用户反馈："播放时偶尔出现两个歌曲同时播放，应该是列表循环方面的问题"。
这里把三类成因逐个钉死（都是**真引擎 + 真文件**，不是看代码猜）：

  A. **换源必先断开旧源**：`stop()` 在 Qt FFmpeg 后端是异步的，紧接着 setSource
     新文件时旧解码器可能还在推音频 → 两首叠着响。断言每次换源都走了 `_detach_source()`
     （它会 `setSource(QUrl())` 强制卸载），且本地↔在线互切也走同一条路。
  B. **丢弃上一个源迟到的 EndOfMedia**：换源后新源还没加载，却收到"播完" ——
     那是旧源的迟到通知。若照它切下一首，会重复起播/跳曲，极端情况叠着响。
  C. **单曲循环先 seek 回 0 再播**：直接 play() 时后端可能停在末尾，立刻又报
     EndOfMedia → 反复起播（听感"卡着/叠着响"）。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtMultimedia import QMediaPlayer  # noqa: E402

app = QApplication([])

from core.audio_engine import AudioEngine  # noqa: E402
from core.playlist import Playlist  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def pump(sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.02)


def npath(p):
    """规范化路径再比较：`QUrl.toLocalFile()` 在 Windows 上给的是正斜杠形式，
    直接与 os 路径比会"看着一样却不相等"。"""
    return os.path.normcase(os.path.normpath(str(p or "")))


def cur_src(player):
    return npath(player.source().toLocalFile())


# ---------------------------------------------------------------- 素材
SRC_D = r"D:\AVPlayer\download\music"
files = []
if os.path.isdir(SRC_D):
    for fn in sorted(os.listdir(SRC_D)):
        if fn.lower().endswith((".mp3", ".m4a", ".flac")):
            files.append(os.path.join(SRC_D, fn))
print("=" * 74)
print(f"单播放流约束（素材 {len(files)} 个真实音频）")
print("=" * 74)
if len(files) < 2:
    print("素材不足，跳过")
    sys.exit(0)

pl = Playlist()
pl.load(files[:3], 0)
eng = AudioEngine(pl)

# 顺带验证 `load()` 会把路径字符串转成 MediaItem（否则后面 next() 会在 item.file_path 炸）
ck(all(hasattr(it, "file_path") for it in pl.audio_playlist),
   f"0. load(路径字符串) 已转成 MediaItem（{len(pl.audio_playlist)} 项）")

# 统计换源次数（包住 _detach_source）
calls = []
_real_detach = eng._detach_source


def _spy_detach():
    calls.append(1)
    return _real_detach()


eng._detach_source = _spy_detach

# ---------------------------------------------------------------- A
print("\n[A] 换源必先断开旧源", flush=True)
n0 = len(calls)
eng.play_file(files[0])
ck(len(calls) == n0 + 1, f"A1. play_file 前先断源（调用 {len(calls) - n0} 次）")
ck(cur_src(eng._audio_player) == npath(files[0]),
   f"A2. 当前源 = 第 1 首（{os.path.basename(eng._audio_player.source().toLocalFile())}）")

n1 = len(calls)
eng.play_file(files[1])
ck(len(calls) == n1 + 1, "A3. 再换一首仍然先断源")
ck(cur_src(eng._audio_player) == npath(files[1]),
   "A4. 当前源 = 第 2 首（旧源已被替换，不会两首并存）")

# 本地 → 在线（这条路径原先**不**清源，是最可能导致叠着响的地方）
n2 = len(calls)
eng.play_url("http://127.0.0.1:1/nope.mp3", "在线测试")
ck(len(calls) == n2 + 1, "A5. 本地 → 在线 也先断源（原先这条路径不清源）")
ck(eng.is_online_playing(), "A6. 在线流标记已置位")
eng.stop()
n3 = len(calls)
eng.play_file(files[2])
ck(len(calls) == n3 + 1, "A7. 在线 → 本地 同样先断源")
ck(not eng.is_online_playing(), "A8. 在线标记已清（本地曲不残留在线语义）")

# ---------------------------------------------------------------- B
print("\n[B] 丢弃上一个源迟到的 EndOfMedia", flush=True)
eng.stop()
pl.load(files[:3], 1)
eng.play_file(files[1])
ck(eng._src_ready is False, "B1. 刚换源时 _src_ready=False（新源还没加载）")
idx_before = pl.current_audio_index
eng._on_status(QMediaPlayer.EndOfMedia)      # 模拟旧源迟到的"播完"
ck(pl.current_audio_index == idx_before,
   f"B2. 收到迟到的 EndOfMedia **不切歌**（仍停在第 {pl.current_audio_index} 首，"
   f"原第 {idx_before} 首）")
ck(cur_src(eng._audio_player) == npath(files[1]),
   "B3. 当前源没被改掉（没有重复起播）")

# AUD-038：新源已经 Loaded（_src_ready=True）时，旧源迟到的 EndOfMedia 仍要拦住。
# 判据是"位置离结尾还远 + 刚换源不久"，所以这里模拟"刚换源、刚起播 2.5 秒"。
print("\n[B1] 新源已 ready 后，旧源迟到的 EndOfMedia 仍不能切歌", flush=True)
eng.play_file(files[0])
pump(2.5)
ck(eng._src_ready is True, "B1a. 真实播放后 _src_ready=True（源确实加载了）")
idx_stale = pl.current_audio_index
eng._switch_ts = time.monotonic()          # 模拟"刚刚换源"
eng._on_status(QMediaPlayer.EndOfMedia)
ck(pl.current_audio_index == idx_stale,
   f"B1b. 位置还在开头时收到 EndOfMedia → 不切歌（仍第 {pl.current_audio_index} 首）")
ck(cur_src(eng._audio_player) == npath(files[0]),
   "B1c. 当前源没被改掉")

# 反例：真正播完（换源已过去很久、位置接近结尾）时，EndOfMedia 必须被正常处理
print("\n[B2] 真播完的 EndOfMedia 必须正常处理", flush=True)
eng._switch_ts = time.monotonic() - 10.0   # 模拟已播放很久
idx0 = pl.current_audio_index
eng._on_status(QMediaPlayer.EndOfMedia)
ck(pl.current_audio_index != idx0,
   f"B5. 正常播完后会切下一首（{idx0} → {pl.current_audio_index}）")
eng.stop()

# ---------------------------------------------------------------- C
print("\n[C] 单曲循环先 seek 回 0 再播", flush=True)
pl.load(files[:3], 0)
pl.audio_loop_mode = "one"
eng.play_file(files[0])
pump(2.5)
ck(eng._src_ready is True, "C1. 源已加载")
pos_calls = []
_real_setpos = eng._audio_player.setPosition


def _spy_setpos(v):
    pos_calls.append(int(v))
    return _real_setpos(v)


eng._audio_player.setPosition = _spy_setpos
plays = []
_real_play = eng._audio_player.play


def _spy_play():
    plays.append(1)
    return _real_play()


eng._audio_player.play = _spy_play
try:
    eng._on_status(QMediaPlayer.EndOfMedia)
finally:
    eng._audio_player.setPosition = _real_setpos
    eng._audio_player.play = _real_play
ck(0 in pos_calls, f"C2. 单曲循环时先 setPosition(0)（实测调用 {pos_calls}）")
ck(bool(plays), "C3. 然后才 play()")
ck(pl.current_audio_index == 0, f"C4. 不切歌，仍在第 0 首（{pl.current_audio_index}）")
eng.stop()

# ---------------------------------------------------------------- D
print("\n[D] 汇总：一次切歌只应换一次源", flush=True)
eng.stop()
pl.load(files[:3], 0)
n_before = len(calls)
eng.play_index(2)
eng.play_index(0)
pump(0.4)
n_made = len(calls) - n_before
ck(n_made == 2, f"D1. 两次切歌 = 两次断源（实测 {n_made}）")
ck(cur_src(eng._audio_player) == npath(files[0]), "D2. 最终源 = 最后一次点的那首")
ck(not eng.is_online_playing(), "D3. 仍是本地播放语义")
eng.stop()

print("\n" + "=" * 74)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
