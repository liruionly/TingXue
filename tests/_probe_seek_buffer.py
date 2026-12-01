# -*- coding: utf-8 -*-
"""§8.310 探针：在线流"未缓冲区"的拖动保护 + 三层进度条 + 缓存进度回调。

覆盖：
  A. 引擎接口语义（`buffer_end_ms` 的 None / <0 / >=0 三种返回）；
  B. `MainShell._sync_seek_buffer` 换算 + `_on_seek_ratio` 的越界拦截；
  C. 进度条三层配色（未缓冲 / 已缓存 / 已播放）像素取样；
  D. mpv `_on_end_file` 的"假 EOF"护栏（回原位 vs 真播完）；
  E. `download_audio_to(on_progress=...)` 真的会回调（本地 HTTP，2MB）。
"""
import os
import sys
import tempfile
import threading
import time
import http.server
import socketserver

sys.path.insert(0, r"f:\MusicPlayer")
ROOT = r"f:\MusicPlayer"
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

import core.lx_bridge as lx
import core.mpv_engine as mpvmod
import ui.ui_main_shell as shellmod
import ui.ui_now_playing as npmod

app = QApplication.instance() or QApplication([])
FAILS = []
TOTAL = [0]


def ck(name, ok, detail=""):
    TOTAL[0] += 1
    print(("  [OK]  " if ok else "  [FAIL]") + " " + name + (("  " + detail) if detail else ""))
    if not ok:
        FAILS.append(name)


class _Eng:
    """假引擎：只实现主壳用到的三个方法。"""

    def __init__(self, dur, buf):
        self._dur, self._buf = dur, buf
        self.seeks = []

    def duration(self):
        return self._dur

    def buffer_end_ms(self):
        return self._buf

    def seek(self, ms):
        self.seeks.append(int(ms))


def _mk_stub():
    """拿 MainShell 的两个方法，挂到一个只有必需属性的壳上（不建整窗）。"""
    stub = shellmod.MainShell.__new__(shellmod.MainShell)
    stub._seek_line = shellmod._SeekLine()
    stub._seek_line.resize(400, shellmod._SEEK_HIT_H)
    stub._buf_ratio = None
    stub._buf_limit = None
    stub._engine = None
    return stub


print("\n[A] 引擎返回值语义 → 缓冲层/钳制")
stub = _mk_stub()
stub._engine = _Eng(200000, -1)                 # 本地 / 已整首缓存
stub._sync_seek_buffer(5000, 200000)
ck("A1 本地文件 → 整条已缓存 + 不钳制", stub._buf_ratio == 1.0 and stub._buf_limit is None,
   f"ratio={stub._buf_ratio} limit={stub._buf_limit}")

stub._engine = _Eng(200000, None)               # 在线但读不到缓冲
stub._sync_seek_buffer(5000, 200000)
ck("A2 缓冲未知 → 不画缓冲层 + 不钳制", stub._buf_ratio is None and stub._buf_limit is None)

stub._engine = _Eng(200000, 60000)              # 缓冲到 60s
stub._sync_seek_buffer(5000, 200000)
ck("A3 缓冲到 60s/200s → 0.30 + 上限 60000",
   abs((stub._buf_ratio or 0) - 0.30) < 1e-6 and stub._buf_limit == 60000,
   f"ratio={stub._buf_ratio} limit={stub._buf_limit}")

stub._engine = _Eng(0, 60000)
stub._sync_seek_buffer(0, 0)
ck("A4 时长未知 → 不画也不钳", stub._buf_ratio is None and stub._buf_limit is None)


print("\n[B] 越界 seek 拦截（用户报的 bug 本身）")
eng = _Eng(200000, 60000)
stub._engine = eng
stub._sync_seek_buffer(5000, 200000)
stub._on_seek_ratio(0.75)                       # 150s，越过 60s 缓冲
ck("B1 拖到未缓冲区 → 一次 seek 都不发", eng.seeks == [], f"seeks={eng.seeks}")
stub._on_seek_ratio(0.25)                       # 50s，已缓冲
ck("B2 拖到已缓冲区 → 正常 seek 到 50000", eng.seeks == [50000], f"seeks={eng.seeks}")

eng2 = _Eng(200000, -1)                         # 本地文件：任意位置都能拖
stub._engine = eng2
stub._sync_seek_buffer(5000, 200000)
stub._on_seek_ratio(0.9)
ck("B3 本地文件拖到 90% → 放行 180000", eng2.seeks == [180000], f"seeks={eng2.seeks}")

eng3 = _Eng(200000, 60500)                      # 上限内 0.5s 容差
stub._engine = eng3
stub._sync_seek_buffer(5000, 200000)
stub._on_seek_ratio(0.3025)                     # 60500ms，正好等于上限
ck("B4 恰好在缓冲边界 → 放行", eng3.seeks == [60500], f"seeks={eng3.seeks}")


print("\n[C] 进度条三层配色")
line = shellmod._SeekLine()
line.resize(400, shellmod._SEEK_HIT_H)
line.set_colors("#3a3a40", "#4fc3f7", buffer="#67676d")
line.set_progress(50000, 200000)                # 已播 25%
line.set_buffered(0.75)                         # 已缓存 75%
pm = line.grab()
y = line.height() - shellmod._SEEK_BOTTOM_PAD - 1     # 线所在的这一行
c_played = pm.toImage().pixelColor(40, y)
c_buf = pm.toImage().pixelColor(200, y)
c_track = pm.toImage().pixelColor(360, y)
ck("C1 已播放段 = 强调色", c_played.name() == "#4fc3f7", c_played.name())
ck("C2 已缓存段 = 缓冲色（暗色更浅）", c_buf.name() == "#67676d", c_buf.name())
ck("C3 未缓冲段 = 底槽色", c_track.name() == "#3a3a40", c_track.name())
ck("C4 三色互不相同", len({c_played.name(), c_buf.name(), c_track.name()}) == 3)

line.set_buffered(1.0)
img = line.grab().toImage()
c_full = img.pixelColor(360, y)
ck("C5 整首已缓存 → 结尾处也是缓冲色（与本地音乐一致）", c_full.name() == "#67676d", c_full.name())
line.set_buffered(None)
ck("C6 缓冲未知 → 不画中间层", line._buf is None)

npb = npmod._SeekLine()
npb.resize(400, 4)
npb.set_colors("#3a3a40", "#4fc3f7", buffer="#67676d")
npb.set_progress(50000, 200000)
npb.set_buffer(0.75)
img2 = npb.grab().toImage()
ck("C7 播放页进度条同样三层",
   img2.pixelColor(40, 1).name() == "#4fc3f7"
   and img2.pixelColor(200, 1).name() == "#67676d"
   and img2.pixelColor(360, 1).name() == "#3a3a40")


def _lum(c):
    return (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000.0


import core.theme as thememod                      # noqa: E402

c_dark = thememod.theme_colors(True)
b_dark = shellmod.MainShell._buffer_color_for(c_dark, True)
ck("C8 暗色主题：缓冲色比底槽**浅**",
   _lum(b_dark) > _lum(c_dark["border"]) + 20,
   f"{b_dark.name()} vs {c_dark['border'].name()}")
c_light = thememod.theme_colors(False)
b_light = shellmod.MainShell._buffer_color_for(c_light, False)
ck("C9 亮色主题：缓冲色比底槽**深**",
   _lum(b_light) < _lum(c_light["border"]) - 20,
   f"{b_light.name()} vs {c_light['border'].name()}")


print("\n[D] mpv 假 EOF 护栏")
class _Sig:
    def __init__(self):
        self.n = 0

    def emit(self):
        self.n += 1


def _mk_engine(probe, online=True, loop=False):
    e = mpvmod.MpvEngine.__new__(mpvmod.MpvEngine)
    e._seek_probe = probe
    e._online_playing = online
    e._online_loop = loop
    e._online_url = "http://example.invalid/a.mp3"
    e._online_title = "T"
    e._online_artist = "A"
    e._pending_seek_ms = None
    e._audio_range = None
    e.online_finished = _Sig()
    e.track_finished = _Sig()
    e.stopped = 0
    e.stop = lambda: setattr(e, "stopped", e.stopped + 1)
    e.reloaded = []
    e.play_url = lambda *a, **kw: e.reloaded.append((a, kw)) or True
    return e


e1 = _mk_engine((time.monotonic(), 30000, 200000, 150000))
e1._on_end_file(mpvmod._EF_EOF)
ck("D1 seek 后 1s 内 EOF（离结尾还远）→ 回原位重放",
   len(e1.reloaded) == 1 and e1.reloaded[0][1].get("start_ms") == 30000
   and e1.track_finished.n == 0,
   f"reloaded={e1.reloaded}")

e2 = _mk_engine((time.monotonic(), 198500, 200000, 199000))   # 离结尾只有 1.5s：真播完
e2._on_end_file(mpvmod._EF_EOF)
ck("D2 接近真结尾的 EOF → 不重放，正常收尾",
   e2.reloaded == [] and e2.track_finished.n == 1, f"reloaded={e2.reloaded}")

e4 = _mk_engine((time.monotonic(), 10000, 200000, 199000))    # 用户主动拖到末尾：真播完
e4._on_end_file(mpvmod._EF_EOF)
ck("D5 目标本身就在结尾 → 不回退（否则拖到末尾会被弹回开头）",
   e4.reloaded == [] and e4.track_finished.n == 1, f"reloaded={e4.reloaded}")

e3 = _mk_engine((time.monotonic() - 5.0, 30000, 200000, 150000))   # 5s 前的 seek：不是同一次
e3._on_end_file(mpvmod._EF_EOF)
ck("D3 超过 1s 窗口的 EOF → 不当作假 EOF", e3.reloaded == [])
ck("D4 护栏只消费一次（probe 已清空）", e1._seek_probe is None and e3._seek_probe is None)


print("\n[E] 整首缓存的进度回调")
tmp = tempfile.mkdtemp(prefix="probe_dl_")
payload = os.urandom(2 * 1024 * 1024)
src = os.path.join(tmp, "src.bin")
with open(src, "wb") as f:
    f.write(payload)


class _H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        data = open(src, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


srv = socketserver.TCPServer(("127.0.0.1", 0), _H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]
calls = []
dest = os.path.join(tmp, "out.mp3")
try:
    n = lx.download_audio_to(f"http://127.0.0.1:{port}/a.mp3", dest, min_bytes=1,
                             timeout=20.0, on_progress=lambda d, t: calls.append((d, t)))
    ck("E1 下载成功", n == len(payload) and os.path.isfile(dest), f"n={n}")
    ck("E2 进度回调至少两次且单调递增",
       len(calls) >= 2 and all(b[0] >= a[0] for a, b in zip(calls, calls[1:])),
       f"calls={len(calls)}")
    ck("E3 最后一次 done == total == 2MB",
       calls[-1][0] == len(payload) and calls[-1][1] == len(payload), str(calls[-1]))
    ck("E4 没有残留 .part", not os.path.exists(dest + ".part"))
finally:
    srv.shutdown()
    srv.server_close()

print("\n通过 %d / 失败 %d" % (TOTAL[0] - len(FAILS), len(FAILS)))
sys.exit(1 if FAILS else 0)
