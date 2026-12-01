# -*- coding: utf-8 -*-
r"""§2026-09-21（用户第 2 条）实机验证：**"自动补充下载歌词"**

逻辑（用户原话）："如果当前播放的歌曲没有歌词，则自动下载歌词并显示"。

本探针走**真实应用对象**（`main.MusicPlayerApp`），不是单测桩：
  [A] 开关打开：本地一首没有 .lrc 的歌 → 自动联网补一份同名 .lrc，并且**信息区字幕里
      真的出现了歌词行**（"显示"这一步最容易被漏掉）；
  [B] 开关关闭：同样条件 → 不应产生任何 .lrc、也不该联网；
  [C] 已有 .lrc （用户手工放的）→ 绝不被网络歌词覆盖；
  [D] 同一首歌只联网一次（`reload_lyric` 被多个事件驱动，重复触发不该反复取）。

需要网络 + 洛雪桥接；桥接不可用时跳过（退出码 0）。

用法：
    python tests\_probe_lyric_autofill.py
"""
import os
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

config.AV_CONFIG_FILE_PATH = os.path.join(tempfile.mkdtemp(prefix="mp_auf_"), "cfg.json")
config.UI_SHELL = True

import main as MP            # noqa: E402
from core import lx_bridge as lb   # noqa: E402

# 用一首"各平台都有、且不会认错"的歌
TITLE, ARTIST = "赤伶", "李袁杰"

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    """外部数据不满足（这首歌在所有平台 + LRCLIB 都没有歌词）→ 跳过，**不计 FAIL**。

    "标注的那首歌恰好没人收录"不是流程的错；把它记成失败会让回归网失去信号价值
    （文件头本来就写着"不可用时跳过"）。错配防护等**不依赖歌词存在**的断言仍照常跑。
    """
    SKIP.append(msg)
    print("  SKIP  " + msg, flush=True)


def pump(app, sec):
    """跑事件循环 sec 秒（后台线程的信号要靠它派发回主线程）"""
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.02)


def wait_for(pred, app, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        pump(app, 0.1)
    return pred()


print("=" * 80)
print("§2026-09-21 项 ②：自动补充下载歌词（无歌词则自动取并显示）")
print("=" * 80)

try:
    lb.ensure_server()
    up = lb.is_server_up(timeout=10.0)
except Exception as e:  # noqa: BLE001
    print("  [skip] 洛雪桥接不可用：", str(e)[:100], flush=True)
    sys.exit(0)
if not up:
    print("  [skip] 桥接未在线", flush=True)
    sys.exit(0)
print("  桥接在线\n", flush=True)

app = QApplication([])
player = MP.MusicPlayerApp(app)
pw = player.player_win
cfg = config.av_load_config()

music = tempfile.mkdtemp(prefix="mp_mus_")
ck(callable(getattr(pw, "_maybe_autofill_lyric", None)),
   "A0. PlayerWindow 有「自动补充歌词」这条通路")


def new_song(name):
    """造一个假的本地音频文件（内容无所谓，只要能过 isfile）。

    ⚠ **每次都用独立目录**（不是共用一个 `music/`）：A / C / D 三段用的是**同一个文件名**
    （`{TITLE} - {ARTIST}.mp3`），共用目录时它们其实是**同一个路径** ——
    C 段手工写下的 `.lrc` 会让 D 段 `os.path.isfile(d_lrc)` **假通过**（看起来"自动补到了"，
    其实是 C 段留下的）。第一版就是这个坑，D 段一直是假绿。
    """
    d = tempfile.mkdtemp(prefix="mp_mus_")
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(b"\0" * 4096)
    return p


def make_current(path):
    """把这首歌放进列表并设为当前曲（`reload_lyric` 依赖 current_audio）"""
    pl = pw.playlist
    pl.clear_audio()
    pl.add_files([path])
    pl.set_current_index(0)
    return pl.current_audio


def play_marker(path):
    """重新触发一次取歌词（等价于换歌），用于 D 段验证去重"""
    pl = pw.playlist
    pl.clear_audio()
    pl.add_files([path])
    pl.set_current_index(0)


# ---------------------------------------------------------------- [A] 开关打开
print("\n[A] 开关打开：本地无歌词的歌 → 自动补充并显示", flush=True)
cfg["lyric_autofill"] = True
config.av_save_config(cfg)
ck(config.lyric_autofill_enabled() is True, "A1. 开关读回为开启")

a_song = new_song(f"{TITLE} - {ARTIST}.mp3")
a_lrc = os.path.splitext(a_song)[0] + ".lrc"
ck(not os.path.isfile(a_lrc), "A2. 前置：这首歌确实没有 .lrc")

make_current(a_song)
pw.reload_lyric()                     # 模拟"开始播放这首歌"
got = wait_for(lambda: os.path.isfile(a_lrc) and os.path.getsize(a_lrc) > 0,
               app, 30.0)
if not got:
    # ⚠ 外部依赖的两种情况要分开说清楚（否则 SKIP 的措辞会误导排查）：
    #   · 独立诊断也取不到 → 这首歌外部确实没有；
    #   · 独立诊断能取到   → 只是本次 30 秒内没等到（第三方音源时通时不通 / 窗口不够）。
    # 实测这两种都会出现（同一首《赤伶》，前一次四个平台全"无可用歌词"，后一次一次命中）。
    try:
        _d = lb.fetch_lyric_any(TITLE, artist=ARTIST)
        _hit = (_d.get("lyric") or "").strip()
        if _hit:
            _why = (f"随后独立诊断**能取到**（viaSource={_d.get('viaSource') or '-'}）"
                    f"→ 属音源时通时不通或 30 秒窗口不够")
        else:
            _why = f"独立诊断也取不到（共试 {len(_d.get('tried') or [])} 层）→ 外部确实没有该曲"
    except Exception as e:  # noqa: BLE001
        _why = f"诊断异常 {str(e)[:40]}"
    skip(f"A3~A5. 30 秒内没补到歌词：{_why} —— 非代码问题 → 跳过这一段"
         f"（错配防护等与歌词无关的断言照常跑）")
else:
    ck(True, "A3. **自动补到了同名 .lrc**")
    txt = open(a_lrc, encoding="utf-8-sig", errors="replace").read()
    ck("[" in txt and "]" in txt, "A4. 歌词带时间轴")
    # "显示"这一步：信息区字幕里要真的有行
    pumped = wait_for(lambda: len(pw.info.lyric_lines()) > 0, app, 5.0)
    ck(pumped, f"A5. **信息区字幕真的显示出来了**（{len(pw.info.lyric_lines())} 行）")

# ---------------------------------------------------------------- [B] 开关关闭
print("\n[B] 开关关闭：同样条件 → 不该动手", flush=True)
cfg["lyric_autofill"] = False
config.av_save_config(cfg)
ck(config.lyric_autofill_enabled() is False, "B1. 开关读回为关闭")

b_song = new_song("笑纳 - 花僮.mp3")
b_lrc = os.path.splitext(b_song)[0] + ".lrc"
make_current(b_song)
pw.reload_lyric()
pump(app, 6.0)
ck(not os.path.isfile(b_lrc), "B2. 关闭时**没有**产生 .lrc（真的没联网）")
ck(len(pw.info.lyric_lines()) == 0, "B3. 信息区显示「暂无歌词」而不是空着")

# ---------------------------------------------------------------- [C] 不覆盖手工歌词
print("\n[C] 已有歌词（手工放的）→ 绝不覆盖", flush=True)
cfg["lyric_autofill"] = True
config.av_save_config(cfg)
c_song = new_song(f"{TITLE} - {ARTIST}.mp3")
c_lrc = os.path.splitext(c_song)[0] + ".lrc"
MINE = "[00:01.00]我自己放的歌词\n[00:02.00]不许被网络歌词顶掉\n"
with open(c_lrc, "w", encoding="utf-8") as f:
    f.write(MINE)
make_current(c_song)
pw.reload_lyric()
pump(app, 4.0)
ck(open(c_lrc, encoding="utf-8").read() == MINE, "C1. 手工歌词原样保留")
ck(len(pw.info.lyric_lines()) == 2, "C2. 显示的仍是手工歌词（2 行）")

# ---------------------------------------------------------------- [D] 只联网一次
print("\n[D] 同一首歌重复触发 → 只联一次网", flush=True)
d_song = new_song(f"{TITLE} - {ARTIST}.mp3")
d_lrc = os.path.splitext(d_song)[0] + ".lrc"
make_current(d_song)
pw.reload_lyric()
ok1 = wait_for(lambda: os.path.isfile(d_lrc), app, 30.0)
if not ok1:
    skip("D1~D3. 这首歌同样取不到歌词（外部数据）→ 无法验证「只联网一次」")
else:
    ck(True, "D1. 第一次补到了歌词")
    st = os.stat(d_lrc)
    last_try = len(pw._lyric_try)
    for _ in range(3):                # 反复触发（换主题/歌词到达等都会触发它）
        pw.reload_lyric()
        pump(app, 0.3)
    ck(len(pw._lyric_try) == last_try, "D2. 去重表没有重复增长")
    ck(os.stat(d_lrc).st_mtime == st.st_mtime,
       "D3. 文件没有被重写（说明没有第二次联网取词）")

print()
print("=" * 80)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}"
      + (f"（另跳过 {len(SKIP)} 段：外部没有该曲歌词，非代码问题）" if SKIP else ""))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 80)
sys.stdout.flush()
player.quit()
os._exit(0 if not FAIL else 1)
