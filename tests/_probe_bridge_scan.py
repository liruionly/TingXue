# -*- coding: utf-8 -*-
"""桥接客户端探针：扫描音源**分批 + 进度**（项②）与 node **日志落盘**（项①）。

不需要 Qt、不需要真实音源：分批逻辑用假的 `_http_post` 验证；
日志落盘用真实 node 起一次桥接、但把日志写到临时目录（不在工程根留垃圾文件）。

运行：<项目 Python> tests\\_probe_bridge_scan.py
"""
import os
import sys
import tempfile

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
print("桥接客户端探针：扫描分批 / 进度 / 日志落盘")
print("=" * 78)

# ---------------------------------------------------------------- A 日志路径
print("\n[A] 桥接日志路径", flush=True)
lp = lb.bridge_log_path()
ck(lp.endswith("TingXue_Bridge.txt"), f"A1. 日志文件名固定（{os.path.basename(lp)}）")
ck(os.path.isdir(os.path.dirname(lp)), f"A2. 落在程序根目录下（{os.path.dirname(lp)}）")
ck(os.path.basename(lp) != "TingXue_Log.txt",
   "A3. 与主日志分成两个文件（主日志靠 [程序启动] 标记裁剪，不能被另一进程混写）")

# ---------------------------------------------------------------- B 分批 + 进度
print("\n[B] scan_sources：分批提交 + 进度回调", flush=True)

calls = []


def fake_post(path, payload=None, timeout=None, port=None):
    files = list((payload or {}).get("files") or [])
    calls.append({"path": path, "files": files, "timeout": timeout})
    return {"ok": True,
            "results": [{"file": f, "name": f[:-3], "ok": True, "note": ""} for f in files]}


_orig_post, _orig_ensure = lb._http_post, lb.ensure_server
lb._http_post = fake_post
lb.ensure_server = lambda port=lb.DEFAULT_PORT: True
try:
    files = [f"s{i:02d}.js" for i in range(20)]
    prog = []
    res = lb.scan_sources(files, batch=6, on_progress=lambda d, t: prog.append((d, t)))
    ck([c["path"] for c in calls] == ["/scan"] * 4,
       f"B1. 20 个音源、批大小 6 → 4 次 /scan（实际 {len(calls)} 次）")
    ck([len(c["files"]) for c in calls] == [6, 6, 6, 2],
       f"B2. 每批个数 6/6/6/2（实际 {[len(c['files']) for c in calls]}）")
    ck([f for c in calls for f in c["files"]] == files,
       "B3. 分批顺序拼接后与传入清单完全一致（不漏、不重、不乱序）")
    ck(prog == [(6, 20), (12, 20), (18, 20), (20, 20)],
       f"B4. 进度回调逐批上报 (done,total)（实际 {prog}）")
    ck(len(res.get("results") or []) == 20, f"B5. 结果合并成 20 条（{len(res['results'])}）")
    ck(all(c["timeout"] == lb._SCAN_TIMEOUT_S for c in calls),
       f"B6. 每批都用扫描专用超时 {lb._SCAN_TIMEOUT_S}s（不再沿用 40s）")
    ck(lb._SCAN_TIMEOUT_S > 40, "B7. 扫描超时确实大于原来那个会导致 timed out 的 40s")

    # 批大小 0 → 退回"一次全交"（老行为），且进度只报一次
    calls.clear()
    prog.clear()
    lb.scan_sources(files, batch=0, on_progress=lambda d, t: prog.append((d, t)))
    ck(len(calls) == 1 and len(calls[0]["files"]) == 20,
       f"B8. batch=0 → 一次全交（{len(calls)} 次请求）")
    ck(prog == [(20, 20)], f"B9. 此时只报一次进度（{prog}）")

    # 不指定文件 → 交服务端自己扫全部已勾选（无法分批）
    calls.clear()
    r = lb.scan_sources(None)
    ck(len(calls) == 1 and calls[0]["files"] == [],
       "B10. files 为空 → 让服务端自己扫全部已勾选（payload 无 files）")
    ck(r.get("ok") is True, "B11. 返回值仍是 {ok:true, results:[...]}")

    # 进度回调抛异常不能影响扫描
    calls.clear()
    r = lb.scan_sources(files, batch=10, on_progress=lambda d, t: 1 / 0)
    ck(len(r["results"]) == 20, "B12. on_progress 抛异常时扫描照常完成（回调失败不致命）")
finally:
    lb._http_post, lb.ensure_server = _orig_post, _orig_ensure

# ---------------------------------------------------------------- C 真实起桥接 → 日志真落盘
print("\n[C] 真实桥接：node stdout/stderr 真的落盘到文件", flush=True)
_default_log = lb.bridge_log_path()
_before = (os.path.isfile(_default_log) and
           (os.path.getsize(_default_log), os.path.getmtime(_default_log)))
tmpdir = tempfile.mkdtemp(prefix="tx_bridge_log_")
logfile = os.path.join(tmpdir, "TingXue_Bridge.txt")
_orig_path = lb.bridge_log_path
lb.bridge_log_path = lambda: logfile
try:
    lb.ensure_server()
    # 启动横幅是 console.log（stdout），启动摘要/音源失败原因走 stderr —— 都被重定向到该文件
    import time as _t
    deadline = _t.time() + 8
    content = ""
    while _t.time() < deadline:
        if os.path.isfile(logfile):
            with open(logfile, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            if "[lx-bridge] 已启动" in content:
                break
        _t.sleep(0.3)
    ck(os.path.isfile(logfile), f"C1. 日志文件被创建（{os.path.basename(logfile)}）")
    ck("桥接服务启动（node" in content, "C2. 每次拉起都会写一条「本次启动」分隔行")
    ck("[lx-bridge] 已启动" in content,
       "C3. node 自己的 stdout 进了文件（原来是 DEVNULL，什么都看不到）")
finally:
    lb.bridge_log_path = _orig_path
    try:
        lb.shutdown()
    except Exception:  # noqa: BLE001
        pass
    try:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
    _after = (os.path.isfile(_default_log) and
              (os.path.getsize(_default_log), os.path.getmtime(_default_log)))
    ck(_before == _after,
       f"C4. 探针不往工程根的默认日志里写东西（改动前 {_before} / 改动后 {_after}）")

print()
print("=" * 78)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f in FAIL:
    print("  ✗ " + f)
print("=" * 78)
sys.stdout.flush()
sys.exit(0 if not FAIL else 1)
