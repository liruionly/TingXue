# -*- coding: utf-8 -*-
r"""「封面搜索」选项卡回归（§2026-09-23 用户）。

用户："在歌词搜索那里，把歌词搜索变成一个选项卡，增加一个音乐封面搜索替换的选项卡
就叫「封面搜索」，可搜索封面预览供替换，用缩略图显示，每行 2~3 个。"

守四件事：
  [A] **结构**：本窗是两个选项卡（歌词搜索 / 封面搜索），且**老的公共面没被搬走**
      —— `dlg.edit / dlg.list / dlg.lbl_status / dlg.btn_apply` 仍在对话框本身上
      （`_probe_lyric_search.py` 那些断言直接摸这些属性，搬进子控件就会全崩）；
  [B] **每行 2~3 个**：窄了 2 列、宽了 3 列（按视口宽度算，不是写死）；
  [C] **懒启动 + 共用按钮**：没切到封面页就不联网搜；切过去按钮变「用这张替换」；
  [D] **真链路**（联网）：搜到候选 → 缩略图一张张加载出来 → 挑一张 → **真的写进
      音频文件标签**（用 `pic_embed.read_cover` 读回来核对）+ 信息区刷新。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_cover_search.py
"""
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core import cover_art as ca      # noqa: E402
from core import lx_bridge as lb      # noqa: E402
from core import pic_embed as pe      # noqa: E402
from ui import ui_cover_search as cs  # noqa: E402
from ui import ui_lyric_search as ls  # noqa: E402

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  ----  " + msg, flush=True)


app = QApplication([])
TMP = tempfile.mkdtemp(prefix="mp_coversearch_")
import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")


def pump(sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


# ---------------------------------------------------------------- [A] 结构
print("=" * 88)
print("[A] 选项卡结构 + 老的公共面没被搬走", flush=True)

# 造一个**有嵌入封面**的临时音频（[D] 要用它当"当前曲目"）
audio = os.path.join(TMP, "封面测试 - 歌手.mp3")
src_mp3 = os.path.join(ROOT, "download", "music", "笑纳 - 花僮.mp3")
if os.path.isfile(src_mp3):
    shutil.copyfile(src_mp3, audio)
else:
    with open(audio, "wb") as f:
        f.write(b"\0" * 8192)

red = QImage(320, 320, QImage.Format_RGB32)
red.fill(QColor(230, 30, 30))
red_path = os.path.join(TMP, "orig_cover.png")
red.save(red_path)
with open(red_path, "rb") as f:
    RED_BYTES = f.read()
ck(pe.embed_cover_bytes(audio, RED_BYTES), "A0. 先给临时音频嵌一张红封面（做基线）")

def _write_cover(data, item=None):
    """探针自己的"替换"实现：把图真的嵌进那个临时音频（等于组合根干的活）。"""
    try:
        ok = pe.embed_cover_bytes(audio, bytes(data))
    except Exception as e:  # noqa: BLE001
        return False, f"写入出错：{e!r}"
    return (bool(ok), "" if ok else "写入失败")


dlg = ls.LyricSearchDialog(parent=None, dark_mode=True, keyword="笑纳 花僮",
                           song_name="笑纳", on_apply=None,
                           on_apply_cover=_write_cover)
dlg.resize(566, 566)
dlg.show()
pump(0.5)

ck(dlg.tabs.count() == 2, f"A1. 本窗是两个选项卡（{dlg.tabs.count()} 个）")
_txts = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
ck(_txts[0] == "歌词搜索" and _txts[1] == "封面搜索",
   f"A2. 页签分别是「歌词搜索」「封面搜索」（{_txts}）")
ck(dlg.tabs.currentIndex() == 0, "A3. 默认停在「歌词搜索」页（老习惯不变）")

# 老的公共面：这些属性必须还在**对话框本身**上（探针都直接摸它们）
for attr in ("edit", "list", "lbl_status", "btn_search", "btn_apply", "btn_cancel"):
    ck(hasattr(dlg, attr), f"A4-{attr}. `dlg.{attr}` 仍在对话框上（老探针不会崩）")
ck(dlg.list.parent() is dlg.lyric_page,
   "A5. 歌词列表确实住进了「歌词搜索」页里（而不是浮在选项卡外面）")
ck(hasattr(dlg, "_fill_list") and hasattr(dlg, "_on_finished"),
   "A6. 歌词页的方法也仍在对话框上（`_fill_list` / `_on_finished`）")

# 封面页是独立控件。**必须从活对象取类**（§8.72.4 双路导入坑）：
# 本探针 `from ui import ui_cover_search` 拿到的是**包限定**那一份，而
# `ui_lyric_search` 里是**裸导入**（应用走的就是它）—— 两者是**不同的类对象**，
# 直接 `isinstance(..., cs.CoverSearchTab)` 会假失败（第一版就踩了）。
_CoverTab = type(dlg.cover_page)
ck(_CoverTab.__name__ == "CoverSearchTab",
   f"A7. `dlg.cover_page` 是封面页控件（{_CoverTab.__module__}.{_CoverTab.__name__}）")
ck(dlg.tabs.widget(1) is dlg.cover_page, "A8. 第二个页签挂的就是它")
# 同一条理由：用**活的**那个模块取模块级函数（`_square_qimage` 等）
_live_cs = sys.modules.get(_CoverTab.__module__) or cs

# 懒启动必须在**任何切页之前**验（下面 [B] 为了量列数会切到封面页，一撕就变了）
ck(dlg.cover_page._started is False,
   "A9. 刚开窗**没有**搜封面（只在真切到那一页才搜）—— 只想要歌词的人不付这份网络开销")
ck(dlg.btn_apply.text() == "用这一版替换",
   f"A10. 歌词页时共用按钮文案是「用这一版替换」（{dlg.btn_apply.text()!r}）")

# ---------------------------------------------------------------- [B] 每行 2~3 个
print("\n[B] 缩略图网格：每行 2~3 个（按视口宽度算列数）", flush=True)
# **必须先切到封面页再量**：Qt 的 QStackedWidget 只给当前页做布局，非当前页在别人
# 调 resize 时不会被重排 —— 停在歌词页拉窗口的话，封面页宽度纹丝不动、量出来恒为 3 列
# （第一版就这么误判的；窗口真改大小时它其实会正确重算）。
dlg.tabs.setCurrentIndex(1)
pump(0.3)
grid = dlg.cover_page.grid
rows = []
for _w in (dlg.minimumWidth(), 560, 700, 980):
    dlg.resize(_w, 560)
    pump(0.4)
    rows.append((_w, grid.viewport().width(), grid.cols()))
    print(f"      窗宽 {_w:4d} → 视口 {grid.viewport().width():4d}px → "
          f"{grid.cols()} 列", flush=True)
_narrow = rows[0][2]
_wide = rows[-1][2]
ck(_narrow == 2, f"B1. **最窄**（窗宽 {rows[0][0]}，视口 {rows[0][1]}px）→ **2 列**"
                 f"（实测 {_narrow}）")
ck(_wide == 3, f"B2. **放宽**（窗宽 {rows[-1][0]}）→ **3 列**（实测 {_wide}）")
ck(all(2 <= r[2] <= 3 for r in rows),
   f"B3. 各种宽度都落在 2~3 列之间（实测 {[r[2] for r in rows]}）—— "
   "不会出现 1 列（大得只剩一张）或 4 列以上（小得看不清）")
# 注意：这一段结束时**停在封面页**，下面的 [C] 就从这个状态接着验

# 方形裁切：宽扁图 → 裁成方形
wide_img = QImage(400, 200, QImage.Format_RGB32)
wide_img.fill(QColor(20, 200, 20))
_tmp = os.path.join(TMP, "wide.png")
wide_img.save(_tmp)
with open(_tmp, "rb") as f:
    sq = _live_cs._square_qimage(f.read())
ck(sq is not None and sq.width() == sq.height() == 200,
   f"B4. 宽扁图被**居中裁成方形**（400x200 → {sq.width()}x{sq.height() if sq else 0}）")
ck(_live_cs._square_qimage(b"not an image") is None, "B5. 坏字节返回 None（不抛）")

# ---------------------------------------------------------------- [C] 切页 + 共用按钮
print("\n[C] 切页：懒启动已发生 + 共用按钮随页切换", flush=True)
ck(dlg.cover_page._started is True,
   "C1. 切到封面页后（见 [B]）搜索已发起")
ck(dlg.btn_apply.text() == "用这张替换",
   f"C2. 封面页时按钮文案变「用这张替换」（{dlg.btn_apply.text()!r}）")
dlg.tabs.setCurrentIndex(0)
pump(0.2)
ck(dlg.btn_apply.text() == "用这一版替换",
   f"C3. 切回歌词页 → 文案又变回「用这一版替换」（{dlg.btn_apply.text()!r}）")
dlg.tabs.setCurrentIndex(1)
pump(0.2)
ck(dlg.list.parent() is dlg.lyric_page and dlg.cover_page.grid.isVisible(),
   "C4. 两页各自的东西没有互相串台")

# ---------------------------------------------------------------- [D] 真链路（联网）
print("\n[D] 真链路：搜候选 → 缩略图 → 写进文件（联网）", flush=True)
t0 = time.monotonic()
while time.monotonic() - t0 < 90 and (dlg.cover_page._running
                                      or not dlg.cover_page._items):
    pump(0.2)

n = len(dlg.cover_page._items)
ck(n > 0, f"D1. 搜到封面候选 {n} 个")
if n == 0:
    skip("没搜到（无网络 / 音源不可用）→ D2~D6 跳过")
else:
    # 等缩略图（并发 4 路）加载完
    t0 = time.monotonic()
    while time.monotonic() - t0 < 90 and not dlg.cover_page.can_apply():
        pump(0.2)
    got = [it for it in dlg.cover_page._items if it.get("data")]
    ck(len(got) > 0, f"D2. 缩略图真的加载出来了（{len(got)}/{n} 张有图）")
    keys = [it.get("key") for it in dlg.cover_page._items]
    ck(len(set(keys)) == len(keys), "D3. 每张图的 key 唯一（能准确贴回各自格子）")
    ck(dlg.cover_page.grid.count() == n,
       f"D4. 格子里每个候选一个（{dlg.cover_page.grid.count()} 个格子）")

    if got:
        pick = got[0]
        # 选中它 → 共用按钮应当变可用
        row = dlg.cover_page._rows.get(pick.get("key"))
        dlg.cover_page.grid.setCurrentItem(row)
        pump(0.2)
        ck(dlg.btn_apply.isEnabled(), "D5. 选中一张后共用按钮变为可用")
        ck(bool(lb.cover_candidate_usable(pick)),
           "D5b. 后端 `cover_candidate_usable` 也认它（判据同一套）")

        before = pe.read_cover(audio)
        # 走**真实回调**：对话框已经把 `on_apply_cover` 接到了"写文件"那一步，
        # 直接调它等于点了一次「用这张替换」。
        dlg._on_cover_applied(pick["data"], pick)
        pump(0.4)
        after = pe.read_cover(audio)
        ck(bool(after) and after != before,
           f"D6. **封面真的被写进音频文件**（{len(before) if before else 0} → "
           f"{len(after) if after else 0} 字节，内容已变）")
        ok2 = ca.cover_bytes_for_file(audio)
        ck(bool(ok2) and ok2 == after, "D7. `cover_art` 从文件里读回的就是新封面")
        ck("已应用" in dlg.cover_page.lbl_status.text(),
           f"D8. 成功反馈走**状态行**、不弹模态框（{dlg.cover_page.lbl_status.text()[:28]!r}…）"
           " —— 想连试几张不会被弹窗挡住")
        # §2026-09-23（用户）：成功=醒目绿、失败=醒目红
        ck(cs._OK_COLOR in dlg.cover_page.lbl_status.styleSheet(),
           f"D8b. 成功提示是**醒目绿**（{dlg.cover_page.lbl_status.styleSheet()[:44]}）")
        _msgs2 = []
        _orig_cb = dlg._on_apply_cover
        _orig_box = ls.FramelessMessageBox

        class _FakeBox2:
            @staticmethod
            def warning(*a, **k):
                _msgs2.append(a[1:] if len(a) > 1 else a)

        try:
            ls.FramelessMessageBox = _FakeBox2      # 别真弹模态（会挂住探针）
            dlg._on_apply_cover = lambda *a, **k: (False, "刻意失败（探针）")
            dlg._on_cover_applied(pick["data"], pick)
            pump(0.4)
            ck("替换失败" in dlg.cover_page.lbl_status.text()
               and cs._ERR_COLOR in dlg.cover_page.lbl_status.styleSheet(),
               f"D9. 失败提示是**醒目红**（{dlg.cover_page.lbl_status.text()[:24]!r}）")
            ck(len(_msgs2) == 1, f"D9b. 失败仍然弹一次提示（{len(_msgs2)} 次）")
        finally:
            dlg._on_apply_cover = _orig_cb
            ls.FramelessMessageBox = _orig_box

dlg.close()
pump(0.2)

# ---------------------------------------------------------------- [E] 整机联通
print("\n[E] 整机联通：从 app 的入口拿到的对话框确实带两个页签", flush=True)
import main as MP  # noqa: E402

player = MP.MusicPlayerApp(app)
player.show()
pump(0.8)
pw = player.player_win
pw.playlist.clear_audio()
pw.playlist.add_files([audio])
pw.playlist.set_current_index(0)
pump(1.4)

ck(callable(player._apply_searched_cover), "E1. 组合根提供了封面替换回调")
_tp = player._current_cover_target_path()
_same = False
try:
    _same = bool(_tp) and os.path.samefile(_tp, audio)
except Exception:  # noqa: BLE001
    _same = False
ck(_same, f"E2. 能定位到**可写封面的本地文件**（{os.path.basename(_tp) if _tp else '无'}）")

# 直接调组合根那一层：换一张**蓝**封面 → 读回来应当是蓝的
blue = QImage(300, 300, QImage.Format_RGB32)
blue.fill(QColor(30, 30, 230))
bp = os.path.join(TMP, "blue.png")
blue.save(bp)
with open(bp, "rb") as f:
    BLUE = f.read()
ok3, msg3 = player._apply_searched_cover(BLUE, {"name": "测试", "platform": "wy"})
ck(ok3, f"E3. `_apply_searched_cover` 返回成功（{msg3!r}）")
back = pe.read_cover(audio)
ck(bool(back) and back != RED_BYTES, "E4. 文件里的封面确实换成新的了")
img = QImage.fromData(back)
px = img.pixelColor(img.width() // 2, img.height() // 2)
ck(px.blue() > 150 and px.red() < 120,
   f"E5. 读回来的是**蓝封面**（中心像素 {px.getRgb()[:3]}）")

# 没有本地文件的曲目 → 如实失败（不能假装成功）
player.playlist.clear_audio()
pump(0.4)
ok4, msg4 = player._apply_searched_cover(BLUE, {"name": "x", "platform": "wy"})
ck(not ok4 and bool(msg4), f"E6. 没有当前曲目时**如实失败**并给原因（{msg4[:24]!r}…）")

try:
    player.quit()
except Exception:  # noqa: BLE001
    pass

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}"
      + (f"，跳过 {len(SKIP)}" if SKIP else ""))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
shutil.rmtree(TMP, ignore_errors=True)
os._exit(0 if not FAIL else 1)
