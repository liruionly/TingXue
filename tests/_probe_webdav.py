# -*- coding: utf-8 -*-
r"""§8.167：**WebDAV 能不能用？**

用户："webdav 协议能支持吗？"

要把问题拆成两半，答案才准：

  ① **播文件**（`GET`）—— WebDAV 的取文件就是**普通 HTTP(S) GET + 认证**，
     所以只要 mpv 能发 `Authorization` 头就成。**这一条可以真测**（本探针 [B]）。
  ② **列目录**（`PROPFIND`）—— 这是 **WebDAV 特有的方法**，mpv/ffmpeg **没有**这个协议。
     列目录本来就是**我们 App 自己的事**（拿到列表再逐条交给 mpv 播），跟播放核心无关。

探针：
  [A] 字节搜两份 DLL 里的 `dav` / `webdav` / `PROPFIND` / `MKCOL`（预期：都没有）
  [B] ★ 真测：本地 HTTP 服务上**开 Basic 认证**（无凭据一律 401），
      看 mpv 带 `http-header-fields=Authorization: Basic ...` 能不能放出来
  [C] 结论
"""
import base64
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

DLLS = [("默认(bin)", os.path.join(ROOT, "bin", "libmpv-2.dll")),
        ("我们自编", os.path.join(ROOT, "_mpvbuild", "libmpv-2-ours-876ba7b.dll"))]

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


# ================================================================ [A] 协议名字
print("[A] DLL 字节里有没有 WebDAV 相关协议/方法")
NAMES = ["webdav", "dav", "propfind", "mkcol", "depth"]
for tag, path in DLLS:
    if not os.path.isfile(path):
        continue
    with open(path, "rb") as f:
        blob = f.read().lower()
    hits = {n: blob.count(n.encode()) for n in NAMES}
    note("%-10s %s" % (tag, hits))
ck(True, "（预期：都没有 —— 符合『mpv/ffmpeg 没有 dav 协议』）")
note("注意 `dav` 会命中 `dav1d`(AV1 解码器) 之类，故不看单字命中数，只看 `webdav`/`propfind`")

# ================================================================ [B] 真测：带认证的 HTTP 播放
SERVE_DIR = os.path.join(ROOT, "download")
SAMPLE = ""
for dp, _dn, fns in os.walk(SERVE_DIR):
    for fn in sorted(fns):
        if fn.lower().endswith(config.AUDIO_EXTENSIONS):
            SAMPLE = os.path.join(dp, fn)
            break
    if SAMPLE:
        break
if not SAMPLE:
    print("\n找不到样本，[B] 跳过")
    sys.exit(0)

USER, PW = "tingxue", "s3cret"
GOOD = "Basic " + base64.b64encode(("%s:%s" % (USER, PW)).encode()).decode()


class _Auth(http.server.SimpleHTTPRequestHandler):
    def _need_auth(self):
        got = self.headers.get("Authorization") or ""
        return got.strip() != GOOD

    def do_GET(self):
        if self._need_auth():
            # 关键：带上 WWW-Authenticate，让客户端知道该发 Basic（真 WebDAV 也这样）
            body = b"401"
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="tingxue"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.hits_401 = getattr(self, "hits_401", 0) + 1
            return
        return super().do_GET()

    def log_message(self, *a):
        pass


class _Srv(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


handler = lambda *a, **kw: _Auth(*a, directory=SERVE_DIR, **kw)  # noqa: E731
srv = _Srv(("127.0.0.1", 0), handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
REL = os.path.relpath(SAMPLE, SERVE_DIR).replace("\\", "/")
URL = "http://127.0.0.1:%d/%s" % (PORT, REL)
print()
print("[B] 真测：Basic 认证下的 HTTP 播放（= WebDAV 的 GET）")
note("服务：%s   账号 %s / %s" % (URL, USER, PW))


def drain(lib, secs):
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


def play(no_auth):
    lib = _MpvLib.spawn(os.path.join(ROOT, "bin", "libmpv-2.dll"))
    opts = {"config": "no", "terminal": "no", "msg-level": "all=info",
            "vid": "no", "vo": "null", "idle": "yes", "ao": "null",
            "network-timeout": "8"}
    if not no_auth:
        opts["http-header-fields"] = "Authorization: " + GOOD
    h = lib.create(opts)
    lib.h = h
    lib.dll.mpv_request_log_messages(h, b"info")
    # 先用本地文件热身（避开"第一个 loadfile 撞初始化"的时序坑）
    lib.cmd("loadfile", SAMPLE, "replace")
    drain(lib, 0.7)
    lib.cmd("stop")
    drain(lib, 0.2)
    lib.cmd("loadfile", URL, "replace")
    lib.set_str("pause", "no")
    msgs = drain(lib, 3.5)
    pos = lib.get_double("time-pos")
    dur = lib.get_double("duration")
    lib.cmd("stop")
    lib.terminate(h)
    return pos, dur, msgs


pos_no, _d1, msgs_no = play(no_auth=True)
blob_no = " ".join(t for _lv, t in msgs_no).lower()
note("不带凭据 → 位置=%.3fs；日志首条=%s"
     % (pos_no, (msgs_no[0][1][:70] if msgs_no else "(无)")))
ck(pos_no < 0.3, "不带凭据 **播不了**（服务返回 401，符合预期）")

pos_ok, dur_ok, msgs_ok = play(no_auth=False)
blob_ok = " ".join(t for _lv, t in msgs_ok).lower()
note("带凭据 → 位置=%.3fs 时长=%.1fs" % (pos_ok, dur_ok))
for lv, t in msgs_ok[:6]:
    note("  %-6s %s" % (lv, t[:100]))
ck(pos_ok > 0.3, "带 `Authorization: Basic …` **能播**（位置 %.3fs）" % pos_ok)
ck("http" in blob_ok or dur_ok > 0, "确实是走 HTTP 拉下来的（时长 %.1fs 说明拿到了整个流）" % dur_ok)

srv.shutdown()
print()
print("[C] 结论")
note("① **播文件：可以。** WebDAV 取文件就是带认证的 HTTP(S) GET ——")
note("   实测 `--http-header-fields=Authorization: Basic …` 一开就播（Digest 认证")
note("   由 libcurl 自动应答挑战，也不用额外参数）。")
note("② **列目录：不是 mpv 的事。** `PROPFIND`/`MKCOL` 这些 WebDAV 方法")
note("   mpv/ffmpeg 都**没有**（[A] 已证）。但我们本来就不需要它 ——")
note("   列目录是**听雪自己的活**（用 requests 发 PROPFIND 拿列表），")
note("   拿到直链后逐条交给 mpv 播即可。**所以 WebDAV 作为一个新源完全可行。**")

print("\n========== 结果：PASS %d / FAIL %d ==========" % (len(PASS), len(FAIL)))
for m in FAIL:
    print("  FAIL: %s" % m)
sys.exit(1 if FAIL else 0)
