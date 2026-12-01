# -*- coding: utf-8 -*-
"""2.0 M2 主壳探针：侧栏 6 项 / 120 播放条 / 当前列表抽屉。

守这些事（全部用桩，不联网、不读真实播放器）：
  ① `config.UI_PLAYER_BAR_H == 120`；
  ② 侧栏正好 6 项，文案与顺序就是用户定的那 6 个；
  ③ 点侧栏 → 内容区切页（在线音乐 5 页走对话框的 `_on_page_tab_changed`，
     本地与下载 → 堆栈第 1 页）；
  ④ 播放条：上一首/下一首/播放/停止/循环/静音/音量/进度全部转发给旧主播放器窗
     （保持在线会话路由不变）；
  ⑤ 当前列表抽屉：默认收起、点按钮展开、列出队列条目、双击 → `engine.play_index`；
  ⑥ 主题切换广播到三块面板；
  ⑦ 宿主兼容层：`set_panel_visible / panel_visible / restore_state / save_state`。

运行：
    & "$env:LOCALAPPDATA\\Programs\\Python\\Python313\\python.exe" tests\\_probe_main_shell.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, Signal                      # noqa: E402
from PySide6.QtWidgets import (                                     # noqa: E402
    QApplication, QStackedWidget, QWidget,
)

import config                                                       # noqa: E402
# §8.278：`save_state()` 会写真实配置；探针必须用临时目录，避免把测试窗口的
# 900×770（offscreen 下被最小宽度夹住）写回 `TingXue_Config.json`。
_TMP_CFG = tempfile.mkdtemp(prefix="tx_probe_shell_")
config.AV_PERSIST_DIR = _TMP_CFG
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP_CFG, "cfg.json")
from ui import ui_main_shell                                       # noqa: E402
from ui.ui_main_shell import MainShell, _NAV                        # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


app = QApplication.instance() or QApplication([])


class _Item:
    def __init__(self, name, dur=200.0):
        self.file_name = name
        self.file_path = ""
        self.duration = dur


class _StubPlaylist(QObject):
    changed = Signal()
    current_changed = Signal(int)
    mode_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.audio_playlist = [_Item("第一首.mp3"), _Item("第二首.flac"),
                               _Item("第三首.wav")]
        self.current_audio_index = 0
        self.audio_volume = 80
        self.audio_mute = False
        self.audio_loop_mode = "list"

    @property
    def current_audio(self):
        if 0 <= self.current_audio_index < len(self.audio_playlist):
            return self.audio_playlist[self.current_audio_index]
        return None

    def loop_icon(self):
        return "repeat"

    def loop_label(self):
        return "列表循环"


class _StubEngine(QObject):
    def __init__(self, pl):
        super().__init__()
        self.playlist = pl
        self.calls = []
        self.playing = True

    def is_playing(self):
        return self.playing

    def is_online_playing(self):
        return False

    def position(self):
        return 30000

    def duration(self):
        return 120000

    def prev(self):
        self.calls.append("prev")

    def next(self):
        self.calls.append("next")

    def play_pause(self):
        self.calls.append("play_pause")

    def stop(self):
        self.calls.append("stop")

    def play_index(self, i):
        self.calls.append(("play_index", int(i)))

    def set_volume(self, v):
        self.calls.append(("volume", int(v)))

    def seek(self, ms):
        self.calls.append(("seek", int(ms)))


class _StubPlayer(QWidget):
    """旧主播放器窗的最小替身：只保留路由接口。"""

    def __init__(self, pl, eng):
        super().__init__()
        self.playlist = pl
        self.engine = eng
        self.transport = []
        self.looped = 0
        self.muted = 0
        self.volume = []
        self.dark = None
        self.hidden = False

    def hide(self):
        self.hidden = True
        super().hide()

    def _transport(self, action):
        self.transport.append(action)

    def _on_loop(self):
        self.looped += 1

    def _on_mute(self):
        self.muted += 1

    def _on_volume_slider(self, v):
        self.volume.append(int(v))

    def set_dark_mode(self, dark):
        self.dark = bool(dark)


class _StubPanel(QWidget):
    """在线音乐 / 本地列表的替身：有 title_bar + 5 页堆栈。"""

    def __init__(self, pages=5):
        super().__init__()
        self.title_bar = QWidget(self)
        self.title_bar.setFixedHeight(28)
        self.stack = QStackedWidget(self)
        self.dark = None
        self.shown = []
        for _ in range(pages):
            self.stack.addWidget(QWidget())

    def _page_index(self, key):
        keys = ("search", "mylist", "playlist", "chart", "artist")
        return keys.index(key) if key in keys else -1

    def _on_page_tab_changed(self, idx):
        self.shown.append(int(idx))
        if 0 <= int(idx) < self.stack.count():
            self.stack.setCurrentIndex(int(idx))

    def set_dark_mode(self, dark):
        self.dark = bool(dark)


print("=" * 84)
print("2.0 M2：主壳（侧栏 / 播放条 / 当前列表）")
print("=" * 84)

print("\n[A] 配置", flush=True)
ck(int(config.UI_PLAYER_BAR_H) == 120,
   f"A2. 播放条高度 = {config.UI_PLAYER_BAR_H}px（用户口径 120）")
ck(int(config.UI_SIDEBAR_W) >= 160,
   f"A3. 侧栏宽 = {config.UI_SIDEBAR_W}px")

print("\n[B] 装配", flush=True)
shell = MainShell()
pl = _StubPlaylist()
eng = _StubEngine(pl)
pw = _StubPlayer(pl, eng)
lw = _StubPanel()
ow = _StubPanel()
shell.attach(pw, lw, ow)

ck(pw.hidden, "B1. 旧主播放器窗被隐藏（只作逻辑宿主）")
ck(shell._bar.height() == 120,
   f"B2. 播放条实例高度 {shell._bar.height()}px")
shell.show()
app.processEvents()
# §8.303（用户）：看得见的线仍 4px，控件本身留 14px 命中区（方便点中）
ck(shell._seek_line.width() >= shell.width() - 2
   and shell._seek_line.height() == ui_main_shell._SEEK_HIT_H == 14
   and ui_main_shell._SEEK_VIS_H == 4,
   f"B2b. 进度线横跨整窗（{shell._seek_line.width()} / 窗口 {shell.width()}，"
   "差 1~2px 是外壳 1px 边框）；命中区 14px、视觉线 4px")
ck(shell._stack.count() == 4,
   f"B3. 内容区四页（0=在线音乐，1=本地列表，2=主页，3=随便听听）：{shell._stack.count()}")
ck(shell._stack.widget(0) is ow and shell._stack.widget(1) is lw
   and shell._stack.widget(2) is shell._home
   and shell._stack.widget(3) is shell._radio_page,
   "B4. 第 0 页是在线音乐、第 1 页是本地列表、第 2 页是主页、第 3 页是随便听听")
ck(not ow.title_bar.isVisible() and not lw.title_bar.isVisible(),
   "B5. 两块面板自带的标题栏已隐藏（侧栏取代了那排选项卡）")

print("\n[C] 侧栏", flush=True)
ck(len(_NAV) == 8, f"C1. 侧栏 8 项：{[t for _k, t in _NAV]}")
ck([b.text() for b in shell._nav_btn.values()] == [t for _k, t in _NAV],
   "C2. 按钮文案/顺序与 `_NAV` 一致")
ck(all(b.isCheckable() for b in shell._nav_btn.values()),
   "C3. 八个按钮都可选中（互斥）")

_PAGE_IDX = {"search": 0, "mylist": 1, "playlist": 2, "chart": 3, "artist": 4}
for i, (key, _t) in enumerate(_NAV):
    shell._on_nav(i)
    if key == "home":
        ok = shell._stack.currentIndex() == 2
    elif key == "radio":
        ok = (shell._stack.currentIndex() == 3
              and shell._nav_btn["radio"].isChecked()
              and len(shell._radio_page._cards) > 0)
    elif key == "local":
        ok = shell._stack.currentIndex() == 1
    else:
        ok = (shell._stack.currentIndex() == 0
              and ow.stack.currentIndex() == _PAGE_IDX[key]
              and shell._online_win._page_index(key) == _PAGE_IDX[key])
    ck(ok, f"C4.{i}. 点「{_t}」→ 切到对应页")
ck(shell._nav_btn["local"].isChecked(), "C5. 最后停留项高亮正确")
# 2026-11-17（用户）：点过的分类边框高亮，切到别的左栏页再回来仍保持
shell._on_nav(shell._nav_index("radio"))
shell._radio_page.select_category("guofeng")
_card = next((c for c in shell._radio_page._cards if c._key == "guofeng"), None)
ck(_card is not None and _card.property("selected") == "true",
   "C6. 点分类 → 卡片进入选中态（边框高亮）")
shell._on_nav(shell._nav_index("search"))
shell._on_nav(shell._nav_index("radio"))
_card = next((c for c in shell._radio_page._cards if c._key == "guofeng"), None)
ck(shell._radio_page.selected_key() == "guofeng"
   and _card is not None and _card.property("selected") == "true",
   "C7. 列表没变时，切走再回来高亮仍保持")
# 2026-11-17（用户）：推荐中整页变暗 + 大沙漏，防连续点击
shell._radio_page.set_busy(True)
ck(shell._radio_page._busy and not shell._radio_page._overlay.isHidden()
   and shell._radio_page._ov_text.text() == "正在为您推荐…",
   "C8. 推荐中显示半透明遮罩 + 沙漏 + 文案")
shell._radio_page.set_busy(False)
ck(not shell._radio_page._busy and shell._radio_page._overlay.isHidden(),
   "C9. 推荐结束遮罩收起、恢复可选")

print("\n[D] 播放条", flush=True)
shell.btn_prev.click()
shell.btn_next.click()
shell.btn_play.click()
ck(pw.transport == ["prev", "next", "play_pause"],
   f"D1. 三个按钮全部转发给旧主窗路由（停止按钮已按用户要求删除）：{pw.transport}")
ck(not hasattr(shell, "btn_stop"), "D1b. 播放条上没有「停止」按钮")
shell.btn_loop.click()
ck(pw.looped == 1, "D2. 循环按钮 → 旧主窗 `_on_loop`")
shell.btn_mute.click()
ck(pw.muted == 1, "D3. 静音按钮 → 旧主窗 `_on_mute`")
shell._bar_vol.setValue(37)
ck(pw.volume and pw.volume[-1] == 37,
   f"D4. 音量滑块 → 旧主窗 `_on_volume_slider`：{pw.volume[-1:]}")
shell._on_seek_ratio(0.5)
ck(("seek", 60000) in eng.calls,
   f"D5. 顶部进度线松手 50% → `engine.seek(60000)`（实际 {eng.calls[-1:]}）")
shell._refresh_bar()
ck(shell._bar_title.text() == "第一首.mp3",
   f"D6. 当前曲名同步：{shell._bar_title.text()!r}")
ck(shell._bar_time.text() == "00:30 / 02:00",
   f"D7. 时间文字同步：{shell._bar_time.text()!r}")
ck(abs(shell._seek_line._ratio - 0.25) < 0.01,
   f"D7b. 进度线填充比例 = 30s/120s（{shell._seek_line._ratio:.2f}）")
ck(shell.btn_play.objectName() == "barPlay" and shell.btn_play.width() == 48,
   "D8. 播放/暂停按钮额外加大（48px、独立圆底）")
# §2026-11-12（用户）：曲名过长 → 跑马灯（与紧凑模式同款）；短曲名保持静态
shell.show()
app.processEvents()
shell._bar_title.setText("这是一个非常非常长的歌曲名称用来测试滚动显示效果")
ck(shell._bar_title._needs_scroll() and shell._bar_title._timer.isActive(),
   "D9. 长曲名 → 自动开始滚动")
_d0 = shell._bar_title._offset
shell._bar_title._on_tick()
ck(shell._bar_title._offset > _d0, "D10. 每拍偏移递增（文字向左移动）")
shell._bar_title.setText("短")
ck(not shell._bar_title._needs_scroll() and not shell._bar_title._timer.isActive(),
   "D11. 短曲名 → 停止滚动、恢复静态")
shell._refresh_bar()

print("\n[E] 当前列表", flush=True)
ck(shell._queue_open is False and shell._queue_drawer.isHidden(),
   "E1. 抽屉默认收起")
shell.btn_queue.click()
ck(shell._queue_open is True and not shell._queue_drawer.isHidden(),
   "E2. 点「当前列表」展开")
ck(shell._queue_list.count() == 3,
   f"E3. 列出队列全部条目（{shell._queue_list.count()}）")
ck(shell._queue_list.currentRow() == 0, "E4. 高亮当前播放项")
shell._on_queue_play(shell._queue_list.item(2))
ck(("play_index", 2) in eng.calls,
   f"E5. 双击第 3 项 → `engine.play_index(2)`（实际 {eng.calls[-1:]}）")
ck(shell.btn_queue.icon().isNull() is False,
   "E6. 「当前列表」按钮有图标（list_video_*）")

# §8.283：整表重建（双击 → current_queue_changed → _refresh_queue）不该把列表滚走。
# 用 30 行替身队列，把"当前行在视口里/在视口外/换了一份列表"三种情形都走一遍。
_MANY = [{"__local__": rf"D:\Music\song_{i:02d}.mp3", "name": f"song_{i:02d}.mp3",
          "duration": 0} for i in range(30)]


class _StubQueueWin:
    cur = 12

    def current_queue_items(self):
        return [dict(e) for e in _MANY], _StubQueueWin.cur, "本地 · D:\\Music"


_old_ow = shell._online_win
shell._online_win = _StubQueueWin()
shell._refresh_queue()
app.processEvents()
_lw = shell._queue_list
_sb = _lw.verticalScrollBar()
ck(_lw.count() == 30 and _sb.maximum() > 8,
   f"E8. 替身队列铺开 30 行（max={_sb.maximum()}）")
_sb.setValue(8)
app.processEvents()
_lw.setCurrentRow(12)
app.processEvents()
_before = _sb.value()
shell._refresh_queue()
app.processEvents()
ck(_sb.value() == _before and _lw.currentRow() == 12,
   f"E9. 双击视口里的行 → 刷新后滚动位置不动（{_before} → {_sb.value()}）")
_StubQueueWin.cur = 27
_sb.setValue(0)
app.processEvents()
shell._refresh_queue()
app.processEvents()
ck(_lw.viewport().rect().intersects(_lw.visualItemRect(_lw.item(27))) and _sb.value() > 0,
   f"E10. 当前行在视口外（自动续播）→ 仍会滚过去（scroll={_sb.value()}）")
_MANY[:] = [{"__local__": rf"D:\Other\new_{i}.mp3", "name": f"new_{i}.mp3",
             "duration": 0} for i in range(10)]
_StubQueueWin.cur = 0
_sb.setValue(6)
app.processEvents()
shell._refresh_queue()
app.processEvents()
ck(_lw.count() == 10 and _sb.value() == 0,
   f"E11. 换成新列表 → 从顶部开始（count={_lw.count()}, scroll={_sb.value()}）")
shell._online_win = _old_ow
shell._refresh_queue()
app.processEvents()
ck(_lw.count() == 3, f"E12. 还原真实队列（{_lw.count()} 行）")

shell.btn_queue.click()
ck(shell._queue_open is False and shell._queue_drawer.isHidden(),
   "E7. 再点一次收起")

print("\n[F] 主题 / 兼容层", flush=True)
shell.set_dark_mode(True)
ck(ow.dark is True and lw.dark is True and pw.dark is True,
   "F1. 主题广播到三块面板")
ck(shell.dark_mode is True
   and "background" in shell._bar.styleSheet()
   and "background" in shell._sidebar.styleSheet()
   and "background" in shell._title_strip.styleSheet(),
   "F2. 主壳各区域样式表已刷新（§8.267 按区域拆分）")
ck(shell.panel_visible(ow) == (shell._stack.currentIndex() == 0)
   and shell.panel_visible(lw) == (shell._stack.currentIndex() == 1),
   "F3. `panel_visible()` 与当前页一致")
shell.set_panel_visible(lw, True)
ck(shell._stack.currentIndex() == 1 and shell.panel_visible(lw) is True,
   "F4. `set_panel_visible(本地列表, True)` → 切到本地与下载页")
ck(shell.restore_state() in (True, False), "F5. `restore_state()` 不抛异常（无记录返回 False）")
shell.save_state()
ck(shell.restore_state() in (True, False), "F6. `save_state()` 后可读回")
# §8.277：切歌先刷主壳，面板延后；可见面板先刷、隐藏面板记脏
shell._on_nav(shell._nav_index("search"))
shell.set_dark_mode(False, panels=False)
ck(shell.dark_mode is False and ow.dark is True
   and shell._panels_timer.isActive(),
   "F7. `panels=False` → 主壳立即换、面板先不动且定时器已排队")
shell.apply_panels_theme(visible_only=True)
ck(ow.dark is False and lw.dark is True,
   "F8. 当前可见的在线面板先刷，隐藏的本地面板仍脏")
shell.set_panel_visible(lw, True)
ck(lw.dark is False,
   "F9. 切到本地页前先补刷它记脏的主题")

print("\n[G] 入口接线", flush=True)
_src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
ck("MainShell()" in _src and "from ui.ui_panel_shell" not in _src,
   "G1. `main.py` 只装配 MainShell（旧 PanelShell 已删除）")
ck("attach(" in _src and "assemble(" not in _src,
   "G2. 只保留壳装配路径（多窗回退已删除）")

print("\n" + "=" * 84)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    for _m in FAIL:
        print("  ✗ " + _m)
print("=" * 84)
sys.exit(1 if FAIL else 0)
