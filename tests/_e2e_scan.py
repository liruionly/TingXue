# -*- coding: utf-8 -*-
"""MusicPlayer 端到端（真实桥接）：**扫描音源不再 timed out** + 诊断日志真的落盘。

复现的是用户报的那个问题：点「扫描音源」→「桥接服务请求失败：timed out」。
成因是服务端 /scan **串行**重载全部音源、而客户端超时只有 40s；现在服务端并发加载、
客户端分批提交并把超时放宽到 120s。

本用例会真的重载一遍用户全部已勾选音源（35 个左右，通常 20~60s），属于"慢但值钱"的
端到端验证 —— 它同时证明三件事：
  · 扫描能在客户端超时内跑完（拿得到 results，而不是异常）；
  · 分批进度回调按批推进到 total；
  · node 的诊断信息（含 [scan] 完成摘要）确实写进了 TingXue_Bridge.txt。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

import core.lx_bridge as lb  # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


print("=" * 78)
print("端到端：扫描音源（真实桥接 + 真实音源脚本）")
print("=" * 78)

try:
    t_start = time.time()
    lb.ensure_server()
    print(f"    桥接就绪 {time.time() - t_start:.1f}s（端口 {lb.DEFAULT_PORT}）", flush=True)
except Exception as e:  # noqa: BLE001
    print("  [skip] 桥接不可用：", str(e)[:100], flush=True)
    sys.exit(0)

# ---------------------------------------------------------------- A /sources 载荷
print("\n[A] /sources 完整载荷（含 cooldown / latency 诊断表）", flush=True)
try:
    payload = lb.list_sources_full()
except Exception as e:  # noqa: BLE001
    print("  [skip] 取音源失败：", str(e)[:100], flush=True)
    sys.exit(0)
srcs = payload.get("sources") or []
ck(isinstance(payload.get("cooldown"), dict),
   f"A1. 载荷带 cooldown 表（{len(payload.get('cooldown') or {})} 条在冷却）")
ck(isinstance(payload.get("latency"), dict),
   f"A2. 载荷带「秒连加分」耗时表（{len(payload.get('latency') or {})} 条记录）")
enabled = [s["file"] for s in srcs if s.get("enabled", True)]
ck(len(enabled) > 0, f"A3. 已勾选音源 {len(enabled)} 个（本机共 {len(srcs)} 个）")

# ---------------------------------------------------------------- B 真实扫描
print(f"\n[B] 扫描 {len(enabled)} 个音源（分批 {lb.SCAN_BATCH_DEFAULT}，"
      f"客户端超时 {lb._SCAN_TIMEOUT_S:.0f}s）", flush=True)
prog = []
t0 = time.time()


def _prog(done, tot):
    prog.append((done, tot))
    print(f"    进度 {done}/{tot}（{time.time() - t0:.1f}s）", flush=True)


err = None
try:
    r = lb.scan_sources(enabled, on_progress=_prog)
except Exception as e:  # noqa: BLE001
    r, err = {}, e
dt = time.time() - t0
ck(err is None, f"B1. 扫描没有抛异常（{'OK' if err is None else str(err)[:90]}）")
res = (r or {}).get("results") or []
ck(len(res) == len(enabled),
   f"B2. 每项都回来了（{len(res)} / {len(enabled)}）")
ck(dt < lb._SCAN_TIMEOUT_S,
   f"B3. 总耗时 {dt:.1f}s < 客户端超时 {lb._SCAN_TIMEOUT_S:.0f}s（原来 40s 必超时）")
ck(prog and prog[-1] == (len(enabled), len(enabled)),
   f"B4. 进度推进到最后一格（末次 {prog[-1] if prog else None}）")
ck(len(prog) == len(set(prog)), f"B5. 进度单调不重复（{len(prog)} 次回报）")
ok_n = sum(1 for x in res if x.get("ok"))
print(f"    结果：可用 {ok_n} / 失败 {len(res) - ok_n}，耗时 {dt:.1f}s", flush=True)
for x in res:
    if not x.get("ok"):
        print(f"      - {x.get('name')}：{str(x.get('note'))[:70]}", flush=True)
ck(ok_n > 0, f"B6. 至少有一个音源扫描通过（{ok_n} 个）")

# ---------------------------------------------------------------- C 诊断日志
print("\n[C] 诊断日志 TingXue_Bridge.txt", flush=True)
logpath = lb.bridge_log_path()
txt = ""
for _ in range(20):
    if os.path.isfile(logpath):
        with open(logpath, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        if "[scan] 完成" in txt:
            break
    time.sleep(0.3)
ck(os.path.isfile(logpath), f"C1. 日志文件存在（{logpath}）")
ck("[scan] 完成" in txt,
   "C2. 扫描摘要写进了日志（原来 DEVNULL，扫描时 node 崩了也查不到）")
ck("并发" in txt, "C3. 摘要里带上并发度（能看出确实是并发扫描）")

try:
    lb.shutdown()
except Exception:  # noqa: BLE001
    pass

print()
print("=" * 78)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f in FAIL:
    print("  ✗ " + f)
print("=" * 78)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
