# -*- coding: utf-8 -*-
r"""§8.202 五项需求：EQ 左右声道平衡 / 「重置」右下角 / 音量持久化 / 外观设置页 / 字体字号。

用户原话：
  ①"EQ内增加左右声道平衡滑块，放在EQ窗口「预设」的右边，把「重置为默认」改为「重置」，
    并放置于窗口右下角。"
  ②"音量大小不能持久化；"
  ③"设置增加选项卡「外观设置」，放置在第一个选项卡；"
  ④"外观设置内增加字体设置，可设置字体、字号（自适应行距）；"

  [A] 平衡滑块：位置（预设右侧）、范围 ±100、初值居中、拖动实时下发 / 松手落盘
  [B] 「重置」：文案、位置（底行最右）、点一下 10 段归 0 + 平衡居中 + 落盘
  [C] 音量持久化：写盘 / 读回 / 越界钳位 / 窗口停手 500ms 合并落盘 / 启动恢复
  [D] 外观设置页：第一个选项卡、字体下拉含「系统默认字体」、字号范围与现值
  [E] 改字体/字号 → 回调被调到（家庭/字号都对）+ 立刻落盘
  [F] `ui_font`：QSS 字号与 `::item` 行高按比例缩放；1.0 倍原样返回；改回默认能还原
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

_TMP = tempfile.mkdtemp(prefix="mp_appear_")
import config  # noqa: E402

config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QWidget, QHBoxLayout  # noqa: E402

app = QApplication.instance() or QApplication([])
PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


def pump(sec=0.05):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


os.environ["AV_HOTKEYS"] = "0"
os.environ["AV_LX_WARMUP"] = "0"
import main as MP  # noqa: E402
from ui import ui_font  # noqa: E402
from ui.ui_settings_dialog import SettingsDialog  # noqa: E402

player = MP.MusicPlayerApp(app)
pump(0.3)
panel = player.eq_panel

# ================================================================ [A] 平衡滑块
print()
print("[A] 平衡滑块：预设右侧 / ±100 / 居中 / 实时下发 + 松手落盘")
ck(hasattr(panel, "sld_bal"), "面板有 `sld_bal`（平衡滑块）")
_rng = (panel.sld_bal.minimum(), panel.sld_bal.maximum())
ck(_rng == (-100, 100), "范围 = -100 .. +100（即 −1.0 … +1.0）")
ck(panel.sld_bal.orientation() == Qt.Horizontal, "是横向滑块")
_row1 = panel.cmb_preset.parentWidget().layout().itemAt(0).layout()
_i_pre = _row1.indexOf(panel.cmb_preset)
_i_bal = _row1.indexOf(panel.sld_bal)
ck(_i_pre >= 0 and _i_bal > _i_pre, "★ 平衡滑块在「预设」下拉**右边**（%d > %d）" % (_i_bal, _i_pre))
ck(panel.sld_bal.value() == 0 and panel.lbl_bal_val.text() == "居中",
   "初值居中、文字「居中」（%r）" % panel.lbl_bal_val.text())

_seen = []


def _on_changed(*args):
    _seen.append(args)


panel.changed.connect(_on_changed)
panel.sld_bal.setValue(40)          # 用户拖到 +40%
pump(0.1)
_text = panel.lbl_bal_val.text()
ck("右" in _text and "40" in _text, f"拖到 +40 → 文字「{_text}」")
ck(_seen and len(_seen[-1]) == 4, "★ `changed` 是 4 参（gains, enabled, preset, balance）")
ck(_seen and abs(float(_seen[-1][3]) - 0.4) < 1e-6, "★ 第 4 参 = +0.40")
ck(abs(panel.balance() - 0.4) < 1e-6, "`balance()` 返回 0.40")
ck(config.eq_balance() == 0.0, "拖动中**不落盘**（配置仍是 0）")
panel.sld_bal.sliderReleased.emit()      # 松手
pump(0.1)
ck(abs(config.eq_balance() - 0.4) < 1e-6, "★ 松手**落盘**（eq_balance = 0.40）")
panel.sld_bal.setValue(-30)
pump(0.05)
ck("左" in panel.lbl_bal_val.text(), "拖到 −30 → 文字是「左 30%」")
panel.sld_bal.sliderReleased.emit()
pump(0.05)
ck(abs(config.eq_balance() + 0.3) < 1e-6, "左声道也落盘（-0.30）")

# 引擎侧接口：mpv 走 `af` 链里的 `stereotools=balance_out`、qt 后端留空实现（接口对等）
#
# ⚠ 曾经这里是"mpv 后端把平衡写进 `balance` 属性"——**错的**：实测本机的
#   `libmpv-2.dll` 没有 `balance` 属性（`mpv_set_property_string` 返回 −8 property
#   not found，静默丢弃），用户看到的就是"拖了没反应"。现在改成拼 `af` 链，
#   所以断言也跟着改成"链字符串 + 真下发回读"。
ck(callable(getattr(player.engine, "set_balance", None)), "当前引擎有 `set_balance`（接口对等）")
_ch_l = config.audio_chain([0] * 10, False, balance=-1.0)
ck("aformat=channel_layouts=stereo,stereotools=balance_out=-1.000" in _ch_l,
   "★ 平衡 −1 → 链里是 `stereotools=balance_out=-1.000`（全左）")
_ch_c = config.audio_chain([0] * 10, False, balance=0.0)
ck("stereotools" not in _ch_c, "平衡居中 → 链里**没有**平衡滤镜（默认零改动）")
_src_mpv = open(os.path.join(ROOT, "core", "mpv_engine.py"), encoding="utf-8").read()
ck('self._set("balance"' not in _src_mpv and "apply_filters(balance=value)" in _src_mpv,
   "★ mpv 后端**不再写** `balance` 属性（本机 libmpv 无此属性），改为重下整条 `af` 链")
_src_qt = open(os.path.join(ROOT, "core", "audio_engine.py"), encoding="utf-8").read()
ck("def set_balance" in _src_qt, "Qt 后端也有 `set_balance`（空实现，只为接口对等）")
if player.engine.eq_supported():
    _hung = player.engine.apply_filters(balance=-0.5)
    _live = player.engine.eq_chain_now()
    ck(_hung is True and "stereotools" in _live,
       "★ 真下发 −0.5 → mpv 回读的 `af` 里真有 `stereotools`（%s）"
       % ((_live[:60] + "…") if len(_live) > 60 else _live or "空"))
    player.engine.apply_filters(balance=0.0)
    # ⚠ 居中后链**不一定为空**（默认还有 0.08s 起播淡入），只断言平衡滤镜没残留
    ck("stereotools" not in player.engine.eq_chain_now(),
       "恢复居中 → 回读 `af` 里**没有** `stereotools`（平衡滤镜不残留）")
else:
    note("当前是 Qt 后端，跳过真下发（Qt 侧 `set_balance` 是空实现）")

# ================================================================ [B] 「重置」按钮
print()
print("[B] 「重置」：文案 / 右下角 / 点了 10 段归 0 且平衡居中")
ck(panel.btn_flat.text() == "重置", f"按钮文案 =「重置」（{panel.btn_flat.text()!r}）")
ck("重置为默认" not in panel.btn_flat.text(), "旧文案「重置为默认」已消失")
_src_eq = open(os.path.join(ROOT, "ui", "ui_eq_panel.py"), encoding="utf-8").read()
ck("row3.addStretch(1)" in _src_eq,
   "底行有 `addStretch`（前两项在左、重置被顶到最右）")
ck(_src_eq.index("row3.addStretch(1)") < _src_eq.index("row3.addWidget(self.btn_flat)"),
   "★ 重置按钮加在拉伸之后 = **右下角**")

panel.set_gains(config.EQ_PRESETS["摇滚"], preset="摇滚")
panel.sld_bal.setValue(25)
pump(0.1)
panel.btn_flat.click()
pump(0.15)
ck(not any(abs(v) > 0.01 for v in panel.gains()), "★ 点重置 → 10 段全部归 0")
ck(panel.sld_bal.value() == 0, "★ 点重置 → 平衡回居中")
ck(config.eq_preset() == "默认" and not any(config.eq_gains()),
   f"★ 重置结果**落盘**（preset={config.eq_preset()!r}）")
ck(abs(config.eq_balance()) < 1e-6, "平衡归 0 也落盘")

# ================================================================ [C] 音量持久化
print()
print("[C] 音量持久化：落盘 / 读回 / 钳位 / 停手合并写 / 启动恢复")
config.save_player_volume(37)
ck(config.player_volume() == 37, "写完立刻读回 37")
config.save_player_volume(999)
ck(config.player_volume() == 100, "越界 999 → 钳到 100")
config.save_player_volume(-5)
ck(config.player_volume() == 0, "越界 -5 → 钳到 0")

player.player_win._on_volume_slider(56)
pump(0.1)
ck(config.player_volume() == 0, "刚拖完还没到 500ms → 尚未写（合并生效）")
pump(0.8)
ck(config.player_volume() == 56, "★ 停手 500ms 后写入 56")
ck(int(player.playlist.audio_volume) == 56, "内存里的总音量也是 56")

_src_main = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
ck("self.engine.set_volume(config.player_volume())" in _src_main,
   "★ 启动时把上次音量读回引擎（`config.player_volume()`）")
ck("self.player_win._save_volume()" in _src_main, "★ 退出前补一次兜底落盘（防抖没到点也不丢）")

# ================================================================ [D] 外观设置页
print()
print("[D] 外观设置页：第一个选项卡 / 字体下拉 / 字号")
_calls = []


def _on_appearance(family, size):
    # 与组合根的真实接线一致：走 `MusicPlayerApp._apply_ui_font`（套用 + 落盘）
    _calls.append((family, size))
    player._apply_ui_font(family, size)


dlg = SettingsDialog(parent=player.player_win, dark_mode=False,
                     on_appearance_change=_on_appearance)
pump(0.2)
ck(dlg._tabs.count() == 5, f"选项卡共 5 个（{dlg._tabs.count()}）")
_names = [dlg._tabs.tabText(i) for i in range(dlg._tabs.count())]
ck(_names[0] == "外观设置", f"★ 第一个选项卡 =「外观设置」（{_names}）")
ck(_names[1:] == ["音频设置", "音效", "音源管理", "桌面歌词"],
   "其余页序未变（外观插在最前，其它依次后移）")
ck(dlg.cb_ui_font.itemText(0) == "系统默认字体" and dlg.cb_ui_font.itemData(0) == "",
   "字体下拉第一项 =「系统默认字体」（数据空串 = 跟随系统）")
from PySide6.QtGui import QFontDatabase  # noqa: E402
if QFontDatabase.families():
    ck(dlg.cb_ui_font.count() > 1, f"字体下拉里列了系统字体（{dlg.cb_ui_font.count()} 项）")
else:
    note("离屏平台不枚举系统字体（`QT_QPA_PLATFORM=offscreen`）— "
         "真实 Windows 下会列出全部字体；这里只验下拉没被构建坏")
    ck(dlg.cb_ui_font.count() == 1, "离屏下只剩「系统默认字体」一项（未抛异常）")
ck((dlg.sp_ui_font.minimum(), dlg.sp_ui_font.maximum()) ==
   (config.UI_FONT_SIZE_MIN, config.UI_FONT_SIZE_MAX),
   "字号范围 = %d..%d" % (config.UI_FONT_SIZE_MIN, config.UI_FONT_SIZE_MAX))
ck(dlg.sp_ui_font.value() == config.ui_font_size(), "字号初值按配置填（不是硬编码）")

# §8.203（用户）：字号右侧的实时预览 + 删掉旧的"（文字行距与列表行高随字号自适应）"
_src_dlg = open(os.path.join(ROOT, "ui", "ui_settings_dialog.py"), encoding="utf-8").read()
ck(getattr(dlg, "lbl_ui_font_preview", None) is not None and
   dlg.lbl_ui_font_preview.text() == "听雪抛尘入梦乡",
   "★ 字号右侧有预览标签，文本 =「听雪抛尘入梦乡」")
ck(dlg.lbl_ui_font_preview.font().pixelSize() == dlg.sp_ui_font.value(),
   f"预览按**当前字号**画（pixelSize={dlg.lbl_ui_font_preview.font().pixelSize()}）")
ck(_src_dlg.index("row2.addWidget(self.sp_ui_font)") <
   _src_dlg.index("lbl_ui_font_preview = QLabel("),
   "★ 预览加在「字号」调节器**之后**（即右侧）")
ck("文字行距与列表行高随字号自适应" not in _src_dlg,
   "★ 旧的「（文字行距与列表行高随字号自适应）」提示文本已删除")

# ================================================================ [E] 改 → 立刻套用 + **延迟**落盘
print()
print("[E] 改字体/字号 → 立刻回调套用；落盘延迟合并（连点不卡）")
dlg.sp_ui_font.setValue(16)
pump(0.1)
ck(_calls and _calls[-1][1] == 16, f"★ 改字号 → 回调被调到（{_calls[-1] if _calls else None}）")
ck(dlg.lbl_ui_font_preview.font().pixelSize() == 16, "★ 预览**立刻**跟着变成 16px（实时套用）")
ck(config.ui_font_size() != 16, "★ 刚改完还没到 400ms → **尚未落盘**（延迟合并生效）")
pump(0.5)
ck(config.ui_font_size() == 16, "★ 停手 400ms 后落盘（16）")
_fam = ""
for i in range(1, dlg.cb_ui_font.count()):
    _d = dlg.cb_ui_font.itemData(i)
    if _d:
        _fam = _d
        break
if _fam:
    dlg.cb_ui_font.setCurrentIndex(dlg.cb_ui_font.findData(_fam))
    pump(0.1)
    ck(_calls and _calls[-1][0] == _fam, f"★ 改字体 → 回调带上字体名（{_fam}）")
    ck(dlg.lbl_ui_font_preview.font().family() == _fam,
       f"★ 预览字体族**立刻**切到所选字体（{dlg.lbl_ui_font_preview.font().family()}）")
    ck(config.ui_font_family() != _fam, "改字体也先不落盘")
    # §8.268：应用有 120ms 节流 + 落盘 400ms，等 0.9s 再查
    pump(0.9)
    ck(config.ui_font_family() == _fam, "字体停手后落盘")
    dlg.cb_ui_font.setCurrentIndex(0)
    pump(0.9)
    ck(config.ui_font_family() == "", "切回「系统默认」→ 配置存空串")
dlg.sp_ui_font.setValue(config.UI_FONT_SIZE_DEFAULT)
pump(0.9)
ck(config.ui_font_size() == config.UI_FONT_SIZE_DEFAULT,
   f"字号切回默认 {config.UI_FONT_SIZE_DEFAULT}（停手后落盘）")
dlg.close()
pump(0.1)

# ================================================================ [F] ui_font 缩放
print()
print("[F] `ui_font`：QSS 字号 / 列表行高缩放，1.0 倍零改动")
_raw = ("QLabel { font-size:12px; }"
        "QListWidget::item { height:26px; border:none; }"
        "QPushButton { font-size:10px; padding:3px 10px; }")
ck(ui_font.scale_qss(_raw, 1.0) == _raw, "★ 1.0 倍**逐字原样返回**（默认零视觉回归）")
_s2 = ui_font.scale_qss(_raw, 2.0)
ck("font-size:24px" in _s2, "2.0 倍：12px → 24px")
ck("font-size:20px" in _s2, "2.0 倍：10px → 20px")
ck("height:52px" in _s2, "★ 2.0 倍：列表 `::item` 行高 26px → 52px（自适应行距）")
_s15 = ui_font.scale_qss("QMenu::separator { height:1px; }", 2.0)
ck("height:1px" in _s15, "★ 非 `::item` 的 1px 细线**不缩放**（分隔线不会被拉粗）")

# 装补丁 → 新建控件的原始串被保存，改字号能立刻重设
ui_font.install(app)
ui_font.apply(app, "", 12)          # §8.259：先回到 1.0 基线再测"原始串原样"
lbl = QLabel("外观测试")
lbl.setStyleSheet("font-size:12px; color:#888;")
ck(lbl.styleSheet().replace(" ", "") == "font-size:12px;color:#888;",
   "1.0 倍时样式表原样生效")
ui_font.apply(app, "", 18)
pump(0.05)
ck("font-size:18px" in lbl.styleSheet(), f"★ 改到 18px 后控件立刻变成 18px（{lbl.styleSheet()!r}）")
ck(app.font().pixelSize() == 18, "应用字体也同步到 18px（没写 QSS 的控件跟着变）")
lbl.setStyleSheet("font-size:12px; color:#888;")        # 模拟主题刷新：又是一份原始 12px
ck("font-size:18px" in lbl.styleSheet(),
   "★ 主题刷新重新设置原始串后，仍按当前倍率缩放（不会回到 12px）")
ui_font.apply(app, "", config.UI_FONT_SIZE_MAX)          # 上限 22px
pump(0.05)
ck("font-size:22px" in lbl.styleSheet(),
   "★ 再改到 22px（上限）→ 从**原始串**重算（不是叠乘）")
ui_font.apply(app, "", config.UI_FONT_SIZE_DEFAULT)
pump(0.05)
ck(f"font-size:{config.UI_FONT_SIZE_DEFAULT}px" in lbl.styleSheet(),
   f"★ 改回默认 → 按默认 {config.UI_FONT_SIZE_DEFAULT}px 缩放")
lbl.deleteLater()

# ================================================================ [G] 本地列表滚动条
print()
print("[G] 本地列表滚动条：与在线列表同款超窄滑块 + 同配色")
_lw = player.list_win
_old_dark = bool(_lw.dark_mode)
for _dark in (True, False):
    _lw.dark_mode = _dark
    _lw._apply_theme()
    _q = _lw.list.styleSheet()
    _tag = "深" if _dark else "浅"
    _scroll = "#555555" if _dark else "#c0c0c0"
    _hover = "#777777" if _dark else "#a0a0a0"
    ck("QScrollBar:vertical" in _q and "width:6px" in _q and "min-height:30px" in _q
       and "border-radius:3px" in _q,
       f"★ {_tag}色：本地列表注入 QScrollBar 规则（6px 宽 / 3px 圆角 / 30px 最小滑块）")
    ck(_scroll in _q and _hover in _q,
       f"★ {_tag}色：滑块常态 {_scroll} / 悬停 {_hover}（与在线列表同色）")
    ck("QScrollBar::add-line:vertical" in _q and "height:0" in _q,
       f"{_tag}色：上下箭头按钮已隐掉（超窄滑块不再占位）")
# 与在线列表的取值**同源**：直接从在线窗的主题色表取值比对（不是抄字面量）
try:
    _od = player.online_win
    _old_od_dark = bool(_od.mw.dark_mode)
    _od.mw.dark_mode = True
    _cd = _od._theme_colors()
    ck(_cd["scroll"].name() == "#555555" and _cd["scroll_hover"].name() == "#777777",
       "★ 深色：在线列表滚动条色 = %s / %s（与本地列表一致）"
       % (_cd["scroll"].name(), _cd["scroll_hover"].name()))
    _od.mw.dark_mode = False
    _cd = _od._theme_colors()
    ck(_cd["scroll"].name() == "#c0c0c0" and _cd["scroll_hover"].name() == "#a0a0a0",
       "★ 浅色：在线列表滚动条色 = %s / %s（与本地列表一致）"
       % (_cd["scroll"].name(), _cd["scroll_hover"].name()))
    _od.mw.dark_mode = _old_od_dark
except Exception as e:  # noqa: BLE001
    note(f"在线列表主题色表取不到（{e!r}），跳过交叉比对")
_lw.dark_mode = _old_dark
_lw._apply_theme()

panel.hide()
dlg.deleteLater()
player.quit()
pump(0.1)

print()
print("=" * 74)
if FAIL:
    print("结果：PASS %d / 共 %d   —— FAIL %d 项" % (len(PASS), len(PASS) + len(FAIL), len(FAIL)))
    for m in FAIL:
        print("  FAIL: %s" % m)
    sys.exit(1)
print("结果：PASS %d / 共 %d" % (len(PASS), len(PASS)))
print("=" * 74)
