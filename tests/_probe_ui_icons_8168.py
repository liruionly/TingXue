# -*- coding: utf-8 -*-
r"""§8.168：播放器窗「添加音乐」按钮删除 + 本地列表状态栏三按钮改图标。

用户原话（两轮澄清后）：
> "主窗口图标调整一下，播放器窗口「添加音乐」按钮删除，本地列表最下方状态栏
>  「添加」图标换为图标「+」，移除换成「-」，清空换成 brush_cleaning（黑白，刚刚入库）"
> "修改的就是播放器「添加音乐」、本地列表状态栏的三个按钮，不是其他的，别乱找"

探针分三层，从"删干净了"到"图标真的长得对"：

  [A] **播放器窗**：按钮没了、没有残留引用、省下的宽度真归了音量滑块
  [B] **本地列表状态栏**：三个按钮变成**图标**、尺寸/图标尺寸对、三个图标**互不相同**、
      **「-」渲染出来确实是"一横"而不是"一竖"**（防止我把 plus 直接拷过去充数）、
      切主题图标跟着换黑白
  [C] **资产级**：`minus_*.png` 存在，且横杠几何与 `plus_*.png` 的横杠**逐值一致**
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

app = QApplication.instance() or QApplication([])
PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


def ink_bbox(qimg):
    """不透明像素的包围盒 → (w, h)；全透明返回 (0, 0)"""
    img = qimg.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    xs, ys = [], []
    for y in range(h):
        for x in range(w):
            if (img.pixel(x, y) >> 24) & 0xFF:
                xs.append(x)
                ys.append(y)
    if not xs:
        return 0, 0
    return max(xs) - min(xs) + 1, max(ys) - min(ys) + 1


ICONS = os.path.join(ROOT, "assets", "Icons")

# ================================================================ [C] 资产级（先做，最便宜）
print("[C] 资产级：minus_*.png 存在且几何与 plus 的横杠一致")
geo = {}
for variant in ("black", "white"):
    mp = os.path.join(ICONS, "minus_%s.png" % variant)
    pp = os.path.join(ICONS, "plus_%s.png" % variant)
    ck(os.path.isfile(mp), "存在 minus_%s.png（%d 字节）"
       % (variant, os.path.getsize(mp) if os.path.isfile(mp) else -1))
    if not os.path.isfile(mp):
        continue
    mi, pi = QImage(mp), QImage(pp)
    mw, mh = ink_bbox(mi)
    pw_, ph_ = ink_bbox(pi)
    geo[variant] = (mw, mh, pw_, ph_)
    note("minus 墨迹 %dx%d ；plus 墨迹 %dx%d" % (mw, mh, pw_, ph_))
    ck(mw > mh * 3, "minus 是**一横**（宽 %d ≫ 高 %d）" % (mw, mh))
    ck(abs(mw - 42) <= 1 and abs(mh - 6) <= 1,
       "minus 横杠几何 %dx%d ≈ 42x6（与 plus 横杠同规格）" % (mw, mh))
    ck(mh < ph_, "minus 比 plus **矮**（%d < %d：只有横杠没有竖杠）" % (mh, ph_))
ck(geo.get("black") == geo.get("white"),
   "黑白两版几何一致（%s vs %s）" % (geo.get("black"), geo.get("white")))

# ================================================================ 起真窗口
os.environ["AV_HOTKEYS"] = "0"
os.environ["AV_LX_WARMUP"] = "0"
import main as MP  # noqa: E402
import time
import ui_playlist_window as _PLW  # noqa: E402

player = MP.MusicPlayerApp(app)
app.processEvents()
pw, lw = player.player_win, player.list_win
pw.show(); lw.show()
for _i in range(50):
    app.processEvents()
    time.sleep(0.01)

# ================================================================ [A] 播放器窗
print()
print("[A] 播放器窗：「添加音乐」按钮已删除")
ck(not hasattr(pw, "btn_add"), "PlayerWindow 已没有 `btn_add` 属性")
_texts = [b.text() for b in pw.findChildren(QPushButton)]
ck(all("添加" not in t for t in _texts),
   "窗口里**没有任何**文字含「添加」的按钮（现有：%s）"
   % [t for t in _texts if t][:8])
ck("_ADD_BTN_W" not in open(os.path.join(ROOT, "ui", "ui_player_window.py"),
                            encoding="utf-8").read(),
   "源码里没有残留的 `_ADD_BTN_W`")
_src = open(os.path.join(ROOT, "ui", "ui_player_window.py"), encoding="utf-8").read()
ck("_text_btn" not in _src and "_on_add_clicked" not in _src,
   "源码里没有残留的 `_text_btn` / `_on_add_clicked`（死代码一并清掉）")
# ⚠ 「省下的宽度归了音量滑块」这条**没法靠子控件几何量**：
#   主窗不是顶层窗口（是 shell 里的子控件），隐藏状态下 Qt 不激活子控件布局，
#   `slider_vol.width()` 永远量到 QWidget 默认的 640；`resize` + `layout().activate()`
#   都试过，仍拿不到真值。**改问布局自己**（`minimumSize()` 不依赖可见性）：
#   实测 302px。而"删掉一个 58 宽按钮 + 一个 4 间距"正好是 −62 ⇒ 若那个文字按钮
#   还在，这里会是 **364**。所以阈值取 315：**能区分 302 / 364** 就够了。
_row_owner = pw.slider_vol.parentWidget()
_row = _row_owner.layout() if _row_owner is not None else None
_row_min = _row.minimumSize().width() if _row is not None else -1
note("控件行最小宽度 = %d px（实测；若那个 58px 文字按钮还在会是 ≈364）" % _row_min)
ck(_row is not None and 0 < _row_min <= 315,
   "**控件行的最小宽度 %d 里已经没有那个 58px 的文字按钮**"
   "（≤315，对照：带它约 364）" % _row_min)

# ================================================================ [B] 本地列表状态栏
print()
print("[B] 本地列表状态栏：三个按钮 = 图标 + / - / 清空")
_pairs = (("添加", lw.btn_add), ("移除", lw.btn_remove), ("清空", lw.btn_clear))
for name, b in _pairs:
    ck(b.text() == "", "%s 按钮**不再有文字**（text=%r）" % (name, b.text()))
    ck(not b.icon().isNull(), "%s 按钮**有图标**" % name)
    ck(b.width() == _PLW._STATUS_BTN and b.height() == _PLW._STATUS_BTN,
       "%s 按钮尺寸 %dx%d = %d" % (name, b.width(), b.height(), _PLW._STATUS_BTN))
    ck(b.iconSize().width() == _PLW._STATUS_ICON,
       "%s 图标尺寸 %d = %d" % (name, b.iconSize().width(), _PLW._STATUS_ICON))

# 三个图标互不相同（防止三个都指到同一个文件）
_keys = []
for name, b in _pairs:
    pm = b.icon().pixmap(_PLW._STATUS_ICON, _PLW._STATUS_ICON)
    ck(not pm.isNull(), "%s 图标能渲染出来" % name)
    _keys.append(pm.toImage().pixel(0, 0) if pm.width() else None)
_imgs = [b.icon().pixmap(_PLW._STATUS_ICON, _PLW._STATUS_ICON).toImage()
         for _n, b in _pairs]
_sig = [(im.width(), im.height(), bytes(im.constBits())) for im in _imgs]
ck(len(set(_sig)) == 3, "三个图标**互不相同**（3 个不同指纹）")

# ★ 关键：渲染出来的「-」必须是"一横"，不是"一竖"（防我拿 plus 充数）
_b_add, _b_rm = _imgs[0], _imgs[1]
_w_add, _h_add = ink_bbox(_b_add)
_w_rm, _h_rm = ink_bbox(_b_rm)
note("渲染后：添加(+)墨迹 %dx%d ；移除(-)墨迹 %dx%d" % (_w_add, _h_add, _w_rm, _h_rm))
ck(_w_rm > _h_rm, "**移除是横杠**（宽 %d > 高 %d）" % (_w_rm, _h_rm))
ck(_h_add > _h_rm, "添加比移除**高**（%d > %d：加号有竖杠、减号没有）"
   % (_h_add, _h_rm))
ck(_w_add > 0 and _w_rm > 0 and _h_add > 0 and _h_rm > 0, "三个按钮都有实际墨迹（不是空图）")

# 切主题 → 图标跟着换（黑↔白）
print()
print("[B2] 切主题：三个图标必须跟着换黑白")
_before = [b.icon().pixmap(_PLW._STATUS_ICON, _PLW._STATUS_ICON).toImage()
           for _n, b in _pairs]
_dark_before = bool(lw.dark_mode)
pw.request_toggle_theme.emit()
app.processEvents()
for _ in range(6):
    app.processEvents()
ck(bool(lw.dark_mode) != _dark_before,
   "主题确实切了（%s → %s）" % (_dark_before, bool(lw.dark_mode)))
_after = [b.icon().pixmap(_PLW._STATUS_ICON, _PLW._STATUS_ICON).toImage()
          for _n, b in _pairs]
_changed = sum(1 for a, b in zip(_before, _after)
               if bytes(a.constBits()) != bytes(b.constBits()))
ck(_changed == 3, "三个图标**都换了**（%d/3）" % _changed)
# ★ 要断言的是"换成了**与当前主题匹配**的那一套" —— 这才是真 bug 的守卫
#   （§8.155 的教训：换主题不重设 `setIcon`，黑图标在黑夜模式下等于看不见）。
#   ⚠ 不能写死"变亮"：本次是 深→浅，图标该变**黑**，第一版就写反了方向。
def _ink_lum(img):
    """不透明像素的平均亮度（0=黑，255=白）；无不透明像素返回 None"""
    tot = n = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.alpha() > 60:
                tot += (c.red() * 299 + c.green() * 587 + c.blue() * 114) // 1000
                n += 1
    return (tot / n) if n else None


_lum = _ink_lum(_after[0])
_dark_now = bool(lw.dark_mode)
note("切换后 dark=%s，图标墨迹平均亮度 = %s" % (_dark_now, _lum))
ck(_lum is not None, "新图标有不透明像素（亮度可测）")
ck(_lum is not None and (_lum > 140) == _dark_now,
   "**图标与主题匹配**：%s主题下取到「%s」那套（亮度 %.0f）"
   % ("黑夜" if _dark_now else "白天",
      "白" if (_lum or 0) > 140 else "黑", _lum or -1))

player.quit()
app.processEvents()

print()
print("=" * 74)
print("结果：PASS %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
