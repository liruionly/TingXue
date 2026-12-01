# -*- coding: utf-8 -*-
r"""§8.207（用户）实机验证：把「音乐剪辑」集成进听雪，入口在本地列表右键。

用户："能否把我另一个音乐剪辑的功能也集成到听雪软件里…入口设在本地列表右键增加'音乐剪辑'项"

  [A] 基础：`bin/ffmpeg.exe` 在、`config.BIN_DIR` 指对、导出目录读写；
  [B] 菜单：右键真的多出「音乐剪辑」，文件不在则置灰，点了发路径；
  [C] 整链路：信号 → 组合根 → 开窗并**载入该曲**（属性文本/文件名/波形控件）；
  [D] 外壳与主题：`opaque_shell` 生效（无阴影、无透明背景、margins=0）；
      切主题时**已开着的剪辑窗跟着变**（`_set_dark` 广播）；
  [E] 剪辑：控件参数 → `cut_audio` 真剪一段，校验产物存在且时长对得上；
  [F] 单实例：再次右键不叠窗口；关闭后 `instance()` 归 None。

用法（用**你实际使用的**解释器）：
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_music_editor.py
"""
import os
import shutil
import sys
import tempfile
import threading
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402

_PERSIST_TMP = tempfile.mkdtemp(prefix="mp_me_persist_")
config.AV_PERSIST_DIR = _PERSIST_TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST_TMP, "cfg.json")
config.UI_SHELL = True

import main as MP                         # noqa: E402
from ui import ui_playlist_window as plw  # noqa: E402
from editor import audio_editor           # noqa: E402
from editor.ui_audio_editor_dialog import AudioEditorDialog  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def pump(app, sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


def _watchdog():
    time.sleep(180)
    print("\n!! 看门狗超时（180s）—— 上面最后一行就是卡住的位置", flush=True)
    sys.stdout.flush()
    os._exit(9)


print("=" * 88)
print("§8.207：本地列表右键 → 音乐剪辑")
print("=" * 88)
print(f"解释器 {sys.version.split()[0]}", flush=True)
threading.Thread(target=_watchdog, daemon=True).start()


class _FakeAction:
    def __init__(self, text):
        self.text = text
        self.enabled = True
        self.tooltip = ""

    def setToolTip(self, t):
        self.tooltip = t

    def setEnabled(self, on):
        self.enabled = bool(on)


class _FakeMenu:
    """假 QMenu：记录文案，`exec()` 返回预先指定的项（真菜单会模态卡死探针）。"""
    pick_text = None
    labels = []
    acts = []
    qss = None

    def __init__(self, parent=None):
        _FakeMenu.labels = []
        _FakeMenu.acts = []
        _FakeMenu.qss = None
        self._acts = []

    def setStyleSheet(self, s):
        _FakeMenu.qss = s

    def addAction(self, text):
        a = _FakeAction(text)
        self._acts.append(a)
        _FakeMenu.acts.append(a)
        _FakeMenu.labels.append(text)
        return a

    def addSeparator(self):
        _FakeMenu.labels.append("————")
        return None

    def addMenu(self, text):
        """子菜单（§8.219「转换为 MP3」）：本探针不点它，返回自身即可记录文案。"""
        _FakeMenu.labels.append(text)
        return self

    def setToolTip(self, _t):
        pass

    def setEnabled(self, _on):
        pass

    def exec(self, _pos):                      # noqa: A003（模仿 Qt 命名）
        if _FakeMenu.pick_text is None:
            return None
        for a in self._acts:
            if a.text == _FakeMenu.pick_text:
                return a
        return None


def _mk_wav(name, seconds=2.0, rate=44100):
    """造一个**有声的**正弦 wav（44.1kHz，和真实音乐同档）。

    早先用的是 8kHz 全零样本：波形断言恒为 0（无声），而且 libvorbis 在 8kHz 下
    根本开不了 192k 码率（老张/新张 ffmpeg 都一样），会把 [E4] 误报成构建问题。
    """
    import array as _ar
    import math
    p = os.path.join(_MEDIA, name)
    n = int(rate * seconds)
    amp = 0.5 * 32767
    buf = _ar.array("h", (int(amp * math.sin(2 * math.pi * 440 * i / rate))
                          for i in range(n)))
    with wave.open(p, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(buf.tobytes())
    return p


app = QApplication([])
_MEDIA = tempfile.mkdtemp(prefix="mp_me_media_")
player = MP.MusicPlayerApp(app)
player.show()
pump(app, 0.6)

src = _mk_wav("听雪剪辑测试.wav", 2.0)

# ------------------------------------------------------------------ [A] 基础
print("\n[A] 基础：ffmpeg / 导出目录", flush=True)
ck(os.path.isfile(audio_editor.ffmpeg_exe()),
   f"A1. ffmpeg 解析到 bin/ 里（{audio_editor.ffmpeg_exe()}）")
ck(config.BIN_DIR == os.path.join(config.app_path, "bin"),
   "A2. `config.BIN_DIR` = app_path/bin", config.BIN_DIR)
ck(config.editor_output_dir() == config.audio_download_dir(),
   "A3. 没配置过时导出目录默认跟随在线下载目录")
_cfg_tmp = os.path.join(_MEDIA, "输出目录")
os.makedirs(_cfg_tmp, exist_ok=True)
config.save_editor_output_dir(_cfg_tmp)
ck(os.path.normpath(config.editor_output_dir()) == os.path.normpath(_cfg_tmp),
   "A4. `save_editor_output_dir()` 能落盘并被读回", config.editor_output_dir())
config.save_editor_output_dir("")
ck(AudioEditorDialog.instance() is None, "A5. 前置：还没有剪辑窗")

# ------------------------------------------------------------------ [B] 菜单
print("\n[B] 右键菜单「音乐剪辑」", flush=True)
win = player.list_win
win.playlist.clear_audio()
win.playlist.add_files([src])
win.refresh()
pump(app, 0.4)

item0 = win.list.item(0)
_t0 = time.monotonic()
while time.monotonic() - _t0 < 2 and win.list.visualItemRect(item0).isEmpty():
    pump(app, 0.05)
pos = win.list.visualItemRect(item0).center()
ck(not win.list.visualItemRect(item0).isEmpty(), "B0. 前置：列表里有行且能算出行矩形")

plw.QMenu = _FakeMenu
sigs = []
win.request_music_edit.connect(lambda p: sigs.append(p))

_FakeMenu.pick_text = None
win._on_menu(pos)
ck("音乐剪辑" in _FakeMenu.labels, "B1. 菜单里有「音乐剪辑」", str(_FakeMenu.labels))
_act_edit = next((a for a in _FakeMenu.acts if a.text == "音乐剪辑"), None)
ck(_act_edit is not None and _act_edit.enabled,
   "B2. 曲目文件存在 → 「音乐剪辑」可点")
ck(sigs == [], "B3. 只弹菜单没点 → 不发信号")
for _want in ("播放", "从列表移除", "删除文件", "打开所在文件夹", "清空列表"):
    ck(_want in _FakeMenu.labels, f"B4. 原有「{_want}」仍在")

# 文件不在了 → 置灰（剪辑窗要 ffmpeg 去读真实文件）
item0.setData(plw._ROLE_PATH, os.path.join(_MEDIA, "不存在.mp3"))
win._on_menu(pos)
_act_edit = next((a for a in _FakeMenu.acts if a.text == "音乐剪辑"), None)
ck(_act_edit is not None and not _act_edit.enabled,
   "B5. 文件不存在 → 「音乐剪辑」置灰")
item0.setData(plw._ROLE_PATH, src)
pump(app, 0.1)

_FakeMenu.pick_text = "音乐剪辑"
win._on_menu(pos)
pump(app, 0.2)
ck(sigs == [src], "B6. 点「音乐剪辑」→ 发出该曲路径", str(sigs))
ck(_FakeMenu.qss == config.menu_qss(bool(win.dark_mode)),
   "B7. 菜单仍套当前主题配色（没把主题那套挤掉）")

# ------------------------------------------------------------------ [C] 整链路
print("\n[C] 信号 → 组合根 → 开窗 + 载入该曲", flush=True)
# §8.211（用户："所有打开『音乐剪辑』时暂停正在播放的音乐"）：
# 所有入口都走 `open_music_editor`，这里就在这条唯一路径上验一次。
_paused = []
_orig_is_playing = player.engine.is_playing
_orig_pause = player.engine.pause
player.engine.is_playing = lambda: True
player.engine.pause = lambda: _paused.append(1)
win.request_music_edit.emit(src)
pump(app, 1.2)
player.engine.is_playing = _orig_is_playing
player.engine.pause = _orig_pause
ck(_paused == [1], "C0. 打开剪辑窗时暂停了正在播放的音乐", str(_paused))
dlg = AudioEditorDialog.instance()
ck(dlg is not None, "C1. 剪辑窗真的打开了")
ck(dlg is not None and dlg.audio_path == src,
   f"C2. 已载入该曲（{getattr(dlg, 'audio_path', None)!r}）")
ck(dlg is not None and dlg.lbl_file_name.text() == os.path.basename(src),
   "C3. 文件名那行显示曲名")
ck(dlg is not None and dlg.lbl_props.text() != "请选择或拖入音频文件"
   and "时长" in dlg.lbl_props.text(),
   f"C4. 属性里有 ffmpeg 探到的时长（{getattr(dlg, 'lbl_props', None) and dlg.lbl_props.text()!r}）")
ck(dlg is not None and abs((getattr(dlg.player, "_duration", 0.0) or 0.0) - 2.0) < 0.2,
   "C5. 播放器时长 ≈ 2.0s（波形控件已接管同一文件）")
ck(dlg is not None and dlg.player.btn_save.isHidden(),
   "C6. 「保存」按钮隐藏（独立窗没有音乐库保存场景）")

# ------------------------------------------------------------------ [D] 外壳/主题
print("\n[D] opaque_shell + 主题跟随", flush=True)
ck(dlg._shadow_effect is None, "D1. 无阴影特效（高频重绘不整窗重合成）")
ck(not dlg.testAttribute(Qt.WA_TranslucentBackground),
   "D2. 不是透明分层窗")
ck(dlg.layout().contentsMargins().left() == 0
   and dlg.layout().contentsMargins().top() == 0,
   "D3. 外壳留白 0（不再为阴影预留 10px）")
ck(bool(dlg.windowFlags() & Qt.FramelessWindowHint), "D4. 仍是无边框窗（标题栏自绘）")

_dark0 = bool(dlg.dark_mode)
player._set_dark(not _dark0)
pump(app, 0.4)
ck(bool(dlg.dark_mode) == (not _dark0),
   f"D5. 切主题后剪辑窗跟着变（现在 dark={dlg.dark_mode}）")
ck(bool(dlg.player._is_dark()) == (not _dark0),
   "D6. 波形/按钮图标的深浅也跟着（`refresh_theme` 生效）")
player._set_dark(_dark0)
pump(app, 0.4)
ck(bool(dlg.dark_mode) == _dark0, "D7. 切回来也跟得上")

# ------------------------------------------------------------------ [E] 剪辑
print("\n[E] 控件参数 → 真剪一段", flush=True)
dlg.player._set_start_sec(0.5)
dlg.player._set_end_sec(1.5)
pump(app, 0.2)
params = dlg.player.get_params()
ck(abs(params["start"] - 0.5) < 0.05 and abs((params["end"] or 0) - 1.5) < 0.05,
   f"E1. 选区参数读得对（start={params['start']:.2f} end={params['end']})")
out = os.path.join(_MEDIA, "剪辑产物.wav")
try:
    audio_editor.cut_audio(src, out, start=params["start"], end=params["end"],
                           volume=params["volume"])
    err = ""
except Exception as e:  # noqa: BLE001
    err = str(e)
ck(os.path.isfile(out), "E2. 导出文件已生成", err[:120])
dur = 0.0
if os.path.isfile(out):
    try:
        dur = audio_editor.probe_duration(out)
    except Exception:  # noqa: BLE001
        pass
ck(abs(dur - 1.0) < 0.25, f"E3. 产物时长 ≈ 1.0s（实测 {dur:.2f}s）")

# §8.207（用户："ffmpeg 依赖还是过大了"）：换的是**音频专用**精简构建，
# 这里逐项验证它仍覆盖剪辑窗真正用到的编解码器/滤镜，并锁住体积上限。
print("\n[E2] 精简版 ffmpeg 的覆盖与体积", flush=True)
_fmt_ok = []
for _ext in ("mp3", "flac", "ogg", "m4a"):
    _o = os.path.join(_MEDIA, f"剪辑产物.{_ext}")
    try:
        audio_editor.cut_audio(src, _o, start=0.5, end=1.5, volume=0.8)
        _d = audio_editor.probe_duration(_o)
        _fmt_ok.append((_ext, os.path.isfile(_o) and abs(_d - 1.0) < 0.25, _d))
    except Exception as e:  # noqa: BLE001
        _fmt_ok.append((_ext, False, err := str(e)[:60]))
for _ext, _ok, _d in _fmt_ok:
    ck(_ok, f"E4-{_ext}. 剪辑+编码 {_ext} 成功（{_d}）")
_peaks = audio_editor.waveform_peaks(src, 64)
ck(len(_peaks) == 64 and max(_peaks) > 0.1,
   f"E5. 波形解码走 f32le 正常（{len(_peaks)} 列，峰值 {max(_peaks) if _peaks else 0:.2f}）")
_size_mb = os.path.getsize(audio_editor.ffmpeg_exe()) / 1024 / 1024
ck(_size_mb < 12, f"E6. ffmpeg.exe 已瘦身到 12MB 以内（实测 {_size_mb:.1f}MB）")

# ------------------------------------------------------------------ [F] 单实例
print("\n[F] 单实例 / 关闭", flush=True)
_old = dlg
win.request_music_edit.emit(src)
pump(app, 0.5)
ck(AudioEditorDialog.instance() is _old, "F1. 再次右键 → 复用同一个窗口（不叠窗）")
_old.close()
pump(app, 0.3)
ck(AudioEditorDialog.instance() is None, "F2. 关闭后 `instance()` 归 None")
# 关闭后再开仍能新建
player.open_music_editor(src)
pump(app, 0.8)
ck(AudioEditorDialog.instance() is not None, "F3. 关闭后再右键仍能重新打开")
AudioEditorDialog.instance().close()
pump(app, 0.2)

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
player.quit()
shutil.rmtree(_MEDIA, ignore_errors=True)
shutil.rmtree(_PERSIST_TMP, ignore_errors=True)
os._exit(0 if not FAIL else 1)
