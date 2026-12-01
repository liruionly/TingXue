# -*- coding: utf-8 -*-
r"""§2026-09-21（用户）实机验证：本地列表的选项卡**双击就地改名**，且随日夜配色。

用户："本地列表-列表选项卡 增加快捷键，双击选项卡可直接修改名称文本，注意符合亮暗模式"。

  [A] 双击选项卡 → 就地冒出输入框（盖在该选项卡上、内容=原名、已全选、有焦点）；
  [B] 回车提交 → 名字真的改了（走 `request_rename_list` → 模型 → 回填选项卡）；
  [C] Esc 取消 → 名字不变、输入框拆掉；
  [D] 配色：暗=深、亮=浅（**像素判**输入框底色），且**改到一半切主题**立刻跟着变；
  [E] 边界：双击空白（index=-1）不出现输入框；空名字 / 同名不提交。

用法（用**你实际使用的**解释器）：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_tab_rename.py
"""
import os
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

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

try:
    from PySide6.QtTest import QTest
except Exception:  # noqa: BLE001  pragma: no cover
    QTest = None

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_tr_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP                         # noqa: E402
from ui import ui_playlist_window as plw  # noqa: E402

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
print("§2026-09-21：本地列表选项卡双击就地改名（随日夜配色）")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}　QtTest {'可用' if QTest else '不可用（退化为发信号）'}",
      flush=True)
threading.Thread(target=_watchdog, daemon=True).start()


def _bright(rgb):
    return (rgb[0] + rgb[1] + rgb[2]) / 3.0


def _dominant(img, step=2):
    cnt = Counter()
    for y in range(0, max(1, img.height()), step):
        for x in range(0, max(1, img.width()), step):
            cnt[img.pixelColor(x, y).getRgb()[:3]] += 1
    return cnt.most_common(1)[0][0] if cnt else (0, 0, 0)


def _dblclick(app, tabs, index):
    """在某个选项卡上真双击（QtTest 不可用时退化为发同名信号）。"""
    r = tabs.tabRect(index)
    if QTest is not None:
        QTest.mouseDClick(tabs, Qt.LeftButton, Qt.NoModifier, r.center())
    else:
        tabs.tabBarDoubleClicked.emit(index)
    pump(app, 0.3)


def _key(app, w, key):
    """给输入框发一个按键（QtTest 不可用时退化为触发对应的结束信号）。"""
    if QTest is not None:
        QTest.keyClick(w, key)
    elif key == Qt.Key_Escape:
        w.cancelled.emit()
    else:
        w.editingFinished.emit()
    pump(app, 0.3)


app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump(app, 0.6)

win = player.list_win
player.shell.set_panel_visible(win, True)
player.new_list()                       # 造出第二张选项卡，好验证"改的是哪一张"
pump(app, 0.5)
tabs = win.tabs
_t0 = time.monotonic()
while time.monotonic() - _t0 < 2 and (tabs.count() < 2
                                     or tabs.tabRect(0).isEmpty()):
    pump(app, 0.05)
ck(tabs.count() >= 2 and not tabs.tabRect(0).isEmpty(),
   f"A-1. 前置：有 {tabs.count()} 张选项卡且已排好版")
ck(win._tab_edit is None, "A-2. 前置：一开始没有就地改名的输入框")

sigs = []
win.request_rename_list.connect(lambda i, nm: sigs.append((i, nm)))

# ------------------------------------------------------------------ [A] 双击
print("\n[A] 双击选项卡 → 就地冒出输入框", flush=True)
orig0 = tabs.tabText(0)
_dblclick(app, tabs, 0)
le = win._tab_edit
ck(le is not None, "A1. **双击后出现了就地输入框**")
ck(le is not None and le.isVisible(), "A2. 它是可见的（不是悄悄建了个隐藏控件）")
ck(le is not None and le.geometry() == tabs.tabRect(0),
   "A3. **它正好盖在该选项卡上**（几何 == tabRect）",
   f"{le.geometry() if le else None} vs {tabs.tabRect(0)}")
ck(le is not None and le.text() == orig0,
   f"A4. 内容就是原名字（{le.text() if le else ''!r}）")
ck(le is not None and le.selectedText() == orig0, "A5. 文字**已全选**（直接打字即可覆盖）")
ck(le is not None and le.hasFocus(), "A6. 键盘焦点在输入框上")
ck(sigs == [], "A7. 只是开始改名，还没提交 → 没发改名信号")

# ------------------------------------------------------------------ [B] 提交
print("\n[B] 回车提交 → 名字真的改了", flush=True)
NEW = "我的歌单"
le.setText(NEW)
_key(app, le, Qt.Key_Return)
ck(sigs == [(0, NEW)], f"B1. 发了改名信号 {sigs}")
ck(tabs.tabText(0) == NEW, f"B2. **选项卡文字已变成新名字**（{tabs.tabText(0)!r}）")
ck(win._tab_edit is None, "B3. 输入框已拆掉（不会留在界面上）")
ck(player.book.names()[0] == NEW, f"B4. 模型层也改了（{player.book.names()[0]!r}）")

# ------------------------------------------------------------------ [C] Esc
print("\n[C] Esc 取消 → 名字不变", flush=True)
sigs.clear()
before = tabs.tabText(0)
_dblclick(app, tabs, 0)
le = win._tab_edit
le.setText("不该生效的名字")
_key(app, le, Qt.Key_Escape)
ck(tabs.tabText(0) == before, f"C1. **名字没变**（{tabs.tabText(0)!r}）")
ck(win._tab_edit is None, "C2. 输入框已拆掉")
ck(sigs == [], f"C3. 没有发改名信号 {sigs}")

# ------------------------------------------------------------------ [D] 配色
print("\n[D] 就地输入框的配色要跟日夜（像素判）", flush=True)
player._set_dark(True)
pump(app, 0.3)
_dblclick(app, tabs, 0)
le = win._tab_edit
dom_d = _dominant(le.grab().toImage())
ck(_bright(dom_d) < 120,
   f"D1. **夜晚：输入框底色是深色**（主色 {dom_d}，亮度 {_bright(dom_d):.0f}）", str(dom_d))

# 改到一半切主题 → 必须立刻跟着变（`_apply_theme` 里那段）
player._set_dark(False)
pump(app, 0.4)
le2 = win._tab_edit
dom_l = _dominant(le2.grab().toImage()) if le2 is not None else (0, 0, 0)
ck(le2 is not None, "D2. 切主题后输入框还在（没被顺手弄没了）")
ck(_bright(dom_l) > 200,
   f"D3. **改到一半切到白天 → 输入框立刻变浅色**（主色 {dom_l}，亮度 {_bright(dom_l):.0f}）",
   str(dom_l))
ck(dom_d != dom_l, "D4. 两个主题下确实不同（不是同一张恒定的图）")
_key(app, le2, Qt.Key_Escape)                 # 收掉，别影响后面

# ------------------------------------------------------------------ [E] 边界
print("\n[E] 边界情况", flush=True)
ck(win._tab_edit is None, "E0. 前置：当前没有输入框")
# 点在选项卡条的空白处 = `tabAt()` 返回 -1。选项卡条是"贴着内容"宽的（没有空白区可点），
# 所以这里直接走守卫：拿 -1 / 越界下标调进去，必须什么都不做。
win._begin_tab_rename(-1)
ck(win._tab_edit is None, "E1. index=-1（点在空白处）→ 不出现输入框")
win._begin_tab_rename(tabs.count() + 5)
ck(win._tab_edit is None, "E1b. 越界下标 → 也不出现输入框")

sigs.clear()
_dblclick(app, tabs, 0)
le = win._tab_edit
le.setText("   ")
_key(app, le, Qt.Key_Return)
ck(win._tab_edit is None and sigs == [], f"E2. 只输入空白 → 不提交 {sigs}")

_dblclick(app, tabs, 0)
le = win._tab_edit
le.setText(tabs.tabText(0))
_key(app, le, Qt.Key_Return)
ck(sigs == [], f"E3. 名字没变 → 不发信号 {sigs}")
ck(win._tab_edit is None, "E4. 每次都能干净收尾（输入框没残留）")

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
