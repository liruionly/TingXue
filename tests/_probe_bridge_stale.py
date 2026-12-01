# -*- coding: utf-8 -*-
r"""§8.192 探针 B：**启动时清掉占着桥接端口的残留 node**。

用户原话（2026-10-02）：

> 因为我们的软件没有证书，容易被杀毒软件干掉，但是手动设置信任后会残留 node 进程，
> 导致再次启动时在线音乐无效，不能点歌，能否启动时增加检测，如果遇到残留进程杀掉
> 保证程序正常启动？

根因（旧实现）：`ensure_server()` 里是

    if is_server_up(timeout=0.5, port=port):
        _kill_port(port)

即**只有 `/health` 有响应才清**。而杀软强杀后的典型残留恰好是反过来的：
**进程还活着、端口还占着、HTTP 已经不响应**（半死）。于是探活失败 → 不清 →
直接起新 node → bind 失败（EADDRINUSE）→ 新进程自己退出 → 6 秒后
"桥接服务启动超时"，用户看到的就是"在线音乐无效、不能点歌"。

本探针用一个**独立端口**（不碰真桥接 38121）做三组对照：
  ① 空端口：`clear_stale` 是**无操作**（不能无端杀进程、也不能白等 3 秒）
  ② **半死残留**（子进程占着端口但不答 HTTP）：旧写法漏掉的那一类 → 必须被杀掉并释放
  ③ **健康残留**（子进程占着端口且 /health 答 200）：旧写法能清的那一类 → 照样要清
  ④ 源码接线：`ensure_server()` 里**无条件**调 `clear_stale`、超时报错带上占用者、
     `main.py` 启动时真的调了它

用法：python -u tests\_probe_bridge_stale.py
"""
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import config  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="mp_bridgestale_")
config.AV_PERSIST_DIR = _TMP
config.AV_CONFIG_FILE_PATH = os.path.join(_TMP, "cfg.json")
config.UI_SHELL = True
config.app_path = _TMP           # 桥接日志别落到真实工程目录

from core import lx_bridge as lx  # noqa: E402

TEST_PORT = 38199                # 与真桥接 38121、AVPlayer 38120 都错开
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

PASS, FAIL, SKIP = [], [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print("  %s  %s" % ("PASS" if cond else "FAIL", msg), flush=True)


def skip(msg):
    SKIP.append(msg)
    print("  SKIP  %s" % msg, flush=True)


def py() -> str:
    return sys.executable


# ---------------------------------------------------------------- 子进程制造"残留"
_SILENT = (
    "import socket,time;"
    "s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);"
    "s.bind(('127.0.0.1',%d));s.listen(5);"
    "print('up');"
    "time.sleep(120)"
)

_HEALTHY = (
    "from http.server import BaseHTTPRequestHandler,HTTPServer;"
    "BODY=b'{\"ok\":true}';"
    "R=type('R',(BaseHTTPRequestHandler,),{"
    "'do_GET':lambda self:(self.send_response(200),"
    "self.send_header('Content-Length',str(len(BODY))),"
    "self.end_headers(),self.wfile.write(BODY)),"
    "'log_message':lambda *a:None});"
    "HTTPServer(('127.0.0.1',%d),R).serve_forever()"
)


def spawn_holder(code: str):
    """拉起一个占端口的子进程，等它真的把端口占上（最多 5 秒），返回 Popen。"""
    p = subprocess.Popen([py(), "-c", code % TEST_PORT],
                         cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=_FLAGS)
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if lx._port_owner_pids(TEST_PORT):
            return p
        if p.poll() is not None:
            break
        time.sleep(0.1)
    return p


def reap(p):
    try:
        if p is not None and p.poll() is None:
            p.kill()
            p.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass


def main():
    print("== 1. 空端口：clear_stale 必须是**无操作** ==", flush=True)
    if lx._port_owner_pids(TEST_PORT):
        skip("端口 %d 已被别的程序占用，先换个端口再跑" % TEST_PORT)
    else:
        t0 = time.perf_counter()
        r = lx.clear_stale(TEST_PORT, log=False)
        dt = time.perf_counter() - t0
        ck(r["pids"] == [], "1a 空端口 → pids 为空")
        ck(r["killed"] is False and r["released"] is True,
           "1b 空端口 → 不杀、视为已释放（%r）" % (r,))
        ck(dt < 0.5, "1c 空端口不白等（实测 %.2fs）" % dt)

    print("== 2. 半死残留（占端口但不答 HTTP）：旧写法漏掉的就是它 ==", flush=True)
    p_silent = None
    try:
        p_silent = spawn_holder(_SILENT)
        pid = str(p_silent.pid)
        ck(lx._port_owner_pids(TEST_PORT) == {pid},
           "2a 子进程已占住端口 %d（PID=%s）" % (TEST_PORT, pid))
        ck(lx.is_server_up(timeout=0.6, port=TEST_PORT) is False,
           "2b 它**不答 /health** → 旧写法 `if is_server_up(): kill` 在这里直接放行")
        r = lx.clear_stale(TEST_PORT, wait_s=4.0, log=False)
        ck(r["pids"] == [pid], "2c clear_stale 认出占用者（pids=%r）" % (r["pids"],))
        ck(r["killed"] is True, "2d 执行了 taskkill")
        ck(lx._port_owner_pids(TEST_PORT) == set(), "2e 端口真的释放了")
        ck(p_silent.poll() is not None, "2f 子进程确实已退出（returncode=%r）"
           % (p_silent.poll(),))
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck(False, "2 半死残留组异常：%r" % (e,))
    finally:
        reap(p_silent)

    print("== 3. 健康残留（占端口且 /health 答 200）：照样要清 ==", flush=True)
    p_ok = None
    try:
        p_ok = spawn_holder(_HEALTHY)
        pid = str(p_ok.pid)
        if lx._port_owner_pids(TEST_PORT) != {pid}:
            skip("3a 健康子进程没起来（端口未占上），跳过本组")
        else:
            up = False
            t0 = time.time()
            while time.time() - t0 < 3.0:
                if lx.is_server_up(timeout=0.6, port=TEST_PORT):
                    up = True
                    break
                time.sleep(0.2)
            ck(up, "3a /health 有响应（= 旧写法也会清的那一类）")
            r = lx.clear_stale(TEST_PORT, wait_s=4.0, log=False)
            ck(r["killed"] is True and lx._port_owner_pids(TEST_PORT) == set(),
               "3b 健康残留也被清掉且端口释放")
            ck(p_ok.poll() is not None, "3c 子进程确实已退出")
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck(False, "3 健康残留组异常：%r" % (e,))
    finally:
        reap(p_ok)

    print("== 4. 源码接线：这三处不能被人『顺手改回去』 ==", flush=True)
    try:
        src = open(os.path.join(ROOT, "core", "lx_bridge.py"), encoding="utf-8").read()
        body = src.split("def ensure_server(")[1].split("\ndef ")[0]
        ck("clear_stale(port)" in body, "4a ensure_server() 里调了 clear_stale(port)")
        ck("if is_server_up(timeout=0.5, port=port):\n            _kill_port(port)" not in body,
           "4b 旧写法（**仅探活成功才清**）已经不在了")
        ck("仍被 PID=" in body, "4c 启动超时报错会带上「端口占用者」")
        ck("def _port_owner_pids(" in src and "def clear_stale(" in src and "def _log_line(" in src,
           "4d 三个新函数都在")
        mainsrc = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        ck("_sweep_stale_bridge" in mainsrc and "lxbridge.clear_stale()" in mainsrc,
           "4e main.py 启动时会预清理（`_sweep_stale_bridge` → `clear_stale()`）")
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck(False, "4 源码接线组异常：%r" % (e,))

    print("\n" + "=" * 78, flush=True)
    print("结果：PASS %d / FAIL %d / SKIP %d" % (len(PASS), len(FAIL), len(SKIP)), flush=True)
    for m in FAIL:
        print("  FAIL: %s" % m, flush=True)
    for m in SKIP:
        print("  SKIP: %s" % m, flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
