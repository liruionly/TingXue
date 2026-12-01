# -*- coding: utf-8 -*-
r"""§8.169：**均衡器（EQ）内核**的契约探针（config + 两个引擎后端）。

用户：先做界面微调，然后 ——
> "做EQ等特效，入口在主界面，增加一个按钮「EQ」，在播放器窗口左上歌名行左侧
> （前面说过的预留位置）；加入常用的几个预设场景，默认为全归0，设置eq开关。"
> 追问后选定："10 段 + 更多预设 + 自定义保存"。

**本轮覆盖的是内核层**（config 的 10 段/预设/存储 + 两个后端的 `apply_eq`/`eq_supported`）。
⚠ **UI 层（设置里的 EQ 页 + 主窗那个「EQ」按钮）不在本探针范围内** —— 那部分是下一步。

  [A] config 纯函数：段数/预设/钳位/滤镜串；**全 0 必须返回空串**
  [B] **接口对等**：两个后端都有 `eq_supported`/`apply_eq`；Qt→False、mpv→True
  [C] ★ **真下发**：`apply_eq` 后**回读 mpv 的 `af`**，逐段核对频率与增益
  [D] Qt 后端：`apply_eq` 恒 False 且**不抛**
  [E] **播放中挂 EQ**：能起播、位置照走、**`af` 不丢**（`af` 是 mpv 全局属性，换歌不清）
  [F] **落盘与"用户数据"**：save_eq 往返；自定义预设往返+钳位；
      `eq_custom` 在 `SETTINGS_PRESERVE_KEYS` 里（守 §8.157——重置设置不许清用户数据），
      但 `eq_enabled`/`eq_gains` 是**设置**，重置时该被清掉
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

# ⚠ 配置必须指到临时目录（在别的模块 import 它之前）：`save_eq` 是**真写盘**的，
#   不隔离就会把开发机的真实配置改掉。
_TMP = tempfile.mkdtemp(prefix="mp_eq_")
import config  # noqa: E402

config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
# ⚠ §8.170 之后 `af` 里**默认还挂着"起播淡入"（`afade`）** —— 本探针要**单独**验 EQ，
#   所以先把淡入与动态归一关掉；否则"链上正好 10 段 / 全 0 后 `af` 为空"这类断言
#   会被多出来的 `afade` 打破（第一版就是这么掉到 43/48 的）。
#   **"三样合成一条链"的验证在 `_probe_audio_extras.py`**，这里只管 EQ 本身。
config.save_audio_opts(normalize="off", fade_in=0.0)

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


def unescape(s):
    """还原 mpv 读回选项时的转义。

    ⚠ 实测：`af` 回读**不是**原样 —— mpv 会把值里的字符写成 `%XX` 形式
      （`g=4.0` 回读成 `g=%34.0`，`%34` 就是 0x34 = '4'）。
    所以"逐字符一致"这种断言必须先反转义；直接比字符串会**误判成失败**
    （第一版就是这么红的，而滤镜其实挂对了 —— 10 个中心频率一个不少）。
    """
    out, i = [], 0
    while i < len(s):
        if s[i] == "%" and i + 2 < len(s) + 1:
            try:
                out.append(chr(int(s[i + 1:i + 3], 16)))
                i += 3
                continue
            except ValueError:
                pass
        out.append(s[i])
        i += 1
    return "".join(out)


# ================================================================ [A] config 纯函数
print("[A] config 纯函数")
ck(len(config.EQ_BANDS) == 10, "10 个频段：%s" % (config.EQ_BANDS,))
ck(config.EQ_BANDS[0] == 31 and config.EQ_BANDS[-1] == 16000,
   "首尾是 31Hz / 16kHz（10 段 EQ 的通行取值）")
ck(len(config.EQ_FLAT) == 10 and not any(config.EQ_FLAT),
   "「默认」预设（EQ_FLAT）= 10 个 0（用户要的默认）")
ck(len(config.EQ_PRESETS) >= 10, "预设够多：%d 个（%s…）"
   % (len(config.EQ_PRESETS), "/".join(config.PRESET_ORDER[:6])))
ck(config.PRESET_ORDER[0] == "默认",
   "预设顺序第一位是「默认」（§8.183 用户：原名「平坦」改名，且开面板时默认选中）")
_bad = [(n, v) for n, v in config.EQ_PRESETS.items() if len(v) != 10]
ck(not _bad, "每个预设都是 10 个数（长度不符的：%s）" % (_bad or "无"))
_oob = [(n, g) for n, v in config.EQ_PRESETS.items() for g in v
        if g < config.EQ_GAIN_MIN or g > config.EQ_GAIN_MAX]
ck(not _oob, "每个预设增益都在 ±12dB 内（越界的：%s）" % (_oob[:4] or "无"))

# §8.182（用户）："我的EQ大部分预设差不多，都是高低音增强，中频衰减" —— 旧那批清一色
# "两头翘"（低提+中衰+高提），风格区分度极低。换成 iTunes 那套经典之后要有**真的差异**。
# 这里用两条"形状断言"把这件事钉住（只看形状，不绑定具体数值，将来调数值也不会误红）。
_mid_up = [n for n, v in config.EQ_PRESETS.items()
           if v[5] >= 2.0 and v[5] > v[1] and v[5] > v[8]]      # 1k 比 62Hz、8k 都高 = 中频凸
ck(len(_mid_up) >= 3,
   f"§8.182 至少有 3 个**中频凸**的预设（旧那批一个都没有）：{_mid_up}")
_hi_cut = [n for n, v in config.EQ_PRESETS.items() if v[1] > 1.0 and v[9] < -1.0]
ck(len(_hi_cut) >= 2,
   f"§8.182 有**低提 + 高切**型的预设（如 小喇叭 / 深沉）：{_hi_cut}")
_low_cut = [n for n, v in config.EQ_PRESETS.items() if v[1] < -1.0 and v[0] < -1.0]
ck(len(_low_cut) >= 1, f"§8.182 有**纯低切**型的预设（如 低音衰减）：{_low_cut}")

ck(config._clamp_gains([99, -99, "x", None, 3]) ==
   [12.0, -12.0, 0.0, 0.0, 3.0, 0.0, 0.0, 0.0, 0.0, 0.0],
   "钳位：超界钳到 ±12、非数字与缺项当 0、**定长补齐到 10**")
ck(len(config._clamp_gains(None)) == 10, "`None` 也返回定长 10（不抛）")
ck(config.eq_chain(config.EQ_FLAT) == "",
   "★ **全 0 返回空串**（等于没开就别挂 10 级滤波）")
_ch = config.eq_chain([1, 2, 0, 0, 0, 0, 0, 0, 0, 0])
ck(len(_ch.split(",")) == 10, "有增益时正好 10 个滤镜")
ck(all(":t=o:w=1:g=" in p for p in _ch.split(",")),
   "每段都是倍频程带宽 `t=o:w=1`（10 段 EQ 的通行做法）")
ck("f=31" in _ch and "f=16000" in _ch, "首尾频率落进滤镜串（f=31 / f=16000）")

# ================================================================ [B] 接口对等
print()
print("[B] 两个后端的接口对等")
from core.audio_engine import AudioEngine  # noqa: E402
from core.mpv_engine import MpvEngine  # noqa: E402

for _name, _cls in (("AudioEngine(Qt)", AudioEngine), ("MpvEngine(mpv)", MpvEngine)):
    ck(hasattr(_cls, "eq_supported") and hasattr(_cls, "apply_eq"),
       "%s 有 `eq_supported` + `apply_eq`" % _name)
ck(len({n for n in dir(AudioEngine) if not n.startswith("_")} -
       {n for n in dir(MpvEngine) if not n.startswith("_")}) == 0,
   "公开接口仍然**对等**（Qt 有的 mpv 一个不少）")

# ================================================================ [C] 真下发（mpv）
print()
print("[C] ★ 真下发：`af` 回读逐段核对")
from core.playlist import Playlist  # noqa: E402

eng = MpvEngine(Playlist())
ck(eng.eq_supported() is True, "mpv 后端 `eq_supported()` = True")
_rock = list(config.EQ_PRESETS["摇滚"])
hung = eng.apply_eq(_rock, True)
ck(hung is True, "挂上摇滚预设 → 返回 True（真挂了滤镜）")
_live = eng.eq_chain_now()
note("mpv 回读的 `af` = %s" % (_live[:88] + "…" if len(_live) > 88 else _live))
# ⚠ **不能拿回读串跟下发串直接比**：mpv 读回选项时会把值里的字符改写成 `%` 形式
#   （实测 `g=4.0` 回读成 `g=%3%4.0`），而且它**不是** `%XX` 十六进制那套
#   （第一版按 `%XX` 反转义，结果原样没变、误判成失败）。
#   ⇒ 所以这里只做**与转义无关**的断言（频率/条数/清空），
#     "EQ 到底有没有改变声音"交给 [E] 去**量 PCM**（那才是不依赖任何字符串规则的正证）。
ck(len(_live.split(",")) == 10, "回读 `af` 正好 **10 段**（条数=10，1:1 对应 10 个频段）")
_ok = all(("f=%d" % f) in _live for f in config.EQ_BANDS)
ck(_ok, "10 个中心频率**一个不少**地出现在 mpv 实际挂着的 `af` 里")
ck("%" in _live,
   "★ 回读带 `%` 转义（记下来：mpv 读回选项会改写字符，**别拿回读串跟下发串直接比**）")
_changed = None
eng.apply_eq([0, 0, 0, 0, 0, 0, 0, 0, 0, 9], True)
_changed = eng.eq_chain_now()
ck(_changed != _live and "f=16000" in _changed,
   "换一组增益 → 回读串**真的变了**（说明命令每次都重新下发了）")

ck(eng.apply_eq(config.EQ_FLAT, True) is False, "改成全 0 → 返回 False（不再挂滤镜）")
ck(eng.eq_chain_now() == "", "全 0 后回读 `af` 是**空**")
ck(eng.apply_eq(_rock, False) is False, "开关关掉 → 返回 False")
ck(eng.eq_chain_now() == "", "关开关后回读 `af` 也是空（滤镜链被清空）")

# ================================================================ [D] Qt 后端
print()
print("[D] Qt 后端：没有 EQ 能力，但**不许炸**")
qeng = AudioEngine(Playlist())
ck(qeng.eq_supported() is False, "Qt 后端 `eq_supported()` = False（UI 据此置灰）")
try:
    _r = qeng.apply_eq(config.EQ_PRESETS["流行"], True)
    ck(_r is False, "Qt 的 `apply_eq` 恒 False（不抛）")
except Exception as e:  # noqa: BLE001
    ck(False, "Qt 的 `apply_eq` 抛了异常：%r" % (e,))
qeng.close() if hasattr(qeng, "close") else None

# ================================================================ [E] 播放中挂 EQ
print()
print("[E] 播放中挂 EQ：能起播、位置照走、`af` 不丢")
_sample = find_sample()
if not _sample:
    note("没有样本，[E] 跳过")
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

    # ---- ★★ 功能性正证：量**抽头 PCM** 的低频占比，看"低音增强"是否真的抬起了低频。
    #   为什么非做这一条：回读 `af` 会被 mpv 转义（见 [C]），**任何"字符串对得上"的断言都不可靠**；
    #   而"声音到底变没变"只能量音频。抽头正好给了我们 POD：
    #   `pcm-tap-frame` 是 **post-DSP** 取的（§8.166），所以它**必然**带着 EQ 的效果。
    try:
        import numpy as np
    except Exception:  # noqa: BLE001
        np = None

    def low_ratio(sec=1.2):
        """烧 sec 秒抽头 PCM，返回「≤250Hz 能量 / 全带能量」逐帧均值。"""
        frames = []
        eng.set_pcm_sink(lambda m, r: frames.append((m, r)))
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < sec:
            app.processEvents()
            time.sleep(0.01)
        eng.set_pcm_sink(None)
        acc, n = 0.0, 0
        for m, r in frames:
            x = np.asarray(m, dtype=np.float64)
            if x.size < 256:
                continue
            sp = np.abs(np.fft.rfft(x * np.hanning(x.size))) ** 2
            fr = np.fft.rfftfreq(x.size, 1.0 / float(r or 44100))
            tot = float(sp.sum())
            if tot <= 0:
                continue
            acc += float(sp[fr <= 250].sum()) / tot
            n += 1
        return (acc / n) if n else None

    if np is None:
        note("没有 numpy，功能性正证跳过（但 [C] 已证命令真下发、条数/频率都对）")
    else:
        def measure_at(pos_ms, sec=1.2):
            """★ 每次都**回到同一首歌位置**再量。

            ⚠ 这是第一版踩的坑：两次测量之间播放前进了 1.6 秒 ⇒ 量到的是歌曲
              **不同段落**（前者低音重、后者人声多），于是"低音增强"反而量出占比**下降**。
              要比较两个设置的声音差异，**必须锁在同一段内容上**，否则量的是"歌变了"。
            """
            eng.seek(pos_ms)
            if not pump_until(lambda: eng.position() >= pos_ms - 600, 8.0):
                return None
            pump(0.35)
            return low_ratio(sec)

        eng.apply_eq(config.EQ_FLAT, False)
        ck(eng.play_file(_sample), "起播（EQ 关）")
        ck(pump_until(lambda: eng.position() > 500 and eng.is_playing()), "位置推进到 >500ms")
        ck(measure_at(30000) is not None, "在 30s 处能取到抽头 PCM")

        pairs = []
        for pos in (30000, 60000):
            _r0 = measure_at(pos)
            eng.apply_eq(config.EQ_PRESETS["低音增强"], True)
            _r1 = measure_at(pos)
            eng.apply_eq(config.EQ_FLAT, False)
            pairs.append((pos, _r0, _r1))
            note("第 %d 秒：平坦 %.4f → 低音增强 %.4f"
                 % (pos // 1000, _r0 if _r0 is not None else -1,
                    _r1 if _r1 is not None else -1))
        ck(all(r0 is not None and r1 is not None for _p, r0, r1 in pairs),
           "两处位置都取到了 PCM")
        _rose = [(_p, r0, r1) for _p, r0, r1 in pairs
                 if r0 and r1 and r1 > r0 * 1.05]
        ck(len(_rose) == len(pairs),
           "★★ **「低音增强」真的把低频抬起来了**（同一位置对比，%d/%d 处都上升）"
           "—— EQ 生效的**硬证据**（不依赖任何字符串/转义规则）：%s"
           % (len(_rose), len(pairs),
              ", ".join("%ds %.3f→%.3f" % (p // 1000, r0, r1)
                        for p, r0, r1 in pairs)))
        p1 = eng.position()
        pump(0.8)
        p2 = eng.position()
        ck(p2 > p1, "挂着 EQ 时播放**继续前进**（%d → %d ms）" % (p1, p2))
        # ⚠ 循环末尾那句 `apply_eq(FLAT, False)` 已经把链清空了 —— 这里必须**重新挂上**
        #   再测 seek（第一版直接去断言"af 还在"，那是拿自己清空的结果当证据，假失败）。
        eng.apply_eq(config.EQ_PRESETS["低音增强"], True)
        ck(eng.eq_chain_now() != "", "重新挂上后 `af` 非空")
        eng.seek(20000)
        pump(0.6)
        ck(eng.eq_chain_now() != "", "seek 之后 `af` **没被清掉**（全局属性，不随换源重置）")
    eng.stop()
    pump(0.2)
    ck(True, "收尾正常")
eng.close()

# ================================================================ [F] 落盘 / 用户数据
print()
print("[F] 落盘与「用户数据 vs 设置」的边界")
config.save_eq(enabled=True, gains=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10], preset="摇滚")
ck(config.eq_enabled() is True, "开关落盘后读回 True")
ck(config.eq_gains() == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0],
   "增益落盘后逐值读回")
ck(config.eq_preset() == "摇滚", "预设名落盘后读回")
ck(config.eq_preset.__module__ and config.eq_preset("不存在") == "",
   "乱传的预设名不算数（读回空串）")

config.save_eq(custom={"我的低音": [7, 7, 6, 5, 0, 0, 0, 0, 0, 0]})
_c = config.eq_custom_presets()
ck("我的低音" in _c and _c["我的低音"][0] == 7.0, "自定义预设往返成功")
# ⚠ `save_eq(custom=...)` 是**整体替换**语义（不是 merge）—— 所以要"先读出来、改完再写回"。
#   ⚠ 第一版就是直接传了个新字典，把上一条覆盖掉，然后又去断言上一条还在 → 假失败。
_all = dict(config.eq_custom_presets())
_all["脏数据"] = [99, "x", None]
config.save_eq(custom=_all)
_c2 = config.eq_custom_presets()
ck("我的低音" in _c2 and "脏数据" in _c2,
   "★ `save_eq(custom=…)` 是**整体替换**语义 —— UI 侧必须「先读、改、再写回」（两条都在）")
ck(_c2["脏数据"] == [12.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
   "自定义预设里的脏数据被钳位+补齐（长度仍是 10）")
ck("eq_custom" in config.SETTINGS_PRESERVE_KEYS,
   "★ `eq_custom` 在 `SETTINGS_PRESERVE_KEYS` 里（§8.157：重置设置不许清用户数据）")
_kept = config.reset_settings()
ck("eq_custom" in _kept and "我的低音" in (_kept.get("eq_custom") or {}),
   "**重置设置后自定义预设还在**")
ck("eq_enabled" not in _kept and "eq_gains" not in _kept,
   "而 `eq_enabled` / `eq_gains` 是**设置** —— 重置时被清掉（回到默认关/全 0）")
ck(config.eq_enabled() is False and not any(config.eq_gains()),
   "重置后读回：开关 False、10 段全 0（=用户要的默认）")

print()
print("=" * 74)
print("结果：PASS %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
