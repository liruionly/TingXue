# -*- coding: utf-8 -*-
r"""歌词源评估（诊断型，无 PASS/FAIL）：**逐源**实测取词能力，出一张记分卡。

为什么不用手点着试：`fetch_lyric(platform, id, name)` 的返回里带 `tried`，
**每一个源**的成败与原因都在里面 —— 一次调用就是一张记分卡。
（`viaSource` = 这次是谁供的词。）

跑法：
    & "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" tests\_probe_lyric_sources.py
"""
import collections
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")
# §8.177：本探针评的是**音源**的取词能力 —— 必须把"官方直连"关掉，
# 否则 wy/kg 会直接由直连供词，量到的就不是源的成色了。
os.environ["AV_DIRECT_LYRIC"] = "0"

from core import lx_bridge as lb  # noqa: E402

SONGS = [
    ("护花使者", "李克勤"),
    ("起风了", "买辣椒也用券"),
    ("海阔天空", "Beyond"),
]
PLATS = ("wy", "kw", "tx", "kg")
_TIMEOUT = 15.0

lb.ensure_server()
srcs = lb.list_sources()
print("已启用音源：%d 个" % len([s for s in srcs if s.get("enabled")]))
print("=" * 96, flush=True)

win = collections.Counter()      # 供词成功的源
lose = collections.Counter()     # 失败的源
errs = collections.defaultdict(collections.Counter)
rows = []

for name, artist in SONGS:
    for plat in PLATS:
        try:
            hits = lb.search(platform=plat, keyword="%s %s" % (name, artist), limit=3)
        except Exception as e:  # noqa: BLE001
            rows.append((name, plat, "搜索异常:%s" % str(e)[:20], {}, []))
            continue
        if not hits:
            rows.append((name, plat, "搜不到", {}, []))
            continue
        h = hits[0]
        sid, sname = str(h.get("id") or ""), h.get("name") or name
        try:
            r = lb.fetch_lyric(platform=plat, id=sid, name=sname, timeout=_TIMEOUT)
        except Exception as e:  # noqa: BLE001
            rows.append((name, plat, "取词异常:%s" % str(e)[:20], {}, []))
            continue
        ok = bool(r.get("lyric"))
        via = r.get("viaSource") or ""
        tried = r.get("tried") or []
        if ok:
            win[via] += 1
        for t in tried:
            s = t.get("source") or ""
            if s:
                lose[s] += 1
                errs[s][str(t.get("error") or "")[:34]] += 1
        rows.append((name, plat, ("✓ " + via) if ok else "✗", {s: (t.get("error") or "")
                     for t in tried if (s := t.get("source"))}, tried))

print("\n%-10s %-4s %s" % ("歌", "平台", "结果"))
print("-" * 96)
for name, plat, res, _e, tried in rows:
    print("%-10s %-4s %s" % (name[:10], plat, res))
    for t in tried[:12]:
        print("            · %-24s %s" % ((t.get("source") or "?")[:24],
                                         str(t.get("error") or "")[:60]))

print("\n" + "=" * 96)
print("【供词成功次数】按源")
for s, n in win.most_common():
    print("   %-28s %d" % (s, n))
if not win:
    print("   （没有任何源成功供词）")

print("\n【失败次数】按源（= 被记进坏链的机会）")
for s, n in lose.most_common():
    top = errs[s].most_common(2)
    print("   %-28s %2d 次   %s" % (s, n, " | ".join("%s×%d" % (k, v) for k, v in top)))

print("\n【各源最常见错误】")
for s, n in lose.most_common(12):
    for k, v in errs[s].most_common(1):
        print("   %-28s %s ×%d" % (s, k, v))

sys.stdout.flush()
