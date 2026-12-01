# -*- coding: utf-8 -*-
r"""§2026-09-24 用户：曲名右侧那个「词」开关（桌面歌词总开关）。

用户原话：
    「播放器歌词开关可以放在播放器窗口-歌名显示区域的右侧，悬浮透明背景，一个「词」字
      按钮，亮暗色，不起用为中灰/浅灰，启用后为黑/白。歌名显示区域略微缩小一点
      （两侧同步缩小，居中显示，左侧留下的空位以后还可加个按钮如EQ之类的）」

判据分五组：
  [A] 按钮本身：文字「词」/ 可勾选 / 20×20 / 默认关 / 在曲名行**右槽**里、在曲名的右边；
  [B] **版面**：两侧槽**等宽**、曲名仍**居中**、曲名区比整行**窄了两侧之和**、左槽是空槽（预留）；
  [C] **两态颜色**：亮/暗两套下，未启用=中灰/浅灰、启用=黑/白（直接读按钮 QSS，并**像素级**
      复核渲染出来的字色确实从"灰"变"深/亮"）；
  [D] **接线**：开关 → `request_toggle_desktop_lyric` → 应用层写配置；
      `set_desktop_lyric_on()` 只同步不回流（防信号回环）；启动时按配置回填；
  [E] **§8.137 字号**：QSS = 13px + **像素复核字号真的作用到渲染** + 淡锁尺寸/透明度**没变**。

用法：python tests\_probe_desktop_lyric_switch.py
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

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mp_dtl_")
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config.UI_SHELL = True
# 先落一份"桌面歌词已开"的配置 —— 顺便验证启动回填
with open(config.AV_CONFIG_FILE_PATH, "w", encoding="utf-8") as _f:
    json.dump({"dark_mode": False, "desktop_lyric": True}, _f)

import main as MP  # noqa: E402
import ui.ui_info_panel as ip  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def pump(n=8, dt=0.03):
    for _ in range(n):
        QApplication.processEvents()
        time.sleep(dt)


app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump()
pw = player.player_win
info = pw.info
btn = info.btn_desktop_lyric

print("\n[A] 按钮本身", flush=True)
ck(btn.text() == "词", f"A1. 按钮文字是「词」（实际 {btn.text()!r}）")
ck(btn.isCheckable(), "A2. 是可勾选的开关（两态）")
ck(btn.width() == ip._DTL_BTN and btn.height() == ip._DTL_BTN,
   f"A3. 尺寸 = {ip._DTL_BTN}×{ip._DTL_BTN}（实际 {btn.width()}×{btn.height()}）")
ck(btn.cursor().shape() == 13 or "PointingHand" in str(btn.cursor().shape()),
   f"A4. 手型光标（实际 {btn.cursor().shape()}）")
_bx = btn.mapTo(info, QPoint(0, 0)).x()
_lx = info.lbl_file.mapTo(info, QPoint(0, 0)).x()
ck(_bx >= _lx + info.lbl_file.width(),
   f"A5. 它**在曲名显示区域右侧**（按钮 x={_bx} ≥ 曲名右缘 {_lx + info.lbl_file.width()}）")
ck(btn.parent() is not info and btn.parent() is not None,
   "A6. 它是**槽内**控件（不是散在面板上的自由控件）")

print("\n[B] 版面：两侧同步缩小 + 曲名居中 + 左侧空槽预留", flush=True)
lay = info.layout()
_m = lay.contentsMargins()
_inner_left = _m.left()
_inner_w = info.width() - _m.left() - _m.right()
_ls = info._name_slot_left
_rs = btn.parentWidget()
ck(_ls.width() == ip._DTL_SIDE and _rs.width() == ip._DTL_SIDE,
   f"B1. **两侧槽等宽**（左 {_ls.width()} / 右 {_rs.width()} = {ip._DTL_SIDE}）")
ck(info.lbl_file.width() == _inner_w - 2 * ip._DTL_SIDE,
   f"B2. 曲名区比整行**窄了两侧之和**（{info.lbl_file.width()} = {_inner_w} − 2×{ip._DTL_SIDE}）")
_center_name = _lx + info.lbl_file.width() / 2.0
_center_panel = _inner_left + _inner_w / 2.0
ck(abs(_center_name - _center_panel) <= 1.0,
   f"B3. 曲名仍然**居中**（曲名中心 {_center_name:.1f} vs 面板内区中心 {_center_panel:.1f}）")
ck(_ls.mapTo(info, QPoint(0, 0)).x() == _inner_left,
   f"B4. 左槽贴着内容区左缘（{_ls.mapTo(info, QPoint(0, 0)).x()} == {_inner_left}）")
_eq_btns = _ls.findChildren(type(btn))
ck(len(_eq_btns) == 1 and _eq_btns[0] is getattr(info, "btn_eq", None),
   f"B5. 左槽里**正好一个按钮**、且就是「EQ」（§8.128 当初留的这个槽，"
   f"§8.169 按原设想填上了：{len(_eq_btns)} 个）")

print("\n[C] 两态颜色（读 QSS + 像素复核）", flush=True)


def qss_color(dark, checked):
    """切到指定主题/勾选态，返回按钮**基础规则**（第一个 `{}` 块）里的前景色。

    注意别用"整串里找 color:"那种写法：第一条基础规则里**同时**有 `background:transparent`
    和 `color:`，会被误过滤掉（本探针第一版就这么写，读出空串）。
    """
    info.set_desktop_lyric_on(checked)
    info.set_theme(dark)
    css = btn.styleSheet()
    body = css.split("{", 1)[1].split("}", 1)[0] if "{" in css else ""
    for part in body.split(";"):
        if part.strip().startswith("color:"):
            return part.split(":", 1)[1].strip()
    return ""


def glyph_lum(dark, checked):
    """像素级：抓面板，取按钮区域内"离底色最远"的像素亮度（= 字的观感色）"""
    info.set_desktop_lyric_on(checked)
    info.set_theme(dark)
    pump(6)
    pm = info.grab()
    img = pm.toImage()
    dpr = pm.devicePixelRatio() or 1.0
    p = btn.mapTo(info, QPoint(0, 0))
    cnt = {}
    for y in range(p.y(), p.y() + btn.height()):
        for x in range(p.x(), p.x() + btn.width()):
            c = img.pixelColor(int(x * dpr), int(y * dpr))
            k = (c.red(), c.green(), c.blue())
            cnt[k] = cnt.get(k, 0) + 1
    bg = max(cnt, key=cnt.get)
    far = max(cnt, key=lambda k: abs(sum(k) / 3 - sum(bg) / 3))
    return round(sum(far) / 3.0, 1)


for dark in (False, True):
    tag = "暗" if dark else "亮"
    tbl = ip.InfoPanel._THEME_COLORS[dark]
    off = qss_color(dark, False)
    on = qss_color(dark, True)
    ck(off.lower() == tbl["dtl_off"].lower(),
       f"C1-{tag}. 未启用色 = 表里的 dtl_off（{off} / 期望 {tbl['dtl_off']}）")
    ck(on.lower() == tbl["dtl_on"].lower(),
       f"C2-{tag}. 启用色 = 表里的 dtl_on（{on} / 期望 {tbl['dtl_on']}）")
    ck('font-weight:bold' in btn.styleSheet().replace(" ", ""),
       f"C3-{tag}. 启用态另外加粗（两态只差字色+字重）")
    ck("background:transparent" in btn.styleSheet().replace(" ", ""),
       f"C4-{tag}. **透明底**（用户：「悬浮透明背景」）")
    ck(":hover" in btn.styleSheet(),
       f"C5-{tag}. 有悬停反馈（悬停才出一层半透明灰）")
    _lo = glyph_lum(dark, False)
    _hi = glyph_lum(dark, True)
    if dark:
        ck(_lo < _hi, f"C6-{tag}. 像素复核：未启用更暗、启用更亮（{_lo} → {_hi}）")
    else:
        ck(_lo > _hi, f"C6-{tag}. 像素复核：未启用更浅、启用更深（{_lo} → {_hi}）")
    # 复核两种状态的**差异确实存在**（否则就是"没生效"）
    ck(abs(_lo - _hi) >= 24,
       f"C7-{tag}. 两态在像素上**确实看得出区别**（差 {abs(_lo - _hi):.0f} ≥ 24）")

print("\n[D] 接线：开关 → 信号 → 应用层写配置", flush=True)
info.set_theme(False)
_seen = []
pw.request_toggle_desktop_lyric.connect(lambda on: _seen.append(bool(on)))
ck(info.desktop_lyric_on() and btn.isChecked(),
   "D0. 启动时按配置**回填为开**（配置文件里写了 desktop_lyric=true）")
btn.setChecked(False)
pump(4)
ck(_seen == [False],
   f"D1. 关掉 → 往外发一次 request_toggle_desktop_lyric(False)（实际 {_seen}）")
try:
    with open(config.AV_CONFIG_FILE_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    ck(cfg.get("desktop_lyric") is False,
       f"D2. 应用层已把 desktop_lyric=False 落盘（实际 {cfg.get('desktop_lyric')}）")
except Exception as e:  # noqa: BLE001
    ck(False, "D2. 读配置失败", str(e)[:80])

_seen.clear()
btn.setChecked(True)
pump(4)
ck(_seen == [True], f"D3. 再打开 → 发一次 True（实际 {_seen}）")

# 外部同步不得回流（否则两处互相同步会来回打架）
_seen.clear()
info.set_desktop_lyric_on(False)
pump(4)
ck(btn.isChecked() is False and _seen == [],
   f"D4. `set_desktop_lyric_on` 只同步、**不回流**（实际 {_seen}）")
info.set_desktop_lyric_on(True)
pump(2)
ck(btn.isChecked() is True, "D5. 再同步回开（外部想怎么设就怎么设）")

# 主题切换不该把开关状态弄丢
info.set_theme(True)
pump(3)
ck(btn.isChecked() is True and ip.InfoPanel._THEME_COLORS[True]["dtl_on"].lower()
   in btn.styleSheet().lower(),
   "D6. 切主题后**状态不丢**，且颜色换成该主题的 dtl_on")

print("\n[E] §8.137：「词」字号加大（锁的大小不变）", flush=True)
info.set_desktop_lyric_on(True)
info.set_theme(False)
pump(4)
_saved_css = btn.styleSheet()
ck("font-size:13px" in _saved_css.replace(" ", ""),
   "E1. QSS 里字号 = 13px（11 → 13，用户「加两个字号」）")


def _word_ink(size):
    """把字号临时改成 `size` 后，量按钮里「词」的墨迹高度（像素）。"""
    btn.setStyleSheet(_saved_css.replace("font-size:13px", f"font-size:{size}px"))
    pump(5)
    img = btn.grab().toImage()
    bg = img.pixelColor(2, 2)
    y0, y1 = img.height(), -1
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            d = (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                 + abs(c.blue() - bg.blue()) + abs(c.alpha() - bg.alpha()))
            if d > 30:
                y0, y1 = min(y0, y), max(y1, y)
    return 0 if y1 < 0 else (y1 - y0 + 1)


_h11 = _word_ink(11)
_h13 = _word_ink(13)
btn.setStyleSheet(_saved_css)
pump(3)
ck(_h13 > _h11,
   f"E2. **像素复核：字号真的作用到渲染**（13px 的墨迹比 11px 高：{_h11} → {_h13}）"
   " —— 只改字符串不算数")

player.set_desktop_lyric_lock(True)
pump(4)
_pm_src = getattr(info, "_dtl_lock_icon", None)
if _pm_src is None:
    print("  SKIP  E3~E5：「词」按钮的淡锁覆盖层已移除（无 _dtl_lock_icon）", flush=True)
    _pm, _has = None, False
else:
    _pm = _pm_src.pixmap()
    _has = _pm is not None and not _pm.isNull()
    ck(_has and max(_pm.width(), _pm.height()) == ip._DTL_BTN,
       f"E3. 淡锁尺寸**没变**（仍是 _DTL_BTN={ip._DTL_BTN} 见方，"
       f"实际 {_pm.width() if _has else -1}×{_pm.height() if _has else -1}）")
    ck(abs(ip._DTL_LOCK_ALPHA - 0.30) < 0.001, "E4. 锁的透明度仍是 30%")
    ck(bool(_has) and _h13 >= 0.30 * max(_pm.height(), 1),
       f"E5. 字高 {_h13} 不低于锁高 {_pm.height() if _has else 0} 的 30%"
       "（下界，防被锁彻底盖住）。⚠ 离屏字体库是空的，字比真机小，观感以真机为准")
player.set_desktop_lyric_lock(False)
pump(3)

# =====================================================================================
# §8.149（用户第 3 轮）三条新逻辑：
#   1) 主窗歌词区也做**逐字填充**（与桌面歌词共用 core/lyrics.py 那份数学）
#   2) 主窗歌词区**右键菜单** = 桌面歌词快捷操作
#   3) 菜单项一路传到组合根 → 落到桌面歌词窗的 `nudge_*()` 上
# =====================================================================================
print("\n[F] §8.149 主窗歌词区：**逐字填充**", flush=True)
from PySide6.QtGui import QColor  # noqa: E402

lyr = info.lyric
info.set_theme(False)
pump(3)
_tbl = ip.InfoPanel._THEME_COLORS[False]
# ⚠ 先停掉主窗那条 200ms 的 `_refresh` —— 它每拍都会 `set_lyric_position(engine.position())`，
# 而引擎在这儿一直停在 0，会把我们刚设的进度**回灌成 0**（本探针第一版就栽在这，F6 两次
# 抓图一模一样）。收尾处再恢复。
_timer_was = pw._timer.isActive()
pw._timer.stop()

# --- 真逐字：4 个字、每 2 个字一个时间片（0~1000 / 1000~2000）---
lyr.set_lines([(0, "abcd"), (4000, "efgh")],
              chars=[(0, "abcd", [(0, 1000, "ab"), (1000, 1000, "cd")])])
lyr.set_position(500)
ck(abs(lyr.karaoke_fraction() - 0.25) < 0.002 and lyr.current_index() == 0,
   f"F1. **真逐字**：4 字唱完 1 字 = 0.25（实际 {lyr.karaoke_fraction():.3f}）")
lyr.set_position(1000)
ck(abs(lyr.karaoke_fraction() - 0.50) < 0.002,
   f"F2. 唱到第 2 个字 → 0.50（实际 {lyr.karaoke_fraction():.3f}）")
lyr.set_position(2100)
ck(abs(lyr.karaoke_fraction() - 1.0) < 0.002,
   f"F3. 这一句唱完 → 1.0（实际 {lyr.karaoke_fraction():.3f}）")

# --- 没有逐字时间戳 → 按"本句 → 下一句"估算（与桌面歌词同一份实现）---
lyr.set_lines([(0, "abcdefgh"), (4000, "x")])
lyr.set_position(1000)
ck(abs(lyr.karaoke_fraction() - 0.25) < 0.002,
   f"F4. **无逐字数据**时按跨度估算（1000 / 4000 = 0.25，实际 {lyr.karaoke_fraction():.3f}）")

# --- 夹了过门的那句：§8.146 的**估算封顶**在主窗同样生效（不会慢慢爬 10 秒）---
#     2 个字、跨度 10000ms → 封顶 = max(2000, 每字中位数 1200 × 2 × 1.1) = 2640ms
lyr.set_lines([(0, "ab"), (10000, "cd")])
lyr.set_position(1000)
_f_lo = lyr.karaoke_fraction()
lyr.set_position(2640)
_f_hi = lyr.karaoke_fraction()
ck(_f_lo < 0.5 and _f_hi >= 0.99,
   f"F5. §8.146 的**估算封顶**在主窗也生效（1000ms→{_f_lo:.2f}、2640ms→{_f_hi:.2f}）")


def _count_near(color_hex, tol=42):
    """整行歌里"接近 `color_hex`"的像素数 —— 用来判两遍画法（未唱一遍 + 已唱一遍）真的画了。

    因为 `lyric_cur`(#1f4f7a) 与 `lyric_next`(#8a8a90) 的**红通道差 107**，远超 tol，
    一个像素不可能同时算进两边，计数不会互相污染。
    """
    img = lyr.grab().toImage()
    tgt = QColor(color_hex)
    n = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if (abs(c.red() - tgt.red()) <= tol and abs(c.green() - tgt.green()) <= tol
                    and abs(c.blue() - tgt.blue()) <= tol):
                n += 1
    return n


lyr.set_lines([(0, "已唱的部分会变成另一种颜色"), (8000, "x")])
lyr.set_position(0)
pump(2)
_p0, _u0 = _count_near(_tbl["lyric_cur"]), _count_near(_tbl["lyric_next"])
# `grab()` 是**同步**渲染（直接走 paintEvent），所以这里不用 `pump` —— 免得又被定时器回灌
lyr.set_position(7999)
_p1, _u1 = _count_near(_tbl["lyric_cur"]), _count_near(_tbl["lyric_next"])
ck(_p0 == 0 and _p1 > 0 and _u0 > 0,
   "F6. **像素复核**：进度 0 时整行是「未唱色」、唱满时整行是「已唱色」"
   f"（已唱像素 {_p0}→{_p1}，未唱像素 {_u0}→{_u1}）")
ck(lyr.karaoke_fraction() > 0.99,
   f"F6b. 抓图时进度**没被定时器回灌**（仍 {lyr.karaoke_fraction():.4f}）")

print("\n[G] §8.149 歌词区**右键菜单**（内容 = 桌面歌词快捷操作）", flush=True)
from PySide6.QtCore import Qt  # noqa: E402

ck(lyr.contextMenuPolicy() == Qt.CustomContextMenu,
   f"G1. 歌词区挂上了 `CustomContextMenu` 策略（实际 {lyr.contextMenuPolicy()}）")

_EXPECT_MENU = ["开启桌面歌词", "置顶", "锁定",
                "歌词提前0.5秒", "歌词延迟0.5秒",
                "减小字体", "增大字体",
                "减小歌词亮度", "增大歌词亮度"]
_EXPECT_IDS = ["toggle", "topmost", "lock",
               "offset_advance", "offset_delay",
               "font_down", "font_up",
               "bright_down", "bright_up"]

info.set_desktop_lyric_on(False)
info.set_desktop_lyric_locked(False)
info.set_desktop_lyric_topmost(False)
_menu, _acts = info.lyric_menu()
_got = [a.text() for a in _acts]
ck(_got == _EXPECT_MENU, f"G2. 9 个菜单项文案（全关态，用户给的那四组），实际 {_got}")
_ids = [str(a.data()) for a in _acts]
ck(_ids == _EXPECT_IDS, f"G3. 9 个动作 id 与文案一一对应，实际 {_ids}")
ck(sum(1 for a in _menu.actions() if a.isSeparator()) == 3,
   "G4. 恰好三处分隔线（用户原文里那三条竖线）")
ck(bool(_menu.styleSheet()), "G5. 菜单套了主题 QSS（`QMenu` 是独立弹出层，不继承窗口样式）")

info.set_desktop_lyric_on(True)
info.set_desktop_lyric_locked(True)
info.set_desktop_lyric_topmost(True)
_menu2, _acts2 = info.lyric_menu()
_got2 = [a.text() for a in _acts2][:3]
ck(_got2 == ["关闭桌面歌词", "取消置顶", "取消锁定"],
   f"G6. 三处开关的文案随状态**反转**，实际 {_got2}")
for _m in (_menu, _menu2):
    try:
        _m.deleteLater()
    except Exception:  # noqa: BLE001
        pass

print("\n[H] §8.149 菜单 → 组合根 → 桌面歌词窗（`nudge_*`）", flush=True)
info.set_desktop_lyric_on(False)
info.set_desktop_lyric_locked(False)
info.set_desktop_lyric_topmost(False)
pump(3)

info.desktop_lyric_action.emit("toggle")          # == 点「开启桌面歌词」
pump(8)
ck(pw.desktop_lyric_on() and player._dl is not None and player._dl.isVisible(),
   "H1. 「开启桌面歌词」真的把桌面歌词窗开出来了")
_dlw = player._dl

_f0 = _dlw.canvas.font_size
info.desktop_lyric_action.emit("font_up")
pump(4)
_f1 = _dlw.canvas.font_size
info.desktop_lyric_action.emit("font_down")
pump(4)
ck(_f1 == _f0 + 2 and _dlw.canvas.font_size == _f0,
   f"H2. 「增大字体 / 减小字体」（{_f0} → {_f1} → {_dlw.canvas.font_size}）")

_o0 = _dlw.canvas.opacity
info.desktop_lyric_action.emit("bright_down")
pump(4)
_o1 = _dlw.canvas.opacity
ck(_o1 == max(10, _o0 - 6), f"H3. 「减小歌词亮度」（{_o0} → {_o1}）")
info.desktop_lyric_action.emit("bright_up")
pump(4)

info.desktop_lyric_action.emit("offset_advance")
pump(4)
ck(_dlw.canvas.offset_ms == 500, f"H4. 「歌词提前0.5秒」→ +500（实际 {_dlw.canvas.offset_ms}）")
info.desktop_lyric_action.emit("offset_delay")
info.desktop_lyric_action.emit("offset_delay")
pump(4)
ck(_dlw.canvas.offset_ms == -500, f"H5. 再延迟两次 → −500（实际 {_dlw.canvas.offset_ms}）")

_top0 = _dlw.is_topmost()
info.desktop_lyric_action.emit("topmost")
pump(4)
ck(_dlw.is_topmost() != _top0 and pw.desktop_lyric_topmost() == _dlw.is_topmost(),
   f"H6. 「置顶」翻转（{_top0} → {_dlw.is_topmost()}）且主窗菜单文案已同步")

info.desktop_lyric_action.emit("lock")
pump(4)
ck(pw.desktop_lyric_locked(), "H7. 「锁定」→ 主窗记录已锁定")

info.desktop_lyric_action.emit("toggle")
pump(8)
ck(not pw.desktop_lyric_on(), "H8. 「关闭桌面歌词」把总开关关掉了")
ck(pw.desktop_lyric_topmost() == _dlw.is_topmost(),
   "H9. 窗口**复用**（关掉不销毁）：置顶态仍在，菜单文案跟着它")

if _timer_was:                                    # 还原我们在 [F] 里停掉的主窗刷新定时器
    pw._timer.start()

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
player.quit()
os._exit(0 if not FAIL else 1)
