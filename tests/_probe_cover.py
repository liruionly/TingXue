# -*- coding: utf-8 -*-
r"""验证 §2026-09-21（用户两条）：
  [A] 封面**只嵌入音频、不再落盘 .jpg**（并确认目录里没有多出 jpg）；
  [B] 本地音频能读回嵌入封面（`cover_art`）；
  [C] 信息区频谱区域：有封面时**点击可在「频谱 ⇄ 封面」间切换**，封面居中保持比例。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_cover.py
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core import cover_art as ca      # noqa: E402
from core import lx_bridge as lb      # noqa: E402
from core import pic_embed as pe      # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


print("=" * 88)
print("封面：嵌入（不落 jpg）+ 显示/点击切换")
print("=" * 88)
ck(pe.available(), "A0. mutagen 可用")

# ---------------------------------------------------------------- [A] 嵌入不落盘
print("\n[A] 嵌入音频、不落盘 .jpg", flush=True)
tmp = tempfile.mkdtemp(prefix="mp_cover_")
src_mp3 = os.path.join(ROOT, "download", "music", "笑纳 - 花僮.mp3")
audio = os.path.join(tmp, "测试歌 - 测试歌手.mp3")
if os.path.isfile(src_mp3):
    shutil.copyfile(src_mp3, audio)
else:
    with open(audio, "wb") as f:
        f.write(b"\0" * 8192)

# 造一张纯红 PNG（便于后面判"画出来的是封面而不是频谱柱"）
img = QImage(400, 400, QImage.Format_RGB32)
img.fill(QColor(230, 30, 30))
buf = os.path.join(tmp, "cover_src.png")
img.save(buf)
with open(buf, "rb") as f:
    data = f.read()

before = os.path.getsize(audio)
ok = pe.embed_cover_bytes(audio, data)
after = os.path.getsize(audio)
ck(ok, f"A1. 字节嵌入成功（{before} → {after} 字节）")

# 关键：目录里**不该**多出同名 jpg/png
extra_imgs = [n for n in os.listdir(tmp)
              if os.path.splitext(n)[1].lower() in (".jpg", ".jpeg", ".png")
              and not n.startswith("cover_src")]
ck(not extra_imgs, "A2. **没有落盘同名 .jpg**（目录里只有源图）", str(extra_imgs))

# ---------------------------------------------------------------- [B] 读回
print("\n[B] 本地读回嵌入封面", flush=True)
back = pe.read_cover(audio)
ck(bool(back) and len(back) > 500, f"B1. read_cover 读回 {len(back) if back else 0} 字节")
ck(pe.has_cover(audio), "B2. has_cover = True")
got = ca.cover_bytes_for_file(audio)
ck(bool(got) and len(got) > 500, f"B3. cover_art 读回 {len(got) if got else 0} 字节")

# 无封面的文件 → None（没封面不是错误）
plain = os.path.join(tmp, "无封面.mp3")
with open(plain, "wb") as f:
    f.write(b"\0" * 8192)
ck(ca.cover_bytes_for_file(plain) is None, "B4. 无封面文件返回 None（不报错）")

# ---------------------------------------------------------------- [C] 频谱区域显示 + 点击
print("\n[C] 频谱区域：封面显示 + 点击切换（走 InfoPanel 的真实接线）", flush=True)
app = QApplication([])
from ui.ui_info_panel import InfoPanel  # noqa: E402

panel = InfoPanel()
panel.resize(400, 220)
panel.show()
app.processEvents()
sw = panel._spectrum
cover_img = QImage.fromData(data)

ck(not panel.has_cover(), "C1. 初始没有封面")
ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(10, 10), QPointF(10, 10),
                 Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
QApplication.sendEvent(sw, ev)
app.processEvents()
ck(not panel.showing_cover(), "C2. 没有封面时点击不切换（仍是频谱）")

panel.set_cover(cover_img)
ck(panel.has_cover(), "C3. 设置封面后 has_cover = True")
ck(not panel.showing_cover(), "C4. 设置封面**不会**自动切到封面（仍显示频谱）")

# 点击 → 切到封面（InfoPanel 已把 clicked 接到 toggle_cover）
QApplication.sendEvent(sw, ev)
app.processEvents()
ck(panel.showing_cover(), "C5. **鼠标点击频谱区域 → 切到封面**")

shot = sw.grab().toImage()
c = shot.pixelColor(shot.width() // 2, shot.height() // 2)
ck(c.red() > 150 and c.green() < 120 and c.blue() < 120,
   f"C6. 频谱区域画的是封面（中心像素 {c.getRgb()[:3]} ≈ 红色）",
   f"中心像素 {c.getRgb()[:3]} 不是封面色")

# 再点 → 切回频谱
QApplication.sendEvent(sw, ev)
app.processEvents()
ck(not panel.showing_cover(), "C7. 再点一次切回**频谱**")

# 居中保持比例：宽扁容器画**方形**封面 → 左右留边、中轴是封面
panel.resize(420, 180)
panel.set_cover(cover_img)
QApplication.sendEvent(sw, ev)          # 切到封面
app.processEvents()
shot2 = sw.grab().toImage()


def _is_red(px):
    return px.red() > 150 and px.green() < 120 and px.blue() < 120


mid_px = shot2.pixelColor(shot2.width() // 2, shot2.height() // 2)
left_px = shot2.pixelColor(3, shot2.height() // 2)
ck(_is_red(mid_px) and not _is_red(left_px),
   f"C8. **保持比例、居中**（中轴 {mid_px.getRgb()[:3]} 是封面、"
   f"左缘 {left_px.getRgb()[:3]} 是留白）："
   f"{cover_img.width()}x{cover_img.height()} 画进 {shot2.width()}x{shot2.height()}")

# 本地文件封面（走 cover_art → QImage）也能显示
panel.set_cover(QImage.fromData(ca.cover_bytes_for_file(audio)))
ck(panel.has_cover(), "C9. 从本地音频读出的封面也能显示")

panel.set_cover(None)
ck(not panel.has_cover(), "C10. set_cover(None) 清空")

# §2026-09-23（用户第 3 条）："点击频谱切换成封面时，下首歌曲也应优先使用封面"。
# 换歌时 `main._refresh_cover()` 会先 `set_cover(None)` 清旧图、再 `set_cover(新图)`；
# 若清空把"用户选的显示模式"也复位，用户点出来的封面模式就会**换一首歌就丢**。
panel.set_cover(cover_img)
sw._show_cover = False                    # 先把显示模式归零，不受前面用例残留影响
QApplication.sendEvent(sw, ev)            # 用户点一下 → 切到封面
app.processEvents()
ck(panel.showing_cover(), "C11. 前置：用户手动点成封面模式")
panel.set_cover(None)                     # 换歌第一步：清掉上一首的图
ck(not panel.showing_cover(), "C12. 清掉图后没有封面 → 视觉上回到频谱（不留旧封面）")
panel.set_cover(cover_img)                # 换歌第二步：新歌的封面解析到了
ck(panel.showing_cover(),
   "C13. **下一首有封面时自动继续显示封面**（用户选的模式跨曲保持，不必再点一次）")

# ---------------------------------------------------------------- [D] 整机联通
print("\n[D] 整机联通：本地曲 → 信息区自动出现封面", flush=True)
import time  # noqa: E402

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(tmp, "cfg.json")


def pump(sec):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(0.01)


import main as MP  # noqa: E402

player = MP.MusicPlayerApp(app)
player.show()
pump(0.6)
pw = player.player_win
pw.playlist.clear_audio()
pw.playlist.add_files([audio])
pw.playlist.set_current_index(0)
pump(1.2)          # 等 _refresh（200ms 周期）发现换曲并解析封面
ck(pw.info.has_cover(),
   f"D1. 换到「有嵌入封面」的本地曲后，信息区拿到封面（{audio and os.path.basename(audio)}）")

# 切到"没有封面"的曲 → 封面应被清掉
pw.playlist.clear_audio()
pw.playlist.add_files([plain])
pw.playlist.set_current_index(0)
pump(1.2)
ck(not pw.info.has_cover(), "D2. 换到无封面的曲 → 封面自动清空（没封面也没事）")
try:
    player.quit()
except Exception:  # noqa: BLE001
    pass

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
