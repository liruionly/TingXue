# -*- coding: utf-8 -*-
r"""§8.164：**mpv 的 PCM 抽头属性**在本机这份自编 libmpv 里到底有没有。

## 依据（社区源码 `ales-drnz/mpv_audio_kit`，libmpv v0.41.0）

  · `lib/src/dsp/spectrum_pipeline.dart:128`
        `await _asyncGet('pcm-tap-frame', MpvFormat.mpvFormatNode);`
  · `lib/src/dsp/filter_tap_pipeline.dart:164`
        `await _asyncGet('audio-tap-frames', MpvFormat.mpvFormatNode);`
    文档：`Backed by the 'audio-tap-frames' and 'analyzer-taps' properties`
  · `lib/src/models/fft_frame.dart:63`：时间戳来自 `pts_ns` on the `pcm-tap-frame`

**关键结论**：这条路**不用 `ao=pcm`、不用管道、不用第二实例** —— 就是**读一个属性**，
和轮询 `time-pos` 是同一套机制。所以前面几轮（untimed 跑飞 / 管道死锁）**全是走错了路**。

## 本探针只回答一个问题

**本机 `bin\libmpv-2.dll`（v0.41.0-dev-g876ba7b28，2026-09-07 自编）里有没有这些属性？**

判据：`mpv_get_property` 对**不存在的属性**返回 `MPV_ERROR_PROPERTY_NOT_FOUND (-8)`。
所以拿几个"肯定存在"和"肯定不存在"的属性做对照，就能定性。

顺便把 node 的真实结构打出来（`format` + 顶层键名），为下一步写抽头模块做准备。
"""
import ctypes
import ctypes.wintypes as wt  # noqa: F401
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

from core.mpv_engine import _MpvLib  # noqa: E402

FMT_STRING, FMT_INT64, FMT_DOUBLE, FMT_NODE = 1, 4, 5, 6
FMT_NODE_ARRAY, FMT_NODE_MAP, FMT_BYTE_ARRAY = 7, 8, 9
ERR_NOT_FOUND = -8

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


class _u(ctypes.Union):
    _fields_ = [("string", ctypes.c_char_p), ("flag", ctypes.c_int),
                ("int64", ctypes.c_int64), ("double_", ctypes.c_double),
                ("list", ctypes.c_void_p), ("ba", ctypes.c_void_p)]


class _node(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("u", _u), ("format", ctypes.c_int)]


class _node_list(ctypes.Structure):
    _fields_ = [("num", ctypes.c_int), ("values", ctypes.POINTER(_node)),
                ("keys", ctypes.POINTER(ctypes.c_char_p))]


class _byte_array(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("size", ctypes.c_size_t)]


_FMT_NAME = {0: "NONE", 1: "STRING", 2: "OSD_STRING", 3: "FLAG", 4: "INT64",
             5: "DOUBLE", 6: "NODE", 7: "NODE_ARRAY", 8: "NODE_MAP", 9: "BYTE_ARRAY"}


def probe(lib, h, name):
    """返回 `(rc, rc_text, node_format, keys)`；rc == -8 表示属性不存在。"""
    n = _node()
    rc = lib.dll.mpv_get_property(h, name.encode("utf-8"), FMT_NODE, ctypes.byref(n))
    txt = lib.err(rc)
    fmt, keys = None, []
    if rc >= 0:
        fmt = int(n.format)
        if fmt == FMT_NODE_MAP and n.list:
            try:
                nl = _node_list.from_address(n.list)
                keys = [(nl.keys[i] or b"").decode("utf-8", "replace")
                        for i in range(nl.num)]
            except Exception as e:  # noqa: BLE001
                keys = ["<解析失败 %r>" % (e,)]
        elif fmt == FMT_NODE_ARRAY and n.list:
            try:
                nl = _node_list.from_address(n.list)
                keys = ["[%d]" % nl.num]
            except Exception:  # noqa: BLE001
                pass
        elif fmt == FMT_BYTE_ARRAY and n.ba:
            try:
                ba = _byte_array.from_address(n.ba)
                keys = ["<byte_array %d bytes>" % ba.size]
            except Exception:  # noqa: BLE001
                pass
    return int(rc), txt, fmt, keys


dll = os.environ.get("TX_LIBMPV") or config.find_mpv_dll()
print("[0] 前置：加载 %s" % dll)
lib = _MpvLib.spawn(dll)
ck(lib is not None, "DLL 加载成功（client api=%s）" % (lib.api_version if lib else "?"))

# `ao=null` 够用：本探针只查"属性在不在"，不需要真的出声
h = lib.create({"config": "no", "terminal": "no", "msg-level": "all=no",
                "vid": "no", "vo": "null", "idle": "yes", "ao": "null"})
ck(h is not None, "mpv 建实例成功")
if not h:
    sys.exit(1)
lib.h = h

print()
print("[1] 属性存在性（-8 = MPV_ERROR_PROPERTY_NOT_FOUND = 本版没有）")
CASES = [
    ("time-pos", "对照：肯定存在"),
    ("volume", "对照：肯定存在"),
    ("af-metadata", "对照：af 元数据（较新特性）"),
    ("pcm-tap-frame", "★ 社区用的 PCM 抽头属性"),
    ("audio-tap-frames", "★ 社区用的「逐滤镜抽头」属性"),
    ("analyzer-taps", "★ 社区用的分析器注册属性"),
    ("definitely-not-a-property-xyz", "对照：肯定不存在"),
]
results = {}
for name, why in CASES:
    rc, txt, fmt, keys = probe(lib, h, name)
    results[name] = (rc, fmt, keys)
    note("%-32s rc=%-5d %-28s fmt=%-10s %s"
         % (name, rc, "(" + (txt or "ok") + ")",
            _FMT_NAME.get(fmt, fmt), ("keys=" + str(keys)) if keys else ""))
    note("     ↳ %s" % why)

print()
print("[2] 判定")
ck(results["time-pos"][0] != ERR_NOT_FOUND, "对照成立：time-pos 存在（探针方法本身有效）")
ck(results["definitely-not-a-property-xyz"][0] == ERR_NOT_FOUND,
   "对照成立：随便编的属性返回 -8")
have_tap = results["pcm-tap-frame"][0] != ERR_NOT_FOUND
ck(have_tap, "**本版 libmpv %s `pcm-tap-frame`**"
   % ("有" if have_tap else "没有"))
if have_tap:
    note("★★ 那就意味着：不需要 ao=pcm / 不需要管道 / 不需要第二实例，")
    note("   照 `mpv_audio_kit` 的做法 30fps 读 `pcm-tap-frame` 拿 PCM 即可。")
else:
    note("→ 该属性是较新的 mpv 特性。编译环境是热的（§8.163），")
    note("   拉一下更新的 mpv master 重编一版就能有；或去 mpv 仓库确认它属于哪个提交。")

have_aft = results["audio-tap-frames"][0] != ERR_NOT_FOUND
note("顺带：audio-tap-frames %s；analyzer-taps %s；af-metadata %s"
     % ("有" if have_aft else "没有",
        "有" if results["analyzer-taps"][0] != ERR_NOT_FOUND else "没有",
        "有" if results["af-metadata"][0] != ERR_NOT_FOUND else "没有"))

lib.terminate(h)
print("\n========== 结果：PASS %d / FAIL %d ==========" % (len(PASS), len(FAIL)))
for m in FAIL:
    print("  FAIL: %s" % m)
