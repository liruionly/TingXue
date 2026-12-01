# -*- coding: utf-8 -*-
r"""§8.237 频谱多款式探针：右键菜单款式 + 左键切换 + 主题配色。

用户（2026-11-06）："频谱，用右键做入口吧，鼠标左键点击切换取消，在频谱上右键弹出
菜单选择（注意右键菜单颜色需符合主题），从上到下分别为封面、柱状（默认）、其他……"

覆盖：
  [A] 菜单顺序 / 中文标签 / 默认柱状
  [B] 每个款式都能渲染（不抛异常）、且画面互不相同
  [C] 无封面时「封面」不可选；有封面后可选
  [D] 左键 toggle：封面 ⇄ 上一次的频谱款式
  [E] `_show_cover` 旧字段兼容（tests/_probe_cover.py 仍在用它）
  [F] 菜单 QSS 用主题色，不是硬编码黑
  [G] 峰值帽峰值会下落
  [H] 镜像（竖镜面）左右对称
  [I] 圆环：左右镜像 / 满能量贴边 / 中心贴应用图标 / 外圈放射线（§8.239/§8.241）
  [J] 波谷→波峰渐变（§8.240）

用法： python tests\_probe_spectrum_styles.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtCore import Qt                       # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication          # noqa: E402

app = QApplication.instance() or QApplication([])

try:
    import ui_info_panel as m
except ImportError:
    from ui import ui_info_panel as m

SpectrumWidget = m.SpectrumWidget

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def render(sw, w=220, h=60):
    """离屏抓图（不要用 sw.render(painter)：PySide6 offscreen 下会栈溢出崩溃）"""
    sw.resize(w, h)
    return sw.grab().toImage()


def digest(img):
    """粗指纹：每隔 7 像素采样一次"""
    vals = []
    for y in range(0, img.height(), 7):
        for x in range(0, img.width(), 7):
            c = img.pixelColor(x, y)
            vals.append((c.red(), c.green(), c.blue()))
    return hash(tuple(vals))


sw = SpectrumWidget()
sw.set_color("#4FC3F7")
sw.set_bg(QColor(0, 0, 0, 34))
BANDS = [0.15, 0.35, 0.55, 0.75, 0.9, 0.6, 0.45, 0.3, 0.2, 0.5,
         0.65, 0.4, 0.25, 0.8, 0.55, 0.35, 0.2, 0.45, 0.6, 0.3,
         0.15, 0.25, 0.4, 0.2]
for _ in range(30):                       # 让缓动收敛
    sw.set_bands(BANDS)

print("=" * 84)
print("§8.237 频谱多款式")
print("=" * 84)

# ---- A. 菜单顺序 / 默认款式 ----
print("\n[A] 菜单顺序与默认款式", flush=True)
labels = [lab for _, lab in SpectrumWidget._STYLES]
ck(labels == ["封面", "柱状", "峰值帽", "镜像", "曲线", "点阵", "圆环"],
   f"A1. 菜单顺序 = {labels}")
ck("waterfall" not in [k for k, _ in SpectrumWidget._STYLES],
   "A1b. 瀑布已移除")
ck(sw.style() == "bars", f"A2. 默认款式是柱状 → {sw.style()}")
ck(sw.style() == SpectrumWidget._STYLES[1][0], "A3. 默认 = _STYLES[1]（柱状）")

# ---- B. 各款式渲染 ----
print("\n[B] 每个款式都能渲染且画面不同", flush=True)
sigs = {}
for key, lab in SpectrumWidget._STYLES:
    if key == "cover":
        continue
    ok = sw.set_style(key)
    ok_paint = True
    try:
        img = render(sw)
        sigs[key] = digest(img)
    except Exception as e:  # noqa: BLE001
        ok_paint = False
        print("     渲染异常：", e)
    ck(ok and ok_paint, f"B. {lab}（{key}）可切换并渲染")
uniq = len(set(sigs.values()))
ck(uniq == len(sigs), f"B6. {len(sigs)} 种款式画面互不相同（去重后 {uniq}）",
   str(list(sigs.keys())))

# ---- C. 无封面时「封面」不可选 ----
print("\n[C] 封面项可用性", flush=True)
ck(sw.set_style("cover") is False, "C1. 无封面时 set_style('cover') 返回 False")
ck(not sw.showing_cover(), "C2. showing_cover() 仍为 False")
cover = QImage(120, 120, QImage.Format_ARGB32)
cover.fill(QColor("#c04030"))
sw.set_cover(cover)
ck(sw.set_style("cover") is True, "C3. 有封面后 set_style('cover') 返回 True")
ck(sw.showing_cover(), "C4. showing_cover() = True")
try:
    render(sw)
    ck(True, "C5. 封面模式渲染不抛异常")
except Exception as e:  # noqa: BLE001
    ck(False, "C5. 封面模式渲染不抛异常", str(e))

# ---- D. 左键切换：封面 ⇄ 上一次款式 ----
print("\n[D] 左键 toggle 规则", flush=True)
sw.set_style("curve")
sw.set_style("cover")
ck(sw.style() == "cover", "D1. 先曲线再封面 → 当前封面")
ck(sw.toggle_cover() and sw.style() == "curve",
   f"D2. **左键切回上一次的曲线**（不是柱状）→ {sw.style()}")
ck(sw.toggle_cover() and sw.style() == "cover", "D3. 再点回到封面")
sw.set_style("dots")
ck(sw.style() == "dots", "D4. 从封面直接选点阵 → 点阵")
ck(sw.toggle_cover() and sw.style() == "cover", "D5. 左键 → 封面")
ck(sw.toggle_cover() and sw.style() == "dots", "D6. 左键 → 回到点阵")

# ---- E. 旧字段兼容 ----
print("\n[E] `_show_cover` 兼容", flush=True)
sw._show_cover = False
ck(sw.style() != "cover", f"E1. 赋值 False 后离开封面 → {sw.style()}")
sw._show_cover = True
ck(sw.style() == "cover", "E2. 赋值 True 后进入封面")
ck(sw._show_cover is True, "E3. 读回 True")

# ---- F. 菜单配色跟随主题 ----
print("\n[F] 右键菜单配色", flush=True)
sw.set_menu_theme("#1e2430", "#dfe6f0", "#38455a", "#ff8a3d")
qss = sw._menu_qss()
ck("#1e2430" in qss, "F1. 菜单背景 = 主题 panel 色")
ck("#dfe6f0" in qss, "F2. 菜单文字 = 主题 name 色")
ck("#38455a" in qss, "F3. 边框 = 主题 border 色")
ck("#ff8a3d" in qss, "F4. 选中高亮 = 主题 spec 色")
ck("QMenu::item:selected" in qss, "F5. 有选中态规则")

# ---- G. 峰值帽下落 ----
print("\n[G] 峰值帽", flush=True)
sw.set_style("peak")
for _ in range(20):
    sw.set_bands([1.0] * len(BANDS))
peak_hi = max(sw._peaks)
for _ in range(15):
    sw.set_bands([0.0] * len(BANDS))
peak_lo = max(sw._peaks)
ck(peak_hi > 0.9, f"G1. 满能量时峰值 ≈ 1.0 → {peak_hi:.2f}")
ck(peak_lo < peak_hi, f"G2. 能量消失后峰值下落 → {peak_lo:.2f}")

# ---- H. 镜像竖镜面 ----
print("\n[H] 镜像竖镜面", flush=True)
sw._levels = [0.8, 0.6, 0.4, 0.2] + [0.1] * 8 + [0.9] * 12
sw.set_style("mirror")
img_m = render(sw, 240, 60)


def asym_count(img, tol=10):
    n = 0
    W, Hh = img.width(), img.height()
    for y in range(2, Hh - 2, 3):
        for x in range(3, W // 2 - 2, 3):
            a = img.pixelColor(x, y)
            b = img.pixelColor(W - 1 - x, y)
            if (abs(a.red() - b.red()) > tol or abs(a.green() - b.green()) > tol
                    or abs(a.blue() - b.blue()) > tol):
                n += 1
    return n


ck(asym_count(img_m) == 0, f"H1. 镜像画面**左右对称**（不对称采样点 {asym_count(img_m)}）")
sw2 = SpectrumWidget()
sw2.set_color("#4FC3F7")
sw2.set_bg(QColor(0, 0, 0, 34))
sw2._levels = list(sw._levels)
sw2.set_style("bars")
ck(digest(render(sw2, 240, 60)) != digest(img_m), "H2. 镜像与柱状画面不同")

# ---- I. 圆环：左右镜像 / 波峰贴边 / 中心图标 ----
print("\n[I] 圆环镜像、贴边、中心图标", flush=True)
real_logo = m._ring_logo
m._ring_logo = lambda: None              # 先关掉中心图标，纯几何比对左右对称
sw._levels = [0.9, 0.7, 0.5, 0.3, 0.2, 0.4, 0.6, 0.8] * 3
sw.set_style("ring")
img_r = render(sw, 200, 100)
ck(asym_count(img_r, tol=24) <= 2,
   f"I1. 圆环画面**左右镜像**（不对称采样点 {asym_count(img_r, tol=24)}）")

sw._levels = [1.0] * 24                  # 满能量：线尖应顶到边框
img_full = render(sw, 200, 100)
bgc = img_full.pixelColor(4, 4)          # 左上角 = 背景槽


def _is_ink(c):
    return (abs(c.red() - bgc.red()) > 12 or abs(c.green() - bgc.green()) > 12
            or abs(c.blue() - bgc.blue()) > 12)


top = None
for y in range(0, 50):                   # 放射线不在正中，扫全宽找最靠上的墨迹
    if any(_is_ink(img_full.pixelColor(x, y)) for x in range(0, 200)):
        top = y
        break
ck(top is not None and top <= 4,
   f"I2. 满能量时线尖贴边（距顶 y={top}，要求 ≤4）")

m._ring_logo = real_logo
logo = m._ring_logo()
ck(logo is not None and not logo.isNull(), "I3. 中心图标 app_logo.png 可加载")
img_logo = render(sw, 200, 100)
m._ring_logo = lambda: None
img_nologo = render(sw, 200, 100)
m._ring_logo = real_logo
ck(digest(img_logo) != digest(img_nologo), "I4. 中心图标确实画进去了")
sw2._levels = list(sw._levels)
ck(digest(img_r) != digest(render(sw2, 200, 100)), "I5. 圆环与柱状画面不同")

# ---- J. 波谷→波峰渐变（§8.240）----
print("\n[J] 频谱渐变（波谷绿 → 波峰黄）", flush=True)
sw3 = SpectrumWidget()
sw3.set_color("#00FF00")                 # 波谷：绿
sw3.set_color_hi("#FFFF00")              # 波峰：黄
ck(sw3._color_hi is not None and sw3._color_hi.name() == "#ffff00", "J1. 波峰色已设置")
c_lo = sw3._tint(0.0, 1.0)
c_hi = sw3._tint(1.0, 1.0)
ck((c_lo.red(), c_lo.green()) == (0, 255), f"J2. 能量 0 → 纯波谷色 {c_lo.name()}")
ck((c_hi.red(), c_hi.green()) == (255, 255), f"J3. 能量 1 → 纯波峰色 {c_hi.name()}")
c_mid = sw3._tint(0.5, 1.0)
ck(0 < c_mid.red() < 255 and c_mid.green() == 255, f"J4. 能量 0.5 → 中间色 {c_mid.name()}")

sw3.set_bg(QColor(0, 0, 0, 34))
sw3._levels = [0.05] * 12 + [0.95] * 12
sw3.set_style("bars")
img_g = render(sw3, 240, 60)
gap3, bw3 = sw3._bar_layout(240, 24)
xl = int(2 + 2 * (bw3 + gap3) + bw3 / 2)
xh = int(2 + 22 * (bw3 + gap3) + bw3 / 2)
y3 = img_g.height() - 4
rl = img_g.pixelColor(xl, y3).red()
rh = img_g.pixelColor(xh, y3).red()
ck(rh > rl + 80, f"J5. 画面上高能量柱比低能量柱更偏黄（红通道 {rl} → {rh}）")

sw3.set_color_hi(None)                   # 关闭渐变
c_off = sw3._tint(1.0, 1.0)
ck(c_off.name() == "#00ff00", f"J6. 关闭渐变后回到纯色 {c_off.name()}")

print()
print("=" * 84)
print(f"结果：通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
