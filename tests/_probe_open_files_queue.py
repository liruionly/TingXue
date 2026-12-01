# -*- coding: utf-8 -*-
"""2026-11-11 用户五条：中文目录对话框 / 拖放 / 系统打开 / 当前列表工具栏 / 右键清空。

守这些事（全部桩，不联网、不真起播）：
  A. Qt 中文翻译能装上，本地页多选目录框的「查找范围 / 文件类型」是中文；
  B. 命令行里的音频文件能被识别（系统「打开方式」）；
  C. 主窗拖放：只认音频扩展名，发出 `files_dropped`；
  D. 当前列表标题右侧三枚按钮（＋ / － / 垃圾桶）存在且顺序正确；
  E. ＋ 追加、－ 移除选中项、垃圾桶/右键「清空列表」→ 清空；
  F. `open_local_paths_now` 去重、入列并播放第一首。

运行：
    python tests/_probe_open_files_queue.py
"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

import config                                            # noqa: E402
_TMP = tempfile.mkdtemp(prefix="tx_probe_open_")
config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config._cfg_cache_key, config._cfg_cache = None, None

from PySide6.QtCore import QPoint, Qt                      # noqa: E402
from PySide6.QtWidgets import (                            # noqa: E402
    QApplication, QLabel, QMenu, QPushButton, QToolButton,
)

app = QApplication.instance() or QApplication([])

import main as app_main                                    # noqa: E402
from ui.ui_main_shell import MainShell                     # noqa: E402
from ui.ui_online_music import OnlineMusicDialog           # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


def _touch(name, ext=".mp3"):
    p = os.path.join(_TMP, name + ext)
    with open(p, "wb") as f:
        f.write(b"ID3")
    return p


print("=" * 78)
print("2026-11-11：中文对话框 / 拖放 / 系统打开 / 当前列表工具栏")
print("=" * 78)

# ------------------------------------------------------------------ A 翻译
print("\n[A] Qt 中文翻译 + 本地页多选目录框", flush=True)
ck(app_main._install_qt_translator(app), "A1. qtbase_zh_CN.qm 能装进 QApplication")
from PySide6.QtCore import QTranslator                     # noqa: E402
_tr = QTranslator(app)
_tr.load("qtbase_zh_CN", os.path.join(config.ASSETS_DIR, "translations"))
ck(_tr.translate("QFileDialog", "Look in:") == "查找范围：",
   f"A2. 翻译表里有「Look in:」（{_tr.translate('QFileDialog', 'Look in:')!r}）")

from ui.ui_local_download import LocalDownloadPage         # noqa: E402
_page = LocalDownloadPage()
_dlg = _page._make_dir_dialog()
_labels = [w.text() for w in _dlg.findChildren(QLabel)]
ck("查找范围：" in _labels and "文件类型：" in _labels,
   f"A3. 多选目录框标签已中文化（{_labels}）")
_btxt = [b.text() for b in _dlg.findChildren(QPushButton)]
ck(any("取消" in t for t in _btxt), f"A4. 按钮也是中文（{_btxt}）")
_dlg.deleteLater()

# ------------------------------------------------------------------ B 命令行
print("\n[B] 系统「打开方式」命令行", flush=True)
_f1, _f2, _f3 = _touch("a"), _touch("b", ".flac"), _touch("c", ".txt")
_args = ["TingXue.exe", _f1, f'"{_f2}"', _f3, "--flag"]
_picked = app_main._startup_audio_files(_args)
ck(_picked == [os.path.abspath(_f1), os.path.abspath(_f2)],
   f"B1. 只收存在的音频文件（{_picked}）")

# ------------------------------------------------------------------ C 拖放
print("\n[C] 主窗拖放", flush=True)


class _Url:
    def __init__(self, p):
        self.p = p

    def isLocalFile(self):
        return True

    def toLocalFile(self):
        return self.p


class _Mime:
    def __init__(self, paths):
        self.paths = paths

    def hasUrls(self):
        return True

    def urls(self):
        return [_Url(p) for p in self.paths]


class _Drop:
    def __init__(self, paths):
        self._m = _Mime(paths)
        self.accepted = False

    def mimeData(self):
        return self._m

    def acceptProposedAction(self):
        self.accepted = True

    def ignore(self):
        self.accepted = False


_shell = MainShell()
_got = []
_shell.files_dropped.connect(lambda ps: _got.append(list(ps)))
_ev = _Drop([_f1, _f3, _f2])
_shell.dropEvent(_ev)
ck(_ev.accepted and _got == [[_f1, _f2]],
   f"C1. 拖入音频 → files_dropped（{_got}）")
_ev2 = _Drop([_f3])
_shell.dropEvent(_ev2)
ck(not _ev2.accepted and len(_got) == 1, "C2. 非音频文件不接受")

# ------------------------------------------------------------------ D 工具栏
print("\n[D] 当前列表标题右侧按钮", flush=True)
_btns = [_shell._queue_btn_add, _shell._queue_btn_remove, _shell._queue_btn_clear]
ck(all(isinstance(b, QToolButton) for b in _btns),
   "D1. ＋ / － / 垃圾桶三枚按钮已创建")
ck([b.toolTip() for b in _btns] ==
   ["添加音乐到当前列表", "移除当前列表里选中的一项", "清空当前列表"],
   f"D2. 悬浮提示正确（{[b.toolTip() for b in _btns]}）")
ck(all(not b.icon().isNull() for b in _btns), "D3. 三枚按钮都有图标")
_shell.show()
_shell._toggle_queue(True)
app.processEvents()
_xs = [b.mapTo(_shell._queue_drawer, QPoint(0, 0)).x() for b in _btns]
_xt = _shell._queue_close.mapTo(_shell._queue_drawer, QPoint(0, 0)).x()
ck(_xs == sorted(_xs) and _xs[-1] < _xt,
   f"D4. 顺序＝标题→＋→－→垃圾桶→（弹簧）→收起（{_xs} < {_xt}）")

# ------------------------------------------------------------------ E/F 队列
print("\n[E] 当前列表操作（桩）", flush=True)


class _QStub:
    def __init__(self):
        self.items, self.cur, self.label = [], -1, "本地"
        self._current_queue_src = ""
        self.played, self.removed, self.cleared = [], [], 0
        self.added = []
        self.ended = 0

    def current_queue_items(self):
        return [dict(e) for e in self.items], self.cur, self.label

    @staticmethod
    def _queue_entry_key(e):
        return OnlineMusicDialog._queue_entry_key(e)

    def _fill_current_queue(self, entries, label="", src="", index=-1):
        self.items = [dict(e) for e in entries]
        self.label = label
        self.cur = index

    def play_current_queue_index(self, idx):
        self.cur = int(idx)
        self.played.append(int(idx))
        return True

    def _end_fav_session(self):
        self.ended += 1

    def append_current_queue_local(self, paths):
        self.added.extend(paths)
        return len(paths)

    def remove_current_queue_entry(self, entry):
        self.removed.append(entry)
        return True

    def clear_current_queue(self):
        self.cleared += 1
        self.items = []
        return True


_q = _QStub()
_n = OnlineMusicDialog.open_local_paths_now(_q, [_f1, _f2, _f1])
ck(_n == 1 and [e["__local__"] for e in _q.items] == [_f1, _f2]
   and _q.played == [0],
   f"E1. 打开文件：去重入列并播第一首（{_q.items}, played={_q.played}）")
_n2 = OnlineMusicDialog.open_local_paths_now(_q, [_f1])
ck(len(_q.items) == 2 and _q.played[-1] == 0,
   f"E2. 已在列表里的文件 → 不重复添加、直接播它（{_q.played}）")
OnlineMusicDialog.clear_current_queue(_q)
ck(_q.items == [] and _q.ended == 1, "E3. clear_current_queue 清空并结束会话")

_shell._online_win = _q
_shell._queue_list.clear()
_q.items = [{"__local__": _f1, "name": "a.mp3"}]
from PySide6.QtWidgets import QListWidgetItem                # noqa: E402
_it = QListWidgetItem("a.mp3")
_it.setData(Qt.UserRole + 1, dict(_q.items[0]))
_shell._queue_list.addItem(_it)
_shell._queue_list.setCurrentRow(0)


class _FakeFD:
    @staticmethod
    def getOpenFileNames(*_a, **_k):
        return [_f1, _f2], ""


_shell_mod = sys.modules[MainShell.__module__]
_old_fd = _shell_mod.QFileDialog
_shell_mod.QFileDialog = _FakeFD
_shell._queue_add_music()
_shell_mod.QFileDialog = _old_fd
ck(_q.added == [_f1, _f2], f"E4. ＋ → 追加所选文件（{_q.added}）")

_shell._queue_remove_current()
ck(_q.removed and _q.removed[0].get("__local__") == _f1,
   f"E5. － → 移除选中项（{_q.removed}）")

# `ui_main_shell` 内部用的是裸模块名（ui/ 在 sys.path 上），必须补丁同一个模块对象
import ui_frameless_msgbox as _msgbox_mod                  # noqa: E402
_old_yes = _msgbox_mod.FramelessMessageBox.yes_no
_msgbox_mod.FramelessMessageBox.yes_no = staticmethod(lambda *_a, **_k: True)
_shell._queue_clear()
_msgbox_mod.FramelessMessageBox.yes_no = _old_yes
ck(_q.cleared == 1, "E6. 垃圾桶 → 确认后清空")

# ------------------------------------------------------------------ F 右键
print("\n[F] 右键「清空列表」", flush=True)
_probe = {}


class _MenuProbe(QMenu):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        _probe["menu"] = self

    def exec(self, *_a, **_k):
        return next((x for x in self.actions() if x.text() == "清空列表"), None)


_old_menu = _shell_mod.QMenu
_shell_mod.QMenu = _MenuProbe
_msgbox_mod.FramelessMessageBox.yes_no = staticmethod(lambda *_a, **_k: True)
_q.cleared = 0
_shell._queue_list.clear()
_shell._queue_list.addItem(QListWidgetItem("f.mp3"))
_shell._on_queue_menu(QPoint(5, 9999))
_msgbox_mod.FramelessMessageBox.yes_no = _old_yes
_shell_mod.QMenu = _old_menu
ck(_q.cleared == 1 and any(a.text() == "添加音乐…" for a in _probe["menu"].actions()),
   "F1. 空白处右键有「添加音乐…」和「清空列表」，清空生效")

# ------------------------------------------------------------------ G 不收起
print("\n[G] 菜单操作不收起当前列表", flush=True)
from PySide6.QtCore import QEvent, QPointF                       # noqa: E402
from PySide6.QtGui import QMouseEvent                            # noqa: E402


def _press():
    return QMouseEvent(QEvent.MouseButtonPress, QPointF(1, 1), QPointF(9999, 9999),
                       Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)


ck(_shell._queue_open is True, "G1. 抽屉此时是展开的")
_shell._queue_menu_open = True
_shell.eventFilter(_shell._bar, _press())
ck(_shell._queue_open is True, "G2. 菜单打开期间（点「移除/清空列表」）不收起")
_shell._queue_menu_open = False
_shell.eventFilter(_shell._bar, _press())
ck(_shell._queue_open is False, "G3. 菜单关闭后点外面仍会正常收起")

_shell.close()
print("\n" + "=" * 78)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    for _m in FAIL:
        print("  ✗ " + _m)
print("=" * 78)
sys.exit(1 if FAIL else 0)
