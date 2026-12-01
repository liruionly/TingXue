# -*- coding: utf-8 -*-
r"""下载韧性回归（§8.223 · 柠檬音乐 P0 的四项改造）。

覆盖 P0 四项：
  [A] `.part` 断点续传：断流后 `.part` 留 200KB；用同一地址重试 → `Range` 续传、
      总字节不归零、最终落盘内容与源一致；服务器**不认 Range**（回 200）时从头重写
  [B] 原子落盘：`dest` 只有在**全部写完**后才出现（失败时不存在），成功后无 `.part`/`.key`
  [C] 假无损校验：声称 flac 但内容不是 `fLaC` 判废；真 FLAC / `ID3`+FLAC 通过；
      非无损档位不校验
  [D] 跨平台同音质补源：匹配分/音质命中判定；同平台音源用尽后换到其它平台
  [E] 下载 worker 端到端：kg 三次换源全失败（且留下 `.part`）→ 跨平台命中 wy →
      校验通过、`.part` 全部清掉

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_download_resilience.py
"""
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import config  # noqa: E402

TMP = tempfile.mkdtemp(prefix="mp_dl_res_")
config.AV_PERSIST_DIR = TMP
config.AV_CONFIG_FILE_PATH = os.path.join(TMP, "cfg.json")
config.LOG_FILE_PATH = os.path.join(TMP, "test.log")
config.UI_SHELL = True

import lx_bridge  # noqa: E402
import ui_online_music as uom  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


# ============================================================ 本地 HTTP 服务器
PAYLOAD = bytes(range(256)) * 2048          # 512KB
MODE = {"short_after": None, "ignore_range": False}
RANGES = []


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        total = len(PAYLOAD)
        rng = self.headers.get("Range") or ""
        RANGES.append(rng)
        start = 0
        if rng and not MODE["ignore_range"]:
            try:
                start = int(rng.split("=", 1)[1].split("-", 1)[0])
            except Exception:  # noqa: BLE001
                start = 0
        if start > 0:
            self.send_response(206)
            self.send_header("Content-Length", str(total - start))
            self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(total))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        body = PAYLOAD[start:]
        short = MODE["short_after"]
        if short:
            # 模拟"下到一半断网"：只吐一部分就把连接掐掉
            self.wfile.write(body[:short])
            try:
                self.wfile.flush()
            except Exception:  # noqa: BLE001
                pass
            self.close_connection = True
            try:
                self.connection.close()
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            self.wfile.write(body)
        except Exception:  # noqa: BLE001
            pass

    def log_message(self, *args):  # noqa: D401
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}/song.mp3"


def _part_of(dest):
    return dest + lx_bridge._PART_SUFFIX


def _exists(p):
    try:
        return os.path.getsize(p) > 0
    except OSError:
        return False


# ============================================================ [A] 断点续传
print("=" * 88)
print("[A] `.part` 断点续传（Range / 206 / 断流保留半成品）", flush=True)
d1 = os.path.join(TMP, "a1.mp3")
MODE["short_after"] = 200 * 1024
try:
    lx_bridge._download_to_file(URL, d1, timeout=10.0)
    ck(False, "A1. 断流时应抛 BridgeError（这次居然成功返回）")
except lx_bridge.BridgeError as e:
    part = _part_of(d1)
    ck(_exists(part), "A1. 断流后**保留了半成品** `.part`",
       f"part={os.path.getsize(part) if _exists(part) else 0}")
    ck(os.path.getsize(part) == 200 * 1024, "A2. `.part` 正好是已收到的字节数（不归零）",
       f"实际 {os.path.getsize(part) if _exists(part) else 0}")
    ck(not os.path.exists(d1), "A3. 失败时目标文件**不存在**（原子落盘）")
    ck(getattr(e, "part_path", "") == part, "A4. 半成品路径挂在异常上（供调用方清理）",
       str(getattr(e, "part_path", "")))
    print(f"        （断流报错：{str(e)[:70]}）", flush=True)

MODE["short_after"] = None
RANGES.clear()
n = lx_bridge._download_to_file(URL, d1, timeout=10.0)
ck(n == len(PAYLOAD), "A5. 同址重试后下满整文件", f"{n}/{len(PAYLOAD)}")
ck(RANGES and RANGES[0].startswith("bytes=204800-"),
   "A6. 重试确实用了 `Range: bytes=204800-` 续传（而非从头下）", str(RANGES[:1]))
ck(open(d1, "rb").read() == PAYLOAD, "A7. 续传拼接后内容与源逐字节一致")
ck(not os.path.exists(_part_of(d1)), "A8. 成功后 `.part` 已消失")
ck(not os.path.exists(_part_of(d1) + ".key"), "A9. 成功后指纹文件也已删除")

# 服务器不认 Range（回 200 整包）→ 必须从头重写，不能把整包追加到半成品后面
d2 = os.path.join(TMP, "a2.mp3")
with open(_part_of(d2), "wb") as f:
    f.write(PAYLOAD[:100 * 1024])
with open(_part_of(d2) + ".key", "w", encoding="utf-8") as f:
    f.write(lx_bridge._part_key(URL))
MODE["ignore_range"] = True
RANGES.clear()
n = lx_bridge._download_to_file(URL, d2, timeout=10.0)
ck(n == len(PAYLOAD), "A10. 服务器忽略 Range 时按整包长度落盘", f"{n}/{len(PAYLOAD)}")
ck(open(d2, "rb").read() == PAYLOAD, "A11. 忽略 Range 时内容正确（没有把整包追加在半成品后）")
ck(not os.path.exists(_part_of(d2)), "A12. 该路径成功后同样无 `.part`")
MODE["ignore_range"] = False

# ============================================================ [B] 原子落盘
print("=" * 88)
print("[B] 原子落盘（成功前 dest 不存在）", flush=True)
d3 = os.path.join(TMP, "b1.mp3")
lx_bridge._download_to_file(URL, d3, timeout=10.0)
ck(os.path.exists(d3) and open(d3, "rb").read() == PAYLOAD, "B1. 正常下载落盘完整")
ck(not os.path.exists(_part_of(d3)), "B2. 正常下载后无 `.part` 残留")

# ============================================================ [C] 假无损校验
print("=" * 88)
print("[C] 假无损校验（assert_lossless_file）", flush=True)
FLAC_OK = os.path.join(TMP, "real.flac")
with open(FLAC_OK, "wb") as f:
    f.write(b"fLaC" + b"\x00" * 4096)
ID3_FLAC = os.path.join(TMP, "id3.flac")
with open(ID3_FLAC, "wb") as f:
    f.write(b"ID3\x03\x00\x00" + b"\x00\x00\x00\x14" + b"\x00" * 20 + b"fLaC" + b"\x00" * 4096)
FAKE_FLAC = os.path.join(TMP, "fake.flac")
with open(FAKE_FLAC, "wb") as f:
    f.write(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb" + b"\x00" * 4096)

ck(lx_bridge.assert_lossless_file(FLAC_OK, "flac"), "C1. 真 `fLaC` 文件通过")
ck(lx_bridge.assert_lossless_file(ID3_FLAC, "flac24bit"), "C2. `ID3v2` 前缀 + `fLaC` 也能识别（跳过 syncsafe 长度）")
try:
    lx_bridge.assert_lossless_file(FAKE_FLAC, "hires")
    ck(False, "C3. 伪装 flac 的 mp3 应被判废（这次却通过了）")
except lx_bridge.BridgeError as e:
    ck("FLAC" in str(e), "C3. 伪装 flac 的 mp3 判废并说明原因", str(e)[:60])
ck(lx_bridge.assert_lossless_file(FAKE_FLAC, "320k"), "C4. 非无损档位不做内容校验（诚实降级不该被误判）")
ck(lx_bridge.assert_lossless_file(FAKE_FLAC, ""), "C5. 未指定音质时不做校验")

# ---- _check_downloaded 接线（时长探针打桩，避免依赖 ffmpeg）
uom._probe_audio_duration = lambda p: 180.0
# §8.224：无损档还会额外"真解码 2 秒"；本探针用的是假文件，这里打桩放行
# （真解码判据由 `_probe_download_upgrade.py` 的 [D] 组单独验证）
uom._decode_audio_ok = lambda p: True
big_fake = os.path.join(TMP, "big_fake.flac")
with open(big_fake, "wb") as f:
    f.write(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb" + b"\x00" * (128 * 1024))
ok, actual, why = uom._check_downloaded(big_fake, 180000, "flac")
ck(not ok and actual == 0.0 and "FLAC" in why,
   "C6. `_check_downloaded` 把假无损归成**坏文件**（actual=0 → 删除+换源）", f"{ok}/{actual}/{why[:40]}")
ok, actual, why = uom._check_downloaded(big_fake, 180000, "320k")
ck(ok and actual == 180.0, "C7. 同一文件在 320k 档位不判假无损（只按时长校验）")

# ============================================================ [D] 跨平台匹配
print("=" * 88)
print("[D] 跨平台同音质补源：匹配规则", flush=True)
ck(uom._track_match_score("晴天", "周杰伦", "晴天", "周杰伦") == 140, "D1. 曲名/歌手完全一致 = 140 分")
ck(uom._track_match_score("晴天（Live）", "周杰伦", "晴天", "周杰伦") == 140,
   "D2. 规范化去掉（Live）后仍判同一首")
ck(uom._track_match_score("晴天", "别人", "晴天", "周杰伦") == 105, "D3. 曲名一致但歌手不同 = 105 分（仍 ≥60）")
ck(uom._track_match_score("下雨", "周杰伦", "晴天", "周杰伦") == 0, "D4. 曲名不符 = 0 分")
ck(uom._song_has_quality({"qualitys": ["128k"]}, "flac") is False,
   "D5. 只声明 128k 的候选不算「同音质」")
ck(uom._song_has_quality({"qualitys": ["128k", "320k", "flac"]}, "flac") is True,
   "D6. 声明了 flac 的候选算同音质")
ck(uom._song_has_quality({"qualitys": ["128k"]}, "") is True, "D7. 未指定音质时任何候选都可")

FAKE_ROWS = {
    "wy": [{"platform": "wy", "id": "999", "name": "晴天", "artist": "周杰伦",
            "qualitys": ["128k", "320k", "flac"], "duration": 200000,
            "extra": {"album_id": "wy-album"}}],
    "kw": [{"platform": "kw", "id": "888", "name": "晴天", "artist": "周杰伦",
            "qualitys": ["128k"], "duration": 200000}],
}


def _fake_search(platform, keyword="", limit=20, page=1, port=0):
    return FAKE_ROWS.get(platform, [])


_orig_search = lx_bridge.search
lx_bridge.search = _fake_search
hit = uom._find_cross_platform_song("晴天", "周杰伦", "flac", {"kg"})
ck(bool(hit) and hit.get("platform") == "wy" and hit.get("id") == "999",
   "D8. 按平台顺序命中有 flac 的平台（跳过只有 128k 的 kw）", str(hit and hit.get("platform")))
hit = uom._find_cross_platform_song("晴天", "周杰伦", "flac", {"kg", "wy"})
ck(hit is None, "D9. 其它平台都没声明 flac → 不补源（不乱降音质）", str(hit))
hit = uom._find_cross_platform_song("下雨", "周杰伦", "flac", {"kg", "wy"})
ck(hit is None, "D10. 曲名不匹配 → 不采用（防同名不同曲）", str(hit))
lx_bridge.search = _orig_search

# ============================================================ [E] worker 端到端
print("=" * 88)
print("[E] 下载 worker：同平台换尽 → 跨平台补源（含 `.part` 清理）", flush=True)
OUT = os.path.join(TMP, "out")
os.makedirs(OUT, exist_ok=True)
CALLS = {"resolve": [], "download": []}
_orig_resolve = lx_bridge.resolve_url
_orig_download = lx_bridge.download_audio


def _fake_resolve(platform, sid, quality="", name="", album_id=None, exclude=None, refresh=False, port=0):
    CALLS["resolve"].append((platform, sid, quality))
    if platform == "kg":
        return {"url": "http://cdn.example/kg.mp3", "viaSource": "src_kg", "quality": "128k"}
    return {"url": "http://cdn.example/wy.flac", "viaSource": "src_wy", "quality": "flac"}


def _fake_download(url, title="", artist="", download_dir=None, filename=None, port=0,
                   on_progress=None, cancel_event=None):
    CALLS["download"].append(url)
    if "kg.mp3" in url:
        # 模拟"下到一半就断网"：留下一个 `.part` 再抛错（worker 应在整轮结束后清掉）
        part = os.path.join(download_dir, "晴天.part")
        with open(part, "wb") as f:
            f.write(b"\x00" * 1000)
        with open(part + ".key", "w", encoding="utf-8") as f:
            f.write("k")
        e = lx_bridge.BridgeError("下载失败: 模拟网络中断")
        e.part_path = part
        raise e
    p = os.path.join(download_dir, "晴天.flac")
    with open(p, "wb") as f:
        f.write(b"fLaC" + b"\x00" * (128 * 1024))
    return p


lx_bridge.resolve_url = _fake_resolve
lx_bridge.download_audio = _fake_download
lx_bridge.search = _fake_search

CAP = {}


def _on_dl(token, res):
    CAP["r"] = res


uom._EMITTER.download_done.connect(_on_dl)
w = uom._SimpleWorker(1, "download", platform="kg", id="123", name="晴天", artist="周杰伦",
                      quality="flac", download_dir=OUT, duration=180000,
                      with_lyric=False, with_pic=False, cover="", filename="晴天.flac")
w.run()
res = CAP.get("r")
ck(isinstance(res, dict), "E1. worker 返回结果字典", repr(res)[:80])
if isinstance(res, dict):
    ck(res.get("verify", {}).get("ok") is True, "E2. 跨平台补源后校验通过",
       str(res.get("verify", {}).get("notes", [])[-2:]))
    ck(res.get("path") == os.path.join(OUT, "晴天.flac"), "E3. 落盘到下载目录", res.get("path", ""))
    ck(res.get("quality") == "flac", "E4. 实际音质是跨平台命中的 flac", str(res.get("quality")))
    notes = " ".join(res.get("verify", {}).get("notes") or [])
    ck("跨平台同音质补源" in notes, "E5. 过程记录里写明跨平台补源", notes[:80])
    ck(res.get("verify", {}).get("attempts") == 4, "E6. 换源次数连续累计（3 次同平台 + 1 次跨平台）",
       str(res.get("verify", {}).get("attempts")))
ck([p for p in os.listdir(OUT) if p.endswith(".part")] == [], "E7. 下载目录无 `.part` 残留",
   str(os.listdir(OUT)))
ck([p for p in os.listdir(OUT) if p.endswith(".key")] == [], "E8. 下载目录无 `.part.key` 残留",
   str(os.listdir(OUT)))
ck([c[0] for c in CALLS["resolve"]].count("kg") == 3 and "wy" in [c[0] for c in CALLS["resolve"]],
   "E9. 先在同平台换 3 路，再切到其它平台",
   str([c[0] for c in CALLS["resolve"]]))

lx_bridge.resolve_url = _orig_resolve
lx_bridge.download_audio = _orig_download
lx_bridge.search = _orig_search
srv.shutdown()

print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}", flush=True)
for f in FAIL:
    print("  ✗ " + f, flush=True)
print("（临时目录：" + TMP + "）", flush=True)
sys.exit(0 if not FAIL else 1)
