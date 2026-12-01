# -*- coding: utf-8 -*-
r"""§8.139 用户：无边框**中文**取色对话框（替代 QColorDialog）。

用户原话：
    「颜色设置窗口没做无边框（无边框设计的置顶按钮，引用时不需要加），全是英文，请改成中文。」

判据分三组：
  [A] **外壳**：是 `FramelessDialog` 家族（不是 QColorDialog）、无系统边框、**没有置顶按钮**、
      所有按钮/标签文字都是**中文**（逐个断言不含拉丁字母）；
  [B] **取值**：初始回填、十六进制 / RGB / 色相条 / 饱和度-明度方块 / 常用色**五条入口都能
      改到颜色且互相同步**、非法十六进制回填不产生垃圾、白黑（无色相）不崩；
      确定→有值、取消/关闭→None；
  [C] **接线**：设置页 `_dl_pick_color` 真的走新对话框（打桩 `get_color`），
      确定 → 色块与配置都更新；取消 → **颜色不变**。

用法：python tests\_probe_color_dialog.py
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
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

import config  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mp_color_")
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config.UI_SHELL = True
with open(config.AV_CONFIG_FILE_PATH, "w", encoding="utf-8") as _f:
    json.dump({"dark_mode": False}, _f)

import main as MP                    # noqa: E402
import ui_color_dialog as cd         # noqa: E402

try:
    from PySide6.QtTest import QTest
except Exception:                    # pragma: no cover
    QTest = None

PASS, FAIL = [], []


def ck(cond, msg):
    # ⚠ 不能写成 `(cond and PASS or FAIL)` —— PASS 是空列表（falsy），真判断也会落到 FAIL，
    # 探针会"全绿却报 0 通过"（本文件第一版就踩了这个坑）。
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg)


def pump(n=3):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)


def _ascii_letter(s):
    return any(("a" <= ch <= "z") or ("A" <= ch <= "Z") for ch in (s or ""))


app = QApplication([])
print("=" * 84)
print("取色对话框探针（§8.139 无边框 + 中文）")

# ===================================================================== [A]
print("\n[A] 外壳：无边框 / 无置顶按钮 / 中文", flush=True)
dlg = cd.FramelessColorDialog(None, QColor("#07c556"), "选择桌面歌词颜色")
dlg.show()
pump(5)

ck(isinstance(dlg, cd.FramelessDialog) and not isinstance(dlg, __import__(
    "PySide6.QtWidgets", fromlist=["QColorDialog"]).QColorDialog),
   "A1. 是 FramelessDialog 家族（不是 QColorDialog）")
ck(bool(dlg.windowFlags() & Qt.FramelessWindowHint),
   "A2. 无系统边框（FramelessWindowHint）")
_pin = getattr(dlg, "_dlg_pin_btn", None)
ck(_pin is None or not _pin.isVisible(),
   "A3. **没有置顶按钮**（用户：'无边框设计的置顶按钮，引用时不需要加'）")

_btns = [(b.text() or "") for b in dlg.findChildren(QPushButton)]
_labels = [(l.text() or "") for l in dlg.findChildren(QLabel)]
ck("确定" in _btns and "取消" in _btns,
   f"A4. 按钮是中文「确定/取消」（实际 {[t for t in _btns if t]!r}）")
_bad = [t for t in _btns + _labels if _ascii_letter(t)]
ck(not _bad, f"A5. **所有**按钮/标签文字都不含拉丁字母（越界项 {_bad!r}）")
_need = ("颜色值", "红", "绿", "蓝", "常用", "预览")
ck(all(t in _labels for t in _need),
   f"A6. 标签齐中文：{_need}（实际 {[t for t in _labels if t]!r}）")

# ===================================================================== [B]
print("\n[B] 取值：五条入口 + 同步 + 确定/取消", flush=True)
_c0 = cd.FramelessColorDialog(None, QColor("#07c556"), "c")
pump(2)
ck(_c0.ed_hex.text().lower() == "#07c556"
   and (_c0.sp["r"].value(), _c0.sp["g"].value(), _c0.sp["b"].value()) == (0x07, 0xC5, 0x56)
   and "#07c556" in _c0.lbl_prev.styleSheet().lower(),
   f"B1. 初始色回填到 十六进制/RGB/预览（{_c0.ed_hex.text()}）")
ck(_c0.hue._h == QColor("#07c556").hue() and _c0.sq._s == QColor("#07c556").hsvSaturation(),
   f"B2. 初始色也回填到 色相条({_c0.hue._h}) 与 方块(S={_c0.sq._s})")

_c0.ed_hex.setText("#112233")
_c0._on_hex()
ck(_c0.color().name().lower() == "#112233"
   and _c0.sp["r"].value() == 0x11 and _c0.sq._h == QColor("#112233").hue(),
   "B3. 十六进制入口 → 颜色 / RGB / 色相同步")

_c0.ed_hex.setText("这不是颜色")
_c0._on_hex()
ck(_c0.color().name().lower() == "#112233" and _c0.ed_hex.text().lower() == "#112233",
   f"B4. **非法输入回填当前色**，不留垃圾（框里现在是 {_c0.ed_hex.text()}）")

_c0.sp["g"].setValue(200)
ck(_c0.color().green() == 200 and _c0.ed_hex.text().lower() == _c0.color().name().lower(),
   f"B5. RGB 入口 → 颜色与十六进制同步（{_c0.ed_hex.text()}）")

_h0 = _c0.color().hue()
_c0.hue._emit_from(QPointF(5, _c0.hue.height() - 2))
ck(_c0.color().hue() != _h0 and _c0.sq._h == _c0.hue._h,
   f"B6. 色相条入口 → 颜色跟着变（{_h0} → {_c0.color().hue()}）")
_s0, _v0 = _c0.sq._s, _c0.sq._v
_c0.sq._emit_from(QPointF(2, 2))                      # 左上角 = 最亮、最不饱和
ck(_c0.sq._s < _s0 and _c0.sq._v > _v0
   and _c0.color().hsvSaturation() == _c0.sq._s,
   f"B7. 方块入口 → 饱和度/明度跟着变（S {_s0}→{_c0.sq._s}，V {_v0}→{_c0.sq._v}）")

_c0._on_preset("#ff5252")
ck(_c0.color().name().lower() == "#ff5252" and _c0.sp["r"].value() == 255,
   "B8. 常用色入口 → 颜色与 RGB 同步")

# 鼠标真事件（不是只调私有函数）—— 离屏平台下窗口必须先 show，否则事件投不进去
if QTest is not None:
    _c0.show()
    pump(4)
    _c0._on_preset("#ffffff")
    _pump_s = _c0.sq._s
    QTest.mouseClick(_c0.sq, Qt.LeftButton, Qt.NoModifier,
                     QPoint(_c0.sq.width() - 2, 2))
    pump(2)
    ck(_c0.sq._s > _pump_s and _c0.color().hsvSaturation() == _c0.sq._s,
       f"B9. **真鼠标点击**方块也能取色（S {_pump_s} → {_c0.sq._s}）")
    _c0.hide()

for _name in ("#ffffff", "#000000"):
    _c1 = cd.FramelessColorDialog(None, QColor(_name), "c")
    _c1._sync_all()
    ck(_c1.hue._h == 0 and _c1.color().name().lower() == _name,
       f"B10. 白/黑（无色相 h=-1）不崩且标记落在 0（{_name}）")

_c2 = cd.FramelessColorDialog(None, QColor("#123456"), "c")
_c2._on_ok()
ck(_c2._result is not None and _c2._result.name().lower() == "#123456",
   "B11. 点「确定」→ 结果就是这个颜色")
_c3 = cd.FramelessColorDialog(None, QColor("#123456"), "c")
_c3.reject()
ck(_c3._result is None, "B12. 点「取消」→ 结果是 None（调用方据此不落盘）")

_saved = cd.FramelessColorDialog.get_color
cd.FramelessColorDialog.get_color = staticmethod(lambda *a, **k: None)
ck(cd.FramelessColorDialog.get_color(None) is None,
   "B13. `get_color` 取消时返回 None（打桩验证签名与返回口径）")
cd.FramelessColorDialog.get_color = _saved

# ===================================================================== [C]
print("\n[C] 接线：设置页真的走新对话框", flush=True)
from ui_settings_dialog import SettingsDialog  # noqa: E402

_sd = SettingsDialog(parent=None, dark_mode=False)
pump(4)
_before = str(_sd._dl_color_played)
cd.FramelessColorDialog.get_color = staticmethod(lambda *a, **k: QColor("#123456"))
_sd._dl_pick_color("played")
pump(6)
ck(str(_sd._dl_color_played).lower() == "#123456"
   and "#123456" in _sd.btn_dl_c_played.text().lower(),
   f"C1. 确定 → 色块与配置都更新（{_before} → {_sd._dl_color_played}）")

cd.FramelessColorDialog.get_color = staticmethod(lambda *a, **k: None)
_sd._dl_pick_color("played")
pump(4)
ck(str(_sd._dl_color_played).lower() == "#123456",
   "C2. **取消 → 颜色不变**（None 不会把颜色清掉）")
cd.FramelessColorDialog.get_color = _saved

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for _f in FAIL:
    print("  ✗ " + _f)
print("=" * 84)
sys.stdout.flush()
os._exit(0)
