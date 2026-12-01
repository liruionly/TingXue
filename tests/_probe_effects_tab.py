# -*- coding: utf-8 -*-
r"""§8.171 设置页「音效」：音量均衡 / 起播淡入 / 网络流缓存落盘 / 额外 mpv 选项（DSP 口子）。

用户："一起加个『音效』设置页……EQ一个按钮弹窗就够了吧，单独一项。"

  [A] 页签：多出「音效」页，**在「音频设置」右边**（同类项挨着），且 EQ **不**在这页
  [B] 初值：四项控件都按 config 现值填（不是硬编码）
  [C] 即时生效：改均衡/淡入 → **立刻写盘 + 立刻通知组合根**（回调被调到）
  [D] 流缓存开关：改动**即时写盘**（但**不**发 `apply_filters` 通知 —— 它要重启才生效）
  [E] DSP 文本框：改文本**不**写盘；点「确定」才落盘（"改完重启"语义）
  [F] 真联动：设置页改完 → **引擎 `af` 链真变**（`dynaudnorm` / `afade` 进链）
  [G] 真应用：开设置窗 → 切到「音效」页能正常渲染（不抛异常、有字）
  [H] 主题：深/浅两套主题下都能正常构建与刷新
  [I] 重置：`reset_settings()` 后音效页回默认（均衡 off / 淡入 0.08 / 流缓存开 / DSP 空）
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

_TMP = tempfile.mkdtemp(prefix="mp_eff_")
import config  # noqa: E402

config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
# 已知起点：三项都回到"中性"，才好断言"改了之后确实变了"
config.save_audio_opts(normalize="off", fade_in=0.0, cache_disk=True)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (QApplication, QLabel, QGroupBox, QComboBox,  # noqa: E402
                               QDoubleSpinBox, QCheckBox, QPlainTextEdit)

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
from ui.ui_settings_dialog import SettingsDialog  # noqa: E402

player = MP.MusicPlayerApp(app)
pump(0.3)

# ================================================================ [A] 页签
print("[A] 页签：多出「音效」页、位置正确、EQ 不在这页")
_names = None
_notified = {"n": 0}


def _on_effects_cb():
    _notified["n"] += 1


dlg = SettingsDialog(parent=player.player_win, dark_mode=False,
                     on_audio_effects_change=_on_effects_cb)
pump(0.2)
_names = [dlg._tabs.tabText(i) for i in range(dlg._tabs.count())]
# §8.202：「外观设置」插到最前，其余页序整体后移一位
ck(_names == ["外观设置", "音频设置", "音效", "音源管理", "桌面歌词"],
   f"A1. 页签 = {_names}")
ck(_names.index("音效") == _names.index("音频设置") + 1,
   "A2. 「音效」就在「音频设置」**右边**（同类项挨着）")
_eff = dlg._tabs.widget(_names.index("音效"))
ck(_eff is not None, "A3. 「音效」页按名字能定位到")

# EQ 不在这页：页面上不该出现任何 EQ/推子相关控件
_lbls = [w.text() for w in _eff.widget().findChildren(QLabel) if w.text()]
_has_eq = any(("EQ" in t) or ("均衡器" in t) or ("推子" in t) for t in _lbls)
ck(not _has_eq,
   "A4. ★ 这页**没有** EQ（EQ 是主窗按钮弹的独立浮窗，§8.169；两个入口最容易不一致）")
_grp = [g.title() for g in _eff.widget().findChildren(QGroupBox)]
note("分组：%s" % _grp)
ck("音量均衡" in _grp and "起播淡入" in _grp and "网络流缓存" in _grp,
   "A5. 三个主分组都在：音量均衡 / 起播淡入 / 网络流缓存")
ck(any(t.startswith("高级") for t in _grp), "A6. 还有「高级：额外 mpv 选项（DSP）」分组")

# ================================================================ [B] 初值
print()
print("[B] 初值：四项都按 config 现值填")
ck(isinstance(dlg.cb_normalize, QComboBox), "B1. 均衡是下拉框")
ck(dlg.cb_normalize.currentData() == "off", "B2. 均衡初值 = off（刚设的）")
ck(dlg.cb_normalize.count() == 3, "B3. 三档：off / replaygain / dynamic")
_vals = [dlg.cb_normalize.itemData(i) for i in range(3)]
ck(_vals == ["off", "replaygain", "dynamic"], "B4. 三档取值正确（%s）" % _vals)
ck(isinstance(dlg.sp_fade, QDoubleSpinBox), "B5. 淡入是数字框（带小数）")
ck(abs(dlg.sp_fade.value() - 0.0) < 1e-9, "B6. 淡入初值 = 0.0（刚设的）")
ck(abs(dlg.sp_fade.maximum() - config.FADE_IN_MAX) < 1e-9,
   "B7. 淡入上限 = FADE_IN_MAX（%.2fs）" % config.FADE_IN_MAX)
ck(dlg.cb_stream_cache.isChecked() is True, "B8. 流缓存初值 = 开（刚设的）")
ck(isinstance(dlg.edit_mpv_extra, QPlainTextEdit), "B9. DSP 是文本框")
ck(dlg.edit_mpv_extra.toPlainText() == "", "B10. DSP 初值 = 空")

# ================================================================ [C] 即时生效
print()
print("[C] 即时生效：改均衡/淡入 → 立刻写盘 + 立刻通知")
_notified["n"] = 0
_i_dyn = dlg.cb_normalize.findData("dynamic")
dlg.cb_normalize.setCurrentIndex(_i_dyn)
pump(0.05)
ck(config.normalize_mode() == "dynamic", "C1. 换「动态均衡」→ **立刻**写进配置")
ck(_notified["n"] == 1, "C2. ★ 且**立刻**通知了组合根（回调被调 %d 次）" % _notified["n"])
dlg.sp_fade.setValue(0.30)
pump(0.05)
ck(abs(config.fade_in_sec() - 0.30) < 1e-6, "C3. 淡入改 0.30 → 立刻写盘")
ck(_notified["n"] == 2, "C4. ★ 淡入也触发了通知（%d 次）" % _notified["n"])
# 超界要被钳住（UI 上限 + config 双重钳）
dlg.sp_fade.setValue(9.9)
pump(0.05)
ck(dlg.sp_fade.value() <= config.FADE_IN_MAX,
   "C5. 淡入塞 9.9 → 被 UI 钳到 %.2f" % dlg.sp_fade.value())
ck(config.fade_in_sec() <= config.FADE_IN_MAX, "C6. 配置里也不超上限")

# ================================================================ [D] 流缓存：即时写盘但不通知
print()
print("[D] 流缓存开关：即时写盘，但**不**发 `apply_filters` 通知（要重启才生效）")
_notified["n"] = 0
dlg.cb_stream_cache.setChecked(False)
pump(0.05)
ck(config.stream_cache_on_disk() is False, "D1. 取消勾选 → 立刻写盘（False）")
ck(_notified["n"] == 0, "D2. ★ **没有**触发 `apply_filters`（运行期改不了，通知也没用）")
dlg.cb_stream_cache.setChecked(True)
pump(0.05)
ck(config.stream_cache_on_disk() is True, "D3. 再勾上 → 写盘（True）")

# ================================================================ [E] DSP 只在确定时落盘
print()
print("[E] DSP 文本框：改文本**不**写盘，点「确定」才落盘")
dlg.edit_mpv_extra.setPlainText("af=loudnorm\n# 注释行\naudio-samplerate=48000")
pump(0.05)
ck(config.audio_mpv_extra() == "", "E1. ★ 只改文本 → 配置**仍为空**（不会偷偷生效）")
dlg._on_ok()                     # 点「确定」
pump(0.1)
_saved = config.audio_mpv_extra()
ck("af=loudnorm" in _saved and "audio-samplerate=48000" in _saved,
   "E2. 点确定后才落盘（%r）" % _saved[:40])
# 收尾：清掉，别污染后面的引擎检查
config.save_audio_opts()
_c = config.av_load_config()
_c["audio_mpv_extra"] = ""
config.av_save_config(_c)

# ================================================================ [F] 真联动到引擎 `af`
print()
print("[F] 真联动：设置页改完 → 引擎 `af` 链真变")
_eng = player.engine
ck(getattr(_eng, "apply_filters", None) is not None, "F1. 当前后端有 `apply_filters`（mpv）")
# 回到"两项都开"再看链
config.save_audio_opts(normalize="dynamic", fade_in=0.25)
_eng.apply_filters([0] * 10, False)
_chain = _eng.eq_chain_now()
note("`af` = %s" % (_chain[:80] + "…" if len(_chain) > 80 else _chain))
ck("dynaudnorm" in _chain, "F2. ★ 动态均衡进了链（`dynaudnorm`）")
# ⚠ **回读 `af` 会被 mpv 转义**（§8.169 的老教训）—— 我们下发 `d:0.250`，读回来是
#   `d:%5%0.250`。所以只断言"数字还在串里"，别断言 `d:0.250` 这种带前缀的原文。
ck("afade" in _chain and "0.250" in _chain,
   "F3. ★ 淡入也进了链且时长数字在（`%s`）"
   % [p for p in _chain.split(",") if p.startswith("afade")][:1])
# 关掉归一 → 链里只剩淡入
config.save_audio_opts(normalize="off")
_eng.apply_filters([0] * 10, False)
_chain2 = _eng.eq_chain_now()
ck("dynaudnorm" not in _chain2 and "afade" in _chain2,
   "F4. ★ 改回 off → 链里 `dynaudnorm` 消失、淡入还在（说明是**按当前配置重拼**的）")

# ================================================================ [G] 真应用：切到音效页渲染
print()
print("[G] 真应用：开设置窗、切到「音效」页能正常渲染")
dlg2 = SettingsDialog(parent=player.player_win, dark_mode=True,
                      on_audio_effects_change=player._on_audio_effects)
pump(0.3)
_err = None
try:
    dlg2._tabs.setCurrentIndex(_names.index("音效"))
    pump(0.2)
    _shot = dlg2._tabs.currentWidget().grab()
    note("音效页渲染尺寸 %dx%d" % (_shot.width(), _shot.height()))
    ck(_shot.width() > 100 and _shot.height() > 100,
       "G1. 「音效」页渲染出实际尺寸（不是 0×0 空白）")
    # ⚠ `QPixmap` 没有 `pixelColor()`（那是 `QImage` 的）→ 必须先转一下
    _img = _shot.toImage()
    _colors = set()
    for _y in range(0, _img.height(), 6):
        for _x in range(0, _img.width(), 6):
            _colors.add(_img.pixelColor(_x, _y).rgb())
    ck(len(_colors) > 2, "G2. 页面里确实画了东西（%d 种颜色）" % len(_colors))
    # 真链路：这个 dlg2 的回调是**真**的组合根方法 → 改一下应该真改引擎
    dlg2.cb_normalize.setCurrentIndex(dlg2.cb_normalize.findData("dynamic"))
    pump(0.2)
    _c2 = player.engine.eq_chain_now()
    ck("dynaudnorm" in _c2, "G3. ★ 真链路：设置页改「动态均衡」→ 主窗引擎的 `af` 真变了")
except Exception as e:  # noqa: BLE001
    _err = e
ck(_err is None, "G4. 切页/交互全程无异常（%s）" % (_err,))
dlg2.close()
pump(0.1)

# ================================================================ [H] 主题
print()
print("[H] 主题：深浅两套都能构建/刷新")
_err2 = None
try:
    dlg._apply_theme()
    dlg.dark_mode = True
    dlg._dlg_last_theme = None
    dlg._apply_theme()
    pump(0.1)
    dlg.dark_mode = False
    dlg._dlg_last_theme = None
    dlg._apply_theme()
    pump(0.1)
except Exception as e:  # noqa: BLE001
    _err2 = e
ck(_err2 is None, "H1. 切主题不抛异常（%s）" % (_err2,))
dlg.close()
pump(0.1)

# ================================================================ [I] 重置
print()
print("[I] 重置：`reset_settings()` 后音效页回默认")
config.reset_settings()
ck(config.normalize_mode() == "off", "I1. 均衡回 off")
ck(abs(config.fade_in_sec() - config.FADE_IN_DEFAULT) < 1e-9,
   "I2. 淡入回默认 %.2fs" % config.FADE_IN_DEFAULT)
ck(config.stream_cache_on_disk() is True, "I3. 流缓存回默认（开）")
ck(config.audio_mpv_extra() == "", "I4. DSP 回空")
dlg3 = SettingsDialog(parent=None, dark_mode=False)
pump(0.2)
ck(dlg3.cb_normalize.currentData() == "off"
   and abs(dlg3.sp_fade.value() - config.FADE_IN_DEFAULT) < 1e-9
   and dlg3.cb_stream_cache.isChecked() is True
   and dlg3.edit_mpv_extra.toPlainText() == "",
   "I5. ★ 重建后的音效页显示的就是默认值（重置真生效，不只是删键）")
dlg3.close()
pump(0.1)

print()
print("=" * 74)
print("结果：PASS %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
