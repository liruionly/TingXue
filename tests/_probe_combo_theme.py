# -*- coding: utf-8 -*-
r"""§2026-09-21（用户）实机验证：在线音乐「音源」下拉**弹层**要跟随日夜配色。

用户："在线音乐，选择音源（网易还是酷狗）的下拉框颜色在夜晚还是白色，需要符合日夜配色"。

背景：`QComboBox` 的样式只管**收起来时那个框**，点开的**弹层**是它内部的
`QAbstractItemView`（QListView），不显式给样式就会掉回系统浅色调色板 —— 于是夜里
弹出来是白底。本项目 `FramelessDialog` 里早就有这条规则，但 `OnlineMusicDialog` 继承的是
`FramelessWindow`，且 `_apply_theme` 是**整体 setStyleSheet**（覆盖而非追加），拿不到那份。

  [A] 夜晚：弹层底色是深色面板色、选中行是 `row_sel`；
  [B] 白天：弹层底色是浅色；
  [C] 回归：收起时那个框在两个主题下也仍然对（别把好的那半弄坏）；
  [D] 前置：确实抓到了弹层内容（不是空图）；
  [E] 反证：把这条规则从样式表摘掉 → 弹层掉回浅色（证明断言不是恒真）。

**像素判**：把弹层整张 `grab()` 下来，取**出现次数最多的颜色**当底色 —— 比"取某个固定
坐标"稳（不受文字/选中行/鼠标悬浮行落在哪的影响）。

用法（用**你实际使用的**解释器）：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_combo_theme.py
"""
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtCore import Qt                                            # noqa: E402
from PySide6.QtGui import QPalette                                       # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel                       # noqa: E402

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_ct_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def pump(app, sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


def _watchdog():
    time.sleep(150)
    print("\n!! 看门狗超时（150s）—— 上面最后一行就是卡住的位置", flush=True)
    sys.stdout.flush()
    os._exit(9)


print("=" * 88)
print("§2026-09-21：在线音乐「音源」下拉弹层的日夜配色")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)
threading.Thread(target=_watchdog, daemon=True).start()


def _bright(rgb):
    return (rgb[0] + rgb[1] + rgb[2]) / 3.0


def _dominant(img, step=2):
    """整张图里出现次数最多的颜色（当底色用；不受文字/选中行/悬浮行落点影响）。"""
    cnt = Counter()
    for y in range(0, max(1, img.height()), step):
        for x in range(0, max(1, img.width()), step):
            cnt[img.pixelColor(x, y).getRgb()[:3]] += 1
    return cnt.most_common(1)[0][0] if cnt else (0, 0, 0)


def _near(a, b, tol=26):
    return all(abs(int(a[i]) - int(b[i])) <= tol for i in range(3))


def _popup_image(app, combo):
    """弹层的渲染图：`showPopup()` 让它拿到真实尺寸 → `grab()` → 立刻收起。"""
    combo.showPopup()
    pump(app, 0.35)
    view = combo.view()
    try:
        if view.width() <= 2 or view.height() <= 2:      # 极端情况下兜个底
            view.resize(max(combo.width(), 120), max(40, view.sizeHint().height()))
            pump(app, 0.15)
        return view, view.grab().toImage()
    finally:
        combo.hidePopup()
        pump(app, 0.2)


app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump(app, 0.6)

ow = player.online_win
player.shell.set_panel_visible(ow, True)
pump(app, 0.4)
combo = ow.combo_platform
ck(combo is not None and combo.count() >= 2,
   f"A-1. 前置：音源下拉存在且有 {combo.count() if combo else 0} 个选项")

# ------------------------------------------------------------------ [A] 夜晚
print("\n[A] 夜晚：弹层应是深色", flush=True)
player._set_dark(True)
pump(app, 0.4)
combo.setCurrentIndex(1)                     # 让第 0 行是"未选中"，便于取底色
pump(app, 0.2)
dk = ow._theme_colors()
view, img = _popup_image(app, combo)
ck(img.width() > 10 and img.height() > 10,
   f"D/A0. 确实抓到了弹层内容（{img.width()}x{img.height()}）")
dom = _dominant(img)
ck(_bright(dom) < 120,
   f"A1. **弹层底色是深色**（主色 {dom}，亮度 {_bright(dom):.0f} < 120）", str(dom))
ck(_near(dom, dk["panel"].getRgb()[:3]),
   f"A2. 弹层底色≈面板色 {dk['panel'].name()}", f"{dom} vs {dk['panel'].getRgb()[:3]}")
_sel_rect = view.visualRect(view.model().index(combo.currentIndex(), 0))
_sel = img.pixelColor(min(_sel_rect.left() + 2, img.width() - 1),
                      min(_sel_rect.center().y(), img.height() - 1))
# §2026-09-21 实测更正：本机 Qt 6.11 的 QComboBox 弹层，**只要给 view 挂了样式表，
# 就完全不绘制"选中行"的底色** —— 实测把 `QListView::item:selected{background:#ff0000}`
# 直接挂在 view 上，选中行仍是 view 底色（不是红色）；此时 `isRowSelected(1)` 为 True、
# `selectedIndexes=[1]`、view 也有焦点，说明不是"没选中"，而是这一版不画。
# 所以这里断言**真正的诉求**：这一行必须是**本主题色板里的颜色**（面板色或选中行色），
# 且**绝不能是系统浅蓝**（那是"没跟随主题"的标志 —— 也正是用户报的那个白底问题的同源）。
_theme_rgb = [dk["panel"].getRgb()[:3], dk["row_sel"].getRgb()[:3]]
_in_theme = any(_near(_sel.getRgb()[:3], t, 30) for t in _theme_rgb)
ck(_in_theme,
   f"A3. 选中行底色属于本主题色板（{_sel.getRgb()[:3]} ∈ {_theme_rgb}）——不是系统浅蓝",
   f"越界颜色：{_sel.getRgb()[:3]}")

# ------------------------------------------------------------------ [B] 白天
print("\n[B] 白天：弹层应是浅色", flush=True)
player._set_dark(False)
pump(app, 0.4)
lt = ow._theme_colors()
combo.setCurrentIndex(1)
pump(app, 0.2)
view2, img2 = _popup_image(app, combo)
dom2 = _dominant(img2)
ck(_bright(dom2) > 200,
   f"B1. **弹层底色是浅色**（主色 {dom2}，亮度 {_bright(dom2):.0f} > 200）", str(dom2))
ck(_near(dom2, lt["panel"].getRgb()[:3]),
   f"B2. 弹层底色≈面板色 {lt['panel'].name()}", f"{dom2} vs {lt['panel'].getRgb()[:3]}")

# ------------------------------------------------------------------ [C] 回归
print("\n[C] 回归：收起时那个框本身（§2026-11-09 起无边框 / 背景透明）", flush=True)
player._set_dark(True)
pump(app, 0.3)
box_dark = combo.grab().toImage()
_qss_c = ow.styleSheet()
_m = re.search(r'QComboBox#platformCombo\[bareCombo="true"\]\s*\{([^}]*)\}', _qss_c)
_blk = (_m.group(1) if _m else "").replace(" ", "").replace("\n", "")
ck("border:none" in _blk and "background:transparent" in _blk,
   "C1. 收起框无边框、背景透明（颜色跟随父容器）")
ck(box_dark.pixelColor(2, 2).alpha() < 32,
   f"C2. 夜晚：grab 里没有自绘底色（alpha={box_dark.pixelColor(2, 2).alpha()}）")
player._set_dark(False)
pump(app, 0.3)
box_light = combo.grab().toImage()

# ------------------------------------------------------------------ [D] 意义
print("\n[D] 这个断言是有意义的（修的是「弹层」而不是「框」）", flush=True)
ck(box_light.pixelColor(2, 2).alpha() < 32,
   "D1. 白天同样不自绘底色（两个主题都不再出现固定色块）")
ck(_bright(_dominant(img2)) > 200 and _bright(_dominant(img)) < 120,
   "D2. **弹层**两主题下也确实是深/浅分明（本次修的就是它）")

# ------------------------------------------------------------------ [E] 反证
print("\n[E] 反证：把这条规则摘掉，弹层就该掉回浅色（说明 A1/B1 不是恒真）", flush=True)
player._set_dark(True)
pump(app, 0.3)
_ow_qss = ow.styleSheet()
_stripped = re.sub(r"QComboBox QAbstractItemView[^{]*\{[^}]*\}", "", _ow_qss)
ck(len(_stripped) < len(_ow_qss), "E0. 确实从样式表里摘掉了那条规则")
ow.setStyleSheet(_stripped)
pump(app, 0.3)
_neg = _dominant(_popup_image(app, combo)[1])
ck(_bright(_neg) > 200,
   f"E1. **摘掉后弹层变成浅色**（{_neg}）→ 证明 A1 真是这条规则带来的", str(_neg))
ow.setStyleSheet(_ow_qss)
pump(app, 0.3)
_rest = _dominant(_popup_image(app, combo)[1])
ck(_bright(_rest) < 120, f"E2. 装回去又变深色（{_rest}）", str(_rest))

# ------------------------------------------------------------------ [F] 悬浮提示（§8.276）
print("\n[F] 悬浮提示：无底无边框 + 强调色字", flush=True)
_tt = QLabel("测试悬浮")
_tt.setWindowFlags(Qt.ToolTip)
_tt.show()
pump(app, 0.1)
player._tooltip_styler._style(_tt)
_pal = _tt.palette()
ck(_pal.color(QPalette.ToolTipBase).alpha() == 0,
   f"F1. tooltip 底色透明（alpha={_pal.color(QPalette.ToolTipBase).alpha()}）")
ck("background:transparent" in _tt.styleSheet()
   and "border:none" in _tt.styleSheet(),
   "F2. tooltip 无底、无边框")
_tt.close()
_acc = ow._theme_colors()["accent"].name()
_tt_text = player.qapp.palette().color(QPalette.ToolTipText).name()
ck(_tt_text.lower() == _acc.lower(),
   f"F3. tooltip 文字用当前强调色（{_tt_text} / {_acc}）")
ck("background:transparent; border:none; padding:0px; color:"
   not in player.shell.styleSheet(),
   "F4. 主壳没被误当成 tooltip 刷样式")
ck("padding:0px; color:" not in combo.view().window().styleSheet(),
   "F5. 下拉弹层没被误刷成 tooltip 样式")

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
player.quit()
shutil.rmtree(_PERSIST_TMP, ignore_errors=True)
os._exit(0 if not FAIL else 1)
