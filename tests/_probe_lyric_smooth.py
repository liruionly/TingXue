# -*- coding: utf-8 -*-
r"""§8.154 主窗歌词：**逐字补间**（不一顿一顿）+ **提前/延迟生效**（与桌面歌词同一个值）。
§8.156 追加：**暂停/停止时进度必须站住**（用户："像个横向电平表一样"）。

用户三条：
  1. "主窗口的歌词，逐字显示的时候感觉一顿一顿的，不丝滑"
     → 实测引擎 `position_changed` ≈10Hz，而主窗歌词原来只在 200ms 那拍取位置 = **5 步/秒**、
       一步跳约 3.3 个字。改法：接引擎位置 + 33ms **补间**（只补进度，行号仍用引擎原值）。
  2. "提前和延迟歌词时间对主窗口歌词不生效"
     → 偏移原来只活在桌面歌词窗里。改法：桌面歌词窗发 `offset_changed`（**只镜像、不落盘**），
       `main` 转给主窗歌词。
  3. "停止或暂停播放时，歌词仍不停的染色半个字（像个横向电平表一样）"
     → 补间拿本地时钟外推，引擎一停位置不推进，外推攒成"高水位"又被当回退清零 = 5Hz 锯齿
       （实测摆幅 0.038 句宽）。改法：`set_playing(False)` 立刻停节拍 + 退回引擎真值；
       另有"位置连续 500ms 没变过"的兜底闸 + `_TWEEN_LEAD_MS` 封顶。

用法：python tests\_probe_lyric_smooth.py
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)
os.environ["QT_QPA_PLATFORM"] = "offscreen"      # 纯逻辑，不用真窗口
os.environ["AV_HOTKEYS"] = "0"                   # 别在测试期间占键盘组合

import config  # noqa: E402

config.AV_CONFIG_FILE_PATH = os.path.join(tempfile.mkdtemp(prefix="mp_smooth_"), "cfg.json")
config.UI_SHELL = True
with open(config.AV_CONFIG_FILE_PATH, "w", encoding="utf-8") as _f:
    json.dump({"dark_mode": False}, _f)

from PySide6.QtWidgets import QApplication  # noqa: E402

import main as MP  # noqa: E402
import ui.ui_info_panel as ip  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


app = QApplication([])


def pump(seconds, dt=0.002):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        app.processEvents()
        time.sleep(dt)


# ==================================================== [A] 补间（丝滑）
print("\n[A] 逐字补间：30fps 推进（不再 5 步/秒）", flush=True)
lbl = ip.LyricLabel()
lbl.resize(420, 44)
_LINES = [(0, "第一句歌词十个字"), (3000, "第二句歌词十个字"),
          (6000, "第三句歌词十个字"), (9000, "第四句")]
lbl.set_lines(_LINES)
lbl.set_playing(True)          # §8.156：假装引擎在播（真链路里由 engine.state_changed 报进来）


def drive_and_count(hz_ms=100, seconds=1.2):
    """按 `hz_ms` 喂引擎位置 + 跑事件循环，统计**真实重绘**次数与每步 frac 跳幅。"""
    stamps = []
    orig = lbl.update

    def _counting(*a, **k):
        stamps.append(lbl.karaoke_fraction())
        return orig(*a, **k)

    lbl.update = _counting
    try:
        t0 = time.perf_counter()
        nxt = 0.0
        while True:
            now = time.perf_counter() - t0
            if now > seconds:
                break
            if now >= nxt:
                lbl.set_position(int(now * 1000))       # 假装引擎在报位置
                nxt += hz_ms / 1000.0
            app.processEvents()
            time.sleep(0.002)
    finally:
        lbl.update = orig
    jumps = [abs(stamps[i + 1] - stamps[i]) for i in range(len(stamps) - 1)]
    return len(stamps), (max(jumps) if jumps else 0.0)


lbl.set_position(600)          # 先热一下（免得第一步是 0 → 当前进度那种大跳）
pump(0.06)
_n, _jump = drive_and_count(100, 1.2)
_rate = _n / 1.2
ck(_rate >= 15.0,
   f"A1. 引擎按 **10Hz** 喂位置时，歌词每秒真重绘 {_rate:.1f} 次"
   f"（改前是 5 次/秒那一拍 —— 补间接上了）")
ck(_jump <= 0.03,
   f"A2. **单步跳幅**最大 {_jump:.4f} 句宽（一句 10 字 → 约 {_jump * 10:.2f} 个字）"
   f"；改前 5Hz 时每步 0.066（约 0.66 个字×字距），10Hz 直喂也有 0.033")

# 行号只用引擎原值：补间超前也不能把歌词提前切走
lbl.set_lines([(0, "AAAAA"), (1000, "BBBBB"), (2000, "CCCCC")])
lbl.set_position(980)
pump(0.30)                     # 补间把"进度"推到 980+200（`_TWEEN_LEAD_MS` 封顶）> 1000
ck(lbl.current_index() == 0,
   f"A3. 补间只喂进度、**行号仍看引擎原值**：980ms 时补到 1180ms（已越过下一句的 1000ms）"
   f"也不提前切走（当前行号 {lbl.current_index()}）")
lbl.set_position(1400)
pump(0.05)
ck(lbl.current_index() == 1, f"A4. 但引擎真到 1400ms 时立刻换行（行号 {lbl.current_index()}）")

# 单调不回退
lbl.set_position(1500)
pump(0.08)
_f1 = lbl.karaoke_fraction()
lbl.set_position(1494)         # 引擎回退 6ms（真实抖动）
pump(0.08)
_f2 = lbl.karaoke_fraction()
ck(_f2 >= _f1 - 1e-9,
   f"A5. 引擎位置回退几毫秒时**已唱边界不倒着走**（{_f1:.4f} → {_f2:.4f}）")

# 引擎停报位置 → 节拍自己停，不 30fps 空转
lbl.set_position(1500)
pump(0.06)
ck(lbl._tween.isActive(), "A6. 有位置进来时补间节拍是开着的")
pump(0.9)
ck(not lbl._tween.isActive(),
   "A7. 引擎 0.9 秒没报位置（暂停/停止）→ 节拍**自己停掉**（不空转）")
_n2, _ = drive_and_count(100, 0.5)
ck(_n2 > 0, f"A8. 再来位置时又能重新起搏（这 0.5 秒里重绘 {_n2} 次）")

# ============================================ [C] §8.156 暂停/停止时进度必须**站住**
print("\n[C] 暂停/停止：已唱边界不许自己往前扫", flush=True)


def feed(label, seconds, step_ms, pos_fn, dt=0.008):
    """按时钟喂位置 + 跑事件循环，返回这段里 `frac` 的 **(最小, 最大)**。

    `pos_fn(流逝毫秒)` 返回该时刻引擎报的位置 —— 传 `lambda ms: int(ms)` 就是"在播"；
    传一个常量就是"暂停/停止"（引擎不再推进，但 200ms 那拍兜底仍会按**同一位置**调进来）。
    """
    seen = []
    t0 = time.perf_counter()
    nxt = 0.0
    while time.perf_counter() - t0 < seconds:
        now = time.perf_counter() - t0
        if now >= nxt:
            label.set_position(int(pos_fn(now * 1000)))
            nxt += step_ms / 1000.0
        app.processEvents()
        seen.append(label.karaoke_fraction())
        time.sleep(dt)
    return min(seen), max(seen)


def _mk():
    x = ip.LyricLabel()
    x.resize(420, 44)
    x.set_lines([(0, "笑纳 - 花僮十个字"), (5000, "下一句")])     # 一句 5 秒
    x.set_playing(True)                                        # 引擎在播
    return x


# C1：先确认"在播"时进度确实在走 —— 否则下面那条"站住"就是假绿
lbl2 = _mk()
_f0 = lbl2.karaoke_fraction()
_lo0, _hi0 = feed(lbl2, 0.6, 100, lambda ms: ms)
ck(_hi0 > _f0 + 0.02,
   f"C1. 在播时进度确实在推进（0.6 秒里走到 {_hi0:.4f}，起点 {_f0:.4f}）")

# C2：暂停（引擎报 playing=False）—— 位置**冻结在暂停那一刻**，但兜底仍按同一位置调进来
_frozen = 600
lbl2.set_position(_frozen)
lbl2.set_playing(False)                    # ← engine.state_changed(False)
_lo1, _hi1 = feed(lbl2, 1.6, 200, lambda ms: _frozen)
ck(_hi1 - _lo1 <= 0.01,
   f"C2. 暂停后**站住**：1.6 秒里摆幅只有 {_hi1 - _lo1:.4f}（{_lo1:.4f}~{_hi1:.4f}）"
   "—— 改前是本地时钟外推攒成高水位、再被判回退清零，5Hz 锯齿扫过 0.038 句宽（用户实报）")

# C3：兜底闸 —— 调用方**忘了**播报播放态时，只看"引擎位置有没有变过"也得站住
lbl3 = _mk()
feed(lbl3, 0.6, 200, lambda ms: 600)                        # 先让它跑一会儿，使"位置没变过"成立
_lo3, _hi3 = feed(lbl3, 0.8, 200, lambda ms: 600)
ck(_hi3 - _lo3 <= 0.01,
   f"C3. 没人播报播放态也能靠『位置没变过』站住（摆幅 {_hi3 - _lo3:.4f}）")

# C4：恢复播放（state_changed(True)）后又能推进 —— 别把节拍永久关掉
lbl2.set_playing(True)
_before = lbl2.karaoke_fraction()
_lo4, _hi4 = feed(lbl2, 0.6, 100, lambda ms: _frozen + int(ms))
ck(_hi4 > _before + 0.02,
   f"C4. 恢复播放后进度继续走（{_before:.4f} → {_hi4:.4f}）")

# ==================================================== [B] 偏移（提前/延迟）
print("\n[B] 歌词偏移：主窗歌词生效，且与桌面歌词同一个值", flush=True)
lbl.set_lines(_LINES)
lbl.set_lyric_offset(0)
lbl.set_position(2900)
ck(lbl.current_index() == 0 and lbl.lyric_offset() == 0,
   f"B1. 偏移 0 时 2900ms 还在第一句（行号 {lbl.current_index()}）")
lbl.set_lyric_offset(+200)     # 提前 0.2s → 判定位置 = 2900+200 = 3100
ck(lbl.current_index() == 1,
   f"B2. **提前 200ms** → 同一时刻已经进第二句（行号 {lbl.current_index()}）"
   "—— 改前主窗歌词完全不理会这个值")
_lbl_f = lbl.karaoke_fraction()
lbl.set_lyric_offset(-200)     # 延迟 0.2s → 回到 2700
ck(lbl.current_index() == 0,
   f"B3. **延迟**回去 → 又回到第一句（行号 {lbl.current_index()}）")
ck(_lbl_f >= 0.0 and lbl.lyric_offset() == -200,
   f"B4. `lyric_offset()` 如实汇报（{lbl.lyric_offset()}）")

# ---- 真链路：桌面歌词窗改偏移 → 主窗歌词跟着变 ----
player = MP.MusicPlayerApp(app)
player.set_desktop_lyric(True)
pump(0.4)
w = player._dl_window()
_before = player.player_win.lyric_offset()
w.nudge_offset(+500)                       # 等价于工具条「提前0.5s」
pump(0.15)
ck(player.player_win.lyric_offset() == _before + 500,
   f"B5. 桌面歌词窗「提前0.5s」→ 主窗歌词偏移 {_before} → "
   f"{player.player_win.lyric_offset()}")
ck(w.canvas.offset_ms == _before + 500,
   f"B6. 桌面歌词窗自己也变了（{w.canvas.offset_ms}）—— 两边同一个值")
player._on_desktop_lyric_action("offset_delay")     # 主窗歌词区右键菜单那条路
pump(0.15)
ck(player.player_win.lyric_offset() == _before + 500 - int(config.DL_OFFSET_STEP_MS),
   f"B7. 主窗歌词区右键「歌词延迟0.5秒」也生效（→ "
   f"{player.player_win.lyric_offset()}）")
try:
    with open(config.AV_CONFIG_FILE_PATH, encoding="utf-8") as _cf:
        _cfg = json.load(_cf)
    ck("dl_offset_ms" not in _cfg and "lyric_offset_ms" not in _cfg,
       f"B8. 偏移仍然**一个字节都不落盘**（配置里没有 dl_offset_ms / lyric_offset_ms）")
except Exception as _e:  # noqa: BLE001
    ck(False, f"B8. 读配置失败：{_e}")

# ==================================== [D] §8.156 真链路：engine.state_changed → 主窗歌词
print("\n[D] 真链路：播放态真的接到了主窗歌词上", flush=True)
try:
    # ⚠ 直连信号是**同步**的，emit 里就调到了 —— 这里**不能 pump**：`_refresh` 那拍兜底
    #   会按 `engine.is_playing()`（此刻没有音频 = False）把它纠回去，那是探针造的假不一致。
    player.engine.state_changed.emit(True)         # 引擎说"开始播"
    _on = player.player_win.lyric_playing()
    player.engine.state_changed.emit(False)        # 引擎说"暂停/停止"
    _off = player.player_win.lyric_playing()
    ck(_on and not _off,
       f"D1. **engine.state_changed → 主窗歌词**（True→{_on}，False→{_off}）")
    pump(0.05)
    ck(not player.player_win.info.lyric._tween.isActive(),
       "D2. 暂停后补间节拍确实停了（不 30fps 空转）")
except Exception as _e:  # noqa: BLE001
    ck(False, f"D1/D2. 真链路失败：{_e}")

print()
print("=" * 84)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 84)
sys.stdout.flush()
player.quit()
os._exit(0 if not FAIL else 1)
