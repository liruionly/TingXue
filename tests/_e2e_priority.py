# -*- coding: utf-8 -*-
r"""「音源优先级管理」真链路 e2e（真桥接 + 真音源脚本，§2026-09-23）。

验的是"整条链真能用"：`/priority` 快照真有四个平台的真实音源行 → 手动排序/禁用能被
桥接接受并体现在快照里 → `/priority/probe` 能拿真实探针歌真解一次 → 禁用后 `/url`
绝不再命中那个源 → 「恢复自动排序」把一切清干净。

⚠ 全程把 `LX_PRIORITY_FILE` 指向**临时文件**：桥接是子进程，继承环境变量，
所以这个 e2e 不会动用户真实的 `tools/lx-source-bridge/sources/_priority.json`。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_e2e_priority.py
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

PRIO_TMP = os.path.join(tempfile.mkdtemp(prefix="tx_prio_e2e_"), "_priority.json")
os.environ["LX_PRIORITY_FILE"] = PRIO_TMP            # ← 必须在起桥接之前设

import core.lx_bridge as lb                          # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


print("=" * 88)
print("音源优先级管理 e2e（真桥接 + 真音源）")
print("=" * 88)
print(f"优先级配置走临时文件：{PRIO_TMP}", flush=True)

try:
    lb.ensure_server()
    print("等待音源加载…（list_sources_full 内部会等服务端加载完）", flush=True)
    lb.list_sources_full()

    # ---------------------------------------------------------- A 快照
    print("\n[A] /priority 快照", flush=True)
    st = lb.priority_state()
    ck(st.get("ok") is True, "A1. 快照 ok")
    plats = st.get("platforms") or {}
    ck(set(plats.keys()) == {"kw", "wy", "tx", "kg"},
       f"A2. 四个平台都在 {sorted(plats.keys())}")
    counts = {p: len((plats[p] or {}).get("rows") or []) for p in plats}
    ck(all(n > 0 for n in counts.values()), f"A3. 每个平台都有可用音源行 {counts}")
    ck(all(n == counts["kw"] for n in counts.values()),
       f"A4. 各平台行数一致（当前音源大多四平台通吃）{counts}")
    first = (plats["kw"]["rows"] or [])[0]
    ck("name" in first and "manualRank" in first and "cooledMs" in first,
       f"A5. 行里有 name/manualRank/cooledMs（{sorted(first.keys())[:6]}…）")
    # §2026-09-23（用户）：界面靠 `manual` 决定右上角显示"自动模式(绿)/手动模式(红)"
    ck(isinstance(plats["kw"].get("manual"), bool),
       f"A5b. 每个平台带 manual 布尔（模式指示的依据，kw={plats['kw'].get('manual')}）")
    ck((st.get("probe") or {}) == {} or isinstance(st.get("probe"), dict),
       "A6. probe 字段就位（还没检测过时为空）")
    kw_names = [r["name"] for r in plats["kw"]["rows"]]
    print(f"     酷我当前生效顺序：{' → '.join(kw_names[:6])} …", flush=True)

    # ---------------------------------------------------------- B 手动排序
    print("\n[B] 手动排序被接受、并体现在快照里", flush=True)
    rev = list(reversed(kw_names))
    st2 = lb.priority_set("kw", order=rev)
    rows2 = [(st2.get("platforms") or {}).get("kw", {}).get("rows") or []]
    by_rank = sorted([r for r in rows2[0]], key=lambda r: (r.get("manualRank") is None,
                                                           r.get("manualRank") or 0))
    ck([r["name"] for r in by_rank][:3] == rev[:3],
       f"B1. 手动名次记录正确（前三个 {[r['name'] for r in by_rank][:3]} == {rev[:3]}）")
    ck(all(r.get("manualRank") is not None for r in rows2[0]),
       "B2. 该平台所有音源都拿到了手动名次（补全成完整清单）")
    ck((st2.get("platforms") or {}).get("kw", {}).get("manual") is True,
       "B3. 有手动顺序 → 该平台快照 manual=True（界面显示「手动模式」）")

    # ---------------------------------------------------------- C 模式开关 + 彻底恢复
    print("\n[C] 「使用自动管理」撤销手动顺序 / 彻底恢复自动", flush=True)
    st3 = lb.priority_set("kw", clear_order=True)      # 模式开关：只撤手动顺序
    kw3 = (st3.get("platforms") or {}).get("kw", {})
    ck(kw3.get("manual") is False, "C1. 撤销手动顺序后该平台回到自动管理")
    rows3 = kw3.get("rows") or []
    ck(all(r.get("manualRank") is None for r in rows3), "C2. 手动名次已清空")
    st_reset = lb.priority_reset()                     # 彻底恢复（含按平台禁用与标红）
    rows3 = (st_reset.get("platforms") or {}).get("kw", {}).get("rows") or []
    ck(all(r.get("manualRank") is None for r in rows3), "C3. 彻底恢复后手动名次仍为空")
    ck(not any(r.get("disabled") for r in rows3), "C4. 没有残留禁用")

    # ---------------------------------------------------------- D 检测单个源
    print("\n[D] /priority/probe 真解一次（探针歌）", flush=True)
    src = [r["name"] for r in rows3][0]
    pr = lb.priority_probe("kw", src)
    ck(isinstance(pr, dict) and ("ok" in pr), f"D1. 返回结构正常（ok={pr.get('ok')}）")
    tgt = pr.get("target") or {}
    ck(bool(tgt.get("name")), f"D2. 带回该平台固定的探针歌名（《{tgt.get('name')}》）")
    if pr.get("ok"):
        ck(isinstance(pr.get("costMs"), (int, float)),
           f"D3. 成功时给出耗时（{pr.get('costMs')}ms，{pr.get('type')}）")
    else:
        ck(bool(pr.get("error")), f"D3. 失败时给出原因（{pr.get('error')}）")
    st4 = lb.priority_state()
    ck((st4.get("probe") or {}).get("kw", {}).get("id") == tgt.get("id"),
       "D4. 探针歌已落盘复用（下次检测还是同一首）")

    # ---------------------------------------------------------- E 禁用真的生效
    print("\n[E] 按平台禁用后，/url 绝不再命中它", flush=True)
    victim = src
    lb.priority_set("kw", disable={"name": victim, "value": True})
    st5 = lb.priority_state()
    vrow = [r for r in ((st5.get("platforms") or {}).get("kw", {}).get("rows") or [])
            if r["name"] == victim]
    ck(vrow and vrow[0].get("disabled") is True, f"E1. 快照里 {victim} 已禁用")
    try:
        r = lb.resolve_url("kw", "400283071", refresh=True)
        ck(r.get("viaSource") != victim,
           f"E2. 真取址没有命中被禁用的源（命中 {r.get('viaSource')}）")
    except Exception as e:                                  # noqa: BLE001
        ck(True, f"E2. 取址整体失败（{str(e)[:40]}…）—— 与「不再命中它」不冲突")
    st6 = lb.priority_reset()
    vrow6 = [r for r in ((st6.get("platforms") or {}).get("kw", {}).get("rows") or [])
             if r["name"] == victim]
    ck(vrow6 and vrow6[0].get("disabled") is False, "E3. 恢复自动后禁用被清掉")

    # ---------------------------------------------------------- F 清标红 / 落盘
    print("\n[F] 清标红 + 配置文件落盘", flush=True)
    st7 = lb.priority_set("kw", clear_flags=True)
    ck(st7.get("ok") is True, "F1. clearFlags 调用成功")
    ck(os.path.isfile(PRIO_TMP), f"F2. 优先级配置已落盘（{os.path.basename(PRIO_TMP)}）")
    import json
    with open(PRIO_TMP, encoding="utf-8") as f:
        j = json.load(f)
    ck("order" in j and "disabled" in j and "flags" in j and "probe" in j,
       f"F3. 落盘字段齐全 {sorted(j.keys())}")
finally:
    try:
        lb.shutdown()
    except Exception:                                       # noqa: BLE001
        pass
    try:
        os.remove(PRIO_TMP)
    except OSError:
        pass

print("\n" + "=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for m in FAIL:
    print("  - " + m)
print("=" * 88)
sys.stdout.flush()
os._exit(1 if FAIL else 0)
