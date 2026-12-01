# -*- coding: utf-8 -*-
r"""§8.170：**音量均衡 / 起播淡入 / 流缓存落盘**（都不需要 UI）。

用户："改进体验的，比如音量均衡、起播淡入，cache-on-disk 先实施。"

  [A] config：三项的默认值与钳位；**`af` 链的拼装**（含"EQ 与淡入共存"这条关键项）
  [B] 引擎：`apply_filters` 下发的 `af` 里三样都在；`replaygain` 属性跟模式走；
      `audio-stream-silence` / `cache-on-disk` + `demuxer-cache-dir` 都设上了
  [C] 三条**一起开**时能正常播放、`af` 不被清
  [D] ★ **cache-on-disk 真生效**：判据是 `demuxer-cache-state` 的 `file-cache-bytes`
      （**不是**"缓存目录里出现文件"—— mpv 的磁盘缓存是"建好即删目录项"的临时文件）
  [E] `_probe_mpv_engine` 的"接口对等"仍绿（`apply_eq` 保留、`apply_filters` 是新增）
"""
import http.server
import os
import socketserver
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

_TMP = tempfile.mkdtemp(prefix="mp_170_")
import config  # noqa: E402

config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])
PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


def find_sample():
    for r in (os.path.join(ROOT, "download"), os.path.join(ROOT, "lx_audio_cache")):
        for dp, _dn, fns in os.walk(r):
            for fn in sorted(fns):
                if fn.lower().endswith(config.AUDIO_EXTENSIONS):
                    return os.path.join(dp, fn)
    return ""


SAMPLE = find_sample()

# ================================================================ [A] config
print("[A] config：默认值 / 钳位 / `af` 链拼装")
ck(config.NORMALIZE_DEFAULT == "off", "音量均衡默认 **off**（不悄悄改听感）")
ck(config.normalize_mode() == "off", "读回来也是 off")
ck(abs(config.fade_in_sec() - config.FADE_IN_DEFAULT) < 1e-9,
   "淡入默认 %.3fs" % config.FADE_IN_DEFAULT)
ck(config.stream_cache_on_disk() is True, "流缓存落盘默认**开**（只影响网络流）")
config.save_audio_opts(fade_in=99)
ck(config.fade_in_sec() == config.FADE_IN_MAX, "淡入超界钳到 %s" % config.FADE_IN_MAX)
config.save_audio_opts(normalize="乱填")
ck(config.normalize_mode() == "off", "乱填的模式退回 off")

# --- 链的四种组合 ---
config.save_audio_opts(normalize="off", fade_in=0.0)
ck(config.audio_chain([0] * 10, False) == "", "三样全关 → `af` 空串（不挂任何滤镜）")
config.save_audio_opts(normalize="dynamic", fade_in=0.0)
ck(config.audio_chain([0] * 10, False) == "dynaudnorm", "只开动态归一 → `dynaudnorm`")
config.save_audio_opts(fade_in=0.08)
_ch = config.audio_chain(config.EQ_PRESETS["摇滚"], True)
ck(_ch.startswith("dynaudnorm,"), "顺序：**动态归一在最前**")
ck(_ch.endswith("afade=t=in:st=0:d=0.080"), "顺序：**淡入在最后**")
ck(("f=31" in _ch) and ("f=16000" in _ch), "★ **EQ 与归一/淡入共存**（10 段全在，没被覆盖）")
ck(len(_ch.split(",")) == 1 + 10 + 1, "链上正好 12 个滤镜（1 归一 + 10 段 EQ + 1 淡入）")
config.save_audio_opts(normalize="off", fade_in=0.05)
_ch2 = config.audio_chain([0] * 10, False)
ck(_ch2 == "afade=t=in:st=0:d=0.050", "只开淡入 → 只有 `afade`")
config.save_audio_opts(normalize="replaygain", fade_in=0.0)
ck("dynaudnorm" not in config.audio_chain([0] * 10, False),
   "replaygain 模式**不进 `af`**（它走 mpv 的 `replaygain` 属性）")


# ================================================================ [B] 引擎
print()
print("[B] 引擎：三条都设上了")
from core.mpv_engine import MpvEngine  # noqa: E402
from core.playlist import Playlist  # noqa: E402

config.save_audio_opts(normalize="dynamic", fade_in=0.08)
eng = MpvEngine(Playlist())
ck(eng.eq_supported() is True, "mpv 后端")
ck(eng.apply_filters(config.EQ_PRESETS["低音增强"], True) is True, "`apply_filters` 返回 True")
_live = eng.eq_chain_now()
note("`af` = %s" % (_live[:70] + "…" if len(_live) > 70 else _live))
ck("dynaudnorm" in _live, "★ `af` 里有 **dynaudnorm**（音量均衡生效）")
ck("afade" in _live, "★ `af` 里有 **afade**（起播淡入生效）")
ck(_live.count("equalizer") == 10, "★ **10 段 EQ 也都在**（三个功能共用一条 `af`，没互相覆盖）")
ck(eng._lib.get_string("audio-stream-silence") in ("yes", "true"),
   "`audio-stream-silence=yes`（曲间不关声卡 → 去爆音）")
ck(eng._lib.get_string("cache-on-disk") in ("yes", "true"), "`cache-on-disk=yes`")
_cdir = config.stream_cache_dir()
# ⚠ 回读 `cache-dir` **不能用 `get_string("cache-dir")`** —— 实测返回空串（它是**选项**，
#   不像 `cache-on-disk` 那样有对应的属性）。跟 §8.169"回读 `af` 会转义"是同一类教训：
#   **"回读串对不对"不是可靠的判据**。改查 `opt_errors`：mpv 若拒收这个选项会记在那里。
_bad = [e[0] for e in (getattr(eng._lib, "opt_errors", None) or [])]
ck("demuxer-cache-dir" not in _bad,
   "★ `demuxer-cache-dir` **被 mpv 接受了**（选项名写 `cache-dir` 会被拒收 —— 实测抓到的）"
   "（被拒收的：%s）" % (_bad or "无"))
ck(os.path.isdir(_cdir), "缓存目录存在：%s" % _cdir)
config.save_audio_opts(normalize="replaygain")
eng.apply_filters(config.EQ_PRESETS["摇滚"], True)
ck(eng._lib.get_string("replaygain") in ("track", "yes", "1"),
   "replaygain 模式 → mpv 的 `replaygain` 属性 = %s" % eng._lib.get_string("replaygain"))
config.save_audio_opts(normalize="off")
eng.apply_filters([0] * 10, False)
ck(eng._lib.get_string("replaygain") in ("no", "", "false"),
   "off → `replaygain` 关掉")

# ================================================================ [C] 三条一起开时能播
print()
print("[C] 三条一起开：能播、`af` 不被清")
if not SAMPLE:
    note("没有样本，[C][D] 跳过")
else:
    def pump(sec):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < sec:
            app.processEvents()
            time.sleep(0.01)

    def pump_until(cond, timeout=12.0):
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout:
            app.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return False

    config.save_audio_opts(normalize="dynamic", fade_in=0.08)
    eng.apply_filters(config.EQ_PRESETS["摇滚"], True)
    ck(eng.play_file(SAMPLE), "起播")
    ck(pump_until(lambda: eng.position() > 500 and eng.is_playing()), "位置推进到 >500ms")
    p1 = eng.position()
    pump(0.7)
    ck(eng.position() > p1, "播放**继续前进**（%d → %d ms）" % (p1, eng.position()))
    ck(eng.eq_chain_now().count("equalizer") == 10, "播放中 10 段 EQ 仍在")
    ck("afade" in eng.eq_chain_now(), "播放中淡入滤镜仍在")
    eng.stop()
    pump(0.2)
engine_ok = True
eng.close()

# ================================================================ [D] cache-on-disk 真生效
print()
print("[D] ★ 流缓存落盘**真生效**（判据：`demuxer-cache-state` 里的 `file-cache-bytes`）")
if not SAMPLE:
    note("没有样本，跳过")
else:
    SERVE = os.path.dirname(SAMPLE)
    REL = os.path.basename(SAMPLE)

    class _Q(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    class _S(socketserver.ThreadingTCPServer):
        allow_reuse_address = True

    def _serve():
        s = _S(("127.0.0.1", 0), lambda *a, **kw: _Q(*a, directory=SERVE, **kw))
        threading.Thread(target=s.serve_forever, daemon=True).start()
        return s, "http://127.0.0.1:%d/%s" % (s.server_address[1], REL)

    def fcb(lib):
        """读 `demuxer-cache-state` 里的 `file-cache-bytes`（**磁盘**缓存字节数）。

        ⚠ 为什么不用"缓存目录里有没有文件"当判据（第一版就是这么错的）：**mpv 的磁盘缓存
        是个"建好就把目录项删掉"的临时文件** —— 数据实打实写在盘上，但 `os.listdir()`
        **永远是空的**。实测：`cache-on-disk=yes` 时 `file-cache-bytes` 从 1.9MB 一路涨到
        2.4MB；**`no` 时这个字段根本不存在**。
        所以"目录里有没有文件"是**错判据** —— 换个字段才对。
        """
        s = lib.get_string("demuxer-cache-state") or ""
        k = s.find('"file-cache-bytes":')
        if k < 0:
            return None
        try:
            return int(float(s[k + 19:s.find(",", k)]))
        except Exception:  # noqa: BLE001
            return None

    config.save_audio_opts(normalize="off", fade_in=0.0)   # 与音频滤镜无关，单独看
    _orig_scod = config.stream_cache_on_disk
    _orig_dir = config.stream_cache_dir
    cd = config.stream_cache_dir()

    # ---- ① 对照组：cache-on-disk=NO → 字段**不存在** ----
    config.stream_cache_on_disk = lambda cfg=None: False
    _s0, _u0 = _serve()
    eng0 = MpvEngine(Playlist())
    eng0.apply_filters([0] * 10, False)
    eng0.play_url(_u0, "探针-对照", allow_local=False)
    ck(pump_until(lambda: eng0.position() > 500, 12.0), "对照组从 HTTP 起播（走 `play_url`）")
    pump(1.5)
    _f0 = fcb(eng0._lib)
    ck(_f0 is None, "★ 对照 `cache-on-disk=no` → `file-cache-bytes` **不存在**（%r）" % _f0)
    eng0.stop()
    pump(0.2)
    eng0.close()
    _s0.shutdown()
    config.stream_cache_on_disk = _orig_scod

    # ---- ② 实验组：cache-on-disk=YES → 字段存在且**在增长** ----
    _s1, _u1 = _serve()
    eng1 = MpvEngine(Playlist())
    eng1.apply_filters([0] * 10, False)
    eng1.play_url(_u1, "探针-落盘", allow_local=False)
    ck(pump_until(lambda: eng1.position() > 500, 12.0), "实验组从 HTTP 起播")
    pump(1.5)
    _fa = fcb(eng1._lib)
    pump(1.5)
    _fb = fcb(eng1._lib)
    note("file-cache-bytes：%s → %s 字节" % (_fa, _fb))
    ck(_fa is not None and _fa > 0,
       "★★ `cache-on-disk=yes` → **磁盘缓存真有数据**（%s 字节）" % _fa)
    ck(_fb is not None and _fa is not None and _fb > _fa,
       "★ 且**持续增长**（%s → %s）→ 确实在往盘上写" % (_fa, _fb))
    note("缓存目录可见文件：%s（mpv 用「建好即删目录项」的临时文件 → 看不到是**正常**的）"
         % sorted(os.listdir(cd)))
    eng1.stop()
    pump(0.2)
    eng1.close()
    _s1.shutdown()

    # ---- ③ [D2] 证明 `demuxer-cache-dir` **确实被采用** ----
    # 指一个**不存在**的目录 → mpv 不会自己建 → 直接放弃落盘（字段又消失）。
    # 反证：选项被采用；并说明"必须由我们建目录"——`config.stream_cache_dir()` 里的
    # `os.makedirs(exist_ok=True)` 正是干这个的，删了它 = 悄悄失去落盘。
    print()
    print("[D2] ★ `demuxer-cache-dir` 确实被采用（指个不存在的目录 → mpv 放弃落盘）")
    BOGUS = os.path.join(config.AV_PERSIST_DIR, "nope_%d" % int(time.time()), "deep")
    config.stream_cache_dir = lambda: BOGUS
    _s2, _u2 = _serve()
    eng2 = MpvEngine(Playlist())
    eng2.apply_filters([0] * 10, False)
    eng2.play_url(_u2, "探针-bogus", allow_local=False)
    ck(pump_until(lambda: eng2.position() > 500, 12.0), "从 HTTP 起播（目录不存在）")
    pump(1.5)
    _f2 = fcb(eng2._lib)
    ck(_f2 is None,
       "★★ 目录不存在 → `file-cache-bytes` **又没了** ⇒ `demuxer-cache-dir` 确实被采用（%r）"
       % _f2)
    ck(not os.path.isdir(BOGUS),
       "★ 且 mpv **不会**自己建目录 → 必须由我们建（`stream_cache_dir()` 的 makedirs）")
    eng2.stop()
    pump(0.2)
    eng2.close()
    _s2.shutdown()
    config.stream_cache_dir = _orig_dir

    # ---- ④ [D3] 本地文件**不该**走解复用缓存（§8.174 的修复点） ----
    # 判据同 [D]：`cache-on-disk` 只在**解复用缓存启用**时才有 `file-cache-bytes`。
    # 本地文件若也冒出这个字段，就说明 `cache` 被硬设成了 yes、把本地文件也缓存了
    # （整首读一遍进缓存 + `cache-on-disk` 再抄一份进磁盘目录 = 白烧 IO）。
    # 修复 = 把 `cache` 交给 mpv 的 `auto`（网络流才开、本地不开）。
    print()
    print("[D3] ★ 本地文件**不该**开解复用缓存（`cache=auto`；与 [D] 的「网络流有」正好成对）")
    eng3 = MpvEngine(Playlist())
    eng3.apply_filters([0] * 10, False)
    ck(eng3.play_file(SAMPLE), "本地起播（走 `play_file`）")
    ck(pump_until(lambda: eng3.position() > 500, 12.0), "本地播放位置推进到 >500ms")
    pump(2.0)
    _f3 = fcb(eng3._lib)
    ck(_f3 is None,
       "★★ 本地文件 `file-cache-bytes` **不存在** ⇒ 没给本地文件开缓存（%r）"
       "；而 [D] 已证网络流**有** ⇒ 缓存只落在网络流上" % _f3)
    eng3.stop()
    pump(0.2)
    eng3.close()

print()
print("=" * 74)
print("结果：PASS %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
