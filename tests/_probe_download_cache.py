# -*- coding: utf-8 -*-
r"""§8.212（用户）：播放已在用本地缓存，但"下载"却失败 → 直接把缓存另存为下载文件。

用户原话："发现很多时候已经缓存成功开始播放了，下载依然失败。在缓存成功并且使用（自动）
的情况下，能否直接把缓存保存为下载文件？"

判据分四组（**全程离线**，`resolve_url` / `download_audio` 打桩成"一碰就炸"）：
  [A] `lx_audio_cache.entry_info`：只读快照（不计数 `hits`、不清理坏条目、没有则返回 {}）；
  [B] `lxbridge.save_cached_audio`：与 `download_audio` 同一套命名、同名自动加序号、
      扩展名按缓存真实后缀纠正、源文件缺失报错；
  [C] `_SimpleWorker(kind="download")`：
      ① 音质匹配（或用户选了"自动"）→ **零网络**直接另存，歌词/封面也从缓存带走；
      ② 用户明确选了别的音质 → 先走网络；网络失败 → 退回缓存，状态仍算下载成功；
  [D] `_on_download_done` 状态行如实写「取自播放缓存」。

用法：python tests\_probe_download_cache.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["AV_HOTKEYS"] = "0"

from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_PERSIST = tempfile.mkdtemp(prefix="mp_dlc_")
config.AV_PERSIST_DIR = _PERSIST
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST, "cfg.json")
config.UI_SHELL = True

import main as MP                                    # noqa: E402
import core.lx_bridge as LB                          # noqa: E402
import ui.ui_online_music as OM                      # noqa: E402

AC = OM._audio_cache                                 # 打真身（双路导入取 ui 用的那份）
# §8.223：`_check_downloaded` 会读时长（ffmpeg）与无损魔数 —— 本探针用的是假文件，
# 只关心"缓存优先/退回缓存"这条链路，所以把时长探针打桩成固定 180s。
OM._probe_audio_duration = lambda _p: 180.0
PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  SKIP  " + msg, flush=True)


app = QApplication([])


def pump(sec, dt=0.01):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(dt)


_DL = tempfile.mkdtemp(prefix="mp_dlc_dl_")
_FILE = tempfile.mkdtemp(prefix="mp_dlc_file_")
_PLAT, _SID = "kw", "88888"


def _mk(name, size=70 * 1024, lrc=None):
    """造一个"看起来像音频"的文件。

    §8.217 起 `_check_downloaded` 会拦"小于 64KB 的坏文件"，§8.223 还会读时长/魔数，
    所以这里用 70KB 的假 ID3 文件，并把时长探针打桩（见下方 `_probe_audio_duration`）。
    """
    p = os.path.join(_FILE, name)
    with open(p, "wb") as f:
        f.write(b"ID3" + b"\0" * size)
    if lrc:
        with open(os.path.splitext(p)[0] + ".lrc", "w", encoding="utf-8") as f:
            f.write(lrc)
    return p


# ==================================================== [A] entry_info
print("\n[A] `entry_info`：只读快照（不计数、不清理）", flush=True)
ck(AC.entry_info(_PLAT, _SID) == {}, "A1. 没缓存 → {}")
ck(AC.entry_info("", _SID) == {} and AC.entry_info(_PLAT, "") == {},
   "A2. 缺平台/缺 id → {}（不崩）")

_src = _mk("cache_src.mp3", lrc="[00:00]测试歌词\n")
_ok = AC.put(_PLAT, _SID, _src, quality="320k", title="测试歌")
ck(bool(_ok), "A3. 前置：缓存条目写入成功")
_info = AC.entry_info(_PLAT, _SID)
ck(bool(_info.get("file")) and _info.get("quality") == "320k"
   and _info.get("title") == "测试歌",
   f"A4. 快照字段完整（{_info}）")
_hits0 = AC.stats()["entries"] and next(
    (e.get("hits") for e in AC.stats()["entries"] if e.get("key") == f"{_PLAT}:{_SID}"), 0)
AC.entry_info(_PLAT, _SID)
_hits1 = next((e.get("hits") for e in AC.stats()["entries"]
               if e.get("key") == f"{_PLAT}:{_SID}"), 0)
ck(int(_hits1 or 0) == int(_hits0 or 0),
   f"A5. `entry_info` **不计数**（hits {_hits0} → {_hits1}）")

# ==================================================== [B] save_cached_audio
print("\n[B] `save_cached_audio`：命名规则 / 序号 / 扩展名纠正", flush=True)
_dest = LB.save_cached_audio(_src, title="测试歌", artist="测试歌手", download_dir=_DL)
ck(os.path.isfile(_dest) and os.path.basename(_dest) == "测试歌 - 测试歌手.mp3",
   f"B1. 与 `download_audio` 同款命名（{os.path.basename(_dest)}）")
with open(_src, "rb") as f1, open(_dest, "rb") as f2:
    ck(f1.read() == f2.read(), "B2. 复制内容逐字节一致")
_dest2 = LB.save_cached_audio(_src, title="测试歌", artist="测试歌手", download_dir=_DL)
ck(os.path.basename(_dest2) == "测试歌 - 测试歌手(1).mp3",
   f"B3. 同名自动加序号（{os.path.basename(_dest2)}）")
_dest3 = LB.save_cached_audio(_src, title="测试歌", download_dir=_DL, filename="别的名字.flac")
ck(_dest3.endswith(".mp3") and os.path.basename(_dest3).startswith("别的名字"),
   f"B4. 扩展名按缓存真实后缀纠正（mp3 不会被存成 .flac：{os.path.basename(_dest3)}）")
try:
    LB.save_cached_audio(os.path.join(_FILE, "不存在.mp3"), title="x", download_dir=_DL)
    ck(False, "B5. 源缺失应当报错")
except Exception as e:  # noqa: BLE001
    ck("缓存文件不存在" in str(e), f"B5. 源缺失报错（{e}）")


# ==================================================== [C] worker 整链路
print("\n[C] `_SimpleWorker(kind=download)`：缓存优先 / 网络失败退回缓存", flush=True)


def _boom(*a, **k):
    raise AssertionError("不该联网：已缓存的文件应当直接复制")


_got = []
OM._EMITTER.download_done.connect(lambda tok, res: _got.append((tok, res)))


def _run_download(**kw):
    _got.clear()
    w = OM._SimpleWorker(1, "download", **kw)
    w.run()
    pump(0.05)
    return _got[-1][1] if _got else None


_real_resolve, _real_dl = LB.resolve_url, LB.download_audio
# §8.223：本组是**全程离线**，跨平台补源会真的去搜其它平台 → 一并打桩成"搜不到"。
_real_search = LB.search
LB.search = lambda *a, **k: []
LB.resolve_url = _boom
LB.download_audio = _boom
try:
    res = _run_download(platform=_PLAT, id=_SID, name="测试歌", artist="测试歌手",
                        quality="", download_dir=_DL, with_lyric=True,
                        lyric_format="utf8", lyric_translation=True, with_pic=True)
finally:
    LB.resolve_url, LB.download_audio = _real_resolve, _real_dl
ck(isinstance(res, dict) and res.get("from_cache") is True,
   f"C1. 自动音质 → 走缓存（from_cache={res.get('from_cache') if isinstance(res, dict) else res}）")
ck(bool(res.get("path")) and os.path.isfile(res["path"]),
   "C2. 文件真的落到了下载目录")
ck(bool((res.get("lyric") or {}).get("ok")) and os.path.isfile((res.get("lyric") or {}).get("path") or ""),
   f"C3. 缓存旁边的歌词也复制走（{os.path.basename((res.get('lyric') or {}).get('path') or '')}）")
ck(res.get("pic") is False,
   "C4. 封面不联网重取（缓存文件里本来就没有则如实为 False）")

# 用户明确选了别的音质：先走网络；网络炸了 → 退回缓存
_got.clear()
_real_resolve, _real_dl = LB.resolve_url, LB.download_audio
LB.resolve_url = lambda *a, **k: {"url": "http://bad/x.mp3", "viaSource": "bad",
                                  "quality": "flac"}
LB.download_audio = _boom
try:
    res2 = _run_download(platform=_PLAT, id=_SID, name="测试歌", artist="测试歌手",
                         quality="flac", download_dir=_DL, with_lyric=True,
                         lyric_format="utf8", lyric_translation=True, with_pic=True)
finally:
    LB.resolve_url, LB.download_audio = _real_resolve, _real_dl
ck(isinstance(res2, dict) and res2.get("from_cache") is True,
   "C5. 网络失败后退回缓存，下载仍算成功")
ck(res2.get("requested") == "flac" and res2.get("quality") == "320k",
   f"C6. 如实带回「要的是 flac、缓存里是 320k」（{res2.get('requested')} / {res2.get('quality')}）")

# 没有任何缓存 + 网络失败 → 仍然失败（不掩盖真错误）
AC.remove(_PLAT, _SID)
_got.clear()
LB.resolve_url = _boom
try:
    _r = _run_download(platform=_PLAT, id="99999", name="无缓存", artist="",
                       quality="", download_dir=_DL, with_lyric=False, with_pic=False)
finally:
    LB.resolve_url = _real_resolve
ck(isinstance(_r, Exception), f"C7. 没缓存时网络失败照旧报错（{_r}）")
LB.search = _real_search

# ==================================================== [D] 状态行
print("\n[D] `_on_download_done`：状态行 —— 路径一次 / 大小 / 歌词·封面 OK·错误", flush=True)
# §8.225（用户 2026-11-02）：大小文案规则 —— 个位数保留两位、其余一位。
_MB = 1024 * 1024
ck(OM._fmt_size_mb(1.86 * _MB) == "1.86MB", "D0a. <10MB 保留两位（1.86MB）")
ck(OM._fmt_size_mb(35.1 * _MB) == "35.1MB", "D0b. ≥10MB 保留一位（35.1MB）")
ck(OM._fmt_size_mb(9.99 * _MB) == "9.99MB" and OM._fmt_size_mb(10.0 * _MB) == "10.0MB",
   "D0c. 9→10 的分界（9.99MB / 10.0MB）")
ck(OM._fmt_size_mb(0) == "" and OM._fmt_size_mb(None) == "",
   "D0d. 0/None 不给大小（免得出现 0.00MB）")

AC.put(_PLAT, _SID, _src, quality="320k", title="测试歌")
player = MP.MusicPlayerApp(app)
player.show()
pump(0.8)
ow = player.online_win
ow._download_token = 7
ow._download_zone = None
ow._download_open_editor = False
_res = {"path": _dest, "title": "测试歌", "quality": "320k", "requested": "",
        "from_cache": True, "via": "本地缓存",
        "lyric": {"ok": True, "path": _dest[:-4] + ".lrc", "reason": "来自缓存"}}
ow._on_download_done(7, _res)
_st = ow.lbl_status.text()
ck(all(x not in _st for x in ("取自播放缓存", "列表共", "换源", "来自")),
   f"D1. §8.228 状态行不再写缓存来源/列表数量/换源说明（{_st}）")
ck("已下载" in _st and "下载失败" not in _st, "D2. 结果算「下载成功」而非失败")
ck("→" not in _st, f"D3. 文件名不写两遍（没有「→ 路径」）")
ck(_dest in _st and _st.count(os.path.basename(_dest)) == 1,
   f"D4. 完整路径只出现一次（{os.path.basename(_dest)}）")
_size_txt = OM._fmt_size_mb(os.path.getsize(_dest))
ck(bool(_size_txt) and f"{_dest}, {_size_txt}" in _st,
   f"D5. 路径后面紧跟文件大小（{_size_txt}）")
_qs = OM._q_short("320k")
ck(f"{_size_txt}, {_qs}" in _st and "（高品" not in _st,
   f"D6. 大小之后是音质短名（{_qs}），不再带「（高品 mp3）」括注")
ck(f"{_qs} 歌词 " in _st, "D6b. §8.228 歌词/封面紧跟码率之后")
ck(f'歌词 <span style="color:{OM._OK_COLOR}">OK</span>' in _st,
   "D7. 歌词成功 → 「歌词」默认色 + 绿色 OK")
ck("封面" not in _st, "D8. 这次没取封面（result 无 pic 键）→ 不出现封面字样")

# 歌词失败 + 封面成功
_res2 = dict(_res, lyric={"ok": False, "path": "", "reason": "取词失败"},
             pic=True)
ow._on_download_done(7, _res2)
_st2 = ow.lbl_status.text()
ck(f'歌词 <span style="color:{OM._ERR_COLOR}">错误</span>' in _st2,
   "D9. 歌词失败 → 「歌词」默认色 + 红色 错误")
ck(f'封面 <span style="color:{OM._OK_COLOR}">OK</span>' in _st2,
   "D10. 封面取到并嵌入 → 「封面」默认色 + 绿色 OK")
ck("取词失败" not in _st2 and ".lrc" not in _st2,
   "D11. 歌词细节不再刷屏（不写原因、不写 .lrc 文件名）")
# §8.228：请求无损却拿到 320K 时，不再写「（音源不支持 flac…）」这类括注
_res2b = dict(_res2, requested="flac")
ow._on_download_done(7, _res2b)
_st2b = ow.lbl_status.text()
ck("音源不支持" not in _st2b and "音源实际为" not in _st2b,
   f"D11b. 音质降级不再写在状态行（{_st2b}）")

# 封面取到了但嵌不进去 → 对用户仍是"没封面"
_res3 = dict(_res2, pic=True, pic_embedded=False)
ow._on_download_done(7, _res3)
_st3 = ow.lbl_status.text()
ck(f'封面 <span style="color:{OM._ERR_COLOR}">错误</span>' in _st3,
   "D12. 嵌入失败 → 「封面」默认色 + 红色 错误")
ck(OM._OK_COLOR not in _st3, "D13. 两项都失败时没有绿色片段")
ck("（" not in _st3 and "(" not in _st3, f"D13b. 状态行没有多余括注（{_st3}）")

ck(ow.lbl_target.parentWidget() is None and not ow.lbl_target.isVisible(),
   "D14. 「播放到：A｜音乐」标签已隐藏且不在布局里")

# ==================================================== 汇总
print("\n" + "=" * 88)
print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项" + (f"，跳过 {len(SKIP)} 项" if SKIP else ""))
for m in FAIL:
    print("  FAIL  " + m)
sys.exit(0 if not FAIL else 1)
