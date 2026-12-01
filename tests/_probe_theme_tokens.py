# -*- coding: utf-8 -*-
"""主题令牌 / 旧布局开关清理（2.0 M0）探针。

守三件事：
  ① `core/theme.theme_colors()` 与 1.x `ui_online_music._theme_colors()` **逐键逐值一致**
     （M0 的目标就是"外观零变化"，任何偏差都会在这里被抓住）；
  ② 主题预设 / 自定义强调色的行为（5 套、非法色回退默认蓝）；
  ③ 旧布局开关（`UI_LAYOUT` / `UI_SHELL`）已随 1.x 壳清理删除。

运行：
    & "$env:LOCALAPPDATA\\Programs\\Python\\Python313\\python.exe" tests\\_probe_theme_tokens.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage, QPainter                  # noqa: E402

import config                                                       # noqa: E402
import theme                                                        # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


print("=" * 84)
print("2.0 M0：主题令牌 / 旧布局开关已移除")
print("=" * 84)

# ---------------------------------------------------------------- A 颜色等价
print("\n[A] theme_colors 与 1.x 逐值一致", flush=True)

_OLD_DARK = {
    "bg": "#202022", "panel": "#2a2a2e", "fg": "#e8e8e8", "sub": "#9a9aa2",
    "accent": "#4fc3f7", "row_sel": "#3a4a5e",
    "scroll": "#555555", "scroll_hover": "#777777",
}
_OLD_LIGHT = {
    "bg": "#fcfcfe", "panel": "#ffffff", "fg": "#222222", "sub": "#888890",
    "accent": "#1565c0", "row_sel": "#dceffa",
    "scroll": "#c0c0c0", "scroll_hover": "#a0a0a0",
}
_OLD_STR = {
    True: {"tab_hover": "rgba(255,255,255,0.10)", "tab_border": "#3c3c3c",
           "tab_fg": "#e0e0e0"},
    False: {"tab_hover": "rgba(0,0,0,0.06)", "tab_border": "#dcdcdc",
            "tab_fg": "#333333"},
}

for dark, old in ((True, _OLD_DARK), (False, _OLD_LIGHT)):
    c = theme.theme_colors(dark)
    bad = [f"{k}:{c.get(k).name() if isinstance(c.get(k), QColor) else c.get(k)}!={v}"
           for k, v in old.items() if not isinstance(c.get(k), QColor) or c[k].name() != v]
    ck(not bad, f"A1. {'暗' if dark else '亮'}色 8 个基础令牌逐值一致 {bad}")

for dark, old in _OLD_STR.items():
    c = theme.theme_colors(dark)
    bad = [f"{k}:{c.get(k)!r}!={v!r}" for k, v in old.items() if c.get(k) != v]
    ck(not bad, f"A2. {'暗' if dark else '亮'}色 3 个页签令牌逐值一致 {bad}")

_KEYS_1X = {"bg", "panel", "fg", "sub", "accent", "row_sel", "scroll",
            "scroll_hover", "tab_hover", "tab_border", "tab_fg"}
ck(_KEYS_1X <= set(theme.theme_colors(True)),
   f"A3. 1.x 用到的 11 个键一个不少（{len(_KEYS_1X)} 个）")

_NEW = ("surface", "surface2", "border", "selection", "danger", "success")
_c = theme.theme_colors(True)
ck(all(k in _c and isinstance(_c[k], QColor) for k in _NEW),
   f"A4. 2.0 新令牌就位（{', '.join(_NEW)}）")

# ---------------------------------------------------------------- B 预设
print("\n[B] 主题预设与自定义强调色", flush=True)
ck(len(theme.PRESETS) == 5, f"B1. 内置 5 套预设（{list(theme.PRESETS)}）")
ck(theme.accent_of("blue", True) == "#4FC3F7"
   and theme.accent_of("blue", False) == "#1565C0",
   "B2. 默认蓝 = 1.x 的明暗两档（#4FC3F7 / #1565C0）")
ck(theme.accent_of("nope", True) == "#4FC3F7", "B3. 未知预设回退默认蓝")
ck(theme.theme_colors(True, "#FF0000")["accent"].name() == "#ff0000",
   "B4. 自定义强调色生效（#FF0000）")
ck(theme.theme_colors(True, "不是颜色")["accent"].name() == "#4fc3f7",
   "B5. 非法强调色回退默认蓝（不崩）")
ck(theme.theme_colors(True)["selection"].name()
   == theme.theme_colors(True)["row_sel"].name(),
   "B6. selection 与 row_sel 同值（1.x 只有 row_sel，2.0 补名）")
# §8.262：自定义强调色要把中性面一起染色（上半部分不能还停在灰色）
theme.set_runtime_theme("blue", "")
_base = theme.theme_colors(True)
theme.set_runtime_theme(accent="#FF0000")
_red = theme.theme_colors(True)
ck(_red["panel"].name() != _base["panel"].name()
   and _red["panel"].red() > _base["panel"].red(),
   f"B7. 自定义红 → 面板/背景整体染色（{_base['panel'].name()} → {_red['panel'].name()}）")
ck(_red["bg"].name() != _base["bg"].name()
   and _red["border"].name() != _base["border"].name()
   and _red["row_sel"].name() != _base["row_sel"].name(),
   "B8. 背景 / 边框 / 选中行都随强调色变化")
ck(config.button_palette(True)["btn_on"] == "#ff0000",
   f"B9. 统一按钮的生效色跟随强调色（{config.button_palette(True)['btn_on']}）")
ck(config.button_palette(True)["btn_on"].lower()
   == theme.runtime_accent(True).lower(),
   "B10. theme 单例：config 与界面模块读到同一份运行时主题")
theme.set_runtime_theme("blue", "")
ck(theme.theme_colors(True)["panel"].name() == _base["panel"].name(),
   "B11. 切回默认蓝 → 中性面精确复原")

# ---------------------------------------------------------------- C 布局开关
print("\n[C] UI_LAYOUT 已随旧壳清理移除", flush=True)
ck(not hasattr(config, "UI_LAYOUT") and not hasattr(config, "UI_SHELL"),
   "C1. 旧的 UI_LAYOUT / UI_SHELL 开关已删除")

# ---------------------------------------------------------------- D 封面取色（§8.265）
print("\n[D] 封面取色：中性面跟随，强调色不变", flush=True)
theme.set_runtime_theme("blue", "", "")
_base2 = theme.theme_colors(True)
ck(theme.runtime_theme().get("tint") == "", "D1. 默认没有封面染色")
theme.set_runtime_theme(tint="#C08040")
_tinted = theme.theme_colors(True)
ck(_tinted["panel"].name() != _base2["panel"].name()
   and _tinted["panel"].red() > _base2["panel"].red(),
   f"D2. 封面暖色 → 面板染色（{_base2['panel'].name()} → {_tinted['panel'].name()}）")
ck(_tinted["accent"].name() == _base2["accent"].name(),
   f"D3. 强调色**不变**（仍是预设蓝 {_tinted['accent'].name()}）")
ck(_tinted["bg"].name() != _base2["bg"].name()
   and _tinted["row_sel"].name() != _base2["row_sel"].name(),
   "D4. 背景 / 选中行也跟随封面色")
theme.set_runtime_theme(tint="")
ck(theme.theme_colors(True)["panel"].name() == _base2["panel"].name(),
   "D5. 清空 tint → 精确复原（关闭封面取色）")
ck("chevron_down_white" in config.combo_arrow_qss(True)
   and "border: none" in config.combo_arrow_qss(True)
   and "background: transparent" in config.combo_arrow_qss(True),
   "D6. 下拉箭头 = 无边框无背景的 chevron_down")
# §8.293（用户）：下拉展开时箭头朝上（QComboBox 的 `:on` 伪状态）
ck("chevron_up_white" in config.combo_arrow_qss(True)
   and "chevron_up_black" in config.combo_arrow_qss(False)
   and "down-arrow:on" in config.combo_arrow_qss(True),
   "D6b. 下拉展开时箭头换成 chevron_up（`:on` 伪状态）")
ck(1050 <= int(config.UI_MAIN_W) <= 1200 and 720 <= int(config.UI_MAIN_H) <= 840,
   f"D7. 默认窗口 = 1100×770 量级（{config.UI_MAIN_W}×{config.UI_MAIN_H}）")


def _cover_img(base, block=None, ratio=0.0):
    """造一张测试封面：`base` 打底，中央放一块 `block`（边长 = ratio × 64）。"""
    im = QImage(64, 64, QImage.Format_RGB32)
    im.fill(QColor(base))
    if block and ratio > 0:
        side = max(1, int(64 * ratio))
        p = QPainter(im)
        p.fillRect((64 - side) // 2, (64 - side) // 2, side, side, QColor(block))
        p.end()
    return im


print("\n[D2] 主色提取（§8.266：不再是全图平均）", flush=True)
_c = theme.cover_color(_cover_img("#FFFFFF", "#D32F2F", 0.375), True)
ck(_c.red() > _c.green() + 40 and _c.red() > _c.blue() + 40,
   f"D8. 白底 + 中央红块 → 取到红（{_c.name()}），不被白底冲淡")
_c = theme.cover_color(_cover_img("#3366CC"), True)
ck(_c.blue() > _c.red() and _c.getHsvF()[1] >= 0.45,
   f"D9. 纯蓝封面 → 蓝，且归一化后饱和度 ≥0.45（{_c.name()} / S={_c.getHsvF()[1]:.2f}）")
ck(theme.cover_color(_cover_img("#000000"), True).name()
   == theme.runtime_accent(True).lower(),
   "D10. 纯黑封面 → 回退强调色（不染成黑板）")
ck(theme.cover_color(_cover_img("#000000", "#FFFFFF", 0.6), True).name()
   == theme.runtime_accent(True).lower(),
   "D11. 黑底白块（近黑/近白都被过滤）→ 回退强调色")

print("\n[D3] 染色权重：封面取色一档 > 强调色一档，但仍在保守区间", flush=True)


def _dist(a, b):
    return (abs(a.red() - b.red()) + abs(a.green() - b.green())
            + abs(a.blue() - b.blue()))


theme.set_runtime_theme("blue", "", "")
_bp = theme.theme_colors(True)["panel"]
theme.set_runtime_theme(accent="#C08040", tint="")
_ap = theme.theme_colors(True)["panel"]
theme.set_runtime_theme(accent="", tint="#C08040")
_cp = theme.theme_colors(True)["panel"]
ck(_dist(_cp, _bp) > _dist(_ap, _bp) > 0,
   f"D12. 封面色染得更明显（封面 {_dist(_cp, _bp)} > 强调色 {_dist(_ap, _bp)}）")
_maxoff = max(abs(_cp.red() - _bp.red()), abs(_cp.green() - _bp.green()),
              abs(_cp.blue() - _bp.blue()))
ck(_maxoff <= 80, f"D13. 仍在保守区间（单通道最大偏移 {_maxoff} ≤ 80）")
theme.set_runtime_theme("blue", "", "")

print("\n" + "=" * 84)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
for m in FAIL:
    print("  FAIL  " + m)
print("=" * 84)
sys.exit(1 if FAIL else 0)
