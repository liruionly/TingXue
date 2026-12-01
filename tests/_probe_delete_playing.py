# -*- coding: utf-8 -*-
r"""§2026-09-21（用户）实机验证：本地列表右键「删除文件」在**该曲正在播放**时也要能删掉。

复现的 bug：正在播放的那首被 QMediaPlayer 占着文件句柄，`os.remove` 直接
`PermissionError [WinError 32]`（"另一个程序正在使用此文件"）→ 弹"删除失败"。
修法：删之前先让引擎**停播并彻底断开源**（只 `stop()` 不够，见
`AudioEngine.release_file` / `_detach_source`），再删除（句柄回收是异步的，带重试）。

  [A] 前提：本机真能复现 —— 播放中直接 `os.remove` 被拒；且对**别的**文件
      `release_file()` 不去动正在播的那首；
  [B] 不误伤：删的是**别的**行 → 文件删掉了，但正在播的那首**照常播**（没被停、源没被摘）；
  [C] 修好后的主路径：删**正在播放**的那首 → 文件真的没了、播放已停、源已断开、该条已出列、
      且没有弹"删除失败"；
  [D] 第二个占用者：**时长探针**正占着它时也要能删掉（删前先让它放开）。

用的是真 WAV（纯标准库 `wave` 生成）—— 零填充的假 mp3 播不动、引擎根本不持有句柄，
那样就测不出这个 bug（`_probe_lyric_search.py` 里那种占位文件正是如此）。

用法（用**你实际使用的**解释器）：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_delete_playing.py
"""
import array
import math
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

from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_del_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP                     # noqa: E402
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
print("§2026-09-21：正在播放的曲子也要能右键删除（Windows 文件占用）")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)
threading.Thread(target=_watchdog, daemon=True).start()


def _write_wav(path, seconds=30.0, freq=440.0, amp=0.15, rate=8000):
    """写一段**足够长**的真 WAV。两个"必须"：

      · 必须真能解码：零填充的假文件引擎根本不持有句柄，测不出这个 bug
        （`_probe_lyric_search.py` 里那种占位文件正是如此）；
      · 必须够长：短曲（第一版用了 1.5s）会在探针跑完前**放完**，播放器自动跳到
        下一首 —— 于是 [C] 段断言的其实是"下一首已经在播"，全是假失败。
    """
    n = int(seconds * rate)
    frames = array.array("h", (int(amp * 32767 * math.sin(2 * math.pi * freq * i / rate))
                               for i in range(n)))
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames.tobytes())


def _norm(p):
    try:
        return os.path.normcase(os.path.abspath(p))
    except Exception:  # noqa: BLE001
        return p or ""


def _src_path(engine):
    """引擎当前挂载的本地源文件路径（非本地/无效返回 ''）。"""
    try:
        s = engine._audio_player.source()
        return s.toLocalFile() if (s.isValid() and s.isLocalFile()) else ""
    except Exception:  # noqa: BLE001
        return ""


def _src_valid(engine):
    try:
        return bool(engine._audio_player.source().isValid())
    except Exception:  # noqa: BLE001
        return False


class _FakeBox:
    """把模态框换成记录器（探针里弹模态框会永久卡住）。"""
    yes = True
    msgs = []

    @staticmethod
    def yes_no(_p, title, _text):
        _FakeBox.msgs.append(("yes_no", title))
        return _FakeBox.yes

    @staticmethod
    def information(_p, title, text):
        _FakeBox.msgs.append(("info", f"{title}｜{text}"))

    @staticmethod
    def warning(_p, title, text):
        _FakeBox.msgs.append(("warn", f"{title}｜{text}"))


app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()
pump(app, 0.6)

music = tempfile.mkdtemp(prefix="mp_del_mus_")
s1 = os.path.join(music, "正在播放的这首.wav")
s2 = os.path.join(music, "另一首.wav")
_write_wav(s1, freq=440.0)
_write_wav(s2, freq=660.0)

win, engine = player.list_win, player.engine
win.playlist.clear_audio()
win.playlist.add_files([s1, s2])
win.refresh()
pump(app, 0.3)

plw.FramelessMessageBox = _FakeBox
_FakeBox.msgs = []


def _item_for(path):
    np = _norm(path)
    for i in range(win.list.count()):
        it = win.list.item(i)
        if _norm(it.data(plw._ROLE_PATH) or "") == np:
            return it
    return None


def _in_list(path):
    return _item_for(path) is not None


# ------------------------------------------------------------------ [A] 前提
print("\n[A] 前提：播放中直接删会被占用（复现用户报的 bug）", flush=True)
ck(len(win.playlist) == 2, f"A0. 前置：列表里有 2 首（{len(win.playlist)}）")
# 等启动补探跑完：[A]/[B] 要的是"没有别的占用者"这种干净状态，
# 探针占用单独在 [D] 测（不然它会跑来搅局，第一版就是这么假失败的）。
_t0 = time.monotonic()
while time.monotonic() - _t0 < 25 and getattr(player.prober, "_running", False):
    pump(app, 0.1)
pump(app, 0.3)
ck(not getattr(player.prober, "_running", False),
   "A0a. 前置：启动补探已跑完（本段不受探针占用干扰）")
engine.play_index(0)
_t0 = time.monotonic()
while time.monotonic() - _t0 < 8 and not engine.is_playing():
    pump(app, 0.1)
ck(engine.is_playing(), "A0b. 第 1 首**真的在播**（真 WAV，引擎持有文件句柄）")
ck(_norm(_src_path(engine)) == _norm(s1), "A0c. 引擎当前挂载的正是它")

_occupied = False
try:
    os.remove(s1)
except PermissionError:
    _occupied = True
except Exception:  # noqa: BLE001
    _occupied = False
if not _occupied:
    print("     [note] 本机播放中直接 os.remove **没有**被拒（后端提前释放/共享读）"
          "→ A1 只能记为「前提不成立」", flush=True)
    ck(True, "A1. [skip] 前提不成立（本机不复现占用）")
    if not os.path.isfile(s1):
        _write_wav(s1, freq=440.0)
else:
    ck(True, "A1. 播放中直接 `os.remove` **被拒（PermissionError）** —— 复现了占用")

ck(engine.release_file(os.path.join(music, "并不存在的那首.wav")) is False,
   "A2. 对**别的**文件调用 release_file → 不动正在播的那首（返回 False）")

# ------------------------------------------------------------------ [B] 不误伤
print("\n[B] 删「非当前播放」的那首：文件删掉、但正在播的这首不受影响", flush=True)
it2 = _item_for(s2)
ck(it2 is not None, "B0. 找到了第 2 首那一行")
win._delete_file(s2, it2)
pump(app, 0.6)
ck(not os.path.isfile(s2), "B1. 第 2 首的文件已被删掉")
ck(engine.is_playing(), "B2. 正在播的第 1 首**照常播**（没有被误停）")
ck(_norm(_src_path(engine)) == _norm(s1), "B3. 引擎的源仍是第 1 首（没被摘掉）")
ck(not _in_list(s2), "B4. 第 2 首已从列表移除")
ck(not [m for m in _FakeBox.msgs if m[0] == "info"],
   "B5. 没有弹「删除失败」", str(_FakeBox.msgs))

# ------------------------------------------------------------------ [C] 主路径
print("\n[C] 删**正在播放**的那首：先停播释放句柄 → 文件真的删掉", flush=True)
_FakeBox.msgs = []
it1 = _item_for(s1)
ck(it1 is not None, "C0. 找到了正在播放的那一行")
ck(engine.is_playing(), "C0b. 删之前它确实在播")
win._delete_file(s1, it1)
pump(app, 0.8)
ck(not os.path.isfile(s1), "C1. **文件真的被删掉了**（用户报的 bug 已修）")
ck(not engine.is_playing(), "C2. 播放已停止")
ck(not _src_valid(engine), "C2b. 引擎**源已断开**（句柄已归还，不是只改了播放状态）")
ck(not _in_list(s1), "C3. 该条已从列表移除")
ck(not [m for m in _FakeBox.msgs if m[0] == "info"],
   "C4. 没有弹「删除失败」", str(_FakeBox.msgs))
ck(len(win.playlist) == 0, f"C5. 列表已空（{len(win.playlist)}）")

# ------------------------------------------------------------------ [D] 探针占用
# 本项目有**两个** QMediaPlayer 会持有文件句柄：播放引擎、以及时长探针（每首最长 4s，
# 补探整个曲库时会持续很久）—— 任意一处没放开，删除就还是 WinError 32。
print("\n[D] 时长探针占着它时也要能删掉（第二个占用者）", flush=True)
s3 = os.path.join(music, "被探针占着的这首.wav")
_write_wav(s3, freq=880.0)
win.playlist.add_files([s3])
# 立刻把时长写上 → 它不会进"待补探"队列，避免与下面的人为占用打架（确定性）
for _it in win.playlist.audio_playlist:
    if _norm(getattr(_it, "file_path", "")) == _norm(s3) and not getattr(_it, "duration", 0):
        _it.duration = 30.0
win.refresh()
pump(app, 0.3)
pr = player.prober
# 人为把探针"卡"在 s3 上：直接排进队列并立刻开探。中间**不 pump**，
# 否则 durationChanged 一进来它就把 s3 放掉了（那样就测不到占用）。
pr._queue = [s3]
pr._running = False
pr._next()
ck(_norm(getattr(pr, "_cur", "")) == _norm(s3),
   f"D1. 探针此刻正占着它（_cur={os.path.basename(getattr(pr, '_cur', '') or '')}）")
ck(pr.release(s3) is True, "D2. release() 对「正在探」的路径返回 True")
ck(not getattr(pr, "_cur", ""), "D3. 它的 _cur 已清空（不再占着）")
# 再占一次，这回走**窗口的删除**（验证组合根把两处都放开了）
pr._queue = [s3]
pr._running = False
pr._next()
ck(_norm(getattr(pr, "_cur", "")) == _norm(s3), "D4. 再占住一次（这次走窗口删除）")
it3 = _item_for(s3)
ck(it3 is not None, "D4b. 找到了那一行")
_FakeBox.msgs = []
win._delete_file(s3, it3)
pump(app, 0.6)
ck(not os.path.isfile(s3), "D5. **探针占着也能删掉**（删前先让它放开）")
ck(not [m for m in _FakeBox.msgs if m[0] == "info"],
   "D6. 没有弹「删除失败」", str(_FakeBox.msgs))
ck(not _in_list(s3), "D7. 该条已从列表移除")

# ------------------------------------------------------------------ [E] 本地与下载页
print("\n[E] 本地与下载页的「删除文件」（§8.286：右键新增项）", flush=True)
from ui import ui_local_download as uld  # noqa: E402
uld.FramelessMessageBox = _FakeBox
lp = getattr(player, "local_page", None)
ck(lp is not None, "E0. 主壳下存在本地与下载页")
if lp is not None:
    s4 = os.path.join(music, "本地页正在播放的这首.wav")
    _write_wav(s4, freq=520.0)
    config.set_local_dirs([music])
    lp.reload_dirs(wait=True)
    ck(lp.release_file_handles is not None, "E1. 组合根已注入释放句柄钩子")
    _FakeBox.msgs = []
    lp._delete_files([s4])
    pump(app, 0.8)
    ck(not os.path.isfile(s4), "E2. 本地页能删掉磁盘文件")
    ck(lp._row_by_path.get(_norm(s4)) is None, "E3. 本地列表已刷新（该行消失）")
    ck(not [m for m in _FakeBox.msgs if m[0] == "info"], "E4. 没有弹「删除失败」")

    # 正在播放的那首：删前先放开引擎/探针的句柄
    s5 = os.path.join(music, "本地页正在播放的第二首.wav")
    _write_wav(s5, freq=580.0)
    lp.reload_dirs(wait=True)
    lp.play_requested.emit(s5)
    _t0 = time.monotonic()
    while time.monotonic() - _t0 < 8 and not engine.is_playing():
        pump(app, 0.1)
    # 本机若用 mpv 后端，`_src_path`（只看 Qt 的 `_audio_player`）读不到源路径，
    # 这里只断言"真的在播"（A0c/B3 的同类断言是 qt 后端专用的既有写法）。
    ck(engine.is_playing(), "E5. 本地页起播成功（引擎持有句柄）")
    _FakeBox.msgs = []
    lp._delete_files([s5])
    pump(app, 0.8)
    ck(not os.path.isfile(s5), "E6. **正在播放**的文件也能从本地页删掉")
    ck(not engine.is_playing() and not _src_valid(engine), "E7. 播放已停、源已断开")
    ck(not [m for m in _FakeBox.msgs if m[0] == "info"], "E8. 没有弹「删除失败」")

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
