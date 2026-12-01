# -*- coding: utf-8 -*-
r"""§8.190 设置「音效」页「高级：额外 mpv 选项（DSP）」—— 配色 + 帮助按钮。

用户两条：
  1. "命令行输入窗口，暗模式时为白底浅灰色字，看不清，改为深灰色底白字"
     → 根因：对话框 QSS 里 `QLineEdit`/`QComboBox`/`QSpinBox` 都有规则，**唯独漏了
       `QPlainTextEdit`** → 它掉回系统调色板（白底），而文字色继承对话框的 `fg`（浅灰）。
       修法：`_build_dialog_qss` 补一条 `QPlainTextEdit` 规则（`input_bg` / `fg`）。
  2. "删除 dsp 的说明文本（一行一个……），在输入行的右上角增加一个"帮助"按钮，
      点击弹出一个可复制的文本框，内容除简要说明外，增加常用的可复制的命令模板及中文说明。"
     → 删掉那段 QLabel；输入框右上角加「帮助」；弹出**只读但可整段复制**的文本框。

判据分三组：
  [A] 说明文本已删 + 「帮助」按钮在输入框**右上角**
  [B] 配色（根因修复）：暗模式 DSP 框 = 深灰底、亮模式 = 白底（**像素级**抓图判）
  [C] 帮助窗：只读但仍可选中复制、含中文说明与常用模板、⚠ 关于 `af=` 不生效的说明、
      「复制全部」→ 剪贴板逐字一致

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_mpv_help.py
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
os.environ["QT_QPA_PLATFORM"] = "offscreen"      # 别把设置窗弹到用户屏幕上
os.environ["AV_HOTKEYS"] = "0"
os.environ["AV_LX_WARMUP"] = "0"

from collections import Counter                          # noqa: E402

from PySide6.QtCore import Qt                            # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit  # noqa: E402

import config                                            # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mp_help_")
config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")

import main as MP                                        # noqa: E402
import ui.ui_settings_dialog as sd                       # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


app = QApplication([])


def pump(sec=0.15, dt=0.01):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(dt)
    app.processEvents()


def dominant(img):
    """抓图取最常出现的 RGB（背景占绝大多数）。"""
    cnt = Counter()
    for y in range(0, img.height(), max(1, img.height() // 12)):
        for x in range(0, img.width(), max(1, img.width() // 12)):
            cnt[img.pixelColor(x, y).name()] += 1
    return cnt.most_common(1)[0][0] if cnt else ""


def luminance(hexname):
    return (int(hexname[1:3], 16) + int(hexname[3:5], 16) + int(hexname[5:7], 16)) / 3.0


player = MP.MusicPlayerApp(app)
player.show()
pump(0.5)


def _make_dialog(dark):
    d = sd.SettingsDialog(parent=player.player_win, dark_mode=dark)
    d._tabs.setCurrentIndex(1)                 # 切到「音效」页
    d.show()
    pump(0.4)
    return d


# ==================================================== [A] 说明删了 + 帮助按钮位置
print("\n[A] 说明文本已删、帮助按钮在输入框右上角", flush=True)
dlg = _make_dialog(True)
eff = dlg._tabs.widget(1).widget()
_labels = [w.text() for w in eff.findChildren(QLabel) if w.text()]
ck(not any("一行一个" in t for t in _labels),
   "A1. 原来那段「一行一个 key=value……」说明**已删**")
ck(hasattr(dlg, "btn_mpv_help") and dlg.btn_mpv_help.text() == "帮助",
   f"A2. 有「帮助」按钮（实际 {getattr(dlg, 'btn_mpv_help', None) and dlg.btn_mpv_help.text()!r}）")
_b, _e = dlg.btn_mpv_help, dlg.edit_mpv_extra
ck(_b.y() + _b.height() <= _e.y(),
   f"A3. 帮助按钮在输入框**上方**（按钮底 {_b.y() + _b.height()} ≤ 输入框顶 {_e.y()}）")
ck((_b.x() + _b.width()) >= (_e.x() + _e.width()) - 40,
   f"A4. 且靠**右**（按钮右边 {_b.x() + _b.width()} ≈ 输入框右边 {_e.x() + _e.width()}）")

# ==================================================== [B] 配色（根因）
print("\n[B] 配色：暗=深灰底浅字，亮=白底深字（像素级）", flush=True)
_qss = dlg.styleSheet()
ck("QPlainTextEdit {" in _qss and "#3c3f41" in _qss and "#e0e0e0" in _qss,
   "B1. 对话框 QSS 里补上了 `QPlainTextEdit` 规则（深灰底 #3c3f41 + 浅字 #e0e0e0）")
_dark_bg = dominant(_e.grab().toImage())
ck(luminance(_dark_bg) < 90,
   f"B2. ★ 暗模式下 DSP 框底色**是深的**（实测 {_dark_bg}，改前是白底 #ffffff）")
dlg.close()
dlg2 = _make_dialog(False)
_light_bg = dominant(dlg2.edit_mpv_extra.grab().toImage())
ck(luminance(_light_bg) > 180,
   f"B3. 亮模式下仍是浅底（实测 {_light_bg}）")
dlg3 = _make_dialog(True)

# ==================================================== [C] 帮助窗
print("\n[C] 帮助窗：可复制的文本框 + 常用模板", flush=True)
help_dlg = sd._MpvExtraHelpDialog(parent=dlg3, dark_mode=True)
help_dlg.show()
pump(0.3)
_h = help_dlg.edit_help
ck(isinstance(_h, QPlainTextEdit) and _h.isReadOnly(),
   "C1. 帮助内容是**只读**文本框")
ck(bool(_h.textInteractionFlags() & Qt.TextSelectableByMouse),
   "C2. 但仍可**选中复制**（交互标志含 TextSelectableByMouse）")
_txt = _h.toPlainText()
ck("一行一个" in _txt and "重启" in _txt,
   "C3. 里面有格式说明（一行一个 key=value / 重启才生效）")
ck("af=" in _txt and "不会生效" in _txt,
   "C4. ⚠ 明确写了「滤镜 af=… 在这里不会生效」的原因（软件自己的音效链占着 af）")
_TEMPLATES = ["audio-samplerate=48000", "audio-channels=stereo", "speed=1.05",
              "audio-spdif=", "network-timeout=", "user-agent=", "referrer=",
              "demuxer-max-bytes=", "audio-file-auto=no"]
_hit = [t for t in _TEMPLATES if t in _txt]
ck(len(_hit) == len(_TEMPLATES),
   f"C5. 常用模板都在（{len(_hit)}/{len(_TEMPLATES)}）：{_hit}")
ck("采样率 / 声道" in _txt and "网络流 / 请求头" in _txt,
   "C6. 模板按用途分组、每组都有中文说明")
# 模板里的选项名必须是**软件自己不会设**的（否则写了会被覆盖 —— 与帮助里那条警告一致）。
# ⚠ 只看"模板段"：上面那段警告里**故意**点了这些名字（正是要提醒用户别写）。
_tpl_section = _txt.split("【可以直接复制的模板】")[-1]
_OVERLAP = ["audio-buffer=", "audio-exclusive=", "cache-secs=", "gapless-audio=",
            "volume=", "replaygain=", "ao=", "audio-stream-silence="]
_bad = [t for t in _OVERLAP if t in _tpl_section]
ck(not _bad,
   f"C7. 模板段**没有**列软件自己会设的选项（免得起冲突）：{_bad or '无'}")
_help_dlg_btn = help_dlg.btn_mpv_copy
_help_dlg_btn.click()
pump(0.1)
ck(QApplication.clipboard().text() == _txt,
   "C8. 「复制全部」→ 剪贴板内容与文本框**逐字一致**")
ck(_help_dlg_btn.text() == "已复制",
   f"C9. 按钮给了「已复制」反馈（实际 {_help_dlg_btn.text()!r}）")
ck(help_dlg.btn_mpv_close is not None, "C10. 有「关闭」按钮")
help_dlg.reject()
pump(0.1)

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
