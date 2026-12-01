r"""§8.229（用户 2026-11-02）："mp3转换时，会弹出控制台黑色窗口，能隐藏吗"。

转换链路 = `editor.audio_editor.convert_audio()`（ffmpeg 编码）+ 转换前的
`probe_info()`（`ffmpeg -i` 读源码率，用来算"原码率"）。这两处以前都是裸
`subprocess.run`，由 pythonw 启动时 Windows 会给控制台程序新建一个黑框 → 闪两下。
现在统一走 `_run()`（`CREATE_NO_WINDOW` + `STARTF_USESHOWWINDOW`）。

守两件事：
  [A] 源码层：该模块里所有 `subprocess.run` 调用都带隐藏参数（或走 `_run`）；
  [B] 行为层：真跑一次 wav → mp3，产物有效、`probe_info` 能读出来。

用法：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_convert_hidden.py
"""
import os
import re
import sys
import tempfile
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui"), os.path.join(ROOT, "editor")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

import config  # noqa: E402

config.AV_PERSIST_DIR = tempfile.mkdtemp(prefix="mp_convprobe_")

from editor import audio_editor as AE  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


print("=" * 88)
print("§8.229：ffmpeg 转换不再弹控制台黑框")
print("=" * 88)

# ---------------------------------------------------------------- [A] 源码层
print("\n[A] 所有 ffmpeg 调用都走隐藏窗口（源码断言）", flush=True)
_src = open(os.path.join(ROOT, "editor", "audio_editor.py"), encoding="utf-8").read()
_runs = [m.start() for m in re.finditer(r"subprocess\.run\(", _src)]
_popens = [m.start() for m in re.finditer(r"subprocess\.Popen\(", _src)]
_calls = sorted(_runs + _popens)
ck(len(_runs) == 2, "A1. 只剩 `_run` 自身与 `decode_ok` 两处 `subprocess.run`", str(len(_runs)))
ck("def _run(cmd" in _src and "CREATE_NO_WINDOW" in _src,
   "A2. `_run` 使用 CREATE_NO_WINDOW")
ck("startupinfo, creationflags = _hide_windows()" in _src,
   "A3. `_run` 取到 STARTUPINFO（wShowWindow=SW_HIDE）")
# `_run` 定义之后，所有 `result = _run(` / `subprocess.run` 全带隐藏参数
# AUD-165 已删除无调用方的 `gain_audio()`，现在只剩探测/剪辑/转换三处
ck(_src.count("result = _run(") >= 3, "A4. 探测/剪辑/转换三处都改走 `_run`",
   str(_src.count("result = _run(")))
ck(len(_popens) == 1, "A5. 波形解码的 `subprocess.Popen` 只有一处", str(len(_popens)))
ck(all("creationflags" in _src[p:p + 320] for p in _calls),
   "A6. 每一处 `subprocess.run/Popen` 都带了 creationflags（无裸调用残留）")

# ---------------------------------------------------------------- [B] 行为层
print("\n[B] 真跑一次 wav → mp3", flush=True)
_ok, _why = AE.ffmpeg_available()
ck(_ok, "B1. ffmpeg 可用", _why)
_tmp = tempfile.mkdtemp(prefix="mp_conv_io_")
_src_wav = os.path.join(_tmp, "源.wav")
_dst_mp3 = os.path.join(_tmp, "目标.mp3")
with wave.open(_src_wav, "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(8000)
    w.writeframes(b"\x00\x00" * 8000)
AE.convert_audio(_src_wav, _dst_mp3, bitrate=128)
ck(os.path.isfile(_dst_mp3) and os.path.getsize(_dst_mp3) > 0,
   "B2. 转换产物存在且非空", _dst_mp3)
_info = AE.probe_info(_dst_mp3)
ck(_info.get("audio_duration", _info.get("duration", 0)) > 0
   or _info.get("codec") == "mp3",
   "B3. probe_info 能读出新文件（转换与探测两条链路都正常）", str(_info))

print("\n" + "=" * 88)
print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
for m in FAIL:
    print("  FAIL  " + m)
sys.exit(0 if not FAIL else 1)
