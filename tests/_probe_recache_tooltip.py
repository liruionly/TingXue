# -*- coding: utf-8 -*-
r"""§8.188：在线列表右键「重新缓存」+ 黑夜模式悬浮框（QToolTip）配色。

用户两条：
  1. "歌单、排行榜、收藏等列表，右键增加"重新缓存"项，防止遇到坏链接到同一首歌时，
      标红源后能重新正确播放。"
  2. "所有黑夜模式时的悬浮框均为白底黑字，改成与黑夜模式相符的白字透明底。"

判据分三组：
  [A] 缓存层：`lx_url_cache.invalidate_song()` 按 `平台:id:` 前缀**整首**清（含全部音质）、
      不动别的歌；`lx_bridge.invalidate_url_cache_song()` 转发。
  [B] 右键菜单 + 真链路：菜单里真的有「重新缓存」（歌单行那种"不是歌"的行**没有**）；
      点它 → 清两层缓存 + 重解析写回新地址 + 清本会话的"失效"标记 + 状态行如实汇报。
  [C] 悬浮框：`config.tooltip_qss()` 深/浅两套；应用级 QSS 真的装上了 `QToolTip`；
      **像素级**：真弹一个 tooltip，黑夜=深底、白天=浅底（拿不到 tooltip 窗口时记 SKIP）。

用法：python tests\_probe_recache_tooltip.py
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["AV_HOTKEYS"] = "0"

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QListWidgetItem, QToolTip  # noqa: E402

import config  # noqa: E402

_PERSIST = tempfile.mkdtemp(prefix="mp_rc_")
config.AV_PERSIST_DIR = _PERSIST
config.AV_CONFIG_FILE_PATH = os.path.join(_PERSIST, "cfg.json")
config.UI_SHELL = True

import main as MP                          # noqa: E402
import core.lx_audio_cache as AC           # noqa: E402
import core.lx_bridge as LB                # noqa: E402
import ui.ui_online_music as OM            # noqa: E402

# ⚠ `lx_url_cache` 也是"双路导入"的受害者：`lx_bridge` 里 `import lx_url_cache` 拿到的顶层那一份，
# 与本探针 `import core.lx_url_cache` **不是同一个模块对象**（两份 `_mem` 各存各的）。
# 而功能链路（`resolve_url` / `invalidate_url_cache_song`）**全走 `lx_bridge._url_cache`** ——
# 所以这里直接用那一份，否则断言打在一个空缓存上（第一版就是这么假红的）。
UC = LB._url_cache

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  SKIP  " + msg, flush=True)


app = QApplication([])


def pump(sec, dt=0.01):
    t0 = time.monotonic()
    while time.monotonic() - t0 < sec:
        app.processEvents()
        time.sleep(dt)


# ==================================================== [A] 缓存层
print("\n[A] `invalidate_song`：按前缀整首清（全部音质），不误伤别的歌", flush=True)
UC.clear()
UC.put("kw", "1", "320k", "http://bad/1.mp3", "srcA")
UC.put("kw", "1", "flac", "http://bad/1.flac", "srcA")
UC.put("kw", "1", "", "http://bad/1.raw", "srcB")
UC.put("kw", "2", "320k", "http://ok/2.mp3", "srcC")
UC.put("tx", "1", "320k", "http://ok/tx1.mp3", "srcD")
_n = UC.invalidate_song("kw", "1")
ck(_n == 3,
   f"A1. 一次清掉这首歌的 **3 个音质**（320k/flac/空）（实际返回 {_n}）")
ck(UC.get("kw", "1", "320k") is None and UC.get("kw", "1", "flac") is None
   and UC.get("kw", "1", "") is None,
   "A2. 三个音质条目都没了")
ck(bool(UC.get("kw", "2", "320k")) and bool(UC.get("tx", "1", "320k")),
   "A3. **别的歌 / 别的平台**的原样留着（同 id 的 tx 也没被误删）")
ck(UC.invalidate_song("kw", "") == 0 and UC.invalidate_song("", "1") == 0,
   "A4. 缺 platform/id 时返回 0、不崩")
UC.put("kw", "1", "320k", "http://bad/1.mp3", "srcA")
ck(LB.invalidate_url_cache_song("kw", "1") == 1 and UC.get("kw", "1", "320k") is None,
   "A5. `lx_bridge.invalidate_url_cache_song()` 转发正常（清 1 条）")
UC.clear()

# ==================================================== [B] 右键菜单 + 真链路
print("\n[B] 右键「重新缓存」：菜单有它 + 真链路清缓存并重解析", flush=True)


class _Act:
    def __init__(self, text):
        self.text = text

    def setToolTip(self, _s):
        pass

    def setEnabled(self, _b):
        pass


class _FakeMenu:
    """假 QMenu：只记录文案（真菜单在探针里模态弹出会卡死），按 `pick` "点"一项。"""
    pick = None
    labels = []
    qss = None

    def __init__(self, parent=None):
        _FakeMenu.labels = []
        self._acts = []

    def setStyleSheet(self, s):
        _FakeMenu.qss = s

    def addAction(self, text):
        a = _Act(text)
        self._acts.append(a)
        _FakeMenu.labels.append(text)
        return a

    def addSeparator(self):
        _FakeMenu.labels.append("——")

    def addMenu(self, text):
        """子菜单（「添加到列表」）：只记父项文案，子项仍记进同一份 labels。"""
        _FakeMenu.labels.append(text)
        return self

    def exec(self, _pos):                       # noqa: A003（模仿 Qt 命名）
        if _FakeMenu.pick is None:
            return None
        for a in self._acts:
            if a.text == _FakeMenu.pick:
                return a
        return None


player = MP.MusicPlayerApp(app)
player.show()
pump(0.8)
ow = player.online_win

_SONG = {"platform": "kw", "id": "88888", "name": "测试歌", "artist": "测试歌手",
         "qualitys": ["320k"], "extra": {}}
_it = QListWidgetItem("测试歌 - 测试歌手")
_it.setData(Qt.UserRole, dict(_SONG))
ow.list.addItem(_it)
pump(0.2)
_pos = ow.list.visualItemRect(_it).center()
ck(not ow.list.visualItemRect(_it).isEmpty(), "B0. 前置：列表里有行且算得出行矩形")

OM.QMenu = _FakeMenu
_FakeMenu.pick = None
ow._on_context_menu(_pos)
ck("重新缓存" in _FakeMenu.labels,
   f"B1. 歌曲行右键菜单里有「重新缓存」（菜单项：{_FakeMenu.labels}）")
# §2026-11-09（用户第 5 条）：右键菜单 = 播放/稍后播放 | 搜索 | 下载到/重新缓存 | 收藏 | 添加到列表
ck("稍后播放" in _FakeMenu.labels,
   f"B1a. 歌曲行右键有「稍后播放」（菜单项：{_FakeMenu.labels}）")
_i_dl = _FakeMenu.labels.index("下载到...") if "下载到..." in _FakeMenu.labels else -1
ck(_i_dl >= 0 and _i_dl + 1 < len(_FakeMenu.labels)
   and _FakeMenu.labels[_i_dl + 1] == "重新缓存",
   f"B1b. 「重新缓存」紧跟在「下载到...」下方（{_FakeMenu.labels}）")
ck("下载并剪辑" not in _FakeMenu.labels,
   f"B1c. 旧的「下载并剪辑」已移除（{_FakeMenu.labels}）")

# 歌单行（不是歌）不该给这一项
_it2 = QListWidgetItem("某个歌单")
_it2.setData(OM._ROLE_PL_ROW, True)
ow.list.addItem(_it2)
pump(0.2)
_pos2 = ow.list.visualItemRect(_it2).center()
ow._on_context_menu(_pos2)
ck(_FakeMenu.labels == ["打开该歌单"],
   f"B2. **歌单行**（不是歌）仍然只有「打开该歌单」、没有重新缓存（{_FakeMenu.labels}）")
ow.list.takeItem(ow.list.row(_it2))

# ---- 真链路：预置"坏缓存" → 点「重新缓存」→ 清掉并写回新地址 ----
UC.clear()
UC.put("kw", "88888", "320k", "http://bad/old.mp3", "badSrc")
UC.put("kw", "88888", "flac", "http://bad/old.flac", "badSrc")
tmpf = os.path.join(_PERSIST, "cached.mp3")
with open(tmpf, "wb") as f:
    f.write(b"ID3" + b"\0" * 64)
_ac_ok = AC.put("kw", "88888", tmpf, quality="320k", title="测试歌")
ck(bool(_ac_ok) and bool(AC.get("kw", "88888")),
   f"B3. 前置：整首音频缓存已就位（`get` 能读到：{bool(AC.get('kw', '88888'))}）")

_hits = []
_real_ensure = LB.ensure_server
_real_get = LB._http_get


def _stub_get(path, params, **kw):
    """只桩 HTTP 那一层 —— 让**真的** `resolve_url` 跑（清缓存→解析→写回缓存）都真发生。"""
    if path == "/url":
        _hits.append(dict(params))
        return {"url": "http://good/new.mp3", "viaSource": "goodSrc",
                "quality": "320k", "engine": ""}
    raise AssertionError("探针只桩了 /url，收到 " + str(path))


LB.ensure_server = lambda *a, **k: None          # 别真去拉桥接进程
LB._http_get = _stub_get
try:
    ow._fav_failed.add(OM._fav.key_for("kw", "88888"))
    ow._fav_ready.add(OM._fav.key_for("kw", "88888"))
    _FakeMenu.pick = "重新缓存"
    ow._on_context_menu(_pos)
    _t0 = time.monotonic()
    while time.monotonic() - _t0 < 6 and not _hits:
        pump(0.05)
    pump(0.4)                                   # 让 worker 结果经信号回到 UI 线程
finally:
    LB.ensure_server = _real_ensure
    LB._http_get = _real_get

_new = UC.get("kw", "88888", "320k") or {}
ck(_hits and _hits[0].get("id") == "88888",
   f"B4. 点了「重新缓存」→ 真的发起了重解析（id={_hits[0].get('id') if _hits else '—'}）")
ck(UC.get("kw", "88888", "flac") is None,
   "B5. 旧缓存被**整首**清掉（flac 那条也没了）")
ck(_new.get("url") == "http://good/new.mp3",
   f"B6. 新地址已写回缓存（{_new.get('url')}）—— 下次点播秒开且是对的")
ck(not AC.get("kw", "88888"),
   "B7. 整首音频缓存也清掉了（防「坏的是缓存下来那份文件」）")
ck(OM._fav.key_for("kw", "88888") not in ow._fav_failed
   and OM._fav.key_for("kw", "88888") not in ow._fav_ready,
   "B8. 本会话的「失效 / 已就绪」标记都清了（续播不再跳过它）")
_st = ow.lbl_status.text()
ck(("重新解析" in _st) and ("新地址" in _st),
   f"B9. 状态行如实汇报（「{_st}」）")

# 没有 id 的歌：给提示、不崩
_FakeMenu.pick = None
_bad = QListWidgetItem("无 id 的歌")
_bad.setData(Qt.UserRole, {"platform": "kw", "name": "无 id"})
ow.list.addItem(_bad)
pump(0.2)
ow._recache_song(_bad)
ck("无法重新缓存" in ow.lbl_status.text(),
   f"B10. 没 id 时给提示、不发起任务（「{ow.lbl_status.text()}」）")
ow.list.takeItem(ow.list.row(_bad))
OM.QMenu = __import__("PySide6.QtWidgets", fromlist=["QMenu"]).QMenu

# ==================================================== [C] 悬浮框（QToolTip）
print("\n[C] 悬浮框：黑夜=透明深底白字，白天=白底深字", flush=True)
_dark_qss = config.tooltip_qss(True)
_light_qss = config.tooltip_qss(False)
ck("QToolTip" in _dark_qss and "rgba(42, 42, 46" in _dark_qss
   and "#ececee" in _dark_qss,
   "C1. 黑夜配方：`QToolTip` + 半透明深底 + 浅色字")
ck("QToolTip" in _light_qss and "rgba(255, 255, 255" in _light_qss
   and "#333333" in _light_qss,
   "C2. 白天配方：白底深字（亮暗两套一致）")

player._apply_app_qss(True)
pump(0.1)
ck("QToolTip" in app.styleSheet(),
   "C3. 应用级 QSS 真的装上了 `QToolTip`（tooltip 是独立顶层窗，只能从这里进去）")
ck(config.button_qss(True) in app.styleSheet(),
   "C4. 原来那段按钮配方没被挤掉（两段是拼在一起的）")


def _grab_tip(text):
    """弹一个真 tooltip 并抓它的像素（拿不到窗口 → None）。"""
    QToolTip.hideText()
    pump(0.05)
    QToolTip.showText(QPoint(300, 300), text)
    pump(0.35)
    for w in app.topLevelWidgets():
        try:
            if w.isVisible() and w.metaObject().className() == "QTipLabel":
                return w.grab().toImage()
        except Exception:  # noqa: BLE001
            pass
    return None


def _dominant(img):
    """取最常出现的 RGB（与 `_probe_list_online_search` 同款）。"""
    from collections import Counter
    cnt = Counter()
    for y in range(0, img.height(), max(1, img.height() // 12)):
        for x in range(0, img.width(), max(1, img.width() // 12)):
            c = img.pixelColor(x, y)
            cnt[c.name()] += 1
    return cnt.most_common(1)[0][0] if cnt else ""


player._apply_app_qss(True)
_img = _grab_tip("悬浮提示测试")
if _img is None:
    skip("C5. 离屏平台没拿到 tooltip 窗口（像素测跳过）")
else:
    _c = _dominant(_img)
    _r, _g, _b = int(_c[1:3], 16), int(_c[3:5], 16), int(_c[5:7], 16)
    ck((_r + _g + _b) / 3 < 90,
       f"C5. 黑夜 tooltip 底色**是深的**（实测 {_c}，不是白底黑字）")
QToolTip.hideText()
pump(0.1)
player._apply_app_qss(False)
_img2 = _grab_tip("悬浮提示测试")
if _img2 is None:
    skip("C6. 白天 tooltip 像素测跳过（窗口没拿到）")
else:
    _c2 = _dominant(_img2)
    _r2, _g2, _b2 = int(_c2[1:3], 16), int(_c2[3:5], 16), int(_c2[5:7], 16)
    ck((_r2 + _g2 + _b2) / 3 > 180,
       f"C6. 白天 tooltip 仍是浅底（实测 {_c2}）")
QToolTip.hideText()

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}"
      + (f"（另有 SKIP {len(SKIP)}）" if SKIP else ""))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
