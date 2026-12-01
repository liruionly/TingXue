# -*- coding: utf-8 -*-
r"""本轮 8 条界面/行为微调（§2026-09-23 用户）的回归网。

用户原话（8 条）：
  1. 增加本地列表为什么会中断收藏列表播放？
  2. 打开软件时，在线音乐下载图标颜色是反的……切换亮暗模式后变正常。
  3. 在线音乐列表中各搜索项增加"添加到本地列表按钮"，放在"收藏"按钮的后面，
     顺序为"收藏"、"添加到本地列表"、"下载"，图标 list_plus（黑白两个）；
     收藏列表也应有同样的图标项。
  4. "搜索"与"收藏"选项卡使用与"本地列表"选项卡相同的配色；"搜索"改为"在线音乐"。
  5. 在线音乐选择音源（选择酷狗腾讯的那个）下拉箭头略微大了一点点，边框被截断了，
     高度减小 1px（下边缩小，上边位置不变），左移 2px。
  6. "单曲播放"图标更改为 arrow_right_to_line（黑白）。
  7. 收藏列表播放时，除非手动点击本地播放或在线音乐，否则就按当前循环模式播放，不停止。
  8. 所有勾选项的"✔"和那个方框都看不见，是不是日夜模式反了？

分段：
  [A] `AudioEngine.stop_local()` 的语义（只停本地，不动在线流）
  [B] **真链路**：在线流播放中 新增/切换 本地列表 → 声音不断；本地曲在播时切列表 → §8.230 起也**不停**
  [C] 标题栏选项卡：文本「在线音乐」「收藏」+ 配色与本地列表**逐值相同** + 不被裁
  [D] 平台下拉箭头容器：高度 −1（上边不动）、左移 2px（与"去掉该规则"时的默认值比）
  [E] 「单曲播放」图标 = arrow_right_to_line（且四个变体资源都在）
  [F] 勾选框指示图：资源在位 + 对话框 QSS 指向的文件**真的存在** + 真控件渲染有墨
  [G] 行内按钮的稳定性（点收藏页行内心形不崩 —— 延后重建）

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_ui_tweaks.py
"""
import os
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(
    tempfile.mkdtemp(prefix="mp_tweaks_"), "cfg.json")
config.UI_SHELL = True

from PySide6.QtCore import Qt                                    # noqa: E402
from PySide6.QtWidgets import QApplication, QCheckBox, QStyle, \
    QStyleOptionComboBox                                         # noqa: E402

import main as MP                                                # noqa: E402

app = QApplication([])
PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  ----  " + msg, flush=True)


def pump(sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


def sample_audio() -> str:
    for cand in (os.path.join(ROOT, "download", "music"),
                 os.path.join(ROOT, "assets")):
        if not os.path.isdir(cand):
            continue
        for fn in sorted(os.listdir(cand)):
            if os.path.splitext(fn)[1].lower() in (".mp3", ".wav", ".m4a", ".flac"):
                return os.path.join(cand, fn)
    return ""


SAMPLE = sample_audio()
# §2026-09-23：`show()` 会安排一次"初次进入的音源初评"（点火 → 桥接后台联网）。探针里不需要
# 真跑，先把它挡掉（假装已有排序记录）—— 接线本身由下面 [I] 段打桩专门验。
import core.lx_bridge as _lb0                                        # noqa: E402
_lb0.bridge_state = lambda timeout=1.0, port=_lb0.DEFAULT_PORT: {
    "ok": True, "loading": False, "rank": {"combos": 1}, "warmupRunning": False}
player = MP.MusicPlayerApp(app)
player.show()
pump(0.4)
ow = player.online_win
lw = player.list_win
eng = player.engine

# ---------------------------------------------------------------- A stop_local
print("=" * 88)
print("[A] `AudioEngine.stop_local()`：只停本地，不动在线流", flush=True)
ck(hasattr(eng, "stop_local"), "A1. 引擎提供了 `stop_local()`")
if SAMPLE:
    eng.play_url(SAMPLE, "在线诊断", allow_local=True)
    pump(0.4)
    ck(eng.is_online_playing(), "A2. 先让引擎进入在线流态")
    ck(eng.stop_local() is False, "A3. 在线流在播时 `stop_local()` 返回 False（=没动手）")
    ck(eng.is_online_playing(),
       "A4. **在线流还在播**（这就是用户第 1/7 条要的：本地列表的事不打扰在线流）")
    eng.stop()
    pump(0.2)
    ck(not eng.is_online_playing(), "A5. 显式 `stop()` 仍然真的停（手动停止/退出走的还是它）")
    eng.play_file(SAMPLE)
    pump(0.3)
    ck(eng.stop_local() is True, "A6. 本地曲在播时 `stop_local()` 返回 True（真停了）")
else:
    skip("A2~A6. 没有样本音频，跳过真链路")

# ---------------------------------------------------------------- X §8.158 两处微调
print("\n[X] §8.158 两处微调：歌词不透明度默认 100% / 信息区「文件名 - 歌手」", flush=True)
ck(config.DL_OPACITY_PLAYED_DEFAULT == 100 and config.DL_OPACITY_UNPLAYED_DEFAULT == 100,
   f"X1. 桌面歌词「歌词不透明度」两项默认都是 **100%**"
   f"（{config.DL_OPACITY_PLAYED_DEFAULT}/{config.DL_OPACITY_UNPLAYED_DEFAULT}）")
if SAMPLE:
    eng.play_url(SAMPLE, "在线诊断", allow_local=True, artist="测试歌手")
    pump(0.6)
    _txt = player.player_win.info.lbl_file.text()
    ck(eng.online_artist() == "测试歌手", "X2. 引擎如实汇报在线歌手（抽出来便于自检）")
    ck(_txt == "在线诊断 - 测试歌手",
       f"X3. 信息区显示「文件名 - 歌手」（{_txt!r}）")
    eng.play_url(SAMPLE, "无歌手曲", allow_local=True)
    pump(0.6)
    _txt2 = player.player_win.info.lbl_file.text()
    ck(_txt2 == "无歌手曲",
       f"X4. 没有歌手时**不**多出那个「 - 」（{_txt2!r}）")
else:
    skip("X2~X4. 没有样本音频，跳过真链路")

# §8.181（用户实测）：本地曲 `笑纳 - 花僮.flac` 被显示成 `笑纳 - 花僮.flac - 花僮`（歌手重复）。
# 规则已抽成 `_display_name()`，这里直接钉住（纯函数，不需要音频）。
_dn = player.player_win._display_name
ck(_dn("笑纳 - 花僮.flac", "花僮") == "笑纳 - 花僮.flac",
   f"X5. ★ §8.181 歌手**已在文件名里** → 不再重复拼（{_dn('笑纳 - 花僮.flac', '花僮')!r}）")
ck(_dn("晴天.flac", "周杰伦") == "晴天.flac - 周杰伦",
   "X6. 文件名里**没有**歌手 → 照旧补上（§8.158 行为不变）")
ck(_dn("晴天.flac", "") == "晴天.flac",
   "X7. 拿不到歌手 → 只显文件名")
ck(_dn("A - B", "B") == "A - B" and _dn("歌名", "A") == "歌名 - A",
   "X8. 单字歌手同样按「文件名里有没有」判断")
ck(_dn("笑纳 - 花僮.flac", "花僮、某人") == "笑纳 - 花僮.flac - 花僮、某人",
   "X9. 多歌手标签整体没出现 → 仍然补上（不误判）")

# ---------------------------------------------------------------- B 切列表不打断
print("\n[B] 新增 / 切换本地列表 → 不打断在线流（用户第 1、7 条的真链路）", flush=True)
if SAMPLE:
    eng.play_url(SAMPLE, "在线诊断", allow_local=True)
    pump(0.4)
    _before = len(player.book.names())
    player.new_list()
    pump(0.4)
    ck(len(player.book.names()) == _before + 1,
       f"B1. 真的新增了一个本地列表（{_before} → {len(player.book.names())}）")
    ck(eng.is_online_playing(),
       "B2. **新增本地列表后在线流仍在播**（修前：这里被 engine.stop() 打死）")
    player.switch_list(0)
    pump(0.4)
    ck(eng.is_online_playing(), "B3. 切到另一个本地列表后在线流仍在播")
    # ⚠ 别再用 `eng._audio_player.playbackState()` —— 那是 **Qt 后端**的内部件；
    #   §8.167 把默认后端切成了 `mpv`（`MpvEngine` 没有 `_audio_player`）→ 会 AttributeError。
    #   两个后端都实现的是公开的 `is_playing()`，用它才是后端无关的写法。
    ck(eng.is_playing(), "B4. 播放状态确实是 Playing（后端无关判据）")
    eng.stop()
    pump(0.2)
    # 先切回有文件的列表并起播一首本地曲
    player.switch_list(player.book.count() - 1)
    pump(0.2)
    if not len(player.playlist):
        player.playlist.add_files([SAMPLE])
        pump(0.2)
    eng.play_file(SAMPLE)
    pump(0.3)
    ck(not eng.is_online_playing(), "B5. 先播一首**本地**曲（这不是在线流）")
    # §8.230（用户 2026-11-05）：本地曲在播时切列表**不再停播** —— 播放队列被摘到
    # 影子 Playlist 上，继续按原循环模式留在原列表；只有点播新列表的文件才换回来。
    player.new_list()
    pump(0.4)
    ck(eng.is_playing(),
       "B6. 本地曲在播时新增列表 → **仍然在播**（§8.230 切页不中断）")
    ck(getattr(eng, "playlist", None) is not player.playlist
       and getattr(player, "_play_queue", None) is not None,
       "B6b. 引擎队列已脱离 live（影子队列接管）")
    # 探针末尾用 os._exit 收尾；mpv 若还在出声，音频线程会被硬切断（进程以 0xC0000005 退出）。
    # 真实退出走 `MusicPlayerApp.quit()`（stop → close），这里补一句让探针自身也能干净退出。
    eng.stop()
    player._attach_play_queue()
    pump(0.2)
else:
    skip("B. 没有样本音频，跳过真链路")

# ---------------------------------------------------------------- C 选项卡
print("\n[C] 标题栏选项卡：文本 + 配色与本地列表一致（用户第 4 条）", flush=True)
# §8.277：切歌后的"面板延后刷新"是异步的；本段要独立改面板明暗，
# 先停掉主壳的延时定时器，避免它在 pump 时把在线面板刷回主壳的明暗。
try:
    player.shell._panels_timer.stop()
    player.shell._panels_dirty.clear()
except Exception:  # noqa: BLE001
    pass
_txts = [ow.tab_bar.tabText(i) for i in range(ow.tab_bar.count())]
# §2026-09-23 第 3 轮：页签定为在线音乐 → 歌单 → 排行榜 → 收藏；§8.189 加「历史」；
# §8.250 加「歌手」；§2026-11-07 第五轮：收藏与历史合并成「我的列表」放「歌单」左侧。
ck(_txts == ["在线音乐", "我的列表", "歌单", "排行榜", "歌手"],
   f"C1. 页签是「在线音乐」「我的列表」「歌单」「排行榜」「歌手」（{_txts}）")
ck(ow.windowTitle() == "在线音乐", f"C2. 窗口标题仍是「在线音乐」（{ow.windowTitle()!r}）")


def _sel_rule(qss, sel):
    """从样式表里抠出 `…::tab:selected { ... }` 那段（配色比对用）"""
    m = re.search(re.escape(sel) + r"\s*\{([^}]*)\}", qss or "")
    return m.group(1) if m else ""


def _val(block, key):
    m = re.search(re.escape(key) + r"\s*:\s*([^;]+);", block or "")
    return m.group(1).strip().lower() if m else ""


for dark in (True, False):
    ow.mw.dark_mode = dark
    type(ow)._apply_theme(ow)
    lw.dark_mode = dark
    type(lw)._apply_theme(lw)
    pump(0.1)
    # 在线音乐窗的 QSS 装在**对话框自己**身上（`_apply_theme` 里 `self.setStyleSheet`），
    # 本地列表窗则是装在 `tabs` 上（`ui_playlist_window._apply_theme`）—— 取各自那一处
    _o = _sel_rule(ow.styleSheet(), "QTabBar#onlineTabs::tab:selected")
    _l = _sel_rule(lw.tabs.styleSheet(), "QTabBar::tab:selected")
    tag = "黑夜" if dark else "白天"
    ck(_val(_o, "background") == _val(_l, "background") and _val(_o, "background") != "",
       f"C3-{tag}. 选中的底色与本地列表**相同**（{_val(_o, 'background')}）")
    ck(_val(_o, "border-color") == _val(_l, "border-color"),
       f"C4-{tag}. 选中的描边色与本地列表相同（{_val(_o, 'border-color')}）")
    ck(_val(_o, "color") == _val(_l, "color"),
       f"C5-{tag}. 选中的文字色与本地列表相同（{_val(_o, 'color')}）")
    _oh = _val(_sel_rule(ow.styleSheet(), "QTabBar#onlineTabs::tab:hover"), "background")
    _lh = _val(_sel_rule(lw.tabs.styleSheet(), "QTabBar::tab:hover"), "background")
    ck(_oh == _lh and _oh != "", f"C6-{tag}. 悬停底色相同（{_oh}）")

ow.mw.dark_mode = True
type(ow)._apply_theme(ow)
pump(0.1)
_h = ow.tab_bar.height()
_r = ow.tab_bar.tabRect(0)
ck(_r.height() <= _h,
   f"C7. 选项卡没被标题栏裁掉（tab 高 {_r.height()} ≤ 条高 {_h}）")
ck(_r.width() > 0 and ow.tab_bar.tabRect(1).width() > 0, "C8. 两个页签都真的排出了宽度")

# ---------------------------------------------------------------- D 下拉箭头
print("\n[D] 平台下拉：无边框 / 箭头加大 / 宽度收窄（用户 2026-11-09）", flush=True)
cb = ow.combo_platform
ck(cb.objectName() == "platformCombo", f"D1. 平台下拉有 objectName（{cb.objectName()}）")
_qss_now = ow.styleSheet()
_sel = 'QComboBox#platformCombo[bareCombo="true"]'
ck(_sel in _qss_now, "D2. 搜索页平台下拉有专属规则（bareCombo 属性限定）")
_rule = _sel_rule(_qss_now, _sel)
ck("border:none" in _rule.replace(" ", "").replace("\n", ""),
   f"D3. 无边框（{_val(_rule, 'border') or 'none'}）")
_dd = _sel_rule(_qss_now, _sel + "::drop-down")
ck("width:20px" in _dd.replace(" ", "").replace("\n", ""),
   f"D4. 箭头容器 20px（{_val(_dd, 'width')}）")
_ar = _sel_rule(_qss_now, _sel + "::down-arrow")
ck(_val(_ar, "width") == "14px" and _val(_ar, "height") == "14px",
   f"D5. 箭头 14×14（{_val(_ar, 'width')}×{_val(_ar, 'height')}）")
ck(cb.width() == 105,
   f"D6. 宽度 105（原 120，少 15px → 文本与箭头之间的空隙收窄）")
ck(cb.property("bareCombo") is True, "D7. 只在搜索页生效（歌单页同名下拉不动）")

# ---------------------------------------------------------------- E 单曲播放图标
print("\n[E] 「单曲播放」图标 = arrow_right_to_line（用户第 6 条）", flush=True)
from core.playlist import LOOP_ICONS, LOOP_LABELS               # noqa: E402

ck(LOOP_LABELS["once"] == "单曲播放", f"E1. `once` 就是「单曲播放」（{LOOP_LABELS['once']}）")
ck(LOOP_ICONS["once"] == "arrow_right_to_line",
   f"E2. 图标名已改成 arrow_right_to_line（{LOOP_ICONS['once']}）")
player.playlist.audio_loop_mode = "once"
ck(player.playlist.loop_icon() == "arrow_right_to_line", "E3. 主窗按钮取到的就是它")
for _v in ("white", "black"):
    _p = os.path.join(ROOT, "assets", "Icons", "music_icon",
                      f"arrow_right_to_line_{_v}.png")
    ck(os.path.isfile(_p), f"E4-{_v}. 图标资源在位")

# ---------------------------------------------------------------- F 勾选框
print("\n[F] 勾选框的「✔」与方框（用户第 8 条）", flush=True)
_SQ = ["square_white.png", "square_black.png", "square_DARK.png", "square_GLOBAL.png",
       "check_square_white.png", "check_square_black.png",
       "check_square_DARK.png", "check_square_GLOBAL.png"]
for _n in _SQ:
    ck(os.path.isfile(os.path.join(ROOT, "assets", "Icons", _n)),
       f"F1-{_n}. 文件在位（修前这 8 个**全缺** → QSS 里的 image 加载不到 → 什么都没有）")

# 对话框样式表里引用的图标路径必须**每一个都存在**（这才是"看不见"的真正判据）
import ui_frameless_dialog as ufd                                # noqa: E402

for dark in (True, False):
    q = ufd._build_dialog_qss(dark)
    # §8.268：箭头等规则里的 URL 带引号（`url("...")`），校验文件前先剥掉
    urls = [u.strip().strip('"').strip("'")
            for u in re.findall(r"url\(([^)]+)\)", q)]
    missing = [u for u in urls if not os.path.isfile(u)]
    ck(not missing,
       f"F2-{'黑夜' if dark else '白天'}. 对话框 QSS 引用的 {len(urls)} 个图标**全部存在**",
       f"缺 {missing}")
    _qk = re.search(r"QCheckBox::indicator:checked\s*\{\s*image:\s*url\(([^)]+)\)", q)
    ck(bool(_qk) and os.path.isfile(_qk.group(1)),
       f"F3-{'黑夜' if dark else '白天'}. 选中态用的是存在的图（"
       f"{os.path.basename(_qk.group(1)) if _qk else '没找到规则'}）")

# 真控件渲染：只看**指示器那一条竖带**（x 0..22），勾选与未勾选都要有内容
from ui.ui_settings_dialog import SettingsDialog                 # noqa: E402


def strip_stats(pm, w=22):
    """返回「与角点底色不同的像素数」—— 用来判断指示器那一带有没有画出东西"""
    im = pm.toImage()
    bg = im.pixelColor(0, 0)
    diff = 0
    for y in range(im.height()):
        for x in range(min(w, im.width())):
            c = im.pixelColor(x, y)
            if (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                    + abs(c.blue() - bg.blue())) > 40:
                diff += 1
    return diff, im


def strip_delta(pm1, pm2, w=22):
    """两张图在指示器竖带内**不一样**的像素数"""
    i1, i2 = pm1.toImage(), pm2.toImage()
    n = 0
    for y in range(min(i1.height(), i2.height())):
        for x in range(min(w, i1.width(), i2.width())):
            a, b = i1.pixelColor(x, y), i2.pixelColor(x, y)
            if (abs(a.red() - b.red()) + abs(a.green() - b.green())
                    + abs(a.blue() - b.blue())) > 40:
                n += 1
    return n


try:
    dlg = SettingsDialog(parent=player.player_win, dark_mode=True)
    # 钉住具体控件，不要"取 findChildren 里的第一个" —— 那个顺序会随页面/行的构建顺序变，
    # 会让 F5 时而量到位、时而量到别的框（实测就这么飘了一次）。
    # `src_cb_all` =「音源管理」页的「全部选择」，正是用户第 8 条说的那种勾选框。
    cbx = getattr(dlg, "src_cb_all", None)
    if cbx is None:
        ck(False, "F4. 设置窗里找到「全部选择」勾选框")
    else:
        # 先切到它所在的那一页：**隐藏的控件 grab() 可能拿到没重绘的缓存**，
        # 于是"勾上/没勾"两张图一模一样（F5 就在这上面飘过）。
        _tb = [dlg._tabs.tabText(i) for i in range(dlg._tabs.count())]
        dlg._tabs.setCurrentIndex(_tb.index("音源管理"))
        pump(0.25)
        cbx.setChecked(False)
        cbx.repaint()
        pump(0.15)
        _un = cbx.grab()
        _un_diff, _ = strip_stats(_un)
        cbx.setChecked(True)
        cbx.repaint()
        pump(0.15)
        _on = cbx.grab()
        _on_diff, _ = strip_stats(_on)
        ck(_un_diff > 0,
           f"F4. 未勾选时**方框画出来了**（「全部选择」指示器带内非底色像素 {_un_diff} 个）")
        ck(strip_delta(_un, _on) > 0,
           f"F5. 勾选后**多了那个 ✔**（指示器带内变化的像素 "
           f"{strip_delta(_un, _on)} 个；未勾 {_un_diff} → 勾选 {_on_diff}）")
    dlg.close()
except Exception as e:  # noqa: BLE001
    ck(False, f"F4/F5. 设置窗勾选框渲染：{e!r}")

# ---------------------------------------------------------------- G 行内按钮稳定
print("\n[G] 行内按钮稳定性（用户第 2、3 条）", flush=True)
_OM = sys.modules[type(ow).__module__]
_R_FAV, _R_ADD, _R_DL = (_OM._ROLE_FAV_BTN, _OM._ROLE_ADD_BTN, _OM._ROLE_DL_BTN)
_fake = [{"platform": "kw", "id": f"t{i+1}", "name": f"曲{i+1}", "artist": "歌手",
          "duration": 100000 + i, "qualitys": ["320k"],
          "extra": {"album_id": f"a{i+1}"}} for i in range(3)]
ow._search_token = 900
ow._on_search_done(900, _fake)
pump(0.15)
ck(ow.list.count() == 3, f"G1. 三行结果（{ow.list.count()}）")
_rows = [ow.list.item(i) for i in range(3)]
ck(all(r.data(_R_FAV) is None and r.data(_R_ADD) is None for r in _rows),
   "G2. 行内已删除收藏 / 添加到本地列表按钮")
ck(all(r.data(_R_DL) is not None and not r.data(_R_DL).icon().isNull() for r in _rows),
   "G3. 行内只留下载按钮，且图标建行时就有")

# ---------------------------------------------------------------- H 标题栏底边线不被盖
# §2026-09-23（用户）："在线音乐标题栏，看最右边的 X 按钮，明显把下面那条线挡了一部分"。
print("\n[H] 在线音乐窗标题栏：底边线完整、不被窗口按钮盖掉", flush=True)
from PySide6.QtCore import QPoint as _QP                          # noqa: E402
ow.resize(520, 500)                 # 先确保窗口真的显示过、几何已定
ow.show()
pump(0.4)
_BAR = ow.title_bar
_LINE_Y = _BAR.height() - 1
ck(_BAR.minimumSizeHint().height() <= _BAR.height(),
   f"H1. 标题栏的内容装得下（minHint 高 {_BAR.minimumSizeHint().height()}"
   f" ≤ 实际高 {_BAR.height()}；原来 36 > 34 会溢出 2px）")
for _n in ("btn_min", "btn_max", "btn_close"):
    _b = getattr(ow, _n, None)
    if _b is None or not _b.isVisible():
        continue
    _p = _b.mapTo(_BAR, _QP(0, 0))
    ck(_p.y() + _b.height() - 1 < _LINE_Y,
       f"H2. {_n} 底边（y={_p.y() + _b.height() - 1}）在底边线（y={_LINE_Y}）之上")
_pm = _BAR.grab()
_dpr = _pm.devicePixelRatio() or 1.0
_img = _pm.toImage()
_ydev = int(_LINE_Y * _dpr)
_bx = ow.btn_close.mapTo(_BAR, _QP(0, 0)).x()
_line_col = _img.pixelColor(5, _ydev).name()
_under = [_img.pixelColor(int((_bx + _dx) * _dpr), _ydev).name()
          for _dx in (6, ow.btn_close.width() // 2, ow.btn_close.width() - 6)]
ck(_line_col == _under[0] == _under[1] == _under[2],
   f"H3. 关闭按钮正下方那条线**同色**（左侧 {_line_col} vs 按钮下 {_under}）"
   " —— 原来是按钮自己的边框色顶在那里，看着像线断了一截")

# ---------------------------------------------------------------- I 初次进入的音源初评
# §2026-09-23（用户）："初次进入软件时，把各个源在各个平台扫描一次，留个初步的排序。"
# 打桩验接线（不联网）：没有排序记录才点火一次、**点火是毫秒级的**（不等结果、不起线程）、
# 已有记录不重复点火、结果由主线程那条 /sources 轮询带进状态文字。
print("\n[I] 首次进入的音源初评接线（打桩，不联网）", flush=True)
import core.lx_bridge as _lb                                        # noqa: E402
_calls = {"kick": 0}
_st = {"rank": None}
_orig_state, _orig_kick = _lb.bridge_state, _lb.warmup_sources
try:
    def _fake_state(timeout=1.0, port=_lb.DEFAULT_PORT):
        return {"ok": True, "loading": False, "rank": _st["rank"], "warmupRunning": False}

    def _fake_kick(platforms=None, port=_lb.DEFAULT_PORT, wait=False):
        _calls["kick"] += 1
        return {"ok": True, "started": True, "running": True}      # 立即返回，不等结果

    _lb.bridge_state = _fake_state
    _lb.warmup_sources = _fake_kick
    # 2026-11-11：首启初评改成"首页首屏信号 + 12s 静默期"才点火。这里直接调 `_warmup_kick`
    # 量接线本身，不再干等启动/信号定时器。
    player._warmup_firing = False
    player._home_first_screen_busy = lambda: False
    _home = getattr(getattr(player, "shell", None), "_home", None)
    ck(hasattr(_home, "first_screen_ready"),
       "I0. 首页提供 `first_screen_ready` 信号（首屏落定后通知初评）")
    _t0 = time.monotonic()
    player._warmup_kick(0)
    _kick_ms = (time.monotonic() - _t0) * 1000
    ck(_calls["kick"] == 1 and _kick_ms < 500,
       f"I1. 没有排序记录时点火一次、且是毫秒级（{_calls['kick']} 次 / {_kick_ms:.0f}ms）")

    _before = _calls["kick"]
    player._home_first_screen_busy = lambda: True
    player._warmup_kick(0)
    ck(_calls["kick"] == _before,
       f"I1b. 首页首屏还在取数据时让路，不点火（仍是 {_calls['kick']} 次）")
    player._home_first_screen_busy = lambda: False

    _st["rank"] = {"combos": 64, "ok": 14}                          # 已有记录
    player._warmup_kick(0)
    ck(_calls["kick"] == _before,
       f"I3. 已有排序记录时**不再**点火（仍是 {_calls['kick']} 次）")

    ow._on_sources_done({"sources": [{"name": "x", "ok": True, "platforms": ["kw"]}],
                         "rank": {"combos": 64, "ok": 14}})
    pump(0.3)
    ck("初步排序已就绪" in ow.lbl_src.text(),
       f"I4. 结果由主线程的轮询带进状态文字（{ow.lbl_src.text()[:44]!r}）")
finally:
    _lb.bridge_state, _lb.warmup_sources = _orig_state, _orig_kick

print("\n" + "=" * 88)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}")
for _m in FAIL:
    print("  ✗ " + _m)
print("=" * 88)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
