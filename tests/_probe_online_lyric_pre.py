# -*- coding: utf-8 -*-
r"""§项 P：在线音乐"起播就顺手存歌词"——整机联通性验证。

用户诉求（2026-09-21）："在线音乐没有歌词，播放在线音乐时顺手把歌词也缓存了，一般才几K"。

这个功能有两半，缺一半都表现为"还是没歌词"，所以两半都要在这条探针里测到：

  ① **歌词能在音频还没缓存时就被反查到**（缓存层）：在线远端直链播放时，界面是按**曲名**
     反查歌词的（拿不到本地音频路径）。原先歌词排在"整首音频下载"之后（几 MB、几秒，
     失败就永远没有）→ 播放中一直"暂无歌词"。
  ② **歌词落盘后界面要立刻刷新**（应用层）：`OnlineMusicDialog.lyric_cached` → 主程序
     → `player_win.reload_lyric()`。原先歌词存下来了却没人通知界面，要等"切歌"才重读。
  ③ **§8.134 时长判据**：在线起播与"续播预取下一首"这两条路都必须把**时长**带进歌词链路
     —— 时长是 `_pick_lyric_candidate` 的第 1 判据，不带就等于没有（同名多版本必配错）。

用法（离线可跑，不需要真的联网播放）：
    python tests\_probe_online_lyric_pre.py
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

from PySide6.QtWidgets import QApplication      # noqa: E402

app = QApplication([])

import config                                    # noqa: E402
config.AV_CONFIG_FILE_PATH = os.path.join(
    tempfile.mkdtemp(prefix="mp_lp_cfg_"), "cfg.json")

# 双路导入：必须与"应用实际使用的那一份"是同一个对象（见文件末的说明）。
# `core/` 也在 sys.path 上，同一文件能以 `lx_audio_cache` / `core.lx_audio_cache`
# 两种身份导入 → 两份内存索引；应用里是"先试顶层名"，这里照抄。
try:
    import lx_audio_cache as AC            # noqa: E402
except ImportError:                        # pragma: no cover
    from core import lx_audio_cache as AC

# 隔离缓存目录：绝不碰用户真实缓存
AC._DIR = os.path.join(tempfile.mkdtemp(prefix="mp_lp_cache_"), "c")
AC._INDEX = os.path.join(os.path.dirname(AC._DIR), "cache.json")
AC._state = None
os.makedirs(AC._DIR, exist_ok=True)

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


LRC = "[00:00.00]第一句\n[00:03.00]第二句\n[00:06.00]第三句\n"
TITLE = "起播就存歌词"

# ---------------------------------------------------------------- 前提
"""造一份"只有歌词、没有音频"的缓存状态 —— 正是"起播几秒后、整首还没缓存完"的瞬间。"""
audio = os.path.join(AC._DIR, "wy_123456.mp3")     # 故意不创建
lrc = AC.lyric_path_for(audio)
with open(lrc, "w", encoding="utf-8-sig", newline="\n") as f:
    f.write(LRC)

print("=" * 76)
print("§项 P：在线歌词「起播就存 + 当场显示」")
print("=" * 76)

ck(not os.path.isfile(audio), "① 前提：音频文件不存在（模拟「整首还没缓存完」）")
ck(AC.put_lyric("wy", "123456", TITLE, lrc), "② 歌词登记进索引（put_lyric）")
ck(AC.lyric_for_title(TITLE) == lrc,
   "③ **音频没缓存也能按曲名反查到歌词**（这是「播放中就有字幕」的依据）")

# ---------------------------------------------------------------- 整机联通
print("\n[整机] 构建应用并验证信号 → 字幕刷新", flush=True)
import main as MP                                # noqa: E402

player = MP.MusicPlayerApp(app)
player.show()
app.processEvents()

pw = player.player_win
ow = player.online_win

# ④ 信号 → reload_lyric 的接线（main.py 里接的那一根）
calls = []
_real_reload = pw.reload_lyric
pw.reload_lyric = lambda *a, **k: (calls.append(1), _real_reload(*a, **k))[1]
try:
    ck(hasattr(ow, "lyric_cached"), "④ 在线面板带 lyric_cached 信号")
    ow.lyric_cached.emit(TITLE)
    app.processEvents()
    ck(len(calls) >= 1,
       f"⑤ **lyric_cached → reload_lyric 接线生效**（触发 {len(calls)} 次）")

    # ⑥ 端到端：模拟"正在播这首歌的远端直链" → 重读歌词应当拿到 3 行
    pw.engine._online_playing = True
    pw.engine._online_title = TITLE
    pw.engine._online_url = "http://example.com/x.mp3"   # 远端直链：本地没有这个文件
    pw.reload_lyric()
    app.processEvents()
    lines = pw.info.lyric.lyric_lines()
    ck(len(lines) == 3,
       f"⑥ **远端直链播放中就能显示歌词**（拿到 {len(lines)} 行，期望 3）")
    ck(lines and lines[0][1] == "第一句",
       f"⑦ 内容正确（首行「{lines[0][1] if lines else ''}」）")

    # ⑦ 反例：缓存里没有这首歌时，仍是"暂无歌词"提示（不能凭空造出歌词）
    pw.engine._online_title = "库里没有这首歌"
    pw.reload_lyric()
    app.processEvents()
    ck(pw.info.lyric.lyric_lines() == [],
       "⑧ 缓存里没有 → 不给歌词（不误显示上一首的）")

    # ⑧ 走 `_on_lyric_done`（真实回调路径）：登记 + 发信号
    calls.clear()
    ow._on_lyric_done(1, {"ok": True, "path": lrc, "platform": "wy",
                          "id": "123456", "title": TITLE})
    app.processEvents()
    ck(len(calls) >= 1,
       f"⑨ `_on_lyric_done` 成功时发出刷新信号（{len(calls)} 次）")
    ck(AC.lyric_for_title(TITLE) == lrc, "⑩ 回调里也完成了索引登记")
    calls.clear()
    ow._on_lyric_done(1, {"ok": False, "skipped": True, "reason": "未启用歌词下载",
                          "platform": "wy", "id": "123456", "title": TITLE})
    app.processEvents()
    ck(len(calls) == 0, "⑪ 安静跳过（未启用/已有）时**不**打扰界面，不白刷一次")
finally:
    pw.reload_lyric = _real_reload

# ================================================================ §8.134 时长判据
# 用户（2026-09-24）："歌词准确率还是不高……我觉得时长可以作为判断优先级的第一"。
# 实际代码里**时长早就是第 1 判据**（`_pick_lyric_candidate` 的第 1 键就是时长分层），
# 真正的缺口是**在线起播这条路根本没把时长传进来** → 恒为 0 → 所有候选落进"时长未知"档，
# 时长判据彻底失效、退化成纯曲名相似度。下面两段分别守住"传得进"与"预取也带上"。
print("\n[§8.134] 在线歌词链路必须把**时长**带上（否则时长判据全失效）", flush=True)

from PySide6.QtCore import Qt as _Qt                       # noqa: E402
from PySide6.QtWidgets import QListWidgetItem as _QItem     # noqa: E402
import ui.ui_online_music as OM                            # noqa: E402

_SONG = {"id": "123456", "name": TITLE, "artist": "歌手甲", "album": "",
         "duration": 215000, "qualitys": [], "cover": "",
         "extra": {"album_id": "alb1"}, "platform": "wy"}
_item = _QItem(TITLE)
_item.setData(_Qt.UserRole, _SONG)
ow._pending_play_item = _item
ow._pending_song = ("wy", "123456", "320k")     # `_on_play` 平时会设它（平台/ID/音质）
ow._last_keyword = TITLE
ow._play_token = 9001
try:
    ow._on_url_done(9001, {"ok": True, "url": "http://e.com/a.mp3", "quality": "320k",
                           "fromCache": False, "via": "src-x"})
except Exception as _e:  # noqa: BLE001
    print(f"  （注意：`_on_url_done` 抛了 {_e!r}）", flush=True)
app.processEvents()
_pend = dict(ow._fo_pending or {})
ck(int(_pend.get("duration") or 0) == 215000,
   f"⑫ 起播 pending 带上**时长**（duration={_pend.get('duration')}）"
   " —— 漏了它，`_pick_lyric_candidate` 会全部落进「时长未知」档")

# ---- 两个 worker 都要收到时长 ----
_cap = []


class _CapWorker:
    """替身：只记录"起了哪种 worker、参数是什么"，不真去联网。"""

    def __init__(self, token, kind, **kw):
        _cap.append((kind, kw))

    def start(self):
        return self


_real_worker = OM._SimpleWorker
OM._SimpleWorker = _CapWorker
try:
    ow._cache_inflight.clear()
    ow._lyric_pre_done.clear()
    ow._cache_after_play(_pend)
finally:
    OM._SimpleWorker = _real_worker
_kinds = [k for k, _ in _cap]
ck("cache" in _kinds and "lyric_pre" in _kinds,
   f"⑬ 起播后起了「整首缓存」+「提前取歌词」两条 worker（{_kinds}）")
_durs = {k: int(kw.get("duration") or 0) for k, kw in _cap}
ck(bool(_durs) and all(v == 215000 for v in _durs.values()),
   f"⑭ **两条 worker 都收到了时长**（{_durs}）—— 这就是「时长决胜」的前提")

# ---- 续播预取下一首时顺手取歌词（用户建议①缺的那一半）----
_SONG2 = dict(_SONG, id="999888", name=TITLE + "（下一首）")
_cap.clear()
OM._SimpleWorker = _CapWorker
try:
    ow._lyric_pre_done.clear()
    ow._prefetch_pending[55] = "wy:999888"
    ow._prefetch_songs["wy:999888"] = _SONG2
    ow._on_prefetch_done(55, {"ok": True, "attempts": 1,
                              "url": "http://e.com/b.mp3", "reason": ""})
finally:
    OM._SimpleWorker = _real_worker
_ly = [kw for k, kw in _cap if k == "lyric_pre"]
ck(len(_ly) == 1 and int(_ly[0].get("duration") or 0) == 215000,
   f"⑮ 链接预取成功后**顺手取歌词**、且带上时长（起了 {len(_ly)} 条 lyric_pre）")
ck(ow._prefetch_songs == {}, "⑯ 预取状态清理干净（不留歌曲字典）")
ck(ow._fav_ready and "wy:999888" in ow._fav_ready,
   "⑰ 预取成功的键照旧进 `_fav_ready`（切歌秒开不受影响）")

player.quit()
app.processEvents()

print()
print("=" * 76)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 76)
sys.stdout.flush()
shutil.rmtree(os.path.dirname(AC._DIR), ignore_errors=True)
os._exit(0 if not FAIL else 1)
