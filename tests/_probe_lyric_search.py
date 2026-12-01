# -*- coding: utf-8 -*-
r"""§2026-09-21（用户第 1 条）实机验证：歌词栏的"刷新小按钮 → 搜歌词 → 挑一版替换"。

  [A] 刷新按钮是**悬浮款**：挂在歌词栏上不占布局（原窗口尺寸不变）、平时隐藏、
      鼠标移入歌词栏才浮现（透明底，像素判：中心=歌词栏底色，无实心色块）、点击会发信号；
  [B] 搜索窗自动预填"原搜索关键词"，并搜出候选；列表每行带**时间信息**（行数/首句/时间轴）；
  [C] 挑一版应用后：同名 .lrc 落盘、**信息区立刻显示新歌词**；
  [D] 无时间轴的候选会被挡住（不能当字幕用）；
  [E] **取词完成后**按 有效 → 时长（与当前曲目最接近者在前）→ 相似度 重排（§2026-09-21）；
  [F] **搜索缓存落盘**（有缓存就不联网、点「搜索」才重查）+ **当前使用项置顶并默认选中**。

需要网络 + 洛雪桥接；桥接不可用时跳过（退出码 0）。

用法（用**你实际使用的**解释器）：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_lyric_search.py
"""
import os
import shutil
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QSize  # noqa: E402
from PySide6.QtGui import QEnterEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

# 把「持久化目录」整个指到临时目录：本探针会真实写"歌词搜索缓存"，不能污染
# 项目根下的 lyric_search_cache.json（那会让用户实际使用时看到探针造的数据）。
_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_ls_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

# §2026-09-21：[A] 段的前置是"这首歌还没歌词"，而"自动补充下载歌词"默认**开着**，
# 它会在选中曲目后立刻联网补一份 .lrc。取词服务一快，它就会抢在 A0 断言之前把文件
# 落盘（实测时快时慢：慢时 A0 通过、快时 A0 必失败 —— 是本探针的时序脆弱，不是产品
# 问题）。这里把开关关掉，前置才确定。本探针要走的是**人工搜索替换**那条路。
config.av_save_config({"lyric_autofill": False})

import main as MP                     # noqa: E402
from core import lx_bridge as lb      # noqa: E402
from core import lyric_search_cache as lsc  # noqa: E402
from ui import ui_lyric_search as ls  # noqa: E402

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


print("=" * 88)
print("§2026-09-21 项 1：歌词栏刷新按钮 → 搜歌词 → 替换")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)

# 硬看门狗：模态窗/网络任何一环出意外都不会让探针永久挂死（挂死时看不出停在哪，
# 上一次就是这么耗掉的）。超时就打印"停在哪"的标记并无害退出。
def _watchdog():
    time.sleep(240)
    print("\n!! 看门狗超时（240s）—— 上面最后一行就是卡住的位置", flush=True)
    sys.stdout.flush()
    os._exit(9)


threading.Thread(target=_watchdog, daemon=True).start()

try:
    lb.ensure_server()
    up = lb.is_server_up(timeout=10.0)
except Exception as e:  # noqa: BLE001
    print("  [skip] 洛雪桥接不可用：", str(e)[:100], flush=True)
    sys.exit(0)
if not up:
    print("  [skip] 桥接未在线", flush=True)
    sys.exit(0)
print("  桥接在线\n", flush=True)

app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump(app, 0.6)

# 造一个临时"本地歌"（不要动用户真实的音乐文件与它旁边的 .lrc）
music = tempfile.mkdtemp(prefix="mp_lsmus_")
song = os.path.join(music, "笑纳 - 花僮.mp3")
with open(song, "wb") as f:
    f.write(b"\0" * 4096)
lrc = os.path.splitext(song)[0] + ".lrc"

pw = player.player_win
pw.playlist.clear_audio()
pw.playlist.add_files([song])
pw.playlist.set_current_index(0)
pump(app, 0.5)
ck(pw.info.lyric_lines() == [], "A0. 前置：这首歌还没有歌词")

# ---------------------------------------------------------------- [A] 按钮
print("\n[A] 歌词栏悬浮刷新按钮（平时隐藏，鼠标移入才浮现）", flush=True)
btn = pw.info.btn_lyric_search
lyric_w = pw.info.lyric
ck(btn is not None and btn.parent() is lyric_w,
   "A1. 按钮存在，且挂在歌词栏上（悬浮子控件，不占布局）")
ck(not btn.isVisible(), "A1b. 平时隐藏（鼠标没进歌词栏）")


def _hover_lyric(enter):
    """模拟鼠标移入/移出歌词栏（个别解释器对 QEnterEvent 构造签名有差异，兜底）。"""
    try:
        if enter:
            ev = QEnterEvent(QPointF(2, 2), QPointF(2, 2), QPointF(2, 2))
            QApplication.sendEvent(lyric_w, ev)
        else:
            QApplication.sendEvent(lyric_w, QEvent(QEvent.Leave))
    except Exception:  # noqa: BLE001
        if enter:
            lyric_w.enterEvent(QEvent(QEvent.Enter))
        else:
            lyric_w.leaveEvent(QEvent(QEvent.Leave))
    pump(app, 0.05)


_hover_lyric(True)
ck(btn.isVisible(), "A1c. 鼠标移入歌词栏 → 悬浮按钮浮现")
bx = btn.mapTo(pw.info, QPoint(0, 0))
lx = lyric_w.mapTo(pw.info, QPoint(0, 0))
ck(lx.x() <= bx.x() and bx.x() + btn.width() <= lx.x() + lyric_w.width(),
   f"A2. 悬浮在歌词栏**内部右侧**（歌词栏 {lx.x()}~{lx.x() + lyric_w.width()}，"
   f"按钮 {bx.x()}~{bx.x() + btn.width()}）")
ck(btn.width() <= 24 and btn.height() <= 24,
   f"A3. 是个「小」按钮（{btn.width()}x{btn.height()}）")
shot = pw.info.grab().toImage()
cx, cy = bx.x() + btn.width() // 2, bx.y() + btn.height() // 2
# 底色参考点取歌词栏左内侧（避开居中歌词文字与圆角）
bxg, byg = lx.x() + 14, lx.y() + lyric_w.height() // 2
c = shot.pixelColor(cx, cy)
bg = shot.pixelColor(bxg, byg)
ck(abs(c.red() - bg.red()) < 26 and abs(c.green() - bg.green()) < 26
   and abs(c.blue() - bg.blue()) < 26,
   f"A4. **透明底**（按钮中心 {c.getRgb()[:3]} ≈ 歌词栏底 {bg.getRgb()[:3]}）",
   f"中心有实心色：{c.getRgb()[:3]}")
_hover_lyric(False)
ck(not btn.isVisible(), "A4b. 鼠标移出歌词栏 → 按钮隐藏（回悬浮态）")

got = {"n": 0}
btn.clicked.connect(lambda: got.__setitem__("n", got["n"] + 1))
# **注意**：直接 click() 会走完整链路（`main.open_lyric_search`），而它开的是**模态**窗
# —— 脚本会被那个嵌套事件循环卡住（第一版探针就是这么"卡死"的）。
# 所以这里排一个单发定时器，在模态循环里把窗抓到并关掉，让 click() 能返回。
_seen = {}


def _grab_and_close():
    for w in app.topLevelWidgets():
        if isinstance(w, ls.LyricSearchDialog) and w.isVisible():
            _seen["dlg"] = w
            # 关键字要在**关闭之前**取：窗口是 WA_DeleteOnClose，reject() 之后
            # 那个 C++ 对象就没了，再去读它的子控件会拿到已销毁对象（第一版这么卡住的）
            try:
                _seen["kw"] = w.edit.text()
            except Exception:  # noqa: BLE001
                _seen["kw"] = ""
            w.reject()


from PySide6.QtCore import QTimer  # noqa: E402
QTimer.singleShot(600, _grab_and_close)
btn.click()
pump(app, 0.3)
ck(got["n"] == 1, "A5. 点击会发出「请求搜歌词」信号")
ck("dlg" in _seen, "A6. **点击真的把「搜歌词」窗开出来了**（整链路：按钮 → 播放器 → 主程序）")
if "kw" in _seen:
    ck(_seen["kw"] == player._lyric_search_context()[0],
       f"A7. 打开时搜索栏已预填「原搜索关键字」：{_seen['kw']!r}")

# ---------------------------------------------------------------- [B] 搜索窗
print("\n[B] 搜歌词窗：预填关键字 + 带时间信息的候选", flush=True)
kw, title, path = player._lyric_search_context()
ck(kw.strip() != "", f"B1. 拿到了「原搜索关键字」：{kw!r}")
ck(path == song, "B2. 歌词落地路径指向当前这首歌", path)

# 探针只取 6 条候选就够了（默认 24 条要串行取词，跑一遍好几分钟）。
# 必须**在构造之前**设：构造函数里就会启动第一次搜索。
ls._MAX_ITEMS = 6
dlg = ls.LyricSearchDialog(parent=pw, dark_mode=True, keyword=kw, song_name=title,
                           on_apply=player._apply_searched_lyric)
# 把消息框换成"记录器"：探针里一旦弹出**模态**提示框就会永久卡住
_msgs = []


class _FakeBox:
    @staticmethod
    def warning(_p, _t, text):
        _msgs.append(text)

    @staticmethod
    def information(_p, _t, text):
        _msgs.append(text)


ls.FramelessMessageBox = _FakeBox
dlg.show()
ck(dlg.edit.text() == kw, f"B3. **搜索栏已自动填入、且可修改**：{dlg.edit.text()!r}")
ck(dlg._keyword == kw, "B4. 开窗即自动搜了一次（用预填关键字）")

t0 = time.monotonic()
while time.monotonic() - t0 < 90 and (dlg._running or dlg.list.count() == 0):
    pump(app, 0.1)
ck(dlg.list.count() > 0, f"B5. 搜到候选 {dlg.list.count()} 条")
first = dlg.list.item(0).text()
print("     第一行：", first.replace("\n", " ⏎ "), flush=True)
ck("\n" in first, "B6. 每行两段：标题 + 时间信息")

# 用户 2026-11-11：默认字号 14px 时，微软雅黑 lineSpacing=19，两行 + 内边距 46px
# 超过旧固定行高 44px → 第二行（时长/行数/首句）被裁掉。这里放大字体验证自适应。
_old_font = dlg.list.font()
_big = dlg.list.font()
_big.setPixelSize(22)
dlg.list.setFont(_big)
dlg._fill_list()
_h = dlg.list.item(0).sizeHint().height()
_fm = dlg.list.fontMetrics()
ck(_h >= _fm.lineSpacing() * 2 + 8,
   f"B10. 行高随字体行距自适应（{_h} ≥ {_fm.lineSpacing() * 2 + 8}）")
dlg.list.setFont(_old_font)
dlg._fill_list()

errs = [i.get("error") or "" for i in dlg._items]
with_time = [i for i in dlg._items if i.get("has_time")]
# 只有"**一条带时间轴的都没有** 且 所有失败都是音源侧无返回"才算服务不可用。
# 第一版把条件写宽了（只看"失败项都是服务错误"），于是服务恢复后**有**带时间轴的候选、
# 却仍然被跳过 —— 那样就把真实验证给掩盖了。
svc_down = ((not with_time) and bool(errs)
            and all(e.startswith("音源侧无返回") for e in errs if e))
if svc_down:
    # 这不是代码问题：所有音源都返回空歌词（实测歌词服务会整个时段性挂掉）。
    # 明确标出来，别让它冒充"代码通过"、也别误报成失败。
    print("     [note] 本次所有音源都返回空歌词（歌词服务时段性不可用）"
          "→ 与「能不能取到词」相关的那两条**跳过**，只验证机制本身", flush=True)
    ck(True, "B7. [skip] 音源侧全部无返回，无法验证「有时间轴的候选」")
    ck(True, "B8. [skip] 同上")
    ck(True, "B9. [skip] 同上")
else:
    ck(bool(with_time), f"B7. 有带时间轴的候选（{len(with_time)}/{len(dlg._items)} 条）")
    if with_time:
        # 看"歌词最全的那条"：候选里可能混着只有 3 行元数据的冷门同名歌，
        # 拿第一条去判行数会误报（第一版就是这么误报的）。
        best = max(with_time, key=lambda x: int(x.get("line_count") or 0))
        ck(int(best.get("line_count") or 0) >= 3,
           f"B8. **含时间信息**：最全的一条 {best.get('line_count')} 行"
           f"（{best.get('name')}）、首句「{(best.get('first_line') or '')[:16]}」")
        ck(lb.lyric_has_timestamps(best.get("lyric") or ""),
           "B9. 该候选的歌词确实带时间标签")

# ---------------------------------------------------------------- [E] 排序
# 用户："歌词测试完成后做一次排序，按有效、时长、相似度排序"。
# 放在 [D]/[C] **之前**：C 段替换成功后窗口会自毁（WA_DeleteOnClose），之后就碰不到它了。
print("\n[E] 取词完成后按 有效 → 时长 → 相似度 重排（§2026-09-21）", flush=True)


def _cand(pk, name, score, dur, lines, has_time=True, order=0):
    """造一条候选（字段与生产完全一致）。`lines<=0` 或 `has_time=False` = 无效歌词。"""
    lyr = "".join(f"[00:0{i}.00] 第{i}句\n" for i in range(1, max(1, lines) + 1))
    return {"platform": pk.split(":")[0], "id": pk.split(":")[1], "key": pk,
            "name": name, "artist": "", "album_id": None, "duration": dur,
            "score": score, "_order": order,
            "lyric": lyr if has_time else "没时间轴",
            "has_time": bool(has_time), "line_count": lines if has_time else 0,
            "first_line": "", "error": ""}


def _keys(items):
    return [i["key"] for i in items]


TGT = 200000  # 当前曲目 200s
# 第一键：有效 > 无效（哪怕无效那条相似度满分）
raw = [_cand("wy:bad", "满分但没时间轴", 1.0, 200000, 0, has_time=False),
       _cand("kg:ok", "低分但有时间轴", 0.10, 200000, 4)]
lb.sort_lyric_candidates(raw, TGT)
ck(_keys(raw) == ["kg:ok", "wy:bad"],
   "E1. **有效优先**：没时间轴的那条相似度满分也被压到后面", str(_keys(raw)))

# 第二键：有效组内，**相似度高的在前**（§8.136 用户口径）；时长只做同分兜底
raw = [_cand("wy:far", "差很远", 0.9, 400000, 5),
       _cand("wy:near", "最接近", 0.5, 205000, 5),
       _cand("wy:mid", "中间", 0.7, 230000, 5)]
lb.sort_lyric_candidates(raw, TGT)
ck(_keys(raw) == ["wy:far", "wy:mid", "wy:near"],
   "E2. **相似度优先**（§8.136）：0.9 的排在 0.7 / 0.5 前面，时长不再抢在它前面",
   str(_keys(raw)))
raw = [_cand("wy:far", "同分差很远", 0.60, 400000, 5),
       _cand("wy:near", "同分最接近", 0.60, 205000, 5)]
lb.sort_lyric_candidates(raw, TGT)
ck(_keys(raw) == ["wy:near", "wy:far"],
   "E2b. 相似度同分 → 时长更接近的在前（时长仍在起作用）", str(_keys(raw)))

# 时长未知（0）不再被单独压后 —— 它按相似度参与，但**不跨越「有效」分组**
raw = [_cand("wy:unk", "时长未知", 0.99, 0, 5),
       _cand("wy:known", "时长已知", 0.10, 200000, 5),
       _cand("wy:bad", "无效", 0.99, 200000, 0, has_time=False)]
lb.sort_lyric_candidates(raw, TGT)
ck(_keys(raw) == ["wy:unk", "wy:known", "wy:bad"],
   "E3. 时长未知按相似度参与（0.99 在 0.10 前），无效的仍沉底", str(_keys(raw)))

# 不知当前曲目时长 → 时长键整体失效，退回相似度
raw = [_cand("wy:a", "低分短", 0.10, 100000, 5),
       _cand("wy:b", "高分长", 0.90, 900000, 5)]
lb.sort_lyric_candidates(raw, 0)
ck(_keys(raw) == ["wy:b", "wy:a"],
   "E4. target=0（不知当前时长）→ 时长键失效，退回相似度降序", str(_keys(raw)))

# 第三键：相似度同分 → 平台优先级（wy>tx>kg>kw）；全并列 → 稳定
raw = [_cand("kw:x", "同分靠后", 0.5, 200000, 5, order=3),
       _cand("wy:y", "同分靠前", 0.5, 200000, 5, order=0),
       _cand("kg:z", "同分中间", 0.5, 200000, 5, order=2)]
lb.sort_lyric_candidates(raw, TGT)
ck(_keys(raw) == ["wy:y", "kg:z", "kw:x"],
   "E5. 相似度同分时按平台优先级（wy>kg>kw）", str(_keys(raw)))
raw = [_cand("wy:p", "并列甲", 0.5, 200000, 5),
       _cand("wy:q", "并列乙", 0.5, 200000, 5)]
lb.sort_lyric_candidates(raw, TGT)
ck(_keys(raw) == ["wy:p", "wy:q"], "E6. 三键全并列 → **稳定**，保持原相对顺序")

# 原地排序：列表对象本身被改、返回值就是它（UI 手里那引用才不会失联）
lst = [_cand("wy:1", "a", 0.1, 200000, 5), _cand("wy:2", "b", 0.9, 200000, 5)]
same = lb.sort_lyric_candidates(lst, TGT)
ck(same is lst and lst[0]["key"] == "wy:2", "E7. 原地排序且返回同一列表对象")

# 集成：真实窗口的 `_on_finished` 确实重排了**列表控件**（而不是只排了内部 list）
_saved_items = list(dlg._items)
_saved_order = [dlg.list.item(i).data(Qt.UserRole) for i in range(dlg.list.count())]
_saved_target = dlg._target_ms
# `_on_finished` 现在还会写搜索缓存 —— 这段是拿假数据手动触发的，
# 别让它把 [B] 段真实搜索的结果覆盖掉（否则 [F] 就没法验证"真实搜索已入缓存"）。
_saved_cache = lsc.load_search(dlg._keyword)
try:
    dlg._items[:] = [_cand("wy:low", "低相似", 0.20, 205000, 5),
                     _cand("wy:high", "高相似", 0.90, 500000, 5)]
    dlg._fill_list()
    dlg._target_ms = TGT
    dlg._running = True
    dlg._on_finished()
    order = [dlg.list.item(i).data(Qt.UserRole) for i in range(dlg.list.count())]
    ck(order == ["wy:high", "wy:low"],
       "E8. **取词结束后窗口自己把列表重排了**（§8.136：更像的升到第一行）", str(order))
    ck("排序" in dlg.lbl_status.text() and dlg._running is False,
       "E8b. 状态栏提示已排序、且取词状态已收尾")
finally:
    dlg._items[:] = _saved_items
    dlg._target_ms = _saved_target
    dlg._running = False
    dlg._fill_list()
    if _saved_cache:
        lsc.save_search(dlg._keyword, _saved_cache)
    _now = [dlg.list.item(i).data(Qt.UserRole) for i in range(dlg.list.count())]
    ck(_now == _saved_order, "E9. [还原] 探针造的数据没有污染真实候选列表")

# ---------------------------------------------------------------- [F] 缓存 + 当前使用项
# 用户："排序增加一个规则，当前使用项排在第一个，并且默认选中；还有，本次软件运行时
# 搜索过，则保存到缓存，下次直接打开，点击搜索才会重新刷新搜索。"
# 同样放在 [D]/[C] 之前（C 段之后窗口就没了）。
print("\n[F] 搜索缓存（落盘）+ 当前使用项置顶并默认选中", flush=True)

# --- 排序第一键：当前使用项（哪怕它无效、相似度最低） ---
raw = [_cand("wy:best", "又有效又像", 0.99, 200000, 9),
       _cand("wy:cur", "当前在用的那条", 0.01, 900000, 0, has_time=False)]
lb.sort_lyric_candidates(raw, TGT, current_key="wy:cur")
ck(_keys(raw)[0] == "wy:cur",
   "F1. **当前使用项排第一**（哪怕无效、相似度最低）", str(_keys(raw)))

# --- 搜索缓存的读写 ---
cf = [_cand("wy:c1", "缓存甲", 0.9, 200000, 5),
      _cand("wy:c2", "缓存乙", 0.5, 210000, 5)]
ck(lsc.save_search("探针缓存关键词", cf), "F2. 写搜索缓存成功")
back = lsc.load_search("探针缓存关键词")
ck([i["key"] for i in back] == ["wy:c1", "wy:c2"], "F3. 读回同一批候选（顺序保持）")
ck(lsc.load_search("没搜过的关键词") == [], "F4. 没搜过的关键词 → 空（会走联网搜索）")
if back:
    back[0]["name"] = "被改了"
ck((lsc.load_search("探针缓存关键词") or [{}])[0].get("name") == "缓存甲",
   "F5. 读回的是**深拷贝**（改它不影响缓存里的）")

# --- 落盘：丢掉内存副本后仍读得到（= 关掉软件重开也命中） ---
ck(os.path.isfile(os.path.join(_PERSIST_TMP, "lyric_search_cache.json")),
   "F6. 缓存文件真的落在盘上")
lsc.reset()
ck([i["key"] for i in lsc.load_search("探针缓存关键词")] == ["wy:c1", "wy:c2"],
   "F7. **丢掉内存副本后仍读得到**（跨启动有效）")

# --- 当前使用项记忆 ---
ck(lsc.put_current("曲目X", "wy:c2", "缓存乙"), "F8. 记下「当前使用项」成功")
ck(lsc.get_current("曲目X") == "wy:c2", "F9. 读回「当前使用项」")
ck(lsc.get_current("没记过的曲目") == "", "F10. 没记过的曲目 → 空")
lsc.reset()
ck(lsc.get_current("曲目X") == "wy:c2", "F11. 丢掉内存副本后仍读得到（跨启动有效）")

# --- 可关闭（环境变量） ---
os.environ["AV_LX_LYRIC_SEARCH_CACHE"] = "0"
ck(lsc.enabled() is False and lsc.load_search("探针缓存关键词") == [],
   "F12. AV_LX_LYRIC_SEARCH_CACHE=0 → 缓存关闭（读不到）")
os.environ.pop("AV_LX_LYRIC_SEARCH_CACHE", None)
ck(lsc.enabled() is True, "F13. 去掉环境变量后恢复")

# --- [B] 段那次**真实搜索**已经写进缓存 ---
ck(bool(lsc.load_search(dlg._keyword)),
   f"F14. [B] 段的真实搜索已写入缓存：{dlg._keyword!r}")

# --- 开窗：有缓存就直接铺出来、**不联网**；当前使用项默认选中 ---
dlg2 = ls.LyricSearchDialog(parent=pw, dark_mode=True, keyword="探针缓存关键词",
                            song_name="探针", target_duration=TGT,
                            current_key="wy:c2", song_key="曲目X")
ck(dlg2._running is False, "F15. 开窗**没有发起搜索**（有缓存 → 不联网）")
ck(dlg2.list.count() == 2, f"F16. 直接铺出缓存里的候选（{dlg2.list.count()} 条）")
ck("来自缓存" in dlg2.lbl_status.text(), "F17. 状态栏说明来自缓存、点「搜索」可重查")
_sel2 = dlg2._selected()
ck(_sel2 is not None and _sel2.get("key") == "wy:c2",
   "F18. **默认选中「当前使用项」**", str(_sel2 and _sel2.get("key")))
ck(dlg2.list.currentRow() == 0, "F19. 当前使用项确实在第一行（置顶 + 默认选中）")
dlg2.hide()
dlg2.deleteLater()
pump(app, 0.1)

# ---------------------------------------------------------------- [D] 无时间轴挡住
# 放在 [C] **之前**：C 完成时窗口会被销毁（WA_DeleteOnClose），之后就不能再碰它了
# （探针第一版就是在这里翻车的）。
print("\n[D] 无时间轴的候选要挡住（当字幕没用）", flush=True)
fake_no_time = {"platform": "wy", "id": "fake", "key": "fake:1",
                "name": "无时间轴演示", "artist": "测试", "duration": 100000,
                "score": 1.0, "lyric": "只有文字没有时间标签", "has_time": False,
                "line_count": 0, "first_line": "", "error": ""}
from PySide6.QtWidgets import QListWidgetItem  # noqa: E402
r_fake = QListWidgetItem(dlg._row_text(fake_no_time))
r_fake.setSizeHint(QSize(10, ls._ROW_H))
r_fake.setData(Qt.UserRole, fake_no_time["key"])
dlg._items.insert(0, fake_no_time)
dlg.list.insertItem(0, r_fake)
dlg.list.setCurrentRow(0)
pump(app, 0.2)
ck(not dlg.btn_apply.isEnabled(),
   "D1. 选中无时间轴那条时，替换按钮**不可用**")
# 拆掉，别影响 [C]
dlg.list.takeItem(0)
dlg._items.remove(fake_no_time)

# ---------------------------------------------------------------- [C] 应用
print("\n[C] 挑一版替换 → 落盘 + 立刻显示", flush=True)
# C 段用**构造好的**候选（不依赖网络）：要验证的是"选中 → 写盘 → 立刻显示"这条机制，
# 拿真实候选去测会把"音源挂了"误报成"机制坏了"。
DEMO_LRC = ("[00:00.00] 演示歌词第一句\n[00:02.00] 演示歌词第二句\n"
            "[00:04.00] 演示歌词第三句\n[00:06.00] 演示歌词第四句\n")
fake = {"platform": "wy", "id": "demo", "key": "demo:1",
        "name": "演示候选", "artist": "测试", "duration": 270000,
        "score": 1.0, "lyric": DEMO_LRC, "has_time": True,
        "line_count": 4, "first_line": "演示歌词第一句", "error": ""}
from PySide6.QtWidgets import QListWidgetItem  # noqa: E402
r0 = QListWidgetItem(dlg._row_text(fake))
r0.setSizeHint(QSize(10, ls._ROW_H))
r0.setData(Qt.UserRole, fake["key"])
dlg._items.insert(0, fake)
dlg.list.insertItem(0, r0)
dlg.list.setCurrentRow(0)
pump(app, 0.2)
ck(dlg.btn_apply.isEnabled(), "C1. 「用这一版替换」可用（选中的这条有时间轴）")
ck("01:00" in dlg._row_text({"duration": 60000}),
   "C1b. 时长按**毫秒**解释（60000 → 01:00）")
dlg.btn_apply.click()
pump(app, 1.2)
ck(os.path.isfile(lrc), f"C2. **同名 .lrc 已落盘**（{os.path.basename(lrc)}）")
if os.path.isfile(lrc):
    txt = open(lrc, encoding="utf-8-sig", errors="replace").read()
    ck(lb.lyric_has_timestamps(txt), "C3. 落盘内容带时间轴")
    ck("演示歌词第三句" in txt, "C3b. 落盘的就是**我选的那一版**")
ck(len(pw.info.lyric_lines()) == 4,
   f"C4. **信息区立刻显示出了新歌词**（{len(pw.info.lyric_lines())} 行）")
# §2026-09-23（用户）：应用后**不再自动关窗** —— 与封面页「用这张替换」统一
# （正常软件的应用按钮就是这个逻辑：换一版看看、不满意再换一版）。
pump(app, 0.3)
still = [w for w in app.topLevelWidgets() if isinstance(w, ls.LyricSearchDialog)
         and w.isVisible()]
ck(bool(still), "C5. 替换成功后搜索窗**保持打开**（与封面页统一，不再 accept）")
_st = dlg.lbl_status.text()
_sty = dlg.lbl_status.styleSheet()
ck("已应用" in _st and ls._OK_COLOR in _sty,
   f"C6. 状态行给**醒目绿**的成功提示（{_st[:26]!r}）")

# 失败那条路：也要**醒目红**，并且窗口同样不关
_msgs.clear()
_orig_apply = dlg._on_apply
try:
    dlg._on_apply = lambda *a, **k: (False, "刻意失败（探针）")
    dlg.btn_apply.click()
    pump(app, 0.6)
    _st2 = dlg.lbl_status.text()
    _sty2 = dlg.lbl_status.styleSheet()
    ck("替换失败" in _st2 and ls._ERR_COLOR in _sty2,
       f"C7. 失败时状态行给**醒目红**（{_st2[:26]!r}）")
    still2 = [w for w in app.topLevelWidgets() if isinstance(w, ls.LyricSearchDialog)
              and w.isVisible()]
    ck(bool(still2), "C8. 失败时窗口也不关")
finally:
    dlg._on_apply = _orig_apply
if _msgs:
    print("     （消息框提示：", _msgs[0][:60].replace("\n", " "), "）", flush=True)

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
