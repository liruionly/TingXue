# -*- coding: utf-8 -*-
r"""§歌词纠错：第一遍取词后，后台**全量再扫一遍并纠错**（离线确定性回归网）。

用户诉求："第一遍取词后、后台全量再扫一遍并纠错"。核心是**绝不瞎换**：

  [A] `lx_bridge` 纯函数：`lyric_meta` / `lyric_quality_meta` / `lyric_clearly_better`
      的判据口径（时长当闸门、相似度决胜；只有**明显更好**才 True）；
  [B] 请求层：`fetch_lyric(full=True)` 真的发 `full=1`、`timeout` 覆盖默认；
      `fetch_and_save_lyric_any` 把 `full` 透传下去、返回里保留 `matched`；
      `_save_cache_lyric` 透传 `matched/tried/bytes/hasTranslation`（闸门的前置）；
  [C] **闸门** `_should_verify_lyric`：完备的第一遍结果不触发；缺时间轴/分数低/时长未知/
      跨平台兜底/只有 1 个源 → 触发；
  [D] **护栏 1（人工）**：`lyric_search_cache.put_current()` 之后，纠错**绝不**覆盖
      （文件内容一字不变、连取词都不发）；
  [E] **护栏 2（明显更好）**：新版一样好甚至更差 → 不替换；新版有逐字而旧版没有 → 替换，
      且 `.lrc` 变了 + `lx_audio_cache.put_lyric` 索引更新 + `lyric_cached` 信号发了；
  [F] **串行**：连续触发两次只有 1 个在跑（第二个排队）；
  [G] **时间窗**：超过 45s 的不触发；
  [H] **不干扰**：`cache/lyric_pre/lyric` 的去重键集合不受影响；
  [I] 真 worker 分支 `lyric_verify` 能跑通并发出信号；`AV_LYRIC_VERIFY=0` 能兜底关闭。

**全程离线**：`lx_bridge.fetch_and_save_lyric_any` 被 monkeypatch 成"按脚本写字"，
`_SimpleWorker` 被换成录制桩（不真起线程、不联网）。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_lyric_verify.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["AV_LX_AUDIO_CACHE"] = "0"      # 不碰真实的整首缓存目录

from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_lv_probe_")
config.AV_PERSIST_DIR = TMP                # 歌词搜索记忆/缓存索引都落临时目录
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")
config.UI_SHELL = True

import main as MP                            # noqa: E402,F401（确保与真应用同一套 import 图）
from core import lx_bridge as lb             # noqa: E402
from core import lyric_search_cache as lsc   # noqa: E402
from core import lx_audio_cache as ac        # noqa: E402
import ui.ui_online_music as om              # noqa: E402

# `_SimpleWorker` 换成**录制桩**：整个探针离线 —— 不起真实线程、不联网
# （`OnlineMusicDialog` 构造时也会用到它查音源状态，必须先在构造之前换掉）。
_RealWorker = om._SimpleWorker
_WORKERS = []


class _StubWorker:
    def __init__(self, token, kind, **kw):
        _WORKERS.append({"token": token, "kind": kind, "kw": dict(kw)})

    def start(self):
        pass


om._SimpleWorker = _StubWorker

app = QApplication([])
ow = om.OnlineMusicDialog()               # 轻量构造（不建主窗、无主窗依赖）

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


print("=" * 88)
print("§歌词纠错：第一遍取词后，后台全量再扫一遍并纠错（离线确定性）")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)

TGT = 200_000                              # 当前曲目时长 200s（容差 = max(3s, 10%) = 20s）


# ------------------------------------------------------------------ [A] 纯函数
print("\n[A] lx_bridge 纯函数：体检 / 质量键 / 明显更好", flush=True)
_OLD = "[00:01.00]第一行\n[03:19.00]最后一行\n"                 # 199s（容差内），无逐字
_LX = _OLD + "[wx:QUJDRA==]\n"                                  # 加一行逐字
_NOTIME = "没有时间轴的一行\n另一行\n"

_m_old = lb.lyric_meta(_OLD)
ck(_m_old["has_time"] and not _m_old["lxlyric"] and _m_old["lines"] == 2
   and _m_old["last_ms"] == 199_000,
   f"A1. lyric_meta：时间轴/逐字/行数/last_ms 都对（{_m_old}）")
ck(lb.lyric_meta(_LX)["lxlyric"] is True, "A2. lyric_meta：`[wx:]` 被认成逐字")
ck(lb.lyric_meta(_NOTIME)["has_time"] is False, "A3. lyric_meta：无时间轴认得出来")
ck(lb.lyric_meta("[00:01:02.50]a\n")["last_ms"] == 62_500,
   "A4. lyric_meta：酷狗式三段时间戳 `[00:MM:SS.xx]` 也能解析")
ck(lb.lyric_meta(_OLD)["bytes"] == len(_OLD.encode("utf-8")),
   "A5. lyric_meta：bytes 是 UTF-8 字节数")

_m_lx = lb.lyric_meta(_LX)
_m_no = lb.lyric_meta(_NOTIME)
q_lx = lb.lyric_quality_meta(_m_lx, score=0.8, target_ms=TGT)
q_old = lb.lyric_quality_meta(_m_old, score=0.8, target_ms=TGT)
q_no = lb.lyric_quality_meta(_m_no, score=0.9, target_ms=TGT)
ck(q_lx > q_old > q_no,
   "A6. 质量键：有时间轴+逐字 > 有时间轴 > 没时间轴（越大越好）")
ck(lb.lyric_quality_meta(_m_old, 0.6, TGT) < lb.lyric_quality_meta(_m_old, 0.9, TGT),
   "A7. 质量键：同结构下相似度高的排前")
ck(lb.lyric_quality_meta(_m_old, 0.9, TGT)
   > lb.lyric_quality_meta(lb.lyric_meta("[00:01.00]a\n[01:00.00]b\n"), 0.9, TGT),
   "A8. 质量键：last_ms 落在容差内（覆盖更全）> 差很远")

ck(lb.lyric_clearly_better(_m_old, _m_no, target_ms=TGT, new_score=0.5, old_score=0.9)
   is True,
   "A9. clearly_better：旧版没时间轴、新版有 → 换（哪怕分数更低）")
ck(lb.lyric_clearly_better(_m_no, _m_old, target_ms=TGT, new_score=0.99, old_score=0.5)
   is False,
   "A10. clearly_better：**丢掉**时间轴一律不换（宁缺勿滥）")
ck(lb.lyric_clearly_better(_m_lx, _m_old, target_ms=TGT,
                           new_score=0.80, old_score=0.80) is True,
   "A11. clearly_better：新版有逐字、旧版没有 → 换")
ck(lb.lyric_clearly_better(_m_old, _m_old, target_ms=TGT,
                           new_score=0.80, old_score=0.80) is False,
   "A12. clearly_better：完全一样好 → **不换**")
ck(lb.lyric_clearly_better(_m_old, _m_old, target_ms=TGT,
                           new_score=0.92, old_score=0.80) is True,
   "A13. clearly_better：分数高出 ≥0.10 → 换")
ck(lb.lyric_clearly_better(_m_old, _m_old, target_ms=TGT,
                           new_score=0.85, old_score=0.80) is False,
   "A14. clearly_better：只高 0.05（不到 0.10）→ 保守不换")
_oldfar = lb.lyric_meta("[00:01.00]a\n[10:00.00]b\n")            # 600s，超容差
_newin = lb.lyric_meta("[00:01.00]a\n[03:19.00]b\n")             # 199s，容差内
ck(lb.lyric_clearly_better(_newin, _oldfar, target_ms=TGT,
                           new_score=0.80, old_score=0.80) is True,
   "A15. clearly_better：旧版超容差、新版落容差内 → 换（同名多版本被纠正）")

# ------------------------------------------------------------------ [B] 请求层
print("\n[B] 请求层：full 透传 / timeout 覆盖 / 富字段透传", flush=True)
_seen = {}


def _fake_http_get(path, params=None, timeout=15.0, port=None):
    _seen.update({"path": path, "params": dict(params or {}), "timeout": timeout})
    return {"lyric": "[00:01.00]hi\n", "viaSource": "fake"}


_orig_http = lb._http_get
_orig_ensure = lb.ensure_server
lb._http_get = _fake_http_get
lb.ensure_server = lambda *a, **k: None
try:
    lb.fetch_lyric(platform="kw", id="1", name="x", full=True, timeout=30.0)
    ck(_seen["params"].get("full") == "1",
       f"B1. full=True → 请求带上 full=1（{_seen['params'].get('full')!r}）")
    ck(_seen["timeout"] == 30.0, f"B2. timeout 覆盖默认（{_seen['timeout']}）")
    lb.fetch_lyric(platform="kw", id="1")
    ck("full" not in _seen["params"] and _seen["timeout"] == lb._LYRIC_TIMEOUT_S,
       "B3. 默认（full=False）与旧行为一致：不带 full，用默认超时")
finally:
    lb._http_get = _orig_http
    lb.ensure_server = _orig_ensure

_passthru = {}
_orig_any = lb.fetch_lyric_any


def _fake_any(name, artist="", platforms=None, per_limit=6, target_duration=0,
              port=None, full=False):
    _passthru["full"] = full
    return {"lyric": "[00:01.00]hi\n", "tlyric": "", "rlyric": "", "lxlyric": "",
            "viaSource": "wy", "tried": [],
            "matched": {"platform": "wy", "id": "9", "score": 0.9, "durationMs": TGT}}


lb.fetch_lyric_any = _fake_any
try:
    _d = lb.fetch_and_save_lyric_any(os.path.join(TMP, "p.mp3"), "某歌",
                                     target_duration=TGT, full=True)
    ck(_passthru.get("full") is True, "B4. fetch_and_save_lyric_any 把 full 透传给 fetch_lyric_any")
    ck(bool(_d.get("matched")) and _d.get("matched", {}).get("platform") == "wy",
       "B5. fetch_and_save_lyric_any 返回里**保留 matched**")
    ck("hasTranslation" in _d and "bytes" in _d and "tried" in _d,
       "B6. fetch_and_save_lyric_any 也带回 hasTranslation/bytes/tried")
finally:
    lb.fetch_lyric_any = _orig_any

_orig_fsl = lb.fetch_and_save_lyric
_orig_dle = config.download_lyric_enabled
_orig_dla = config.lyric_autofill_enabled
lb.fetch_and_save_lyric = lambda *a, **k: {
    "ok": True, "path": os.path.join(TMP, "x.lrc"), "viaSource": "wy",
    "matched": {"platform": "wy", "score": 0.77}, "tried": [{"platform": "wy"}],
    "bytes": 123, "hasTranslation": True}
config.download_lyric_enabled = lambda *a, **k: True
config.lyric_autofill_enabled = lambda *a, **k: True
try:
    with open(os.path.join(TMP, "cached.mp3"), "wb") as _f:
        _f.write(b"\0" * 1024)
    _r = om._save_cache_lyric(os.path.join(TMP, "cached.mp3"), "kw", "1", "某歌")
    ck(_r.get("matched", {}).get("score") == 0.77 and _r.get("tried")
       and _r.get("bytes") == 123 and _r.get("hasTranslation") is True,
       f"B7. _save_cache_lyric 透传 matched/tried/bytes/hasTranslation（{_r.get('matched')}）")
    _r2 = om._save_cache_lyric("")
    ck(all(k in _r2 for k in ("matched", "tried", "bytes", "hasTranslation")),
       "B8. skipped 分支也齐这几个键（值取默认）")
finally:
    lb.fetch_and_save_lyric = _orig_fsl
    config.download_lyric_enabled = _orig_dle
    config.lyric_autofill_enabled = _orig_dla


# ------------------------------------------------------------------ 造歌工具
def make_song(name, lrc_text, platform="kw", sid="100", score=0.9, dur=TGT,
              matched_extra=None):
    dest = os.path.join(TMP, name + ".mp3")
    with open(dest, "wb") as f:
        f.write(b"\0" * 2048)
    lrc = os.path.splitext(dest)[0] + ".lrc"
    with open(lrc, "w", encoding="utf-8") as f:
        f.write(lrc_text)
    matched = dict(matched_extra or {})
    matched.update({"platform": platform, "id": sid, "score": score, "durationMs": dur})
    result = {"ok": True, "path": lrc, "dest": dest, "title": name,
              "platform": platform, "id": sid, "artist": "某歌手",
              "duration": dur, "skipped": False, "reason": "",
              "matched": matched, "tried": [{"platform": platform}, {"platform": "wy"}]}
    payload = {"dest": dest, "path": lrc, "title": name, "platform": platform,
               "id": sid, "artist": "某歌手", "duration": dur,
               "song_key": os.path.normcase(os.path.abspath(dest)),
               "old_score": score}
    return dest, lrc, result, payload


# ------------------------------------------------------------------ [C] 闸门
print("\n[C] 闸门：完备的不触发；缺项才触发", flush=True)
_c_complete = make_song("gate_ok", _LX, score=0.90)[2]
_w, _why = om._should_verify_lyric(_c_complete)
ck(_w is False, f"C1. 完备的第一遍（时间轴+逐字+高分+时长对得上）**不**触发（{_why}）")

_c_notime = make_song("gate_notime", _NOTIME, score=0.90)[2]
ck(om._should_verify_lyric(_c_notime)[0] is True, "C2. 没有时间轴 → 触发")
_c_low = make_song("gate_low", _LX, score=0.60)[2]
ck(om._should_verify_lyric(_c_low)[0] is True, "C3. 分数 < 0.85 → 触发")
_c_nodur = make_song("gate_nodur", _LX, score=0.90, dur=0)[2]
_c_nodur["duration"] = 0
ck(om._should_verify_lyric(_c_nodur)[0] is True, "C4. 时长未知（targetMs<=0）→ 触发")
_c_xplat = make_song("gate_xplat", _LX, platform="kw", score=0.90)[2]
_c_xplat["matched"]["platform"] = "wy"          # 命中来自别的平台（跨平台兜底）
ck(om._should_verify_lyric(_c_xplat)[0] is True, "C5. 跨平台兜底（命中平台≠起播平台）→ 触发")
_c_1src = make_song("gate_1src", _LX, score=0.90)[2]
_c_1src["tried"] = [{"platform": "kw"}]         # 第一遍只有 1 个源
ck(om._should_verify_lyric(_c_1src)[0] is True, "C6. 第一遍只有 1 个源返回 → 触发")
_c_lxnomark = make_song("gate_nolx", _OLD, score=0.95)[2]
ck(om._should_verify_lyric(_c_lxnomark)[0] is True, "C7. 没有逐字（无 [wx:]）→ 触发")
_c_lrclib = make_song("gate_lrclib", _LX, platform="kw", score=0.95)[2]
_c_lrclib["matched"]["how"] = "lrclib"
_c_lrclib["matched"]["platform"] = "lrclib"
ck(om._should_verify_lyric(_c_lrclib)[0] is False, "C8. 命中 LRCLIB 且分数很高 → 不触发")

# ------------------------------------------------------------------ 离线取词桩
_FAKE = {"text": "", "matched": {}, "tried": [], "calls": 0, "fail": False, "full": []}
_orig_fsla = lb.fetch_and_save_lyric_any


def _fake_fsla(audio_path, name, artist="", encoding=None, with_translation=True,
               platforms=None, target_duration=0, port=None, full=False):
    _FAKE["calls"] += 1
    _FAKE["full"].append(full)
    if _FAKE["fail"]:
        return {"ok": False, "path": "", "reason": "桩：全量没取到",
                "matched": {}, "tried": [], "bytes": 0, "hasTranslation": False}
    p = lb.save_lyric(_FAKE["text"], audio_path, encoding=encoding)
    if not p:
        return {"ok": False, "path": "", "reason": "桩：写字失败", "matched": {},
                "tried": [], "bytes": 0, "hasTranslation": False}
    return {"ok": True, "path": p, "viaSource": "fake", "matched": _FAKE["matched"],
            "tried": _FAKE["tried"], "bytes": os.path.getsize(p),
            "hasTranslation": False}


lb.fetch_and_save_lyric_any = _fake_fsla

# ------------------------------------------------------------------ [D] 护栏 1：人工
print("\n[D] 护栏 1：人工挑过的版本 → 绝不覆盖", flush=True)
d_dest, d_lrc, d_result, d_payload = make_song("manual_song", _OLD, score=0.5)
MINE = "[00:01.00]我自己挑的\n[00:02.00]谁都不许动\n"
with open(d_lrc, "w", encoding="utf-8") as f:
    f.write(MINE)
_before_bytes = open(d_lrc, "rb").read()
lsc.put_current(d_payload["song_key"], "wy:888", name="我自己挑的")
ck(lsc.is_manual(d_payload["song_key"]) is True, "D1. is_manual 认得出来人工挑过")
_FAKE.update({"text": _LX, "matched": {"score": 0.99, "platform": "wy"},
              "tried": [{"platform": "wy"}], "calls": 0})
_d_res = om._verify_cached_lyric(d_payload)
ck(_d_res.get("skipped") is True, "D2. 人工挑过 → 直接放弃（skipped）")
ck(_FAKE["calls"] == 0, "D3. 连取词都没发（一次网络都不占）")
ck(open(d_lrc, "rb").read() == _before_bytes,
   "D4. **文件内容一字不变**（护栏生效）")

# ------------------------------------------------------------------ [E] 护栏 2：明显更好
print("\n[E] 护栏 2：只有明显更好才替换", flush=True)
e_dest, e_lrc, e_result, e_payload = make_song("better_song", _OLD, score=0.90)
_put_calls = []
# ⚠ 必须打真身：`ui_online_music` 走的是**它自己导入的那份** `lx_audio_cache`
# （双路导入 + 探针把 core/ 也挂进 sys.path → `core.lx_audio_cache` 与 `lx_audio_cache`
#  是两个模块对象，§8.72.4 的老坑）。打 `om._audio_cache` 才打得中。
_ac_mod = om._audio_cache
_orig_put = _ac_mod.put_lyric


def _spy_put(platform, song_id, title, lrc_path):
    _put_calls.append((platform, song_id, title, lrc_path))
    return _orig_put(platform, song_id, title, lrc_path)


_ac_mod.put_lyric = _spy_put
_lyric_sig = {"n": 0}
ow.lyric_cached.connect(lambda _t="": _lyric_sig.__setitem__("n", _lyric_sig["n"] + 1))

# E1: 新版"一样好甚至更差" → 不替换
_FAKE.update({"text": _OLD, "matched": {"score": 0.90, "platform": "kw"},
              "tried": [{"platform": "kw"}], "calls": 0})
_before = open(e_lrc, "rb").read()
_r = om._verify_cached_lyric(e_payload)
ck(_r.get("replaced") is not True, "E1. 新版一样好 → **不替换**")
ck(open(e_lrc, "rb").read() == _before, "E2. 文件没被动过")
_FAKE.update({"text": "[00:01.00]新版反而没时间轴\n",
              "matched": {"score": 0.99, "platform": "kw"}})
_r = om._verify_cached_lyric(e_payload)
ck(_r.get("replaced") is not True and open(e_lrc, "rb").read() == _before,
   "E3. 新版更差（丢时间轴）→ 不替换，原文还在")

# E2: 新版有逐字、旧版没有 → 替换 + 索引更新 + 信号
_FAKE.update({"text": _LX, "matched": {"score": 0.90, "platform": "kw"},
              "tried": [{"platform": "kw"}], "calls": 0})
_put_calls.clear()
_sig0 = _lyric_sig["n"]
_r = om._verify_cached_lyric(e_payload)
ck(_r.get("replaced") is True and _r.get("ok") is True,
   f"E4. 新版有逐字 → **替换**（{_r.get('reason')}）")
ck("[wx:" in open(e_lrc, encoding="utf-8-sig").read() and open(e_lrc, "rb").read() != _before,
   "E5. `.lrc` 内容真的变了（含逐字）")
ck(_FAKE["full"] and _FAKE["full"][-1] is True, "E6. 全量取词确实用 full=True")
ow._on_lyric_verify_done(0, _r)                        # 走结果处理：索引 + 刷新
ck(_put_calls and _put_calls[-1][2] == "better_song",
   f"E7. `lx_audio_cache.put_lyric` 索引更新了（{_put_calls[-1] if _put_calls else '无'}）")
ck(_lyric_sig["n"] == _sig0 + 1, "E8. `lyric_cached` 信号发了（两窗刷新链路）")
ac.put_lyric = _ac_mod.put_lyric = _orig_put

# ------------------------------------------------------------------ [F] 串行
print("\n[F] 串行：同一时刻只允许一个在跑（第二个排队）", flush=True)
f1_dest, f1_lrc, f1_result, f1_payload = make_song("serial_a", _OLD, score=0.9)
f2_dest, f2_lrc, f2_result, f2_payload = make_song("serial_b", _OLD, score=0.9)
ow._note_lyric_got(f1_result)
ow._note_lyric_got(f2_result)
ow._lyric_verify_done.clear()
ow._lyric_verify_inflight.clear()
ow._lyric_verify_pending = None
_WORKERS.clear()
ow._maybe_start_lyric_verify(f1_result)
ow._maybe_start_lyric_verify(f2_result)
_v1 = [w for w in _WORKERS if w["kind"] == "lyric_verify"]
ck(len(_v1) == 1 and len(ow._lyric_verify_inflight) == 1,
   f"F1. 连续触发两次 → 只有 1 个在跑（起了 {len(_v1)} 个）")
ck(ow._lyric_verify_pending is not None
   and ow._lyric_verify_pending.get("title") == "serial_b",
   "F2. 第二个进了排队位（排队而非跳过）")
ow._on_lyric_verify_done(0, {"song_key": f1_payload["song_key"], "title": "serial_a",
                             "replaced": False, "reason": "测试"})
_v2 = [w for w in _WORKERS if w["kind"] == "lyric_verify"]
ck(len(_v2) == 2 and ow._lyric_verify_pending is None,
   f"F3. 前一个跑完 → 排队那个被放行（共起了 {len(_v2)} 个）")

# ------------------------------------------------------------------ [G] 时间窗
print("\n[G] 时间窗：超过 45s 的不触发", flush=True)
g_dest, g_lrc, g_result, g_payload = make_song("window_song", _OLD, score=0.9)
ow._lyric_verify_done.clear()
ow._lyric_verify_inflight.clear()
ow._lyric_verify_pending = None
ow._lyric_got_at[g_payload["song_key"]] = time.monotonic() - 60     # 已经过了 60s
_WORKERS.clear()
ow._maybe_start_lyric_verify(g_result)
ck(not [w for w in _WORKERS if w["kind"] == "lyric_verify"]
   and g_payload["song_key"] not in ow._lyric_verify_done,
   "G1. 歌词到手已超过 45s → **不触发**")
ow._lyric_got_at[g_payload["song_key"]] = time.monotonic()          # 刚刚拿到
ow._maybe_start_lyric_verify(g_result)
ck([w for w in _WORKERS if w["kind"] == "lyric_verify"],
   "G2. 刚拿到（0s）→ 触发（时间窗不是「永久关闭」）")

# ------------------------------------------------------------------ [H] 不干扰
print("\n[H] 不干扰：cache/lyric_pre/lyric 的去重键集合", flush=True)
_h_dest, _h_lrc, h_result, h_payload = make_song("isolate_song", _OLD, score=0.9)
ow._lyric_inflight.add("lyric:kw:999")
ow._lyric_pre_done.add("lyric:kw:999")
ow._cache_inflight.add("kw:998")
ow._pic_inflight.add("pic:kw:997")
_before = (set(ow._lyric_inflight), set(ow._lyric_pre_done),
           set(ow._cache_inflight), set(ow._pic_inflight))
ow._lyric_verify_done.clear()
ow._lyric_verify_inflight.clear()
ow._maybe_start_lyric_verify(h_result)
ow._on_lyric_verify_done(0, {"song_key": h_payload["song_key"],
                            "title": "isolate_song", "replaced": False,
                            "reason": "测试"})
_after = (set(ow._lyric_inflight), set(ow._lyric_pre_done),
          set(ow._cache_inflight), set(ow._pic_inflight))
ck(_before == _after, "H1. 三条老去重键集合**一个都没动**")
ck(ow._lyric_verify_done is not ow._lyric_pre_done
   and ow._lyric_verify_inflight is not ow._lyric_inflight,
   "H2. 纠错用的是**独立**的一套 set（语义不混）")
ow._lyric_inflight.clear()
ow._lyric_pre_done.clear()
ow._cache_inflight.clear()
ow._pic_inflight.clear()

# ------------------------------------------------------------------ [I] 真分支 + 开关
print("\n[I] 真 worker 分支 `lyric_verify` + 环境变量兜底", flush=True)
i_dest, i_lrc, i_result, i_payload = make_song("branch_song", _OLD, score=0.9)
_FAKE.update({"text": _LX, "matched": {"score": 0.9, "platform": "kw"},
              "tried": [{"platform": "kw"}], "calls": 0, "full": []})
_emitted = {"n": 0}
om._EMITTER.lyric_verify_done.connect(lambda _t, _r: _emitted.__setitem__("n", _emitted["n"] + 1))
_i_before = open(i_lrc, "rb").read()
_RealWorker(7, "lyric_verify", **i_payload).run()               # 同步跑真分支
ck(_emitted["n"] == 1, "I1. `lyric_verify` 分支跑通并发出 `lyric_verify_done`")
ck(open(i_lrc, "rb").read() != _i_before and "[wx:" in open(i_lrc, encoding="utf-8-sig").read(),
   "I2. 真分支确实把更全的版本落盘了")

os.environ["AV_LYRIC_VERIFY"] = "0"
try:
    _WORKERS.clear()
    ow._lyric_verify_done.clear()
    ow._lyric_verify_pending = None
    j_dest, j_lrc, j_result, j_payload = make_song("env_off", _OLD, score=0.9)
    ow._note_lyric_got(j_result)
    ow._maybe_start_lyric_verify(j_result)
    ck(not _WORKERS and ow._lyric_verify_pending is None,
       "I3. `AV_LYRIC_VERIFY=0` → 兜底关闭（不起 worker）")
finally:
    os.environ.pop("AV_LYRIC_VERIFY", None)

print("\n" + "=" * 88)
# ============================================================ [J] §8.159 全量模式**真的比**
print("\n[J] §8.159 全量模式必须真的比（不能「第一个够好」就返回）", flush=True)
_orig_search, _orig_fetch = lb.search, lb.fetch_lyric
_SONG = "测试歌名"
_TGT = 200000
# 两个平台都"够好"，但 tx 那份**带真逐字**、wy 那份没有 —— 全量模式应该选中 tx。
# 若还是"第一个够好就返回"，就只会命中排在前面的 wy（= 白跑一遍）。
_LRC_PLAIN = "[00:00.00]第一行\n[01:00.00]第二行\n[03:15.00]第三行\n"
_LRC_CHAR = "[00:00.00]第一行\n[01:00.00]第二行\n[03:15.00]第三行\n"


def _fake_search(plat, kw, limit=6, port=None):
    return [{"name": _SONG, "artist": "歌手", "id": "%s-1" % plat,
             "duration": _TGT, "extra": {}}]


def _fake_fetch(platform="kw", id="", name=None, album_id=None, source=None,
                port=None, full=False, timeout=None):
    return {"lyric": _LRC_CHAR if platform == "tx" else _LRC_PLAIN,
            "tlyric": "", "rlyric": "",
            "lxlyric": ("[00:00.00][00:00.00]逐 字 时 间 戳\n" if platform == "tx" else "")}


try:
    lb.search, lb.fetch_lyric = _fake_search, _fake_fetch
    _r_full = lb.fetch_lyric_any(_SONG, artist="歌手", platforms=("wy", "tx"),
                                 target_duration=_TGT, full=True)
    _r_1st = lb.fetch_lyric_any(_SONG, artist="歌手", platforms=("wy", "tx"),
                                target_duration=_TGT, full=False)
finally:
    lb.search, lb.fetch_lyric = _orig_search, _orig_fetch
_pf = str((_r_full.get("matched") or {}).get("platform") or "")
_p1 = str((_r_1st.get("matched") or {}).get("platform") or "")
ck(_pf == "tx",
   f"J1. 全量模式**把两个平台都比了**并选了「有逐字」的那份（选中 {_pf or '-'}）"
   " —— 不再「第一个够好就返回」")
ck(bool(str(_r_full.get("lxlyric") or "").strip())
   and int(_r_full.get("compared") or 0) == 2,
   f"J2. 结果带着逐字字段 + 「比了几个平台」的痕迹（compared={_r_full.get('compared')}）")
ck(any("未选中" in str(t.get("error") or "") for t in (_r_full.get("tried") or [])),
   "J3. 落选的候选写进 `tried`（可查，不是悄悄丢掉）")
ck(_p1 == "wy" and _r_1st.get("compared") is None,
   f"J4. 对照：**非**全量模式仍是「第一个够好就返回」（命中 {_p1 or '-'}、无比对痕迹）"
   " —— 说明全量是另一条路，不是把同一份结果重跑一遍")

print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
