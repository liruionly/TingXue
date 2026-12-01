# -*- coding: utf-8 -*-
"""拖拽落点语义（离线）：
    拖到**列表窗** = 加入列表
    拖到**主窗口** = 加入列表并立刻播放

用真实的 `dropEvent`（配一个最小的假 QDropEvent）走完整条链路：
窗口 dropEvent → 信号 → MusicPlayerApp → Playlist/Engine ——
而不是只调内部方法，避免"接线错了但方法本身没错"这类漏检。
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])

import config  # noqa: E402

# 隔离配置：本用例会驱动 app 落盘（quit → book.flush），绝不能改到用户的真实配置
config.AV_CONFIG_FILE_PATH = os.path.join(
    tempfile.mkdtemp(prefix="mp_dd_cfg_"), "cfg.json")

import main as MP  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


# ---------------------------------------------------------------- 假拖放事件
class _Url:
    def __init__(self, path):
        self._p = path

    def isLocalFile(self):
        return True

    def toLocalFile(self):
        return self._p


class _Mime:
    def __init__(self, paths):
        self._paths = list(paths)

    def hasUrls(self):
        return True

    def urls(self):
        return [_Url(p) for p in self._paths]


class _DropEvent:
    """只实现 dropEvent 真正用到的那几个方法"""

    def __init__(self, paths):
        self._mime = _Mime(paths)

    def mimeData(self):
        return self._mime

    def acceptProposedAction(self):
        pass


# ---------------------------------------------------------------- 素材
SRC = r"D:\AVPlayer\download\music"
srcs = []
if os.path.isdir(SRC):
    for fn in sorted(os.listdir(SRC)):
        if fn.lower().endswith((".mp3", ".m4a", ".flac")):
            srcs.append(os.path.join(SRC, fn))
print("=" * 74)
print(f"拖拽落点语义（素材 {len(srcs)} 个）")
print("=" * 74)
if len(srcs) < 3:
    print("素材不足，跳过")
    sys.exit(0)

TMP = tempfile.mkdtemp(prefix="mp_drop_")
files = []
for i, s in enumerate(srcs[:3]):
    d = os.path.join(TMP, f"drop_{i}.mp3")
    shutil.copyfile(s, d)
    files.append(d)
txt = os.path.join(TMP, "不是音频.txt")
with open(txt, "w", encoding="utf-8") as f:
    f.write("x" * 10)

player = MP.MusicPlayerApp(app)
player.show()
app.processEvents()
pw, lw, pl, eng = player.player_win, player.list_win, player.playlist, player.engine

# 记录 engine.play_index 调用
played = []
_real_pi = eng.play_index


def _spy_pi(idx):
    played.append(idx)
    return _real_pi(idx)


eng.play_index = _spy_pi


def reset():
    pl.clear_audio()
    played.clear()
    app.processEvents()


def cur_src():
    return os.path.normcase(os.path.normpath(
        eng._audio_player.source().toLocalFile() or ""))


# ---------------------------------------------------------------- A 主窗
print("\n[A] 拖到主窗口 = 加入列表 + 立刻播放", flush=True)
reset()
pw.dropEvent(_DropEvent([files[0]]))
app.processEvents()
ck(len(pl) == 1, f"A1. 歌已加入列表（{len(pl)} 首）")
ck(bool(played), f"A2. 立刻起播（play_index 调用 {played}）")
ck(pl.current_audio is not None
   and os.path.normcase(pl.current_audio.file_path) == os.path.normcase(files[0]),
   "A3. 当前曲 = 拖进来的那首")
ck(cur_src() == os.path.normcase(os.path.normpath(files[0])),
   f"A4. 播放器源已切到它（{os.path.basename(cur_src())}）")
ck(lw.list.count() == 1, f"A5. 列表窗口同步（{lw.list.count()} 行）")

print("\n[A2] 多首一起拖：播新加入的第一首", flush=True)
reset()
pl.add_files([files[0]])
played.clear()
app.processEvents()
pw.dropEvent(_DropEvent([files[1], files[2]]))
app.processEvents()
ck(len(pl) == 3, f"A6. 三首都进列表（{len(pl)}）")
ck(played == [1], f"A7. 播的是新加的第一首（下标 1，实际 {played}）")
ck(os.path.basename(cur_src()) == os.path.basename(files[1]),
   f"A8. 播放器源 = 第 2 首（{os.path.basename(cur_src())}）")

print("\n[A3] 重复拖入：不重复入列、也不起播", flush=True)
reset()
pl.add_files([files[0]])
played.clear()
app.processEvents()
pw.dropEvent(_DropEvent([files[0]]))
app.processEvents()
ck(len(pl) == 1, f"A9. 没有重复加入（{len(pl)} 首）")
ck(played == [], f"A10. 也没有起播（{played}）")

print("\n[A4] 非音频文件被过滤", flush=True)
reset()
pw.dropEvent(_DropEvent([txt]))
app.processEvents()
ck(len(pl) == 0, f"A11. .txt 没被加入（{len(pl)}）")
ck(played == [], "A12. 也没起播")

print("\n[A5] 混合拖入：只取音频部分", flush=True)
reset()
pw.dropEvent(_DropEvent([txt, files[0]]))
app.processEvents()
ck(len(pl) == 1, f"A13. 只有音频进了列表（{len(pl)}）")
ck(bool(played), "A14. 并起播")

# ---------------------------------------------------------------- B 列表窗
print("\n[B] 拖到列表窗 = 只加入列表，不起播", flush=True)
reset()
pl.add_files([files[0]])
played.clear()
app.processEvents()
before_idx = pl.current_audio_index
lw.dropEvent(_DropEvent([files[1]]))
app.processEvents()
ck(len(pl) == 2, f"B1. 歌进了列表（{len(pl)} 首）")
ck(played == [], f"B2. **没有**起播（{played}）")
ck(pl.current_audio_index == before_idx,
   f"B3. 当前曲没被抢走（{pl.current_audio_index} == {before_idx}）")
ck(lw.list.count() == 2, f"B4. 列表窗口同步（{lw.list.count()}）")

print("\n[B2] 空列表时拖到列表窗：同样不起播", flush=True)
reset()
lw.dropEvent(_DropEvent([files[0]]))
app.processEvents()
ck(len(pl) == 1, f"B5. 已入列（{len(pl)}）")
ck(played == [], f"B6. 没有起播（{played}）")

print("\n[B3] 本地列表「添加」按钮走的是同一条「只加入」路径"
      "（§8.168 起播放器窗那个「添加音乐」文字按钮已删除，"
      "加歌入口由本地列表「+」/拖放承担）", flush=True)
reset()
lw.request_add_files.emit([files[0]])
app.processEvents()
ck(len(pl) == 1, f"B7. 入列成功（{len(pl)}）")
ck(played == [], f"B8. 没有起播（{played}）")

# ---------------------------------------------------------------- C 两个入口不混淆
print("\n[C] 两个入口的信号是分开的", flush=True)
ck(pw.request_add_play_files is not None and pw.request_add_files is not None,
   "C1. 主窗有「只加入」与「加入并播放」两个信号")
got = []
pw.request_add_play_files.connect(lambda ps: got.append(("play", list(ps))))
pw.request_add_files.connect(lambda ps: got.append(("add", list(ps))))
reset()
pw.dropEvent(_DropEvent([files[0]]))
app.processEvents()
ck(any(k == "play" for k, _ in got),
   f"C2. 主窗拖放发的是「加入并播放」（{got}）")

player.quit()
app.processEvents()

print()
print("=" * 74)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
