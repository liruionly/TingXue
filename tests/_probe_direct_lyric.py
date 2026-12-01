# -*- coding: utf-8 -*-
r"""§8.177 官方**直连**歌词通道（网易云 / 酷狗）—— 不经音源、不经第三方代理。

背景（§8.176 逐源记分卡实测）：16 个音源里**只有 1 个**真能供词、且只覆盖 wy/tx，
`kw`/`kg` 全灭 ⇒ 源一抖就"取词全失败"。官方接口直连是稳的那条路。

  [A] 开关与能力：`enabled()` / `SUPPORTED == ('wy','kg')`
  [B] ★ 网易云按名直连 → 有词、**带时间轴**、行数 > 10
  [C] ★ 酷狗按名直连 → 同上（酷狗走 搜索→krcs→download 三步，且要剥 BOM）
  [D] ★ 按 id 直连（"搜歌词"窗那条路）：wy / kg 都能出词
  [E] ★ 已接进链路：`fetch_lyric_any` **优先**走直连（`viaSource` 含「直连」、`how == "direct"`）
  [F] 纪律：查不到/网络不通时**不抛异常**，只是返回 None（歌词缺失绝不能让播放失败）

⚠ 需要外网。网络不通时 [B]~[E] 记 **SKIP 而非 FAIL**（与 `_probe_lyric_cross` 同一口径）。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

from core import direct_lyric as dl  # noqa: E402

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  SKIP  %s" % msg, flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


SONG = ("护花使者", "李克勤", 197373)
SONG2 = ("海阔天空", "Beyond", 239560)

# ================================================================ [A]
print("[A] 开关与能力")
ck(dl.enabled() is True, "A1. 默认开启（`AV_DIRECT_LYRIC=0` 可关）")
ck(dl.SUPPORTED == ("wy", "kg", "tx"),
   "A2. 支持平台 = ('wy','kg','tx')（网易云 / 酷狗 / QQ音乐）")
ck("kw" not in dl.SUPPORTED,
   "A3. ★ **酷我不在里面**（实测它的 web 接口一律 `音乐查询失败 status 301`、拿不到 kw_token "
   "⇒ 直连走不通，不是平台没歌词）")

# ================================================================ [B] 网易云按名
print()
print("[B] 网易云按名直连（%s）" % SONG[0])
r_wy = dl.fetch_best("wy", SONG[0], SONG[1], duration_ms=SONG[2])
if not r_wy:
    skip("B. 网易云直连拿不到（可能没网/被限流），B~E 记 SKIP")
else:
    _l = r_wy.get("lyric") or ""
    ck(bool(_l), "B1. 拿到歌词（%d 行）" % len([x for x in _l.split("\n") if x.strip()]))
    ck(bool(re.search(r"\[\d+:\d+", _l)), "B2. ★ **带时间轴**（能当字幕用）")
    ck(len([x for x in _l.split("\n") if x.strip()]) > 10, "B3. 行数 > 10（不是残词）")
    ck(r_wy.get("platform") == "wy" and str(r_wy.get("id") or "").isdigit(),
       "B4. 命中平台/ id 正常（id=%s）" % r_wy.get("id"))
    ck(float(r_wy.get("score") or 0) >= 0.7, "B5. 匹配分 %.2f ≥ 0.7" % float(r_wy.get("score") or 0))

    # ============================================================ [C] 酷狗按名
    print()
    print("[C] 酷狗按名直连（%s）—— 走 搜索→krcs→download 三步" % SONG[0])
    r_kg = dl.fetch_best("kg", SONG[0], SONG[1], duration_ms=SONG[2])
    if not r_kg:
        skip("C. 酷狗直连拿不到")
    else:
        _k = r_kg.get("lyric") or ""
        ck(bool(_k), "C1. ★ 拿到歌词（%d 行）—— 这就是「酷狗从来没生效过」的答案"
                     % len([x for x in _k.split("\n") if x.strip()]))
        ck(bool(re.search(r"\[\d+:\d+", _k)), "C2. 带时间轴")
        ck(not _k.startswith("\ufeff"), "C3. ★ **BOM 已剥掉**（酷狗原样是 `\\ufeff[id:…]` 开头）")
        ck(str(r_kg.get("id") or "").upper() == str(r_kg.get("id") or ""), "C4. id 是 hash（%s…）"
           % str(r_kg.get("id"))[:12])

    # ============================================================ [C2] 腾讯按名
    print()
    print("[C2] QQ音乐按名直连（%s）—— 只需 Referer，不用签名" % SONG[0])
    r_tx = dl.fetch_best("tx", SONG[0], SONG[1], duration_ms=SONG[2])
    if not r_tx:
        skip("C2. QQ音乐直连拿不到")
    else:
        _t = r_tx.get("lyric") or ""
        ck(bool(_t), "C2a. ★ 拿到歌词（%d 行）" % len([x for x in _t.split("\n") if x.strip()]))
        ck(bool(re.search(r"\[\d+:\d+", _t)), "C2b. 带时间轴")
        ck("&apos;" not in _t and "&#" not in _t, "C2c. HTML 实体已反转义（&apos;/&# 都不该出现）")
        ck(bool(str(r_tx.get("id") or "")), "C2d. songmid = %s" % r_tx.get("id"))

    # ============================================================ [D] 按 id（手工列表那条）
    print()
    print("[D] 按 id 直连（「搜歌词」窗那条路）")
    d_wy = dl.lyric_by_id("wy", "115569", SONG[0], SONG[1])
    ck(bool(d_wy and d_wy.get("lyric")), "D1. wy/115569 → 有词")
    kc = dl._kg_search("%s %s" % (SONG[0], SONG[1]), 1)
    if kc:
        d_kg = dl.lyric_by_id("kg", kc[0]["id"], SONG[0], SONG[1],
                              mix=(kc[0].get("extra") or {}).get("mix"))
        ck(bool(d_kg and d_kg.get("lyric")), "D2. kg/%s… → 有词" % kc[0]["id"][:12])
    else:
        skip("D2. 酷狗搜索没结果，按 id 那条跳过")
    ck(dl.lyric_by_id("kw", "123") is None, "D3. 不支持的平台返回 None（不瞎试）")

    # ============================================================ [E] 已接进链路
    print()
    print("[E] 已接进取词链路（直连优先）")
    from core import lx_bridge as lb
    r = lb.fetch_lyric_any(SONG2[0], SONG2[1], target_duration=SONG2[2])
    _via = r.get("viaSource") or ""
    _m = r.get("matched") or {}
    ck(bool(r.get("lyric")), "E1. `fetch_lyric_any` 拿到词（%d 行，via=%s）"
       % (len([x for x in (r.get("lyric") or "").split("\n") if x.strip()]), _via))
    ck("直连" in _via and _m.get("how") == "direct",
       "E2. ★ **优先走直连**（viaSource=%s、matched.how=%s）" % (_via, _m.get("how")))

# ================================================================ [F] 纪律
print()
print("[F] 纪律：查不到也不抛")
_err = None
try:
    ck(dl.fetch_best("wy", "这首歌肯定不存在zzzqqq12345", "没人") is None,
       "F1. 查不到 → None（不抛）")
    ck(dl.lyric_by_id("wy", "") is None and dl.lyric_by_id("kg", "") is None,
       "F2. 空 id → None")
    ck(dl.fetch_best("kw", "x") is None, "F3. 不支持的平台 → None")
except Exception as e:  # noqa: BLE001
    _err = e
ck(_err is None, "F4. 全程没有异常（%s）" % _err)

print()
print("=" * 74)
print("结果：PASS %d / FAIL %d / SKIP %d" % (len(PASS), len(FAIL), len(SKIP)))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
