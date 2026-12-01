# -*- coding: utf-8 -*-
"""本地与下载探针（2.0 M4）。

守这些事：
  ① `config.local_dirs / set_local_dirs`：缺省回落下载目录、绝对化、去重；
  ② `core/downloads`：增删改查、坏文件当空、启动归档 interrupted；
  ③ `core/download_service`：added → updated → finished、成功/失败/取消三态；
  ④ `LocalDownloadPage`：目录分组、扫描排序、双击发信号、移除目录不删文件；
  ⑤ `run_download_task`：结果经 `_result_sink` 同步返回（不起 emitter）。

运行：
    python tests/_probe_local_download.py
"""
import os
import shutil
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

import config                                            # noqa: E402
from core import downloads as dl                         # noqa: E402
from core import download_service as ds                  # noqa: E402
from core import lx_bridge                               # noqa: E402
from core import theme as _theme                         # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


_tmp = tempfile.mkdtemp(prefix="mp_ld_")
config.AV_PERSIST_DIR = _tmp
# §8.286：配置文件也指到临时目录。否则下面的 `set_local_dirs` 会写进**用户真实配置**
# （此前每次跑这个探针都会把 `local_dirs` 改成临时目录，A1 也因此假失败）。
config.AV_CONFIG_FILE_PATH = os.path.join(_tmp, "TingXue_Config.json")
config._cfg_cache_key, config._cfg_cache = None, None
dl.reset_cache()

print("=" * 78)
print("2.0 M4：本地与下载")
print("=" * 78)

# ------------------------------------------------------------------ A 配置
print("\n[A] 本地目录配置", flush=True)
_default = config.audio_download_dir()
ck(config.local_dirs() == [_default], f"A1. 缺省 = [下载目录]（{_default}）")
d1 = os.path.join(_tmp, "music_a")
d2 = os.path.join(_tmp, "music_b")
os.makedirs(d1, exist_ok=True)
os.makedirs(d2, exist_ok=True)
ck(config.set_local_dirs([d1, d1, d2, "  "]), "A2. 写入成功")
ck(config.local_dirs() == [os.path.abspath(d1), os.path.abspath(d2)],
   f"A3. 绝对化 + 去重 + 保序（{config.local_dirs()}）")
ck(config.set_local_dirs([]), "A4. 允许清空")
ck(config.local_dirs() == [_default], "A5. 清空后回落到下载目录")

# ------------------------------------------------------------------ B 数据层
print("\n[B] downloads 数据层", flush=True)
tid = dl.create({"name": "晴天", "artist": "周杰伦", "platform": "kg",
                 "song_id": "abc", "quality": "flac", "dir": d1, "tag": "test",
                 "kw": {"platform": "kg", "id": "abc"}})
ck(bool(tid), f"B1. 新建任务（id={tid}）")
ck(dl.get(tid)["status"] == "running", "B2. 初始 running / 0%")
ck(dl.update(tid, percent=40), "B3. 更新进度")
ck(dl.get(tid)["percent"] == 40, "B4. 进度已写回")
ck(len(dl.active()) == 1, "B5. active 命中 1 条")
dl.update(tid, status="done", path=os.path.join(d1, "a.mp3"), size=123)
ck(len([t for t in dl.tasks() if t.get("status") in ("done", "failed", "canceled")]) == 1
   and dl.active() == [], "B6. 已完成任务可查 / active 清空")
t2 = dl.create({"name": "七里香"})
ck(dl.mark_interrupted() == 1 and dl.get(t2)["status"] == "failed",
   "B7. 遗留 running → failed(interrupted)")
ck(dl.get(t2)["error"] == "interrupted", "B8. error=interrupted")
ck(dl.remove(t2) and dl.get(t2) is None, "B9. remove 生效")
ck(dl.clear_finished() == 1
   and [t for t in dl.tasks() if t.get("status") != "running"] == [],
   "B10. clear_finished 清空")
_path = os.path.join(_tmp, "downloads.json")
with open(_path, "w", encoding="utf-8") as f:
    f.write("{broken json")
dl.reset_cache()
ck(dl.tasks() == [], "B11. 坏文件当空、绝不抛")

# ------------------------------------------------------------------ C 服务
print("\n[C] download_service", flush=True)
from PySide6.QtWidgets import QApplication               # noqa: E402
app = QApplication.instance() or QApplication([])
ds.reset_service()
svc = ds.get_service()
_events = {"added": [], "updated": [], "finished": []}
svc.task_added.connect(lambda t: _events["added"].append(t))
svc.task_updated.connect(lambda t: _events["updated"].append(t))
svc.task_finished.connect(lambda t: _events["finished"].append(t))


def _fake_runner(kw, prog, ev):
    """成功 / 失败 / 取消 三种行为由 kw 决定。"""
    steps = 3 if not kw.get("slow") else 20
    for i in range(steps):
        if ev.is_set():
            raise lxbridge.DownloadCanceled("已取消")
        time.sleep(0.02)
        prog((i + 1) * 10, steps * 10)
    if kw.get("fail"):
        raise RuntimeError("boom")
    p = str(kw.get("out") or "")
    if p:
        with open(p, "w", encoding="utf-8") as f:
            f.write("audio")
    return {"path": p, "quality": "mp3"}


svc.set_runner(_fake_runner)


def _wait(cond, timeout=4.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    app.processEvents()
    return cond()


out_ok = os.path.join(_tmp, "ok.mp3")
t_ok = svc.enqueue({"name": "成功", "kw": {"out": out_ok}})
ck(bool(t_ok) and _wait(lambda: svc.get_task(t_ok)["status"] != "running"),
   "C1. 成功任务结束")
rec = svc.get_task(t_ok) or {}
ck(rec.get("status") == "done" and rec.get("percent") == 100,
   f"C2. done / 100%（{rec.get('status')}, {rec.get('percent')}）")
ck(rec.get("size") == 5 and os.path.isfile(out_ok), "C3. 路径与大小已记录")
# 信号是排队投递的：状态先落盘、事件可能晚一拍。等到两路信号都到再断言（原来会偶发抖动）
ck(_wait(lambda: t_ok in _events["added"] and t_ok in _events["finished"]),
   "C4. task_added / task_finished 信号到达")

t_fail = svc.enqueue({"name": "失败", "kw": {"fail": True}})
ck(_wait(lambda: svc.get_task(t_fail)["status"] != "running"), "C5. 失败任务结束")
ck((svc.get_task(t_fail) or {}).get("status") == "failed"
   and "boom" in ((svc.get_task(t_fail) or {}).get("error") or ""),
   "C6. failed + 错误信息")

t_cancel = svc.enqueue({"name": "取消", "kw": {"slow": True}})
app.processEvents()
ck(svc.cancel(t_cancel), "C7. cancel 请求被接受")
ck(_wait(lambda: (svc.get_task(t_cancel) or {}).get("status") == "canceled"),
   "C8. 任务落定为 canceled")

t_retry = svc.retry(t_fail)
ck(bool(t_retry) and t_retry != t_fail, "C9. retry 生成新任务")
_wait(lambda: (svc.get_task(t_retry) or {}).get("status") != "running")

# ------------------------------------------------------------------ D 页面
print("\n[D] LocalDownloadPage", flush=True)
for n in ("b.mp3", "a.flac", "c.wav", "skip.txt"):
    with open(os.path.join(d1, n), "w", encoding="utf-8") as f:
        f.write("x")
config.set_local_dirs([d1])
from ui.ui_local_download import LocalDownloadPage         # noqa: E402

page = LocalDownloadPage()
page._scan_current(wait=True)      # AUD-121：首次扫描已改后台，探针等结果再断言
ck(page.list_dirs.count() == 2, f"D1. 目录项 = 全部 + 1（{page.list_dirs.count()}）")
ck(page.list_dirs.item(0).text() == "全部", "D2. 首项是「全部」")
ck(page.list_files.count() == 3, f"D3. 只收音频扩展名（{page.list_files.count()}）")
_names = [page.list_files.item(i).text().split("    ")[0]
          for i in range(page.list_files.count())]
ck(_names == ["a.flac", "b.mp3", "c.wav"], f"D4. 按文件名排序（{_names}）")
_got = []
page.play_requested.connect(lambda p: _got.append(p))
page._on_file_double(page.list_files.item(0))
ck(_got and _got[0].endswith("a.flac"), "D5. 双击发出 play_requested")
page._set_segment(1)
ck(page._stack.currentIndex() == 1, "D6. 分段切到下载")
page.show_local()
ck(page._stack.currentIndex() == 0, "D7. show_local 切回本地")
page.list_dirs.setCurrentRow(1)
page._on_remove_dir()
ck(os.path.isfile(os.path.join(d1, "a.flac")) and
   config.local_dirs() == [_default],
   "D8. 移除目录只改配置、不删文件")
ck(config.local_dirs() == [_default], "D9. 移除后配置回落下载目录")
page.set_dark_mode(True)
ck(page.dark_mode is True, "D10. 深色模式可切换")

# 2026-11-10（用户）：本地页右上角「播放」；本地分段不再显示下载提示
ck(not page.btn_play_all.isHidden(), "D11. 本地分段显示右上角「播放」")
_play_all = []
page.play_all_requested.connect(lambda: _play_all.append(True))
page.btn_play_all.click()
ck(len(_play_all) == 1, "D12. 点「播放」发出整单播放请求")
page._set_segment(1)
ck(page._stack.currentIndex() == 1 and page.btn_play_all.isHidden(),
   "D13. 下载分段：顶部「播放此列表」隐藏")
page._set_segment(0)
ck("没有进行中的下载" not in page._status.text(),
   f"D14. 本地分段不再显示下载说明（{page._status.text()!r}）")

# §8.297（用户）：进入本地/下载分段的状态栏文案 + 选中项明细
config.set_local_dirs([d1])
page.reload_dirs(wait=True)
page._set_segment(0)
ck(page._status.text() == "管理本地歌曲",
   f"D15. 本地页状态栏「管理本地歌曲」（{page._status.text()!r}）")
page._set_segment(1)
ck(page._status.text() == "管理下载项",
   f"D16. 下载页状态栏「管理下载项」（{page._status.text()!r}）")
page._set_segment(0)
page.list_dirs.setCurrentRow(1)
page._scan_current(wait=True)      # 目录切换触发的扫描在后台，等它落定
ck(page._status.text() == "管理本地歌曲",
   f"D17. 点目录不再往状态栏塞明细（{page._status.text()!r}）")
# §8.298（用户）：左栏目录行内也是多列（目录名 | N 首）
from PySide6.QtWidgets import QLabel as _QLabel             # noqa: E402
_dit = page.list_dirs.item(1)
_dw = page.list_dirs.itemWidget(_dit)
_dcols0 = [getattr(c, "_full", c.text()) for c in _dw.findChildren(_QLabel)
           if c.objectName() in ("rowText", "rowDur")] if _dw else []
ck(_dit.text() == d1 and _dcols0[:1] == ["music_a"]
   and _dcols0[1:] == ["3 首"],
   f"D17b. 左栏目录行内两列：名称/N 首（{_dcols0}）")
# §8.298（用户）：明细改到列表行内多列（名称 | 时长 | 大小），不再塞状态栏；
# 路径列已按用户要求删掉 —— 完整路径只留在悬浮提示里。
_w0 = page.list_files.itemWidget(page.list_files.item(0))
_cols = [getattr(c, "_full", c.text()) for c in _w0.findChildren(_QLabel)
         if c.objectName() in ("rowText", "rowDur")]
ck(len(_cols) == 3 and _cols[0] == "a.flac" and _cols[1] == "--:--"
   and _cols[2].endswith("MB")
   and page.list_files.item(0).toolTip().endswith("a.flac"),
   f"D18. 文件行内三列：名称/时长/大小（路径只在悬浮提示里，{_cols}）")

_run_id = dl.create({"name": "你的样子", "dir": d1})
dl.update(_run_id, percent=42, size=22229811, speed=0.8 * 1024 * 1024)
_done_id = dl.create({"name": "七里香", "dir": d1})
dl.update(_done_id, status="done", path=os.path.join(d1, "x.mp3"), size=1048576,
          created=time.time() - 32, updated=time.time())
page._set_segment(1)
_rrows = [page.list_running.item(i).text() for i in range(page.list_running.count())]
ck(any("下载到" in r and "21.2MB" in r and "下载速度：0.8 MB/s" in r for r in _rrows),
   f"D19. 正在下载行 = 路径/大小/速度（{_rrows}）")
_drows = [page.list_done.item(i).text() for i in range(page.list_done.count())]
_drow = next((r for r in _drows if "七里香" in r), "")
ck("下载用时：" in _drow and "下载速度" not in _drow,
   f"D20. 已下载行改显示「下载用时」（{_drow!r}）")


def _row_cols(lst, item):
    if item is None:
        return []
    w = lst.itemWidget(item)
    if w is None:
        return []
    return [getattr(c, "_full", c.text()) for c in w.findChildren(_QLabel)
            if c.objectName() in ("rowText", "rowDur")]


_rcols = _row_cols(page.list_running, page.list_running.item(0))
ck(len(_rcols) == 5 and _rcols[1] == d1
   and _rcols[2].endswith("MB") and "%" in _rcols[3]
   and "MB/s" in _rcols[4],
   f"D21. 下载中行内五列：名称/目录/大小/进度/速度（{_rcols}）")
_ok_item = next((page.list_done.item(i) for i in range(page.list_done.count())
                 if "七里香" in page.list_done.item(i).text()), None)
_dcols = _row_cols(page.list_done, _ok_item)
ck(len(_dcols) == 4 and _dcols[0] == "七里香" and _dcols[1] == d1
   and _dcols[2].endswith("MB") and "下载用时" in _dcols[3],
   f"D22. 已下载行内四列：名称/目录/大小/用时（{_dcols}）")

# ------------------------------------------------------------------ F 删除文件
print("\n[F] 右键「删除文件」（§8.286）", flush=True)
import ui.ui_local_download as lmod                        # noqa: E402


class _FakeBox:
    """模态框替换器（探针里弹模态会永久卡住）：记录调用、按预设作答。"""
    answer = True
    calls = []

    @staticmethod
    def yes_no(_p, title, text):
        _FakeBox.calls.append(("yes_no", title, text))
        return _FakeBox.answer

    @staticmethod
    def information(_p, title, text):
        _FakeBox.calls.append(("info", title, text))


_orig_box = lmod.FramelessMessageBox
lmod.FramelessMessageBox = _FakeBox
try:
    config.set_local_dirs([d1])
    page.reload_dirs(wait=True)
    f1 = os.path.join(d1, "del_one.mp3")
    f2 = os.path.join(d1, "del_two.flac")
    f3 = os.path.join(d1, "del_three.wav")
    for _p in (f1, f2, f3):
        with open(_p, "w", encoding="utf-8") as f:
            f.write("x")
    _lrc1 = os.path.splitext(f1)[0] + ".lrc"
    with open(_lrc1, "w", encoding="utf-8") as f:
        f.write("[00:00.00]词")
    page._scan_current(wait=True)
    ck(page.list_files.count() == 6, f"F1. 前置：目录里 6 首（{page.list_files.count()}）")

    _released = []

    def _hook(p):
        _released.append(p)
        return False          # 两个 QMediaPlayer 占用的释放交给组合根，这里只记录调用

    page.release_file_handles = _hook

    # 取消
    _FakeBox.answer = False
    _FakeBox.calls = []
    page._delete_files([f1])
    ck(os.path.isfile(f1) and os.path.isfile(_lrc1),
       "F2. 确认框选「否」→ 音频与同名歌词都保留")
    ck(bool(_FakeBox.calls) and _FakeBox.calls[0][0] == "yes_no"
       and _FakeBox.calls[0][1] == "删除文件",
       "F3. 确认框走主题化 FramelessMessageBox（标题「删除文件」）")

    # 确认单首
    _FakeBox.answer = True
    _FakeBox.calls = []
    page._delete_files([f1])
    ck(not os.path.isfile(f1), "F4. 确认后音频文件被删除")
    ck(not os.path.isfile(_lrc1), "F5. 同名 .lrc 一并删除")
    page._scan_current(wait=True)      # 删除后的重扫已改后台
    ck(page.list_files.count() == 5, f"F6. 列表已刷新（{page.list_files.count()}）")
    ck("已删除 1 首" in page._status.text(), f"F7. 状态行提示（{page._status.text()}）")
    ck(_released == [f1], "F8. 删前调用了组合根注入的释放句柄钩子")
    ck(not [c for c in _FakeBox.calls if c[0] == "info"], "F9. 没有失败提示")

    # 多选
    _FakeBox.answer = True
    _FakeBox.calls = []
    page._delete_files([f2, f3])
    ck(not os.path.isfile(f2) and not os.path.isfile(f3), "F10. 多选一次删掉 2 首")
    _text = _FakeBox.calls[0][2] if _FakeBox.calls else ""
    ck("2 个文件" in _text, "F11. 多选确认文案标出数量")
    page._scan_current(wait=True)      # 删除后的重扫已改后台
    ck(page.list_files.count() == 3, f"F12. 刷新后只剩原有 3 首（{page.list_files.count()}）")
finally:
    lmod.FramelessMessageBox = _orig_box
    page.release_file_handles = None

# ------------------------------------------------------------------ E 结果分发
print("\n[E] run_download_task 结果分发", flush=True)
from ui import ui_online_music as uom                     # noqa: E402

_orig_worker = uom._SimpleWorker


class _StubWorker:
    def __init__(self, token, kind, **kw):
        self._kw = kw

    def run(self):
        self._kw["_result_sink"]({"path": "X", "probe": True})


uom._SimpleWorker = _StubWorker
try:
    got = uom.run_download_task({"platform": "kg"}, None, None)
    ck(got == {"path": "X", "probe": True}, "E1. 结果经 _result_sink 同步返回")
    ck(uom._SimpleWorker is _StubWorker, "E2. 未走 _EMITTER（由结果箱直接带回）")
finally:
    uom._SimpleWorker = _orig_worker

# ------------------------------------------------------------------ G 列表底色
print("\n[G] 列表底色与页面同色（§8.288 / §8.303）", flush=True)
_prev_wp = _theme.wallpaper_on()
_theme.set_runtime_wallpaper(True)
page.set_dark_mode(True)
_qss = page.styleSheet()
ck("QListWidget#ldDirs { background:transparent;" in _qss,
   "G1. 铺图时目录列表透明（与主底色一致）")
ck("QListWidget#ldFiles, QListWidget#ldTasks { background:transparent;" in _qss,
   "G2. 铺图时文件/下载列表也透明")
# §8.304（用户）：页面底色 = 侧栏那档「面板色 + alpha」，顶栏/左右栏各铺一层（根不铺）
_lpanel = _theme.surface_css(True, "panel", 0.40)
ck(f"QWidget#ldHead {{ background:{_lpanel};" in _qss
   and f"QWidget#ldPane {{ background:{_lpanel}; }}" in _qss
   and "QWidget#ldRoot" not in _qss,
   f"G2b. 铺图时页面/顶栏/左右栏同用面板色（{_lpanel}），页面根不重复铺")
_theme.set_runtime_wallpaper(False)
page.set_dark_mode(True)
_qss = page.styleSheet()
_ldd = _qss.split("QListWidget#ldDirs {")[1].split("}")[0]
_ldpane = _qss.split("QWidget#ldPane {")[1].split("}")[0]
# §8.303（用户）：关背景图时页面底色 = 面板实色（列表透明 → 同一色）
_ldcolor = _theme.theme_colors(True)["panel"].name()
ck("background:transparent" in _ldd and f"background:{_ldcolor};" in _ldpane,
   f"G3. 关闭背景图 → 页面与列表同一实色（{_ldpane.strip()[:40]} / {_ldcolor}）")
_theme.set_runtime_wallpaper(_prev_wp)
page.set_dark_mode(False)

# ------------------------------------------------------------------ H 分列 / 递归 / 多选
print("\n[H] 分列显示 / 递归扫描 / 添加目录多选（2026-11-10）", flush=True)
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView, QListView, QTreeView,
)
_sub = os.path.join(d1, "sub")
os.makedirs(_sub, exist_ok=True)
for _n in ("d.mp3", "e.flac"):
    with open(os.path.join(_sub, _n), "w", encoding="utf-8") as f:
        f.write("x")
page._scan_current(wait=True)
ck(page.list_files.count() == 5,
   f"H1. 递归扫描子文件夹（{page.list_files.count()} 首）")
_names = [page.list_files.item(i).text() for i in range(page.list_files.count())]
ck("d.mp3" in _names and "e.flac" in _names,
   f"H2. 子文件夹里的文件出现在列表（{_names}）")
_it = page.list_files.item(0)
ck(_it.text() == os.path.basename(_it.data(lmod.Qt.UserRole)) and d1 not in _it.text(),
   f"H3. 文件行只显示文件名、不显示目录（{_it.text()!r}）")
_row = page.list_files.itemWidget(_it)
ck(_row is not None and _row.findChild(lmod._ElideLabel) is not None,
   "H4. 文件行是「文件名 + 时长/大小」的分列控件")
_dlg = page._make_dir_dialog()
_views = _dlg.findChildren(QListView) + _dlg.findChildren(QTreeView)
ck(bool(_views) and all(
    v.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
    for v in _views),
   f"H5. 添加目录对话框支持多选（{len(_views)} 个视图）")
_dlg.deleteLater()

# ------------------------------------------------------------------ I 音频转换弹窗
print("\n[I] 音频转换弹窗 / 列表插入位置（2026-11-11）", flush=True)
_d = lmod._ConvertDialog(page, 2)
ck(_d.cb_fmt.count() == len(lmod.CONV_FORMATS),
   f"I1. 输出格式可选 {_d.cb_fmt.count()} 种（MP3/M4A/FLAC/WAV/OGG）")
ck(_d.chk_delete.isChecked() and _d.chk_add.isChecked(),
   "I2. 默认勾选「删除原文件」「加入当前列表」")
_fi = next(i for i, (_l, _e) in enumerate(lmod.CONV_FORMATS) if _e == ".flac")
_d.cb_fmt.setCurrentIndex(_fi)
ck(not _d.cb_br.isEnabled(), "I3. 选无损格式 → 码率不可用（置灰）")
_d.cb_fmt.setCurrentIndex(0)
_d.chk_delete.setChecked(False)
_d.chk_add.setChecked(True)
_d._on_ok()
_r = _d._result or {}
ck(_r.get("ext") == ".mp3" and _r.get("bitrate") is None
   and _r.get("delete_original") is False and _r.get("add_to_list") is True,
   f"I4. 弹窗结果带格式/参数/两个勾选（{_r}）")
_d.deleteLater()

_src = os.path.join(_tmp, "conv_src.flac")
with open(_src, "w", encoding="utf-8") as f:
    f.write("x")
_dst = lmod._convert_target_path(_src, ".m4a")
ck(_dst.endswith("conv_src.m4a") and not os.path.exists(_dst),
   f"I5. 目标扩展名跟随所选格式（{os.path.basename(_dst)}）")
with open(_dst, "w", encoding="utf-8") as f:
    f.write("x")
_dst2 = lmod._convert_target_path(_src, ".m4a")
ck(_dst2.endswith("conv_src(1).m4a"),
   f"I6. 同名目标不覆盖，自动加 (1)（{os.path.basename(_dst2)}）")

import main as MP                                           # noqa: E402
from core.playlist import MediaItem                         # noqa: E402


class _Chg:
    def emit(self):
        pass


class _FakePL:
    def __init__(self):
        self.audio_playlist = [MediaItem(file_path=_src),
                               MediaItem(file_path=os.path.join(_tmp, "other.mp3"))]
        self.current_audio_index = 0
        self.changed = _Chg()


class _FakeOW:
    def __init__(self):
        self._entries = [{"__local__": _src, "name": "conv_src.flac"},
                         {"__local__": os.path.join(_tmp, "other.mp3"), "name": "other.mp3"}]
        self.saved = None

    def current_queue_items(self):
        return list(self._entries), 0, "当前列表"

    def reorder_current_queue(self, entries):
        self.saved = list(entries)


_app = MP.MusicPlayerApp.__new__(MP.MusicPlayerApp)
_pl, _ow = _FakePL(), _FakeOW()
_app.playlist, _app.online_win = _pl, _ow
MP.MusicPlayerApp._on_local_files_converted(_app, [(_src, _dst, False, True)])
ck(len(_pl.audio_playlist) == 3
   and _pl.audio_playlist[1].file_path == _dst
   and _pl.current_audio_index == 0,
   "I7. 不删原文件 + 加入列表 → 播放列表插到原文件下一位")
ck(_ow.saved is not None and len(_ow.saved) == 3
   and _ow.saved[1].get("__local__") == _dst,
   "I8. 当前列表同样插到原文件下一位")

_pl2, _ow2 = _FakePL(), _FakeOW()
_app.playlist, _app.online_win = _pl2, _ow2
MP.MusicPlayerApp._on_local_files_converted(_app, [(_src, _dst, True, True)])
ck(len(_pl2.audio_playlist) == 2
   and _pl2.audio_playlist[0].file_path == _dst,
   "I9. 删除原文件 → 播放列表原位置替换")
ck(_ow2.saved is not None and len(_ow2.saved) == 2
   and _ow2.saved[0].get("__local__") == _dst,
   "I10. 当前列表同样原位替换")

# ------------------------------------------------------------------ J 懒加载
print("\n[J] 大列表行控件懒加载（2026-11-11）", flush=True)
_big = os.path.join(_tmp, "big")
os.makedirs(_big, exist_ok=True)
for _i in range(80):
    with open(os.path.join(_big, f"big_{_i:03d}.mp3"), "w", encoding="utf-8") as _f:
        _f.write("x")
config.set_local_dirs([_big])
page.resize(900, 600)
page.show()
page.reload_dirs(wait=True)
page._set_segment(0)
page.list_dirs.setCurrentRow(1)
page._scan_current(wait=True)      # 目录切换触发的扫描在后台，等它落定
for _ in range(30):
    app.processEvents()
    time.sleep(0.01)
_lw = page.list_files


def _attached():
    return sum(1 for i in range(_lw.count()) if _lw.itemWidget(_lw.item(i)) is not None)


ck(_lw.count() == 80, f"J1. 80 个文件都在模型里（{_lw.count()}）")
ck(20 <= _attached() < 60,
   f"J2. 初始只挂视口附近的行控件（{_attached()} / 80）")
_lw.verticalScrollBar().setValue(_lw.verticalScrollBar().maximum())
for _ in range(40):
    app.processEvents()
    time.sleep(0.01)
ck(_lw.itemWidget(_lw.item(79)) is not None,
   f"J3. 滚到底后最后一行才挂控件（attached={_attached()}）")

# ------------------------------------------------------------------ K 排序 / 拖拽顺序
print("\n[K] 排序方式 / 拖拽顺序持久化（2026-11-23）", flush=True)
from ui_play_list_btn import PlayListButton as _PLB        # noqa: E402
ck(isinstance(page.btn_play_all, _PLB)
   and page.btn_play_all.accessibleName() == "播放此列表",
   "K1. 「播放此列表」用自绘按钮（可两段字号）")
_base = page.btn_play_all._base_px()
_fl = page.btn_play_all._label_font().pixelSize()
from PySide6.QtGui import QFont as _QFont                       # noqa: E402
ck(_fl == _base - 2 and page.btn_play_all._label_font().weight() == _QFont.Weight.Normal,
   f"K2. 正文 {_fl}px（比按钮 {_base}px 小两号）且不加粗")
ck(page.btn_play_all._icon is not None and not page.btn_play_all._icon.isNull(),
   "K2b. 开头用 play 黑白图标（不再画小三角）")
ck(page.btn_play_all._accent.isValid(),
   f"K3. 悬停强调色已设置（{page.btn_play_all._accent.name()}）")

page._set_view_sort("name", False)
page._scan_current(wait=True)
ck(os.path.basename(page.current_paths()[0]) == "big_000.mp3",
   f"K4. 名称正序（{os.path.basename(page.current_paths()[0])}）")
page._set_view_sort("name", True)
page._scan_current(wait=True)
ck(os.path.basename(page.current_paths()[0]) == "big_079.mp3",
   f"K5. 再点同一项 → 名称倒序（{os.path.basename(page.current_paths()[0])}）")

for _i in range(80):
    _mt = 1000 + _i
    os.utime(os.path.join(_big, f"big_{_i:03d}.mp3"), (_mt, _mt))
page._set_view_sort("mtime", False)
page._scan_current(wait=True)
ck(os.path.basename(page.current_paths()[0]) == "big_000.mp3",
   f"K6. 修改日期正序（{os.path.basename(page.current_paths()[0])}）")
page._set_view_sort("mtime", True)
page._scan_current(wait=True)
ck(os.path.basename(page.current_paths()[0]) == "big_079.mp3",
   f"K7. 修改日期倒序（{os.path.basename(page.current_paths()[0])}）")

page._set_view_sort("name", False)
page._scan_current(wait=True)
_before = page.current_paths()
page._on_files_reordered([0], 5)
_expect = _before[1:6] + [_before[0]] + _before[6:]
ck(page.current_paths() == _expect,
   "K8. 拖拽：第 1 首挪到第 6 位（按移除后的下标）")
ck(page._view_sort()[0] == "", "K9. 拖完 → 本视图切到手动顺序")
ck(os.path.isfile(lmod._view_state_path()),
   f"K10. 顺序已落盘（{os.path.basename(lmod._view_state_path())}）")
page._scan_current(wait=True)
ck(page.current_paths() == _expect,
   "K11. 重新扫描仍按手动顺序（持久化生效）")
ck(page.current_paths()[5] == _before[0],
   "K12. 「播放此列表」读到的 current_paths 与列表顺序一致")

# ------------------------------------------------------------------ 收尾
try:
    svc.shutdown(1.0)
    ds.reset_service()
except Exception:  # noqa: BLE001
    pass
page._prober._timer.stop()
try:
    from PySide6.QtCore import QUrl
    page._prober._player.setSource(QUrl())
except Exception:  # noqa: BLE001
    pass
shutil.rmtree(_tmp, ignore_errors=True)

print("\n" + "=" * 78)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    for m in FAIL:
        print("  FAIL:", m)
print("=" * 78)
sys.exit(1 if FAIL else 0)
