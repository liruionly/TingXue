# -*- coding: utf-8 -*-
r"""§8.186 逐字歌词：行首「角色标记」（男：/女：/合：…）**不计入卡拉OK计时**。

用户："逐字歌词：能否跳过'男：'、'女：'、'合：'的计时？"
定案（用户选）：前缀**开场即算已唱**（时间全留给歌词），并覆盖常见变体。

判据分五组：
  [A] `role_prefix_len` 纯函数：全/半角冒号、中英文/方头括号、男声/女声/合唱等；
      **反例**："合上眼睛""男儿当自强""女人花"这些真歌词必须**不**被误伤。
  [B] `chars_frac`（**真逐字**）：给了前缀就"开场已唱"，前缀段不占时间；
      `skip=0` 时行为与旧版**逐字不差**（不能改坏没前缀的行）。
  [C] `karaoke_frac`（**无逐字 → 估算**）：from 前缀占比起步、到本句末尾收满；
      没前缀的行分毫不动。
  [D] 真链路：`LyricLabel`（主窗）与 `_LyricCanvas`（桌面歌词）读同一个 frac ——
      **两个窗口必须一致**；真逐字数据（`[wx:]`）那条路也走通。
  [E] 反例保护：以角色字开头但**不是**标记的歌词，进度仍从 0 起。

用法：python tests\_probe_lyric_prefix.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"      # 纯逻辑，不弹窗
os.environ["AV_HOTKEYS"] = "0"

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(tempfile.mkdtemp(prefix="mp_pfx_"), "cfg.json")
config.UI_SHELL = True
with open(config.AV_CONFIG_FILE_PATH, "w", encoding="utf-8") as _f:
    json.dump({"dark_mode": False}, _f)

from PySide6.QtWidgets import QApplication  # noqa: E402

import core.lyrics as L                 # noqa: E402
import ui.ui_desktop_lyric as dl        # noqa: E402
import ui.ui_info_panel as ip           # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def near(a, b, tol=1e-6):
    return abs(float(a) - float(b)) <= tol


app = QApplication([])

# ==================================================== [A] role_prefix_len 纯函数
print("\n[A] 角色前缀识别（含变体与反例）", flush=True)
_CASES = [
    ("男：今天你要嫁给我", 2, "全角冒号·男"),
    ("女: Tonight", 3, "半角冒号 + 空格·女"),
    ("合：一起唱", 2, "全角冒号·合"),
    ("合唱：起来", 3, "合唱"),
    ("男声：低沉", 3, "男声"),
    ("女声: 高亢", 4, "女声 + 半角冒号 + 空格"),
    ("（男）你来", 3, "全角括号（男）"),
    ("(女)Hello", 3, "半角括号(女)"),
    ("【合】啦啦", 3, "方头括号【合】"),
    ("[男] hey", 4, "方括号[男] + 空格"),
    ("  男：前导空白", 4, "行首空白也计入"),
    ("男：女：都唱", 2, "只吃最前面那一个"),
    ("男", 0, "反例：单独一个「男」"),
    ("合上眼睛", 0, "反例：合上眼睛"),
    ("男儿当自强", 0, "反例：男儿当自强"),
    ("女人花", 0, "反例：女人花"),
    ("合计 100", 0, "反例：合计 100"),
    ("", 0, "反例：空串"),
]
for _i, (_txt, _exp, _lbl) in enumerate(_CASES, 1):
    _got = L.role_prefix_len(_txt)
    ck(_got == _exp, f"A{_i}. {_lbl} → {_got}（期望 {_exp}）")

# ==================================================== [B] chars_frac（真逐字）
print("\n[B] chars_frac：前缀段不占时间（真逐字）", flush=True)
_segs = [(0, 100, "男"), (100, 100, "："), (200, 800, "今天")]     # 整句「男：今天」4 字
ck(near(L.chars_frac(_segs, 0, 2), 0.5),
   f"B1. pos=0 且跳过前缀(2字/4字) → 0.50（实际 {L.chars_frac(_segs, 0, 2):.4f}）"
   f" —— 前缀开场即算已唱")
ck(near(L.chars_frac(_segs, 50, 2), 0.5),
   f"B2. 前缀那 200ms 里进度**不自增**（pos=50 → {L.chars_frac(_segs, 50, 2):.4f}）")
ck(near(L.chars_frac(_segs, 600, 2), 0.75),
   f"B3. 「今天」唱一半（pos=600）→ 0.75（2 前缀 + 2×0.5 = 3 / 4）"
   f"（实际 {L.chars_frac(_segs, 600, 2):.4f}）")
ck(near(L.chars_frac(_segs, 1000, 2), 1.0),
   f"B4. 歌词唱完 → 1.0（实际 {L.chars_frac(_segs, 1000, 2):.4f}）")
ck(near(L.chars_frac(_segs, 50, 0), 0.125),
   f"B5. **skip=0 时退回旧口径**（pos=50 → 0.125，即「男」唱一半）"
   f"（实际 {L.chars_frac(_segs, 50, 0):.4f}）")
_bun = [(0, 1000, "男：今天")]                                    # 前缀与歌词挤在同一段
ck(near(L.chars_frac(_bun, 0, 2), 0.5) and near(L.chars_frac(_bun, 500, 2), 0.75),
   f"B6. 前缀和歌词**同一段**也要跳过：0 → 0.50、500 → 0.75"
   f"（实际 {L.chars_frac(_bun, 0, 2):.4f} / {L.chars_frac(_bun, 500, 2):.4f}）")
ck(L.chars_frac([], 0, 2) is None, "B7. 没有逐字段仍返回 None（不误报）")

# ==================================================== [C] karaoke_frac（估算）
print("\n[C] karaoke_frac：无逐字时的估算路", flush=True)
_Lp = [(0, "男：今天"), (4000, "下一句歌词")]       # 4 字，前缀 2 → 占比 0.5
_Ln = [(0, "今天"), (4000, "下一句歌词")]           # 无前缀，作对照
ck(near(L.karaoke_frac(_Lp, {}, 0, 0), 0.5),
   f"C1. 有前缀：pos=0 → 0.50（实际 {L.karaoke_frac(_Lp, {}, 0, 0):.4f}）"
   f" —— 一开口前缀就是已唱")
ck(near(L.karaoke_frac(_Lp, {}, 0, 2000), 0.75),
   f"C2. 中途 pos=2000 → 0.75（实际 {L.karaoke_frac(_Lp, {}, 0, 2000):.4f}）")
ck(near(L.karaoke_frac(_Lp, {}, 0, 4000), 1.0),
   f"C3. 本句末尾 pos=4000 → 1.0（实际 {L.karaoke_frac(_Lp, {}, 0, 4000):.4f}）")
ck(near(L.karaoke_frac(_Ln, {}, 0, 0), 0.0)
   and near(L.karaoke_frac(_Ln, {}, 0, 2000),
            (2000 - _Ln[0][0]) / L.est_span(_Ln, 0, L.per_char_ms(_Ln))),
   f"C4. **无前缀行分毫不动**：0 → {L.karaoke_frac(_Ln, {}, 0, 0):.4f}；"
   f"2000 → {L.karaoke_frac(_Ln, {}, 0, 2000):.4f}（== 旧公式 (pos−t0)/span）")
ck(L.karaoke_frac(_Lp, {}, 9, 0) is None and L.karaoke_frac(_Lp, {}, -1, 0) is None,
   "C5. 行号越界仍返回 None")
_lead = 2.0 / 4.0
_span = L.est_span(_Lp, 0, L.per_char_ms(_Lp))
ck(near(L.karaoke_frac(_Lp, {}, 0, 2000), _lead + (2000 / _span) * (1 - _lead)),
   f"C6. 前缀行的换算式成立：frac = 前缀占比 + 时间进度×(1−前缀占比)"
   f"（实际 {L.karaoke_frac(_Lp, {}, 0, 2000):.4f}）")

# ==================================================== [D] 真链路（两个窗口一致）
print("\n[D] 真链路：主窗 LyricLabel 与桌面 _LyricCanvas 同一个 frac", flush=True)
_TXT = "男：今天你要嫁给我"          # 9 字，前缀 2 → 2/9
_LD = [(0, _TXT), (4000, "下一句歌词七个字")]
_lbl = ip.LyricLabel()
_lbl.set_lines(_LD)
_lbl.set_position(0)
_d1 = _lbl.karaoke_fraction()
ck(near(_d1, 2.0 / 9.0, 0.01),
   f"D1. 主窗歌词 pos=0 → {_d1:.4f}（期望 2/9 ≈ 0.2222）—— 前缀不算时间")
_lbl.set_position(3999)
_d2 = _lbl.karaoke_fraction()
ck(_d2 >= 0.999,
   f"D2. 唱到本句末尾（pos=3999）→ {_d2:.4f}（≈1.0，收满）")
_lbl2 = ip.LyricLabel()
_lbl2.set_lines([(0, "今天你要嫁给我"), (4000, "下一句歌词七个字")])
_lbl2.set_position(0)
ck(near(_lbl2.karaoke_fraction(), 0.0),
   f"D3. 无前缀行 pos=0 → {_lbl2.karaoke_fraction():.4f}（不受影响）")
_can = dl._LyricCanvas()
_can.set_lines(_LD)
_can.set_position(0)
_d4 = _can._karaoke_frac()
ck(near(_d4, _d1, 1e-6),
   f"D4. **桌面歌词与主窗同一个值**：canvas {_d4:.4f} == label {_d1:.4f}")
_lbl3 = ip.LyricLabel()
_lbl3.set_lines(_LD, chars=[(0, _TXT, [(0, 100, "男"), (100, 100, "："),
                                        (200, 1800, "今天你要嫁给我")])])
_lbl3.set_position(1100)             # 「今天…」唱一半：2 + 7×0.5 = 5.5 → /9
_d5 = _lbl3.karaoke_fraction()
ck(near(_d5, 5.5 / 9.0, 0.01),
   f"D5. 真逐字数据（[wx:]）也走通：pos=1100 → {_d5:.4f}（期望 5.5/9 ≈ 0.6111）")
_lbl4 = ip.LyricLabel()
_lbl4.set_lines([(0, "合："), (2000, "x")])       # 整行就是个标记
_lbl4.set_position(0)
ck(near(_lbl4.karaoke_fraction(), 1.0, 0.01),
   f"D6. 整行只有标记「合：」→ {_lbl4.karaoke_fraction():.4f}（直接算已唱，不干等）")

# ==================================================== [E] 反例保护
print("\n[E] 反例：不是标记的歌词，进度仍从 0 起", flush=True)
ck(near(L.karaoke_frac([(0, "合上眼睛看世界"), (4000, "x")], {}, 0, 0), 0.0),
   "E1. 「合上眼睛…」pos=0 → 0.0（没被当成角色标记）")
ck(near(L.karaoke_frac([(0, "男儿当自强"), (4000, "x")], {}, 0, 0), 0.0),
   "E2. 「男儿当自强」pos=0 → 0.0（没被当成角色标记）")

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
