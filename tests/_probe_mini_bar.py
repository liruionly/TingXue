# -*- coding: utf-8 -*-
"""§8.292 迷你条：两行布局 / 歌名不再晃 / 音量悬停浮层 + 点击静音 + 真正生效。

跑法（项目根目录）：
    python tests/_probe_mini_bar.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, QPoint, Qt             # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu, QWidget         # noqa: E402

app = QApplication.instance() or QApplication([])

from ui.ui_mini_bar import MiniBar                                 # noqa: E402
from ui.ui_mode_controller import ModeController                   # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


class _FakeShell(QObject):
    def __init__(self, mini):
        super().__init__()
        self._mini = mini
        self.vol = None
        self.mutes = 0

    def _on_volume(self, v):
        self.vol = int(v)

    def _on_mute(self):
        self.mutes += 1

    def _on_seek_ratio(self, _r):
        pass

    def showMinimized(self):
        pass


mini = MiniBar()
mini.setGeometry(0, 0, 320, 92)
mini.show()
app.processEvents()

print("\n[A] 两行布局", flush=True)
_ty = mini._title.mapTo(mini, mini._title.rect().topLeft()).y()
_by = mini.btn_prev.mapTo(mini, mini.btn_prev.rect().topLeft()).y()
ck(_by > _ty, f"A1. 控制按钮在曲名下方（曲名 y={_ty}, 按钮 y={_by}）")
ck(mini.minimumSizeHint().height() <= 92,
   f"A2. 两行放得进 320×92（最小高 {mini.minimumSizeHint().height()}）")
ck(mini.btn_volume.parentWidget() is mini and mini.btn_volume.isVisible(),
   "A3. 音量按钮在控制行里且可见")

print("\n[B] 歌词行", flush=True)
mini.set_state("青花瓷", "周杰伦", True, None, volume=60, muted=False,
               lyric="素胚勾勒出青花笔锋浓转淡")
ck(mini._sub.text() == "素胚勾勒出青花笔锋浓转淡", "B1. 有歌词时曲名下显示歌词")
mini.set_state("青花瓷", "周杰伦", True, None, lyric="")
ck(mini._sub.text() == "周杰伦", "B2. 没歌词时退回歌手")

print("\n[C] 歌名不再来回晃", flush=True)
mini.set_state("一首特别特别长的歌曲名称用来触发跑马灯滚动效果测试", "x", True, None)
mini._title._timer.stop()
mini._title._on_tick()
mini._title._on_tick()
_off = mini._title._offset
ck(_off > 0, f"C1. 长歌名开始左移（offset={_off}）")
mini.set_state("一首特别特别长的歌曲名称用来触发跑马灯滚动效果测试", "x", True, None)
ck(mini._title._offset == _off,
   f"C2. 5Hz 重复 setText 不再把偏移归零（{_off} → {mini._title._offset}）")
mini.set_state("换一首歌", "y", True, None)
ck(mini._title._offset == 0.0, "C3. 真的换歌才回到起点")

print("\n[D] 音量：悬停出条 / 点击静音 / 真正生效", flush=True)
fake = _FakeShell(mini)
mc = ModeController.__new__(ModeController)
mc.shell = fake
mc._wire_mini()
ck(mini._vol_pop.isHidden(), "D1. 初始音量条不显示")
QApplication.sendEvent(mini.btn_volume, QEvent(QEvent.Enter))
app.processEvents()
ck(mini._vol_pop.isVisible(), "D2. 鼠标移上去就弹出音量条")
QApplication.sendEvent(mini.btn_volume, QEvent(QEvent.Leave))
ck(mini._vol_hide_timer.isActive(), "D3. 移开先起 260ms 延时（不闪）")
mini._vol_pop.hide()

mini._vol_slider.setValue(42)
app.processEvents()
ck(mini._volume == 42 and fake.vol == 42,
   f"D4. 拖滑块真的下发到播放器（mini={mini._volume}, shell={fake.vol}）")

mini.set_state("歌", "手", True, None, volume=42, muted=False)
mini.btn_volume.click()
app.processEvents()
ck(fake.mutes == 1 and mini._muted, "D5. 点击音量 = 静音（已下发到主壳）")
ck(mini.btn_volume.property("iconName") == "volume_x",
   f"D6. 静音后图标变静音（{mini.btn_volume.property('iconName')}）")
mini.btn_volume.click()
app.processEvents()
ck(fake.mutes == 2 and not mini._muted, "D7. 再点一次取消静音")

# §8.294（用户）：竖向音量条的方向 —— 已填充色在**下**（0 → 当前音量），
# 上方（接近 100% 那半段）必须是未填充色。这里直接抓渲染像素判。
try:
    import theme as _theme_p
except ImportError:  # pragma: no cover
    from core import theme as _theme_p
mini._vol_slider.setValue(50)
mini._show_volume_popup()
app.processEvents()
app.processEvents()
_simg = mini._vol_slider.grab().toImage()
_cx = _simg.width() // 2
_top = _simg.pixelColor(_cx, 6)
_bot = _simg.pixelColor(_cx, _simg.height() - 8)
_tc = _theme_p.theme_colors(bool(mini.dark_mode))
ck(_bot.name().lower() == _tc["accent"].name().lower()
   and _top.name().lower() == _tc["surface2"].name().lower(),
   f"D8. 音量条下方=填充色、上方=未填充色（上 {_top.name()} / 下 {_bot.name()}）")
mini._vol_pop.hide()

print("\n[E] 右键菜单：EQ / 桌面歌词 / 播放模式", flush=True)


class _FakePW:
    def __init__(self):
        self.loop = None

    def desktop_lyric_on(self):
        return False

    def taskbar_lyric_mode(self):
        return "minimized"

    def set_loop_mode(self, mode):
        self.loop = mode


class _MenuShell(QWidget):
    def __init__(self, m):
        super().__init__()
        self._mini = m
        self.dark_mode = True
        self.eq_opened = 0
        self.lyric_switches = []
        self.pw = _FakePW()
        self.q = type("_Q", (), {"audio_loop_mode": "list"})()

    def _queue(self):
        return self.q

    def _show_eq(self):
        self.eq_opened += 1

    def _toggle_desktop_lyric(self, on):
        self.lyric_switches.append(bool(on))


_seen = {}


class _ProbeMenu(QMenu):
    """探针用菜单：`exec` 不进入模态循环，只记下内容（模态 exec 会把离屏探针挂住）。"""

    def exec(self, *_a, **_k):
        _seen["actions"] = list(self.actions())
        return None


sh = _MenuShell(mini)
mc2 = ModeController.__new__(ModeController)
mc2.shell = sh
mc2.player_win = sh.pw
mc2._mode = "mini"
mc2._mini_topmost = False
mc2._menu = lambda: _ProbeMenu(sh)
mc2._show_mini_menu(QPoint(10, 10))

_acts = _seen.get("actions", [])
_texts = [a.text() for a in _acts]
# 2026-11-23（用户）：迷你档右键只留「返回完整模式」，不再列「迷你模式」。
ck("返回完整模式" in _texts, f"E0a. 迷你右键有「返回完整模式」（{_texts}）")
ck("迷你" not in _texts and "完整" not in _texts,
   f"E0b. 不再列出「迷你」，旧的「完整」已改名（{_texts}）")
ck("EQ" in _texts, f"E1. 菜单里有「EQ」（{_texts}）")
ck("桌面歌词" in _texts, "E2. 菜单里有「桌面歌词」")
_loop = next((a.menu() for a in _acts if a.text() == "播放模式"), None)
ck(_loop is not None, "E3. 菜单里有「播放模式」子菜单")
_loop_texts = [a.text() for a in _loop.actions()] if _loop is not None else []
ck(_loop_texts == ["列表循环", "单曲循环", "单曲播放", "随机播放", "顺序播放"],
   f"E4. 五档循环模式齐全（{_loop_texts}）")
_checked = [a.text() for a in _loop.actions() if a.isChecked()] if _loop is not None else []
ck(_checked == ["列表循环"], f"E5. 当前模式打勾（{_checked}）")

next(a for a in _acts if a.text() == "EQ").trigger()
app.processEvents()
ck(sh.eq_opened == 1, "E6. 点「EQ」→ 打开均衡器")

_one = next(a for a in _loop.actions() if a.text() == "单曲循环")
_one.trigger()
app.processEvents()
ck(sh.pw.loop == "one", f"E7. 点「单曲循环」→ 真正写入播放模式（{sh.pw.loop}）")

_dl = next(a for a in _acts if a.text() == "桌面歌词")
_dl.setChecked(True)
app.processEvents()
ck(sh.lyric_switches == [True], f"E8. 勾「桌面歌词」→ 下发开关（{sh.lyric_switches}）")

print("\n" + "=" * 60)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  FAILED: " + f)
mini.close()
sys.exit(1 if FAIL else 0)
