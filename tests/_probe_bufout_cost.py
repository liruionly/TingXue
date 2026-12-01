# -*- coding: utf-8 -*-
r"""判定「QAudioBufferOutput（频谱/电平的数据源）本身」是不是压缩音频播放时的 CPU 大头。

§2026-09-22 背景：用户"打包后卡顿、声音卡顿"。实测播放一曲在线 m4a 时整进程约
**73%~80% 单核**，而项目自己的 Python 代码（`_on_buffer`/FFT/重绘）加起来才 ~4%
—— 剩下 ~70% 全在 Qt/FFmpeg 里面，光看代码看不出来。

`QAudioBufferOutput` 是"频谱/电平表"的数据来源（`ListMeter.add_player()` 里
`player.setAudioBufferOutput(buf)`）。Qt 的 FFmpeg 后端一旦挂上它，音频就多走了
一条"解码缓冲 → 交给 QObject"的支路，很可能不再是原来的直通路径。

本探针就量这件事：**同一首本地文件**，A) 挂着 buffer output 播，B) 摘掉 buffer
output 播，C) 再挂回去播。若 B 明显低于 A/C，那"频谱可视化"就是这 ~45% 单核的代价；
若三者一样，说明成本在 FFmpeg 解码本身，项目侧无从优化。

用法：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_bufout_cost.py
"""
import glob
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_bufout_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP  # noqa: E402

app = QApplication([])
player = MP.MusicPlayerApp(app)
player.show()


def pump(sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.02)


pump(0.8)

# 素材：用**用户真实在听的**本地缓存整首（m4a），
# 这样测的就是他抱怨卡顿时的同一种编码/码率。
cands = glob.glob(r"D:\GreenSoft\TingXue\lx_audio_cache\*.m4a")
cands += glob.glob(r"D:\GreenSoft\TingXue\lx_audio_cache\*.mp3")
if not cands:
    print("没有可用的缓存音频，退出", flush=True)
    os._exit(2)
track = cands[0]
print(f"素材: {track}  {os.path.getsize(track) / 1e6:.2f} MB", flush=True)

player.playlist.add_files([track])
player.playlist.set_current_index(len(player.playlist.audio_playlist) - 1)
player.engine.play_index(len(player.playlist.audio_playlist) - 1)
pump(2.5)

meter = player.meter
print(f"meter._players={len(meter._players)}  meter._buf_outs={len(meter._buf_outs)}",
      flush=True)


_ORIG_PLAYERS = list(meter._players)


def detach():
    """把 buffer output 从播放器上摘掉（`_players` 也要一并清，否则 add_player 会早退）"""
    for pl in _ORIG_PLAYERS:
        try:
            pl.setAudioBufferOutput(None)
        except Exception as e:  # noqa: BLE001
            print("  摘除失败:", e, flush=True)
    meter._buf_outs = []
    meter._players = []


def attach():
    """按原来的 tag 重新挂上"""
    for pl in _ORIG_PLAYERS:
        meter.add_player(pl, "audio")


def measure(label, sec):
    c0 = time.process_time()
    pump(sec)
    cpu = time.process_time() - c0
    print(f"  {label:<28} CPU {cpu / sec * 100:6.1f}% 单核"
          f"  ({cpu:.2f}s/{sec}s)   playing={player.engine.is_playing()}", flush=True)
    return cpu / sec * 100


print("\n===== 本地 m4a 播放 · buffer output 挂/摘 对比 =====", flush=True)
a = measure("A 挂 bufferOutput(现状)", 14)

detach()
pump(1.5)
b = measure("B 摘掉 bufferOutput", 14)

attach()
pump(2.5)
c = measure("C 再挂回 bufferOutput", 14)

print(f"\n  A={a:.1f}%  B={b:.1f}%  C={c:.1f}%", flush=True)
if a - b > 8:
    print(f"  ⇒ bufferOutput 路径本身约 {a - b:.1f} 个单核百分点（频谱可视化的代价）",
          flush=True)
else:
    print("  ⇒ bufferOutput 不是大头：成本在 FFmpeg 解码/输出本身", flush=True)

# ---------------- D：只挂"裸" bufferOutput，**一个信号都不接** ----------------
# 用来把责任分开：
#   · D ≈ A  ⇒ 这 ~49 点是 **Qt/FFmpeg 自己的开销**（挂上这个 tap 就换了音频管线），
#              跟我们接没接槽、槽里干了什么无关 → 项目侧再优化也没用；
#   · D ≈ B  ⇒ 开销来自**我们接的槽**（`_on_buffer`/FFT/重绘），那才是能改的地方。
from PySide6.QtMultimedia import QAudioBufferOutput  # noqa: E402

detach()
for _pl in _ORIG_PLAYERS:
    _bo = QAudioBufferOutput(_pl)
    _pl.setAudioBufferOutput(_bo)
    meter._buf_outs.append(_bo)
meter._players = list(_ORIG_PLAYERS)
pump(1.5)
d = measure("D 裸 bufferOutput(不接信号)", 14)
print(f"\n  A={a:.1f}%  B={b:.1f}%  C={c:.1f}%  D={d:.1f}%", flush=True)
print(f"  A-B = {a - b:.1f}（挂了 tap 的总代价）   D-B = {d - b:.1f}（其中 Qt 自己的）"
      f"   A-D = {a - d:.1f}（我们的槽的代价）", flush=True)

# ---------------- E：挂 tap + 接一个**空槽**（什么都不做） ----------------
# 把最后一层也分开：
#   · E ≈ A ⇒ 开销在"信号送进 Python"这件事本身（参数编组/跨语言调用），
#              跟槽里写什么无关 → 只要接 Python 槽就付这份钱；
#   · E ≈ D ⇒ 开销来自我们槽里的**实际工作**（解 PCM / FFT / 触发重绘）。
detach()
for _pl in _ORIG_PLAYERS:
    _bo2 = QAudioBufferOutput(_pl)
    _bo2.audioBufferReceived.connect(lambda b: None)     # 空槽：只接收，不干活
    _pl.setAudioBufferOutput(_bo2)
    meter._buf_outs.append(_bo2)
meter._players = list(_ORIG_PLAYERS)
pump(1.5)
e = measure("E 挂 tap + 空槽(不做任何事)", 14)
print(f"\n  A={a:.1f}%  B={b:.1f}%  C={c:.1f}%  D={d:.1f}%  E={e:.1f}%", flush=True)
print(f"  D→E（信号送进 Python 本身的代价）= {e - d:.1f}    E→A（我们槽里干活的代价）= {a - e:.1f}",
      flush=True)

# ---------------- G：槽里只做「把字节拷出来」，其余全部搬走 ----------------
# 这是**拟议修复的预演**：回调（跑在 Qt 的音频线程上）只负责"抓一把原始字节"，
# 解格式 / FFT / 包络全部挪到主线程的 20Hz 定时器里做。
#   · G ≈ E ≈ 33%  ⇒ 修复成立：把重活搬离音频线程就能把这 ~46 点省掉；
#   · G ≈ A ≈ 79%  ⇒ 只要在音频线程里进 Python 干一点活就要付这份钱，此法无效。
_stash = {"n": 0, "b": None}


def _stash_slot(b):
    _stash["n"] += 1
    _stash["b"] = bytes(b.constData())


detach()
for _pl in _ORIG_PLAYERS:
    _bo3 = QAudioBufferOutput(_pl)
    _bo3.audioBufferReceived.connect(_stash_slot)
    _pl.setAudioBufferOutput(_bo3)
    meter._buf_outs.append(_bo3)
meter._players = list(_ORIG_PLAYERS)
pump(1.5)
g = measure("G 槽里只拷贝原始字节", 14)
print(f"  G 槽被调用 {_stash['n']} 次 = {_stash['n'] / 14:.1f} 次/秒", flush=True)

# ---------------- H：真槽 + **停掉频谱重绘** ----------------
# 把"槽里的活"和"槽触发的重绘"分开：槽更新 bands → InfoPanel 的 50ms 定时器
# 调 set_bands() → update() 触发重绘。停掉这个定时器后重绘没了，槽里的解 PCM/FFT 还在。
#   · H ≈ A  ⇒ 代价是槽里的实际计算；
#   · H ≈ 33% ⇒ 代价其实是**重绘**（那就要去优化重绘，而不是搬 FFT）。
info = player.player_win.info
info._timer.stop()          # 停掉 20Hz 的 set_bands/重绘
meter._stale_timer.stop()   # 看门狗也停，避免它去 reset 频谱
detach()
attach()
pump(1.5)
h = measure("H 真槽 + 停掉频谱重绘", 14)
info._timer.start()
meter._stale_timer.start()

print(f"\n  A={a:.1f}  B={b:.1f}  C={c:.1f}  D={d:.1f}  E={e:.1f}  G={g:.1f}  H={h:.1f}", flush=True)
print(f"  A→G（槽里只拷字节）可省 {a - g:.1f} 点   A→H（只停重绘）可省 {a - h:.1f} 点",
      flush=True)

# ---------------- I：真槽 + 一切照旧，**只关掉整窗投影** ----------------
# 1.x 旧壳曾给"舞台"挂一个 `QGraphicsDropShadowEffect`（blur 22，旧壳已删除）。
# Qt 的图形效果会把**整个子树先渲染到离屏 pixmap 再模糊合成**，而离屏渲染是**每次
# 重绘都做**的 —— 于是频谱 20Hz 一刷，整窗就要重渲染+模糊一遍。
#   · I ≈ 31% ⇒ 确认这 ~45 点就是"投影效果 × 20Hz 重绘"；
#   · I ≈ A    ⇒ 与投影无关，得另找。
_shell = player.player_win.window()
_stage = getattr(_shell, "_stage", None)
_had_eff = _stage.graphicsEffect() if _stage is not None else None
if _stage is not None:
    _stage.setGraphicsEffect(None)
pump(1.0)
i = measure("I 真槽 + 关掉整窗投影", 14)
print(f"\n  最终：A={a:.1f} B={b:.1f} C={c:.1f} D={d:.1f} E={e:.1f} G={g:.1f} H={h:.1f} I={i:.1f}",
      flush=True)
print(f"  关掉投影可省 {a - i:.1f} 点；停在投影效果上的开销 ≈ {a - i:.1f} 个单核百分点",
      flush=True)
if _stage is not None and _had_eff is not None:
    _stage.setGraphicsEffect(_had_eff)

player.engine.stop()
pump(0.5)
print("=" * 70, flush=True)
sys.stdout.flush()
player.quit()
import shutil  # noqa: E402
shutil.rmtree(_PERSIST_TMP, ignore_errors=True)
os._exit(0)
