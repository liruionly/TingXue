# -*- coding: utf-8 -*-
r"""§2026-09-21（用户）实机验证：本地列表右键 → "在在线音乐中搜索「…」"。

用户："本地播放列表也需支持右键选择关键字在在线音乐中搜索"。

  [A] 关键词推导（纯函数）：从**文件名**猜出 歌名 / 歌手，与在线面板右键那两项同源
      （`name_for_search` 去括号 / `artist_for_search` 取首位歌手）；
  [B] 菜单：真的多出这两项，点哪项就发哪个关键词（用假 QMenu 记录文案并"点"它）；
  [C] 整链路：信号 → 组合根 → **展开在线面板** + 填词 + 搜索 + 同步标题栏开关；
      空关键词不展开、不搜；
  [D] 回归：在线面板自己的 `search_with_keyword()`（本次从 `_search_with_keyword` 改名）
      仍然照常填词并搜索。
  [E] **右键菜单配色跟亮/暗主题**（§2026-09-23 用户报"本地列表右键菜单不跟主题"）：
      真渲染菜单数像素判底色（不是只看"设了字符串"）；本窗两处菜单构造点都套上；
      切主题后新弹的菜单换新配色；在线音乐窗装的是**同一份** `config.menu_qss()`。

**联网在哪**：`OnlineMusicDialog.search_with_keyword()` 最后会 `_on_search()` 真联网。
探针把它换成记录器 —— 这段要验的是"联动链路"，不是音源本身。
面板启动时的音源状态轮询是后台的，不影响断言。

用法（用**你实际使用的**解释器）：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_list_online_search.py
"""
import os
import shutil
import sys
import tempfile
import threading
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_los_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP                         # noqa: E402
from ui import ui_playlist_window as plw  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def pump(app, sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


def _watchdog():
    time.sleep(180)
    print("\n!! 看门狗超时（180s）—— 上面最后一行就是卡住的位置", flush=True)
    sys.stdout.flush()
    os._exit(9)


print("=" * 88)
print("§2026-09-21：本地列表右键 → 在在线音乐中搜索「…」")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)
threading.Thread(target=_watchdog, daemon=True).start()


class _FakeAction:
    def __init__(self, text):
        self.text = text
        self.tooltip = ""
        self.enabled = True

    def setToolTip(self, t):
        self.tooltip = t

    def setEnabled(self, on):
        self.enabled = bool(on)


class _FakeMenu:
    """假 QMenu：记录 addAction 的**文案**，`exec()` 时返回预先指定要"点"的那一项。

    真 QMenu 会模态弹出、探针里必卡死；而本段要验的恰恰是"文案对不对 + 点了发什么关键词"。
    §2026-09-23：顺手记下 `setStyleSheet`（窗口会给菜单套主题配色，见 [D] 段）。
    """
    pick_text = None
    labels = []
    qss = None

    def __init__(self, parent=None):
        _FakeMenu.labels = []
        _FakeMenu.qss = None
        self._acts = []

    def setStyleSheet(self, s):
        _FakeMenu.qss = s

    def addAction(self, text):
        a = _FakeAction(text)
        self._acts.append(a)
        _FakeMenu.labels.append(text)
        return a

    def addSeparator(self):
        _FakeMenu.labels.append("————")
        return None

    def addMenu(self, text):
        """子菜单（§8.219「转换为 MP3」）：本探针不点它，返回自身即可记录文案。"""
        _FakeMenu.labels.append(text)
        return self

    def setToolTip(self, _t):
        pass

    def setEnabled(self, _on):
        pass

    def exec(self, _pos):                      # noqa: A003（模仿 Qt 命名）
        if _FakeMenu.pick_text is None:
            return None
        for a in self._acts:
            if a.text == _FakeMenu.pick_text:
                return a
        return None


app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump(app, 0.6)

music = tempfile.mkdtemp(prefix="mp_los_mus_")


def _mk(name, seconds=2.0):
    """造一个"存在的音频文件"（内容是静音 WAV；本探针只关心文件名与入库）。"""
    p = os.path.join(music, name)
    with wave.open(p, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * int(8000 * seconds))
    return p


s1 = _mk("笑纳 - 花僮.wav")
s2 = _mk("爱情主演(DJ何鹏版) - 欧阳尚尚.wav")
s3 = _mk("纯歌名.wav")

win = player.list_win
ow = player.online_win
win.playlist.clear_audio()
win.playlist.add_files([s1, s2, s3])
win.refresh()
pump(app, 0.5)

# ------------------------------------------------------------------ [A] 推导
print("\n[A] 关键词推导（从文件名猜 歌名/歌手）", flush=True)
ck(win.online_search_keywords(s1) == [("歌名", "笑纳"), ("歌手", "花僮")],
   "A1. 「笑纳 - 花僮」→ 歌名「笑纳」+ 歌手「花僮」",
   str(win.online_search_keywords(s1)))
ck([k for _l, k in win.online_search_keywords(s2)] == ["爱情主演", "欧阳尚尚"],
   "A2. 括号里的版本标注被去掉（`name_for_search` 的功劳）",
   str(win.online_search_keywords(s2)))
ck(win.online_search_keywords(s3) == [("歌名", "纯歌名")],
   "A3. 没有分隔符的文件名 → 只有「歌名」一项", str(win.online_search_keywords(s3)))
ck(win.online_search_keywords("") == [] and win.online_search_keywords(None) == [],
   "A4. 空路径 → 没有可搜的词（菜单里就不出现这两项）")

# ------------------------------------------------------------------ [B] 菜单
print("\n[B] 右键菜单里真的多了这两项，且点了发对关键词", flush=True)
plw.QMenu = _FakeMenu
sigs = []
win.request_online_search.connect(lambda k: sigs.append(k))
item0 = win.list.item(0)
# 等列表真正排好版（`visualItemRect` 要有真实几何，否则 pos 命中不到行）
_t0 = time.monotonic()
while time.monotonic() - _t0 < 2 and win.list.visualItemRect(item0).isEmpty():
    pump(app, 0.05)
pos = win.list.visualItemRect(item0).center()
ck(not win.list.visualItemRect(item0).isEmpty(), "B0. 前置：列表里有行且能算出行矩形")

_FakeMenu.pick_text = None                  # 只建菜单、不点任何项
win._on_menu(pos)
labels = list(_FakeMenu.labels)
ck("在在线音乐中搜索「笑纳」（按歌名）" in labels, "B1. 菜单里有「按歌名」那一项", str(labels))
ck("在在线音乐中搜索「花僮」（按歌手）" in labels, "B2. 菜单里有「按歌手」那一项")
ck(sigs == [], "B3. 只是把菜单弹出来、没点项 → 不发信号")

_FakeMenu.pick_text = "在在线音乐中搜索「笑纳」（按歌名）"
win._on_menu(pos)
pump(app, 0.3)
ck(sigs == ["笑纳"], "B4. 点「按歌名」→ 发出关键词「笑纳」", str(sigs))

_FakeMenu.pick_text = "在在线音乐中搜索「花僮」（按歌手）"
win._on_menu(pos)
pump(app, 0.3)
ck(sigs == ["笑纳", "花僮"], "B5. 点「按歌手」→ 发出关键词「花僮」", str(sigs))

# 且原有菜单项一个都没少（别把旧功能挤掉了）
for _want in ("播放", "从列表移除", "删除文件", "打开所在文件夹", "清空列表"):
    ck(_want in labels, f"B6. 原有「{_want}」仍在菜单里")

# ------------------------------------------------------------------ [C] 整链路
print("\n[C] 信号 → 组合根 → 展开在线面板 + 填词 + 搜索", flush=True)
hits = []
ow._on_search = lambda *a, **k: hits.append(1)      # 别真联网
player.shell.set_panel_visible(ow, False)
pump(app, 0.3)
ck(player.shell.panel_visible(ow) is False, "C0. 前置：先把在线面板收起来")
ck(hits == [], "C0b. 前置：没有待处理的搜索")

win.request_online_search.emit("花僮")
pump(app, 0.4)
ck(player.shell.panel_visible(ow) is True, "C1. **在线面板被展开了**")
ck(ow.edit_kw.text() == "花僮", f"C2. 搜索框已填上关键词（{ow.edit_kw.text()!r}）")
ck(len(hits) == 1, "C3. **确实发起了搜索**（走 `search_with_keyword`）")
ck(player.player_win.btn_toggle_online.isChecked(),
   "C4. 标题栏那个「在线音乐」开关同步成「开」")
ck(ow.edit_kw.hasFocus(), "C5. 键盘焦点落在搜索框（可以直接改词重搜）")

# 空关键词：不该展开、也不该搜
player.shell.set_panel_visible(ow, False)
pump(app, 0.3)
before = len(hits)
win.request_online_search.emit("   ")
pump(app, 0.3)
ck(player.shell.panel_visible(ow) is False and len(hits) == before,
   "C6. 空关键词 → 不展开、不搜索")

# ------------------------------------------------------------------ [D] 回归
print("\n[D] 回归：在线面板自己的入口（本次由 `_search_with_keyword` 改名）", flush=True)
player.shell.set_panel_visible(ow, True)
pump(app, 0.2)
n0 = len(hits)
ow.search_with_keyword("邓紫棋")
pump(app, 0.3)
ck(ow.edit_kw.text() == "邓紫棋" and len(hits) == n0 + 1,
   "D1. `search_with_keyword()` 照常填词并搜索（面板右键仍走它）")
n1 = len(hits)
ow.search_with_keyword("   ")
ck(len(hits) == n1, "D2. 空词只提示、不搜索")

# ------------------------------------------------------------------ [E] 右键菜单跟主题
print("\n[E] 右键菜单配色跟亮/暗主题（§2026-09-23 用户报「本地列表右键菜单不跟主题」）", flush=True)


def _dominant(img):
    """取图片里出现最多的颜色（用它判"菜单底色到底是哪个色"，比单点取样稳）"""
    from collections import Counter  # noqa: PLC0415
    cnt = Counter()
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            cnt[img.pixelColor(x, y).name()] += 1
    return cnt.most_common(1)[0][0]


# 为什么用**真渲染**而不是只看"设了字符串"：本轮 bug 的现象就是"字符串一套、显示另一套"
# （菜单压根没套样式）。所以直接把菜单画出来数像素 —— 这才是用户看到的东西。
from PySide6.QtWidgets import QMenu as RealQMenu  # noqa: E402

for _dark in (True, False):
    _m = RealQMenu(win)
    _m.setStyleSheet(config.menu_qss(_dark))
    _m.addAction("测试菜单项一")
    _m.addAction("测试菜单项二")
    _m.show()
    pump(app, 0.2)
    _got = _dominant(_m.grab().toImage())
    ck(_got == config.menu_palette(_dark)["menu_bg"],
       f"E1-{'夜' if _dark else '昼'}. 菜单底色 = {config.menu_palette(_dark)['menu_bg']}"
       f"（实测 {_got}）")
    _m.hide()
    _m.deleteLater()

# 本窗两处菜单构造点（选项卡右键 `build_tab_menu` / 列表右键 `_on_menu`）都得套上
plw.QMenu = RealQMenu
_m2 = win.build_tab_menu(0)[0]
ck(_m2.styleSheet() == config.menu_qss(bool(win.dark_mode)),
   "E2. 选项卡右键菜单套了当前主题的配方")
_m2.deleteLater()

plw.QMenu = _FakeMenu
_FakeMenu.pick_text = None
win._on_menu(pos)
ck(_FakeMenu.qss == config.menu_qss(bool(win.dark_mode)),
   "E3. 列表右键菜单（`_on_menu`）套了当前主题的配方")

# 切主题 → 之后新弹的菜单必须用新配色（菜单是每次新建的，所以这条天然成立；守住它）
_dark0 = bool(win.dark_mode)
player._set_dark(not _dark0)
pump(app, 0.35)
win._on_menu(pos)
ck(_FakeMenu.qss == config.menu_qss(bool(win.dark_mode)) and _FakeMenu.qss != config.menu_qss(_dark0),
   f"E4. 切到{'夜晚' if not _dark0 else '白天'}后新弹的菜单用新主题配色")
player._set_dark(_dark0)
pump(app, 0.35)
plw.QMenu = RealQMenu

# 在线音乐窗那份**不再手写**，装的是同一份配方（否则又是"一处写、一处漏"）
ck(config.menu_qss(bool(ow.dark_mode)) in ow.styleSheet(),
   "E5. 在线音乐窗也装同一份 `config.menu_qss()` 配方（消掉重复的那份）")

# ------------------------------------------------------------------ [F] §8.141 切页
print("\n[F] §8.141：在 歌单/排行榜 页右键搜词 → 自动切回「在线音乐」页", flush=True)
# 先给排行榜右栏塞一行假数据：`_on_page_tab_changed` 只在"榜单清单为空"时才联网拉榜，
# 塞一行就不会触发真网络（本段验的是切页，不是榜单接口）。
try:
    ow.chart_board_list.addItem("（探针占位，避免联网拉榜）")
except Exception:  # noqa: BLE001
    pass
_i_chart = ow._page_index("chart")
ow.tab_bar.setCurrentIndex(_i_chart)
pump(app, 0.3)
ck(ow._cur_page() == "chart" and ow.stack.currentIndex() == _i_chart,
   f"F1. 前置：停在「排行榜」页（{ow._cur_page()}）")
hits.clear()
ow.search_with_keyword("周杰伦")
pump(app, 0.3)
ck(ow._cur_page() == "search",
   f"F2. 搜完**自动切到「在线音乐」页**（现在 {ow._cur_page()}）"
   "—— 用户：搜索有，但是不会切过去")
ck(ow.tab_bar.currentIndex() == ow._page_index("search")
   and ow.stack.currentIndex() == ow._page_index("search"),
   "F3. 页签与内容区下标一致（页键单一事实来源仍是 `_PAGES`）")
ck(len(hits) == 1 and ow.edit_kw.text() == "周杰伦",
   f"F4. 词照样填了、也搜了（{ow.edit_kw.text()!r} / {len(hits)} 次）")
# 已在搜索页时再调 → 幂等（不该把页签切到别处）
_i_now = ow.tab_bar.currentIndex()
ow.show_search_page()
pump(app, 0.2)
ck(ow._cur_page() == "search" and ow.tab_bar.currentIndex() == _i_now,
   "F5. 已经在搜索页时 `show_search_page()` 是幂等的")
# 空词：不切页、不搜
ow.tab_bar.setCurrentIndex(_i_chart)
pump(app, 0.2)
_n_before = len(hits)
ow.search_with_keyword("   ")
pump(app, 0.2)
ck(ow._cur_page() == "chart" and len(hits) == _n_before,
   "F6. 空词 → 既不切页也不搜")

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
player.quit()
shutil.rmtree(music, ignore_errors=True)
shutil.rmtree(_PERSIST_TMP, ignore_errors=True)
os._exit(0 if not FAIL else 1)
