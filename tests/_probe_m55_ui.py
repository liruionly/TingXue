# -*- coding: utf-8 -*-
"""2.0 M5.5 探针：当前列表浮层/影子列表/播放条改造/超窄滚动条/酷我封面。

守这些事（离屏、离线、临时配置目录）：
  A. `core/current_list` 落盘/重读/坏文件自愈；
  B. 在线窗的当前列表宿主：整单镜像、双击索引、本地追加、恢复上次列表；
  C. 主壳「当前列表」是**浮层**：不压缩内容区、点外面自动收起、双击走影子列表；
  D. 播放条：无停止、当前列表只留图标且在循环左侧、词/EQ 在其左侧、
     音量默认只有图标、悬停弹层、点击静音；
  E. 本地/下载列表滚动条是 6px 超窄款；
  F. 桥接侧酷我封面直连 `artistpicserver.kuwo.cn`（修"封面一直出错"）。

运行：
    & "$env:LOCALAPPDATA\\Programs\\Python\\Python313\\python.exe" tests\\_probe_m55_ui.py
"""
import json
import os
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["AV_LX_AUDIO_CACHE"] = "0"

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, Signal    # noqa: E402
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPalette, QPixmap  # noqa: E402
from PySide6.QtWidgets import (                                            # noqa: E402
    QApplication, QHBoxLayout, QPushButton, QStackedWidget, QWidget,
)

import config                                                              # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_m55_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")

import current_list as curlist                                             # noqa: E402
import ui.ui_online_music as om                                            # noqa: E402
import ui.ui_now_playing as npmod                                          # noqa: E402
from ui.ui_main_shell import MainShell                                     # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


app = QApplication.instance() or QApplication([])


def pump(sec=0.05):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


# ---------------------------------------------------------------- 在线窗桩
class _StubWorker:
    def __init__(self, token, kind, **kw):
        pass

    def start(self):
        pass


om._SimpleWorker = _StubWorker


class _FakeZone:
    zone_id = "A"
    display_name = "分区A"
    audio_loop_mode = "list"
    audio_volume = 80
    audio_mute = False


class _FakeAdapter(QObject):
    def __init__(self):
        super().__init__()
        self.online_running = False

    def play_audio_url(self, url, title="", allow_local=False, artist=""):
        self.online_running = True
        return True

    def is_online_playing(self):
        return self.online_running

    def online_play_state(self):
        return {"dur": 0, "pos": 0, "err": "", "invalid": False,
                "media_status": "BufferedMedia", "playing": True}

    def online_url(self):
        return ""

    def online_play_error(self):
        return ""

    def set_online_loop(self, on):
        pass

    def connect_online_finished(self, slot):
        pass

    def refresh_online_volume(self):
        pass

    def audio_is_playing(self):
        return self.online_running

    def audio_play(self):
        self.online_running = True

    def audio_pause(self):
        self.online_running = False

    def audio_stop(self):
        self.online_running = False

    def audio_position(self):
        return 0

    def audio_duration(self):
        return 0

    def seek_audio(self, ms):
        pass


class _FakeMW(QObject):
    theme_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.zone_a = _FakeZone()
        self.zone_b = None
        self.active_zone = self.zone_a
        self.adapter = _FakeAdapter()
        self.players = {self.zone_a.zone_id: self.adapter}
        self.audio_panel_a = None
        self.audio_panel_b = None
        self.dark_mode = True
        self.audio_vol_sliders = {}
        self.on_add_audio = None

    def _set_audio_volume(self, zid, value):
        self.zone_a.audio_volume = int(value)


class _StubPlaylist(QObject):
    changed = Signal()
    current_changed = Signal(int)
    mode_changed = Signal(str)

    class _Item:
        def __init__(self, name):
            self.file_name = name
            self.file_path = ""
            self.duration = 200.0

    def __init__(self):
        super().__init__()
        self.audio_playlist = [self._Item("本地A.mp3"), self._Item("本地B.flac")]
        self.current_audio_index = 0
        self.audio_volume = 80
        self.audio_mute = False
        self.audio_loop_mode = "list"

    @property
    def current_audio(self):
        return self.audio_playlist[self.current_audio_index]

    def loop_icon(self):
        return "repeat"

    def loop_label(self):
        return "列表循环"


class _StubEngine(QObject):
    def __init__(self, pl):
        super().__init__()
        self.playlist = pl
        self.calls = []

    def is_playing(self):
        return False

    def is_online_playing(self):
        return False

    def position(self):
        return 0

    def duration(self):
        return 0

    def play_index(self, i):
        self.calls.append(("play_index", int(i)))

    def seek(self, ms):
        pass

    def set_volume(self, v):
        pass


class _StubInfo(QObject):
    eq_panel_requested = Signal()

    def __init__(self, text="", lines=None):
        super().__init__()
        self._text = text
        self._lines = list(lines or [])

    def lyric_text(self):
        return self._text

    def lyric_lines(self):
        return list(self._lines)

    def lyric_index(self, pos_ms=0):
        if not self._lines:
            return -1
        from core import lyrics as _ly
        return _ly.index_at(self._lines, int(pos_ms or 0))


class _StubPlayer(QWidget):
    request_hide_panel = Signal()
    request_app_minimize = Signal()
    request_toggle_desktop_lyric = Signal(bool)

    def __init__(self, pl, eng):
        super().__init__()
        self.playlist = pl
        self.engine = eng
        self.dark_mode = True
        self.transport = []
        self.muted = 0
        self.desktop_lyric = False
        self.info = _StubInfo()
        self.title_bar = QWidget(self)
        tl = QHBoxLayout(self.title_bar)
        tl.setContentsMargins(0, 0, 0, 0)
        self.btn_toggle_list = QPushButton("列表", self.title_bar)
        self.btn_toggle_online = QPushButton("在线音乐", self.title_bar)
        tl.addWidget(self.btn_toggle_list)
        tl.addWidget(self.btn_toggle_online)

    def _transport(self, action):
        self.transport.append(action)

    def _on_loop(self):
        pass

    def _on_mute(self):
        self.muted += 1

    def _on_volume_slider(self, v):
        pass

    def desktop_lyric_on(self):
        return bool(self.desktop_lyric)

    def set_dark_mode(self, dark):
        self.dark_mode = bool(dark)


class _FakeOnline(QWidget):
    current_queue_changed = Signal(object)

    def __init__(self):
        super().__init__()
        self.title_bar = QWidget(self)
        self.entries = [
            {"platform": "kw", "id": "1", "name": "在线甲", "artist": "歌手甲"},
            {"platform": "wy", "id": "2", "name": "在线乙", "artist": "歌手乙"},
            {"__local__": os.path.join(TMP, "本地丙.mp3"), "name": "本地丙"},
        ]
        self.idx = 1
        self.played = []

    def current_queue_items(self):
        return list(self.entries), self.idx, "经典老歌"

    def play_current_queue_index(self, i):
        self.played.append(int(i))
        self.idx = int(i)

    def _page_index(self, key):
        return 0

    def _on_page_tab_changed(self, idx):
        pass

    def set_dark_mode(self, dark):
        pass


print("=" * 84)
print("2.0 M5.5：当前列表浮层 / 影子列表 / 播放条 / 滚动条 / 封面")
print("=" * 84)

print("\n[A] current_list 持久化", flush=True)
curlist.reset_cache()
ck(curlist.load()["items"] == [], "A1. 没有文件 → 空列表")
items = [{"platform": "kw", "id": "1", "name": "甲", "artist": "A"},
         {"__local__": os.path.join(TMP, "x.mp3"), "name": "x.mp3"}]
ck(curlist.save(items, 1, "测试源"), "A2. 保存成功")
curlist.reset_cache()
d = curlist.load()
ck(len(d["items"]) == 2 and d["index"] == 1 and d["label"] == "测试源",
   f"A3. 重读一致（{len(d['items'])} 首 / idx={d['index']} / {d['label']}）")
with open(os.path.join(TMP, "current_list.json"), "w", encoding="utf-8") as f:
    f.write("{坏文件")
curlist.reset_cache()
ck(curlist.load()["items"] == [], "A4. 坏文件当空、不抛")
# §2026-11-10：`playing`（关闭前在播那一首的键）随列表一起落盘、重读一致
_pl = os.path.join(TMP, "playing.mp3")
open(_pl, "wb").close()
_play_key = "l:" + os.path.normcase(os.path.abspath(_pl))
curlist.save([{"__local__": _pl, "name": "playing.mp3"}], 0, "本地", _play_key)
curlist.reset_cache()
ck(curlist.load()["playing"] == _play_key, "A5. playing 落盘/重读一致")
with open(os.path.join(TMP, "current_list.json"), "w", encoding="utf-8") as f:
    json.dump({"version": 1, "label": "旧版", "index": 0,
               "items": [{"__local__": _pl, "name": "playing.mp3"}]}, f)
curlist.reset_cache()
ck(curlist.load()["playing"] == "", "A6. 旧文件缺 playing → 空串（向后兼容）")
curlist.clear()

print("\n[B] 在线窗：当前列表宿主", flush=True)
dlg = om.OnlineMusicDialog(main_window=_FakeMW(), parent=None)
entries = [
    {"platform": "kw", "id": "a", "name": "情歌", "artist": "梁静茹"},
    {"platform": "wy", "id": "b", "name": "稻香", "artist": "周杰伦"},
]
dlg._fill_current_queue(entries, "经典老歌", "playlist")
got, idx, label = dlg.current_queue_items()
ck(len(got) == 2 and label == "经典老歌", f"B1. 整单填充（{len(got)} 首 / {label}）")
ck(got[0].get("name") == "情歌", "B2. 顺序保持")
# 排行榜整单填充（`_mirror_current_queue` 已按 AUD-110 删除，这里直接校验填充入口）
dlg.chart_list.clear()
from PySide6.QtWidgets import QListWidgetItem                            # noqa: E402
for s in entries:
    it = QListWidgetItem(s["name"])
    it.setData(Qt.UserRole, s)
    dlg.chart_list.addItem(it)
dlg._current_queue_src = ""
dlg._fill_current_queue(entries, "排行榜", "chart", index=1)
got2, idx2, label2 = dlg.current_queue_items()
ck(len(got2) == 2 and label2 == "排行榜" and idx2 == 1,
   f"B3. 整单填充 + 指定当前行（{len(got2)} / {label2} / {idx2}）")
# 真正走 `_on_play`：点排行榜第 1 首 → 当前列表整单替换（用户第 3 条）
dlg._current_queue_src = ""
dlg._sess_source = ""
dlg._busy_play = False
dlg._on_play(dlg.chart_list.item(0))
got2b, idx2b, label2b = dlg.current_queue_items()
ck(len(got2b) == 2 and label2b == "排行榜" and dlg._sess_source == "current",
   f"B3b. 点列表歌曲 → 只把这一首加入当前列表并起播（{len(got2b)} / {label2b} / "
   f"{dlg._sess_source}）")
# 搜索结果（不属于任何会话）→ 只把这一首**追加**进当前列表，原有队列保留
item_single = QListWidgetItem("单曲")
item_single.setData(Qt.UserRole, {"platform": "kw", "id": "solo", "name": "单曲"})
dlg._busy_play = False
dlg._on_play(item_single)
got_s, _idx_s, label_s = dlg.current_queue_items()
ck(len(got_s) == 3 and label_s == "排行榜",
   f"B3c. 单曲试听 → 只追加这一首（{len(got_s)} / {label_s}）")
calls = []
_real_fav_play_index = dlg._fav_play_index
dlg._fav_play_index = lambda i: calls.append(int(i))
ck(dlg.play_current_queue_index(0), "B4. 双击当前列表 → 走 current 会话")
ck(calls == [0] and dlg._sess_source == "current",
   f"B5. 起播索引与来源（{calls} / {dlg._sess_source}）")
p1 = os.path.join(TMP, "a.mp3")
p2 = os.path.join(TMP, "b.mp3")
p3 = os.path.join(TMP, "c.mp3")
for p in (p1, p2, p3):
    open(p, "wb").close()
dlg.set_current_queue_local([p1, p2], 1, "本地 · 全部")
got3, idx3, label3 = dlg.current_queue_items()
ck(len(got3) == 2 and idx3 == 1 and all(x.get("__local__") for x in got3),
   f"B6. 本地整目录替换（{len(got3)} 首 / idx={idx3} / {label3}）")
dlg.append_current_queue_local([p3, p3])
got4, _i4, _l4 = dlg.current_queue_items()
ck(len(got4) == 3, f"B7. 「加入当前列表」追加且去重（{len(got4)} 首）")
dlg.save_current_queue()
curlist.reset_cache()
saved = curlist.load()
ck(len(saved["items"]) == 3 and saved["label"].startswith("本地"),
   f"B8. 退出落盘（{len(saved['items'])} 首 / {saved['label']}）")
# 2026-11-10（用户）：本地单曲 → 追加到当前列表最后并立即起播（不再整目录替换）
# 这里换回**真实的** `_fav_play_index`：B5 的桩会把"本地条目 → _on_clist_play →
# play_current_queue_index → _fav_play_index" 这条递归路径遮掉（双击本地歌卡死就出在这）。
dlg._fav_play_index = _real_fav_play_index
p4 = os.path.join(TMP, "d.mp3")
open(p4, "wb").close()
ck(dlg.play_local_path_now(p4), "B8b. 本地单曲起播返回成功")
ck(dlg.mw.adapter.online_running is True,
   "B8b2. 本地单曲真的送进了播放器（没有递归卡死）")
got6, idx6, label6 = dlg.current_queue_items()
ck(len(got6) == 4 and idx6 == 3 and (got6[3].get("__local__") == p4)
   and dlg._sess_source == "current",
   f"B8c. 只追加这一首到末尾并选中（{len(got6)} / idx={idx6} / {label6} / "
   f"{dlg._sess_source}）")
curlist.save([{"platform": "kw", "id": "z", "name": "恢复曲"}], 0, "上次")
dlg2 = om.OnlineMusicDialog(main_window=_FakeMW(), parent=None)
ck(dlg2.restore_current_queue(), "B9. 启动恢复上次列表")
got5, _i5, label5 = dlg2.current_queue_items()
ck(len(got5) == 1 and got5[0].get("name") == "恢复曲" and label5 == "上次",
   f"B10. 恢复内容正确（{label5}）")
# §2026-11-10：恢复后要选中"关闭前那首"，且 playing 键优先于裸下标
lp = [os.path.join(TMP, f"恢复{_n}.mp3") for _n in "甲乙丙"]
for _p in lp:
    open(_p, "wb").close()
_restore_items = [{"__local__": p, "name": os.path.basename(p)} for p in lp]
dlg3 = om.OnlineMusicDialog(main_window=_FakeMW(), parent=None)
_restore_key = dlg3._queue_entry_key({"__local__": lp[2]})
curlist.reset_cache()
curlist.save(_restore_items, 0, "本地 · 恢复", _restore_key)   # index 故意指第 1 首
seen = []
dlg3._preload_current_queue_index = lambda i: seen.append(int(i)) or True
ck(dlg3.restore_current_queue(), "B11. 恢复（playing 键反查下标）")
ck(dlg3.current_queue_list.currentRow() == 2,
   f"B12. playing 键优先 → 选中第 3 首（{dlg3.current_queue_list.currentRow()}）")
ck(seen == [2], f"B13. 预载的正是恢复下标（{seen}）")
curlist.reset_cache()
ck(curlist.load()["index"] == 2,
   f"B14. 恢复后落盘下标没被覆盖成 -1（{curlist.load()['index']}）")
dlg3.close()
dlg.close()
dlg2.close()

print("\n[C] 主壳：当前列表浮层", flush=True)
shell = MainShell()
pl = _StubPlaylist()
eng = _StubEngine(pl)
pw = _StubPlayer(pl, eng)
pw.request_toggle_desktop_lyric.connect(
    lambda on: setattr(pw, "desktop_lyric", bool(on)))
ow = _FakeOnline()
lw = QWidget()
shell.attach(pw, lw, ow)
shell.show()
pump(0.1)
stack_w = shell._stack.width()
shell._toggle_queue(True)
pump(0.05)
ck(shell._queue_drawer.parent() is shell._content_host,
   "C1. 抽屉的父控件是内容区（不是布局里的兄弟）")
ck(shell._stack.width() == stack_w,
   f"C2. 展开不压缩内容区（{stack_w} → {shell._stack.width()}）")
ck(shell._queue_list.count() == 3,
   f"C3. 列出当前列表（{shell._queue_list.count()}）")
ck("经典老歌" in shell._queue_hint.text(),
   f"C4. 来源提示（{shell._queue_hint.text()}）")
ck(shell._queue_list.currentRow() == 1, "C5. 高亮当前行")
shell._on_queue_play(shell._queue_list.item(2))
ck(ow.played == [2], f"C6. 双击 → 影子列表起播（{ow.played}）")
# 点抽屉内部不收起
p_in = shell._queue_drawer.mapToGlobal(QPoint(8, 8))
ev_in = QMouseEvent(QEvent.MouseButtonPress, QPointF(8, 8),
                    QPointF(p_in), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
shell.eventFilter(shell._queue_drawer, ev_in)
ck(shell._queue_open, "C7. 点抽屉内部不收起")
# 点外面收起
ev_out = QMouseEvent(QEvent.MouseButtonPress, QPointF(2, 2),
                     QPointF(QPoint(2, 2)), Qt.LeftButton, Qt.LeftButton,
                     Qt.NoModifier)
shell.eventFilter(shell._stack, ev_out)
ck(not shell._queue_open, "C8. 点外面自动收起")

print("\n[D] 播放条改造", flush=True)
ck(not hasattr(shell, "btn_stop"), "D1. 已删除「停止」按钮")
ck(shell.btn_queue.text() == "", "D2. 当前列表只留图标（无文本）")
ck(shell.btn_loop.x() < shell.btn_volume.x() < shell.btn_eq.x()
   < shell.btn_lyric.x() < shell.btn_queue.x(),
   f"D3. 顺序：循环 < 音量 < EQ < 词 < 当前列表"
   f"（{shell.btn_loop.x()},{shell.btn_volume.x()},{shell.btn_eq.x()},"
   f"{shell.btn_lyric.x()},{shell.btn_queue.x()}）")
ck(shell.btn_loop.width() == 32 and shell.btn_volume.width() == 32
   and shell.btn_queue.width() == 32 and shell.btn_lyric.height() == 32,
   "D3g. 右侧图标按钮放大一号（32px）")
# §8.260：播放三键必须始终窗口居中，不随左侧曲名长短变化
shell._bar_title.setText("这是一个非常非常长的歌曲名称用来测试居中效果 - 歌手名字也很长")
shell._bar_artist.setText("歌手")
pump(0.05)
_play_cx = shell.btn_play.mapTo(shell, QPoint(shell.btn_play.width() // 2, 0)).x()
_bar_cx = shell._bar.mapTo(shell, QPoint(shell._bar.width() // 2, 0)).x()
ck(abs(_play_cx - _bar_cx) <= 1,
   f"D3b. 长曲名下播放键仍居中（播放键 {_play_cx} / 窗口 {_bar_cx}）")
shell._bar_title.setText("短")
pump(0.03)
_play_cx2 = shell.btn_play.mapTo(shell, QPoint(shell.btn_play.width() // 2, 0)).x()
ck(abs(_play_cx2 - _bar_cx) <= 1,
   f"D3c. 短曲名下同样居中（{_play_cx2} / {_bar_cx}）")
ck(shell._bar_time.x() < shell.btn_lyric.x(),
   f"D3d. 时长在「词」左侧（{shell._bar_time.x()} < {shell.btn_lyric.x()}）")
ck(shell._bar_title.y() < shell._bar_artist.y(),
   f"D3e. 曲名贴顶、歌手在下（{shell._bar_title.y()} < {shell._bar_artist.y()}）")
ck(shell._bar_title.maximumWidth() <= 220,
   f"D3f. 曲名限宽 {shell._bar_title.maximumWidth()}px（不挤压中间控件）")
# 用户 M5.10：曲名下方歌词（无边框/无背景、长句换行、最多两行）
pw.info = _StubInfo("这是一句很长的歌词，用来验证它会自动折到下一行而不会把播放条撑高")
shell._refresh_bar()
pump(0.03)
ck(shell._bar_lyric.text().startswith("这是一句很长的歌词"),
   "D3h. 当前歌词显示在曲名/歌手下方")
ck(shell._bar_lyric.wordWrap()
   and shell._bar_lyric.maximumWidth() <= 220
   and shell._bar_lyric.maximumHeight() <= 34,
   "D3i. 长歌词自动换行 + 限宽限高（最多两行）")
ck(not shell._bar_lyric.autoFillBackground(),
   "D3j. 歌词无背景无边框（纯文本）")
ck(shell._bar_lyric.y() > shell._bar_artist.y(),
   f"D3k. 歌词在歌手文本下方（{shell._bar_lyric.y()} > {shell._bar_artist.y()}）")
ck(not shell._vol_popup.isVisible(), "D4. 音量浮层默认隐藏")
shell.eventFilter(shell.btn_volume, QEvent(QEvent.Enter))
pump(0.02)
ck(shell._vol_popup.isVisible(), "D5. 悬停音量按钮 → 弹出滑块")
ck(shell._bar_vol.isVisible()
   and not hasattr(shell, "btn_popup_mute"),
   "D6. 浮层里只有竖向滑块（重复的静音按钮已删除）")
before = pw.muted
shell.btn_volume.click()
ck(pw.muted == before + 1, f"D7. 点击音量图标 → 静音（{pw.muted}）")
shell.eventFilter(shell.btn_volume, QEvent(QEvent.Leave))
pump(0.4)
ck(not shell._vol_popup.isVisible(), "D8. 移出后自动收起")

print("\n[E] 本地/下载滚动条", flush=True)
from ui import ui_local_download as ld                                   # noqa: E402
qss = ld._QSS
ck("QListWidget#ldFiles QScrollBar:vertical" in qss
   and "width:6px" in qss, "E1. 文件列表使用 6px 超窄纵向滚动条")
ck("QListWidget#ldTasks QScrollBar::handle:vertical" in qss
   and "min-height:30px" in qss, "E2. 下载列表同款（3px 圆角 / 30px 滑块）")
ck("add-line:vertical" in qss and "height:0" in qss, "E3. 箭头已隐藏")

print("\n[F] 酷我封面", flush=True)
srv = open(os.path.join(ROOT, "tools", "lx-source-bridge", "search.js"),
           "r", encoding="utf-8").read()
ck("artistpicserver.kuwo.cn" in srv and "rid_pic" in srv,
   "F1. 酷我封面走 albumcover 跳转接口（不再空手而归）")
ck("platform === 'kw' && id" in srv, "F2. 仅酷我启用该兜底")

print("\n[G] 默认字体 14 / 竖向音量 / 当前列表滚动条", flush=True)
ck(int(config.UI_FONT_SIZE_DEFAULT) == 14,
   f"G1. 默认字号 = {config.UI_FONT_SIZE_DEFAULT}px")
from ui import ui_font as _ui_font                                      # noqa: E402
ck("font-size:14px" in _ui_font.scale_qss("QLabel { font-size:12px; }",
                                         14.0 / _ui_font.BASELINE_PX),
   "G2. 14 号字按 12px 基线缩放（12 → 14）")
ck(shell._bar_vol.orientation() == Qt.Vertical, "G3. 音量滑块是竖向")
shell.eventFilter(shell.btn_volume, QEvent(QEvent.Enter))
pump(0.03)
_btn_top = shell.btn_volume.mapTo(shell, QPoint(0, 0)).y()
ck(shell._vol_popup.y() + shell._vol_popup.height() <= _btn_top,
   f"G4. 音量浮层在按钮正上方（popup 底 {shell._vol_popup.y() + shell._vol_popup.height()}"
   f" ≤ 按钮顶 {_btn_top}）")
_btn_cx = shell.btn_volume.mapTo(
    shell, QPoint(shell.btn_volume.width() // 2, 0)).x()
_pop_cx = shell._vol_popup.x() + shell._vol_popup.width() // 2
ck(abs(_btn_cx - _pop_cx) <= 2,
   f"G4b. 浮层水平居中于音量按钮（{_pop_cx} / {_btn_cx}）")
ck(shell._queue_list.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff,
   "G5. 当前列表横向滚动条已关闭")
ck("QListWidget#queueList QScrollBar:vertical" in shell._queue_drawer.styleSheet(),
   "G6. 当前列表纵向滚动条走 6px 超窄 QSS")
shell._hide_vol_popup()

print("\n[H] 自动补充封面", flush=True)
ck(config.cover_autofill_enabled({}) is True,
   "H1. 「自动补充下载封面」默认开")
from core import cover_art as _ca                                      # noqa: E402
ck(hasattr(_ca, "cover_bytes_by_search"), "H2. 跨平台封面搜索兜底已提供")
from ui.ui_player_window import PlayerWindow as _PW                     # noqa: E402
ck(hasattr(_PW, "cover_autofilled") and hasattr(_PW, "_maybe_autofill_cover"),
   "H3. 播放器有自动补封面信号与入口")
from ui.ui_settings_dialog import SettingsDialog                       # noqa: E402
_sdlg = SettingsDialog(parent=None, dark_mode=True)
ck(getattr(_sdlg, "cb_cover_autofill", None) is not None
   and _sdlg.cb_cover_autofill.isChecked(),
   "H4. 设置 → 歌词下载里有「自动补充下载封面」且默认勾选")
_sdlg.cb_cover_autofill.setChecked(False)
ck(config.cover_autofill_enabled() is False,
   "H5. 取消勾选即时落盘")
_sdlg.cb_cover_autofill.setChecked(True)
_sdlg.close()
_sdlg.deleteLater()

print("\n[I] 强调色带动整个 UI", flush=True)
from core import theme as _theme2                                      # noqa: E402
_theme2.set_runtime_theme("blue", "")
_base_panel = _theme2.theme_colors(True)["panel"].name()
_theme2.set_runtime_theme(accent="#22CC88")
_tint = _theme2.theme_colors(True)
shell.set_dark_mode(True)
dlg.set_dark_mode(True)
ck(_tint["panel"].name() != _base_panel,
   f"I1. 自定义青绿 → 面板染色（{_base_panel} → {_tint['panel'].name()}）")
ck(_tint["panel"].name() in shell._sidebar.styleSheet(),
   "I2. 主壳 QSS 使用染色后的面板色（§8.267 按区域拆分：看侧栏）")
# §8.304：外壳底色改成写进 `#tileContainer` 的 QSS（调色板填充会被 QStyleSheetStyle
# 按"没写 background"覆盖掉），所以这里改看样式表
# 清掉"主题没变就早退"的缓存键，强制按当前染色重刷一次外壳底色
dlg._theme_key = None
dlg._quick_theme_key = None
dlg._apply_theme()
_cont_qss = (getattr(dlg, "_page_qss", "") or dlg.styleSheet())
_tile_rule = (_cont_qss.split("#tileContainer {")[1].split("}")[0]
              if "#tileContainer {" in _cont_qss else "")
# 外壳底色必须写进 QSS、来自主题令牌（不是写死的 #2b2b2b，也不是透明）
ck("background:" in _tile_rule and "#2b2b2b" not in _tile_rule
   and "transparent" not in _tile_rule and "rgba(" not in _tile_rule,
   f"I3. 在线音乐外壳底色来自主题令牌（{_tile_rule.strip()[:64]}）")
# §8.303：关背景图时主壳底色用「面板」那一档（与列表/侧栏同色）；开图时仍用 bg
_expected_root = (_tint["bg"].name() if _theme2.wallpaper_on()
                  else _tint["panel"].name())
ck(shell._root_bg == _expected_root,
   f"I4. 主壳底色也跟随强调色（自绘 {shell._root_bg}，期望 {_expected_root}）")
ck("#2b2b2b" not in dlg.styleSheet(),
   "I5. 在线窗面板模式不再出现写死的 #2b2b2b")
_theme2.set_runtime_theme("blue", "")
shell.set_dark_mode(True)
dlg.set_dark_mode(True)
ck(_base_panel in shell._sidebar.styleSheet() and _base_panel in dlg.styleSheet(),
   "I6. 切回默认蓝 → 精确复原中性面")

print("\n[J] 歌曲播放模式（点封面进入）", flush=True)
ck(not shell._now_active and not shell._now_page.isVisible(),
   "J1. 默认不在播放模式")
ck(not shell.btn_collapse.isVisible(), "J2. 收起按钮默认隐藏")
ck(not shell.btn_fs.isVisible(), "J2b. 全屏/返回按钮默认隐藏")
ck(shell.btn_collapse.parent() is shell.btn_min.parent()
   and shell.btn_collapse.x() < shell.btn_min.x(),
   f"J3. 收起按钮在最小化左侧（{shell.btn_collapse.x()} < {shell.btn_min.x()}）")
from utils import main_icon_path as _mip                              # noqa: E402
ck(os.path.exists(_mip("chevron_down", True))
   and os.path.exists(_mip("chevron_down", False)),
   "J3b. chevron_down 黑白两枚图标都已入库")
ck(all(os.path.exists(_mip(n, d))
       for n in ("arrows_out", "arrows_in") for d in (True, False)),
   "J3c. arrows_in / arrows_out 黑白四枚图标都已入库")
# 点封面 → 进入
ew = QMouseEvent(QEvent.MouseButtonRelease, QPointF(10, 10), QPointF(10, 10),
                 Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
shell.eventFilter(shell._bar_cover, ew)
pump(0.05)
ck(shell._now_active and shell._now_page.isVisible(),
   "J4. 点左下角封面 → 进入播放模式")
ck(not shell._normal_view.isVisible(), "J5. 普通视图整体隐藏（侧栏/播放条都不在）")
ck(shell.btn_collapse.isVisible(), "J6. 播放模式下收起按钮出现")
ck(shell.btn_collapse.x() < shell.btn_mode.x(),
   f"J6b. 「模式切换」在收起箭头右侧（{shell.btn_collapse.x()} < {shell.btn_mode.x()}）")
ck(shell.btn_fs.isVisible()
   and shell.btn_collapse.x() < shell.btn_fs.x() < shell.btn_mode.x(),
   f"J6c. 「全屏」在收起与模式切换之间（{shell.btn_collapse.x()} < "
   f"{shell.btn_fs.x()} < {shell.btn_mode.x()}）")
ck(shell._now_page.width() == shell._root.contentsRect().width()
   and shell._now_page.height() > 300,
   f"J7. 播放页铺满内容区（{shell._now_page.width()}×{shell._now_page.height()}）")
# 2026-11-10（用户）：播放模式背景要一直推到标题栏，标题栏也用同一份背景
_th = shell._title_strip.height()
ck(shell._now_page._bg_extra_top == _th,
   f"J7b. 背景额外高度 = 标题栏高度（{shell._now_page._bg_extra_top}）")
ck("background:transparent" in shell._title_strip.styleSheet().replace(" ", ""),
   "J7c. 播放模式下标题栏透明（露出整窗背景）")
_probe_pm = QPixmap(64, 64)
_probe_pm.fill(QColor("#3366aa"))
shell._now_page._cover_pm = _probe_pm
shell._now_page._rebuild_bg()
ck(shell._now_page._bg_pixmap is not None
   and shell._now_page._bg_pixmap.height() == shell._now_page.height() + _th,
   f"J7d. 背景按整窗高重建（{shell._now_page.height()} + {_th}）")
try:
    shell.grab()
    _render_ok = True
except Exception:  # noqa: BLE001
    _render_ok = False
ck(_render_ok, "J7e. 整窗渲染通过（背景铺到标题栏）")
shell._now_page._cover_pm = None
shell._now_page._rebuild_bg()
# 歌词 / 曲目 / 进度同步
pw.info = _StubInfo("第二句", [(0, "第一句"), (1000, "第二句")])
shell._bar_title.setText("测试曲")
shell._bar_artist.setText("测试歌手")
shell._refresh_bar()
pump(0.05)
_lv = shell._now_page.lyric_view
_expected_title = shell._bar_title.text()
_ext = os.path.splitext(_expected_title)[1].lower()
if _ext in tuple(e.lower() for e in config.AUDIO_EXTENSIONS):
    _expected_title = os.path.splitext(_expected_title)[0]
ck(shell._now_page.lbl_title.text() == _expected_title
   and shell._now_page.lbl_artist.text() == shell._bar_artist.text(),
   f"J8. 播放页曲名/歌手跟随播放条（{shell._now_page.lbl_title.text()}）")
ck([t for _ms, t in _lv._lines] == ["第一句", "第二句"],
   "J9. 歌词已铺进播放页（自绘歌词视图）")
ck(_lv.current_index() == 0,
   f"J10. 当前句居中高亮（行号 {_lv.current_index()}）")
eng.position = lambda: 1500
shell._refresh_bar()
pump(0.03)
ck(_lv.current_index() == 1,
   f"J11. 进度推进 → 高亮句随之上移（行号 {_lv.current_index()}）")
eng.position = lambda: 0
shell._now_page.set_state(True, 30000, 180000, 80, False, "repeat", "列表循环")
ck(shell._now_page.lbl_time.text() == "00:30 / 03:00",
   f"J12. 时间文本（{shell._now_page.lbl_time.text()}）")
ck(abs(shell._now_page.seek._ratio - 1.0 / 6.0) < 0.01,
   f"J13. 进度线比例（{shell._now_page.seek._ratio:.3f}）")
# 三键 / 循环 / 静音转发
pw.transport.clear()
shell._now_page.btn_next.click()
shell._now_page.btn_play.click()
ck(pw.transport == ["next", "play_pause"],
   f"J14. 播放页三键转发（{pw.transport}）")
_before_mute = pw.muted
shell._now_page.btn_volume.click()
ck(pw.muted == _before_mute + 1, f"J15. 播放页静音转发（{pw.muted}）")
# 2026-11-23（用户）：全屏 / 返回按钮 + Esc 返回
shell.btn_fs.click()
pump(0.05)
ck(shell._now_fullscreen and shell._now_active and shell.btn_fs.isVisible(),
   "J15b. 点全屏 → 进入全屏且仍在播放模式")
ck(shell.btn_fs.toolTip().startswith("返回窗口"),
   f"J15c. 全屏后按钮变「返回」（{shell.btn_fs.toolTip()}）")
kev = QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier)
shell.eventFilter(shell, kev)
pump(0.05)
ck(not shell._now_fullscreen and shell._now_active,
   "J15d. 全屏中 Esc → 返回窗口，仍留在播放模式")
ck(shell._now_page.isVisible() and not shell._normal_view.isVisible(),
   "J15d2. 返回后仍是播放页、普通视图保持隐藏（不残留主界面）")
ck(shell.btn_fs.toolTip().startswith("全屏播放"),
   f"J15e. 返回后按钮复原为「全屏」（{shell.btn_fs.toolTip()}）")
# 全屏缩放 → 播放页 QSS 字号跟着放大（主壳 `_apply_now_page_qss`）
shell._now_page._view_scale = 1.5
shell._apply_now_page_qss()
_qss_now = shell._now_page.styleSheet()
ck("font-size:27px" in _qss_now and "font-size:18px" in _qss_now,
   "J15e2. 全屏缩放 → 播放页标题/小按钮字号同步放大")
shell._now_page._view_scale = 1.0
shell._apply_now_page_qss()
# 全屏中直接退出播放模式 → 窗口必须先还原，不能把下一个视图留在全屏里
shell.btn_fs.click()
pump(0.05)
shell.exit_now_playing(animate=False)
pump(0.05)
ck(not shell._now_fullscreen and not shell._now_active,
   "J15f. 全屏中退出播放模式 → 窗口还原")
shell.enter_now_playing(animate=False)
pump(0.05)
# 收起按钮 → 退出
shell.btn_collapse.click()
pump(0.05)
ck(not shell._now_active and not shell._now_page.isVisible(),
   "J16. 点收起按钮 → 回到普通视图")
ck(shell._normal_view.isVisible(), "J17. 侧栏/内容区/播放条恢复")
ck(not shell.btn_collapse.isVisible(), "J18. 收起按钮重新隐藏")
# Esc 也能退出
shell.enter_now_playing()
pump(0.03)
kev = QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier)
shell.eventFilter(shell, kev)
pump(0.03)
ck(not shell._now_active and not shell._now_page.isVisible(),
   "J19. Esc 退出播放模式")
# 2026-11-22：紧凑档已删除，改用迷你档验证「非 Full 自动退出播放模式」
shell.apply_mode_view("mini")
pump(0.03)
ck(not shell._now_active, "J20. 切迷你档自动退出播放模式")
shell.apply_mode_view("full")
shell.enter_now_playing()
pump(0.03)
ck(shell._now_active, "J21. 回完整档可再次进入")
shell.apply_mode_view("mini")
shell.apply_mode_view("full")
pump(0.03)
ck(not shell._now_active, "J22. 非完整档无法停留在播放模式")
# §8.282：进/出播放页的整页上推/下滑动画
shell.enter_now_playing()
pump(0.03)
ck(shell._nav_overlay is not None and shell._nav_overlay.isVisible()
   and shell._nav_anim is not None,
   "J23. 进入播放模式有向上推入动画")
pump(0.35)
ck(shell._nav_overlay is None, "J24. 上推动画结束后覆盖层已清理")
shell.exit_now_playing()
pump(0.03)
ck(shell._nav_overlay is not None and shell._nav_overlay.isVisible(),
   "J25. 收起播放模式有向下收起动画")
pump(0.35)
ck(shell._nav_overlay is None and shell._normal_view.isVisible(),
   "J26. 下滑动画结束回到普通视图")

print("\n[K] 播放模式版式（§8.265 歌名等宽 / §8.269 洛雪式歌词）", flush=True)
shell.enter_now_playing()
pump(0.05)
_left = shell._now_page.lbl_title.parentWidget()
ck(_left.width() == shell._now_page.lbl_cover.width(),
   f"K1. 歌名栏与封面等宽（{_left.width()} == {shell._now_page.lbl_cover.width()}）")
ck(shell._now_page.lbl_title.width() >= _left.width() - 2,
   f"K2. 歌名用满整列宽度（{shell._now_page.lbl_title.width()}）")
ck(shell._now_page.lbl_title.wordWrap(),
   "K3. 歌名过长时换行而不是提前截断")
_lv = shell._now_page.lyric_view
ck(_lv.width() > 500,
   f"K4. 歌词区占满右侧半区（{_lv.width()}px）")
ck(_lv.visible_rows() == 11,
   f"K5. 可见行数 = 11（洛雪式，修前 7）")
ck(_lv._row_h() >= 34,
   f"K6. 行高随字号放大（{_lv._row_h():.1f}px，界面字号 {config.ui_font_size()}）")
# §8.269：真逐字表 → 播放模式按字填充（不是整行硬切）
# ⚠ 逐字时间戳是**行内偏移**（酷狗 KRC / 腾讯 QRC 的原生口径），不是绝对播放位置。
_lv.set_lines([(0, "第一句"), (1000, "第二句"), (2000, "第三句")],
              [(1000, "第二句", [(0, 1000, "第二句")])])
_lv.set_index(1)
_lv.set_progress(1500, False)
ck(abs(_lv.fill_fraction() - 0.5) < 0.12,
   f"K7. 逐字填充按真时间戳走（1500ms → frac={_lv.fill_fraction():.2f}）")
_lv.set_progress(1100, False)
_f1 = _lv.fill_fraction()
_lv.set_progress(1900, False)
ck(_lv.fill_fraction() > _f1,
   f"K8. 进度推进 → 已唱比例单调增加（{_f1:.2f} → {_lv.fill_fraction():.2f}）")

print("\n[L] 播放模式右下角按钮 / 歌词延时滚动（§8.274）", flush=True)
# 曲名去扩展名 + 字号 18
shell._now_page.set_track("本地A.mp3", "本地歌手", "")
ck(shell._now_page.lbl_title.text() == "本地A",
   f"L1. 播放页曲名去掉音频扩展名（{shell._now_page.lbl_title.text()}）")
shell._now_page.set_track("Mr. Brightside", "The Killers", "")
ck(shell._now_page.lbl_title.text() == "Mr. Brightside",
   f"L1b. 非音频后缀的曲名不被误截（{shell._now_page.lbl_title.text()}）")
_qss = shell._now_page.styleSheet()
ck(re.search(r"font-size:\s*18(?:\.0+)?px", _qss) is not None,
   "L2. 播放页曲名字号 20 → 18")
# 右下角顺序与主播放条一致：循环 → 音量 → EQ → 词 → 当前列表
_b = [shell._now_page.btn_loop, shell._now_page.btn_volume,
      shell._now_page.btn_eq, shell._now_page.btn_lyric,
      shell._now_page.btn_queue]
ck(all(w.isVisible() for w in _b)
   and all(_b[i].x() < _b[i + 1].x() for i in range(len(_b) - 1)),
   f"L3. 右下角顺序：循环<音量<EQ<词<当前列表"
   f"（{[w.x() for w in _b]}）")
# EQ 开关 → 旧宿主 info 信号
_eq_hits = []
pw.info.eq_panel_requested.connect(lambda: _eq_hits.append(1))
shell._now_page.btn_eq.click()
ck(_eq_hits == [1], f"L4. 播放页 EQ 开关（{len(_eq_hits)} 次）")
# 词开关 → 桌面歌词
shell._now_page.btn_lyric.click()
pump(0.03)
shell._refresh_bar()
ck(pw.desktop_lyric and shell._now_page.btn_lyric.isChecked(),
   "L5. 播放页歌词开关联动桌面歌词")
# 当前列表开关
shell._now_page.btn_queue.click()
pump(0.03)
ck(shell._queue_open and shell._queue_drawer.isVisible()
   and shell._now_page.btn_queue.isChecked(),
   "L6. 播放页当前列表开关打开抽屉")
shell._now_page.btn_queue.click()
pump(0.03)
ck(not shell._queue_open and not shell._queue_drawer.isVisible(),
   "L7. 再点一次收起抽屉")
# 音量键悬停 → 同一枚浮层，锚点在播放页按钮上
shell.eventFilter(shell._now_page.btn_volume, QEvent(QEvent.Enter))
pump(0.03)
ck(shell._vol_popup.isVisible() and shell._vol_anchor is shell._now_page.btn_volume,
   "L8. 播放页音量键悬停弹出浮层")
shell.eventFilter(shell._now_page.btn_volume, QEvent(QEvent.Leave))
pump(0.35)
ck(not shell._vol_popup.isVisible(), "L9. 移开 260ms 后浮层收起")
# 歌词：先高亮下一行，300ms 后才滚动（独立视图，避开主壳 5Hz 同步）
_lv2 = npmod._LyricView()
_lv2.setFixedSize(600, 400)
_lv2.set_lines([(0, "第一句"), (1000, "第二句"), (2000, "第三句")])
_lv2.set_index(0)
_s0 = _lv2._scroll_target
_lv2.set_index(1)
ck(_lv2.current_index() == 1 and _lv2._scroll_target == _s0
   and _lv2._pending_scroll_target is not None,
   "L10. 换行立即高亮，滚动目标暂不更新")
pump(0.36)
ck(abs(_lv2._scroll_target - _lv2._scroll_for(1)) < 0.1,
   f"L11. 300ms 后滚动到新行（{_lv2._scroll_target:.1f}）")
ck(abs(npmod._LYRIC_SCROLL_EASE * 2 - 0.22) < 1e-9,
   f"L12. 滚动补间速度减半（{npmod._LYRIC_SCROLL_EASE} / 0.22）")
shell.exit_now_playing()
pump(0.03)

print("\n[M] 音量条 / 扁平按钮 / 黑夜曲名（§8.276）", flush=True)
from ui.ui_main_shell import _VolumeBar                                  # noqa: E402
_vb = _VolumeBar()
_vb.setFixedSize(26, 120)
_vb.set_colors("#303030", "#4FC3F7")
_vb.setValue(50)
_vb.show()
pump(0.05)
_img = _vb.grab().toImage()
_bot = _img.pixelColor(13, 100).getRgb()[:3]
_top = _img.pixelColor(13, 10).getRgb()[:3]
ck(_bot == (79, 195, 247), f"M1. 音量条下半段用强调色填充（{_bot}）")
ck(_top == (48, 48, 48), f"M2. 未选部分保持底槽色（{_top}）")
_w = sum(1 for x in range(_img.width())
         if _img.pixelColor(x, 100).getRgb()[:3] == (79, 195, 247))
ck(8 <= _w <= 12, f"M3. 音量条加粗到 10px、且没有滑块（{_w}px）")
_vb.close()
# 黑夜模式：曲名调色板必须是浅色（启动即黑夜也不该是黑字）
shell._now_page.set_theme(True, "#4FC3F7")
_lum = shell._now_page.lbl_title.palette().color(QPalette.WindowText).lightness()
ck(_lum > 128, f"M4. 黑夜曲名调色板为浅色（亮度 {_lum}）")
# §8.281：即使页面级 QSS 被一轮白天样式残留覆盖，label 自己的 color 仍应压住
shell._now_page.setStyleSheet("QLabel#npTitle { color:#222222; }")
ck("color:#e8e8e8" in shell._now_page.lbl_title.styleSheet(),
   "M4b. 曲名 label 自带颜色，优先级高于残留的页面 QSS")
# 主壳按钮：无背景色；选中/悬停只改文字强调色
_bar_qss = shell._bar.styleSheet()
_side_qss = shell._sidebar.styleSheet()
ck("QToolButton#barPlay { background:transparent" in _bar_qss,
   "M5. 播放键不再有实心底")
ck("QPushButton#navBtn:checked { background:transparent; color:" in _side_qss,
   "M6. 侧栏选中项只改文字色、不再铺底色")
# §8.277/§8.279：旧染色值薄层淡出 500ms，不挡鼠标
shell.fade_tint("#4d718c")
ck(shell._tint_fade is not None and shell._tint_fade.isVisible()
   and shell._tint_fade.testAttribute(Qt.WA_TransparentForMouseEvents)
   and shell._tint_fade_anim.duration() == 500,
   "M7. 换色淡出层已显示、鼠标可穿透、时长 500ms")
pump(0.65)
ck((not shell._tint_fade.isVisible())
   or shell._tint_fade_eff.opacity() <= 0.01,
   "M8. 淡出结束后覆盖层隐藏/归零")

print("\n[N] 全屏自适应：封面与字号随页面尺寸/DPI 放大（2026-11-23）", flush=True)
from ui_now_playing import NowPlayingPage as _NPP                     # noqa: E402
_pg = _NPP()
_pg.set_fullscreen_mode(True)
_pg.resize(1920, 1046)                      # 1080p@100% 全屏（减去标题栏）
_pg._apply_view_scale()
ck(abs(_pg.view_scale() - 1.421) < 0.02 and _pg.lbl_cover.width() > 380,
   f"N1. 1080p 全屏放大（scale={_pg.view_scale()}, cover={_pg.lbl_cover.width()}）")
ck(_pg.lyric_view._base_px() > 26,
   f"N2. 歌词字号同步放大（{_pg.lyric_view._base_px():.1f}px）")
_pg.resize(2560, 1406)                      # 1440p@100% / 4K@150%
_pg._apply_view_scale()
ck(_pg.view_scale() > 1.8 and _pg.lbl_cover.width() > 500,
   f"N3. 更高分辨率继续放大（scale={_pg.view_scale()}, cover={_pg.lbl_cover.width()}）")
_pg.set_fullscreen_mode(False)
_pg.resize(1100, 736)
_pg._apply_view_scale()
ck(abs(_pg.view_scale() - 1.0) < 0.01 and _pg.lbl_cover.width() == 300,
   f"N4. 退出全屏恢复原版式（scale={_pg.view_scale()}, cover={_pg.lbl_cover.width()}）")
_pg.deleteLater()

shell.close()
app.processEvents()
dlg.deleteLater()
dlg2.deleteLater()
app.processEvents()

print("\n" + "=" * 84)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
print("=" * 84)
if FAIL:
    for f in FAIL:
        print("  FAILED: " + f)
sys.exit(1 if FAIL else 0)
