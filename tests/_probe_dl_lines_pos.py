# -*- coding: utf-8 -*-
r"""§8.187 桌面歌词：「行数」（1/2/3）与「歌词位置」（居中 / 居上·居右）。

用户两条：
  1. "增加下拉可选项，自动尺寸可设定显示歌词行数：3行（现在的自动尺寸行数），
      2行（显示当前播放和即将播放的下句），1行（当前播放行）。设置位置放在设置-桌面歌词-
      行距项的后面："行数：""
     → 定案「**任何时候都生效**」：自动尺寸**开** → 窗口按「N 行 × 16 汉字」整体重算；
       自动尺寸**关** → 只把"行数"那条轴调成 N 行，另一条轴保留用户手拖的值。
  2. "增加"歌词位置"下拉设置，增加歌词在窗口中的显示位置：居上/居右、居中（普通模式和竖排）
      放在"行数"的后面。"
     → 复用画布本来就有的 `align`（§8.147 起被写死 center）：center = 居中；
       top = 横排贴**顶** / 竖排贴**右**（竖排从右往左排，见 §8.142）。

判据分四组：[A] 配置口径、[B] 画布 align（歌词位置）、[C] 行数（两条轴）、[D] 设置页接线。

用法：python tests\_probe_dl_lines_pos.py
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"      # 纯逻辑，不弹窗到你屏幕上
os.environ["AV_HOTKEYS"] = "0"

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(tempfile.mkdtemp(prefix="mp_dllp_"), "cfg.json")
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication  # noqa: E402

import ui.ui_desktop_lyric as dl        # noqa: E402
import ui.ui_settings_dialog as sd      # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def near(a, b, tol=1e-6):
    return abs(float(a) - float(b)) <= tol


def cfg_set(**kv):
    cfg = config.av_load_config()
    cfg.update(kv)
    config.av_save_config(cfg)


app = QApplication([])
_AG = QApplication.primaryScreen().availableGeometry()


def pump(seconds, dt=0.005):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        app.processEvents()
        time.sleep(dt)


# ==================================================== [A] 配置口径
print("\n[A] config：`lines` / `lyric_align` 的默认、夹取与坏值", flush=True)
cfg_set(dl_lines=3, dl_lyric_align="center")
_st = config.desktop_lyric_style()
ck(_st.get("lines") == 3 and _st.get("lyric_align") == "center",
   f"A1. 默认：lines=3 / lyric_align=center（实际 {_st.get('lines')}/{_st.get('lyric_align')}）")
cfg_set(dl_lines=99, dl_lyric_align=" XYZ ")
_st = config.desktop_lyric_style()
ck(_st.get("lines") == config.DL_LINES_MAX
   and _st.get("lyric_align") == config.DL_LYRIC_ALIGN_DEFAULT,
   f"A2. 坏值：lines 99→{_st.get('lines')}（夹到上限 {config.DL_LINES_MAX}）、"
   f"lyric_align ' XYZ '→{_st.get('lyric_align')}（回默认）")
cfg_set(dl_lines=2, dl_lyric_align="top")
_st = config.desktop_lyric_style()
ck(_st.get("lines") == 2 and _st.get("lyric_align") == "top",
   f"A3. 正常值读回：lines=2 / lyric_align=top（实际 {_st.get('lines')}/{_st.get('lyric_align')}）")
cfg_set(dl_lines=-5)
ck(config.desktop_lyric_style().get("lines") == config.DL_LINES_MIN,
   f"A4. 下限夹取：lines -5 → {config.desktop_lyric_style().get('lines')}（= {config.DL_LINES_MIN}）")
cfg_set(dl_lines=9)
ck(config.desktop_lyric_style().get("lines") == config.DL_LINES_MAX,
   f"A5. 上限夹取：lines 9 → {config.desktop_lyric_style().get('lines')}（= {config.DL_LINES_MAX}）")
cfg_set(dl_lines=3, dl_lyric_align="center")

# ==================================================== [B] 画布 align（歌词位置）
print("\n[B] 画布：歌词位置 → `canvas.align`（center / top）", flush=True)
w = dl.DesktopLyricWindow(style=config.desktop_lyric_style())
w.set_size(620, 300)
w.set_lyric([(0, "AAAA"), (2000, "BBBB"), (4000, "CCCC"), (6000, "DDDD")])
ck(w.canvas.align == "center",
   f"B1. 默认歌词位置 = 居中（canvas.align={w.canvas.align}）")
w.apply_style({"lyric_align": "top"})
ck(w.canvas.align == "top",
   f"B2. lyric_align=top → canvas.align={w.canvas.align}（横排贴顶 / 竖排贴右）")
w.apply_style({"font_size": 36, "line_gap": 15})       # 不带 lyric_align 的局部 dict
ck(w.canvas.align == "top",
   f"B3. **局部 apply_style 不带该键时沿用上一次**（仍 {w.canvas.align}，没被顺手复位）")
w.apply_style({"vertical": True, "lyric_align": "top"})
w.set_position(2200)
w.canvas._start_scroll(animate=False)
_idx = w.canvas.line_index()
ck(abs(w.canvas._target_scroll() - w.canvas._line_top(max(0, _idx))) < 0.6,
   f"B4. 竖排 align=top：翻滚目标 = 当前列块起点（＝贴右；"
   f"{w.canvas._target_scroll():.1f} vs {w.canvas._line_top(max(0, _idx)):.1f}）")
w.apply_style({"vertical": False, "lyric_align": "center"})
w.set_position(2200)
pump(0.5)
_sc_center = w.canvas.scroll_offset()
_calls = []
_orig_ss = w.canvas._start_scroll
w.canvas._start_scroll = lambda *a, **k: (_calls.append(1), _orig_ss(*a, **k))[1]
w.apply_style({"lyric_align": "top"})
w.canvas._start_scroll = _orig_ss
pump(0.5)
_sc_top = w.canvas.scroll_offset()
ck(bool(_calls), "B5. 位置一改就**立刻重定位**（画布 `_start_scroll` 被调用）")
ck(abs(_sc_top - _sc_center) > 1.0,
   f"B6. 而且真的挪了：居中 {_sc_center:.1f} → 居上 {_sc_top:.1f} 像素")
w.apply_style({"lyric_align": "center"})

# ==================================================== [C] 行数（两条轴）
print("\n[C] 行数：自动尺寸关 → 只动一条轴；开 → 整体重算", flush=True)
w.apply_style({"auto_size": False, "vertical": False})
w.set_size(620, 300)
_h0, _wd0 = w.height(), w.width()
_want1_h = w.canvas.auto_size(lines=1)[1]
w.apply_style({"lines": 1})
ck(abs(w.height() - _want1_h) <= 2,
   f"C1. 横排·自动尺寸关：行数 3→1 → 高 {_h0} → {w.height()}（＝画布算的 1 行高 {_want1_h}）")
ck(w.width() == _wd0,
   f"C2. 且**只动高**：宽分毫不动（{_wd0} → {w.width()}）")
w.apply_style({"lines": 3})
_h3 = w.height()
ck(_h3 > w.canvas.auto_size(lines=1)[1],
   f"C3. 回到 3 行：高 {_h3} > 1 行高（{w.canvas.auto_size(lines=1)[1]}）")
# 竖排：行数 = 列数 → 动的是宽
w.apply_style({"vertical": True, "lines": 3})
w.set_size(300, 520)
_hv, _wv = w.height(), w.width()
_want1_w = w.canvas.auto_size(lines=1)[0]
_mn_w = w._mins()[0]
w.apply_style({"lines": 1})
ck(abs(w.width() - max(_mn_w, _want1_w)) <= 2,
   f"C4. 竖排·自动尺寸关：行数 3→1 → 宽 {_wv} → {w.width()}"
   f"（＝画布算的 1 列宽 {_want1_w}，夹最小 {_mn_w}）")
ck(w.height() == _hv,
   f"C5. 竖排**只动宽**：高分毫不动（{_hv} → {w.height()}）")
# 自动尺寸开：两根轴一起按 N 行 × 16 汉字
w.apply_style({"vertical": False, "font_size": 36, "auto_size": False, "lines": 3})
w.apply_style({"auto_size": True, "lines": 2})
_exp = w.canvas.auto_size(lines=2)
_exp = (min(int(_exp[0]), _AG.width()), min(int(_exp[1]), _AG.height()))
ck((w.width(), w.height()) == _exp,
   f"C6. 自动尺寸开 + 行数 2 → 窗口 == 画布算的「2 行 × 16 字」夹屏 "
   f"（{w.width()}×{w.height()} vs {_exp[0]}×{_exp[1]}）")
_prev_h = w.height()
w.apply_style({"font_size": 48})
_exp2 = w.canvas.auto_size(lines=2)
_exp2 = (min(int(_exp2[0]), _AG.width()), min(int(_exp2[1]), _AG.height()))
ck((w.width(), w.height()) == _exp2 and w.height() > _prev_h,
   f"C7. 自动尺寸开时改字号：仍按**2 行**重算（高 {_prev_h} → {w.height()}，字号 36→48）")

# ==================================================== [D] 设置页
print("\n[D] 设置页：两个新下拉 + 真链路 + 回填 + 重置", flush=True)
w.apply_style({"auto_size": False, "vertical": False, "font_size": 36, "lines": 3,
               "lyric_align": "center"})
w.set_size(620, 300)


def _on_dl_change(action=None):
    """模仿组合根 `main._dl_settings_changed`：套样式 + 处理"重置字体"那个动作。"""
    try:
        w.apply_style(config.desktop_lyric_style())
        if action == "reset_size":
            w.reset_size()
    except Exception:  # noqa: BLE001
        pass


dlg = sd.SettingsDialog(parent=None, dark_mode=False, on_desktop_lyric_change=_on_dl_change)
pump(4)
ck(hasattr(dlg, "cb_dl_lines") and hasattr(dlg, "cb_dl_lyric_align"),
   "D1. 设置页有 `cb_dl_lines`（行数）+ `cb_dl_lyric_align`（歌词位置）两个下拉")
ck([dlg.cb_dl_lines.itemData(i) for i in range(dlg.cb_dl_lines.count())] == [3, 2, 1]
   and dlg.cb_dl_lines.currentData() == config.desktop_lyric_style()["lines"],
   f"D2. 行数三项 = 3/2/1 行、按配置回填"
   f"（{[dlg.cb_dl_lines.itemText(i) for i in range(dlg.cb_dl_lines.count())]}，"
   f"当前 {dlg.cb_dl_lines.currentData()}）")
ck([dlg.cb_dl_lyric_align.itemData(i) for i in range(dlg.cb_dl_lyric_align.count())]
   == ["center", "top"]
   and [dlg.cb_dl_lyric_align.itemText(i) for i in range(dlg.cb_dl_lyric_align.count())]
   == ["居中", "居上"],
   f"D3. 横排下歌词位置 = 居中/居上、data = center/top"
   f"（{[dlg.cb_dl_lyric_align.itemText(i) for i in range(dlg.cb_dl_lyric_align.count())]}）")
dlg.cb_dl_vertical.setChecked(True)
pump(4)
ck([dlg.cb_dl_lyric_align.itemText(i) for i in range(dlg.cb_dl_lyric_align.count())]
   == ["居中", "居右"],
   f"D4. 勾上竖排 → 文案自动变「居右」"
   f"（{[dlg.cb_dl_lyric_align.itemText(i) for i in range(dlg.cb_dl_lyric_align.count())]}）")
dlg.cb_dl_vertical.setChecked(False)
pump(4)
# --- 真链路：改行数 → 落盘 + 窗口高变 ---
_h_before = w.height()
dlg.cb_dl_lines.setCurrentIndex(dlg.cb_dl_lines.findData(1))
pump(6)
_cfg = config.av_load_config()
ck(_cfg.get("dl_lines") == 1 and abs(w.height() - _want1_h) <= 2,
   f"D5. 改「行数」→ 落盘 dl_lines=1 且窗口高立刻变（{_h_before} → {w.height()}）")
# --- 真链路：改歌词位置 → 落盘 + canvas.align 变 ---
dlg.cb_dl_lyric_align.setCurrentIndex(dlg.cb_dl_lyric_align.findData("top"))
pump(4)
ck(config.av_load_config().get("dl_lyric_align") == "top" and w.canvas.align == "top",
   f"D6. 改「歌词位置」→ 落盘 dl_lyric_align=top 且 canvas.align={w.canvas.align}")
# --- 回填 ---
cfg_set(dl_lines=2, dl_lyric_align="top")
dlg2 = sd.SettingsDialog(parent=None, dark_mode=False, on_desktop_lyric_change=_on_dl_change)
pump(4)
ck(dlg2.cb_dl_lines.currentData() == 2 and dlg2.cb_dl_lyric_align.currentData() == "top",
   f"D7. 按配置回填：行数 {dlg2.cb_dl_lines.currentData()} / "
   f"歌词位置 {dlg2.cb_dl_lyric_align.currentData()}")
# --- 重置字体 ---
dlg2._dl_reset_font()
pump(6)
_cfg2 = config.av_load_config()
ck(_cfg2.get("dl_lines") == config.DL_LINES_DEFAULT
   and _cfg2.get("dl_lyric_align") == config.DL_LYRIC_ALIGN_DEFAULT
   and dlg2.cb_dl_lines.currentData() == config.DL_LINES_DEFAULT
   and dlg2.cb_dl_lyric_align.currentData() == config.DL_LYRIC_ALIGN_DEFAULT,
   f"D8. 「重置字体」把 行数/歌词位置 一起回默认"
   f"（{_cfg2.get('dl_lines')}/{_cfg2.get('dl_lyric_align')}）")

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
