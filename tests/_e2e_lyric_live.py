# -*- coding: utf-8 -*-
"""端到端：**真实播放**驱动歌词自动换行（不手动设位置）。

为什么值得单列一个真播用例：前面分别验过"解析对不对""换曲能不能取到词"
"设位置能不能定位"，但只有这一条能证明整条链路真的通了 ——

    真引擎位置 → 主窗 200ms 刷新 → 歌词当前行自动前进

这也是本轮需求（倒计时换成歌词）的核心验收点。用真实音频、真实计时，
约 12 秒。
"""
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(
    tempfile.mkdtemp(prefix="mp_lylive_cfg_"), "cfg.json")

import main as MP  # noqa: E402

app = QApplication(sys.argv)
app.setQuitOnLastWindowClosed(False)

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


# ---------------------------------------------------------------- 素材
SRC = r"D:\AVPlayer\download\music"
srcs = []
if os.path.isdir(SRC):
    srcs = sorted(f for f in os.listdir(SRC) if f.lower().endswith(".mp3"))
if not srcs:
    print("没有素材，跳过")
    sys.exit(0)

TMP = tempfile.mkdtemp(prefix="mp_lylive_")
audio = os.path.join(TMP, srcs[0])
shutil.copyfile(os.path.join(SRC, srcs[0]), audio)

# 每 2 秒一句：9 秒内能观察到多次换行
with open(os.path.splitext(audio)[0] + ".lrc", "w", encoding="utf-8-sig",
          newline="\n") as f:
    for i in range(6):
        f.write(f"[00:{i * 2:02d}.00]第{i}句\n")

print("=" * 70)
print("真实播放 → 歌词自动换行")
print("=" * 70)

player = MP.MusicPlayerApp(app)
player.show()
player.playlist.load([audio], 0)
app.processEvents()
player.player_win.reload_lyric()
app.processEvents()

info = player.player_win.info
lines = info.lyric_lines()

print("\n>>> 开始播放，观察歌词是否自动前进", flush=True)
player._play_index(0)

seen = []
t0 = time.monotonic()
while time.monotonic() - t0 < 9.0:
    app.processEvents()
    time.sleep(0.03)
    pos = player.engine.position()
    idx = info.lyric.current_index()
    last = seen[-1][1] if seen else None
    if idx != last:
        seen.append((pos, idx))
        txt = lines[idx][1] if 0 <= idx < len(lines) else ""
        print(f"    pos={pos:>6}ms  行号={idx}  {txt}", flush=True)

dur = player.engine.duration()
print(f"\n引擎时长：{dur}ms", flush=True)

# ---------------------------------------------------------------- 断言
ck(dur > 0, f"1. 真的在播（时长 {dur}ms）")
ck(len(lines) == 6, f"2. 歌词已装载（{len(lines)} 行）")
ck(len(seen) >= 3, f"3. 播放中歌词**自动**换行 ≥3 次（实测 {len(seen)} 次）")
idxs = [i for _, i in seen]
ck(idxs == sorted(idxs), f"4. 行号单调递增（{idxs}）")
ck(bool(idxs) and max(idxs) >= 2, f"5. 推进到第 2 句之后（最高 {max(idxs) if idxs else -1}）")
# 对齐校验：每次换行都发生在对应时间点附近（容差 1.2s，覆盖 200ms 刷新粒度）
aligned = []
for pos, idx in seen:
    if 0 <= idx < len(lines):
        want = idx * 2000
        aligned.append(abs(pos - want) <= 1200)
ck(all(aligned), f"6. 换行时机与时间戳对齐（偏差 ≤1.2s，{aligned}）")

player.engine.stop()
player.quit()
app.processEvents()

print()
print("=" * 70)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 70)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
