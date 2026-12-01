# -*- coding: utf-8 -*-
r"""手动选定的封面/歌词 —— 「应用后能记住吗」回归（§2026-09-23 用户提问）。

用户两个问题：
  1. 「封面搜索中，应用此封面时，如果是本地文件，能否直接写入到文件里。」
  2. 「歌词搜索和封面搜索，如果是在线歌曲，如果手动选择并应用后，能否缓存到记忆里，
      以后在线再次点歌时直接调取记忆？」

要守的结论（都是**可复现**的判据，不靠"看着像"）：

  [A] **本地文件 → 真的写进文件**：应用后 `pic_embed.read_cover()` 能读回**同一张图**。
  [B] **在线曲没有本地文件 → 记忆**：应用时如实说明"还没本地文件"，但**返回成功**，
      并且**模拟重启**（清掉模块内存状态）后仍能取回那张图 —— 这是"记住"的真正含义。
  [C] **记忆优先于平台自带封面**：即使在线解析本来能给一张"平台原生封面"，
      也应当先用用户手动挑的那张。
  [D] **查找顺序的边界**：① `平台:id` 比 `曲名` 精确 → 撞曲名时不会张冠李戴；
      ② 文件里**嵌入的**封面比"曲名记忆"可信 → 不会被撞名的记忆顶掉。
  [E] **歌词同理**：在线曲手动应用后，**模拟重启**再按曲名查，能拿回那版歌词
      （`lx_audio_cache.lyric_for_title` → `core/lyrics.load_for_title`）。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_cover_memory.py
"""
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_covermem_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")
config.UI_SHELL = True

from core import cover_art as ca       # noqa: E402
from core import cover_memory as cm    # noqa: E402
from core import lx_audio_cache as ac  # noqa: E402
from core import lyrics as ly          # noqa: E402
from core import pic_embed as pe       # noqa: E402

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  ----  " + msg, flush=True)


app = QApplication([])


def pump(sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def png(color, side=200) -> bytes:
    """造一张纯色 PNG（用于辨认"是不是我挑的那张"）"""
    img = QImage(side, side, QImage.Format_RGB32)
    img.fill(QColor(*color))
    p = os.path.join(TMP, f"c_{color[0]}_{color[1]}_{color[2]}.png")
    img.save(p)
    with open(p, "rb") as f:
        return f.read()


def center_rgb(data):
    """图片字节 → 中心像素 RGB（判"取回的是哪张图"）"""
    img = QImage.fromData(bytes(data))
    if img.isNull():
        return None
    return img.pixelColor(img.width() // 2, img.height() // 2).getRgb()[:3]


def simulate_restart():
    """模拟"下次开软件"：把各模块的**内存状态**丢掉，只留磁盘上的东西。"""
    cm._state = None
    ac._state = None
    try:
        import lyric_search_cache as lsc
    except ImportError:  # pragma: no cover
        from core import lyric_search_cache as lsc
    lsc._state = None


RED = png((230, 30, 30))
BLUE = png((30, 30, 230))
GREEN = png((30, 200, 30))

print("=" * 88)
print("封面/歌词「手动应用后能否记住」", flush=True)

# ---------------------------------------------------------------- [A] 本地文件
print("\n[A] 本地文件：直接写进文件", flush=True)
audio = os.path.join(TMP, "本地歌 - 歌手.mp3")
src_mp3 = os.path.join(ROOT, "download", "music", "笑纳 - 花僮.mp3")
if os.path.isfile(src_mp3):
    shutil.copyfile(src_mp3, audio)
else:
    with open(audio, "wb") as f:
        f.write(b"\0" * 8192)
ck(pe.embed_cover_bytes(audio, RED), "A0. 先嵌一张红封面做基线")

import main as MP  # noqa: E402

player = MP.MusicPlayerApp(app)
player.show()
pump(1.0)

# 让当前曲目 = 这个本地文件
player.playlist.clear_audio()
player.playlist.add_files([audio])
player.playlist.set_current_index(0)
pump(1.4)

ck(player._current_cover_target_path() and
   os.path.samefile(player._current_cover_target_path(), audio),
   "A1. 引擎认到了这个本地文件")

_ok, _msg = player._apply_searched_cover(BLUE, {"name": "蓝", "platform": "wy"})
ck(_ok, f"A2. 应用成功（msg={_msg!r}）")
_back = pe.read_cover(audio)
ck(_back is not None and center_rgb(_back) == center_rgb(BLUE),
   f"A3. **文件里的封面真的换成了我挑的那张**（读回中心像素 {center_rgb(_back)}"
   f" == 挑的那张 {center_rgb(BLUE)}）—— 这就是「本地文件直接写入」")

# ---------------------------------------------------------------- [B] 在线 + 无本地文件
print("\n[B] 在线曲（还没有本地文件）：靠记忆，且能扛重启", flush=True)
ONLINE = {"platform": "wy", "id": "987654", "title": "在线测试曲",
          "artist": "测试歌手", "album_id": None, "cover": "", "path": ""}

# 模拟"在线播放中、只有远端直链"：is_online_playing=True、缓存文件还不存在
player.engine.is_online_playing = lambda: True
player.engine.online_title = lambda: ONLINE["title"]
player.engine.online_url = lambda: "http://example.invalid/x.mp3"
player.online_win.current_cover_context = lambda: dict(ONLINE)
player.online_win.current_cache_target = lambda: ("", "wy", "987654", ONLINE["title"])
pump(0.2)

ck(player._current_cover_target_path() == "",
   "B1. 确认此刻**没有**本地文件可写（远端直链，尚未缓存）")

_ok2, _msg2 = player._apply_searched_cover(GREEN, {"name": "绿", "platform": "wy"})
ck(_ok2, f"B2. **仍然返回成功**（不是「写不进去就失败」）：msg={_msg2!r}")
ck("记住" in (_msg2 or ""),
   "B3. 并且如实说明了「已记住封面」这条差异")

# 关键：模拟重启后再取
simulate_restart()
_got = ca.cover_bytes(True, "", platform="wy", song_id="987654",
                      title=ONLINE["title"])
ck(_got is not None and center_rgb(_got) == center_rgb(GREEN),
   f"B4. **模拟重启后仍能取回那张绿封面**（中心像素 {center_rgb(_got) if _got else None}）"
   " —— 这就是「缓存到记忆里、下次点歌直接调取」")
ck(cm.stats()["images"] >= 1,
   f"B5. 记忆里确实存了图（{cm.stats()}）")

# ---------------------------------------------------------------- [C] 压过平台封面
print("\n[C] 记忆优先于「平台自带封面」", flush=True)
_calls = []
_orig_online = ca.cover_bytes_for_online


def _fake_online(*a, **k):
    _calls.append(1)
    return RED            # 假装平台原生封面是"红"


ca.cover_bytes_for_online = _fake_online
try:
    _pick = ca.cover_bytes(True, "", platform="wy", song_id="987654",
                           title=ONLINE["title"])
    ck(center_rgb(_pick) == center_rgb(GREEN),
       f"C1. 取到的是**用户挑的绿**、不是平台的红（{center_rgb(_pick)}）")
    ck(not _calls,
       "C2. 而且**根本没去联网取平台封面**（记忆命中就返回，省一次请求）")

    # 换一首没记忆的在线曲 → 应当去取平台封面（红）
    _pick2 = ca.cover_bytes(True, "", platform="wy", song_id="other",
                            title="另一首")
    ck(center_rgb(_pick2) == center_rgb(RED) and _calls,
       "C3. 没有记忆的曲子仍照常取平台封面（没有把功能做成「只认记忆」）")
finally:
    ca.cover_bytes_for_online = _orig_online

# ---------------------------------------------------------------- [D] 顺序边界
print("\n[D] 查找顺序的边界（避免张冠李戴）", flush=True)
# D1: 平台:id 比 曲名 精确 —— 两首歌**同名**，各挑各的封面
_okA, _ = player._apply_searched_cover(RED, {"name": "A"})       # 仍是 wy:987654
player.online_win.current_cover_context = lambda: {
    "platform": "wy", "id": "555", "title": ONLINE["title"],      # **同名**、不同 id
    "artist": "", "album_id": None, "cover": "", "path": ""}
_okB, _ = player._apply_searched_cover(BLUE, {"name": "B"})
simulate_restart()
_gA = ca.cover_bytes(True, "", platform="wy", song_id="987654", title=ONLINE["title"])
_gB = ca.cover_bytes(True, "", platform="wy", song_id="555", title=ONLINE["title"])
ck(center_rgb(_gA) == center_rgb(RED) and center_rgb(_gB) == center_rgb(BLUE),
   f"D1. **同名不同歌各自取回自己那张**（987654→{center_rgb(_gA)} 应为红、"
   f"555→{center_rgb(_gB)} 应为蓝）")

# D2: 文件里嵌入的封面 vs "撞曲名"的记忆 —— 文件应当赢
_dup = os.path.join(TMP, ONLINE["title"] + ".mp3")
shutil.copyfile(audio, _dup)
pe.embed_cover_bytes(_dup, GREEN)                 # 这个文件自带**绿**
_r = ca.cover_bytes(False, _dup, platform="", song_id="", title=ONLINE["title"])
ck(center_rgb(_r) == center_rgb(GREEN),
   f"D2. 文件自带封面赢了「撞名的记忆」（取回 {center_rgb(_r)}，应为文件里的绿）"
   " —— 避免记忆把正确的嵌入封面顶掉")

# ---------------------------------------------------------------- [E] 歌词
print("\n[E] 歌词：在线曲手动应用后，重启仍按曲名取回", flush=True)
_lrc_text = "[00:01.00]第一行\n[00:03.50]第二行\n[00:06.00]第三行\n"
_tgt = os.path.join(TMP, "wy_987654.lrc")
with open(_tgt, "w", encoding="utf-8") as f:
    f.write(_lrc_text)
ck(ac.put_lyric("wy", "987654", ONLINE["title"], _tgt),
   "E1. 歌词登记进索引（模拟「手动应用」那一步的落盘 + 登记）")
simulate_restart()
ck(ac.lyric_for_title(ONLINE["title"]) == _tgt,
   "E2. **模拟重启后按曲名仍能反查到歌词文件**")
_lines = ly.load_for_online_title(ONLINE["title"])
ck(len(_lines) == 3,
   f"E3. 并且能解析成 {len(_lines)} 行给字幕用（{_lines[:1]}）")

# ---------------------------------------------------------------- [F] 关掉开关
print("\n[F] 可用开关关掉（不写记忆）", flush=True)
os.environ["AV_LX_COVER_MEMORY"] = "0"
try:
    ck(not cm.enabled(), "F1. `AV_LX_COVER_MEMORY=0` 时记忆功能关闭")
    ck(cm.get(cm.keys_for(platform="wy", song_id="987654")) is None,
       "F2. 关闭后读不到（不会绕过开关）")
    ck(cm.put(["k:1"], BLUE) is False, "F3. 关闭后 put 直接返回 False")
finally:
    os.environ.pop("AV_LX_COVER_MEMORY", None)
ck(cm.enabled(), "F4. 去掉环境变量后恢复正常")

# ---------------------------------------------------------------- [G] 本地但不支持嵌入
print("\n[G] 本地文件、但容器不支持嵌入封面（wma 等）：仍然记住", flush=True)
_wma = os.path.join(TMP, "不支持嵌入 - 歌手.wma")
with open(_wma, "wb") as f:
    f.write(b"\0" * 8192)          # 只要文件存在即可（测的是"容器格式不支持"这条分支）
player.engine.is_online_playing = lambda: False
player.playlist.clear_audio()
player.playlist.add_files([_wma])
player.playlist.set_current_index(0)
pump(1.2)
ck(not pe.embed_cover_bytes(_wma, RED),
   "G0. 前置：wma 确实不支持嵌入封面（pic_embed 返回 False）")

_ok3, _msg3 = player._apply_searched_cover(RED, {"name": "红", "platform": ""})
ck(_ok3, f"G1. **仍然算应用成功**（不是失败）：msg={_msg3!r}")
ck("不支持嵌入" in (_msg3 or ""),
   "G2. 并如实说明「这个格式不支持嵌入」")
simulate_restart()
ck(cm.has(ca.memory_keys(path=_wma, title="不支持嵌入 - 歌手")),
   "G3. 记忆里确实有这张（这条才是用户「以后还能看到」的保证）")
_g3 = ca.cover_bytes(False, _wma, title="不支持嵌入 - 歌手")
ck(center_rgb(_g3) == center_rgb(RED),
   f"G4. 重启后仍能取回（中心像素 {center_rgb(_g3) if _g3 else None}）")

try:
    player.quit()
except Exception:  # noqa: BLE001
    pass

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}"
      + (f"，跳过 {len(SKIP)}" if SKIP else ""))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
shutil.rmtree(TMP, ignore_errors=True)
os._exit(0 if not FAIL else 1)
