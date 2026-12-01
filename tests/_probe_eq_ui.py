# -*- coding: utf-8 -*-
r"""§8.169 EQ **界面**：主窗「EQ」按钮 + 独立**无边框**小浮窗。

用户："当然是独立小浮窗，别忘了做无边框。"

  [A] **无边框**：`FramelessWindowHint` + `WA_TranslucentBackground` + 自绘标题栏在位
  [B] **常驻语义**：`WA_DeleteOnClose` 关掉；关窗只是 `hide()`（对象还活着，能再用）
  [C] **按钮位置**：在主窗曲名行**左侧预留槽**里（§8.128 那个 24px 槽），
      且在曲名 label 的**左边**、与右侧「词」按钮**对称**
  [D] **真链路**：点按钮 → 面板显/隐切换（`eq_panel_requested` → `main._on_eq_panel_requested`）
  [E] **10 段推子**：数量/范围/初值；选预设 → 推子跟着跳 + **引擎 `af` 真挂上**
  [F] **拖动实时、落盘只在松手**：拖时引擎变了但配置没写；松手才写
  [G] **主题实时跟随**：切主题后面板主题跟着变（常驻面板最容易在这里留 bug）
  [H] **Qt 后端置灰**：`available=False` → 按钮 disabled + 提示写明原因
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

_TMP = tempfile.mkdtemp(prefix="mp_equi_")
import config  # noqa: E402

config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
# ⚠ 同 `_probe_eq.py`：§8.170 之后 `af` 里默认还挂着起播淡入（`afade`），
#   本探针要**单独**验 EQ 界面/链，所以先把淡入与动态归一刻意关掉。
#   （"三样合成一条链"由 `_probe_audio_extras.py` 负责验。）
config.save_audio_opts(normalize="off", fade_in=0.0)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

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
import ui_info_panel as _IP  # noqa: E402
import main as MP  # noqa: E402

player = MP.MusicPlayerApp(app)
pump(0.2)
pw = player.player_win
info = pw.info
panel = getattr(player, "eq_panel", None)
btn = getattr(info, "btn_eq", None)

# ================================================================ [A] 无边框
print("[A] 独立小浮窗 & 无边框")
ck(panel is not None, "主窗上有 `eq_panel` 实例")
if panel is None:
    print("面板都没建出来，后面全跳过")
    os._exit(1)
_flags = panel.windowFlags()
ck(bool(_flags & Qt.FramelessWindowHint) or panel.testAttribute(Qt.WA_TranslucentBackground),
   "无边框：`FramelessWindowHint` 或 `WA_TranslucentBackground` 至少一条成立")
ck(panel.testAttribute(Qt.WA_TranslucentBackground), "带透明背景（阴影/圆角的前提）")
ck(hasattr(panel, "title_bar") and panel.title_bar.height() > 0,
   "有**自绘标题栏**（所以去掉系统边框也不丢拖动/关闭）")
ck(panel.lbl_dialog_title.text() == "均衡器", "标题是「均衡器」")
ck(panel.parent() is pw, "父窗是播放器窗（随主窗管理，不是孤立顶层窗）")

# ================================================================ [B] 常驻语义
print()
print("[B] 常驻语义：关闭=收起，不销毁")
ck(not panel.testAttribute(Qt.WA_DeleteOnClose),
   "`WA_DeleteOnClose` 已关掉（基类默认开 —— 不关一关就没）")
panel.show()
pump(0.1)
ck(panel.isVisible(), "show() 后可见")
panel.reject()                      # = 点标题栏的 ×
pump(0.1)
ck(not panel.isVisible(), "reject()（点 ×）后隐藏")
_ok = True
try:
    panel.show()
    pump(0.1)
    _ok = panel.isVisible() and len(panel.gains()) == 10
except RuntimeError as e:           # 对象被销毁了才会抛
    _ok = False
    note("再次 show 抛了：%r" % (e,))
ck(_ok, "**再次 show 还能用**（证明没被销毁、状态还在）")
panel.hide()

# ================================================================ [C] 按钮位置
print()
print("[C] 「EQ」按钮：曲名行左侧那个预留槽")
ck(btn is not None, "主窗信息区上有 `btn_eq`")
if btn is not None:
    slot = info._name_slot_left
    ck(btn.parentWidget() is slot, "按钮就在 `_name_slot_left` 里")
    ck(slot.width() == _IP._DTL_SIDE,
       "槽宽仍是 %d = `_DTL_SIDE`（§8.128 的预留位，没被撑开）" % _IP._DTL_SIDE)
    ck(btn.width() == _IP._DTL_BTN and btn.height() == _IP._DTL_BTN,
       "按钮 %dx%d = `_DTL_BTN` 见方（与「词」同尺寸）"
       % (btn.width(), btn.height()))
    # ⚠ 位置这条**两条路都试过、都不行**，记下来给后人省时间：
    #   ① 控件坐标：主窗是 shell 里的子控件，隐藏状态下 Qt 不激活子控件布局 ⇒ 量到默认值
    #      （"EQ 和词都在 x=9"，看着像重叠）；
    #   ② 布局顺序（`parentWidget().layout().itemAt(i)`）：`_name_row` 是**匿名嵌套布局**，
    #      从子控件反查拿不到它 ⇒ 直接 ValueError。
    #   改成**结构断言**；"两侧槽等宽 / 曲名光学居中"那条由既有探针
    #   `_probe_desktop_lyric_switch.py`（B1/B2）继续守着，两边合起来就锁住了位置语义。
    _slot_right = info.btn_desktop_lyric.parentWidget()
    ck(_slot_right is not info._name_slot_left,
       "「词」在**另一个**槽里（左右各一个 —— EQ 占左、词占右）")
    ck(_slot_right.width() == info._name_slot_left.width() == _IP._DTL_SIDE,
       "两个槽等宽（%d = %d = _DTL_SIDE）⇒ 曲名仍然光学居中"
       % (_slot_right.width(), info._name_slot_left.width()))

# ================================================================ [D] 真链路显隐
print()
print("[D] 点按钮 → 面板显隐（真链路）")
panel.hide()
pump(0.05)
btn.click()
pump(0.15)
ck(panel.isVisible(), "点一下 → **弹出**")
btn.click()
pump(0.15)
ck(not panel.isVisible(), "再点一下 → **收起**")
btn.click()
pump(0.15)
ck(panel.isVisible(), "又点一下 → 又弹出")

# ================================================================ [E] 推子 + 预设
print()
print("[E] 10 段推子与预设")
ck(len(panel._bands) == 10, "10 个推子")
ck(len(panel.gains()) == 10, "`gains()` 返回 10 个值")
_rng = (panel._bands[0].slider.minimum(), panel._bands[0].slider.maximum())
ck(_rng == (-120, 120), "推子范围 = ±120（即 ±12.0dB，0.1dB 一档）")
ck(all(b.value() == 0.0 for b in panel._bands), "初值全 0（用户要的默认）")
ck(panel.enabled() is False, "开关初始是关的")

_idx = panel.cmb_preset.findData("摇滚")
ck(_idx >= 0, "预设下拉里有「摇滚」")
panel.cmb_preset.setCurrentIndex(_idx)
pump(0.15)
_want = list(config.EQ_PRESETS["摇滚"])
ck(panel.gains() == _want, "选「摇滚」→ 10 段推子**跳到预设值**")
ck(panel.enabled() is True, "选预设会**顺手把开关打开**（否则像坏按钮）")
_nz = [i for i, v in enumerate(panel.gains()) if abs(v) > 0.01]
ck(len(_nz) >= 6, "摇滚预设确实有若干段被抬/压（%d 段非 0）" % len(_nz))

ck(player.engine.eq_supported() is True, "当前后端（mpv）支持 EQ")
_live = player.engine.eq_chain_now()
ck(_live != "", "★ **引擎里真挂上了滤镜**（`af` 非空）")
ck(all(("f=%d" % f) in _live for f in config.EQ_BANDS),
   "10 个中心频率都在引擎实际挂着的 `af` 里")
ck(("f=16000" in _live), "高频段也在（不是只挂了前几段）")

# ================================================================ [F] 拖动 vs 落盘
print()
print("[F] 拖动实时下发，但**只在松手时落盘**")
panel.set_gains(config.EQ_FLAT, preset="默认")     # 先归零
pump(0.1)
_after_flat = player.engine.eq_chain_now()
ck(_after_flat == "", "归零后引擎的 `af` 被清空")
config.save_eq(enabled=False, gains=config.EQ_FLAT, preset="默认")   # 把配置也摆成"全 0"
_b = panel._bands[0]
_b.slider.setValue(int(9.0 * 10))                  # 相当于拖到 +9dB
pump(0.1)
ck(panel.gains()[0] == 9.0, "拖后第 1 段 = +9.0")
ck(player.engine.eq_chain_now() != "", "★ 拖动中**引擎已经变了**（听得到）")
ck(not any(config.eq_gains()), "★ 但**配置还没写**（拖一次不落一次盘）")
_b.slider.sliderReleased.emit()                    # 松手
pump(0.1)
ck(config.eq_gains()[0] == 9.0, "松手后**才落盘**（配置里第 1 段 = +9.0）")

# ================================================================ [G] 主题实时跟随
print()
print("[G] 常驻面板的主题**实时跟随**（最容易留 bug 的地方）")
_d0 = bool(panel.dark_mode)
ck(panel._is_dark() == _d0, "`_is_dark()` 与 `dark_mode` 一致")
pw.request_toggle_theme.emit()
pump(0.2)
_d1 = bool(panel.dark_mode)
note("主题：%s → %s" % (_d0, _d1))
ck(_d1 != _d0, "切主题后 `panel.dark_mode` **跟着变了**")
ck(panel._is_dark() == _d1, "`_is_dark()` 也同步（面板底色/字色真的会重摆）")
pw.request_toggle_theme.emit()
pump(0.2)

# ================================================================ [H] Qt 后端置灰
print()
print("[H] Qt 后端：按钮置灰 + 写明原因")
info.refresh_eq_button(False, False)
pump(0.05)
ck(btn.isEnabled() is False, "`available=False` → 按钮 **disabled**")
ck("不支持" in btn.toolTip(), "提示里写明了「不支持」（不做哑巴交互）")
info.refresh_eq_button(True, True)
pump(0.05)
ck(btn.isEnabled() is True, "恢复 `available=True` → 又可点")
ck("开" in btn.toolTip(), "提示反映开关态（开）")

# ================================================================ [K] §8.183 改名 + 默认选中
# 用户："「平坦」文本修改为「默认」，并且默认选中。"
# ⚠ 放在最后跑：下面要 `reload_from_config()`（会把开关按配置重载），放中间会打断 [F]。
print()
print("[K] §8.183 预设首位改名「默认」+ 未选过时默认选中")
_names = [panel.cmb_preset.itemText(i) for i in range(panel.cmb_preset.count())]
ck(_names and _names[0] == "默认" and config.PRESET_ORDER[0] == "默认",
   f"§8.183 下拉第一项是「默认」（{_names[:3]}…）")
ck("平坦" not in _names and "平坦" not in config.EQ_PRESETS,
   "§8.183 旧名「平坦」已从下拉与预设表里彻底消失")
ck(list(config.EQ_PRESETS["默认"]) == list(config.EQ_FLAT),
   "§8.183 「默认」的值仍是全 0（改名不改语义）")
config.save_eq(enabled=False, gains=config.EQ_FLAT, preset="")   # 摆成"从没选过预设"
ck(config.eq_preset() == "", "§8.183 前置：配置里确实没有预设名")
panel.reload_from_config()                                        # 模拟"刚打开面板"
pump(0.15)
ck(panel.current_preset_name() == "默认",
   f"§8.183 ★ 从没选过 → 下拉**默认选中「默认」**（{panel.current_preset_name()!r}）")
ck(panel.gains() == list(config.EQ_FLAT), "§8.183 此时 10 段也确实是 0")
# 反向：用户自己调过（非全 0）且不属于任何预设 → **不该**拿"默认"冒充
config.save_eq(gains=[9.0] + [0.0] * 9, preset="")
panel.reload_from_config()
pump(0.15)
ck(panel.current_preset_name() == "",
   f"§8.183 ★ 增益非全 0 时不冒充「默认」（{panel.current_preset_name()!r}）")
panel.set_gains(config.EQ_FLAT, preset="默认")     # 复原
pump(0.1)

# ================================================================ [L] §8.184 EQ 设置持久化
# 用户："EQ设置持久化"。旧版只有"拖推子松手"和"存自定义预设"两处落盘，
# **拨开关 / 选预设 / 重置为默认** 走的都是 `_emit()`（save 默认 False）⇒ 重启就回去了。
print()
print("[L] §8.184 开关 / 选预设 / 重置为默认 都要落盘，且能跨重启恢复")
config.save_eq(enabled=False, gains=config.EQ_FLAT, preset="")
panel.reload_from_config()
pump(0.15)

panel.chk_on.setChecked(True)                      # 走用户路径（toggled → _on_enabled）
pump(0.15)
ck(config.eq_enabled() is True, "§8.184 ★ 拨开关**落盘**（配置里 eq_enabled=True）")

panel.cmb_preset.setCurrentIndex(panel.cmb_preset.findData("舞曲"))   # 选预设
pump(0.15)
ck(config.eq_preset() == "舞曲" and list(config.eq_gains()) == list(config.EQ_PRESETS["舞曲"]),
   f"§8.184 ★ 选预设**落盘**（preset={config.eq_preset()!r}、10 段增益同步）")

panel.btn_flat.click()                             # 点「重置为默认」
pump(0.15)
ck(config.eq_preset() == "默认" and not any(config.eq_gains()),
   f"§8.184 ★ 「重置为默认」**落盘**（preset={config.eq_preset()!r}、增益全 0）")

# ---- 模拟"重启"：拿一个全新面板，只从配置恢复（这正是下次开软件的情形）----
config.save_eq(enabled=True, gains=config.EQ_PRESETS["人声"], preset="人声")
_fresh = panel.__class__(player.player_win, dark_mode=bool(panel.dark_mode))
_fresh.reload_from_config()
pump(0.2)
ck(_fresh.enabled() is True, "§8.184 ★ 重启后：开关是开的（沿用配置）")
ck(list(_fresh.gains()) == list(config.EQ_PRESETS["人声"]),
   "§8.184 ★ 重启后：10 段推子回到「人声」的值")
ck(_fresh.current_preset_name() == "人声",
   f"§8.184 ★ 重启后：下拉选中「人声」（{_fresh.current_preset_name()!r}）")
_fresh.hide()

panel.hide()
player.quit()
pump(0.1)
print()
print("=" * 74)
print("结果：PASS %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
