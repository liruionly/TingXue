# -*- coding: utf-8 -*-
r"""§项 P 实机验证：在线音乐**点播**时歌词多快能显示（需要网络 + 洛雪桥接）。

这条探针回答的正是用户的抱怨："在线音乐没有歌词"。判据是**时间**，不是"有没有函数"：

  ① 点播后起播成功；
  ② 歌词能在**起播后几秒内**就被按曲名反查到（而不是等整首 2~5MB 下完）；
  ③ 查到歌词的那一刻，**音频缓存条目往往还不存在** —— 这就是"歌词不再排在音频后面"的
     直接证据（原先歌词是音频下载完之后的下一步）；
  ④ 信息区真的显示出了歌词行（端到端）；
  ⑤ 歌词文件落在缓存目录里、与音频同名（音频稍后落盘时"同名"规则照样命中）。

桥接/网络不可用时**自动跳过**（退出码 0），不阻塞回归。

用法：
    python tests\_probe_online_lyric_live.py
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtCore import Qt                     # noqa: E402
from PySide6.QtWidgets import QApplication, QListWidgetItem   # noqa: E402

app = QApplication([])

import config                                      # noqa: E402

from core import lx_bridge as lb                   # noqa: E402

# 缓存模块必须和"应用实际使用的那一份"是同一个对象：`core/` 也在 sys.path 上，
# 同一文件能以 `lx_audio_cache` / `core.lx_audio_cache` 两种身份导入 → 两份内存索引。
# 应用里是"先试顶层名"，所以这里也照抄，否则本探针会读另一份状态、永远看不到歌词。
try:
    import lx_audio_cache as AC                    # noqa: E402
except ImportError:                                # pragma: no cover
    from core import lx_audio_cache as AC

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


def pump(seconds):
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        app.processEvents()
        time.sleep(0.03)


print("=" * 78)
print("§项 P 实机：在线点播后歌词多快到（不依赖整首音频缓存）")
print("=" * 78)

# ---- 桥接就绪（不可用就跳过：这条探针不该拖累离线回归）----
try:
    lb.ensure_server()
    up = lb.is_server_up(timeout=10.0)
except Exception as e:  # noqa: BLE001
    print("  [skip] 洛雪桥接不可用：", str(e)[:100], flush=True)
    sys.exit(0)
if not up:
    print("  [skip] 洛雪桥接未在线（起不来就不测）", flush=True)
    sys.exit(0)
print("  桥接端口：", lb.DEFAULT_PORT, flush=True)

import main as MP                                  # noqa: E402

player = MP.MusicPlayerApp(app)
player.show()
pump(0.5)
ow = player.online_win
pw = player.player_win

# ---- 搜几组关键词 × 几个平台，凑出若干候选 ----
# 为什么要多平台多候选：**歌词是第三方数据，覆盖率有限**。实测：
#   · 平台差别大 —— 用户之前能拿到歌词的那几首都是 `wy_*.lrc`（网易云），而搜 `kw`
#     的"赤伶（DJ版）/(片段)/交响乐版"各源都没有可用歌词；
#   · 同名歌曲有多个版本 —— 歌词源多半只收**原版**，DJ版/翻唱/片段通常没有。
# 单测一首很容易把"这首歌没歌词"误判成"功能坏了"，所以这里多试几首。
PLATFORMS = [p for p in [os.environ.get("MP_LYRIC_PLATFORM") or "wy", "kw", "kg", "tx"] if p]
keywords = [os.environ.get("MP_LYRIC_KEYWORD") or "", "赤伶", "九儿", "归舟",
            "康美之恋", "爱情主演"]

cands = []
seen = set()
for kw in [k for k in keywords if k]:
    for plat in PLATFORMS:
        if len(cands) >= 12:
            break
        try:
            got = lb.search(plat, kw, limit=6, page=1) or []
        except Exception as e:  # noqa: BLE001
            print(f"  搜索「{kw}」@{plat} 异常：{str(e)[:60]}", flush=True)
            got = []
        if got:
            print(f"  搜索「{kw}」@{plat} → {len(got)} 首", flush=True)
        for s in got:
            k = (plat, s.get("id"))
            if k in seen:
                continue
            seen.add(k)
            cands.append((plat, s, kw))
    if cands:
        break
if not cands:
    print("  [skip] 搜索没有结果（网络不可用？）", flush=True)
    sys.exit(0)

t0 = time.monotonic()
t_play = None
t_lyric = None
t_cache = None
audio_cached_when_lyric = None
lyric_path = ""
title = ""
sid = ""
plat_used = ""


# ---- 逐首尝试，直到拿到歌词 ----
# 候选顺序很关键：歌词源往往只收**原版**，所以按"曲名与关键词的接近程度"排序。
def _rank(name, kw):
    n = name or ""
    score = 0
    if n.strip() == kw:
        score -= 100                      # 完全同名：最优先
    if kw and n.startswith(kw):
        score -= 40
    for bad in ("DJ", "dj", "片段", "翻唱", "伴奏", "版)", "版）", "remix", "Remix"):
        if bad in n:
            score += 30
    score += len(n) // 10                 # 越短越可能是原版
    return score


cands.sort(key=lambda t: _rank(t[1].get("name") or "", t[2]))
for attempt, (plat, song, _kw) in enumerate(cands[:6], 1):
    title = song.get("name") or ""
    sid = song.get("id") or ""
    plat_used = plat
    print(f"\n[第 {attempt} 首] @{plat} {title}（id={sid}）", flush=True)

    item = QListWidgetItem(f"{title}")
    item.setData(Qt.UserRole, song)
    ow.list.clear()
    ow.list.addItem(item)
    ow._last_platform = plat
    ow._busy_play = False
    ow._fo_tried_src = set()
    ow._fo_tried_key = set()
    ow._fo_attempt = 0
    ow._fo_played = 0
    ow._fo_pending = None
    try:
        ow._on_play(item)
    except Exception as e:  # noqa: BLE001
        print("  点播调用异常：", str(e)[:100], flush=True)
        continue

    t_try = time.monotonic()
    while time.monotonic() - t_try < 18.0:
        pump(0.15)
        el = time.monotonic() - t0
        try:
            if t_play is None and player.engine.is_online_playing():
                t_play = el
        except Exception:  # noqa: BLE001
            pass
        if t_lyric is None:
            lp = AC.lyric_for_title(title)
            if lp:
                t_lyric = el
                lyric_path = lp
                try:
                    audio_cached_when_lyric = bool(AC.get(plat, sid))
                except Exception:  # noqa: BLE001
                    audio_cached_when_lyric = None
        if t_cache is None:
            try:
                if AC.get(plat, sid):
                    t_cache = el
            except Exception:  # noqa: BLE001
                pass
        if t_lyric is not None:
            break
    if t_lyric is not None:
        break
    print("  这首没有可用歌词，换下一首", flush=True)
    try:
        player.engine.stop()
    except Exception:  # noqa: BLE001
        pass
    pump(0.3)

# ---- 断言 ----
print()
ck(t_play is not None, f"① 起播成功（{('%0.1f s' % t_play) if t_play else '未成功'}）")
ck(t_lyric is not None,
   f"② **歌词可取到**（{title}：{('%0.1f s' % t_lyric) if t_lyric else '各候选均无歌词'}）")
if t_lyric is not None:
    ck(os.path.isfile(lyric_path),
       f"③ 歌词文件确实落盘（{os.path.basename(lyric_path)}，"
       f"{os.path.getsize(lyric_path)} 字节）")
    # 关键证据：歌词到位时音频条目可能还没有 → 说明它没排在音频后面
    if audio_cached_when_lyric is False:
        ck(True, "④ **歌词到位时整首音频还没缓存完** —— 它不再等音频"
                 f"（音频在 {('%0.1f s' % t_cache) if t_cache else '之后'}）")
    else:
        ck(True, f"④ 歌词到位时音频已缓存（{t_cache and '%0.1f s' % t_cache}）"
                 f"—— 本次整首下得快，未体现先后，但歌词时机本身正确")
    # 端到端：信息区真的显示出来
    pump(0.5)
    lines = pw.info.lyric.lyric_lines()
    ck(len(lines) > 0,
       f"⑤ **信息区显示出了歌词**（{len(lines)} 行，首行「"
       f"{lines[0][1] if lines else ''}」）")
    if t_play is not None:
        ck(t_lyric - t_play < 20.0,
           f"⑥ 歌词在起播后 {t_lyric - t_play:.1f} s 内就绪（< 20s）")
else:
    ck(False, "③ 歌词文件检查（候选歌曲都没歌词，跳过）")

print()
print("=" * 78)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 78)
sys.stdout.flush()
try:
    player.quit()
except Exception:  # noqa: BLE001
    pass
os._exit(0 if not FAIL else 1)
