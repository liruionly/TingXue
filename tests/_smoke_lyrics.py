# -*- coding: utf-8 -*-
"""歌词：解析 + 找词 + 信息区显示同步（离线）。

覆盖：
  A. `parse_lrc`：各种时间标签形态 / 一句多时间戳 / 元信息忽略 / 无时间戳忽略 / 排序 / 去重
  B. `index_at`：按播放位置定位当前行（含边界）
  C. 编码：UTF-8 带 BOM / GBK 都能读
  D. `load_for`：按"与音频同名"找到 .lrc
  E. `lyric_for_title`：在线远端直流的兜底（按曲名反查缓存索引）
  E2.（§项 P）歌词**在音频还没缓存时**就能按曲名反查到 + 孤儿歌词清理
  F. `LyricLabel`：换词 / 按位置推进 / **行号没变不重绘**
  G. 整机：换曲会重新取词，信息区真的拿到歌词行
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])

import config  # noqa: E402

# 隔离配置：本用例会构造完整 app（可能落盘），不能改到用户的真实配置
config.AV_CONFIG_FILE_PATH = os.path.join(
    tempfile.mkdtemp(prefix="mp_ly_cfg_"), "cfg.json")

from core import lyrics as LY  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


# ---------------------------------------------------------------- A 解析
print("=" * 74)
print("歌词解析")
print("=" * 74)
print("\n[A] parse_lrc 各种形态", flush=True)

SAMPLE = """[ti:测试]
[ar:歌手]
[00:00.00] 作词 : 某人
[00:12.34]第一句
[00:15.340]第二句（三位小数）
[00:20]第三句（无小数）
[00:25.5]第四句（一位小数）
[01:02:03.45]第五句（酷狗形态，应由 fixKgLyric 拍平）
[00:30.00][00:40.00]副歌复用同一句
这一行没有时间戳，应被忽略

[00:50.10]第六句
"""
lines = LY.parse_lrc(SAMPLE)
print(f"    解析出 {len(lines)} 行：{lines}", flush=True)

ck(len(lines) > 0, f"A1. 解析出内容（{len(lines)} 行）")
times = [ms for ms, _ in lines]
ck(times == sorted(times), "A2. 按时间升序")
ck((12340, "第一句") in lines, "A3. [00:12.34] → 12340ms")
ck((15340, "第二句（三位小数）") in lines, "A4. 三位小数按毫秒算")
ck((20000, "第三句（无小数）") in lines, "A5. 无小数按整秒算")
ck((25500, "第四句（一位小数）") in lines, "A6. 一位小数按分秒算")
ck(any("第五句" in t for _, t in lines), "A7. [01:02:03.45] 这种三段式也能解析")
ck(sum(1 for _, t in lines if "副歌复用同一句" == t) == 2,
   "A8. 一句多时间戳 → 产出两条")
ck(any("作词" in t for _, t in lines),
   "A9. 00:00 的作词/作曲行也会显示（与多数播放器一致，不做过滤）")
ck(all(not t.startswith("[ti") and not t.startswith("[ar") for _, t in lines),
   "A10. [ti:] / [ar:] 这类标签被忽略")
ck(all("没有时间戳" not in t for _, t in lines), "A11. 纯文本行被忽略")

# 空/异常输入
ck(LY.parse_lrc("") == [], "A12. 空文本 → 空列表")
ck(LY.parse_lrc(None) == [], "A13. None → 空列表")
ck(LY.parse_lrc("[00:01.00]") == [], "A14. 只有时间没有内容 → 跳过")
ck(LY.parse_lrc("[00:01.00]x\n[00:01.00]x") == [(1000, "x")],
   "A15. 同时间同内容重复项被合并")
ck(LY.parse_lrc("[00:05.00]b\n[00:01.00]a") == [(1000, "a"), (5000, "b")],
   "A16. 乱序输入会被排序")

# 2026-11-30（用户截图）：标准增强 LRC（腾讯等源）每字前面带 <mm:ss.xxx>。
# 显示文本必须剥掉标签；逐字进度要能吃这串标签（不再只认 [wx:]）。
_ENH = ("[00:02.196]<00:02.196>周<00:02.562>杰<00:02.928>伦<00:03.294>\n"
        "[00:06.588]词<00:07.686>：<00:08.784>方<00:09.882>文<00:10.980>山\n")
_enh_lines, _enh_chars = LY.parse_lrc_ex(_ENH)
ck(_enh_lines == [(2196, "周杰伦"), (6588, "词：方文山")],
   "A17. 行内 <mm:ss.xxx> 从显示文本里剥离", f"{_enh_lines}")
ck(len(_enh_chars) == 2 and _enh_chars[0][1] == "周杰伦"
   and [s for s, _d, _t in _enh_chars[0][2]] == [0, 366, 732],
   "A18. 标准增强 LRC 解析成真逐字时间戳", f"{_enh_chars[:1]}")
_frac = LY.karaoke_frac(_enh_lines,
                        {(c[0], c[1]): c[2] for c in _enh_chars},
                        0, 2196 + 183)
ck(abs(_frac - (0.5 / 3)) < 1e-6, "A19. 增强 LRC 逐字进度按字走", f"{_frac}")
ck(LY.parse_lxlyric("[00:00.000]<0,500>你<500,500>好") ==
   [(0, "你好", [(0, 500, "你"), (500, 500, "好")])],
   "A20. [wx:] 相对格式不受影响")
ck(LY.has_word_lyric(_ENH), "A21. 标准增强 LRC 识别为逐字歌词")
ck(not LY.has_word_lyric("[00:01.00]普通歌词"),
   "A22. 普通 LRC 不会误报逐字")

print("\n[B] index_at 定位当前行", flush=True)
L = [(1000, "a"), (5000, "b"), (9000, "c")]
ck(LY.index_at(L, 0) == -1, "B1. 还没到第一句 → -1")
ck(LY.index_at(L, 999) == -1, "B2. 差一点 → -1")
ck(LY.index_at(L, 1000) == 0, "B3. 正好等于第一句 → 0")
ck(LY.index_at(L, 4999) == 0, "B4. 两行之间 → 上一行")
ck(LY.index_at(L, 5000) == 1, "B5. 正好等于第二句 → 1")
ck(LY.index_at(L, 999999) == 2, "B6. 超出末句 → 最后一行")
ck(LY.index_at([], 100) == -1, "B7. 空列表 → -1")
ck(LY.index_at(L, None) == -1, "B8. None → -1")

print("\n[C] 编码兼容", flush=True)
TMP = tempfile.mkdtemp(prefix="mp_lyric_")
p_bom = os.path.join(TMP, "bom.lrc")
with open(p_bom, "w", encoding="utf-8-sig", newline="\n") as f:
    f.write("[00:01.00]中文测试\n")
p_gbk = os.path.join(TMP, "gbk.lrc")
with open(p_gbk, "w", encoding="gbk", newline="\n") as f:
    f.write("[00:01.00]中文测试\n")
ck(LY.load_file(p_bom) == [(1000, "中文测试")], "C1. UTF-8 带 BOM 可读")
ck(LY.load_file(p_gbk) == [(1000, "中文测试")], "C2. GBK 可读")
ck(LY.load_file("") == [], "C3. 空路径 → 空")
ck(LY.load_file(os.path.join(TMP, "不存在.lrc")) == [], "C4. 文件不存在 → 空（不抛错）")

print("\n[D] load_for：与音频同名的 .lrc", flush=True)
# 造一个"音频 + 同名歌词"的临时对
audio = os.path.join(TMP, "测试歌曲 - 测试歌手.mp3")
shutil.copyfile(r"D:\AVPlayer\download\music"
                r"\DJ阿布 - 梦的翅膀受了伤 (DJ阿智版).mp3", audio)
LRC_BODY = "[00:00.00]第一句\n[00:05.00]第二句\n[00:10.00]第三句\n"
with open(LY.lrc_path_for(audio), "w", encoding="utf-8-sig", newline="\n") as f:
    f.write(LRC_BODY)
got = LY.load_for(audio)
ck(len(got) == 3, f"D1. 同名 .lrc 被找到并解析（{len(got)} 行）")
ck(got[0] == (0, "第一句"), "D2. 内容正确")
ck(LY.lrc_path_for(audio).lower().endswith(".lrc"), "D3. 同名规则 = 改扩展名")

# 没有同名歌词时
audio2 = os.path.join(TMP, "没有歌词.mp3")
shutil.copyfile(audio, audio2)
ck(LY.load_for(audio2) == [], "D4. 没有同名 .lrc → 空（不抛错）")

print("\n[E] lyric_for_title：按曲名反查缓存", flush=True)
# 双路导入：本用例会构建完整 app，必须拿到**和 app 同一个**缓存模块对象。
# `core/` 也在 sys.path 上，同一文件能以 `lx_audio_cache` / `core.lx_audio_cache`
# 两种身份导入 → 两份内存索引（索引文件同一个），那样断言会读到另一份状态。
try:
    import lx_audio_cache as AC              # noqa: E402
except ImportError:                          # pragma: no cover
    from core import lx_audio_cache as AC

# 隔离缓存索引，别动用户真实缓存
AC._DIR = os.path.join(TMP, "cache")
AC._INDEX = os.path.join(TMP, "cache.json")
AC._state = None
os.makedirs(AC._DIR, exist_ok=True)

cached_audio = os.path.join(AC._DIR, "kw_999.mp3")
shutil.copyfile(audio, cached_audio)
cached_lrc = AC.lyric_path_for(cached_audio)
with open(cached_lrc, "w", encoding="utf-8-sig", newline="\n") as f:
    f.write(LRC_BODY)
ck(AC.put("kw", "999", cached_audio, quality="128k", title="爱情主演", lyric=cached_lrc),
   "E1. 缓存条目写入成功")
ck(AC.lyric_for_title("爱情主演") == cached_lrc, "E2. 按曲名反查到了歌词路径")
ck(AC.lyric_for_title("不存在的歌") == "", "E3. 查不到 → 空串")
ck(AC.lyric_for_title("") == "", "E4. 空曲名 → 空串")
got2 = LY.load_for_online_title("爱情主演")
ck(len(got2) == 3, f"E5. load_for_online_title 拿到 {len(got2)} 行")
ck(LY.load_for_online_title("不存在的歌") == [], "E6. 查不到 → 空列表")

# ---------------------------------------------------------------- E2 §项 P
# 用户诉求："在线音乐没有歌词，播放在线音乐时顺手把歌词也缓存了，一般才几K"。
# 关键点：歌词要能在**音频还没缓存完**（甚至永远没缓存成）时就反查到并能显示。
print("\n[E2] §项 P：歌词不依赖音频缓存条目", flush=True)

# (1) 只有歌词、没有任何音频条目 → 也要能按曲名反查到
lone_audio = os.path.join(AC._DIR, "kw_777.mp3")        # 注意：这个音频**故意不创建**
lone_lrc = AC.lyric_path_for(lone_audio)
with open(lone_lrc, "w", encoding="utf-8-sig", newline="\n") as f:
    f.write(LRC_BODY)
ck(not os.path.isfile(lone_audio), "E2-1. 前提：对应音频文件不存在（只有歌词）")
ck(AC.put_lyric("kw", "777", "起播就存歌词", lone_lrc),
   "E2-2. put_lyric 登记成功（不要求音频存在）")
ck(AC.lyric_for_title("起播就存歌词") == lone_lrc,
   "E2-3. **音频没缓存也能按曲名反查到歌词**（这是「播放中就有字幕」的依据）")
ck(len(LY.load_for_online_title("起播就存歌词")) == 3,
   "E2-4. load_for_online_title 真的解析出了歌词行")

# (2) 脏参数不动索引
ck(not AC.put_lyric("kw", "1", "", lone_lrc), "E2-5. 空曲名 → 拒绝登记")
ck(not AC.put_lyric("kw", "1", "有曲名", ""), "E2-6. 空路径 → 拒绝登记")
ck(not AC.put_lyric("kw", "1", "有曲名", os.path.join(AC._DIR, "不存在.lrc")),
   "E2-7. 文件不存在 → 拒绝登记")
ck(AC.lyric_for_title("有曲名") == "", "E2-8. 上面三条都没污染索引")

# (3) `_save_cache_lyric` 的 require_audio 开关（"起播就取歌词"的前提）
import ui.ui_online_music as OM  # noqa: E402

missing_audio = os.path.join(AC._DIR, "kw_888.mp3")     # 故意不创建
r1 = OM._save_cache_lyric(missing_audio, platform="kw", song_id="888",
                          title="x", require_audio=True)
ck(r1.get("skipped") and "音频文件不存在" in (r1.get("reason") or ""),
   f"E2-9. require_audio=True（整首缓存用）→ 音频不在就安静跳过（{r1.get('reason')}）")
missing_lrc = OM.lxbridge.lyric_path_for(missing_audio)
with open(missing_lrc, "w", encoding="utf-8-sig", newline="\n") as f:
    f.write(LRC_BODY)
r2 = OM._save_cache_lyric(missing_audio, platform="kw", song_id="888",
                          title="x", require_audio=False)
ck(r2.get("ok") and r2.get("path") == missing_lrc,
   f"E2-10. require_audio=False（起播就取）→ 音频不在也不影响认定已有歌词"
   f"（ok={r2.get('ok')}）")

# (4) 孤儿歌词清理：歌词取到了但整首音频最终没缓存成 → 启动时清掉；
#     被索引认领的歌词**不能**被误删。
print("\n[E2-11] 孤儿歌词清理", flush=True)
orphan = os.path.join(AC._DIR, "kw_666.lrc")
with open(orphan, "w", encoding="utf-8-sig", newline="\n") as f:
    f.write(LRC_BODY)
with AC._lock:
    AC._load_locked()
    AC._sweep_orphan_lyrics_locked()
ck(not os.path.isfile(orphan), "E2-11. 无人认领的 .lrc 被清掉")
ck(os.path.isfile(lone_lrc), "E2-12. **已登记（lyrics 表）的歌词不会被误删**")
ck(AC.lyric_for_title("起播就存歌词") == lone_lrc, "E2-13. 清理后仍能反查到")

# (5) 音频条目被删 → 指向它的"按曲名"映射也要失效（否则会返回已删路径）
ck(AC.remove("kw", "999"), "E2-14. 删除音频缓存条目成功")
ck(AC.lyric_for_title("爱情主演") == "",
   "E2-15. 条目删除后曲名反查也失效（不会返回已删的路径）")

# (6) **只允许存在一份缓存模块**（否则"写了但读不到"，本功能就白做）
# 本项目 main.py 同时把 ROOT 与 core/ 加进 sys.path → 同一文件能以
# `lx_audio_cache` / `core.lx_audio_cache` 两种身份导入，各持一份内存索引。
LY.load_for_online_title("随便什么")     # 触发 lyrics 内部那次懒导入
_loaded = sorted(n for n in sys.modules if n.endswith("lx_audio_cache"))
ck(len(_loaded) == 1,
   f"E2-16. 全项目只加载了**一份**缓存模块（{_loaded}）——两份就会各持一份索引，"
   f"「歌词已写进索引、信息区却查不到」正是这么来的")
ck(getattr(OM, "_audio_cache", None) is AC,
   "E2-17. 在线面板与用例用的是**同一个**缓存模块对象"
   f"（{getattr(getattr(OM, '_audio_cache', None), '__name__', None)}）")

# ---------------------------------------------------------------- F/G 界面
print("\n[F] LyricLabel 显示与推进", flush=True)
import main as MP  # noqa: E402

player = MP.MusicPlayerApp(app)
player.show()
app.processEvents()
info = player.player_win.info
lab = info.lyric

ck(hasattr(info, "lyric"), "F1. 信息区有歌词控件")
ck(not hasattr(info, "lbl_countdown"), "F2. 倒计时控件已不存在")

lab.set_lines([(0, "A"), (3000, "B"), (6000, "C")], hint="暂无歌词")
ck(lab.current_index() == -1, "F3. 刚换词时还没有当前行")
draws = []
_real_update = lab.update


def _spy_update(*a, **k):
    draws.append(1)
    return _real_update(*a, **k)


lab.update = _spy_update
try:
    lab.set_position(0)
    n1 = len(draws)
    ck(lab.current_index() == 0, f"F4. 位置 0 → 第 0 行（{lab.current_index()}）")
    ck(n1 >= 1, f"F5. 行号变化触发了重绘（{n1}）")
    lab.set_position(1500)          # 还在第 0 行，但**进度变了**（§8.149 起主窗也做逐字填充）
    n2 = len(draws)
    ck(n2 > n1, f"F6. 行号没变、进度变了 → **要**重绘（§8.149 主窗歌词也有逐字填充，"
                f"{n2} > {n1}）")
    lab.set_position(2800)          # 这一句已经唱满 → frac 钳到 1.0，之后不再变化
    n3 = len(draws)
    lab.set_position(2900)
    ck(len(draws) == n3,
       f"F6b. 唱满之后进度恒定 → **不**重绘（{len(draws)} == {n3}）"
       " —— 用户 2026-09-20「行号没变不重绘」那个初衷仍在（只是「没变」多了个进度的维度）")
    lab.set_position(3200)
    ck(lab.current_index() == 1, f"F7. 位置 3200 → 第 1 行（{lab.current_index()}）")
    ck(len(draws) > n1, "F8. 换行后重绘")
    lab.set_position(99999)
    ck(lab.current_index() == 2, f"F9. 末尾停在最后一行（{lab.current_index()}）")
finally:
    lab.update = _real_update

lab.set_lines([], hint="暂无歌词")
ck(lab.current_index() == -1, "F10. 清空歌词后无当前行")
ck(lab.lyric_lines() == [], "F11. lyric_lines() 返回空")

# ---------- F2 单行 / 居中 / 大字（用户 2026-09-20 要求） ----------
print("\n[F2] 歌词：单行 + 居中 + 大字号", flush=True)
# 主窗有个 200ms 定时器会按引擎位置推歌词（此刻播放器没在放，位置恒 0）；
# 直接设位置会被它覆盖，所以测控件本身时先停掉。
player.player_win._timer.stop()

# §8.231：歌词框**只有一行高**、字号固定；放不下的长句切成若干段**依次显示**
# （用户："歌词框高度是刚好放下一行文本的高度，字体大小不能缩放"）。
ck(lab.height() == lab.LINE_H + lab.PAD * 2,
   f"F12. 控件高度 = 单行高 + 上下留白（{lab.height()} == {lab.LINE_H + lab.PAD * 2}）")
ck(lab.height() <= 48, f"F12b. 仍是一行高（{lab.height()}px），没有为换行留两行位置")
ck(lab.FONT_PT >= 12, f"F14. 字号比原来的 10pt 大（{lab.FONT_PT}pt）")

# §8.231：放不下就**多切一屏**，不缩字号、不加省略号
# 宽度按当前字号的一个汉字宽 × 13 取 —— 不同平台/字体下都稳定：
# 25 字必然放不进一屏，但两屏绰绰有余。
from PySide6.QtGui import QFont, QFontMetrics  # noqa: E402

_fm_lab = QFontMetrics(QFont("微软雅黑", lab.FONT_PT, QFont.Bold))
_lab_inner = max(10, _fm_lab.horizontalAdvance("国") * 13)
_short = lab._layout_text("再见", _lab_inner)
_long = lab._layout_text("如果那天我们没有放开彼此的手也许现在还在微笑着一起走", _lab_inner)
ck(len(_short) == 1, f"F12c. 放得下的短句只切 1 段（{_short}）")
ck(len(_long) == 2, f"F12d. 25 字 → 切成 {len(_long)} 段（宽度 {_lab_inner}）")
ck(all(_fm_lab.horizontalAdvance(_s) <= _lab_inner for _s in _long),
   "F12e. 每一段都在框内放得下（不靠缩字号/省略号）")
ck(not any("…" in _s for _s in _long), f"F12f. 没有省略号（{_long}）")
# 段内填充：唱到 20% 显示第 1 段、唱到 95% 显示第 2 段，唱满时第 2 段填到底
_i0, _s0, _f0 = lab._pick_segment(_long, 0.2)
_i1, _s1, _f1 = lab._pick_segment(_long, 0.95)
_i2, _s2, _f2 = lab._pick_segment(_long, 1.0)
ck(_i0 == 0 and _f0 > 0.0, f"F12g. 唱到 20% → 仍显示第 1 段（段号 {_i0}，已唱 {_f0:.2f}）")
ck(_i1 == 1, f"F12h. 唱到 95% → 换到第 2 段（段号 {_i1}）")
ck(_i2 == 1 and abs(_f2 - 1.0) < 1e-6, f"F12i. 唱满 → 第 2 段填到底（{_f2:.2f}）")

# 三种显示状态
lab.set_lines([(0, "第一句"), (1000, "第二句")], hint="暂无歌词")
lab.set_position(-1)
txt, key = lab.display_state()
ck(txt == "第一句" and key == "lyric_next",
   f"F15. 还没唱到第一句 → 显示首句但用次要色（{txt!r}/{key}）")
lab.set_position(1200)
txt, key = lab.display_state()
ck(txt == "第二句" and key == "lyric_cur",
   f"F16. 唱到之后 → 当前句用强调色（{txt!r}/{key}）")
lab.set_lines([], hint="暂无歌词")
txt, key = lab.display_state()
ck(txt == "暂无歌词" and key == "hint", f"F17. 无歌词 → 提示文字（{txt!r}/{key}）")

# 居中：把控件渲染出来，量"文字像素"的水平重心是否落在控件中心
lab.set_lines([(0, "短句")], hint="")
lab.set_position(0)
lab.resize(360, lab.height())
app.processEvents()
img = lab.grab().toImage()
# 底色取样点：面板内部、避开圆角(半径10)与文字（文字垂直居中，y≈12~32）
bg = img.pixelColor(30, 6)
xs = []
for y in range(img.height()):
    for x in range(img.width()):
        c = img.pixelColor(x, y)
        # 与底色差别明显 = 属于文字/描边；再排除左右 2px 的描边
        if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) \
                + abs(c.blue() - bg.blue()) > 90 and 3 < x < img.width() - 4:
            xs.append(x)
if xs:
    center = (min(xs) + max(xs)) / 2.0
    widget_center = img.width() / 2.0
    print(f"    文字像素水平范围 {min(xs)}~{max(xs)}，重心 {center:.1f}，"
          f"控件中心 {widget_center:.1f}", flush=True)
    ck(abs(center - widget_center) <= 12,
       f"F18. 文字水平居中（重心偏差 {abs(center - widget_center):.1f}px ≤ 12）")
    ck(min(xs) > 40, f"F19. 左侧留有空白（最左文字像素 x={min(xs)}），不是左对齐")
else:
    ck(False, "F18. 文字水平居中", "没找到文字像素，无法判断")
    ck(False, "F19. 左侧留有空白", "没找到文字像素")

print("\n[G] 整机：换曲重新取词", flush=True)
pl = player.playlist
pl.load([audio, audio2], 0)
app.processEvents()
player.player_win.reload_lyric()
app.processEvents()
ck(len(info.lyric_lines()) == 3,
   f"G1. 第 1 首（有歌词）→ 取到 {len(info.lyric_lines())} 行")

pl.set_current_index(1)             # 换到"没有歌词"的那首
app.processEvents()
player.player_win.reload_lyric()
app.processEvents()
ck(info.lyric_lines() == [],
   f"G2. 第 2 首（无歌词）→ 歌词被清空（{len(info.lyric_lines())} 行）")

pl.set_current_index(0)
app.processEvents()
player.player_win.reload_lyric()
app.processEvents()
ck(len(info.lyric_lines()) == 3, "G3. 切回来又能取到")

# 位置推进 → 信息区当前行跟着走
info.set_lyric_position(0)
ck(lab.current_index() == 0, "G4. 位置 0 → 第 0 行")
info.set_lyric_position(11000)
ck(lab.current_index() == 2, f"G5. 位置 11000 → 第 2 行（{lab.current_index()}）")

# ---------------------------------------------------------------- H §8.141 逐字歌词落盘/读回
print("\n[H] §8.141 逐字歌词（lxlyric）落盘 → 读回", flush=True)

_LX = ("[00:12.30]<0,250,0>一<250,250,0>二<500,250,0>三\n"
       "[00:16.00]<0,300,0>下<300,300,0>一<600,400,0>句\n")
_MAIN = "[00:12.30]一二三\n[00:16.00]下一句\n"

_tag = LY.encode_lxlyric(_LX)
ck(_tag.startswith("[wx:") and _tag.endswith("]") and "\n" not in _tag,
   f"H1. 打包成一行 `[wx:…]`（{_tag[:26]}…）")
ck(LY.parse_lrc(_MAIN + "\n" + _tag + "\n") == LY.parse_lrc(_MAIN),
   "H2. `[wx:]` 行**不影响**主歌词解析（结果与没有它时完全一致）")
ck(LY.decode_lxlyric(_MAIN + _tag) == _LX.strip(),
   "H3. 原样解回（无损；只去掉首尾空白 —— `encode_lxlyric` 会 `strip()`）")

_ch = LY.parse_lxlyric(LY.decode_lxlyric(_MAIN + _tag))
ck(len(_ch) == 2 and _ch[0][0] == 12300 and _ch[0][1] == "一二三",
   f"H4. 解析出 {len(_ch)} 句逐字（首句 ms+文本 {_ch[0][:2] if _ch else None}）")
ck(_ch[0][2] == [(0, 250, "一"), (250, 250, "二"), (500, 250, "三")],
   f"H5. 每字时间戳正确（{_ch[0][2]}）")

_lines2, _chars2 = LY.parse_lrc_ex(_MAIN + _tag)
ck(_lines2 == [(12300, "一二三"), (16000, "下一句")],
   f"H6. `parse_lrc_ex` 的 lines 与 `parse_lrc` 一致（{_lines2}）")
ck(len(_chars2) == 2
   and _chars2[1][2] == [(0, 300, "下"), (300, 300, "一"), (600, 400, "句")],
   "H7. chars 带上了每一句的逐字分段")
ck(LY.parse_lrc_ex(_MAIN) == (LY.parse_lrc(_MAIN), []),
   "H8. 没有逐字数据 → chars 是空列表（渲染层据此回退估算）")

_p = os.path.join(tempfile.mkdtemp(prefix="mp_lx_"), "a.lrc")
with open(_p, "w", encoding="utf-8-sig") as f:
    f.write(_MAIN + "\n" + _tag + "\n")
_l3, _c3 = LY.load_file_ex(_p)
ck(_l3 == [(12300, "一二三"), (16000, "下一句")] and len(_c3) == 2,
   f"H9. 文件读回：{len(_l3)} 行 + {len(_c3)} 句逐字（UTF-8 带 BOM 也读得对）")

try:
    import lx_bridge as LB              # 应用内：core/ 在 sys.path
except ImportError:                     # pragma: no cover
    from core import lx_bridge as LB
_out = LB.build_lrc({"lyric": _MAIN, "lxlyric": _LX}, with_lxlyric=True)
ck("[wx:" in _out and LY.decode_lxlyric(_out) == _LX.strip(),
   "H10. `build_lrc(with_lxlyric=True)` 真的把逐字歌词写进 .lrc 文本（下载链路已开启）")
ck(LB.build_lrc({"lyric": _MAIN, "lxlyric": _LX}, with_lxlyric=False) == _MAIN.strip(),
   "H11. 不传就还是老样子 —— 不打扰既有调用方")
ck("[wx:" not in LB.build_lrc({"lyric": _MAIN}, with_lxlyric=True),
   "H12. 源没有逐字字段 → 不写空标签")

player.quit()
app.processEvents()

print()
print("=" * 74)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
