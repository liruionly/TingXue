# -*- coding: utf-8 -*-
r"""临时诊断：信息区"歌曲名 / 歌词"的**垂直居中**量测（像素级）。

做法：把控件渲染成图，按行统计"与背景色差异明显"的像素，得到**文字墨迹的上下边界**，
再和控件几何中心比较 —— 直接量出偏了多少像素、偏哪个方向。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_text_vcenter.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtGui import QColor, QFont  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

import ui.ui_info_panel as ip  # noqa: E402


def bg_color(img):
    """取全图出现次数最多的颜色当背景（量化到 8 级，避免抗锯齿噪声）"""
    from collections import Counter
    cnt = Counter()
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            cnt[(c.red() >> 3, c.green() >> 3, c.blue() >> 3)] += 1
    if not cnt:
        return QColor(255, 255, 255)
    k = cnt.most_common(1)[0][0]
    return QColor(k[0] << 3, k[1] << 3, k[2] << 3)


def ink_rows(img, x0, x1, thresh=48):
    """文字墨迹的上下边界（只看中间竖条 x0..x1，避开圆角边框）"""
    bg = bg_color(img)
    rows = []
    for y in range(img.height()):
        n = 0
        for x in range(x0, x1):
            c = img.pixelColor(x, y)
            if (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                    + abs(c.blue() - bg.blue())) > thresh:
                n += 1
        if n >= 2:
            rows.append(y)
    if not rows:
        return None
    return rows[0], rows[-1]


def report(name, widget, dark=False):
    widget.show()
    QApplication.processEvents()
    img = widget.grab().toImage()
    h = img.height()
    r = ink_rows(img, max(1, img.width() // 8), max(2, img.width() * 7 // 8))
    if r is None:
        print(f"  {name}: 未检测到文字", flush=True)
        return None
    top, bot = r
    ink_c = (top + bot) / 2.0
    geo_c = (h - 1) / 2.0
    print(f"  {name}: 控件高 {h}｜文字 {top}~{bot}（墨迹中心 {ink_c:.1f}）"
          f"｜几何中心 {geo_c:.1f}｜**偏移 {ink_c - geo_c:+.1f}px**"
          f"（{'偏下' if ink_c > geo_c else '偏上'}）", flush=True)
    return ink_c - geo_c


print("=" * 88)
print("信息区文字垂直居中的像素量测")
print("=" * 88)

app = QApplication([])

# ---- 歌词（多种字形：中文无下伸部 / 含下伸部 / 西文）----
for sample in ("我对你的爱不会变 变 变 永远", "钢琴曲 gjpqy 下伸部", "Hamburgefonstiv gjpqy"):
    ly = ip.LyricLabel()
    ly.resize(360, ly.height())
    ly.set_lines([(0, sample)])
    ly.set_theme(False)
    report(f"歌词「{sample[:12]}」", ly)

# ---- 歌名 ----
for sample in ("笑纳 - 花僮", "Song gjpqy"):
    sl = ip.ScrollingLabel()
    sl.resize(360, sl.height())
    sl.set_text(sample, False)
    sl.set_theme("#333333")
    report(f"歌名「{sample}」", sl)

print()
print("=" * 88)
print("（偏移为正 = 文字偏下；目标 |偏移| ≤ 1px）")
print("=" * 88)

# ---- 真实 InfoPanel 整体渲染（看"观感"到底偏在哪）----
print("\n[整块 InfoPanel]", flush=True)
panel = ip.InfoPanel()
panel.resize(360, 260)
panel.set_file("笑纳 - 花僮", True)
panel.set_lyric([(0, "我对你的爱不会变 变 变 永远")])
panel.show()
for _ in range(30):
    app.processEvents()

out = os.path.join(ROOT, "tests", "_tmp_info_panel.png")
panel.grab().save(out)
print(f"  已存整块截图：{out}", flush=True)


def band(name, widget):
    """某个子控件矩形内的墨迹上下边界（映射到整图坐标）"""
    r = widget.geometry()
    p = widget.parentWidget()
    while p is not None and p is not panel:
        r = r.translated(p.geometry().topLeft())
        p = p.parentWidget()
    img = panel.grab().toImage()
    x0 = r.left() + max(2, r.width() // 10)
    x1 = r.left() + max(3, r.width() * 9 // 10)
    rows = []
    bg = bg_color(img)
    for y in range(r.top() + 1, min(r.bottom(), img.height() - 1)):
        n = 0
        for x in range(max(0, x0), min(x1, img.width())):
            c = img.pixelColor(x, y)
            if (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                    + abs(c.blue() - bg.blue())) > 48:
                n += 1
        if n >= 2:
            rows.append(y)
    if not rows:
        print(f"  {name}: 该控件矩形内未检测到文字", flush=True)
        return
    top, bot = rows[0], rows[-1]
    wc = (r.top() + r.bottom()) / 2.0
    print(f"  {name}: 控件矩形 y {r.top()}~{r.bottom()}（中心 {wc:.1f}）"
          f"｜文字 {top}~{bot}（中心 {(top + bot) / 2:.1f}）"
          f"｜**偏移 {(top + bot) / 2 - wc:+.1f}px**"
          f"｜上留白 {top - r.top()}px / 下留白 {r.bottom() - bot}px", flush=True)


band("歌名", panel.lbl_file)
band("歌词", panel.lyric)

print()
print("=" * 88)
sys.stdout.flush()
os._exit(0)
