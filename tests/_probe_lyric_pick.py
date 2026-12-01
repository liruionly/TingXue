# -*- coding: utf-8 -*-
r"""歌词「时长优先」挑选 + 封面写回原因 + 下载目录定位（§2026-09-23，用户）。

用户两条反馈的离线回归网：
  · 「歌词匹配错误率有点高，提升时长匹配的优先级」；
  · 「下载后没有封面，手动选择封面应用后仍然无封面（已下载文件在 C:\Music）」。

三块：
  [A] `lx_bridge._pick_lyric_candidate`：同名多版本按时长决胜。**分层**是关键（§8.135 用户口径）——
      0 层 时长已知且 |Δ| ≤ 容差（`max(3s, 10%)`）；1 层 时长已知但超容差；2 层 时长未知。
      即**"时长已知"一律排在"时长未知"之前**（没给时长的源更不可信）。
  [B] `pic_embed.embed_cover_bytes_ex`：如实带回失败原因。原来所有失败都吞成 `False`，
      上层只能笼统报「这个音频格式不支持嵌入封面」，可**文件被占用**也是 `False`。
  [C] `MusicPlayerApp._downloaded_file_for`：在下载目录里认出「这首歌的那份文件」——
      手动挑的封面必须也能写进它，否则用户看到的就是「文件里始终没封面」。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_lyric_pick.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(
    tempfile.mkdtemp(prefix="mp_lp_cfg_"), "cfg.json")

from core import lx_bridge as lb          # noqa: E402
from core import pic_embed as pe          # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def pick(cands, tgt):
    """cands: [(名字, 时长ms, 相似度)] → 返回被选中的名字。"""
    scored = [({"name": n, "duration": d}, sc) for n, d, sc in cands]
    return lb._pick_lyric_candidate(scored, tgt)[0]["name"]


print("=" * 88)
print("歌词按时长决胜 + 封面写回原因 + 下载目录定位（§2026-09-23）")
print("=" * 88)

# ------------------------------------------------------------------ A 时长优先
print("\n[A] _pick_lyric_candidate：时长优先", flush=True)
T = 200_000
ck(pick([("原版", 260_000, 0.95), ("DJ版", 201_000, 0.80)], T) == "DJ版",
   "A1. 时长对得上的候选压过「时长差 60s 但更像」的候选（时长优先）")
ck(pick([("原版", 201_000, 0.80), ("现场版", 202_500, 0.95)], T) == "现场版",
   "A2. §8.136 口径：都在容差内（都进 0 层）→ **相似度高的赢**"
   "（Δ 退为同分兜底；旧口径是 Δ 小的赢）")
ck(pick([("甲", 205_000, 0.90), ("乙", 201_000, 0.90)], T) == "乙",
   "A2b. 相似度同分时 Δ 更小的赢 —— 时长仍在起作用")
ck(pick([("甲", 0, 0.70), ("乙", 260_000, 0.99)], T) == "乙",
   "A3. §8.135 口径反转：**「时长已知但差很远」仍排在「时长未知」之前**"
   "（已知信息总比未知强；旧口径是反过来）")
ck(pick([("甲", 0, 0.90), ("乙", 0, 0.60)], T) == "甲",
   "A4. 都没给时长 → 退回纯相似度")
ck(pick([("原版", 260_000, 0.90), ("某版", 201_000, 0.90)], 0) == "原版",
   "A5. 拿不到当前时长（0）→ 与老实现一致（纯相似度）")
ck(lb._pick_lyric_candidate([({"duration": T}, 1.0)], T)[0]["duration"] == T,
   "A6. 只有一个候选时也稳定返回它")
# 容差 = max(3 秒, 目标时长 × 10%)（§8.135 用户："时长相差 10% 以内的才会进一步比较"）
ck(lb._lyric_dur_tol_ms(200_000) == 20_000 and lb._lyric_dur_tol_ms(1_200_000) == 120_000,
   f"A7. 容差按 10% 放大（200s→{lb._lyric_dur_tol_ms(200_000)}ms，"
   f"1200s→{lb._lyric_dur_tol_ms(1_200_000)}ms）")
ck(lb._lyric_dur_tol_ms(20_000) == 3_000 and lb._lyric_dur_tol_ms(0) == 3_000,
   f"A8. 短歌/未知时长有**绝对下限 3 秒**（20s→{lb._lyric_dur_tol_ms(20_000)}ms）")
ck(pick([("十秒内", 219_000, 0.70), ("差 60s 但更像", 260_000, 0.99)], T) == "十秒内",
   "A9. 10% 容差之内（Δ=19s ≤ 20s）就压过「差得远但更像」的")
ck(pick([("超容差", 400_000, 0.60), ("没给时长", 0, 0.99)], T) == "超容差",
   "A10. 超出容差的（Δ=200s）也仍压过「没给时长」—— 与 A3 同一条规则")

# ------------------------------------------------------------------ B 失败原因
print("\n[B] embed_cover_bytes_ex：如实带回原因", flush=True)
_tmp = tempfile.mkdtemp(prefix="mp_lp_")
_good = os.path.join(_tmp, "a.mp3")
with open(_good, "wb") as f:
    f.write(b"\0" * 2048)
_img = b"\xff\xd8\xff\xe0" + b"\0" * 200            # 假 JPEG（>64 字节）
ok, why = pe.embed_cover_bytes_ex(_good, _img)
ck((ok and not why) or ((not ok) and bool(why)),
   f"B1. 返回成对的 (ok, reason)（ok={ok}，reason={why[:36]!r}）")
_bad_missing, why_missing = pe.embed_cover_bytes_ex(os.path.join(_tmp, "没有这个.mp3"), _img)[0:2]
ck(not _bad_missing and "不存在" in why_missing, f"B2. 文件不存在 → 说清（{why_missing}）")
_bad_empty, why_empty = pe.embed_cover_bytes_ex(_good, b"")[0:2]
ck(not _bad_empty and "空" in why_empty, f"B3. 图片为空 → 说清（{why_empty}）")
_wma = os.path.join(_tmp, "b.wma")
with open(_wma, "wb") as f:
    f.write(b"\0" * 2048)
_bad_wma, why_wma = pe.embed_cover_bytes_ex(_wma, _img)[0:2]
ck(not _bad_wma and "不支持" in why_wma, f"B4. 容器不支持 → 明说是格式问题（{why_wma}）")
ck(pe.embed_cover_bytes(_wma, _img) is False,
   "B5. 旧的布尔版行为不变（仍是 False，不抛错）")

# ------------------------------------------------------------------ C 下载目录定位
print("\n[C] _downloaded_file_for：在下载目录里认文件", flush=True)
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication([])
import main as MP  # noqa: E402

_dl = tempfile.mkdtemp(prefix="mp_dl_")
_old = config.audio_download_dir
config.audio_download_dir = lambda *a, **k: _dl
try:
    open(os.path.join(_dl, "夜曲 - 周杰伦.mp3"), "wb").close()
    open(os.path.join(_dl, "别的歌 - 别人.flac"), "wb").close()
    open(os.path.join(_dl, "不是音频.txt"), "wb").close()
    fn = MP.MusicPlayerApp._downloaded_file_for
    got = fn(object(), "夜曲", "周杰伦")
    ck(os.path.basename(got) == "夜曲 - 周杰伦.mp3",
       f"C1. 找到下载的那份（{os.path.basename(got) or '无'}）")
    ck(fn(object(), "夜曲", "") == "",
       "C2. 歌手对不上时不误认成同名前缀的别的文件")
    ck(fn(object(), "根本不存在的歌", "") == "", "C3. 没有就返回空（不瞎猜）")
    open(os.path.join(_dl, "笑纳 - 花僮 (2).mp3"), "wb").close()
    got2 = fn(object(), "笑纳", "花僮")
    ck(os.path.basename(got2) == "笑纳 - 花僮 (2).mp3",
       f"C4. 允许「(2)」这类去重后缀（{os.path.basename(got2) or '无'}）")
finally:
    config.audio_download_dir = _old

print("\n" + "=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
if FAIL:
    print("失败项：")
    for m in FAIL:
        print("  - " + m)
print("=" * 88)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
