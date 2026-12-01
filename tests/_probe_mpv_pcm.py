# -*- coding: utf-8 -*-
r"""§8.164 频谱 PCM 通路：**`--ao` 能不能同时用多个驱动**（决定性实验）。

## 为什么要问这个

频谱要的是**解码后的逐样本 PCM**。Qt 后端靠 `QAudioBufferOutput` 白拿；libmpv 的客户端 API
**没有** PCM 回调（已按符号**枚举**证实：`libmpv-2.dll` 里 60 个 `mpv_*` 导出里只有
`mpv_render_context_*`，没有任何 audio/pcm 相关）。所以只能走 `--ao=pcm` 写文件/管道。

社区对照（本实验的动机）：
  · `mpv_audio_kit`（Flutter，**libmpv v0.41.0**，和我们是同一个版本）文档里有
    「13.3 Raw PCM stream」「13.4 Per-filter PCM taps」和「**7.7 Untimed null output**」——
    说明生产实现确实存在，而且它是用 **AO 组合**做的。
  · 反面对照 `minpawtui`：ffmpeg+ffplay 才有 real FFT，**mpv 后端只能做 synthetic**；
    因为它"自己拥有解码"。

## 前几轮已经量出来的（详见文档 §8.164.6）

  1. `ao=pcm` **单独**用是 untimed 的：读端全力读时它 **3.1s 内读完 19.09MB**、
     `time-pos` 一路冲到文件末尾（≈43× 实时），且**根本不往声卡送音**。
  2. `audio-params` / `audio-out-params` 当字符串读**全是空串** ⇒ 抽头只能钉死格式与速率。
  3. **死锁铁律**：`ao=pcm` 实例的管道**只要没被持续排空**，它上面任何阻塞型 API
     （第一个是 `get_string("ao")`）就会**永久挂起** ⇒ 读端**必须一直排空**。
  4. 判断"AO 真的在跑"要看 **`current-ao`**；`ao` 只是**配置值**（我先前拿它当证据是错的）。

## 本实验要回答的三件事

  [A] `ao=pcm,wasapi` —— **多 AO 同时**？有声 + 有 PCM + 位置按实时？  ← 若成立，最省事
  [B] `ao=pcm,null` + `--ao-null-untimed=no` —— 用 **timed 的 null 配速**、只导出不出声？
  [C] `ao=pcm` 单独（对照，预期跑飞）

判定标准：**位置倍速 ≈ 1.0**（按实时）+ **字节率 ≈ 采样率×4**（mono f32 44.1k ⇒ 176.4 KB/s）。

用法：
    set TX_LIBMPV=<仓库根>\bin\libmpv-2.dll         （可省）
    set TX_SAMPLE=D:\path\to\song.flac              （可省）
"""
import ctypes
import ctypes.wintypes as wt
import os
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

from core.mpv_engine import _MpvLib  # noqa: E402

PASS, FAIL = [], []
RUN_TAG = os.getpid()
RATE, BPS = 44100, 4                      # 抽头固定 mono/f32 ⇒ 每秒字节 = RATE*BPS
EXPECT_BPS = RATE * BPS


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


# ================================================================ 命名管道服务端（ctypes）
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateNamedPipeW.restype = wt.HANDLE
_k32.CreateNamedPipeW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.DWORD,
                                  wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_void_p]
_k32.ConnectNamedPipe.argtypes = [wt.HANDLE, ctypes.c_void_p]
_k32.ReadFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                          ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
_k32.PeekNamedPipe.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                               ctypes.c_void_p, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
_k32.CloseHandle.argtypes = [wt.HANDLE]
_PIPE_ACCESS_INBOUND, _PIPE_TYPE_BYTE, _CHUNK = 0x1, 0x0, 64 * 1024


class PipeServer(threading.Thread):
    """`\\\\.\\pipe\\<name>` 服务端，**线程持续排空**（铁律：不能让它写满，否则 mpv 死锁）。"""

    def __init__(self, name, buf_size=4 << 20):
        super().__init__(daemon=True)
        self.pipe_name = r"\\.\pipe\%s" % name
        self.buf_size = buf_size
        self.total = 0
        self.connected = threading.Event()
        self.stop_flag = threading.Event()
        self.err = ""
        self.h = None

    def run(self):
        try:
            self.h = _k32.CreateNamedPipeW(self.pipe_name, _PIPE_ACCESS_INBOUND,
                                           _PIPE_TYPE_BYTE, 1,
                                           self.buf_size, self.buf_size, 0, None)
            if not self.h or self.h == ctypes.c_void_p(-1).value:
                self.err = "CreateNamedPipeW err=%d" % ctypes.get_last_error()
                return
            _k32.ConnectNamedPipe(self.h, None)
            self.connected.set()
            buf = ctypes.create_string_buffer(_CHUNK)
            got = wt.DWORD(0)
            while not self.stop_flag.is_set():
                ok = _k32.ReadFile(self.h, buf, _CHUNK, ctypes.byref(got), None)
                if not ok or got.value == 0:
                    break
                self.total += got.value
        except Exception as e:  # noqa: BLE001
            self.err = repr(e)

    def close(self):
        self.stop_flag.set()
        try:
            if self.h:
                _k32.CloseHandle(self.h)
        except Exception:  # noqa: BLE001
            pass


def find_sample():
    env = os.environ.get("TX_SAMPLE")
    if env and os.path.isfile(env):
        return env
    for r in (os.path.join(ROOT, "download"), os.path.join(ROOT, "lx_audio_cache")):
        for dp, _dn, fns in os.walk(r):
            for fn in sorted(fns):
                if fn.lower().endswith(config.AUDIO_EXTENSIONS):
                    return os.path.join(dp, fn)
    return ""


# ================================================================ 一个案例的跑法
def run_case(tag, label, ao_value, extra_opts, sample, secs=4.0):
    """跑一个 AO 组合，返回统计 dict。**读端全程持续排空**（见铁律）。"""
    print()
    print("=== [%s] %s ===" % (tag, label))
    note("ao=%r  extra=%r" % (ao_value, extra_opts or {}))
    srv = PipeServer("tx_ao_%s_%d" % (tag, RUN_TAG))
    srv.start()
    time.sleep(0.2)
    lib = _MpvLib.spawn(os.environ.get("TX_LIBMPV") or config.find_mpv_dll())
    opts = {"config": "no", "terminal": "no", "msg-level": "all=info",
            "vid": "no", "vo": "null", "idle": "yes", "keep-open": "no",
            "ao": ao_value, "ao-pcm-file": srv.pipe_name,
            # ⚠ 这里**刻意和第一轮成功那次保持一致**（只有 f32，不带 channels/samplerate）：
            #   本轮的第一目的其实是"诊断环境"，见 [C]。
            "audio-format": "f32"}
    opts.update(extra_opts or {})
    h = lib.create(opts)
    if not h:
        note("建实例失败")
        srv.close()
        return None
    lib.h = h
    lib.dll.mpv_request_log_messages(h, b"info")

    def drain_log(limit=6):
        out = []
        for _ in range(500):
            eid, _e, data = lib.wait_event(0.0)
            if eid == 0:
                break
            if eid == 2 and data:
                from core.mpv_engine import _mpv_event_log_message
                try:
                    m = _mpv_event_log_message.from_address(data)
                    out.append("%s: %s" % ((m.level or b"?").decode(),
                                           (m.text or b"").decode("utf-8", "replace").strip()))
                except Exception:  # noqa: BLE001
                    pass
        return out[:limit]

    lib.cmd("loadfile", sample, "replace")
    lib.set_str("pause", "no")
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 4.0 and not srv.connected.is_set():
        time.sleep(0.05)
    connected = srv.connected.is_set()
    # 等位置真的开始走（最多 4s）
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 4.0 and lib.get_double("time-pos") <= 0.2:
        time.sleep(0.05)
    # 稳定 0.5s 再开始量（让 AO/管道建起来）
    time.sleep(0.5)

    b0, p0 = srv.total, lib.get_double("time-pos")
    w0 = time.perf_counter()
    time.sleep(secs)
    dt = time.perf_counter() - w0
    b1, p1 = srv.total, lib.get_double("time-pos")
    cur_ao = lib.get_string("current-ao")
    logs = drain_log()

    got_bytes = b1 - b0
    rate = got_bytes / dt if dt else 0.0
    pos_rate = (p1 - p0) / dt if dt else 0.0
    note("current-ao = %r   （='跑着的 AO'；ao 属性只是配置值）" % cur_ao)
    note("墙钟 %.2fs：位置 %.3f→%.3f（**倍速 %.2fx**）  读到 %.2f MB（%.1f KB/s，理论 %.1f）"
         % (dt, p0, p1, pos_rate, got_bytes / 1048576.0, rate / 1024, EXPECT_BPS / 1024))
    if logs:
        note("mpv 日志：%s" % " | ".join(logs))
    if not connected:
        note("⚠ mpv 没连上管道（ao 可能没起来）")

    # 收尾：**先断管再停**（否则 AO 线程钉死 ⇒ stop 死锁）
    srv.close()
    time.sleep(0.3)
    lib.cmd("stop")
    time.sleep(0.2)
    lib.terminate(h)
    return {"cur_ao": cur_ao, "rate": rate, "pos_rate": pos_rate,
            "bytes": got_bytes, "connected": connected}


dll = os.environ.get("TX_LIBMPV") or config.find_mpv_dll()
sample = find_sample()
print("[0] 前置检查")
ck(bool(dll), "libmpv-2.dll = %s" % dll)
ck(bool(sample), "音频样本 = %s" % sample)
if not (dll and sample):
    sys.exit(0)

# ================================================================ 三组对照
ra = run_case("A", "多 AO 同时：pcm 导出 + wasapi 放音", "pcm,wasapi", None, sample)
rb = run_case("B", "timed null 配速 + pcm 导出（社区线索：7.7）", "pcm,null",
              {"ao-null-untimed": "no"}, sample)
rc = run_case("C", "★ 诊断：原样复刻第一轮**能跑飞**的配置（ao=pcm 单独）", "pcm", None, sample)

# ================================================================ 结论判定
print()
print("[结论]")
for tag, r, want_audio in (("A", ra, True), ("B", rb, False), ("C", rc, False)):
    if not r:
        note("%s: 没跑成" % tag)
        continue
    paced = abs(r["pos_rate"] - 1.0) < 0.35
    flowing = r["bytes"] > 100000          # 用绝对字节数判（输出可能是立体声，别拿字节率硬比）
    note("%s: current-ao=%-14r 倍速=%.2fx 读到 %.2f MB  %s"
         % (tag, r["cur_ao"], r["pos_rate"], r["bytes"] / 1048576.0,
            "⇒ 可按实时导出 PCM" if (paced and flowing) else "⇒ 不成立"))

if ra:
    ck("wasapi" in (ra["cur_ao"] or ""), "[A] `ao=pcm,wasapi` 真跑起了 wasapi（有声音）")
    ck(abs(ra["pos_rate"] - 1.0) < 0.35, "[A] 位置按实时（倍速 %.2fx）—— 被 wasapi 配速住了" % ra["pos_rate"])
    ck(ra["bytes"] > 100000, "[A] 同时**也在导出 PCM**（%.2f MB）" % (ra["bytes"] / 1048576.0))
if rb:
    ck(abs(rb["pos_rate"] - 1.0) < 0.35,
       "[B] `pcm,null`+`null-untimed=no` 位置按实时（倍速 %.2fx）" % rb["pos_rate"])
    ck(rb["bytes"] > 100000, "[B] 同时导出 PCM（%.2f MB）" % (rb["bytes"] / 1048576.0))

print("\n========== 结果：PASS %d / FAIL %d ==========" % (len(PASS), len(FAIL)))
for m in FAIL:
    print("  FAIL: %s" % m)
