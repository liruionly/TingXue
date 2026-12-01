# -*- coding: utf-8 -*-
r"""§8.205（用户）：默认黑夜 / 主题选项迁入外观设置 / 列表与在线按钮迁移 / 左上主菜单。

验收点：
  [A] 默认主题 = 黑夜（缺配置键 / 新建设置窗）
  [B] 「设置 → 外观设置」里的白天/黑夜单选与联动
  [C] 列表 / 在线音乐按钮在进度条行、已缩小、不在标题栏
  [D] 左上角主程序图标按钮 + 主菜单顺序 / 动态文案
  [E] 主菜单动作接线（设置 / 歌词与封面搜索 / 桌面歌词 / EQ / 主题）

用法：
  "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_theme_menu.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import config  # noqa: E402

_NEW_CFG = os.path.join(tempfile.mkdtemp(prefix="mp_theme_menu_"), "cfg.json")
config.AV_CONFIG_FILE_PATH = _NEW_CFG
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication  # noqa: E402

import main as MP  # noqa: E402
import utils  # noqa: E402
from ui_settings_dialog import SettingsDialog  # noqa: E402

app = QApplication([])
PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


player = MP.MusicPlayerApp(app)
app.processEvents()
pw = player.player_win

# ---------------------------------------------------------------- A 默认黑夜
print("=" * 88)
print("[A] 默认主题", flush=True)
ck(config.DARK_MODE_DEFAULT is True, "A1. `config.DARK_MODE_DEFAULT` = 黑夜")
ck(bool(config.av_load_config().get("dark_mode")) is True,
   "A2. 启动后已把黑夜写进配置（缺键 → 默认黑夜）")
ck(player._dark is True, "A3. 程序启动后当前主题 = 黑夜")
_auto = SettingsDialog(parent=pw, dark_mode=None)
ck(_auto.dark_mode is True, "A4. 未显式传主题时设置窗按黑夜")
_auto.deleteLater()

# ---------------------------------------------------------------- B 外观页主题单选
print("\n[B] 设置 → 外观设置 的白天/黑夜单选", flush=True)
_calls = []
dlg = SettingsDialog(parent=pw, dark_mode=True, on_theme_change=_calls.append)
ck(hasattr(dlg, "rb_theme_dark") and hasattr(dlg, "rb_theme_light"),
   "B1. 外观页有「黑夜」「白天」两个单选按钮")
ck(dlg.rb_theme_dark.isChecked() and not dlg.rb_theme_light.isChecked(),
   "B2. 黑夜模式下勾选「黑夜」")
dlg.rb_theme_light.setChecked(True)
app.processEvents()
ck(dlg.dark_mode is False, "B3. 选「白天」后设置窗自身切到白天")
ck(_calls and _calls[-1] is False, "B4. 选「白天」回调 `on_theme_change(False)`")
dlg.rb_theme_dark.setChecked(True)
app.processEvents()
ck(dlg.dark_mode is True and _calls[-1] is True,
   "B5. 选回「黑夜」回调 `on_theme_change(True)`")
dlg.deleteLater()

# 主窗标题栏不再有主题按钮
ck(not hasattr(pw, "btn_theme"), "B6. 标题栏旧的白天/黑夜按钮已删除")

# ---------------------------------------------------------------- C 按钮迁移
print("\n[C] 列表 / 在线音乐按钮位置", flush=True)
ck(pw.btn_toggle_list.parent() is pw.lbl_dur.parent(),
   "C1. 「列表」与时间标签同一父级（进度条行）")
ck(pw.btn_toggle_online.parent() is pw.lbl_dur.parent(),
   "C2. 「在线音乐」与时间标签同一父级（进度条行）")
ck(pw.btn_toggle_list.height() <= 22 and pw.btn_toggle_online.height() <= 22,
   "C3. 两个按钮已缩小到行高（≤22px）",
   f"{pw.btn_toggle_list.height()}/{pw.btn_toggle_online.height()}")
ck(pw.btn_toggle_list not in pw._extra_btns
   and pw.btn_toggle_online not in pw._extra_btns,
   "C4. 两个按钮已不在标题栏按钮列表里")

# ---------------------------------------------------------------- D 主菜单
print("\n[D] 左上角主程序图标 + 主菜单顺序", flush=True)
_tb = pw.title_bar.layout()
ck(hasattr(pw, "btn_app_menu"), "D1. 主程序图标按钮已创建")
ck(_tb.indexOf(pw.btn_app_menu) == 0
   and _tb.indexOf(pw.btn_app_menu) < _tb.indexOf(pw.lbl_title),
   "D2. 图标按钮在「听雪」标题左侧（index 0）")
ck(not pw.btn_app_menu.icon().isNull(), "D3. 图标按钮有图标像素")
# §8.209（用户）：".ico 只当 exe 资源编译、没作为数据文件发布" → 打包后按钮拿不到图标。
# 现在把 ico 放进了 `assets/Icons`（assets 每次整目录进包），并让 `app_icon_path()` 优先取它。
_app_ico = utils.app_icon_path().replace("\\", "/")
ck("assets/Icons/" in _app_ico,
   f"D3b. 主程序图标取自 assets/Icons（打包一定会带上）（{_app_ico}）")
ck(not hasattr(pw, "_btn_top") and not hasattr(player, "toggle_topmost"),
   "D3c. 标题栏「置顶」按钮已删除（§8.209 用户：「置顶按钮不需要」）")

player._set_dark(True)
app.processEvents()
_menu = pw._build_main_menu()
_seq = [(a.text() if not a.isSeparator() else "---") for a in _menu.actions()]
ck(_seq == ["设置", "音频工作台", "---", "歌词与封面搜索", "桌面歌词", "EQ", "---",
            "白天模式", "---", "关闭"],
   "D4. 菜单顺序 / 分隔符正确（黑夜时末项 = 白天模式，再往下是「关闭」）", str(_seq))

# 2026-11-11（用户）：菜单里的「打开/关闭本地列表」「打开/关闭在线音乐」两项已删除
_when_off = [a.text() for a in pw._build_main_menu().actions() if not a.isSeparator()]
ck(not any("本地列表" in t or "在线音乐" in t for t in _when_off),
   "D5. 菜单不再有本地列表 / 在线音乐开关项", str(_when_off))

player._set_dark(False)
app.processEvents()
_day = [a.text() for a in pw._build_main_menu().actions() if not a.isSeparator()]
ck("黑夜模式" in _day and "白天模式" not in _day,
   "D6. 白天时菜单末项显示「黑夜模式」")

# ---------------------------------------------------------------- E 动作接线
print("\n[E] 主菜单动作接线", flush=True)
for _sig in (pw.request_settings, pw.request_lyric_search,
             pw.request_toggle_desktop_lyric, pw.request_toggle_theme,
             pw.request_audio_workbench, pw.request_close_app,
             pw.info.eq_panel_requested):
    try:
        _sig.disconnect()
    except Exception:  # noqa: BLE001
        pass

_got = {"settings": 0, "lyric": 0, "dl": [], "theme": 0, "eq": 0,
        "editor": 0, "close": 0}
pw.request_settings.connect(lambda: _got.__setitem__("settings", _got["settings"] + 1))
pw.request_lyric_search.connect(lambda: _got.__setitem__("lyric", _got["lyric"] + 1))
pw.request_toggle_desktop_lyric.connect(lambda on: _got["dl"].append(bool(on)))
pw.request_toggle_theme.connect(lambda: _got.__setitem__("theme", _got["theme"] + 1))
pw.request_audio_workbench.connect(lambda: _got.__setitem__("editor", _got["editor"] + 1))
pw.request_close_app.connect(lambda: _got.__setitem__("close", _got["close"] + 1))
pw.info.eq_panel_requested.connect(lambda: _got.__setitem__("eq", _got["eq"] + 1))

player._set_dark(True)
app.processEvents()


def _act(text):
    for a in pw._build_main_menu().actions():
        if a.text() == text:
            return a
    return None


_act("设置").trigger()
_act("音频工作台").trigger()
_act("歌词与封面搜索").trigger()
_act("EQ").trigger()
_dl_before = int(pw.desktop_lyric_on())
_act("桌面歌词").trigger()
_act("白天模式").trigger()
_act("关闭").trigger()
app.processEvents()
ck(_got["settings"] == 1, "E1. 「设置」→ request_settings")
ck(_got["editor"] == 1, "E1b. 「音频工作台」→ request_audio_workbench")
ck(_got["lyric"] == 1, "E2. 「歌词与封面搜索」→ request_lyric_search")
ck(_got["eq"] == 1, "E3. 「EQ」→ info.eq_panel_requested")
ck(_got["dl"] == [not bool(_dl_before)],
   "E4. 「桌面歌词」→ 携带相反的开关状态", str(_got["dl"]))
ck(_got["theme"] == 1, "E5. 「白天模式」→ request_toggle_theme")
ck(_got["close"] == 1, "E6. 「关闭」→ request_close_app")

# ---------------------------------------------------------------- 汇总
print("\n" + "=" * 88)
print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项", flush=True)
if FAIL:
    print("\n失败明细：", flush=True)
    for f in FAIL:
        print("  - " + f, flush=True)
sys.exit(1 if FAIL else 0)
