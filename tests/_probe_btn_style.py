# -*- coding: utf-8 -*-
r"""§2026-09-21 用户第 4 条 **像素级**验证：按钮是否真的都成了"统一细边"那套样子。

判据（不看代码，直接看渲染结果）：对每个按钮，在**整窗截屏**上取三个点 ——
  · 按钮中心：应当 ≈ 窗口底色（透明底）或 ≈ 主色实心（仅"生效/主按钮"允许）；
  · 按钮上边框：应当是一条**与底色不同**的细线（有描边）；
  · 窗口空白处：作为底色基准。
若中心≈底色且边框≠底色 → 是"细边透明底"那一套；若中心是一块饱和蓝 → 还是旧的实心按钮。

白天/黑夜各跑一遍（因为用户明确要求"黑夜使用深色底浅色字"）。

用法：python tests\_probe_btn_style.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QPushButton, QToolButton, QWidget,
)

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(tempfile.mkdtemp(prefix="mp_btn_"), "cfg.json")
config.UI_SHELL = True

import main as MP  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def rgb(img, x, y):
    c = img.pixelColor(int(x), int(y))
    return (c.red(), c.green(), c.blue())


def dist(a, b):
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))


def saturated_blue(c):
    """是不是"实心蓝"那种按钮底（旧样式）：蓝通道明显高、且整体偏饱和"""
    r, g, b = c
    return b > 120 and b - r > 60 and g < b


def audit(win, label, dark):
    """对某个窗口里的按钮逐个取样，返回 (检查数, 失败列表)

    取样点刻意避开文字：取按钮**左内边距里**那一条竖线上的三点（x = 左边框 + 3px）——
    文字居中，正中间那一点十有八九压在笔画上；而 Windows 的次像素抗锯齿（ClearType）
    会让笔画边缘出现**彩色描边**（深底浅字时是蓝色调），第一版就把它误判成"实心蓝底"了。
    """
    win.show()
    # 让布局真正落位：只 `processEvents()` 一次时，**底部按钮行**这类"最后才排的"控件
    # 几何还没定，`mapTo()` 取到的坐标会偏 → 采样落在按钮外面（读到窗口底色）
    for _ in range(8):
        QApplication.processEvents()
        time.sleep(0.03)
    pm = win.grab()
    img = pm.toImage()
    # §2026-09-23 修（探针自身的坑）：本机显示缩放 150% → `grab()` 得到的是**设备像素**
    # （1.5 倍尺寸），而 `mapTo()` 给的是**逻辑坐标**。两者不换算，取样点就全落在按钮
    # **上边/左边之外**（取到的是窗口底色），于是每个按钮都被判成"看不出描边"——
    # 实测本机一次性报出 44 个"不合规"，其实按钮样式完全正常。
    _dpr = pm.devicePixelRatio() or 1.0

    def _rgb(x, y):
        return rgb(img, x * _dpr, y * _dpr)

    fails, n, filled = [], 0, 0
    for w in win.findChildren(QWidget):
        if not isinstance(w, (QPushButton, QToolButton)):
            continue
        if not w.isVisible() or w.width() < 6 or w.height() < 6:
            continue
        txt = w.text() if isinstance(w, QPushButton) else (w.text() or "")
        name = w.objectName() or ""
        if name in ("winClose",) or "Close" in name:
            continue                     # 关闭键悬停才变红，底色本就随窗，跳过
        # §2026-09-24（用户）：曲名右侧那个「词」开关（桌面歌词）**故意**是"透明底 +
        # 悬停才出一层半透明灰"的悬浮款（与歌词栏那个刷新按钮同款），**不走**"统一细边"
        # 那套 —— 用户原话就是"悬浮透明背景"。所以它不参与本探针，否则会被判"看不出描边"。
        if name == "desktopLyricSwitch":
            continue
        # §8.169（用户）：歌名行**左槽**那个「EQ」按钮与右槽的「词」是**同一个配方**
        # （透明底 + 悬停半透明灰、开启亮字加粗 / 关闭灰字）——「词」既然已豁免，它也得跟着。
        if name == "eqSwitch":
            continue
        # §8.197（用户第 5 条）：标题栏那两个「列表」「在线音乐」开关**有意**改成与
        # 「EQ」/「词」同款 —— 透明底、无边框、开启亮字加粗 / 关闭灰字。与「词」同理，
        # 它也不走"统一细边"那套，否则会被判"看不出描边"。
        if name == "tileToggleBtn":
            continue
        # §8.205（用户第 2 条）：「列表」「在线音乐」已从标题栏迁到**进度条行**，并换成
        # 与「EQ」/「词」同一个配方（透明底、无边框、开启亮字加粗）—— 同理豁免描边检查。
        if name == "progToggle":
            continue
        # **有意的例外**：只有一个图标、没有文字的"播放控件"（上一首/播放/停止/下一首/
        # 循环/静音）与在线音乐的下载按钮。它们沿用播放器一贯的"无边框纯图标"惯例，
        # 用户第 4 条点名的那些（文字按钮 + 窗口控制键）不在此列；窗口控制键
        # （tileCtrl / winCtrl / winClose）虽有图标但**必须**统一，所以不能一起放过。
        if (not txt.strip() and not w.icon().isNull()
                and name not in ("tileCtrl", "winCtrl")):
            continue
        tl = w.mapTo(win, QPoint(0, 0))
        # 左内边距里取样：避开居中文字（也就避开了次像素抗锯齿的彩色边）
        px = tl.x() + 3
        t_edge = tl.y()
        l_edge = tl.x()
        if not (0 <= px * _dpr < img.width() and t_edge >= 0
                and (tl.y() + w.height() - 1) * _dpr < img.height()):
            continue
        if not (0 <= l_edge * _dpr < img.width()):
            continue
        n += 1
        _mid = tl.y() + w.height() // 2
        ctr = _rgb(px, _mid)
        # 边框色取"靠内 0~2px 里离内部色最远"的那个：1px 逻辑边框在 150% 缩放下会落在
        # **半个设备像素**上（左边/上边只有一边能采到纯色），只盯死一列会误判成"没描边"。
        top = max((_rgb(px, t_edge + _d) for _d in (0, 1, 2)),
                  key=lambda c: dist(c, ctr))
        left = max((_rgb(l_edge + _d, _mid) for _d in (0, 1, 2)),
                   key=lambda c: dist(c, ctr))
        why = []
        if w.isChecked():
            # 选中/生效态：本来就该是实心主色（这是"设置按钮"那套配方的一部分）
            filled += 1
        else:
            if saturated_blue(ctr):
                why.append(f"中心仍是实心蓝 {ctr}（该是透明底）")
            # 描边：上边或左边至少有一条与内部不同色。
            # 阈值取 4：在 **150% 缩放**下 1px 逻辑边框会与底色做一次半像素混合，
            # 实测浅色主题的"细边"只剩 #f4f4f4 vs 底 #fafafa（差 6）—— 原来的 8 会把
            # 它误判成"没描边"。真正**没有**边框的按钮差值恒为 0~2，4 照样能挑出来。
            if dist(top, ctr) < 4 and dist(left, ctr) < 4:
                why.append(f"看不出描边（上{top}/左{left} ≈ 内{ctr}）")
        if why:
            fails.append(f"{label}/{txt or name or type(w).__name__}: " + "；".join(why))
    if fails:
        print(f"  -- {label}（{'黑夜' if dark else '白天'}）有 {len(fails)}/{n} 个按钮不合规：")
        for f in fails[:14]:
            print("       · " + f)
    else:
        print(f"  -- {label}（{'黑夜' if dark else '白天'}）：{n} 个按钮全部合规"
              f"（其中 {filled} 个是选中态实心主色）")
    return n, fails


app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
QApplication.processEvents()


def _extreme_ink(win, w):
    """取这个按钮矩形里**离底色最远**的那个像素 —— 13px 加粗字的笔画芯就是它。

    同时把"贴边那一列/一行"也取回来：按钮声明了 `border:none`，这两处**应当就是底色**。
    """
    for _ in range(6):
        QApplication.processEvents()
        time.sleep(0.03)
    pm = win.grab()
    img = pm.toImage()
    dpr = pm.devicePixelRatio() or 1.0
    tl = w.mapTo(win, QPoint(0, 0))
    x0 = int(tl.x() * dpr) + 2
    y0 = int(tl.y() * dpr) + 2
    x1 = max(x0 + 1, int((tl.x() + w.width()) * dpr) - 2)
    y1 = max(y0 + 1, int((tl.y() + w.height()) * dpr) - 2)
    bg = rgb(img, x0, y0)
    best, bestd = bg, -1
    for y in range(y0, y1):
        for x in range(x0, x1):
            c = rgb(img, x, y)
            d = dist(c, bg)
            if d > bestd:
                bestd, best = d, c
    return best, bg, bestd


def check_toggle_style(win, dark):
    """§8.205（用户）：「列表」「在线音乐」已迁到进度条右侧，缩小到行高。

    判据：对象名/配方是新的 → 渲染出来的**字色**真的分亮灰两态 → 高度不超过行高。
    只比"离哪个目标色更近"而不钉死等值：11px 加粗字在缩放屏上有抗锯齿，笔画芯也会
    差上一两个色阶。
    """
    # 目标色 = `_sync_prog_toggle_style()` 里那套（与「EQ」/「词」同配方：无边框透明底）
    tag = "黑夜" if dark else "白天"
    on_c = (245, 245, 245) if dark else (26, 26, 26)
    off_c = (124, 124, 132) if dark else (168, 168, 174)
    for name, b in (("列表", win.btn_toggle_list), ("在线音乐", win.btn_toggle_online)):
        ck(b.objectName() == "progToggle" and b.isCheckable(),
           f"G. {tag}·「{name}」是 `progToggle` 且可勾选（%r/%r）"
           % (b.objectName(), b.isCheckable()))
        ck(b.height() <= 22,
           f"G. {tag}·「{name}」高度已缩到行高（{b.height()}px）")
    _ss = win.btn_toggle_list.styleSheet()
    ck("#progToggle" in _ss and "#progToggle:checked" in _ss,
       f"G. {tag}·按钮自带 `#progToggle` 的亮/灰两态规则")

    b = win.btn_toggle_list
    was = b.isChecked()
    b.setChecked(True)
    QApplication.processEvents()
    on_px, bg, _ = _extreme_ink(win, b)
    b.setChecked(False)
    QApplication.processEvents()
    off_px, _, _ = _extreme_ink(win, b)
    b.setChecked(was)
    QApplication.processEvents()
    ck(dist(on_px, on_c) < dist(on_px, off_c),
       f"G. {tag}·★ 打开时字色是**亮**的（实测 {on_px}，目标 {on_c}）（底 {bg}）")
    ck(dist(off_px, off_c) < dist(off_px, on_c),
       f"G. {tag}·★ 关闭时字色是**灰**的（实测 {off_px}，目标 {off_c}）")
    # "更亮"是**相对底色**说的：深色主题里"亮"= 更浅（#f5f5f5），浅色主题里"亮"= 更深
    # （#1a1a1a）—— 所以判据用"离底色的距离"，不用绝对亮度。
    ck(dist(on_px, bg) - dist(off_px, bg) >= 40,
       f"G. {tag}·★ 两态**看得出差别**（开距底 {dist(on_px, bg)} vs 关距底 {dist(off_px, bg)}）")


all_fail = []
for dark in (False, True):
    print("\n" + "=" * 84)
    print(f"【{'黑夜' if dark else '白天'}模式】逐窗取样")
    print("=" * 84, flush=True)
    player._set_dark(dark)
    QApplication.processEvents()
    tot = 0
    for label, win in (("主窗口", player.player_win), ("本地列表", player.list_win),
                       ("在线音乐", player.online_win)):
        if win is None:
            continue
        n, f = audit(win, label, dark)
        tot += n
        all_fail += f

    # 设置对话框（含音源管理那两个红色按钮）
    try:
        from ui_settings_dialog import SettingsDialog
        dlg = SettingsDialog(parent=player.player_win, dark_mode=dark)
        dlg.show()
        QApplication.processEvents()
        dlg.resize(600, 620)
        QApplication.processEvents()
        n, f = audit(dlg, "设置对话框", dark)
        tot += n
        all_fail += f
        for b in dlg.findChildren(QPushButton):
            if "清理" in (b.text() or ""):
                c = b.styleSheet()
                ck("danger" in c or "#FF8A65" in c or "#E64A19" in c,
                   f"{'黑夜' if dark else '白天'} · 清理缓存按钮仍是红色描边系"
                   f"（{'#FF8A65' if dark else '#E64A19'}）")
        dlg.close()
    except Exception as e:  # noqa: BLE001
        print("  设置对话框取样失败：", str(e)[:120], flush=True)
    print(f"  （本模式共取样 {tot} 个按钮）")

    # §8.197（用户第 5 条）：「列表」「在线音乐」两个开关的亮/灰两态（像素级）
    try:
        check_toggle_style(player.player_win, dark)
    except Exception as e:  # noqa: BLE001
        FAIL.append(f"{'黑夜' if dark else '白天'}·开关两态取样异常：{e}")
        print("  开关两态取样失败：", str(e)[:160], flush=True)

ck(not all_fail, f"两个主题下所有按钮都是统一细边样式（不合规 {len(all_fail)} 个）",
   "" if not all_fail else "见上方逐条")

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
player.quit()
os._exit(0 if not FAIL else 1)
