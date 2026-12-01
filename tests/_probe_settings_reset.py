# -*- coding: utf-8 -*-
r"""§8.157 两条小功能：
  1. 「音频设置」页最下方「恢复默认设置」按钮 —— 把**全部设置项**恢复默认
     （不动歌单/收藏/缓存文件/封面记忆/音源记录）。
  2. 桌面歌词默认已唱色：绿 #07c556 → **天蓝 #4FC3F7**（= 本软件主色）。

用户原话：
  "1、音频设置里，最下方增加一个重置设置按钮，把所有设置恢复为默认设置（不包括缓存、
    坏链接记录等重要信息）2、把桌面歌词的默认已唱颜色由绿色改为天蓝色。"

⚠ 全程把 `AV_CONFIG_FILE_PATH` 指到临时目录：别动开发机上真实的配置。
用法：python tests\_probe_settings_reset.py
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
os.environ["QT_QPA_PLATFORM"] = "offscreen"      # 纯逻辑，不用真窗口
os.environ["AV_HOTKEYS"] = "0"                   # 别在测试期间占键盘组合

import config  # noqa: E402

_CFG = os.path.join(tempfile.mkdtemp(prefix="mp_reset_"), "cfg.json")
config.AV_CONFIG_FILE_PATH = _CFG
config.UI_SHELL = True

from PySide6.QtWidgets import QApplication, QGroupBox, QPushButton  # noqa: E402

import main as MP  # noqa: E402
import ui.ui_settings_dialog as sd  # noqa: E402

PASS, FAIL = [], []
_SAMPLE_LIST = ["D:/m/笑纳 - 花僮.flac", "D:/m/护花使者 - 李克勤.flac"]


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


app = QApplication([])


def pump(seconds, dt=0.002):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        app.processEvents()
        time.sleep(dt)


# ============================================ [A] 重置语义（纯配置层，不起界面）
print("\n[A] 重置语义：设置键全删、用户数据一条不动、.bak 留底", flush=True)
_SAMPLE = {
    "dark_mode": True,
    "always_on_top": True,
    "audio_download_dir": r"D:\SomeWhere\Else",
    "download_quality": "flac",
    "audio_output_device": "{0.0.0.00000000}.{deadbeef}",
    "lyric_autofill": False,
    "lrclib": False,
    "download_lyric": False,
    "download_lyric_translation": False,
    "lyric_file_format": "gbk",
    "download_pic": False,
    "cache_retention_days": 30,
    "cache_retention_launches": 9,
    "cache_keep_favorites": False,
    "hotkeys_enabled": False,
    "desktop_lyric": True,
    "dl_font_size": 100,
    "dl_color_played": "#07c556",
    "dl_karaoke": False,
    "dl_x": 1920, "dl_y": 661, "dl_w": 1920, "dl_h": 419, "dl_grid": 1,
    "shell_body_rect": [100, 100, 700, 600],
    "shell_drawers": {"list": {"h": 400}, "online": {"w": 700}},
    "shell_layout_version": 3,
    "window_settings_w": 900, "window_settings_h": 900,
    "window_settings_x": 708, "window_settings_y": 132, "window_settings_moved": True,
    "local_lists": {"默认列表": _SAMPLE_LIST},
}
config.av_save_config(dict(_SAMPLE))
_keep = config.reset_settings()
ck(list(_keep) == ["local_lists"],
   f"A1. 重置后配置里只剩用户数据（{list(_keep)}）—— 其余设置键全删")
_after = config.av_load_config()
ck(_after == {"local_lists": {"默认列表": _SAMPLE_LIST}},
   f"A2. 歌单**原样**保留（{len(_after.get('local_lists', {}).get('默认列表', []))} 首）；"
   f"其余 {len(_SAMPLE) - 1} 个键都清掉了")
try:
    with open(_CFG + ".bak", encoding="utf-8") as _f:
        _bak = json.load(_f)
    ck(_bak.get("dl_font_size") == 100 and _bak.get("dark_mode") is True
       and _bak.get("local_lists") == {"默认列表": _SAMPLE_LIST},
       "A3. 重置**前**的整份配置留在 `.bak`（误点了还能救回来）")
except Exception as e:  # noqa: BLE001
    ck(False, f"A3. 读 .bak 失败：{e}")

_style = config.desktop_lyric_style()
ck(str(_style.get("color_played", "")).lower() == "#4fc3f7"
   and config.desktop_lyric_enabled() is False
   and config.cache_retention_days() == 3
   and config.cache_retention_launches() == 3
   and config.cache_keep_favorites() is True
   and config.download_quality() == ""
   and config.lyric_autofill_enabled() is True
   and config.lrclib_enabled() is True
   and config.download_lyric_enabled() is True
   and config.lyric_file_format() == "utf8",
   "A4. 重置后各设置读回来全是默认值（含**天蓝**已唱色 "
   f"{_style.get('color_played')}、缓存 3/3、下载音质自动、桌面歌词关）")
ck(str(config.desktop_lyric_style({}).get("color_played", "")).lower() == "#4fc3f7",
   "A5. 空配置下 `desktop_lyric_style()` 的已唱色就是 #4FC3F7（新默认值落在 config 常量上）")

# ============================================ [B] 按钮就在「音频设置」页最下方
print("\n[B] 按钮位置与文案", flush=True)
dlg = sd.SettingsDialog(parent=None, dark_mode=True)
pump(0.35)
ck(hasattr(dlg, "btn_reset_all") and dlg.btn_reset_all.text() == "恢复默认设置",
   f"B1. 有「恢复默认设置」按钮（文案 {getattr(getattr(dlg, 'btn_reset_all', None), 'text', lambda: '缺')()}）")
_sc = dlg._tabs.widget(1)          # §8.202：「外观设置」插到最前，音频设置后移一位
_inner = _sc.widget() if hasattr(_sc, "widget") else _sc
_lay = _inner.layout()
_last = _lay.itemAt(_lay.count() - 1).widget()
ck(_last is dlg.btn_reset_all,
   "B2. 「恢复默认设置」按钮是音频设置页布局的**最后一格**（= 页面最下方，"
   "2026-11-13 用户：原来的「重置」分组与说明文字已删除）")
ck([dlg._tabs.tabText(i) for i in range(dlg._tabs.count())]
   == ["外观设置", "音频设置", "音效", "音源管理", "桌面歌词"],
   f"B3. 页签顺序（§8.202 起「外观设置」在最前）"
   f"（{[dlg._tabs.tabText(i) for i in range(dlg._tabs.count())]}）")
# §8.210（用户："「恢复默认设置」的弹出窗口，「置顶」按钮也删除掉"）
from ui_frameless_msgbox import FramelessMessageBox  # noqa: E402

_mb = FramelessMessageBox(None, "恢复默认设置", "把全部设置项恢复为默认值？")
_mb.show()
pump(0.15)
ck(_mb._show_pin is False and not _mb._dlg_pin_btn.isVisible(),
   "B4. 确认弹窗的标题栏**没有「置顶」按钮**（§8.210）")
_mb.close()

# ============================================ [C] 真链路：取消不重置 / 确定才重置
print("\n[C] 真链路：二次确认 → 重置 → 活着的窗口也跟着回默认", flush=True)
player = MP.MusicPlayerApp(app)
pump(0.5)

_cfg = config.av_load_config()
# §8.205：默认主题改成**黑夜**，所以这里先把主题设成"白天"（非默认）再重置，
# 才能验证"重置 → 回到默认黑夜"这条链路（否则设成默认值就测不出东西）。
_cfg.update({"dl_font_size": 100, "dark_mode": False, "always_on_top": True,
             "desktop_lyric": True, "cache_retention_days": 30,
             "window_settings_w": 900, "window_settings_h": 900})
_cfg["local_lists"] = {"我的歌单": ["D:/m/x.mp3"]}
config.av_save_config(_cfg)
player._set_dark(False)
player._apply_topmost(True)
player.set_desktop_lyric(True)
pump(0.4)

_orig_yn = sd.FramelessMessageBox.yes_no
_orig_info = sd.FramelessMessageBox.information
saved = {"yn": sd.FramelessMessageBox.yes_no}
sd.FramelessMessageBox.information = staticmethod(lambda *a, **k: None)

dlg2 = sd.SettingsDialog(parent=player.player_win, dark_mode=True,
                         on_theme_change=player._set_dark,
                         on_desktop_lyric_change=player._dl_settings_changed,
                         on_audio_device_change=player._on_audio_output_device,
                         on_settings_reset=player._on_settings_reset)
pump(0.4)
try:
    # ---- C1 点「否」：一个字都不许改 ----
    sd.FramelessMessageBox.yes_no = staticmethod(lambda *a, **k: False)
    dlg2._on_reset_settings()
    pump(0.1)
    _c = config.av_load_config()
    ck(_c.get("dl_font_size") == 100 and _c.get("cache_retention_days") == 30
       and _c.get("local_lists") == {"我的歌单": ["D:/m/x.mp3"]},
       "C1. 确认框选「否」→ 配置**原样不动**（不误伤）")

    # ---- C1b §8.171 前置：引擎上先挂一条**非默认**的 `af`（动态归一） ----
    # 为什么要在重置前刻意挂上：`af` 链是"**活在引擎上**"的 —— 只删配置键它不会自己消失，
    # 用户会看到"重置了但音效还在"。这条就是守那个收尾步骤。
    config.save_audio_opts(normalize="dynamic", fade_in=0.3)
    player.engine.apply_filters([0] * 10, False)
    ck("dynaudnorm" in player.engine.eq_chain_now(),
       "C1b. 【前置】重置前引擎的 `af` 链上确实挂着 `dynaudnorm`")

    # ---- C2 点「是」：真重置 ----
    sd.FramelessMessageBox.yes_no = staticmethod(lambda *a, **k: True)
    sd.FramelessMessageBox.information = staticmethod(lambda *a, **k: None)
    dlg2._on_reset_settings()
    pump(0.3)
    _c = config.av_load_config()
    ck(_c.get("local_lists") == {"我的歌单": ["D:/m/x.mp3"]},
       f"C2. 歌单**保住**（{_c.get('local_lists')}）")
    ck(_c.get("dl_font_size", config.DL_FONT_SIZE_DEFAULT) == config.DL_FONT_SIZE_DEFAULT
       and _c.get("cache_retention_days", 3) == 3
       and bool(_c.get("desktop_lyric", False)) is False
       and bool(_c.get("dark_mode", not config.DARK_MODE_DEFAULT)) is config.DARK_MODE_DEFAULT
       and bool(_c.get("always_on_top", False)) is False,
       f"C3. 设置项全回默认（字号 {_c.get('dl_font_size', '(已删)')}、缓存 "
       f"{_c.get('cache_retention_days', '(已删)')}、桌面歌词 {_c.get('desktop_lyric')}、"
       f"深色 {_c.get('dark_mode')}、置顶 {_c.get('always_on_top')}）")

    # ---- C4 活着的窗口也跟着回默认（只删配置键是不够的） ----
    ck(bool(getattr(player, "_dark", not config.DARK_MODE_DEFAULT)) is config.DARK_MODE_DEFAULT
       and dlg2.dark_mode is config.DARK_MODE_DEFAULT,
       f"C4. **主题**回默认（黑夜）：主窗 _dark={getattr(player, '_dark', None)}、设置窗 dark_mode={dlg2.dark_mode}")
    ck(bool(getattr(player, "_topmost", True)) is False,
       f"C5. **置顶**回默认（_topmost={getattr(player, '_topmost', None)}）")
    # 2.0 的 MainShell 是固定尺寸主窗（1.x 的 `_body_size` 随旧壳一起删除）
    _bs = [player.shell.width(), player.shell.height()]
    _want_bs = [config.UI_MAIN_W, config.UI_MAIN_H]
    ck(_bs == _want_bs,
       f"C6. **主窗口本体**回到默认尺寸 {_bs}（期望 {_want_bs}）")
    ck(player.player_win.desktop_lyric_on() is False,
       f"C7. 桌面歌词回默认（默认=关）：desktop_lyric_on="
       f"{player.player_win.desktop_lyric_on()}")
    # ---- C7b §8.171：`af` 链也回默认（链活在**引擎**上，只删配置键是不够的） ----
    ck("dynaudnorm" not in player.engine.eq_chain_now(),
       "C7b. ★ 重置后**引擎的 `af` 链**也回默认（%r）"
       % player.engine.eq_chain_now()[:60])

    # ---- C8 设置页自己按新配置重建了（显示的就是默认值） ----
    _names = [dlg2._tabs.tabText(i) for i in range(dlg2._tabs.count())]
    ck(_names == ["外观设置", "音频设置", "音效", "音源管理", "桌面歌词"]
       and dlg2.sp_launches.value() == 3 and dlg2.sp_days.value() == 3
       and dlg2.cb_keep_fav.isChecked() is True
       and str(dlg2._dl_color_played).lower() == "#4fc3f7"
       and dlg2.sp_dl_font.value() == config.DL_FONT_SIZE_DEFAULT
       and dlg2.cb_dl_karaoke.isChecked() is True
       # §8.171「音效」页也回默认：均衡 off / 淡入 0.08 / 流缓存开 / DSP 空
       and dlg2.cb_normalize.currentData() == "off"
       and abs(dlg2.sp_fade.value() - config.FADE_IN_DEFAULT) < 1e-9
       and dlg2.cb_stream_cache.isChecked() is True
       and dlg2.edit_mpv_extra.toPlainText() == "",
       f"C8. 设置页**重建**且显示默认值（页签 {_names}、缓存 "
       f"{dlg2.sp_launches.value()}/{dlg2.sp_days.value()}、已唱色 {dlg2._dl_color_played}、"
       f"字号 {dlg2.sp_dl_font.value()}、均衡 {dlg2.cb_normalize.currentData()}、"
       f"淡入 {dlg2.sp_fade.value()}）")

    # ---- C9 设置窗自己也回默认（关窗时不会再写回旧尺寸） ----
    dlg2._on_ok()
    pump(0.2)
    _c = config.av_load_config()
    ck(dlg2._dlg_user_moved is False and not _c.get("window_settings_moved")
       and _c.get("window_settings_x") is None
       and _c.get("window_settings_w") == dlg2.width(),
       f"C9. 设置窗几何也回默认：{_c.get('window_settings_w')}x{_c.get('window_settings_h')}"
       f"（当前 {dlg2.width()}x{dlg2.height()}）、位置不再固化")
finally:
    sd.FramelessMessageBox.yes_no = saved["yn"]
    sd.FramelessMessageBox.information = _orig_info

# ============================================ [E] 桌面歌词默认已唱色 = 天蓝
print("\n[E] 桌面歌词默认已唱色：天蓝 #4FC3F7", flush=True)
player.set_desktop_lyric(True)
pump(0.35)
w = player._dl_window()
ck(w.canvas.color_played.name().lower() == "#4fc3f7",
   f"E1. 桌面歌词窗**实际在用**的已唱色 = {w.canvas.color_played.name()}（改前是 #07c556）")
ck(w.canvas.color_unplayed.name().lower() == "#ffffff",
   f"E2. 未唱色没被动（{w.canvas.color_unplayed.name()}）")
player.set_desktop_lyric(False)
pump(0.2)

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
player.quit()
os._exit(0 if not FAIL else 1)
