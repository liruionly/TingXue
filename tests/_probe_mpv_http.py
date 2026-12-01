# -*- coding: utf-8 -*-
r"""§8.165 补：**从 HTTP 真的播一首**（两份 DLL 各来一遍）。

为什么要单独做这一步：`_probe_mpv_coverage.py` 的 [C] 组用"伪 URL 看错误类型"来判断协议
有没有编进去，但 `http`/`https` 在"他们那份"上**一条日志都没抓到（结果为 `?`）** ——
可能是探针时序（第一个 loadfile 撞上 mpv 初始化），也可能是真的不支持。
**http 是"换新源"最要紧的一条，不能靠猜。**

所以这里改成**真测**：本地起一个 HTTP 服务，让 mpv 去 `http://127.0.0.1:<port>/<歌>` 播，
看 `time-pos` 有没有真的往前走、`current-ao` 有没有起来、日志里有没有协议报错。

顺带把 `smb2://`（他们那份声称"原生支持 SMB2/SMB3"）也探一下。
"""
import http.server
import os
import socketserver
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

from core.mpv_engine import _MpvLib, _mpv_event_log_message  # noqa: E402

OURS = os.path.join(ROOT, "bin", "libmpv-2.dll")
THEIRS = os.path.join(ROOT, "_mpvbuild", "libmpv_ak_test.dll")

# ---------------- 本地 HTTP 服务 ----------------
SERVE_DIR = os.path.join(ROOT, "download")
SAMPLE_REL = None
for dp, _dn, fns in os.walk(SERVE_DIR):
    for fn in sorted(fns):
        if fn.lower().endswith(config.AUDIO_EXTENSIONS):
            SAMPLE_REL = os.path.relpath(os.path.join(dp, fn), SERVE_DIR).replace("\\", "/")
            break
    if SAMPLE_REL:
        break
if not SAMPLE_REL:
    print("找不到样本，退出")
    sys.exit(1)

# ★★ 把样本复制成**纯 ASCII 文件名**再服出去（第一版直接用中文名，我们那份自编 libmpv 报的
#    是 libcurl 的 "URL using bad/illegal format or missing URL"）。
#    这一步是为了把两件事分开：**"不支持 http"** 还是 **"不支持非 ASCII 路径"** ——
#    结论完全不同（前者的那份根本不能用；后者只是个可规避的坑）。
import shutil  # noqa: E402
import tempfile  # noqa: E402

_ASCII_DIR = tempfile.mkdtemp(prefix="mp_httprobe_")
_ASCII_NAME = "sample_ascii.flac"
shutil.copyfile(os.path.join(SERVE_DIR, SAMPLE_REL), os.path.join(_ASCII_DIR, _ASCII_NAME))
print("[准备] 样本原名 = %s" % SAMPLE_REL)
print("[准备] 服出去的 ASCII 副本 = %s" % _ASCII_NAME)
SERVE_DIR = _ASCII_DIR
SAMPLE_REL = _ASCII_NAME


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # 别刷屏
        pass


class _Srv(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


handler = lambda *a, **kw: _Quiet(*a, directory=SERVE_DIR, **kw)  # noqa: E731
srv = _Srv(("127.0.0.1", 0), handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = "http://127.0.0.1:%d/%s" % (PORT, SAMPLE_REL)
print("本地 HTTP 服务：%s" % URL)


def drain(lib, secs=1.0):
    msgs = []
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < secs:
        for _ in range(300):
            eid, _e, data = lib.wait_event(0.0)
            if eid == 0:
                break
            if eid == 2 and data:
                try:
                    m = _mpv_event_log_message.from_address(data)
                    msgs.append(((m.level or b"?").decode(),
                                 (m.text or b"").decode("utf-8", "replace").strip()))
                except Exception:  # noqa: BLE001
                    pass
        time.sleep(0.03)
    return msgs


def try_http(tag, path):
    print()
    print("=== [%s] %s ===" % (tag, os.path.basename(path)))
    lib = _MpvLib.spawn(path)
    h = lib.create({"config": "no", "terminal": "no", "msg-level": "all=info",
                    "vid": "no", "vo": "null", "idle": "yes", "keep-open": "no",
                    "ao": "null",           # 不出声，只看"数据能不能下来"
                    "cache": "yes", "cache-secs": "10", "network-timeout": "8"})
    if not h:
        print("  建实例失败")
        return False
    lib.h = h
    lib.dll.mpv_request_log_messages(h, b"info")
    # 先用一个本地文件"热身"，避开"第一个 loadfile 撞初始化"的时序问题
    lib.cmd("loadfile", os.path.join(SERVE_DIR, SAMPLE_REL), "replace")
    drain(lib, 0.8)
    lib.cmd("stop")
    drain(lib, 0.3)

    print("  → loadfile %s" % URL)
    lib.cmd("loadfile", URL, "replace")
    lib.set_str("pause", "no")
    msgs = drain(lib, 3.5)
    pos = lib.get_double("time-pos")
    dur = lib.get_double("duration")
    ao = lib.get_string("current-ao")
    blob = " ".join(t for _lv, t in msgs).lower()
    bad = ("protocol not found" in blob or "no protocol handler" in blob
           or "unsupported url" in blob)
    print("  位置=%.3fs 时长=%.1fs current-ao=%r  协议报错=%s" % (pos, dur, ao, bad))
    for lv, t in msgs[:8]:
        print("    %-6s %s" % (lv, t[:110]))
    ok = (not bad) and pos > 0.3
    print("  ⇒ %s" % ("**能从 HTTP 播**" if ok else "**播不起来**"))
    lib.cmd("stop")
    lib.terminate(h)
    return ok


def try_proto(tag, path, url):
    """只探协议在不在（看错误类型）"""
    lib = _MpvLib.spawn(path)
    h = lib.create({"config": "no", "terminal": "no", "msg-level": "all=info",
                    "vid": "no", "vo": "null", "idle": "yes", "ao": "null"})
    lib.h = h
    lib.dll.mpv_request_log_messages(h, b"info")
    lib.cmd("loadfile", os.path.join(SERVE_DIR, SAMPLE_REL), "replace")
    drain(lib, 0.6)
    lib.cmd("stop")
    drain(lib, 0.2)
    lib.cmd("loadfile", url, "replace")
    msgs = drain(lib, 2.5)
    blob = " ".join(t for _lv, t in msgs).lower()
    res = "没有该协议" if ("no protocol handler" in blob or "protocol not found" in blob) \
        else ("有（连接类报错）" if msgs else "?")
    lib.cmd("stop")
    lib.terminate(h)
    print("  %-8s [%s] %s" % (url.split(":")[0], tag, res))
    return res


print()
print("[1] 真播 HTTP")
ok_ours = try_http("ours", OURS)
ok_theirs = try_http("theirs", THEIRS)
print()
print("[2] 额外协议探测（smb2 / rtsp / rtmp）")
for tag, p in (("ours", OURS), ("theirs", THEIRS)):
    for url in ("smb2://127.0.0.1/x.flac", "rtsp://127.0.0.1:9/x",
                "rtmp://127.0.0.1:9/x"):
        try_proto(tag, p, url)

srv.shutdown()
print()
print("[结论] HTTP 播放：我们=%s  他们=%s" % (ok_ours, ok_theirs))
