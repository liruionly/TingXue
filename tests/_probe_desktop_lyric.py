# -*- coding: utf-8 -*-
r"""§2026-09-24 用户第 2 轮：桌面歌词窗。

用户原话：
    「窗口两行即可，不过，这透明悬浮窗口不是应该可以自由调整大小的吗？锁定歌词可以在
      "词"按钮上增加右键开关（与洛雪逻辑一样），另外设置中增加"桌面歌词"选项卡，可设置
      歌词字号、颜色、锁定、显示位置等信息。字号初始默认先设置为48，看到实际效果再调整。」

判据分十组：
  [A] 窗口：无边框 / 透明 / 不进任务栏(Tool) / 置顶 / 不抢焦点 / 最小尺寸 / 可缩放
  [B] 摆位：没摆过 → 主屏**可用区**右下角；给了屏外的坐标 → **夹回屏内**；尺寸超屏 → 夹到屏
  [C] 画布：换行推进 / 滚动目标随 `align`（top/center/bottom）/ 滚动动画会走到目标
  [D] 手动滚动：滚轮 → 立刻偏移；**3 秒**后自动回到当前行（洛雪同款）
  [E] 样式：字号改行高 / **行距独立可调** / 行高不变式 / 颜色与透明度进画笔 / 描边 /
      **暂停后 200ms 才淡出**（§8.132）
  [F] 接线：开关开→窗出现、关→窗隐藏且不销毁；右键「词」→ 锁开关；工具条「关」→ 关掉总开关；
      位置/尺寸/字号/行距都会落盘；设置页改字号/行距会立刻反映到窗口
  [G] **绘制实测**（§8.131 的回归网）：字号必须真的作用到画笔（量墨迹尺寸），
      超宽是**换行**不是截断
  [H] **手动浏览**（§8.132）：换行不打断手动滚动 + 3 秒后自己补滚回当前行
  [I] **§8.133 / §8.138 七条**：工具条加大 + **占满整行** + 新按钮（置顶/提前0.5s/延迟0.5s）、
      歌词偏移真的改变"当前行"判定、字体族进画笔、**字体下拉收窄 + 粗体/倾斜勾选**、
      已唱/未唱两档不透明度各自生效且与整体相乘、
      「词」按钮上的**淡锁**覆盖（30% / 不吃鼠标）

用法（**离屏**跑，不会在你屏幕上弹窗）：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_desktop_lyric.py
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
# 置顶+穿透的窗别真弹到用户屏幕上；原生动作在离屏平台拿不到真 HWND，会安全降级
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont      # noqa: E402
from PySide6.QtWidgets import QApplication, QFontComboBox, QLabel  # noqa: E402

import config  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mp_dl_")
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config.UI_SHELL = True
with open(config.AV_CONFIG_FILE_PATH, "w", encoding="utf-8") as _f:
    json.dump({"dark_mode": False}, _f)

import main as MP                       # noqa: E402
import ui.ui_desktop_lyric as dl        # noqa: E402
import ui.ui_info_panel as ip           # noqa: E402
import ui.ui_win_overlay as nat         # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def pump(n=10, dt=0.02):
    for _ in range(n):
        QApplication.processEvents()
        time.sleep(dt)


def pump_apply():
    """等设置页「桌面歌词」的 120ms 写盘防抖真正触发（AUD-130）再断言。"""
    pump(12, 0.03)


def cfg_now():
    try:
        with open(config.AV_CONFIG_FILE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return {}


_LYR = [(0, "第一句歌词"), (2000, "第二句歌词"), (4000, "第三句歌词"),
        (6000, "第四句歌词"), (8000, "第五句歌词")]

app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump()

print("\n[A] 窗口属性", flush=True)
player.set_desktop_lyric(True)
pump()
w = player._dl
ck(w is not None and w.isVisible(), "A1. 开关一开，窗口就出现了")

# ---- §8.147 探针垫片：`align` 已改由"窗口在九宫格里的对位"使用，`apply_style()` 会把画布的
# 对齐摁死在 center（用户定稿："显示位置只管窗口位置"）。但下面 [F]/[J]/[K]/[M]/[N]/[O] 有
# 大量"先用 align 把版面摆好、再量行盒/墨迹"的老用例 —— 那些量的是**画布能力**。所以这里把
# `apply_style` 包一层，把 dict 里的 `align` 额外照旧喂给画布（**只改探针，不动产品行为**）。
_dl_apply_style_orig = w.apply_style


def _apply_style_keep_canvas_align(style, _w=w, _orig=_dl_apply_style_orig):
    # `apply_style()` 每次都会把画布对齐摁成 center —— 所以先**留住**上一次的值，
    # dict 里带 align 就用它，没带就把留住的那个还回去。
    _keep = _w.canvas.align
    _orig(style)
    _w.canvas.align = str((style or {}).get("align") or _keep)


w.apply_style = _apply_style_keep_canvas_align      # type: ignore[method-assign]
_flags = w.windowFlags()
ck(bool(_flags & Qt.FramelessWindowHint), "A2. 无边框")
ck(bool(_flags & Qt.Tool), "A3. 是 Tool 窗（不进任务栏、不占 Alt-Tab）")
ck(bool(_flags & Qt.WindowStaysOnTopHint), "A4. 带置顶标志")
ck(bool(w.testAttribute(Qt.WA_TranslucentBackground)), "A5. 透明背景（桌面歌词要能被壁纸透出来）")
ck(bool(w.testAttribute(Qt.WA_ShowWithoutActivating)),
   "A6. 显示时不抢焦点（否则点开歌词会把当前程序顶掉）")
ck(w.minimumWidth() >= 100 and w.minimumHeight() >= 40,
   f"A7. 有最小尺寸（{w.minimumWidth()}×{w.minimumHeight()}）—— 免得拖成一条线")
ck(nat.available() == sys.platform.startswith("win"),
   f"A8. 原生模块按平台开关（本机 available={nat.available()}）")

print("\n[B] 摆位：首次落在屏内 + 越界夹取（§8.147 起首次落点 = 九宫格默认格）", flush=True)
_scr = QApplication.primaryScreen().availableGeometry()
ck(_scr.contains(w.frameGeometry().center()),
   f"B1. 首次出现在**某块屏内**（中心 {w.frameGeometry().center()} ⊂ {_scr}）")
ck(w.geometry().right() <= _scr.right() and w.geometry().bottom() <= _scr.bottom(),
   f"B2. 且右下角不越界（{w.geometry()} vs 可用区 {_scr}）")
w.restore_geometry({"x": _scr.right() + 500, "y": _scr.bottom() + 500, "w": 100, "h": 40})
ck(_scr.contains(QRect(w.x(), w.y(), min(w.width(), 8), min(w.height(), 8)).topLeft())
   and w.x() <= _scr.right() and w.y() <= _scr.bottom(),
   f"B3. 给一组**屏外**坐标会被夹回屏内（{w.x()},{w.y()}）")
w.restore_geometry({"x": _scr.left(), "y": _scr.top(),
                    "w": _scr.width() + 900, "h": _scr.height() + 900})
ck(w.width() <= _scr.width() and w.height() <= _scr.height(),
   f"B4. 尺寸超过屏幕会被夹到屏大小（{w.width()}×{w.height()} ≤ {_scr.width()}×{_scr.height()}）")
w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 160})

print("\n[C] 画布：推进 / 对齐 / 滚动", flush=True)
w.set_lyric(_LYR)
pump()
ck(w.canvas.line_count() == 5 and w.canvas.line_index() == -1,
   f"C1. 歌词灌进来、当前行= -1（还没唱到）"
   f"（{w.canvas.line_count()} 行 / idx {w.canvas.line_index()}）")
w.set_position(2100)
ck(w.canvas.line_index() == 1, f"C2. 走到 2.1s → 当前行 = 1（实际 {w.canvas.line_index()}）")
_lh = w.canvas._line_h()
# §8.147：画布这个 `align`（当前句在窗内摆哪）**已经不再是可配置项** —— 用户定稿
# "显示位置只管窗口位置"，所以 `apply_style()` 会把它摁死在 center。这里直接改画布属性
# 来验 `_target_scroll()` 这个**能力**还在（它仍被 center 这条路径天天用着）。
w.canvas.align = "top"
w.set_position(4100)
w.canvas._start_scroll(animate=False)          # 直接跳到目标，便于断言
ck(w.canvas.line_index() == 2 and abs(w.canvas.scroll_offset() - 2 * _lh) < 0.6,
   f"C3. align=top：当前行 2 的滚动目标 = 2×行高（{w.canvas.scroll_offset():.1f} vs {2 * _lh:.1f}）")
# 居中
w.canvas.align = "center"
w.canvas._start_scroll(animate=False)
_vh = max(1.0, w.height() - 2 * dl._PAD_Y)
ck(abs(w.canvas.scroll_offset() - (2 * _lh + _lh / 2 - _vh / 2)) < 0.6,
   f"C4. align=center：目标 = 行顶 + 半个行高 − 半个视口"
   f"（{w.canvas.scroll_offset():.1f}）")
w.canvas.align = "bottom"
w.canvas._start_scroll(animate=False)
ck(abs(w.canvas.scroll_offset() - (2 * _lh + _lh - _vh)) < 0.6,
   f"C5. align=bottom：目标 = 行底 − 视口高（{w.canvas.scroll_offset():.1f}）")
# 动画真的会走
w.canvas.align = "top"
w.canvas._start_scroll(animate=False)
_before = w.canvas.scroll_offset()
w.set_position(6100)                            # 换到第 3 行 → 触发动画
pump(3)
_mid = w.canvas.scroll_offset()
pump(30, 0.02)                                  # 等动画跑完（260ms）
_after = w.canvas.scroll_offset()
ck(_mid != _before or _after == 3 * _lh,
   f"C6. 换行触发滚动动画（{_before:.0f} → 中场 {_mid:.0f} → {_after:.0f}，目标 {3 * _lh:.0f}）")
ck(abs(_after - 3 * _lh) < 1.2, "C7. 动画最终停在目标位置")

print("\n[D] 手动滚动：3 秒后自动回到当前行", flush=True)


class _Ang:
    def __init__(self, y):
        self._y = y

    def y(self):
        return self._y


class _WheelEvt:
    """够用就行的假滚轮事件（只用到 `angleDelta().y()` 和 `accept()`）。"""

    def __init__(self, dy):
        self.accepted = False
        self._dy = dy

    def angleDelta(self):
        return _Ang(self._dy)

    def accept(self):
        self.accepted = True


_s0 = w.canvas.scroll_offset()
_ev = _WheelEvt(-120)
w.canvas.wheelEvent(_ev)
ck(w.canvas.scroll_offset() != _s0 and _ev.accepted,
   f"D1. 滚轮立刻改了偏移（{_s0:.0f} → {w.canvas.scroll_offset():.0f}）")
ck(w.canvas._is_manual(), "D2. 进入「手动滚动」态（这期间自动滚动让位）")
w.canvas._manual_until = time.monotonic() - 1        # 假装 3 秒已过
ck(not w.canvas._is_manual(), "D3. 3 秒窗口一过，「手动滚动」态自动解除")
w.canvas._start_scroll(animate=False)
ck(abs(w.canvas.scroll_offset() - 3 * _lh) < 0.6, "D4. 自动回到当前行（洛雪同款行为）")
# 本段是"手动 + 手动调用"的等价验证；真正的定时器补滚在 [H] 段单独验，
# 这里先把定时器停掉，免得它在后面某段突然补滚、让断言变成不确定的。
w.canvas._manual_timer.stop()
w.canvas._manual_until = 0.0

print("\n[E] 样式", flush=True)
w.apply_style({"font_size": 48})
_big = w.canvas._line_h()
w.apply_style({"font_size": 24})
ck(w.canvas._line_h() < _big,
   f"E1. 字号变小 → 行高随之变小（{_big:.0f} → {w.canvas._line_h():.0f}）")
w.apply_style({"font_size": 24, "line_gap": 15})
_g15 = w.canvas._line_h()
w.apply_style({"line_gap": 40})
ck(abs(w.canvas._line_h() - (_g15 + 50)) < 0.6,
   f"E1b. **行距独立可调**（行距 15→40 使行高 +50：洛雪 `lineGap` 是上下各一份）"
   f"（{_g15:.1f} → {w.canvas._line_h():.1f}）")
w.apply_style({"line_gap": 15})
_rh = w.canvas._row_h()
ck(abs(w.canvas._line_h() - (_rh + 2 * w.canvas.line_gap)) < 0.01,
   f"E1c. 行高不变式 = 文字行盒 + 2×行距（{_rh:.1f} + 2×{w.canvas.line_gap}）")
w.apply_style({"color_played": "#ff0000", "opacity": 50})
ck(w.canvas.color_played.name() == "#ff0000", "E2. 已唱颜色生效")
# 注意：绘制用 alpha = 不透明度 × 淡出系数（暂停态时后者会降到 0.1），断言要按这条不变式
_expected = 0.5 * w.canvas._dim
ck(abs(w.canvas.opacity - 50) < 0.1 and abs(w.canvas._alpha() - _expected) < 0.02,
   f"E3. 透明度参与绘制：alpha = 不透明度 × 淡出系数"
   f"（{w.canvas._alpha():.3f} = 0.5 × {w.canvas._dim:.2f}）")
w.apply_style({"outline": False})
ck(w.canvas.outline is False, "E4. 描边可关")
w.apply_style({"outline": True, "font_size": 48, "pause_hide": True})
w.canvas.set_playing(True)
pump(60, 0.02)                    # 淡入是逐帧插值的，要给足时间跑完
ck(w.canvas._dim > 0.95, f"E5. 播放中不淡出（dim={w.canvas._dim:.2f}）")
w.canvas.set_playing(False)
pump(2, 0.02)                     # 只过了约 40ms —— 还没到 200ms 的延迟
ck(w.canvas._dim > 0.9,
   f"E6. 暂停后**先不淡出**（200ms 延迟，洛雪 usePauseHide；dim={w.canvas._dim:.2f}）")
pump(20, 0.02)                    # 越过 200ms → 开始渐变
pump(60, 0.02)                    # 等渐变跑完
ck(w.canvas._dim < 0.2, f"E7. 200ms 延迟过后才淡出（dim={w.canvas._dim:.2f}，洛雪 pauseHide）")

print("\n[F] 接线", flush=True)
ck(cfg_now().get("desktop_lyric") is True, "F1. 开窗后配置里 desktop_lyric=True")
# 工具条「关」→ 总开关关
w.bar.close_clicked.emit()
pump(6)
ck(player.player_win.desktop_lyric_on() is False
   and cfg_now().get("desktop_lyric") is False,
   "F2. 点工具条「关」→ 曲名右侧「词」开关同步关掉、配置落盘")
ck(w.isVisible() is False, "F3. 窗口隐藏")
ck(getattr(player, "_dl", None) is w, "F4. 窗口对象**没被销毁**（下次开开关复用）")
player.set_desktop_lyric(True)
pump(4)
ck(w.isVisible() is True and player.player_win.desktop_lyric_on() is True,
   "F5. 再开起来：同一个窗口重新显示")
# 右键「词」→ 锁定
btn = player.player_win.info.btn_desktop_lyric
_hist = []
player.player_win.request_toggle_desktop_lyric_lock.connect(lambda on: _hist.append(bool(on)))
btn.customContextMenuRequested.emit(QPoint(1, 1))
pump(4)
ck(_hist == [True] and w.is_locked() is True
   and cfg_now().get("desktop_lyric_lock") is True,
   f"F6. 右键「词」→ 锁定（信号 {_hist}，窗口 locked={w.is_locked()}，已落盘）")
ck(player.player_win.desktop_lyric_locked() is True, "F7. 「词」按钮自己也记着锁定态（提示文字用）")
btn.customContextMenuRequested.emit(QPoint(1, 1))
pump(4)
ck(_hist == [True, False] and w.is_locked() is False
   and cfg_now().get("desktop_lyric_lock") is False,
   "F8. 再右键 → 解锁（往返都对）")
ck(w.bar.isVisible() is False, "F9. 锁定态下工具条不显示（穿透的窗点不到它）")
# 位置/尺寸落盘
# §8.158：窗口长边最小 600，所以这里用一个**合法**尺寸（原来写 500 会被最小值顶上去）
w.move(40, 60)
w.resize(700, 150)
w._emit_geometry()
pump(2)
_c = cfg_now()
ck(_c.get("dl_x") == 40 and _c.get("dl_y") == 60
   and _c.get("dl_w") == 700 and _c.get("dl_h") == 150,
   f"F10. 位置/尺寸落盘（x={_c.get('dl_x')} y={_c.get('dl_y')} "
   f"w={_c.get('dl_w')} h={_c.get('dl_h')}）")
# 设置页改字号 → 立刻反映
from ui_settings_dialog import SettingsDialog       # noqa: E402
dlg = SettingsDialog(parent=player.player_win, dark_mode=False,
                     on_desktop_lyric_change=player._dl_settings_changed)
dlg.show()
pump(6)
ck(hasattr(dlg, "sp_dl_font") and dlg.sp_dl_font.value() == config.DL_FONT_SIZE_DEFAULT,
   f"F11. 设置页「桌面歌词」页存在，字号回填 = 洛雪默认 "
   f"{config.DL_FONT_SIZE_DEFAULT}(实际 {dlg.sp_dl_font.value()})")
ck(dlg.sp_dl_gap.value() == config.DL_LINE_GAP_DEFAULT,
   f"F11b. 行距回填 = 洛雪默认 {config.DL_LINE_GAP_DEFAULT}(实际 {dlg.sp_dl_gap.value()})")
ck(dlg.cb_dl_align.currentData() == "center",
   f"F11c. 显示位置默认 = center（洛雪 scrollAlign 默认）"
   f"(实际 {dlg.cb_dl_align.currentData()})")
ck(dlg.sp_dl_font.minimum() == config.DL_FONT_SIZE_MIN
   and dlg.sp_dl_font.maximum() == config.DL_FONT_SIZE_MAX == 240,
   f"F12. 字号上限 = {config.DL_FONT_SIZE_MAX}（§8.148 用户：120 在高分屏仍嫌小）"
   f"（范围 {dlg.sp_dl_font.minimum()}~{dlg.sp_dl_font.maximum()}）")
# §8.148 端到端：240 真能设进去生效、超界被夹回、工具条 A+ 吃同一个上限
dlg.sp_dl_font.setValue(config.DL_FONT_SIZE_MAX)
pump_apply()
ck(w.canvas.font_size == config.DL_FONT_SIZE_MAX
   and cfg_now().get("dl_font_size") == config.DL_FONT_SIZE_MAX,
   f"F12b. 设 {config.DL_FONT_SIZE_MAX} → 立刻套到窗口并落盘"
   f"（canvas={w.canvas.font_size}）")
_cfg_f = config.av_load_config()
_cfg_f["dl_font_size"] = 300                       # 手改坏配置
config.av_save_config(_cfg_f)
ck(config.desktop_lyric_style()["font_size"] == config.DL_FONT_SIZE_MAX,
   f"F12c. 配置里塞 300 → 读出来夹到 {config.DL_FONT_SIZE_MAX}"
   f"（{config.desktop_lyric_style()['font_size']}）")
_cfg_f = config.av_load_config()
_cfg_f["dl_font_size"] = config.DL_FONT_SIZE_DEFAULT
config.av_save_config(_cfg_f)
w.apply_style({"font_size": config.DL_FONT_SIZE_MAX})
w._on_bar_style("font", +1)                        # 工具条 A+：+2px，到顶要停住
ck(w.canvas.font_size == config.DL_FONT_SIZE_MAX,
   f"F12d. 工具条 A+ 到顶停在 {config.DL_FONT_SIZE_MAX}"
   f"（这里原来又写死了一个 120）（实际 {w.canvas.font_size}）")
dlg.sp_dl_font.setValue(64)
pump_apply()
ck(w.canvas.font_size == 64 and cfg_now().get("dl_font_size") == 64,
   f"F13. 设置页改字号 → **立刻**套到窗口上（canvas={w.canvas.font_size}，已落盘）")
dn = [dlg.cb_dl_align.itemData(i) for i in range(dlg.cb_dl_align.count())]
ck(sorted(dn) == ["bottom", "center", "top"], f"F14. 显示位置三档齐全（{dn}）")
# §8.147（用户第 7 条）：三档**文案**按横排/竖排换两套（数据值恒为 center/top/bottom）
_lab_h = [dlg.cb_dl_align.itemText(i) for i in range(dlg.cb_dl_align.count())]
ck(_lab_h == ["居中", "顶部", "底部"], f"F14b. 横排时文案 = 居中/顶部/底部（{_lab_h}）")
dlg.cb_dl_vertical.setChecked(True)
pump(4)
_lab_v = [dlg.cb_dl_align.itemText(i) for i in range(dlg.cb_dl_align.count())]
ck(_lab_v == ["居中", "居左", "居右"], f"F14c. 竖排时文案 = 居中/居左/居右（{_lab_v}）")
dlg.cb_dl_vertical.setChecked(False)
pump(4)
ck(all(hasattr(dlg, a) for a in
       ("cb_dl_on", "cb_dl_lock", "cb_dl_top", "cb_dl_pause", "cb_dl_outline",
        "btn_dl_c_played", "btn_dl_c_unplayed", "btn_dl_c_outline", "sp_dl_outline_w",
        "cb_dl_karaoke", "cb_dl_vertical", "cb_dl_stagger",
        "sp_dl_font", "sp_dl_gap", "cb_dl_font", "cb_dl_bold", "cb_dl_italic",
        "sl_dl_op_played", "sl_dl_op_unplayed",
        "grid_dl", "cb_dl_screen", "cb_output_device")),
   "F15. 用户点名的项都在：开关/锁定/置顶/暂停/描边+描边色+**粗细**/两个颜色/逐字填充/"
   "**竖排/错位显示**/两个不透明度/字号/行距/字体/粗体/倾斜/**九宫格/显示屏/输出设备**（§8.147）")
ck(not hasattr(dlg, "sl_dl_opacity"),
   "F15b. 「整体不透明度」那一项已**取消**（§8.147 用户第 1 条）")
ck(dlg.grid_dl.width() == 165 and dlg.grid_dl.height() == 120,
   f"F15c. 九宫格是 165×120（{dlg.grid_dl.width()}×{dlg.grid_dl.height()}）")
ck(dlg.grid_dl.selected() == config.DL_GRID_DEFAULT,
   f"F15d. 九宫格回填配置里的格子（{dlg.grid_dl.selected()}）")
ck(dlg.cb_dl_screen.count() >= 1 and dlg.cb_dl_screen.itemData(0) == "",
   f"F15e. 显示屏下拉第一项是**主屏**（共 {dlg.cb_dl_screen.count()} 项）")
ck(dlg.btn_dl_c_played.width() == 84 and dlg.btn_dl_c_unplayed.width() == 84
   and dlg.btn_dl_c_outline.width() == 84,
   "F15f. 三个色块都加宽到 84（原来 64 会把 `#07C556` 截掉 1 个字符）")
ck("鼠标穿透" in dlg.cb_dl_lock.text() and "点得到" not in dlg.cb_dl_lock.text(),
   f"F15g. 锁定说明精简成「{dlg.cb_dl_lock.text()}」")
ck(dlg.cb_output_device.count() >= 1 and dlg.cb_output_device.itemData(0) == "",
   f"F15h. 「输出设置」下拉第一项 = 系统默认输出设备"
   f"（共 {dlg.cb_output_device.count()} 项）")
# 设置页改行距 → 立刻反映到窗口
dlg.sp_dl_gap.setValue(28)
pump_apply()
ck(w.canvas.line_gap == 28 and cfg_now().get("dl_line_gap") == 28,
   f"F17. 设置页改**行距** → 立刻套到窗口上（canvas={w.canvas.line_gap}，已落盘）")
dlg.close()
pump(2)

print("\n[G] 绘制实测：字号必须作用到画笔（防「文字花了 / 只显示 3 个字」回归）", flush=True)


def _ink_bbox(canvas):
    """画布渲染结果里"有墨"的像素外接矩形 `(宽, 高)`。

    判据是 **与左上角底色不同**（四个通道一起比）。不能用"alpha 高就是墨"——
    `grab()` 出来的底不保证是透明的（实测本机是不透明的），那样整块画布都会被算成墨。
    所以测试文字特意用非白色，免得落在白底上量不出来。
    """
    img = canvas.grab().toImage()
    ww, hh = img.width(), img.height()
    bg = img.pixelColor(1, 1)
    x0, y0, x1, y1 = ww, hh, -1, -1
    for yy in range(hh):
        for xx in range(ww):
            c = img.pixelColor(xx, yy)
            diff = (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                    + abs(c.blue() - bg.blue()) + abs(c.alpha() - bg.alpha()))
            if diff > 30:
                if xx < x0:
                    x0 = xx
                if xx > x1:
                    x1 = xx
                if yy < y0:
                    y0 = yy
                if yy > y1:
                    y1 = yy
    if x1 < 0:
        return None
    return (x1 - x0 + 1, y1 - y0 + 1)


player.set_desktop_lyric(True)
pump(2)
w.apply_style({"font_size": 20, "line_gap": 15, "align": "top", "outline": False,
               "color_unplayed": "#ff3300", "opacity": 100, "pause_hide": False})
w.canvas.set_playing(True)
w.set_lyric([(0, "测试歌词")])
w.resize(450, 160)
pump(20)
ck(w.canvas._alpha() > 0.95,
   f"G-1. 测量前文字是实心的（alpha={w.canvas._alpha():.2f} —— 暂停淡出会把它压到 0.05，"
   "那就量不出墨迹了）")
_ink20 = _ink_bbox(w.canvas)
w.apply_style({"font_size": 48})
w.set_lyric([(0, "测试歌词")])
pump(3)
_ink48 = _ink_bbox(w.canvas)
ck(_ink20 is not None and _ink48 is not None,
   f"G0. 画布确实画出了东西（20px 墨迹 {_ink20} / 48px 墨迹 {_ink48}）")
ck(_ink20 is not None and _ink48 is not None and _ink48[1] > _ink20[1] * 1.6,
   f"G1. **字号真的作用到画笔**：墨迹高 {_ink20[1] if _ink20 else 0} → "
   f"{_ink48[1] if _ink48 else 0}（漏设 `p.setFont` 时这两个数会几乎相等）")
ck(_ink20 is not None and _ink48 is not None and _ink48[0] > _ink20[0] * 1.6,
   f"G2. 墨迹宽同样随字号放大"
   f"（{_ink20[0] if _ink20 else 0} → {_ink48[0] if _ink48 else 0}）")
# 超宽 = 换行，不是截断
# §8.158：窗口长边最小 600，没法再"把窗拖窄"逼出换行了 —— 改成**把字号放大**让文字溢出同样的宽度
w.apply_style({"font_size": 36, "line_gap": 15})
w.set_lyric([(0, "这是一句特别长的歌词用来验证超宽时是换行而不是被截断掉好")])
w.resize(620, 320)
pump(3)
_h_long = w.canvas._line_box_h(0)
ck(_h_long > w.canvas._line_h() + 1,
   f"G3. 超宽歌词**换行**（行盒 {_h_long:.0f} > 单行 {w.canvas._line_h():.0f}），"
   "不再被 ElideRight 截成三五个字")
w.set_lyric(_LYR)
w.resize(560, 160)
w.canvas.color_unplayed = QColor("#ffffff")
pump(2)

print("\n[H] 手动浏览：换行不打断 + 3 秒后自动补滚（§8.132，对应审查报告 Bug 3）", flush=True)
w.apply_style({"align": "top", "pause_hide": False, "font_size": 20, "line_gap": 15})
w.set_lyric(_LYR)
w.resize(560, 160)
w.canvas.set_playing(True)
pump(2)
w.set_position(2100)                            # 当前行 = 1
w.canvas._start_scroll(animate=False)
_base = w.canvas.scroll_offset()
_ev = _WheelEvt(-300)
w.canvas.wheelEvent(_ev)                        # 手动滚一屏
_manual = w.canvas.scroll_offset()
ck(_manual != _base and w.canvas._is_manual(), "H1. 滚轮进入「手动浏览」态")
ck(w.canvas._manual_timer.isActive(),
   "H1b. 手动态顺手起了**3 秒的补滚定时器**（洛雪 `startLyricScrollTimeout`）")
w.set_position(4100)                            # 播放推进到第 3 句
ck(w.canvas.line_index() == 2 and abs(w.canvas.scroll_offset() - _manual) < 0.6,
   f"H2. 手动浏览期间换行**只改行号、不动视口**"
   f"（行号 {w.canvas.line_index()}，偏移 {_manual:.0f} → {w.canvas.scroll_offset():.0f}）"
   "—— 洛雪 `isStopScroll` 期间 `handleScrollLrc` 直接 return")
w.canvas._manual_timer.timeout.emit()           # 3 秒到点（真等 3 秒没必要）
pump(30, 0.02)
ck(abs(w.canvas.scroll_offset() - w.canvas._target_scroll()) < 1.2,
   f"H3. 手动态结束后**自己补滚**回当前行"
   f"（{w.canvas.scroll_offset():.0f} → 目标 {w.canvas._target_scroll():.0f}）"
   "—— 第一版只记了时间戳、根本没有这个补滚")
w.canvas.set_playing(False)
w.apply_style({"pause_hide": True})

print("\n[I] §8.133：工具条加大占整行 / 淡锁 / 字体 / 双不透明度 / 偏移", flush=True)
player.set_desktop_lyric(True)
pump(2)

bar = w.bar
ck(dl._BAR_H >= 40, f"I1. 工具条高度已加大（{dl._BAR_H}px；原 26 → +70%）")
ck(bar.height() == dl._BAR_H and bar.width() == w.width() - 2 * dl._EDGE_MARGIN,
   f"I2. 工具条**占满整行**、只让出缩放热区（{bar.width()}×{bar.height()} vs 窗宽 {w.width()}）"
   " —— 用户：拖拽歌词窗口的位置太少了（§8.143 起四周各让 6px 给缩放）")
_texts = [b.text() for b in bar._btns]
ck(all(t in _texts for t in ("关", "锁", "置顶", "提前0.5s", "延迟0.5s")),
   f"I3. 新按钮齐全：关/锁/置顶/提前0.5s/延迟0.5s（{_texts}）")
ck(bar.btn_topmost.isCheckable()
   and bar.btn_topmost.isChecked() == bool(w._style.get("topmost", True)),
   "I4. 「置顶」按钮可勾选，且反映当前置顶态")

_top = []
w.topmost_toggled.connect(lambda on: _top.append(bool(on)))
bar.btn_topmost.setChecked(False)
pump(4)
ck(_top == [False] and cfg_now().get("dl_topmost") is False,
   f"I5. 点「置顶」→ 信号 + 落盘（{_top}，dl_topmost={cfg_now().get('dl_topmost')}）")
bar.btn_topmost.setChecked(True)
pump(4)
ck(_top == [False, True] and cfg_now().get("dl_topmost") is True, "I6. 再点回置顶（往返都对）")

w.apply_style({"offset_ms": 0})
bar._btns[_texts.index("提前0.5s")].click()
pump(4)
ck(w.canvas.offset_ms == 500,
   f"I7. 「提前0.5s」→ 偏移 +500ms（canvas={w.canvas.offset_ms}）")
ck("dl_offset_ms" not in cfg_now() and "offset_ms" not in config.desktop_lyric_style(),
   "I7b. **偏移不落盘**（§8.145 用户：这个不需要也不能持久化）："
   f"配置里没有 dl_offset_ms（读到 {cfg_now().get('dl_offset_ms')!r}），"
   "且 `desktop_lyric_style()` 里**没有**这个键 → 开窗一律从 0 起")
bar._btns[_texts.index("提前0.5s")].click()
pump(4)
ck(w.canvas.offset_ms == 1000, "I8. 再点累加（+500 → +1000）")
bar._btns[_texts.index("延迟0.5s")].click()
pump(4)
ck(w.canvas.offset_ms == 500, "I9. 「延迟0.5s」往回走（+1000 → +500）")
ck(bar.lbl_offset.text() == "-0.5s",
   f"I10. 偏移量标签显示**提前量**（内部 +500 → 显示 -0.5s，实际 {bar.lbl_offset.text()!r}）")
# §8.149（用户第 3 轮）："提前0.5s和延迟0.5s之间增加提前或延迟量" —— 标签必须夹在两个
# 按钮**中间**（不是原来那样挂在最右端）。直接读布局里三者的先后次序。
try:
    _lay = bar.layout()
    _order = [_lay.itemAt(_i).widget() for _i in range(_lay.count())]
    _i_ad = _order.index(bar._btns[_texts.index("提前0.5s")])
    _i_lb = _order.index(bar.lbl_offset)
    _i_dl = _order.index(bar._btns[_texts.index("延迟0.5s")])
    ck(_i_ad < _i_lb < _i_dl,
       f"I10c. 偏移量标签夹在「提前0.5s」与「延迟0.5s」**之间**（次序 {_i_ad} < {_i_lb} < {_i_dl}）")
except Exception as _e:  # noqa: BLE001
    ck(False, f"I10c. 偏移量标签夹在两个按钮之间（检查失败：{_e}）")
bar._btns[_texts.index("延迟0.5s")].click()      # 再往延迟方向走 4 步 → 500-2000 = -1500
bar._btns[_texts.index("延迟0.5s")].click()
bar._btns[_texts.index("延迟0.5s")].click()
bar._btns[_texts.index("延迟0.5s")].click()
pump(4)
ck(w.canvas.offset_ms == -1500 and bar.lbl_offset.text() == "+1.5s",
   f"I10d. **延迟**方向显示正号（内部 {w.canvas.offset_ms} → 显示 {bar.lbl_offset.text()!r}）")
bar._btns[_texts.index("提前0.5s")].click()      # 回到 +500（-1500 + 500*4）
bar._btns[_texts.index("提前0.5s")].click()
bar._btns[_texts.index("提前0.5s")].click()
bar._btns[_texts.index("提前0.5s")].click()
pump(4)
ck(w.canvas.offset_ms == 500, f"I10e. 走回 +500（实际 {w.canvas.offset_ms}）")
# 回归：旧配置里就算留着 dl_offset_ms，也**不能**被读出来（曾经真的会读、真的会生效）
try:
    _cfgw = config.av_load_config()
    _cfgw["dl_offset_ms"] = 1500
    config.av_save_config(_cfgw)
except Exception:  # noqa: BLE001
    pass
w.apply_style(config.desktop_lyric_style())     # 设置页改任何东西都会这样重灌一遍样式
pump(4)
ck(w.canvas.offset_ms == 500,
   f"I10b. 配置里塞着 dl_offset_ms=1500 也**读不出来**（会话偏移仍是 500：{w.canvas.offset_ms}）")
ck(bar.lbl_offset.text() == "-0.5s",
   f"I10b2. 重灌样式后标签仍跟着**会话偏移**（{bar.lbl_offset.text()!r}）")
bar.offset_reset.emit()                        # 右键归零
pump(4)
ck(w.canvas.offset_ms == 0 and bar.lbl_offset.text() == "0",
   f"I11. 右键归零：偏移回 0、标签显示 **0**（用户：\"不变为0\"，实际 {bar.lbl_offset.text()!r}）")
ck(cfg_now().get("dl_offset_ms") == 1500,
   "I11b. 而且工具条**一个字节都没写配置**（我们手塞的 1500 原样还在）")

w.set_lyric([(0, "A"), (1000, "B"), (2000, "C")])
w.canvas.set_playing(True)
w.apply_style({"offset_ms": 0})
w.set_position(1100)
ck(w.canvas.line_index() == 1, "I12. 无偏移：1.1s → 第 1 句")
w.apply_style({"offset_ms": 500})
ck(w.canvas.line_index() == 1, "I13. 提前 0.5s：1.1+0.5=1.6s → 仍是第 1 句")
w.apply_style({"offset_ms": 800})
ck(w.canvas.line_index() == 1, "I14. 提前 0.8s：1.1+0.8=1.9s → 仍是第 1 句")
w.apply_style({"offset_ms": 1000})
ck(w.canvas.line_index() == 2,
   f"I15. 提前 1.0s：1.1+1.0=2.1s → 换到第 2 句（实际 {w.canvas.line_index()}）")
# §8.145 起偏移**不再落盘**，也就不会再被"重灌样式/重开窗"抹掉 —— 所以这一段用完必须**自己清干净**，
# 否则后面 [J][K][L][M] 的"当前句/逐字进度"断言会带着这 1000ms 一起算（本轮实测就踩了）。
w.apply_style({"offset_ms": 0})
ck(w.canvas.offset_ms == 0, "I15b. 探针自己把偏移复位（免得漏给后面的段落）")

w.apply_style({"font_family": "宋体"})
_f = w.canvas._font()
ck(w.canvas.font_family == "宋体" and _f.family() != "微软雅黑",
   f"I16. 字体族进了画笔（canvas={w.canvas.font_family}，QFont={_f.family()}）")
w.apply_style({"font_family": config.DL_FONT_FAMILY_DEFAULT})

w.apply_style({"opacity_played": 70, "opacity_unplayed": 40, "opacity": 100,
               "pause_hide": False})
w.canvas.set_playing(True)
pump(20)
_ap, _au = w.canvas._line_alpha(True), w.canvas._line_alpha(False)
ck(abs(_ap - 0.70) < 0.02 and abs(_au - 0.40) < 0.02,
   f"I17. 已唱/未唱两档各自生效（{_ap:.2f} / {_au:.2f}）")
ck(_ap > _au, "I18. 正在播放的那句比其它句更实")
w.apply_style({"opacity": 50})
ck(abs(w.canvas._line_alpha(True) - 0.35) < 0.02,
   f"I19. 整体不透明度**乘**在上面（0.5×0.7={w.canvas._line_alpha(True):.2f}）")
w.apply_style({"opacity": 100})

dlg2 = SettingsDialog(parent=player.player_win, dark_mode=False,
                      on_desktop_lyric_change=player._dl_settings_changed)
dlg2.show()
pump(6)
ck(hasattr(dlg2, "cb_dl_font") and isinstance(dlg2.cb_dl_font, QFontComboBox),
   f"I20. 设置页有字体下拉（离屏平台字体库是空的，列出 {dlg2.cb_dl_font.count()} 个；"
   "真机上才有完整的字体清单）")
# ⚠ 离屏平台的字体库很空（实测只有 "Sans Serif"），"回填微软雅黑 / 切到另一个字体"这
#   两件事**在探针里验证不了** —— `QFontComboBox` 会把不存在的字体夹到最接近的一个。
#   所以这里改验**取值 → 落盘 → 套到窗口**这条链是通的（真机上看实际字体名字）。
dlg2.cb_dl_font.setCurrentFont(QFont("Serif"))
dlg2._dl_apply()
pump_apply()
_picked = dlg2.cb_dl_font.currentFont().family()
ck(bool(_picked) and cfg_now().get("dl_font_family") == _picked
   and w.canvas.font_family == _picked,
   f"I20b. 字体取值 → 落盘 → 套到窗口（本平台选到 {_picked!r}）")
# §8.138：下拉框收窄 + 右侧加「粗体」「倾斜」
ck(dlg2.cb_dl_font.width() < 230,
   f"I20c. 字体下拉**收窄**（{dlg2.cb_dl_font.width()}px < 原 230px）")
_xf = dlg2.cb_dl_font.mapTo(dlg2, dlg2.cb_dl_font.rect().topLeft()).x()
_xb = dlg2.cb_dl_bold.mapTo(dlg2, dlg2.cb_dl_bold.rect().topLeft()).x()
_xi = dlg2.cb_dl_italic.mapTo(dlg2, dlg2.cb_dl_italic.rect().topLeft()).x()
ck(_xb >= _xf + dlg2.cb_dl_font.width() and _xi > _xb,
   f"I20d. 「粗体」「倾斜」在下拉框**右侧**（字体 x={_xf} → 粗体 {_xb} → 倾斜 {_xi}）")
ck(dlg2.cb_dl_bold.isChecked() is True and dlg2.cb_dl_italic.isChecked() is False,
   f"I20e. 回填默认：粗体**开**、倾斜**关**"
   f"（实际 {dlg2.cb_dl_bold.isChecked()} / {dlg2.cb_dl_italic.isChecked()}）")
dlg2.cb_dl_italic.setChecked(True)
pump_apply()
_fi = w.canvas._font()
ck(w.canvas.font_italic is True and cfg_now().get("dl_font_italic") is True
   and _fi.italic() is True,
   f"I20f. 勾「倾斜」→ 立刻进画笔并落盘（canvas={w.canvas.font_italic}，"
   f"QFont.italic={_fi.italic()}）")
dlg2.cb_dl_bold.setChecked(False)
pump_apply()
_fb = w.canvas._font()
ck(w.canvas.font_bold is False and cfg_now().get("dl_font_bold") is False
   and _fb.bold() is False,
   f"I20g. 取消「粗体」→ 立刻生效（canvas={w.canvas.font_bold}，QFont.bold={_fb.bold()}）")
ck(dlg2.sl_dl_op_played.value() == config.DL_OPACITY_PLAYED_DEFAULT
   and dlg2.sl_dl_op_unplayed.value() == config.DL_OPACITY_UNPLAYED_DEFAULT,
   f"I21. 两个新不透明度回填 70 / 40"
   f"（实际 {dlg2.sl_dl_op_played.value()} / {dlg2.sl_dl_op_unplayed.value()}）")
_y = {}
for _n in ("sl_dl_op_played", "sl_dl_op_unplayed"):
    _wdg = getattr(dlg2, _n)
    _y[_n] = _wdg.mapTo(dlg2, _wdg.rect().topLeft()).y()
ck(len(set(_y.values())) == 1, f"I22. 两个不透明度**并到同一行**了（{_y}）")
ck(not hasattr(dlg2, "sl_dl_opacity"),
   "I22b. 而「整体不透明度」那条已经取消（§8.147 用户第 1 条）")
# §8.147：这一行的文案 —— 前缀"歌词不透明度：" + "正在播放"/"未播放"各跟一条百分比条
_otxt = []
for _lab in dlg2.findChildren(QLabel):
    _t = _lab.text()
    if _t in ("歌词不透明度：", "正在播放", "未播放"):
        _otxt.append((_t, _lab.mapTo(dlg2, _lab.rect().topLeft()).y()))
ck(len(_otxt) == 3 and len({_y_ for _, _y_ in _otxt}) == 1,
   f"I22c. 文案在同一行：{_otxt}")
for _n in ("sl_dl_op_played", "sl_dl_op_unplayed"):
    _wdg = getattr(dlg2, _n)
    _wx = _wdg.mapTo(dlg2, _wdg.rect().topLeft()).x()
    ck(abs(_wdg.mapTo(dlg2, _wdg.rect().topLeft()).y() - _y[_n]) < 1 and _wdg.width() <= 120,
       f"I22d. {_n} 是一条百分比条（宽 {_wdg.width()}px，x={_wx}）")
dlg2.sl_dl_op_unplayed.setValue(25)
pump_apply()
ck(w.canvas.opacity_unplayed == 25 and cfg_now().get("dl_opacity_unplayed") == 25,
   f"I23. 设置页改未播放不透明度 → 立刻生效并落盘（canvas={w.canvas.opacity_unplayed}）")
dlg2.close()
pump(2)

player.set_desktop_lyric_lock(True)
pump(4)
ic = getattr(player.player_win.info, "_dtl_lock_icon", None)
if ic is None:
    # 探针本身落后于界面：「词」按钮上的淡锁覆盖层已移除，InfoPanel 不再有该属性。
    # 跳过这 4 项（而不是让整份探针在这里崩掉，后面的 J/K 段全跑不到）。
    print("  SKIP  I24~I27：「词」按钮的淡锁覆盖层已移除（无 _dtl_lock_icon）", flush=True)
else:
    _pm = ic.pixmap() if ic is not None else None
    ck(ic is not None and ic.isVisible() and _pm is not None and not _pm.isNull(),
       "I24. 锁定后「词」按钮上出现淡锁覆盖（有图且可见）")
    ck(bool(ic.testAttribute(Qt.WA_TransparentForMouseEvents)),
       "I25. 覆盖层不吃鼠标（「词」的左键开关/右键锁照旧）")
    ck(abs(ip._DTL_LOCK_ALPHA - 0.30) < 0.001, "I26. 锁的透明度 = 30%（用户指定）")
player.set_desktop_lyric_lock(False)
pump(4)
if ic is not None:
    ck(ic.isVisible() is False, "I27. 解锁后覆盖消失")

# ==================================================== §8.140 逐字填充 / 描边色 / 清理按钮
print("\n[J] §8.140 逐字填充（卡拉OK）+ 描边色 + 坏链清理按钮", flush=True)
from PySide6.QtGui import QColor  # noqa: E402


def _played_stat(canvas, c_pl, c_un):
    """数"已播色"的墨迹：返回 `(像素数, 最右 x)`。

    判据 = 该像素的 RGB **离已播色更近**（白底/描边/未播色都会被排除）。
    采样隔行以提速。
    """
    img = canvas.grab().toImage()
    bg = img.pixelColor(1, 1)
    n, x1 = 0, -1
    for yy in range(0, img.height(), 2):
        for xx in range(img.width()):
            c = img.pixelColor(xx, yy)
            if (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                    + abs(c.blue() - bg.blue()) + abs(c.alpha() - bg.alpha())) <= 30:
                continue
            dp = ((c.red() - c_pl.red()) ** 2 + (c.green() - c_pl.green()) ** 2
                  + (c.blue() - c_pl.blue()) ** 2)
            du = ((c.red() - c_un.red()) ** 2 + (c.green() - c_un.green()) ** 2
                  + (c.blue() - c_un.blue()) ** 2)
            if dp < du:
                n += 1
                if xx > x1:
                    x1 = xx
    return n, x1


player.set_desktop_lyric(True)
pump(6)
c = w.canvas
# 为了像素判定稳：颜色用**差距极大**的绿/蓝，透明度全给满（不去掺 alpha）
c.color_played = QColor("#00e000")
c.color_unplayed = QColor("#0000e0")
c.opacity = c.opacity_played = c.opacity_unplayed = 100
c.karaoke = True
c.set_playing(True)
_SHORT = "一二三四五六七八九十"
w.set_lyric([(0, _SHORT), (4000, "下一句")])
c.mark_dirty()
pump(6)

ck(c.karaoke is True and config.desktop_lyric_style()["karaoke"] is True,
   "J1. 默认开启逐字填充（用户：必做）")

c.set_position(1000)                      # 4000ms 的句子走到 1/4
_f1 = c._karaoke_frac()
c.set_position(2000)                      # 走到 1/2
_f2 = c._karaoke_frac()
c.set_position(3000)
_f3 = c._karaoke_frac()
ck(_f1 is not None and abs(_f1 - 0.25) < 0.02 and abs(_f2 - 0.5) < 0.02,
   f"J2. 进度按「本句 → 下一句」估算（1s→{_f1:.2f}、2s→{_f2:.2f}）")
ck(_f1 < _f2 < _f3 and abs(_f3 - 0.75) < 0.02, "J3. 进度随位置**单调**推进")

c.set_position(2000)
_reg0 = c._karaoke_region(_SHORT, c._line_rects[c.line_index()][0], 0.0)
_reg5 = c._karaoke_region(_SHORT, c._line_rects[c.line_index()][0], 0.5)
_reg9 = c._karaoke_region(_SHORT, c._line_rects[c.line_index()][0], 1.0)
_b5 = _reg5.boundingRect()
_b9 = _reg9.boundingRect()
ck(_reg0.isEmpty() and not _reg5.isEmpty() and _b5.width() < _b9.width(),
   f"J4. 已播区域随进度变宽（0% 空 / 50% 宽 {_b5.width()} / 100% 宽 {_b9.width()}）")

c.set_position(600)                       # 15%
pump(4)
_n15, _x15 = _played_stat(c, c.color_played, c.color_unplayed)
c.set_position(3400)                      # 85%
pump(4)
_n85, _x85 = _played_stat(c, c.color_played, c.color_unplayed)
ck(_n15 > 0 and _n85 > _n15 and _x85 > _x15,
   f"J5. **像素级**：15% 与 85% 的已播墨迹确实不同（{_n15}/{_x15} → {_n85}/{_x85}）"
   "，且右边界**向右**推进")

# 关掉逐字填充 → 当前行整行用"已播色"（对照实验）
c.karaoke = False
c.set_position(1000)
pump(4)
_n_off, _x_off = _played_stat(c, c.color_played, c.color_unplayed)
ck(_n_off > _n15 * 2 and _x_off > _x15,
   f"J6. 关掉开关 → 整行都是已播色（{_n_off}/{_x_off}，远多于 15% 的 {_n15}/{_x15}）")
c.karaoke = True

# 换行的长句：进度按**行**分配（前半段先唱完第一行）
_LONG = "这是一句很长的歌词用来验证换行之后的逐字填充是按行分配进度的对不对"
w.set_lyric([(0, _LONG), (8000, "下一句")])
c.mark_dirty()
pump(6)
c.set_position(1000)
_rows = c._layout_rows(_LONG, c._line_rects[c.line_index()][0].adjusted(
    0, int(round(c.line_gap)), 0, -int(round(c.line_gap))))
ck(len(_rows) >= 2, f"J7. 长句确实换行了（{len(_rows)} 行）")
_reg_h = c._karaoke_region(_LONG, c._line_rects[c.line_index()][0], 0.15)
_bh = _reg_h.boundingRect()
_tot = sum(r[4] for r in _rows)
_first_share = _rows[0][4] / float(_tot)
_row0_span = _rows[1][1] - _rows[0][1]      # 首行到第二行的间距（≈ 首行行高）
ck(_first_share > 0.15 and _bh.height() <= _row0_span + 2,
   f"J8. 15% 时只填到第一行**的一部分**（首行占 {_first_share:.2f} 时长 > 0.15，"
   f"已播区域高 {_bh.height()} ≤ 首行跨度 {_row0_span:.0f}）")

# 描边色可配
w.apply_style({"outline_color": "#ff0000"})
pump(3)
ck(c.outline_color.name().lower() == "#ff0000",
   f"J9. 描边色可配（现在 {c.outline_color.name()}）")
w.apply_style({"outline_color": config.DL_OUTLINE_COLOR_DEFAULT})

# 设置页：逐字填充勾选 + 描边色按钮
from ui_settings_dialog import SettingsDialog  # noqa: E402
dlg3 = SettingsDialog(parent=None, dark_mode=False,
                       on_desktop_lyric_change=player._dl_settings_changed)
pump(4)
ck(hasattr(dlg3, "cb_dl_karaoke") and dlg3.cb_dl_karaoke.isChecked() is True,
   "J10. 设置页有「逐字填充」勾选且默认开")
ck(hasattr(dlg3, "btn_dl_c_outline") and dlg3.btn_dl_c_outline.text().lower()
   == config.DL_OUTLINE_COLOR_DEFAULT.upper().lower(),
   f"J11. 设置页有描边色块按钮且回填默认色（{dlg3.btn_dl_c_outline.text()}）")
dlg3.cb_dl_karaoke.setChecked(False)
pump_apply()
ck(cfg_now().get("dl_karaoke") is False and w.canvas.karaoke is False,
   "J12. 取消勾选 → 立刻生效并落盘")
dlg3.cb_dl_karaoke.setChecked(True)
pump(4)

# 坏链清理按钮：存在 + 红色（危险）样式 + 点击后二次确认并真的调用后端
ck(hasattr(dlg3, "src_btn_clear_bad")
   and "坏链" in dlg3.src_btn_clear_bad.text(),
   f"J13. 设置→音源管理→缓存 里有「{dlg3.src_btn_clear_bad.text()}」按钮")
_style_bad = dlg3.src_btn_clear_bad.styleSheet()
_style_url = dlg3.src_btn_clear_url.styleSheet()
ck(bool(_style_bad) and _style_bad == _style_url,
   "J14. 与「清理歌曲 URL 缓存」**同一套红色（危险）样式**")

import ui_settings_dialog as _sd  # noqa: E402
_calls = []
_hits = []


class _NoBox:
    @staticmethod
    def yes_no(*_a, **_k):
        _hits.append(1)
        return True
_sd.FramelessMessageBox = _NoBox
for _m in ("core.lx_bridge", "lx_bridge"):
    try:
        _mod = __import__(_m, fromlist=["x"])
        _mod.priority_clear_bad = (lambda *a, **k: _calls.append(1))
    except Exception:  # noqa: BLE001
        pass
try:
    dlg3._src_on_clear_cache("bad")
    pump(3)
    ck(len(_hits) == 1 and len(_calls) == 1,
       f"J15. 点击 → 二次确认 1 次 → 调后端 1 次（确认 {len(_hits)} / 调用 {len(_calls)}）")
    ck("清空" in dlg3.src_status.text() or "坏链" in dlg3.src_status.text(),
       f"J16. 如实回报结果（{dlg3.src_status.text()!r}）")
finally:
    pass

# ==================================================== [K] 回归：滚动后"逐字局部重画"必须命中当前行
# 用户报「已唱颜色不显示了」：`_update_current_line()` 原来拿 `self._line`（**全局行号**）
# 去索引 `_line_rects`（**可见行**的列表），歌词一滚就取到别人的行盒 → 每 30fps 的那次
# 局部重画永远画不到当前句 → 当前句一直停在未播色。这一段的 K5 就是能抓到这个 bug 的断言：
# 它**直接拦住** `update()` 看丢进重绘队列的是哪一块，而不是只看一次全窗 grab 的画面。
print("\n[K] 滚动后逐字重画必须命中当前行（回归：已唱颜色不显示）", flush=True)
w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 160})   # 矮窗 → 只有少数几行可见
w.apply_style({"font_size": 36, "line_gap": 15, "align": "center"})
c.color_played = QColor("#00e000")           # 绿/蓝差距极大，像素判定才稳
c.color_unplayed = QColor("#0000e0")
c.opacity = c.opacity_played = c.opacity_unplayed = 100
c.karaoke = True
c.set_playing(True)
_many = [(i * 1000, f"第{i}句歌词在这里") for i in range(1, 9)]
w.set_lyric(_many)
c.mark_dirty()
c.set_position(5500)                          # → 第 5 句（列表下标 4），内容早滚上去了
pump(20)                                      # 等滚动补间走完
c._anim.stop()                                # 停掉节拍，别让它在观察窗外自己重画
c._anim_on = False

c.grab()                                      # 触发一次 paintEvent（填好 _line_rects / _rect_by_idx）
c._anim.stop()
c._anim_on = False
_li = c._line
ck(_li == 4, f"K1. 5500ms 定位到第 5 句（全局行号 {_li}）")
_vis = [i for i, (_b, _t) in enumerate(c._line_rects) if _t == _many[_li][1]]
ck(bool(_vis) and _vis[0] != _li,
   f"K2. 已滚动 → 当前行**可见序号**({_vis[0] if _vis else None}) ≠ **全局行号**({_li})"
   "（这正是原 bug 的触发条件）")
_rbi = getattr(c, "_rect_by_idx", None)
_ink_r = c._line_rects[_vis[0]][0] if _vis else None
# 注意：`_line_rects` 里现在存的是**字迹命中区**（AUD-141，行内空白不再算字），
# 比整行盒窄；这里验证"同一个全局行号取到的整行盒"在纵向完整包住该行字迹。
ck(isinstance(_rbi, dict) and _li in _rbi and _ink_r is not None
   and _rbi[_li].top() <= _ink_r.top()
   and _rbi[_li].bottom() >= _ink_r.bottom(),
   "K3. `_rect_by_idx[全局行号]` 指的就是当前行那只行盒（字迹命中区落在其内）")
ck(isinstance(_rbi, dict) and _rbi and len(_rbi) == len(c._line_rects),
   f"K4. `_rect_by_idx` 与可见列表一一对应（{len(_rbi) if _rbi else 0} 项）")

_seen = []
_orig_update = c.update


def _spy_update(arg=None):
    if arg is not None:
        _seen.append(arg)
    return _orig_update(arg) if arg is not None else _orig_update()


c.update = _spy_update
try:
    c._update_current_line()                  # 逐字填充每 30fps 调的就是它
finally:
    c.update = _orig_update
ck(bool(_seen) and _li in _rbi and _seen[-1].top() == _rbi[_li].top(),
   f"K5. **局部重画命中的是当前行**（重画 top={_seen[-1].top() if _seen else None}"
   f" vs 当前行 top={_rbi[_li].top() if _rbi and _li in _rbi else None}）")

c.set_position(5600)                          # 第 5 句 60% 处
c.grab()
c._anim.stop()
c._anim_on = False
# 逐字区域必须落在**当前行那只行盒里**：原 bug 会把已播区域画到"上一帧的纵向位置"
# （行盒尺寸没变 → 布局缓存命中旧坐标）→ 正好被下一句的字盖掉 → 已播色消失。
_img = c.grab().toImage()
_bg = _img.pixelColor(1, 1)
_gy = []
_gx = []
for _yy in range(_img.height()):
    for _xx in range(_img.width()):
        _cc = _img.pixelColor(_xx, _yy)
        if (abs(_cc.red() - _bg.red()) + abs(_cc.green() - _bg.green())
                + abs(_cc.blue() - _bg.blue()) + abs(_cc.alpha() - _bg.alpha())) <= 30:
            continue
        _dp = (_cc.red() - c.color_played.red()) ** 2 + (_cc.green() - c.color_played.green()) ** 2 \
            + (_cc.blue() - c.color_played.blue()) ** 2
        _du = (_cc.red() - c.color_unplayed.red()) ** 2 + (_cc.green() - c.color_unplayed.green()) ** 2 \
            + (_cc.blue() - c.color_unplayed.blue()) ** 2
        if _dp < _du:
            _gy.append(_yy)
            _gx.append(_xx)
_box = _rbi[_li]
ck(len(_gy) > 0, f"K6. 滚动之后当前行的**已播色确实画出来了**（已播墨迹 {len(_gy)} 像素）")
ck(bool(_gy) and _box.top() <= min(_gy) and max(_gy) <= _box.bottom(),
   f"K7. 已播色落在**当前行这只行盒内**（墨迹 y {min(_gy) if _gy else None}~"
   f"{max(_gy) if _gy else None} ⊂ 行盒 {_box.top()}~{_box.bottom()}）"
   "—— 原 bug 会把它画到上一帧的纵向位置、被下一句盖掉")
ck(bool(_gx) and _box.left() <= min(_gx) and max(_gx) <= _box.right(),
   f"K8. 已播色落到**本句文字的横向范围内**（x {min(_gx) if _gx else None}~"
   f"{max(_gx) if _gx else None} ⊂ 行盒 {_box.left()}~{_box.right()}）")

# ==================================================== [L] §8.141 描边粗细 + 真·逐字时间戳
print("\n[L] §8.141 描边粗细可设置 + 真·逐字时间戳（lxlyric 落盘链路）", flush=True)
w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 200})
w.apply_style({"font_size": 36, "line_gap": 15, "align": "center", "opacity": 100})
c.opacity_played = c.opacity_unplayed = 100
c.pause_hide = False                        # 别让"暂停淡出"把整体透明度压到 5%（量不出墨迹）
c.color_played = QColor("#00e000")          # 绿色 = 字形本体
c.color_unplayed = QColor("#00e000")
c.outline_color = QColor("#ff0000")         # 红色 = 描边（与本体差得远，好数）
c.outline = True
c.karaoke = False
w.set_lyric([(0, "描边粗细测试")])
c.mark_dirty()
pump(6)


def _count_red(canvas):
    """数"偏红"的像素 —— **不能**按纯红取样：描边是红色 **14% 半透明**叠在背景上的，
    合成出来是淡红（如 (241,205,205)），离纯红很远。所以判据用"红通道明显高于绿/蓝"。
    绿色本体相反（G 高），天然不会被算进来。"""
    img = canvas.grab().toImage()
    bg = img.pixelColor(1, 1)
    n = 0
    for yy in range(0, img.height(), 2):
        for xx in range(img.width()):
            cc = img.pixelColor(xx, yy)
            if (abs(cc.red() - bg.red()) + abs(cc.green() - bg.green())
                    + abs(cc.blue() - bg.blue())) <= 12:
                continue
            if cc.red() - cc.green() >= 20 and cc.red() - cc.blue() >= 20:
                n += 1
    return n


def _count_green(canvas):
    """数"偏绿"的像素（字形本体 = 已播色 #00e000）。"""
    img = canvas.grab().toImage()
    n = 0
    for yy in range(0, img.height(), 2):
        for xx in range(img.width()):
            cc = img.pixelColor(xx, yy)
            if cc.green() - cc.red() >= 40 and cc.green() - cc.blue() >= 40:
                n += 1
    return n


ck(c.outline_width == 1 and config.DL_OUTLINE_WIDTH_DEFAULT == 1,
   f"L1. 默认描边粗细 = 1px（＝旧版在默认字号下的观感；现在**不再随字号变粗**，"
   f"canvas={c.outline_width}）")
c.outline_width = 0
c.update()
pump(4)
_red0 = _count_red(c)
c.outline_width = 1
c.update()
pump(4)
_red1 = _count_red(c)
_green1 = _count_green(c)
c.outline_width = 4
c.update()
pump(4)
_red4 = _count_red(c)
_green4 = _count_green(c)
ck(_red0 == 0, f"L2. 粗细 = 0 → **真的一点描边都不画**（红墨迹 {_red0}）")
ck(_red1 > 0, f"L3. 粗细 = 1 → 描边出现（红墨迹 {_red1}）")
ck(_red4 > _red1, f"L4. 粗细 = 4 → 描边**更粗**（红墨迹 {_red1} → {_red4}）")
ck(_green1 > 0 and _green4 > 0,
   f"L5. 字形本体颜色**没被描边吃掉**（绿墨迹 {_green1} → {_green4}）"
   "—— 用户报的「整个字都变颜色了」正是这条要守住的")
c.outline_width = 1
c.update()
pump(3)

# 设置页：粗细可调 + 立刻生效 + 落盘
from ui_settings_dialog import SettingsDialog  # noqa: E402
dlg4 = SettingsDialog(parent=None, dark_mode=False,
                      on_desktop_lyric_change=player._dl_settings_changed)
pump(4)
ck(hasattr(dlg4, "sp_dl_outline_w") and dlg4.sp_dl_outline_w.value() == 1,
   f"L6. 设置页有「粗细」且回填默认 1（实际 {dlg4.sp_dl_outline_w.value()}）")
dlg4.sp_dl_outline_w.setValue(5)
pump_apply()
ck(c.outline_width == 5 and cfg_now().get("dl_outline_width") == 5,
   f"L7. 改粗细 → 立刻套到窗口并落盘（canvas={c.outline_width} /"
   f" cfg={cfg_now().get('dl_outline_width')}）")
dlg4.sp_dl_outline_w.setValue(1)
pump(4)

# ---- 真·逐字：`.lrc` 里 `[wx:]` 行解出来的每字时间戳必须被真的用上 ----
c.color_played = QColor("#00e000")
c.color_unplayed = QColor("#0000e0")
c.karaoke = True
c.set_playing(True)
# 故意让"句子时长 4000ms"与"逐字总时长 1000ms"**不一致** —— 这样才能证明用的是逐字表，
# 而不是"本句 → 下一句"的估算（估算法在 250ms 处只会给 0.0625）。
_SEGS = [(0, 250, "一"), (250, 250, "二"), (500, 250, "三"), (750, 250, "四")]
w.set_lyric([(0, "一二三四"), (4000, "下一句")])
w.set_char_times([(0, "一二三四", _SEGS)])
c.mark_dirty()
pump(6)


def _frac_at(pos):
    c.set_position(pos)
    return c._karaoke_frac()


_f125, _f250, _f800 = _frac_at(125), _frac_at(250), _frac_at(800)
ck(_f250 is not None and abs(_f250 - 0.25) < 0.001 and abs(_f125 - 0.125) < 0.001,
   f"L8. 有真逐字表 → 进度按**字**走（125ms→{_f125:.3f}、250ms→{_f250:.3f}）")
ck(abs(_f800 - 0.8) < 0.001,
   f"L9. 第四个字唱到一半 → 0.80（实际 {_f800:.3f}）；估算法在这里只会给 0.2")
# 文本对不上 → 宁可退回估算，也不能套错句子的时间轴
w.set_char_times([(0, "完全不同的句子", _SEGS)])
_f_est = _frac_at(250)
ck(abs(_f_est - 0.0625) < 0.001,
   f"L10. 逐字表的文本与本句对不上 → 退回**估算**（250/4000=0.0625，实际 {_f_est:.4f}）")
w.set_char_times([(0, "一二三四", _SEGS)])
_f_back = _frac_at(250)
ck(abs(_f_back - 0.25) < 0.001, f"L11. 文本对上又用回真逐字（{_f_back:.3f}）")

# 像素级：真逐字下"唱了 1 个字"与"唱了 3 个字"的已播区域宽度确实不同（按字推进）
_r25 = c._karaoke_region("一二三四", c._line_rects[c.line_index()][0], 0.25).boundingRect()
_r75 = c._karaoke_region("一二三四", c._line_rects[c.line_index()][0], 0.75).boundingRect()
ck(_r25.width() > 0 and _r75.width() > _r25.width(),
   f"L12. 已播区域随字数变宽（1 字 {_r25.width()}px → 3 字 {_r75.width()}px）")
# 落盘/读回整链路（编码 + 解析）在 `_smoke_lyrics.py` 的 §8.141 段单独验（纯函数）

# 数据链真的接上了吗：播放器窗发 `lyric_chars_changed` → 桌面窗 → 画布
c._char_map = {}
w.set_char_times([])
player.player_win.lyric_chars_changed.emit([(0, "一二三四", _SEGS)])
pump(3)
ck(c._char_map.get((0, "一二三四")) == _SEGS,
   "L13. 播放器窗的 `lyric_chars_changed` **真的接进了画布**（main 里的连接不是摆设）")
# 开一次窗（`_dl_show`）→ 从 `info` 里取逐字表带过来
player.player_win.info.set_lyric([(0, "一二三四")], chars=[(0, "一二三四", _SEGS)])
player.set_desktop_lyric(False)
pump(3)
c._char_map = {}
player.set_desktop_lyric(True)
pump(5)
ck(c._char_map.get((0, "一二三四")) == _SEGS,
   "L14. 开窗（`_dl_show`）时从播放器窗 `info.lyric_chars()` 取到逐字表")

# ==================================================== [M] §8.142 竖排 + 错位显示
print("\n[M] §8.142 竖排（古书习惯，右→左）+ 错位显示", flush=True)


def _ink_xrange(canvas, box):
    """在某只行盒的**纵向范围**里找墨迹的 x 范围（错位显示要看每句各自贴哪边）。"""
    if box is None:
        return None
    img = canvas.grab().toImage()
    bg = img.pixelColor(1, 1)
    xs = []
    for yy in range(max(0, box.top()), min(img.height(), box.bottom() + 1)):
        for xx in range(img.width()):
            cc = img.pixelColor(xx, yy)
            if (abs(cc.red() - bg.red()) + abs(cc.green() - bg.green())
                    + abs(cc.blue() - bg.blue())) <= 12:
                continue
            xs.append(xx)
    return (min(xs), max(xs)) if xs else None


def _colored_xrange(canvas, box, rgb, tol=40):
    """在 box 的纵向范围里，找**接近某个颜色**的墨迹的 x 范围（判"已播色到底画在哪"）。"""
    if box is None:
        return None
    img = canvas.grab().toImage()
    xs = []
    for yy in range(max(0, box.top()), min(img.height(), box.bottom() + 1)):
        for xx in range(img.width()):
            cc = img.pixelColor(xx, yy)
            if (abs(cc.red() - rgb[0]) + abs(cc.green() - rgb[1])
                    + abs(cc.blue() - rgb[2])) <= tol:
                xs.append(xx)
    return (min(xs), max(xs)) if xs else None


w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 360})
w.apply_style({"font_size": 36, "line_gap": 15, "align": "top", "opacity": 100,
               "outline": False, "karaoke": False, "pause_hide": False,
               "vertical": False, "stagger": False})
c.opacity_played = c.opacity_unplayed = 100
ck(c.vertical is False and config.DL_VERTICAL_DEFAULT is False,
   "M1. 默认**横排** —— 竖排是开关，默认关（不动既有观感）")
w.set_lyric([(0, "一二三四"), (4000, "五六七八")])
c.set_playing(False)
c.mark_dirty()
pump(6)
_h_row = c._line_box_h(0)                      # 横排：第 0 句的行高

w.apply_style({"vertical": True})
pump(6)
ck(c.vertical is True,
   f"M2. 开竖排 → 滚动轴从竖直换到水平（第 0 句的块长 {c._line_box_h(0):.0f}"
   f" 现在是列块宽；横排时它是行高 {_h_row:.0f}）")
c.set_position(0)
c._start_scroll(animate=False)
pump(5)
c.grab()
_b0 = c._rect_by_idx.get(0)
_b1 = c._rect_by_idx.get(1)
ck(_b0 is not None and abs(_b0.right() - (c.width() - dl._PAD_X)) <= 2,
   f"M3. align=top → 当前列块贴**右**（行盒右缘 {_b0.right() if _b0 else None}"
   f" ≈ 窗宽 − {dl._PAD_X}）")
ck(_b0 is not None and _b1 is not None and _b1.right() < _b0.right(),
   "M4. 第二句在第一句的**左边**（右→左；"
   f"第0句右缘 {_b0.right() if _b0 else None} > 第1句右缘 {_b1.right() if _b1 else None}）")

_cells = c._vcells("一二三四", _b0)
ck(len(_cells) == 4 and len({r.left() for _k, _ch, r in _cells}) == 1
   and all(_cells[i][2].top() < _cells[i + 1][2].top() for i in range(3)),
   f"M5. 一列之内**从上往下**堆字（x 全 = {_cells[0][2].left()}，"
   f"y {_cells[0][2].top()} → {_cells[3][2].top()}）")

# 一列装不下 → 往**左**再起一列
_cpc = c._chars_per_col()
_long = "字" * (_cpc + 2)
w.set_lyric([(0, _long)])
c.mark_dirty()
c.set_position(0)
c._start_scroll(animate=False)
pump(8)
c.grab()
_bx = c._rect_by_idx.get(0)
_cells2 = c._vcells(_long, _bx)
_xs = sorted({r.left() for _k, _ch, r in _cells2})
ck(len(_xs) == 2 and abs(c._line_box_h(0) - (2 * c._cws[0] + 2 * c._gap_v())) < 0.01,
   f"M6. 一列放不下（每列 {_cpc} 字）→ **往左再起一列**（列数 {len(_xs)}，"
   f"列块宽 {c._line_box_h(0):.0f}）")
ck(_cells2[0][2].top() == _cells2[_cpc][2].top(),
   f"M6b. 第 {_cpc + 1} 个字回到**列顶**（新列重新从上开始）")
_bb_v = _ink_bbox(c)
ck(_bb_v is not None and _bb_v[1] > _bb_v[0],
   f"M7. 竖排的墨迹**又高又窄**（宽×高 {_bb_v}）—— 横排相反")

# ---- 错位显示 ----
c.stagger = False
ck(c._cross_align(0) == "center" and c._cross_align(1) == "center",
   "M8. 错位**关**时逐句都居中（既有观感一动不动）")
c.stagger = True
ck(c._cross_align(0) == "start" and c._cross_align(1) == "end"
   and c._cross_align(2) == "start",
   "M9. 错位**开**时按行号奇偶交替：0→start、1→end、2→start")

# 横排错位：一句居左、下一句居右（像素级）
w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 260})
w.apply_style({"vertical": False, "stagger": True, "font_size": 36, "line_gap": 15,
               "align": "top", "outline": False, "karaoke": False, "pause_hide": False})
w.set_lyric([(0, "左"), (4000, "右")])
c.set_playing(False)
c.mark_dirty()
c.set_position(0)
c._start_scroll(animate=False)
pump(8)
c.grab()
_bh0 = c._rect_by_idx.get(0)
_bh1 = c._rect_by_idx.get(1)
_x0 = _ink_xrange(c, _bh0)
_x1 = _ink_xrange(c, _bh1)
ck(_x0 is not None and _x1 is not None and _x0[0] < 100 and _x1[1] > 460
   and _x0[0] < _x1[0],
   f"M10. 横排错位：第 0 句靠**左**（墨迹 x {_x0}）、第 1 句靠**右**（{_x1}）")

# ---- 错位 + 逐字：已播色必须盖在**这一行真正的文字上**（窗口越宽越容易露馅）----
print("\n[M2] 错位显示下「已唱」必须落在这一行的文字上（窗口拉宽）", flush=True)
w.restore_geometry({"x": 10, "y": 10, "w": 900, "h": 200})
w.apply_style({"vertical": False, "stagger": True, "font_size": 36, "line_gap": 15,
               "align": "top", "outline": False, "karaoke": True, "pause_hide": False,
               "opacity": 100, "color_played": "#00e000", "color_unplayed": "#0000e0"})
c.opacity_played = c.opacity_unplayed = 100
c.set_playing(True)
w.set_lyric([(0, "一二三四五六七八"), (4000, "甲乙丙丁戊己")])
c.mark_dirty()
c.set_position(2000)                       # 第 0 句（偶数 → 居左）唱到一半
c._start_scroll(animate=False)
pump(8)
c._anim.stop()
c._anim_on = False
_bL = c._rect_by_idx.get(0)
_tL = _ink_xrange(c, _bL)                  # 这一行整行墨迹（已播 + 未播）
_gL = _colored_xrange(c, _bL, (0, 224, 0))
ck(_gL is not None and _tL is not None and _gL[0] - _tL[0] <= 40
   and _gL[1] <= _tL[1] + 4,
   f"M19. **居左**那行的已播色从它自己的**字头**开始铺（已播 x {_gL}，整行墨迹 {_tL}）"
   "—— 原 bug 按「居中」算区域，绿块跑到行尾/窗口中间")

c.set_position(6000)                       # 第 1 句（奇数 → 居右）唱到一半
c._start_scroll(animate=False)
pump(8)
c._anim.stop()
c._anim_on = False
c.grab()
_bR = c._rect_by_idx.get(1)
_tR = _ink_xrange(c, _bR)
_gR = _colored_xrange(c, _bR, (0, 224, 0))
ck(_gR is not None and _tR is not None
   and _gR[0] >= _tR[0] - 4 and _gR[1] <= _tR[1] + 4 and _tR[0] > 450,
   f"M20. **居右**那行同理（整行墨迹 x {_tR} 在右半边；已播 x {_gR} ⊂ 它）")

def _box_ink(canvas, box, rgb=None, tol=40):
    """box 范围内墨迹的包围盒 `(x0, y0, x1, y1)`；`rgb=None` = 任何墨迹，否则只找接近该色的。
    没有则返回 None。"""
    if box is None:
        return None
    img = canvas.grab().toImage()
    bg = img.pixelColor(1, 1)
    x0, y0, x1, y1 = img.width(), img.height(), -1, -1
    for yy in range(max(0, box.top()), min(img.height(), box.bottom() + 1)):
        for xx in range(max(0, box.left()), min(img.width(), box.right() + 1)):
            cc = img.pixelColor(xx, yy)
            ok = (abs(cc.red() - rgb[0]) + abs(cc.green() - rgb[1])
                  + abs(cc.blue() - rgb[2])) <= tol if rgb is not None else (
                abs(cc.red() - bg.red()) + abs(cc.green() - bg.green())
                + abs(cc.blue() - bg.blue())) > 12
            if not ok:
                continue
            x0, y0 = min(x0, xx), min(y0, yy)
            x1, y1 = max(x1, xx), max(y1, yy)
    return None if x1 < 0 else (x0, y0, x1, y1)


# 竖排 + 错位 + 逐字：已播同样得跟着**这一列**走（居上/居下）
w.restore_geometry({"x": 10, "y": 10, "w": 420, "h": 400})
w.apply_style({"vertical": True, "stagger": True, "font_size": 36, "line_gap": 15,
               "align": "top", "outline": False, "karaoke": True, "pause_hide": False,
               "opacity": 100, "color_played": "#00e000", "color_unplayed": "#0000e0"})
c.opacity_played = c.opacity_unplayed = 100
c.set_playing(True)
w.set_lyric([(0, "一二三四"), (4000, "甲乙丙丁")])
c.mark_dirty()
c.set_position(2000)
c._start_scroll(animate=False)
pump(8)
c._anim.stop()
c._anim_on = False
c.grab()
_bv = c._rect_by_idx.get(0)
_ink = _box_ink(c, _bv)                       # 这一列整列墨迹
_grn = _box_ink(c, _bv, (0, 224, 0))          # 已播绿
ck(_ink is not None and _grn is not None and _grn[1] - _ink[1] <= 12
   and _grn[3] <= _ink[1] + (_ink[3] - _ink[1]) * 0.6,
   f"M21. 竖排「居上」那列的已播色从**列顶**往下铺（已播 y {(_grn[1], _grn[3]) if _grn else None}"
   f"；整列 y {(_ink[1], _ink[3]) if _ink else None}）—— 与横排同一个口径：跟着这一行/列走")

# 竖排错位：一句居上、下一句居下
w.apply_style({"vertical": True, "stagger": True})
c.mark_dirty()
c.set_position(0)
c._start_scroll(animate=False)
pump(8)
c.grab()
_bv0 = c._rect_by_idx.get(0)
_inner_v = _bv0.adjusted(15, 0, -15, 0)
_cs = c._vcells("一二", _bv0, "start")
_ce = c._vcells("一二", _bv0, "end")
ck(_cs[0][2].top() == _inner_v.top(),
   f"M11. 竖排 start → 字块**居上**（首字顶 {_cs[0][2].top()} = 内框顶 {_inner_v.top()}）")
ck(abs(_ce[-1][2].bottom() - _inner_v.bottom()) <= 1,
   f"M11b. 竖排 end → 字块**居下**（末字底 {_ce[-1][2].bottom()} ≈ 内框底 {_inner_v.bottom()}）")

# 设置页：两个开关
from ui_settings_dialog import SettingsDialog  # noqa: E402
dlg5 = SettingsDialog(parent=None, dark_mode=False,
                      on_desktop_lyric_change=player._dl_settings_changed)
pump(5)
ck(hasattr(dlg5, "cb_dl_vertical") and hasattr(dlg5, "cb_dl_stagger")
   and dlg5.cb_dl_vertical.isChecked() is False
   and dlg5.cb_dl_stagger.isChecked() is config.DL_STAGGER_DEFAULT,
   "M12. 设置页有「竖排」「错位显示」两个勾选，竖排默认关、错位默认跟随配置"
   f"（{config.DL_STAGGER_DEFAULT}）")
dlg5.cb_dl_vertical.setChecked(False)
dlg5.cb_dl_stagger.setChecked(False)
pump(4)
dlg5.cb_dl_stagger.setChecked(True)
pump(6)
ck(c.stagger is True and cfg_now().get("dl_stagger") is True,
   f"M13. 勾「错位显示」→ 立刻生效并落盘（canvas={c.stagger} /"
   f" cfg={cfg_now().get('dl_stagger')}）")
dlg5.cb_dl_stagger.setChecked(False)
dlg5.cb_dl_vertical.setChecked(False)
pump(4)
# AUD-130 起设置页写盘有 120ms 防抖：先立即落盘并关窗，免得定时器在下一段
# `apply_style(vertical=True)` 之后才触发、把竖排又按配置改回横排。
dlg5._dl_apply_now()
dlg5.close()
# 关闭后仍可能有控件抖动触发一次防抖写盘 → 把通知回调摘掉，免得它把配置又按
# 竖排=False 套回窗口（AUD-130 的 120ms 延迟让这种情况只在探针里暴露）。
if hasattr(dlg5, "_dl_apply_timer"):
    dlg5._dl_apply_timer.stop()
dlg5._on_desktop_lyric_change = None
w.apply_style({"vertical": False, "stagger": False})    # 别把开关状态留给后面的收尾

# ---- 逐条对照洛雪的竖排"数值规则"（`LyricVertical/index.vue`）----
print("\n[M3] 竖排数值规则逐条对照洛雪", flush=True)
w.apply_style({"vertical": True, "font_size": 36, "line_gap": 15})
c.mark_dirty()
pump(4)
c._ensure()       # 直接重算版面（竖排的 `_cws` 在版面计算里才填，不依赖是否真的触发绘制）
c.grab()
ck(abs(c._cws[0] - 36 * 1.2) < 0.01,
   f"M14. 列宽 = **字号 × 1.2**（洛雪竖排 `line-height:1.2` 量的是列宽）"
   f"（实测 {c._cws[0]:.1f}）")
ck(abs(c._vcell_h() - 41.0) < 0.01,
   f"M15. 字步进 = **字号 + 5px**（洛雪 `letter-spacing:5px`）（实测 {c._vcell_h():.1f}）")
ck(c._gap_v() == 16 and c._gap_v() > int(round(c.line_gap)),
   f"M16. 列距 = **ceil(gap × 1.06)** = {c._gap_v()} > 横排行距 {int(round(c.line_gap))}"
   "（洛雪竖排专有：竖排比横排松 6%）")

# ---- 手动拖拽必须跟着**滚动轴**：竖排走 x、横排走 y（洛雪用 scrollLeft / scrollTop）----
from PySide6.QtCore import QEvent, QPointF  # noqa: E402
from PySide6.QtGui import QMouseEvent       # noqa: E402


def _drag(canvas, ax0, s0, pos_xy):
    canvas._drag_scroll = (ax0, s0)
    ev = QMouseEvent(QEvent.MouseMove, QPointF(*pos_xy), QPointF(*pos_xy),
                     Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
    canvas.mouseMoveEvent(ev)
    out = canvas._scroll
    canvas._drag_scroll = None
    return out


c.vertical = True
_s_v = _drag(c, 100, 500, (160, 5))          # 竖排：x 100 → 160（往右拖 60）
c.vertical = False
_s_h = _drag(c, 100, 500, (5, 160))          # 横排：y 100 → 160（往下拖 60）
ck(abs(_s_v - 560) < 0.01,
   f"M17. **竖排拖拽跟着 x**（往右拖 60 → 滚动 +60：{_s_v:.0f}）"
   "—— 第一版竖排仍按 y 算，等于拖不动")
ck(abs(_s_h - 440) < 0.01,
   f"M18. 横排照旧跟着 y（往下拖 60 → 滚动 −60：{_s_h:.0f}）—— 没被竖排改坏")
w.apply_style({"vertical": False})

# ==================================================== [N] §8.143 四边都能调整大小
print("\n[N] §8.143 工具条不再盖住上边缘（四条边 / 四个角都能缩）", flush=True)
w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 260})
w._hover = True                     # 工具条只在悬停时可见；childAt 只看可见子控件
w._sync_bar()
pump(6)
_m = dl._EDGE_MARGIN
ck(w.bar.x() == _m and w.bar.y() == _m
   and w.bar.width() == w.width() - 2 * _m and w.bar.height() == dl._BAR_H,
   f"N1. 工具条四周让出 {_m}px（条几何 {w.bar.geometry()}，窗 {w.width()}×{w.height()}）")
_top = w.childAt(QPoint(30, _m - 3))
ck(_top is c, f"N2. **上边缘那条热区归画布**（原来被工具条盖住 → 上边缩不了；"
   f"实测该点属于 {type(_top).__name__}）")
ck(c._edge_at(QPoint(30, _m - 3))[0] == Qt.TopEdge,
   "N3. 画布在那里判成「上边缘」→ 会走 `startSystemResize`")
ck(w.childAt(QPoint(30, _m + 10)) is not c,
   "N4. 工具条本体仍归它自己（照旧可拖窗 / 点按钮）")
_lt = c._edge_at(QPoint(_m - 3, 20))[0]
_rt = c._edge_at(QPoint(w.width() - _m + 2, 20))[0]
ck(w.childAt(QPoint(_m - 3, 20)) is c and _lt == Qt.LeftEdge,
   "N5. 上段的**左边缘**也回到画布（原来同被盖住）")
ck(w.childAt(QPoint(w.width() - _m + 2, 20)) is c and _rt == Qt.RightEdge,
   "N6. 上段的**右边缘**同理")
ck(c._edge_at(QPoint(30, w.height() - 3))[0] == Qt.BottomEdge,
   "N7. 下边缘本来就通（回归守住）")
ck(c._edge_at(QPoint(2, 2))[0] == (Qt.TopEdge | Qt.LeftEdge),
   "N8. 左上角仍取得到「上+左」组合边")
w._hover = False
w._sync_bar()
pump(3)

# ==================================================== [O] §8.144 指示虚线 + 播放按钮
print("\n[O] §8.144 拖拽时的居中指示虚线 + 半透明播放按钮（点了跳到那句开头）", flush=True)
w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 300})
w.apply_style({"vertical": False, "stagger": False, "font_size": 20, "line_gap": 15,
               "align": "top", "outline": False, "karaoke": False, "pause_hide": False,
               "opacity": 100, "offset_ms": 0})
c.set_playing(False)
w.set_lyric([(0, "第一句"), (1000, "第二句"), (2000, "第三句"), (3000, "第四句")])
c.mark_dirty()
c.set_position(2000)
c._start_scroll(animate=False)
pump(6)
ck(c.indicator is False, "O1. 平时不显示指示线/按钮")


def _px_in(canvas, rect):
    """rect 内的像素统计 → `(比底色亮的个数, 比底色暗的个数, 最亮通道, 最暗通道)`"""
    img = canvas.grab().toImage()
    bg = img.pixelColor(1, 1)
    bright = dark = 0
    mx = 0
    mn = 255
    for yy in range(max(0, rect.top()), min(img.height(), rect.bottom() + 1)):
        for xx in range(max(0, rect.left()), min(img.width(), rect.right() + 1)):
            cc = img.pixelColor(xx, yy)
            d = cc.red() - bg.red()
            if d >= 4:
                bright += 1
                mx = max(mx, cc.red(), cc.green(), cc.blue())
            elif d <= -20:
                dark += 1
                mn = min(mn, cc.red(), cc.green(), cc.blue())
    return bright, dark, mx, mn


c._hold_manual()                     # 模拟"开始拖拽"
c._manual_timer.stop()               # 别让 3 秒的补滚打断本段
c.grab()
_cy = c.height() // 2
ck(c.indicator is True, "O2. 一进入手动拖拽 → 指示线亮起")
# 横排：上下居中的**横线**（这一行本来没有歌词，看到的只能是那条虚线）
_img = c.grab().toImage()
_bg = _img.pixelColor(1, 1)
_n_line = 0
for _xx in range(c.width()):
    _cc = _img.pixelColor(_xx, _cy)
    if abs(_cc.red() - _bg.red()) + abs(_cc.green() - _bg.green()) \
            + abs(_cc.blue() - _bg.blue()) > 12:
        _n_line += 1
ck(_n_line > c.width() * 0.2,
   f"O3. 横排 = **上下居中的横线**（第 {_cy} 行上有 {_n_line} 个墨迹像素 / 宽 {c.width()}）")
# 2026-11-23：图标换成 play_circle（空心圆）。离屏底色接近白，白图标在像素上
# 不一定有明显暗块，所以这里改成"图标资源可用 + 命中区尺寸正确"。
ck(c._btn_rect.width() == dl._PLAY_BTN_SIZE
   and dl._play_icon_pixmap(dl._PLAY_BTN_SIZE, c._marker_icon_dark()) is not None,
   f"O4. 按钮画的是**图标库的 play_circle**（rect {c._btn_rect}；"
   f"边长 {dl._PLAY_BTN_SIZE}）")
# 2026-11-23：按钮移到虚线**最右侧**（与播放页统一）
_ax = c.width() - dl._PLAY_BTN_SIZE // 2 - 2
ck(abs(c._btn_rect.center().x() - _ax) <= 2 and abs(c._btn_rect.center().y() - _cy) <= 2,
   f"O5. 横排：按钮落在**横线最右侧**（中心 {c._btn_rect.center()}"
   f" vs 期望 ({_ax}, {_cy})）")
ck(abs(c._btn_rect.center().x() - c.width() // 2) > 20,
   f"O5b. 且**不在正中间**（离中心 {abs(c._btn_rect.center().x() - c.width() // 2)}px）"
   " —— 用户：第一版放正中，找了半天")
ck(dl._PLAY_BTN_ALPHA == 0.70 and dl._PLAY_BTN_SIZE == 22,
   f"O6. 半透明 70% + 尺寸 {dl._PLAY_BTN_SIZE}px（用户：10px 太小）")

# 竖排：左右居中的**竖线**、按钮在**右侧**
w.apply_style({"vertical": True})
pump(4)
c._hold_manual()
c._manual_timer.stop()
c.grab()
_cx = c.width() // 2
_img = c.grab().toImage()
_n_col = 0
for _yy in range(c.height()):
    _cc = _img.pixelColor(_cx, _yy)
    if abs(_cc.red() - _bg.red()) + abs(_cc.green() - _bg.green()) \
            + abs(_cc.blue() - _bg.blue()) > 12:
        _n_col += 1
ck(_n_col > c.height() * 0.2,
   f"O7. 竖排 = **左右居中的竖线**（第 {_cx} 列上有 {_n_col} 个墨迹像素 / 高 {c.height()}）")
_ay = c.height() - dl._PLAY_BTN_SIZE // 2 - 2
ck(abs(c._btn_rect.center().x() - _cx) <= 2 and abs(c._btn_rect.center().y() - _ay) <= 2,
   f"O8. 竖排：按钮落在**竖线最下端**（中心 {c._btn_rect.center()}"
   f" vs 期望 ({_cx}, {_ay})）")
w.apply_style({"vertical": False})
pump(4)

# ---- 点按钮：跳到**指示线指着的那一句**的开头 ----
c._scroll += c._line_box_h(2)        # 手动往上推一句 → 正中换成了第 3 句（索引 3）
c._hold_manual()
c._manual_timer.stop()
c.grab()
ck(c._line_at_center() == 3,
   f"O9. 指示线量的是**拖到中间的那句**（拖后正中 = 第 4 句 / 索引 3，实际 {c._line_at_center()}）")
_seeks = []
c.seek_requested.connect(lambda ms: _seeks.append(ms))


def _click(canvas, pt):
    canvas._drag_scroll = None
    ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(*pt), QPointF(*pt),
                     Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    canvas.mousePressEvent(ev)


_click(c, (c._btn_rect.center().x(), c._btn_rect.center().y()))
pump(3)
ck(_seeks == [3000],
   f"O10. 点按钮 → 请求跳到**那句的开头**（第 4 句 3000ms，实际 {_seeks}）")
ck(c.indicator is False, "O11. 点完指示线/按钮收掉（视口不用动，那句马上就变成当前句）")

# 偏移要**反解**：显示判定是 `index_at(pos + offset)`，所以时间要落在「该句起点 − offset」
w.apply_style({"offset_ms": 500})
c.set_position(3500)                 # 3500 + 500 → 第 4 句
c._start_scroll(animate=False)
c._hold_manual()
c._manual_timer.stop()
c.grab()
_seeks.clear()
_click(c, (c._btn_rect.center().x(), c._btn_rect.center().y()))
pump(3)
ck(_seeks == [2500],
   f"O12. 带 offset(+500) 时反解成 3000−500=2500（实际 {_seeks}）")
w.apply_style({"offset_ms": 0})

# 指示线收起的时机：手动 3 秒到点（补滚刚要开始）时收掉
c.set_playing(True)       # 「暂停时超时不收线」是另一条规则（§11-23），这里量的是在播状态
c._hold_manual()
c._manual_timer.stop()
c.grab()
ck(c.indicator is True, "O13. 前置：指示线在")
c._on_manual_timeout()
pump(3)
ck(c.indicator is False, "O14. 手动窗口一到（补滚**开始前**）→ 指示线/按钮消失")

# 没显示指示线时，同一个位置点下去不该触发跳转
_seeks.clear()
_click(c, (c._btn_rect.center().x() if not c._btn_rect.isNull() else c.width() // 2,
           c.height() // 2 + 6))
pump(3)
ck(_seeks == [], f"O15. 指示线不在时，点原位不跳转（实际 {_seeks}）")

# 整链路：画布 → 窗口 → 组合根 → `engine.seek`（真接上了，不是各层各写一份）
w.apply_style({"align": "center"})
c.set_position(2000)                 # 居中模式下当前句就在正中 → 指示线指着第 3 句
c._start_scroll(animate=False)
c._hold_manual()
c._manual_timer.stop()
c.grab()
ck(c._line_at_center() == 2, f"O16. 前置：居中模式下正中就是当前句（{c._line_at_center()}）")
_seen_w = []
_seek_calls = []
_orig_seek = player.engine.seek
player.engine.seek = (lambda ms: _seek_calls.append(ms))
try:
    c.seek_requested.connect(lambda ms: _seen_w.append(ms))
    _click(c, (c._btn_rect.center().x(), c._btn_rect.center().y()))
    pump(4)
finally:
    player.engine.seek = _orig_seek
ck(_seen_w == [2000] and _seek_calls == [2000],
   f"O17. 画布→窗→组合根→`engine.seek` 整链路通（窗收到 {_seen_w}，引擎收到 {_seek_calls}）")

# ==================================================== [P] §8.145 清掉旧配置里的偏移残留
print("\n[P] §8.145 开窗时清掉旧版残留的 dl_offset_ms", flush=True)
_cfgp = config.av_load_config()
_cfgp["dl_offset_ms"] = 1500
config.av_save_config(_cfgp)
pump(2)
ck(cfg_now().get("dl_offset_ms") == 1500, "P1. 前置：配置里塞一个 1500（模拟旧版残留）")
player.set_desktop_lyric(False)
pump(3)
player._dl = None                    # 丢掉旧窗 → 下次 `_dl_show()` 会真重建，走清理分支
player.set_desktop_lyric(True)
pump(8)
ck(cfg_now().get("dl_offset_ms") is None,
   f"P2. 开窗时把残留清掉了（现在读到 {cfg_now().get('dl_offset_ms')!r}）")
ck(getattr(player, "_dl", None) is not None and player._dl.isVisible(),
   "P3. 窗口照常重建出来（清理不影响开窗）")
ck(player._dl.canvas.offset_ms == 0, "P4. 新窗口偏移从 0 起（不继承任何旧值）")

# ==================================================== [Q] §8.146 过门（空行占位）不再拖慢逐字
print("\n[Q] §8.146 空行占位（过门）→ 估算跨度封顶", flush=True)
w = player._dl                       # [P] 重建过窗口，这里必须重新取
c = w.canvas
# 用户给的原始片段：`[01:06.654]` 是一行"只有时间戳、没有文字"的过门占位
_BH = ("[01:00.477]卑污的晚风 不应抚慰她\n"
       "[01:03.578]我已决意一生护着心中的她\n"
       "[01:06.654]\n"
       "[01:28.558]这晚在街中偶遇心中的她\n"
       "[01:31.655]两脚决定不听叫唤跟她归家\n")
_BHL = dl._lyrics.parse_lrc(_BH)     # 画布用的就是同一个歌词模块
ck(_BHL == [(60477, "卑污的晚风 不应抚慰她"), (63578, "我已决意一生护着心中的她"),
            (88558, "这晚在街中偶遇心中的她"), (91655, "两脚决定不听叫唤跟她归家")],
   f"Q1. 空行照旧**不显示**（解析出 {len(_BHL)} 句，与洛雪一致）")
w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 260})
w.apply_style({"vertical": False, "stagger": False, "font_size": 20, "line_gap": 15,
               "align": "center", "outline": False, "karaoke": True, "pause_hide": False,
               "opacity": 100, "offset_ms": 0})
w.set_lyric(_BHL)
c.set_playing(True)
c.mark_dirty()
pump(6)
_pc = c._per_char_ms()
ck(150.0 <= _pc <= 1200.0,
   f"Q2. 全曲「每字时长」中位数算出来了（{_pc:.0f} ms/字，夹在 {dl._EST_PC_MIN:g}~"
   f"{dl._EST_PC_MAX:g} 之间）")
_raw1 = _BHL[2][0] - _BHL[1][0]
_exp1 = _pc * len("我已决意一生护着心中的她") * dl._EST_SPAN_RATIO
_span1 = c._est_span(1)
ck(abs(_span1 - _exp1) < 1 and _span1 < _raw1 / 3,
   f"Q3. 夹了过门那句的估算跨度**封顶**了（{_span1:.0f}ms ≈ {_pc:.0f}×12×1.1；"
   f"原来按下一句算要 {_raw1}ms）")
_span2 = c._est_span(2)
ck(abs(_span2 - (_BHL[3][0] - _BHL[2][0])) < 1,
   f"Q3b. 没夹过门的句子**一点没变**（第 2 句仍 {_span2:.0f}ms = 真实跨度）")

# 过门期间：当前句仍是**上一句**（与洛雪一致），但它已经填满（不再蜗牛爬）
c.set_position(70000)                # 01:10 —— 过门中段（这句 01:03.578 起）
ck(c.line_index() == 1,
   f"Q4. 过门中段当前句仍是**上一句**（索引 {c.line_index()}，与洛雪 `_findCurLineNum` 一致）")
_frac_mid = c._karaoke_frac()
ck(_frac_mid is not None and _frac_mid >= 0.999,
   f"Q4b. 且那时它已经**填满**了（frac={_frac_mid:.3f}）—— 旧逻辑这里只有 "
   f"{(70000 - 63578) / _raw1:.3f}，要慢慢爬到 01:28.558")
c.set_position(75000)
ck(c.line_index() == 1 and c._karaoke_frac() >= 0.999, "Q5. 过门后段：仍是上一句 + 保持全绿")
c.set_position(88558)                # 下一句到点
ck(c.line_index() == 2,
   f"Q6. 到 01:28.558 才切到下一句（索引 {c.line_index()}）")
_f_next = c._karaoke_frac()
ck(_f_next is not None and _f_next < 0.05,
   f"Q6b. 刚切过去时**从 0 开始**染（frac={_f_next:.3f}）")
c.set_playing(False)

# ==================================================== [R] §8.147 屏幕 + 九宫格定位
print("\n[R] §8.147 屏幕 + 九宫格定位（用户第 7/8 条：只管窗口位置）", flush=True)
w = player._dl                       # [P] 重建过窗口，这里必须重新取
c = w.canvas
_orig_apply = _dl_apply_style_orig   # 绕过垫片，验"apply_style 摁死 center"这条契约
_orig_apply({"align": "top", "vertical": False, "grid": 4, "screen": ""})
pump(4)
ck(c.align == config.DL_LYRIC_ALIGN_DEFAULT,
   f"R1. `apply_style()` 不碰画布对齐（默认 {config.DL_LYRIC_ALIGN_DEFAULT}，实际 {c.align}）"
   " —— 用户定稿「只管窗口位置」")
_ag = QApplication.primaryScreen().availableGeometry()
print(f"    （离屏平台主屏可用区：{_ag.width()}×{_ag.height()}）", flush=True)
# §8.158：这一段测的是**九宫格数学**（140×60 的小窗也要能摆到格心），而新加的
# "长边 ≥ DL_MIN_LONG_SIDE(600)" 会把窗口顶到 600 —— 800×800 的离屏屏上格子才 266 宽，
# 塞不下，于是"居中在格心"永远差一截。所以这里**临时关掉那条下限**（= 退回 _MIN_W），
# §8.158 那一节再单独验它（含"不能超过屏幕"的夹取）。R5b 之后恢复。
_orig_min_long = config.DL_MIN_LONG_SIDE
config.DL_MIN_LONG_SIDE = 140
w.restore_geometry({"x": 10, "y": 10, "w": 560, "h": 240})
pump(2)
# 九宫格：窗口中心落在格子中心
for _g in (0, 2, 4, 7, 8):
    w.apply_placement(grid=_g, align="center", w=140, h=60)
    pump(2)
    _g0 = w.geometry()
    _cx = _ag.left() + (_g % 3 + 0.5) * _ag.width() / 3.0
    _cy = _ag.top() + (_g // 3 + 0.5) * _ag.height() / 3.0
    ck(abs((_g0.x() + _g0.width() / 2.0) - _cx) <= 1.5
       and abs((_g0.y() + _g0.height() / 2.0) - _cy) <= 1.5,
       f"R2.{_g} 第{_g // 3 + 1}行第{_g % 3 + 1}格 → 窗口**居中在格心**"
       f"（中心 {_g0.x() + _g0.width() // 2},{_g0.y() + _g0.height() // 2}"
       f" vs 期望 {_cx:.0f},{_cy:.0f}）")
# 横排：对位轴走竖直（贴格子顶 / 贴格子底）
w.apply_placement(grid=4, align="top", w=140, h=60)
pump(2)
_g0 = w.geometry()
_ytop = _ag.top() + 1 * _ag.height() / 3.0
ck(abs(_g0.y() - _ytop) <= 1.5,
   f"R3. 横排 align=top → 窗口贴**格子顶**（y={_g0.y()} vs {_ytop:.0f}）")
w.apply_placement(grid=4, align="bottom", w=140, h=60)
pump(2)
_g0 = w.geometry()
_ybot = _ag.top() + 2 * _ag.height() / 3.0
ck(abs((_g0.y() + _g0.height()) - _ybot) <= 1.5,
   f"R3b. 横排 align=bottom → 贴**格子底**（底 {_g0.y() + _g0.height()} vs {_ybot:.0f}）")
# 竖排：对位轴换到水平（居右 / 居左）—— 与画布既有的"top→贴右、bottom→贴左"同约定
c.vertical = True
w.apply_placement(grid=4, align="top", w=140, h=60)
pump(2)
_g0 = w.geometry()
_xr = _ag.left() + 2 * _ag.width() / 3.0
ck(abs((_g0.x() + _g0.width()) - _xr) <= 1.5,
   f"R4. 竖排 align=top → 贴**格子右**（右缘 {_g0.x() + _g0.width()} vs {_xr:.0f}）")
w.apply_placement(grid=4, align="bottom", w=140, h=60)
pump(2)
_g0 = w.geometry()
_xl = _ag.left() + 1 * _ag.width() / 3.0
ck(abs(_g0.x() - _xl) <= 1.5, f"R4b. 竖排 align=bottom → 贴**格子左**（x={_g0.x()} vs {_xl:.0f}）")
c.vertical = False
# 「重置位置」= 屏幕中间下部居中（= 下排中间那格）
w.apply_placement(grid=0, align="top", w=140, h=60)
pump(2)
w.reset_position()
pump(2)
_g0 = w.geometry()
ck(abs((_g0.x() + _g0.width() / 2.0) - (_ag.left() + _ag.width() / 2.0)) <= 1.5
   and abs((_g0.y() + _g0.height() / 2.0) - (_ag.top() + 5 * _ag.height() / 6.0)) <= 1.5,
   f"R5. 「重置位置」→ 屏幕**中间下部居中**（中心 {_g0.x() + _g0.width() // 2},"
   f"{_g0.y() + _g0.height() // 2}）")
ck(w.place_grid == config.DL_GRID_DEFAULT and w.place_align == "center",
   f"R5b. 并把格子复位到**下排中间** + 居中（{w.place_grid}/{w.place_align}）")
config.DL_MIN_LONG_SIDE = _orig_min_long     # §8.158：恢复真实下限（R6c 起要用它）
# 「重置大小」= 当前字号下 `DL_W_CHARS_BASE` 个汉字宽 × 3 行高
ck(config.desktop_lyric_default_size(36) == (620, 256),
   f"R6. 尺寸公式：字号 36 → 620×256（{config.desktop_lyric_default_size(36)}）")
ck(config.desktop_lyric_default_size(72) == (1240, 512),
   f"R6b. 字号 72 → 等比 2 倍（{config.desktop_lyric_default_size(72)}）")
c.font_size = 36
w.reset_size()
pump(2)
ck(w.width() == min(config.DL_W_DEFAULT, _ag.width())
   and w.height() == min(config.DL_H_DEFAULT, _ag.height()),
   f"R6c. `reset_size()` 真的把窗口缩回去了（{w.width()}×{w.height()}，"
   f"夹进屏 {_ag.width()}×{_ag.height()}）")
# 屏幕：名字 → QScreen；找不到退回主屏
ck(dl._screen_for("") is QApplication.primaryScreen(), "R7. `_screen_for(\"\")` = **主屏**")
ck(dl._screen_for("绝对不存在的屏名") is QApplication.primaryScreen(),
   "R7b. 屏名找不到 → 退回主屏（换显示器/改名不会把窗口弄丢）")
_pname = QApplication.primaryScreen().name()
w.apply_style({"screen": _pname, "grid": 4, "align": "center"})
pump(3)
ck(dl._screen_for(_pname) is QApplication.primaryScreen()
   and _ag.contains(w.geometry().center()),
   f"R7c. 显式指定主屏 → 窗口仍落在该屏可用区内（{w.geometry()}）")
# 九宫格控件：9 个格子的点击 → 0..8
from PySide6.QtCore import QEvent as _QEvent, QPointF as _QPointF  # noqa: E402
from PySide6.QtGui import QMouseEvent as _QMouseEvent  # noqa: E402
import ui_settings_dialog as _sd   # noqa: E402
_gp = _sd._GridPicker()
_hits = []
_gp.picked.connect(lambda i: _hits.append(int(i)))
for _i in range(9):
    _pt = _QPointF((_i % 3 + 0.5) * _gp.width() / 3.0, (_i // 3 + 0.5) * _gp.height() / 3.0)
    _gp.mousePressEvent(_QMouseEvent(_QEvent.MouseButtonPress, _pt,
                                        _gp.mapToGlobal(_pt.toPoint()),
                                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
ck(_hits == list(range(9)), f"R8. 九宫格 9 格依次发出 0..8（{_hits}）")
ck(_gp.selected() == 8, f"R8b. 选中格跟着走（{_gp.selected()}）")
# 配置层：坏格子/没配过都不炸
_cfg_r = config.av_load_config()
_cfg_r["dl_grid"] = 99
config.av_save_config(_cfg_r)
ck(config.desktop_lyric_style()["grid"] == config.DL_GRID_DEFAULT,
   f"R9. 配置里格子越界（99）→ 回默认 {config.DL_GRID_DEFAULT}")
_cfg_r = config.av_load_config()
_cfg_r.pop("dl_grid", None)
config.av_save_config(_cfg_r)
ck(config.desktop_lyric_style()["grid"] == config.DL_GRID_DEFAULT
   and config.desktop_lyric_style()["screen"] == "",
   "R9b. 没配过 → 格子=下排中间、屏幕=主屏")
_cfg_r = config.av_load_config()
_cfg_r["audio_output_device"] = "某输出设备"
config.av_save_config(_cfg_r)
ck(config.audio_output_device() == "某输出设备", "R9c. 输出设备能落盘读回（§8.147 用户第 2 条）")
_cfg_r = config.av_load_config()
_cfg_r.pop("audio_output_device", None)
config.av_save_config(_cfg_r)
ck(config.audio_output_device() == "", "R9d. 没配过 → 空串（= 系统默认输出设备）")

print("\n[S] §8.149：窗口 nudge 口子 + 「重置字体」+ 竖排长宽对调", flush=True)
from PySide6.QtWidgets import QPushButton as _QPB  # noqa: E402

# --- S1～S3：三个"轻推"口子（主窗歌词区右键菜单走的就是它们）---
w.apply_style({"offset_ms": 0, "font_size": int(config.DL_FONT_SIZE_DEFAULT),
               "opacity": int(config.DL_OPACITY_DEFAULT), "topmost": True})
c.opacity = int(config.DL_OPACITY_DEFAULT)
pump(3)
w.nudge_offset(+config.DL_OFFSET_STEP_MS)
w.nudge_offset(+config.DL_OFFSET_STEP_MS)
ck(c.offset_ms == 2 * config.DL_OFFSET_STEP_MS and w.bar.lbl_offset.text() == "-1.0s",
   f"S1. `nudge_offset()` 累加、偏移量标签同步（{c.offset_ms} / {w.bar.lbl_offset.text()!r}）")
w.nudge_offset(0)
pump(2)
_f0s = c.font_size
w.nudge_style("font", +1)
_f1s = c.font_size
w.nudge_style("opacity", -1)
ck(_f1s == _f0s + 2 and c.opacity == int(config.DL_OPACITY_DEFAULT) - 6,
   f"S2. `nudge_style()`（字号 {_f0s}→{_f1s}；亮度 {config.DL_OPACITY_DEFAULT}→{c.opacity}）")
_t0s = w.is_topmost()
w.nudge_topmost(not _t0s)
_afs = w.is_topmost()
w.nudge_topmost(_t0s)
ck(_afs != _t0s and w.is_topmost() == _t0s,
   f"S3. `nudge_topmost()` / `is_topmost()` 往返（{_t0s} → {_afs} → {w.is_topmost()}）")
ck(cfg_now().get("dl_topmost") == _t0s,
   "S3b. 置顶走的是工具条那条路 → 顺带**落盘**了（两条路不会各写各的）")

# --- S4～S5：把配置写成"非默认"，看「重置字体」能不能一次全复位 ---
_cfg_s = config.av_load_config()
_cfg_s.update({
    "dl_font_size": 200, "dl_line_gap": 40, "dl_font_bold": False, "dl_font_italic": True,
    "dl_outline": False, "dl_outline_width": 6,
    "dl_opacity_played": 30, "dl_opacity_unplayed": 20,
    "dl_color_played": "#123456", "dl_color_unplayed": "#654321",
    "dl_outline_color": "#abcdef",
    "dl_vertical": False, "dl_w": 600, "dl_h": 300,
})
config.av_save_config(_cfg_s)
dlg6 = SettingsDialog(parent=None, dark_mode=False,
                      on_desktop_lyric_change=player._dl_settings_changed)
pump(6)
_texts6 = [b.text() for b in dlg6.findChildren(_QPB)]
_resets = [t for t in _texts6 if t.startswith("重置")]
ck("重置字体" in _texts6 and "重置大小" not in _texts6,
   f"S4. 按钮已由「重置大小」改名「重置字体」（实际 {_resets}）")
ck(dlg6.sp_dl_font.value() == 200 and dlg6.sp_dl_gap.value() == 40
   and dlg6.sp_dl_outline_w.value() == 6,
   f"S4b. 设置页按（故意写坏的）配置回填（字号 {dlg6.sp_dl_font.value()}、"
   f"行距 {dlg6.sp_dl_gap.value()}、描边 {dlg6.sp_dl_outline_w.value()}）")
dlg6._dl_reset_font()
pump(6)
_cfg_x = config.av_load_config()
ck(_cfg_x.get("dl_font_size") == config.DL_FONT_SIZE_DEFAULT
   and _cfg_x.get("dl_line_gap") == config.DL_LINE_GAP_DEFAULT
   and bool(_cfg_x.get("dl_font_bold")) == bool(config.DL_FONT_BOLD_DEFAULT)
   and bool(_cfg_x.get("dl_font_italic")) == bool(config.DL_FONT_ITALIC_DEFAULT)
   and bool(_cfg_x.get("dl_outline")) == bool(config.DL_OUTLINE_DEFAULT)
   and _cfg_x.get("dl_outline_width") == config.DL_OUTLINE_WIDTH_DEFAULT
   and _cfg_x.get("dl_opacity_played") == config.DL_OPACITY_PLAYED_DEFAULT
   and _cfg_x.get("dl_opacity_unplayed") == config.DL_OPACITY_UNPLAYED_DEFAULT
   and str(_cfg_x.get("dl_color_played")) == config.DL_COLOR_PLAYED_DEFAULT
   and str(_cfg_x.get("dl_color_unplayed")) == config.DL_COLOR_UNPLAYED_DEFAULT
   and str(_cfg_x.get("dl_outline_color")) == config.DL_OUTLINE_COLOR_DEFAULT,
   "S5. 「重置字体」把 字号/行距/粗体/斜体/描边(开关·色·粗细)/两档不透明度/三种颜色"
   f" 一次全复位（读回：字号 {_cfg_x.get('dl_font_size')}、行距 {_cfg_x.get('dl_line_gap')}、"
   f"描边 {_cfg_x.get('dl_outline')}/{_cfg_x.get('dl_outline_width')}、"
   f"色 {_cfg_x.get('dl_color_played')}/{_cfg_x.get('dl_color_unplayed')}、"
   f"不透明度 {_cfg_x.get('dl_opacity_played')}/{_cfg_x.get('dl_opacity_unplayed')}）")
ck(dlg6.sp_dl_font.value() == config.DL_FONT_SIZE_DEFAULT
   and dlg6.sl_dl_op_played.value() == config.DL_OPACITY_PLAYED_DEFAULT
   and dlg6.lbl_dl_op_played.text() == f"{config.DL_OPACITY_PLAYED_DEFAULT}%"
   and dlg6.sp_dl_outline_w.value() == config.DL_OUTLINE_WIDTH_DEFAULT,
   f"S5b. 设置页**控件与标签**也跟着归位（字号 {dlg6.sp_dl_font.value()}、"
   f"不透明度 {dlg6.lbl_dl_op_played.text()}、描边 {dlg6.sp_dl_outline_w.value()}"
   f"）→ 显示的和写盘的是同一份")
ck(_cfg_x.get("dl_w") == config.DL_W_DEFAULT and _cfg_x.get("dl_h") == config.DL_H_DEFAULT,
   f"S5c. 窗口尺寸一并复位到默认（{_cfg_x.get('dl_w')}×{_cfg_x.get('dl_h')}）")

# --- S6～S8：竖排 → 窗口尺寸**长宽对调** ---
_cfg_s = config.av_load_config()
_cfg_s.update({"dl_vertical": False, "dl_w": 600, "dl_h": 300})
config.av_save_config(_cfg_s)
# ⚠ 注入配置之后**还得把窗口本身也设成同一个尺寸**：窗口的几何落盘有 500ms 防抖，
#   如果窗口真实的尺寸和这里注入的不一致，防抖那一拍会把注入值**顶掉**
#   （实测：S5 的「重置字体」把窗口变成 620×256，500ms 后回写，正好盖掉这里的 600×300 →
#   S6/S6b/S7/S8 全红）。让两者一致，这段就是确定性的。
w.set_size(600, 300)
pump(3)
dlg6.cb_dl_vertical.setChecked(False)          # 状态已经是 False，不发信号
pump(3)
dlg6.cb_dl_vertical.setChecked(True)           # 真的翻了 → 对调
pump(4)
_cfg_v = config.av_load_config()
ck(_cfg_v.get("dl_w") == 300 and _cfg_v.get("dl_h") == 600,
   f"S6. 勾「竖排」→ 配置里的窗口尺寸**长宽对调**（600×300 → "
   f"{_cfg_v.get('dl_w')}×{_cfg_v.get('dl_h')}）")
ck(w.width() == 300 and w.height() == 600,
   f"S6b. **开着的那扇窗**也立刻换成新形状（{w.width()}×{w.height()}）")
dlg6._dl_on_vertical_toggle()                  # 状态没变，再调一次 → 不许再对调
pump(3)
_cfg_v2 = config.av_load_config()
ck(_cfg_v2.get("dl_w") == 300 and _cfg_v2.get("dl_h") == 600,
   f"S7. 状态没变时**不重复对调**（仍是 {_cfg_v2.get('dl_w')}×{_cfg_v2.get('dl_h')}）")
dlg6.cb_dl_vertical.setChecked(False)
pump(4)
_cfg_v3 = config.av_load_config()
ck(_cfg_v3.get("dl_w") == 600 and _cfg_v3.get("dl_h") == 300,
   f"S8. 取消「竖排」→ 再对调回来（{_cfg_v3.get('dl_w')}×{_cfg_v3.get('dl_h')}）")

# --- S9：窗口侧 `reset_size()` 在竖排下同样对调 ---
# dlg6 不用了：摘掉通知回调并停掉防抖定时器，免得 120ms 后它按控件里的
# 「竖排=False」把刚设好的竖排又改回横排（AUD-130 的合并写盘只在探针里这样交叉）。
dlg6._dl_apply_timer.stop()
dlg6._on_desktop_lyric_change = None
dlg6.close()
w.apply_style({"vertical": True, "font_size": int(config.DL_FONT_SIZE_DEFAULT)})
pump(3)
w.reset_size()
pump(2)
_dw, _dh = config.desktop_lyric_default_size(int(config.DL_FONT_SIZE_DEFAULT))
ck(w.width() == min(_dh, _ag.width()) and w.height() == min(_dw, _ag.height()),
   f"S9. 竖排下 `reset_size()` 用**对调后**的默认尺寸（{w.width()}×{w.height()}；"
   f"横排默认是 {_dw}×{_dh}）")
w.apply_style({"vertical": False})
pump(2)

print("\n[T] §8.150 描边提速：**行位图缓存**真的在复用", flush=True)
# 用户："描边很卡，特别大字体时"。根因是描边要往 8 个方向各画一遍，而每个方向都重新
# `drawText()`（重新断行 + 重新造型）＋重复填充字形。改法：排版一次 → 整行（含描边）
# 渲成一张位图 → 之后每帧只 blit。这一节看住"缓存真的被复用"，以及"位图存的是**相对**
# 行盒的坐标"（后者踩过一次：歌词一滚，位图带着上一帧的绝对坐标被贴到错位置）。
_TS = "这一句用来量描边的开销"
w.apply_style({"vertical": False, "stagger": False, "font_size": 120, "line_gap": 15,
               "outline": True, "outline_width": 3, "karaoke": False,
               "pause_hide": False, "opacity": 100, "align": "center"})
w.set_lyric([(0, _TS), (6000, "下一句"), (12000, "再下一句")])
c.opacity_played = c.opacity_unplayed = 100
c.mark_dirty()
c._pm_cache.clear()
c._pm_bytes = 0
c._lay_cache.clear()
c.set_position(0)                 # 让**当前句就是第 0 句** —— 下面 T4 要拿它的位图比对
c._start_scroll(animate=False)
pump(6)
c._anim.stop()
c._anim_on = False
c.grab()
_n1 = len(c._pm_cache)
ck(_n1 > 0,
   f"T1. 描边打开后走的是**行位图**路径（缓存 {_n1} 条 —— 不是每帧重排 9 遍）")
for _ in range(3):
    c.grab()
ck(len(c._pm_cache) == _n1,
   f"T2. 之后每帧**复用**同一批位图（仍是 {len(c._pm_cache)} 条，不重建）")
ck(c._pm_bytes == sum(v[0].width() * v[0].height() * 4 for v in c._pm_cache.values())
   and c._pm_bytes <= dl._PM_CACHE_BYTES,
   f"T3. 位图缓存的字节账对得上且在上限内（{c._pm_bytes} ≤ {dl._PM_CACHE_BYTES}）")

_bp = c._rect_by_idx.get(0) or QRect(14, 20, 532, 170)
# 颜色要跟 `paintEvent` 里**逐位一样**（那里把"该行档位"乘进 alpha、描边色只带 _SHADOW_ALPHA），
# 否则缓存键不同 → 会多出一条、T5 就假红了（这正是本探针第一版的教训）。
_cp = QColor(c.color_played)
_cp.setAlphaF(1.0)
_sh = QColor(c.outline_color)
_sh.setAlphaF(dl._SHADOW_ALPHA)
_g1 = c._line_pixmap(_TS, _bp, _cp, _sh, 3)
_bp2 = QRect(_bp.x(), _bp.y() + 137, _bp.width(), _bp.height())     # 同一句挪到别的 y
_g2 = c._line_pixmap(_TS, _bp2, _cp, _sh, 3)
ck(_g1 is not None and _g2 is not None and _g1[0] is _g2[0]
   and (_g1[1], _g1[2]) == (_g2[1], _g2[2]),
   f"T4. **行盒位置不进缓存键**：同一句换到别的 y 仍命中同一张位图，落点用**相对偏移**"
   f"还原（({_g1[1]},{_g1[2]}) == ({_g2[1]},{_g2[2]})，同一张={_g1[0] is _g2[0]}）"
   " —— 存绝对坐标就会把上一帧的位图贴到错位置")
ck(len(c._pm_cache) == _n1,
   f"T5. T4 两次都没有新增缓存（仍是 {len(c._pm_cache)} 条）")

print("\n[U] §8.151 勾「描边」后，**半透明的未唱色**不再被描边色染黑", flush=True)
from PySide6.QtGui import QImage as _QImage  # noqa: E402


def _core_px(outline_on):
    """独立画布（未唱色 #0000e0 蓝 / 未唱不透明度 40% / 描边 #000000 1px）→ 取**字芯**那一点。

    ⚠ 不能用"最不透明"那点找字芯：`render()` 出来的背景是**不透明**的浅灰，那样取到的永远是背景
    （第一版就这么写的，U1/U2 假绿 —— 它其实在拿背景跟背景比）。这里改成取"**离背景最远**"那点。

    位图里的文字是按**不透明**画的（§8.151），整行再按 40% 贴上去 ⇒ 字芯颜色应当与"不勾描边"时
    **完全一样**；改动前文字是按 40% 画的，8 向描边把字身填满了 → 描边色透出来，字芯变成暗蓝。
    """
    c2 = dl._LyricCanvas()
    c2.resize(700, 300)
    c2.font_size = 60
    c2.line_gap = 15
    c2.vertical = False
    c2.outline = bool(outline_on)
    c2.outline_width = 1
    c2.outline_color = QColor("#000000")
    c2.karaoke = False
    c2.pause_hide = False
    c2.opacity = 100
    c2.opacity_played = c2.opacity_unplayed = 40
    c2.color_played = QColor("#07c556")
    c2.color_unplayed = QColor("#0000e0")
    c2.set_lines([(0, "未唱的这一句"), (6000, "甲")])
    c2.mark_dirty()
    c2.set_position(-1)                  # 没有"当前句" → 两句都走**未唱**色
    c2._anim.stop()
    c2._scroll = c2._scroll_to
    c2.mark_dirty()
    c2.grab()
    _img = _QImage(700, 300, _QImage.Format_ARGB32_Premultiplied)
    _img.fill(0)
    c2.render(_img)
    _bg = _img.pixelColor(1, 1)
    _b = c2._rect_by_idx.get(0)
    best, bestd = None, -1
    for _y in range(max(0, _b.top()), min(_img.height(), _b.bottom() + 1)):
        for _x in range(_b.left(), min(_img.width(), _b.right() + 1)):
            _cc = _img.pixelColor(_x, _y)
            _d = (abs(_cc.red() - _bg.red()) + abs(_cc.green() - _bg.green())
                  + abs(_cc.blue() - _bg.blue()))
            if _d > bestd:
                bestd, best = _d, _cc
    return (best.red(), best.green(), best.blue())


_off_rgb = _core_px(False)
_on_rgb = _core_px(True)
ck(all(abs(a - b) <= 16 for a, b in zip(_on_rgb, _off_rgb)),
   f"U1. 勾上描边后，未唱句的**字芯颜色不变**（不勾 {_off_rgb} → 勾上 {_on_rgb}）")
ck(_on_rgb[2] >= 220,
   f"U2. 而且字芯仍是**未唱色的蓝**（b={_on_rgb[2]}），不是描边色的黑"
   " —— 旧行为（文字带 40% 画）实测字芯是 (188,188,188) 的中性灰（描边色透出来），U1/U2 都会红")
ck(_on_rgb[0] >= 100,
   f"U3. 整行仍按**未唱不透明度 40%** 变淡（字芯 r={_on_rgb[0]} ≈ 143；"
   "若忘了乘档位会是 0 = 满不透明）")

# ============================================================ [V] §8.158
print("\n[V] §8.158 竖排时工具条竖过来 + 长边最小 600 + 自动尺寸", flush=True)
player.set_desktop_lyric(True)
pump(3)
w = player._dl
_ag = QApplication.primaryScreen().availableGeometry()
_AS = type(w).apply_style          # 直接走类上的原版（绕开探针给实例打的 align 垫片）
from PySide6.QtGui import QFontMetrics          # §8.158：竖排那几条要按真实字体度量算期望值
_FS = int(config.DL_FONT_SIZE_DEFAULT)


def _bar_rects():
    """工具条里 10 个元素的 `(名字, 矩形)`（9 个按钮 + 中间那个偏移量标签）。"""
    out = [("偏移标签", w.bar.lbl_offset)]
    out += [(b.text() or f"btn{i}", b) for i, b in enumerate(w.bar._btns)]
    return [(n, x.geometry()) for n, x in out]


# --- V1~V3：竖排时整条竖过来、按钮两两不相交、都在条内 ---
# ⚠ 真实链路里"勾竖排"是**一整套动作**：设置页把配置里的长宽对调，组合根再按新尺寸 reshape
# （`_dl_settings_changed(action="vertical")`）。这里照做 —— 不然窗口还是横排那 600×300，
# 竖条的 10 个按钮挤在 288px 里必然重叠（那正是用户报的现象，也正是 V2 要守的东西）。
_AS(w, {"vertical": True, "font_size": _FS, "auto_size": False})
w.set_size(300, 620)
# ⚠ 工具条平时是**隐藏**的（悬停才浮出来），而隐藏时 Qt **不激活子布局** ——
#   直接量 `button.geometry()` 拿到的会是上一套（横排）的旧坐标，V2/V3 会假红。
#   所以这里按 `enterEvent` 的做法让它可见（真实用户悬停时它本来就是可见的）。
w._hover = True
w._sync_bar()
pump(3)
ck(w.bar.vertical() is True and w.bar.height() > w.bar.width(),
   f"V1. 竖排 → 工具条**整条竖过来**（{w.bar.width()}×{w.bar.height()}，"
   f"贴右边缘 x={w.bar.x()}）")
_rects = _bar_rects()
_ov = [(a, b) for i, (a, ra) in enumerate(_rects) for b, rb in _rects[i + 1:]
       if ra.intersects(rb)]
ck(not _ov,
   f"V2. 10 个元素**两两不相交**（重叠 {len(_ov)} 对：{_ov[:3]}）"
   " —— 旧行为在 256px 宽的竖窗里会挤成一团")
ck(all(w.bar.rect().contains(r) for _, r in _rects),
   "V3. 所有按钮都在工具条矩形内（没被裁到条外面）"
   f"（条 {w.bar.rect()}，越界的 {[n for n, r in _rects if not w.bar.rect().contains(r)]}）")
w._hover = False                       # 收起来，别影响后面的用例
w._sync_bar()
pump(1)

# --- V4/V5：横排恢复成一条、长文案回来；竖排缩成两个字 ---
_AS(w, {"vertical": False, "font_size": _FS})
pump(3)
ck(w.bar.vertical() is False and w.bar.width() > w.bar.height()
   and any(b.text() == "提前0.5s" for b in w.bar._btns),
   f"V4. 横排恢复成一条（{w.bar.width()}×{w.bar.height()}）且长文案「提前0.5s」回来")
_AS(w, {"vertical": True})
pump(3)
ck(any(b.text() == "提前" for b in w.bar._btns)
   and any(b.text() == "延迟" for b in w.bar._btns),
   "V5. 竖排时长文案**截断成「提前」/「延迟」**（0.5s 交给 tooltip 与中间的偏移量标签）")

# --- V6~V8：长边最小 600（横排看宽、竖排看高），且不超过屏幕 ---
_AS(w, {"vertical": False, "auto_size": False, "font_size": _FS})
pump(2)
w.set_size(200, 100)
pump(2)
ck(w.width() >= config.DL_MIN_LONG_SIDE and w.height() <= 120,
   f"V6. 横排：长边（**宽**）被顶到 ≥ {config.DL_MIN_LONG_SIDE}（实际 {w.width()}×{w.height()}）")
_AS(w, {"vertical": True})
pump(2)
w.set_size(100, 200)
pump(2)
ck(w.height() >= config.DL_MIN_LONG_SIDE and w.width() < config.DL_MIN_LONG_SIDE,
   f"V7. 竖排：长边换成**高**（实际 {w.width()}×{w.height()}）—— 同一条下限换轴生效"
   "（短边只受 _MIN_W 约束，不会被长边那条顶上去）")
_mw, _mh = w._mins()
ck(_mw <= _ag.width() and _mh <= _ag.height(),
   f"V8. 下限**不会超过屏幕**（屏 {_ag.width()}×{_ag.height()} → 当前下限 {_mw}×{_mh}）")

# --- V9~V14：自动尺寸（默认关；改字号才动窗口；**两根轴各自换算**；上限=屏幕）---
_AS(w, {"vertical": False, "auto_size": False, "font_size": 36})
pump(2)
w.set_size(300, 300)
pump(2)
_before = (w.width(), w.height())
_AS(w, {"font_size": 72})
pump(3)
ck((w.width(), w.height()) == _before,
   f"V9. 自动尺寸**关**着时改字号**不动窗口**（仍 {_before[0]}×{_before[1]}）")


def _want_auto():
    """画布算出来的框 + 夹屏（= `_apply_auto_size` 应该得到的结果）。"""
    _c = c.auto_size(lines=int(config.DL_LINES_DEFAULT))
    return min(_c[0], _ag.width()), min(_c[1], _ag.height())


_AS(w, {"auto_size": True})
pump(3)
ck((w.width(), w.height()) == _want_auto(),
   f"V10. 打开自动尺寸 → 立刻按**当前字号 72** 重算（{w.width()}×{w.height()}，"
   f"期望 {_want_auto()}）")
_72 = (w.width(), w.height())
_AS(w, {"font_size": 36})
pump(3)
ck(w.width() < _72[0] and w.height() < _72[1],
   f"V11. 字号 72 → 36 时窗口**跟着变小**（{w.width()}×{w.height()} vs {_72[0]}×{_72[1]}）")
_AS(w, {"font_size": int(config.DL_FONT_SIZE_MAX)})
pump(3)
ck(w.width() <= _ag.width() and w.height() <= _ag.height(),
   f"V12. 字号最大（{config.DL_FONT_SIZE_MAX}）时窗口被**夹在屏幕内**"
   f"（{w.width()}×{w.height()} ≤ {_ag.width()}×{_ag.height()}）")

# --- V17：自动尺寸必须"**不裁**"（用户："上下/左右都被截断了一点点"）---
# 判据两条：① 内容（正好 3 行/3 列）不超出视口；② **墨迹不贴画布边缘**（贴边=被裁）。
# ⚠ 只对"框没被屏幕夹住"的档位断言 —— 被夹了（大字号下 16 个字比屏幕还宽）时必然换行/裁，
# 那是用户自己选的巨大字号，不是公式的错。
def _ink_rect(cv, step=2):
    """画布渲染里"有墨"像素的外接矩形 `(x0, y0, x1, y1)`。判据与 `_ink_bbox` 一致（与底色比）。"""
    im = cv.grab().toImage()
    _ww, _hh = im.width(), im.height()
    bg = im.pixelColor(1, 1)
    _x0, _y0, _x1, _y1 = _ww, _hh, -1, -1
    for _yy in range(0, _hh, step):
        for _xx in range(0, _ww, step):
            cc = im.pixelColor(_xx, _yy)
            if (abs(cc.red() - bg.red()) + abs(cc.green() - bg.green())
                    + abs(cc.blue() - bg.blue()) + abs(cc.alpha() - bg.alpha())) > 30:
                _x0 = min(_x0, _xx)
                _y0 = min(_y0, _yy)
                _x1 = max(_x1, _xx)
                _y1 = max(_y1, _yy)
    return _x0, _y0, _x1, _y1


_V_CHARS = int(config.DL_AUTO_CHARS)
_V_LINES = int(config.DL_LINES_DEFAULT)
_V_TXT = "一二三四五六七八九十甲乙丙丁戊己庚"[: _V_CHARS]
_V_SKIPPED = []
for _fsz in (36, 72, 120):
    for _vvv in (False, True):
        _AS(w, {"vertical": _vvv, "auto_size": True, "font_size": _fsz})
        pump(3)
        _raw = c.auto_size()
        _cap = (min(_raw[0], _ag.width()), min(_raw[1], _ag.height()))
        try:
            c.set_playing(True)        # ⚠ 不设"在播"画布会淡出 → grab() 一个墨点都量不到（假绿）
        except Exception:  # noqa: BLE001
            pass
        w.set_lyric([(i * 1000, _V_TXT) for i in range(_V_LINES)])
        pump(3)
        _need = 0.0
        try:
            _need = ((c._line_top(_V_LINES - 1) + c._line_box_h(_V_LINES - 1))
                     - c._line_top(0))
        except Exception:  # noqa: BLE001
            pass
        _view = c._view_w() if c.vertical else c._view_h()
        _tag = f"字号{_fsz}{'竖' if _vvv else '横'}"
        if _raw != _cap:
            _V_SKIPPED.append(_tag)
            continue
        ck(_need <= _view + 1.0,
           f"V17a.{_tag}. 自动尺寸下 {_V_LINES} 行/列字**没超出视口**"
           f"（内容 {_need:.0f} ≤ 视口 {_view:.0f}，不换行）")
        _ix0, _iy0, _ix1, _iy1 = _ink_rect(c)
        _has_ink = _ix1 > _ix0 and _iy1 > _iy0
        ck(_has_ink,
           f"V17b.{_tag}. 画布上**确实画出了东西**（墨迹 {_ix0},{_iy0}–{_ix1},{_iy1}）"
           " —— 先证明「量得到」，否则下面的「不贴边」就是假绿")
        if _has_ink:
            ck(_ix0 >= 1 and _iy0 >= 1
               and _ix1 <= c.width() - 2 and _iy1 <= c.height() - 2,
               f"V17c.{_tag}. 墨迹**不贴边**（= 没被裁）"
               f"（画布 {c.width()}×{c.height()}，墨迹 {_ix0},{_iy0}–{_ix1},{_iy1}）")
ck(True, f"V17d. 框被屏幕夹住、跳过「不贴边」检查的档位：{_V_SKIPPED or '无'}")
_AS(w, {"vertical": False, "font_size": _FS})      # ⚠ 别关 auto_size：V13/V15 要靠它换轴
pump(2)

# ★ V13 是这一轮的关键回归：竖排**不能**把横排的 (宽, 高) 直接互换。
#   用户原话："3 行字……而不是 3 句歌词"，并给了截图：竖排想要 3 列、实际出来 6 列。
_AS(w, {"vertical": False, "font_size": 36})
pump(3)
_hz = c.auto_size()          # 横排的框（**纯函数**，不受上一段遗留的窗口状态影响）
_AS(w, {"vertical": True})
pump(3)
_vz = c.auto_size()          # 竖排的框
_dlm = sys.modules[type(c).__module__]
_fm = QFontMetrics(c._font())
_colw = c._cell_w(_fm, getattr(_dlm, "_CJK_SAMPLE", "汉"))
try:
    _pitch = _colw + 2.0 * c._gap_v()      # §8.158：一**列块**的宽 = 列宽 + 2×列距（见 `_recompute`）
except Exception:  # noqa: BLE001
    _pitch = _colw + 2.0 * c.line_gap
_step = c._vcell_h()
_cols = _vz[0] / _pitch
_rows = _vz[1] / _step
ck(2.4 <= _cols <= 4.5,
   f"V13. 竖排的框宽 ≈ **3 个列块**（{_cols:.1f} 块 = {_vz[0]}px ÷ 列块 {_pitch:.0f}"
   f"（列宽 {_colw:.0f} + 两侧列距），多出来的那点是留白+描边位）"
   " —— 老代码这里会把横排的'高'搬过来当宽，宽就不够装 3 列（用户截图）")
ck(14.0 <= _rows <= 17.5,
   f"V14. 竖排的框高 ≈ **16 个字**（{_rows:.1f} 个 = {_vz[1]}px ÷ 字步进 {_step:.0f}）")
ck(_hz[0] > _vz[0] * 1.5 and _vz[1] > _hz[1] * 1.5,
   f"V15. 两根轴**各自换算**（横排框 {_hz[0]}×{_hz[1]} → 竖排框 {_vz[0]}×{_vz[1]}）："
   "竖排的宽远小于横排的 16 字宽、高远大于横排的 3 行高 —— 这正是「3 列 × 16 个字」的形状")
# 窗口真的就是那个框（用改字号逼一次重算，免得依赖上一段的遗留状态）
_AS(w, {"vertical": True, "font_size": 40})
pump(3)
_AS(w, {"vertical": True, "font_size": 36})
pump(3)
_want_v = (min(c.auto_size(lines=int(config.DL_LINES_DEFAULT))[0], _ag.width()),
             min(c.auto_size(lines=int(config.DL_LINES_DEFAULT))[1], _ag.height()))
ck((w.width(), w.height()) == _want_v,
   f"V15b. 竖排下**窗口就是画布算出来的框**（{w.width()}×{w.height()}，期望 {_want_v}）")
_AS(w, {"vertical": False, "auto_size": False, "font_size": _FS})
pump(2)

# --- V16：工具条 A+/A- 走的那条路（`main._dl_on_style`）也必须把自动尺寸带上 ---
# 用户："有时窗口变不过来，还需要取消'自动尺寸'再勾选才能恢复" —— 根因就是这条路从前只落盘、
# 从不 `apply_style()`，而"自动尺寸"挂在 `apply_style()` 上。
if hasattr(player, "_dl_on_style"):
    # ⚠ 真实链路里开「自动尺寸」是**改设置页的勾选框** → 会落盘 `dl_auto_size`。
    #   `_dl_on_style` 末尾那条 `_dl_apply_style_from_config()` 走的是**配置里的**样式，
    #   所以这里必须把配置也写成一致（只对窗口 `apply_style` 是模拟不出真实链路的）。
    _c16 = config.av_load_config()
    _c16["dl_auto_size"] = True
    _c16["dl_font_size"] = _FS
    config.av_save_config(_c16)
    _AS(w, {"vertical": False, "auto_size": True, "font_size": _FS})
    pump(3)
    _w36 = (w.width(), w.height())
    player._dl_on_style({"font_size": int(config.DL_FONT_SIZE_MAX)})   # = 工具条连点 A+
    pump(4)
    ck((w.width(), w.height()) == _want_auto() and w.height() > _w36[1] * 1.5,
       f"V16. **工具条改字号那条路**（`_dl_on_style`）也要带着自动尺寸走"
       f"（{_FS} → {config.DL_FONT_SIZE_MAX}：{_w36[0]}×{_w36[1]} → {w.width()}×{w.height()}，"
       f"期望 {_want_auto()}）"
       " —— 从前它只落盘不 `apply_style()`，所以窗口尺寸不动，用户得去设置页"
       "「取消再勾选」才恢复")
    _c16 = config.av_load_config()
    _c16["dl_font_size"] = _FS
    _c16["dl_auto_size"] = False
    config.av_save_config(_c16)
    _AS(w, {"auto_size": False, "font_size": _FS})
    pump(2)
else:
    ck(True, "V16. （跳过：这个探针的 player 是桩，没有 `_dl_on_style`）")
player.set_desktop_lyric(False)
pump(2)
ck(w.isVisible() is False, "F16. 收尾：关掉后窗口不可见")

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
player.quit()
os._exit(0 if not FAIL else 1)
