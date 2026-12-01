# -*- coding: utf-8 -*-
r"""§8.224 三项升级回归（借鉴 fnos_music_ext 的取址/下载加固）。

覆盖：
  [A] `_reject_non_audio_response`：`text/*`、json/xml/javascript、非 identity 的
      `Content-Encoding` 判废并清掉 `.part`/`.key`；`audio/*` 与空类型放行
  [B] `_check_resume_offset`：206 的 `Content-Range` 起点必须等于本地 `.part` 长度，
      不符/缺失都要丢弃半成品（否则两个偏移的字节拼成一个"看起来完整"的坏文件）
  [C] `_download_to_file` 端到端（本地 HTTP）：`Accept-Encoding: identity`、网页/JSON/
      压缩响应判废、偏移错位判废、正常续传仍能拼回完整文件
  [D] `_next_lower_quality` + 坏档记忆：降档选择、按曲记账、6h 过期自愈、超限淘汰
  [E] 下载 worker 端到端：假无损 → 记住"这首 flac 坏了"并**立刻降一档**重试；
      同一首第二次下载直接预降档（不再撞同一堵墙）
  [F] `audio_editor.decode_ok` 真解码（`-xerror`）与 `_check_downloaded` 无损档接线

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_download_upgrade.py
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import config  # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_dl_upg_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")
config.LOG_FILE_PATH = os.path.join(TMP, "test.log")
config.UI_SHELL = True

import lx_bridge  # noqa: E402
import ui_online_music as uom  # noqa: E402
try:
    from editor import audio_editor as _ae
except ImportError:  # pragma: no cover
    import audio_editor as _ae  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


class _Resp:
    """只带 headers 的最小响应壳（`_reject_non_audio_response` 只用 headers）"""

    def __init__(self, **headers):
        self.headers = headers


def _touch(path, data=b"\x00" * 1024):
    with open(path, "wb") as f:
        f.write(data)
    return path


# ============================================================ [A] 响应类型判废
print("=" * 88)
print("[A] `_reject_non_audio_response`：网页/JSON/压缩内容不写盘", flush=True)

part = _touch(os.path.join(TMP, "a.part"))
key = _touch(os.path.join(TMP, "a.part.key"))

for ctype in ("text/html; charset=utf-8", "application/json",
              "application/xml", "application/xhtml+xml",
              "application/javascript"):
    try:
        lx_bridge._reject_non_audio_response(_Resp(**{"Content-Type": ctype}), part, key)
        ck(False, f"A. {ctype} 应判废（这次却放行了）")
    except lx_bridge.BridgeError as e:
        ck("不是音频" in str(e), f"A. {ctype} 判废并说明原因", str(e)[:60])
    ck(not os.path.exists(part) and not os.path.exists(key),
       f"A. {ctype} 判废时清掉了 `.part` 与 `.key`")
    part = _touch(part)
    key = _touch(key)

try:
    lx_bridge._reject_non_audio_response(
        _Resp(**{"Content-Type": "audio/mpeg", "Content-Encoding": "gzip"}), part, key)
    ck(False, "A6. gzip 压缩响应应判废（这次却放行了）")
except lx_bridge.BridgeError as e:
    ck("压缩" in str(e), "A6. 压缩响应判废并说明原因", str(e)[:60])
ck(not os.path.exists(part) and not os.path.exists(key), "A7. 压缩响应同样清掉半成品")

for ctype in ("audio/mpeg", "audio/x-flac", "", "application/octet-stream",
              "binary/octet-stream", "audio/mpeg; charset=binary"):
    _touch(part)
    _touch(key)
    try:
        lx_bridge._reject_non_audio_response(_Resp(**{"Content-Type": ctype}), part, key)
        ck(True, f"A8. `{ctype or '空'}` 放行（不误杀）")
    except lx_bridge.BridgeError as e:
        ck(False, f"A8. `{ctype or '空'}` 不该判废", str(e)[:60])
# identity / 无 Content-Encoding 也放行
_touch(part)
_touch(key)
try:
    lx_bridge._reject_non_audio_response(
        _Resp(**{"Content-Type": "audio/mpeg", "Content-Encoding": "identity"}), part, key)
    ck(True, "A9. `Content-Encoding: identity` 放行")
except lx_bridge.BridgeError as e:
    ck(False, "A9. identity 不该判废", str(e)[:60])

# ============================================================ [B] 续传偏移核对
print("=" * 88)
print("[B] `_check_resume_offset`：206 起点必须等于本地已下字节数", flush=True)
part = os.path.join(TMP, "b.part")
key = part + ".key"
_touch(part, b"\x00" * 1000)
_touch(key, b"k")
lx_bridge._check_resume_offset(
    _Resp(**{"Content-Range": "bytes 1000-2047/4096"}), 1000, part, key)
ck(True, "B1. 起点 1000 == 本地 1000 → 通过")
ck(os.path.exists(part), "B2. 通过时半成品保留（继续 append）")

for cr, msg in (("bytes 0-2047/4096", "B3. 起点从 0 重来（服务器没认 Range）"),
                ("bytes 900-2047/4096", "B4. 起点错位（CDN 分片对不上）"),
                ("", "B5. 缺 Content-Range（无从核对）"),
                ("bytes */4096", "B6. 416 式响应没有区间")):
    _touch(part, b"\x00" * 1000)
    _touch(key, b"k")
    try:
        lx_bridge._check_resume_offset(_Resp(**({"Content-Range": cr} if cr else {})),
                                       1000, part, key)
        ck(False, msg + " 应判废（这次却通过了）")
    except lx_bridge.BridgeError as e:
        ck("偏移不符" in str(e), msg + " 判废并说明原因", str(e)[:50])
    ck(not os.path.exists(part) and not os.path.exists(key), msg + " 判废时清掉半成品")

# ============================================================ 本地 HTTP 服务器
PAYLOAD = bytes(range(256)) * 2048          # 512KB
HEADERS_SEEN = {}
MODE = {"badrange": False}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        total = len(PAYLOAD)
        HEADERS_SEEN[self.path] = dict(self.headers)
        rng = self.headers.get("Range") or ""
        start = 0
        if rng:
            try:
                start = int(rng.split("=", 1)[1].split("-", 1)[0])
            except Exception:  # noqa: BLE001
                start = 0
        if self.path == "/html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", "64")
            self.end_headers()
            self.wfile.write(b"<html><body>need login</body></html>" + b" " * 34)
            return
        if self.path == "/json":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "40")
            self.end_headers()
            self.wfile.write(b'{"code":403,"msg":"no permission"}')
            return
        if self.path == "/gzip":
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(total))
            self.end_headers()
            self.wfile.write(PAYLOAD)
            return
        if self.path == "/badrange.mp3":
            # 明明请求了 bytes=N-，却从 0 开始给：模拟换源后 `.part` 被错位 append
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-{total - 1}/{total}")
            self.send_header("Content-Length", str(total))
            self.end_headers()
            self.wfile.write(PAYLOAD)
            return
        if self.path == "/range.mp3" and start > 0:
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
            self.send_header("Content-Length", str(total - start))
            self.end_headers()
            self.wfile.write(PAYLOAD[start:])
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(total))
        self.end_headers()
        self.wfile.write(PAYLOAD)

    def log_message(self, *args):  # noqa: D401
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"

# ============================================================ [C] 落盘端到端
print("=" * 88)
print("[C] `_download_to_file` 端到端：请求头 / 判废 / 偏移 / 续传", flush=True)
d0 = os.path.join(TMP, "c0.mp3")
lx_bridge._download_to_file(BASE + "/ok.mp3", d0, timeout=10.0)
h = HEADERS_SEEN.get("/ok.mp3") or {}
ck(str(h.get("Accept-Encoding") or "").lower() == "identity",
   "C1. 请求带 `Accept-Encoding: identity`（不要压缩内容）", str(h.get("Accept-Encoding")))
ck(open(d0, "rb").read() == PAYLOAD, "C2. 正常下载内容完整")

for path, msg in (("/html", "C3. HTML 登录页"), ("/json", "C4. JSON 错误页"),
                  ("/gzip", "C5. gzip 压缩内容")):
    d = os.path.join(TMP, "c_" + path.strip("/") + ".mp3")
    try:
        lx_bridge._download_to_file(BASE + path, d, timeout=10.0)
        ck(False, msg + " 应判废（这次却下完了）")
    except lx_bridge.BridgeError as e:
        ck("不是音频" in str(e) or "压缩" in str(e), msg + " 判废", str(e)[:50])
    ck(not os.path.exists(d) and not os.path.exists(d + ".part"),
       msg + " 没有落盘、也没留下 `.part`")

d1 = os.path.join(TMP, "c_badrange.mp3")
with open(d1 + ".part", "wb") as f:
    f.write(PAYLOAD[:100 * 1024])
with open(d1 + ".part.key", "w", encoding="utf-8") as f:
    f.write(lx_bridge._part_key(BASE + "/badrange.mp3"))
try:
    lx_bridge._download_to_file(BASE + "/badrange.mp3", d1, timeout=10.0)
    ck(False, "C6. 206 起点错位应判废（这次却拼完了）")
except lx_bridge.BridgeError as e:
    ck("偏移不符" in str(e), "C6. 206 起点错位判废（防止错位拼接）", str(e)[:60])
ck(not os.path.exists(d1) and not os.path.exists(d1 + ".part"),
   "C7. 错位时丢弃半成品，目标文件不存在")

d2 = os.path.join(TMP, "c_range.mp3")
with open(d2 + ".part", "wb") as f:
    f.write(PAYLOAD[:100 * 1024])
with open(d2 + ".part.key", "w", encoding="utf-8") as f:
    f.write(lx_bridge._part_key(BASE + "/range.mp3"))
n = lx_bridge._download_to_file(BASE + "/range.mp3", d2, timeout=10.0)
ck(n == len(PAYLOAD) and open(d2, "rb").read() == PAYLOAD,
   "C8. 起点正确的 206 正常续传、拼回完整文件", f"{n}/{len(PAYLOAD)}")
ck(str((HEADERS_SEEN.get("/range.mp3") or {}).get("Range") or "").startswith("bytes=102400-"),
   "C9. 续传请求确实带 `Range: bytes=102400-`",
   str((HEADERS_SEEN.get("/range.mp3") or {}).get("Range")))

# ============================================================ [D] 降档与坏档记忆
print("=" * 88)
print("[D] `_next_lower_quality` 与坏档记忆（6h TTL / 上限淘汰）", flush=True)
ck(uom._next_lower_quality("flac", ["128k", "320k", "flac"]) == "320k",
   "D1. flac → 下一档 320k")
ck(uom._next_lower_quality("flac24bit", ["128k", "320k", "flac", "flac24bit"]) == "flac",
   "D2. flac24bit → 下一档 flac")
ck(uom._next_lower_quality("320k", ["128k", "320k"]) == "128k", "D3. 320k → 128k")
ck(uom._next_lower_quality("128k", ["128k"]) == "", "D4. 已是最低档 → 无处可降（不降）")
ck(uom._next_lower_quality("flac", []) == "", "D5. 歌曲没声明 qualitys → 不降")
ck(uom._next_lower_quality("", ["128k", "320k", "flac"]) == "flac",
   "D6. 自动音质（cur 为空）→ 从最高档开始降")
ck(uom._next_lower_quality("flac", ["128k", "flac"]) == "128k",
   "D7. 跳过 qualitys 里不存在的中间档（没有 320k 就直接 128k）")

uom._dl_badq.clear()
ck(not uom._dl_quality_bad("kw", "777", "flac"), "D8. 未标记时不判坏")
uom._dl_mark_quality_bad("kw", "777", "flac")
ck(uom._dl_quality_bad("kw", "777", "flac"), "D9. 标记后判坏")
ck(not uom._dl_quality_bad("kw", "777", "320k"), "D10. 只记这一个档（320k 不受牵连）")
ck(not uom._dl_quality_bad("kw", "888", "flac"), "D11. 只记这一首（别的歌曲不受牵连）")
ck(not uom._dl_quality_bad("wy", "777", "flac"), "D12. 只记这个平台（跨平台副本不受牵连）")
with uom._dl_badq_lock:
    uom._dl_badq[("kw", "777")]["flac"] = time.time() - 1
ck(not uom._dl_quality_bad("kw", "777", "flac"), "D13. 过了 6 小时自动失效")
with uom._dl_badq_lock:
    ck(("kw", "777") not in uom._dl_badq, "D14. 过期条目读取时顺手清掉（表不会无限长）")

with uom._dl_badq_lock:
    uom._dl_badq.clear()
    for i in range(uom._DL_BADQ_MAX_KEYS):
        uom._dl_badq[("kw", str(10000 + i))] = {"flac": time.time() + 99999}
uom._dl_mark_quality_bad("kw", "777", "flac")
with uom._dl_badq_lock:
    size = len(uom._dl_badq)
ck(size <= uom._DL_BADQ_MAX_KEYS and uom._dl_quality_bad("kw", "777", "flac"),
   "D15. 超过上限时淘汰最旧的一批，新条目仍能记上", f"size={size}")
with uom._dl_badq_lock:
    uom._dl_badq.clear()

# ============================================================ [E] worker 端到端
print("=" * 88)
print("[E] 下载 worker：假无损 → 记住并降一档重试；下次直接预降档", flush=True)
OUT = os.path.join(TMP, "out")
os.makedirs(OUT, exist_ok=True)
CALLS = {"resolve": [], "download": []}
_orig_resolve = lx_bridge.resolve_url
_orig_download = lx_bridge.download_audio
_orig_probe = uom._probe_audio_duration
_orig_decode = uom._decode_audio_ok
# 本组用"假文件"（ID3+mp3 冒充 flac）：时长/解码都打桩，只验降档逻辑
uom._probe_audio_duration = lambda p: 180.0
uom._decode_audio_ok = lambda p: True

FAKE_FLAC = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb" + b"\x00" * (128 * 1024)


def _fake_resolve(platform, sid, quality="", name="", album_id=None,
                  exclude=None, refresh=False, port=0):
    CALLS["resolve"].append((platform, sid, quality))
    return {"url": f"http://cdn.example/{platform}-{quality}.bin",
            "viaSource": "src_" + platform, "quality": quality}


def _fake_download(url, title="", artist="", download_dir=None, filename=None, port=0):
    CALLS["download"].append(url)
    p = os.path.join(download_dir, filename or "x.flac")
    if "flac" in url:
        data = FAKE_FLAC                       # 头是 mp3，却声称 flac → 假无损
    else:
        data = b"\xff\xfb" + b"\x00" * (128 * 1024)
    with open(p, "wb") as f:
        f.write(data)
    return p


lx_bridge.resolve_url = _fake_resolve
lx_bridge.download_audio = _fake_download
CAP = {}


def _on_dl(token, res):
    CAP["r"] = res


uom._EMITTER.download_done.connect(_on_dl)

SONG = dict(platform="kw", id="777", name="晴天", artist="周杰伦",
            qualitys=["128k", "320k", "flac"], download_dir=OUT,
            duration=180000, with_lyric=False, with_pic=False, cover="",
            filename="晴天.flac")

w = uom._SimpleWorker(1, "download", quality="flac", **SONG)
w.run()
res = CAP.get("r") or {}
ck(res.get("quality") == "320k", "E1. 假无损后实际下到的是降档的 320k",
   str(res.get("quality")))
notes = " ".join(res.get("verify", {}).get("notes") or [])
ck("假无损，降档重试：flac → 320k" in notes, "E2. 过程记录写明降档（flac → 320k）",
   notes[:100])
ck([c[2] for c in CALLS["resolve"]][:2] == ["flac", "320k"],
   "E3. 取址顺序：先 flac，判废后立刻改要 320k",
   str([c[2] for c in CALLS["resolve"]][:3]))
ck(res.get("verify", {}).get("attempts") == 2,
   "E4. 降档复用同一次换源预算（只多走 1 步，没把 3 路额度吃光）",
   str(res.get("verify", {}).get("attempts")))
ck(uom._dl_quality_bad("kw", "777", "flac"),
   "E5. 记住\"这首的 flac 档坏了\"（6 小时内不再撞）")
ck(not os.path.exists(os.path.join(OUT, "晴天.flac.part")),
   "E6. 下载目录没有留下 `.part`")

# 第二次下载同一首：应**直接**预降档到 320k，连一次 flac 都不试
CALLS["resolve"].clear()
CALLS["download"].clear()
CAP.pop("r", None)
w2 = uom._SimpleWorker(2, "download", quality="flac", **SONG)
w2.run()
res2 = CAP.get("r") or {}
notes2 = " ".join(res2.get("verify", {}).get("notes") or [])
ck(res2.get("quality") == "320k", "E7. 第二次仍是 320k 成功", str(res2.get("quality")))
ck("flac" not in [c[2] for c in CALLS["resolve"]],
   "E8. 第二次**一次都没请求 flac**（坏档记忆生效）",
   str([c[2] for c in CALLS["resolve"]]))
ck("已知损坏，直接降档" in notes2, "E9. 过程记录说明是「已知损坏」预降档", notes2[:100])

lx_bridge.resolve_url = _orig_resolve
lx_bridge.download_audio = _orig_download
uom._probe_audio_duration = _orig_probe
uom._decode_audio_ok = _orig_decode
with uom._dl_badq_lock:
    uom._dl_badq.clear()

# ============================================================ [F] 真解码校验
print("=" * 88)
print("[F] `decode_ok` 真解码（`-xerror`）与 `_check_downloaded` 无损档接线", flush=True)
FULL = os.path.join(TMP, "full.flac")
gen = subprocess.run([_ae.ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                      "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                      "-c:a", "flac", "-y", FULL],
                     capture_output=True, text=True, timeout=60)
ck(os.path.isfile(FULL) and os.path.getsize(FULL) > 4096,
   "F1. 用随包 ffmpeg 生成了一个真 FLAC", gen.stderr[:60])
ck(_ae.decode_ok(FULL, seconds=2.0), "F2. 真 FLAC 解码通过")
ck(_ae.decode_ok(FULL, seconds=5.0), "F3. 解到整段也通过")

TRUNC = os.path.join(TMP, "trunc.flac")
with open(FULL, "rb") as f:
    head = f.read()
with open(TRUNC, "wb") as f:
    f.write(head[:30000])          # 砍掉后半：头部完整、音频流截断
ck(_ae.probe_duration(TRUNC) > 4.0,
   "F4. 截断文件仍能读出时长（所以只靠时长校验会漏）", f"{_ae.probe_duration(TRUNC)}s")
ck(not _ae.decode_ok(TRUNC, seconds=2.0),
   "F5. 真解码识别出截断（`-xerror` 让坏帧变成非零退出）")

# `_check_downloaded` 接线：无损档额外真解码；非无损档不做
uom._DL_MIN_BYTES = 4096           # 本组文件很小，临时下调（真实环境 64KB 不变）
ok, actual, why = uom._check_downloaded(FULL, 5000, "flac")
ck(ok and abs(actual - 5.0) < 0.5, "F6. 真 FLAC 通过 `_check_downloaded`（时长也对得上）",
   f"{ok}/{actual}/{why[:30]}")
ok, actual, why = uom._check_downloaded(TRUNC, 5000, "flac")
ck(not ok and actual == 0.0 and "解码失败" in why,
   "F7. 无损档解码失败 → 归成**坏文件**（actual=0 → 删除 + 换源）", f"{ok}/{why[:40]}")
ok, actual, why = uom._check_downloaded(TRUNC, 5000, "320k")
ck(ok, "F8. 非无损档不做解码校验（不因这一条误杀；时长仍由上游校验）", f"{ok}/{why[:30]}")
ck(lx_bridge.is_lossless_quality("flac") and lx_bridge.is_lossless_quality("hires")
   and lx_bridge.is_lossless_quality("24bit") and not lx_bridge.is_lossless_quality("320k"),
   "F9. `is_lossless_quality` 只认无损档位")

srv.shutdown()

print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}", flush=True)
for f in FAIL:
    print("  ✗ " + f, flush=True)
print("（临时目录：" + TMP + "）", flush=True)
sys.exit(0 if not FAIL else 1)
