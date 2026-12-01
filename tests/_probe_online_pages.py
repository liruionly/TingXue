# -*- coding: utf-8 -*-
"""在线音乐页面构建拆分探针（2.0 M1）。

守这些事：
  ① `ui/online/pages.py` 可独立导入，八个 `build_*` 都在；
  ② `ui_online_music` 加载后 `pages._INJECTED` 为 True（共享名字已注入）；
  ③ 建一个对话框：八个构建函数**真的被调用**（不是留了死代码）；
  ④ 每个 `_build_*_page` 都是薄委托（源码里只有一行 `return _pages.build_*`）；
  ⑤ 页面控件仍然挂在对话框上（`dlg.edit_kw` / `dlg.pl_grid` / `dlg.artist_grid` /
     `dlg.chart_board_list` / `dlg.mylist_nav`），探针与旧代码的引用路径不变。

运行：
    & "$env:LOCALAPPDATA\\Programs\\Python\\Python313\\python.exe" tests\\_probe_online_pages.py
"""
import inspect
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal                          # noqa: E402
from PySide6.QtWidgets import QApplication                          # noqa: E402

import ui.ui_online_music as om                                     # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


PAGES = ["build_search_page", "build_fav_page", "build_history_page",
         "build_mylist_page", "build_plsave_page", "build_artist_page",
         "build_playlist_page", "build_chart_page"]

print("=" * 84)
print("2.0 M1：在线音乐页面构建拆分")
print("=" * 84)

print("\n[A] pages 模块", flush=True)
ck(all(callable(getattr(om._pages, n, None)) for n in PAGES),
   f"A1. 八个构建函数都在（{len(PAGES)} 个）")
ck(getattr(om._pages, "_INJECTED", False) is True,
   "A2. `inject_from()` 已执行（共享名字已注入）")
ck(om._pages.__doc__ and "M1" in om._pages.__doc__,
   "A3. 模块有说明（标明是 M1 抽离）")

print("\n[B] 薄委托", flush=True)
for n in PAGES:
    src = inspect.getsource(getattr(om.OnlineMusicDialog, "_" + n))
    ck("return _pages." in src and src.count("\n") <= 4,
       f"B. `_{n}` 只有一行委托")

print("\n[C] 构建时真的走到 pages", flush=True)
_calls = []
for n in PAGES:
    _orig = getattr(om._pages, n)

    def _wrap(dlg, _n=n, _o=_orig):
        _calls.append(_n)
        return _o(dlg)

    setattr(om._pages, n, _wrap)


class _StubWorker:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


om._SimpleWorker = _StubWorker
om.lxbridge.list_sources_full = lambda *a, **k: {"sources": [], "loading": False}
om.lxbridge.artist_search = lambda *a, **k: {"list": []}
om.lxbridge.search = lambda *a, **k: []
om._artist_cover.fetch = lambda *a, **k: b""


class _Z:
    zone_id = "A"
    display_name = "分区A"
    audio_loop_mode = "list"
    audio_volume = 80
    audio_mute = False


class _MW(QObject):
    theme_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.zone_a = _Z()
        self.zone_b = None
        self.active_zone = self.zone_a
        self.adapter = None
        self.players = {}
        self.dark_mode = True


app = QApplication.instance() or QApplication([])
dlg = om.OnlineMusicDialog(main_window=_MW(), parent=None)
ck(sorted(set(_calls)) == sorted(PAGES),
   f"C1. 对话框构建时八个函数都被调用（实际 {len(set(_calls))}/8）")
ck(len(_calls) == len(PAGES), f"C2. 每个只调用一次（{_calls}）")

print("\n[D] 控件引用不变", flush=True)
for attr in ("edit_kw", "list", "pager_row", "fav_list", "history_list",
             "mylist_nav", "plsave_list", "artist_grid", "pl_grid",
             "chart_board_list", "pl_stack", "_mylist_stack", "stack"):
    ck(hasattr(dlg, attr), f"D. `dlg.{attr}` 仍在")

print("\n[E] 主页榜单卡直达某张榜（2026-11-10）", flush=True)
dlg.combo_chart_platform.setCurrentIndex(0)          # 酷狗
dlg.open_chart_board("kg", "8888")
ck(dlg._chart_source == "kg" and dlg._chart_pending_board == "8888",
   f"E1. 记住要打开的榜（{dlg._chart_source} / {dlg._chart_pending_board!r}）")
dlg._on_boards_done(dlg._boards_token,
                    [{"id": "8888", "name": "TOP500"},
                     {"id": "23784", "name": "网络红歌榜"}])
ck(dlg._chart_board == "8888" and dlg._chart_pending_board == "",
   f"E2. 清单到达后选中目标榜（{dlg._chart_board!r} / "
   f"{dlg._chart_pending_board!r}）")
ck(dlg.chart_board_list.currentRow() == 0,
   f"E3. 左栏高亮同步（{dlg.chart_board_list.currentRow()}）")
dlg._on_chart_done(dlg._chart_token,
                   [{"platform": "kg", "id": "h1", "name": "榜首歌"}])
ck(dlg.chart_list.count() == 1 and "TOP500" in dlg.lbl_status.text(),
   f"E4. 该榜歌曲已加载（{dlg.chart_list.count()} / {dlg.lbl_status.text()!r}）")
ck(dlg.chart_board_list.itemWidget(dlg.chart_board_list.item(0)) is not None,
   "E5. 榜单项装的是网格卡片（封面格 + 榜名 + 平台）")
ck(dlg.chart_stack.currentIndex() == 1,
   "E6. 主页点榜直达 → 打开该榜的歌曲页")
ck(dlg.btn_chart_back.x() > dlg.btn_chart_play.x(),
   f"E6b. 「返回」在「播放此列表」右侧（{dlg.btn_chart_back.x()} > "
   f"{dlg.btn_chart_play.x()}）")
dlg._on_chart_back()
ck(dlg.chart_stack.currentIndex() == 0 and dlg.chart_list.count() == 1,
   "E7. 「返回」回榜单网格，已取的歌保留（再点秒开）")
dlg._on_board_clicked(dlg.chart_board_list.item(1))
ck(dlg.chart_stack.currentIndex() == 1
   and dlg.lbl_chart_detail.text() == "网络红歌榜",
   f"E8. 双击/程序调用 → 进入它的详情（{dlg.lbl_chart_detail.text()!r}）")
dlg._on_chart_back()
dlg._mem_put(("chart", dlg._chart_source, "8888"),
             [{"platform": "kg", "id": "h1", "name": "榜首歌"}])
dlg._on_chart_card_clicked(dlg.chart_board_list.item(0))
ck(dlg.chart_stack.currentIndex() == 0
   and "共 1 首" in dlg.lbl_status.text(),
   f"E9. 单击只选中并显示榜单信息、不切页（{dlg.lbl_status.text()!r}）")

print("\n" + "=" * 84)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
for m in FAIL:
    print("  FAIL  " + m)
print("=" * 84)
try:
    dlg._allow_close = True
    dlg.close()
except Exception:  # noqa: BLE001
    pass
sys.exit(1 if FAIL else 0)
