# -*- coding: utf-8 -*-
r"""§8.175：`lx_bridge` 的**双路导入**会让 `_proc` 分成两份 —— 症状是"切歌时控制台闪两下"。

用户报："中途大概是切歌时（**有控制台窗口闪烁两下**），内存涨到 163，过几十秒后回退到 132"。

链路：`core/cover_art.py` 原本用**裸导入** `import lx_bridge as _lx`。
本项目 `core/` 在 `sys.path` 上 ⇒ 那份是**另一个模块对象**，它的 `_proc` **永远是 None**。
切歌取封面 → `_lx.fetch_pic()` → `ensure_server()` → `_proc_alive(None)` 为假、
而 `is_server_up()` 为真（我们的桥接活得好好的）→ 判定成"端口被残留进程占着" →
**`netstat` + `taskkill`（两个控制台窗口）+ 把健康的桥接杀掉重启**。

  [A] 自愈：`core.lx_bridge is lx_bridge`（两个名字指向同一模块对象）
  [B] `core/cover_art.py` 拿到的就是**那一份**（`_lx is core.lx_bridge`）
  [C] 模块状态**共享**：改 `core.lx_bridge._proc`，`lx_bridge._proc` 跟着变
  [D] `ensure_server()` **不会杀自己**：`_proc` 存活时提前返回 True，且**不碰** `_kill_port`
  [E] `_kill_port()` 的两个子进程都带 `CREATE_NO_WINDOW`（否则真会弹黑框）
  [F] 源码级：`cover_art.py` / `main.py` 里 `from core import ...` 排在裸导入**前面**
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def note(msg):
    print("  ·  %s" % msg, flush=True)


from core import lx_bridge as A  # noqa: E402
import lx_bridge as B  # noqa: E402

# ================================================================ [A][B][C]
print("[A] 双路导入自愈")
ck(A is B, "A1. ★ `core.lx_bridge is lx_bridge` —— 只有一个模块对象（自愈生效）")
ck(A._proc is B._proc, "A2. `_proc` 是**同一份**（不再各存一个）")

print()
print("[B] 封面那条路拿到的是哪一份")
try:
    import cover_art
except ImportError:  # pragma: no cover
    from core import cover_art
_lx = getattr(cover_art, "_lx", None)
ck(_lx is A, "B1. ★ `cover_art._lx is core.lx_bridge` —— 封面用的是**本体**那份"
             "（原来拿到裸副本 ⇒ 每次取封面都会杀桥接）")

print()
print("[C] 模块状态共享")
_sentinel = object()
_old = A._proc
try:
    A._proc = _sentinel
    ck(getattr(B, "_proc", None) is _sentinel,
       "C1. 写 `core.lx_bridge._proc` → 从 `lx_bridge._proc` 读得到（同一对象）")
finally:
    A._proc = _old

# ================================================================ [D]
print()
print("[D] `ensure_server()` 不会把**自己健康的**桥接杀掉")
_killed = {"n": 0}
_su = {"n": 0}
_orig_kill, _orig_su, _orig_proc = A._kill_port, A.is_server_up, A._proc


class _AliveProc:
    def poll(self):
        return None            # 存活


try:
    A._proc = _AliveProc()
    A._kill_port = lambda port=A.DEFAULT_PORT: (_killed.__setitem__("n", _killed["n"] + 1), True)[1]
    A.is_server_up = lambda *a, **k: (_su.__setitem__("n", _su["n"] + 1), True)[1]
    r = A.ensure_server(A.DEFAULT_PORT)
    ck(r is True, "D1. `_proc` 存活时 `ensure_server()` 直接返回 True")
    ck(_killed["n"] == 0, "D2. ★ **一次都没调 `_kill_port`**（原来那份副本必杀）")
    # AUD-044：`_proc_alive` 不再是唯一判据 —— 必须再做一次 `/health` 短探活，
    # 否则"活着但卡死"的 node 会被一直当成可用服务。
    ck(_su["n"] >= 1, "D3. 存活时会做一次 `/health` 探活（AUD-044，调用 %d 次）"
       % _su["n"])
finally:
    A._kill_port, A.is_server_up, A._proc = _orig_kill, _orig_su, _orig_proc

# ================================================================ [E]
print()
print("[E] `_kill_port()` 的两个子进程都带 CREATE_NO_WINDOW（否则弹黑框）")
_calls = []
_o_co, _o_run = subprocess.check_output, subprocess.run
_FAKE = ("  TCP    127.0.0.1:%d        0.0.0.0:0              LISTENING       4242\n"
         % A.DEFAULT_PORT)
try:
    subprocess.check_output = lambda *a, **k: (_calls.append(("check_output", k)), _FAKE)[1]
    subprocess.run = lambda *a, **k: (_calls.append(("run", k)), None)[1]
    A._kill_port(A.DEFAULT_PORT)
finally:
    subprocess.check_output, subprocess.run = _o_co, _o_run

ck(len(_calls) == 2, "E1. 两条子进程都发出去了（check_output + run）——实际 %d" % len(_calls))
_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ck(_flag != 0, "E2. 运行平台确实有 CREATE_NO_WINDOW（0x%X）" % _flag)
_bad = [n for n, k in _calls if k.get("creationflags") != _flag]
ck(not _bad, "E3. ★ 两个子进程都带上了 `creationflags=CREATE_NO_WINDOW`（漏的：%s）" % (_bad or "无"))

# ================================================================ [F]
print()
print("[F] 源码级：规范导入排在裸导入前面")
for rel, pat in (("core/cover_art.py", r"from core import lx_bridge"),
                 ("main.py", r"from core import lx_bridge as lx_bridge|from core import lx_bridge")):
    try:
        src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
    except OSError:
        src = ""
    _i_core = src.find("from core import lx_bridge")
    _i_bare = None
    for _m in re.finditer(r"^\s*import lx_bridge\b", src, re.M):
        if _i_bare is None:
            _i_bare = _m.start()
    ck(_i_core >= 0 and (_i_bare is None or _i_core < _i_bare),
       "F.%s `%s`：`from core import lx_bridge`(idx %s) 在裸导入(idx %s)之前"
       % (rel.split("/")[-1], rel, _i_core, _i_bare))

print()
print("=" * 74)
print("结果：PASS %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 74)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
