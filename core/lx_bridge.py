# -*- coding: utf-8 -*-
"""
外部音源桥接客户端（洛雪 userApi 生态 → AVPlayer 在线音乐）

负责管理 `tools/lx-source-bridge/server.js` 这个 Node 子进程（懒加载拉起，
退出清理），并以 HTTP 方式暴露三类能力：
  - list_sources()      列出已加载音源及健康状态
  - search(...)         平台搜索（酷我 kw / 网易云 wy / 酷狗 kg）
  - resolve_url(...)    用音源把歌曲 ID 换成可播放 URL
  - health()            探活（音源在线列表）

仅依赖标准库 urllib，避免引入 requests 依赖。
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request

# ============================================================ §8.175 双路导入自愈
# ⚠ 本模块有**可变模块级状态**（下面的 `_proc` / `_bridge_log_fp`），而本项目到处存在
#   "双路导入"：`core/` 在 `sys.path` 上，于是 `import lx_bridge` 与
#   `from core import lx_bridge` 会**各执行一遍本文件**、生成**两个模块对象**、各一份 `_proc`。
#
#   实测踩到的后果（用户报"切歌时控制台窗口闪烁两下"）：
#   `core/cover_art.py` 用的是裸导入那份副本 → 它的 `_proc` **永远是 None** →
#   `fetch_pic() → ensure_server()` 每次都走到"端口有响应但不是我拉起的"那条分支 →
#   `netstat` + `taskkill`（**两个控制台窗口**）而且**把健康的桥接杀掉重启**。
#   （实测：`core.lx_bridge is lx_bridge` → False；`cover_art._lx is core.lx_bridge` → False。）
#
#   这里让两个名字**指向同一个模块对象**，一次性根治：谁先被导入谁当本体，
#   并把另一个名字也登记进 `sys.modules`（这样第二次导入根本不会再执行一遍本文件）。
_self = sys.modules[__name__]
_other = "core.lx_bridge" if __name__ == "lx_bridge" else "lx_bridge"
_existing = sys.modules.get(_other)
if _existing is not None and _existing is not _self:
    sys.modules[__name__] = _existing      # 已经有一份了 → 本次导入直接复用它
else:
    sys.modules[_other] = _self            # 否则把另一个名字也指到本对象
del _self, _other, _existing

try:
    import config  # 应用内 core/ 在 sys.path
except ImportError:
    from core import config  # 独立脚本/probe 仅加根目录

# LRC 解析（只为了在"歌词候选列表"里显示时间信息）。双路导入与全项目一致：
# 先试顶层名，再退 `core.`。这里只用纯函数，不存在两份状态的问题。
try:
    import lyrics as _lyr
except ImportError:  # pragma: no cover
    try:
        from core import lyrics as _lyr
    except Exception:  # noqa: BLE001
        _lyr = None

# §2026-09-23（用户）：LRCLIB 专业歌词库**兜底**。同样是双路导入。
# 注意方向：`lrclib` **不** import 本模块（否则成环），本模块单向依赖它。
try:
    import lrclib as _lrclib
except ImportError:  # pragma: no cover
    try:
        from core import lrclib as _lrclib
    except Exception:  # noqa: BLE001
        _lrclib = None

# §8.177（用户）：**官方直连取词**（网易云 / 酷狗）—— 不经音源、不经第三方代理。
# 为什么加它（§8.176 逐源记分卡实测）：16 个音源里只有 1 个真能供词且只覆盖 wy/tx，
# kw/kg 全灭；而官方接口直连稳定可用。同样单向依赖，避免成环。
try:
    import direct_lyric as _direct_lyric
except ImportError:  # pragma: no cover
    try:
        from core import direct_lyric as _direct_lyric
    except Exception:  # noqa: BLE001
        _direct_lyric = None

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_THIS_DIR)
BRIDGE_DIR = os.path.join(PROJECT_ROOT, "tools", "lx-source-bridge")


def sources_dir() -> str:
    """音源脚本目录（`tools/lx-source-bridge/sources`）。

    §2026-09-23（用户）："音源管理-在线导入 右侧增加音源目录按钮，点击打开音源目录"。
    "本地导入 / 在线导入"都是把 `.js` **复制进这个目录**再热重载的（见
    `import_local_source` / `import_online_source`），所以用户要改/删/看自己导进来的音源
    时，需要的就是它 —— 由这里统一给出路径，UI 不必自己拼 `tools/...`（那串路径散在
    多个文件里，改目录结构就会各错各的）。

    注意：目录不存在时**不创建**（打开一个空目录没有意义，也避免在只读位置"点一下建一个"）；
    调用方负责在不存在时如实提示。返回的是**绝对路径**。
    """
    return os.path.join(BRIDGE_DIR, "sources")


# ------------------------------------------------ 桥接子进程诊断日志（§2026-09-23 项①）
_BRIDGE_LOG_MAX_BYTES = 2 * 1024 * 1024
_bridge_log_fp = None


def bridge_log_path() -> str:
    """node 桥接子进程的 stdout/stderr 落盘文件（`<程序根>/TingXue_Bridge.txt`）。

    §2026-09-23（项①）：原来 `Popen(stdout=DEVNULL, stderr=DEVNULL)` —— 打包后程序无控制台，
    于是 node 异常退出（实测 exit code 1）、某个音源脚本启动即报错时，**磁盘上不留任何
    痕迹**，"扫描音源失败/超时"只能靠反复试来猜。现在把两者都重定向到本文件。

    刻意与主日志 `TingXue_Log.txt` **分成两个文件**：主日志靠 `[程序启动]` 标记做会话裁剪
    （见 `utils.cleanup_expired_logs`），让另一个进程往同一个文件里混写会把这套裁剪搞乱。
    本文件改为按**体积**截断（`_BRIDGE_LOG_MAX_BYTES`），每次启动检查一次。
    """
    base = PROJECT_ROOT
    try:
        import config as _cfg
        base = _cfg.app_path
    except Exception:  # noqa: BLE001
        pass
    return os.path.join(base, "TingXue_Bridge.txt")


def _close_bridge_log():
    """关掉桥接日志句柄（AUD-049）：重开前与 Popen 失败/退出时统一走这里。"""
    global _bridge_log_fp
    fp = _bridge_log_fp
    _bridge_log_fp = None
    if fp is not None:
        try:
            fp.flush()
            fp.close()
        except Exception:  # noqa: BLE001
            pass


def _open_bridge_log(port):
    """打开桥接日志（必要时先按体积截断）并返回文件对象；失败返回 None（退回 DEVNULL）。"""
    global _bridge_log_fp
    # AUD-049：重开前先关旧句柄，避免 node 重启/启动失败时反复泄漏同一个文件
    _close_bridge_log()
    path = bridge_log_path()
    try:
        if os.path.isfile(path) and os.path.getsize(path) > _BRIDGE_LOG_MAX_BYTES:
            with open(path, "w", encoding="utf-8"):
                pass
        fp = open(path, "ab")
        fp.write(("\n===== [%s] 桥接服务启动（node，端口 %s）=====\n"
                  % (time.strftime("%Y-%m-%d %H:%M:%S"), port)).encode("utf-8"))
        fp.flush()
        _bridge_log_fp = fp
        return fp
    except Exception:  # noqa: BLE001
        _bridge_log_fp = None
        return None


# §2026-09-19 取址请求超时（秒）：服务端解析有"总预算"（见 server.js RESOLVE_BUDGET_MS，
# 默认 9s），客户端须略大于它，才能拿到服务端返回的"部分失败明细"而不是自己先断线
# （原值 30s 与服务端"每源 15s+HEAD 8s、无总预算"错配 → 两个慢源就吃满 30s，
#  后面的可用源根本没轮上，表现即"全部连接不上"）。
_RESOLVE_TIMEOUT_S = float(os.environ.get("AV_LX_RESOLVE_TIMEOUT", "13"))

# §项 O 取歌词超时（秒）：服务端有歌词预算（server.js LYRIC_BUDGET_MS，默认 7s），客户端略大，
# 保证能拿到服务端的"已试明细"而不是自己先断线。
_LYRIC_TIMEOUT_S = float(os.environ.get("AV_LX_LYRIC_TIMEOUT", "12"))

# §2026-09-23（项②）「扫描音源」单次 HTTP 超时（秒）。服务端 /scan 现在是**并发**加载
# （server.js SCAN_CONCURRENCY），但它要给每个音源跑一遍完整加载（单个最坏 35s），
# 所以客户端超时不能沿用 _http_post 默认的 40s —— 那正是用户看到
# 「桥接服务请求失败：timed out」的直接原因。这里放宽到 120s，另外调用方还会**分批**
# 提交（见 scan_sources），单批耗时通常只有几秒。
_SCAN_TIMEOUT_S = float(os.environ.get("AV_LX_SCAN_TIMEOUT", "120"))
# 「扫描音源」默认每批提交多少个音源（0/None = 不分批，一次全交）
SCAN_BATCH_DEFAULT = int(os.environ.get("AV_LX_SCAN_BATCH", "12"))

# §2026-09-19 URL 缓存（对齐洛雪持久化设计）。与 config 同款双路导入：应用内 core/ 在
# sys.path 时按顶层名导入，独立脚本/探针仅加根目录时按 core.xxx 导入——避免同一模块被
# 加载成两份实例（缓存/单例状态会在两份之间不一致）。
try:
    import lx_url_cache as _url_cache
except ImportError:
    from core import lx_url_cache as _url_cache


def _log_once(key, msg):
    """本模块里的"只记一次"日志（§2026-09-22 修"静默吞异常"）。

    `utils` **延迟导入**：它要建日志文件句柄、依赖 `config`，而本模块被探针/独立脚本
    以"只加根目录"的方式使用时不一定有完整环境 —— 写日志失败绝不能反过来影响取址。
    """
    try:
        from utils import log_once
        log_once(key, msg)
    except Exception:  # noqa: BLE001
        pass


SERVER_JS = os.path.join(BRIDGE_DIR, "server.js")
# 桥接端口：**刻意与 AVPlayer(38120) 错开**。否则两个程序同时运行时，`ensure_server()`
# 会发现端口已被占用而直接复用对方那个桥接进程 —— 于是本程序会用上 **AVPlayer 的
# sources 目录**（音源列表、勾选状态、缓存全都不是自己的），排查起来很隐蔽。
DEFAULT_PORT = 38121
BASE_URL = "http://127.0.0.1:{port}"

# 模块级单例：整个进程只拉起一个 node 服务
_lock = threading.Lock()
_proc = None


def _node_path():
    """node 可执行路径：内置便携 node（bin/node/node.exe）优先，其次系统 PATH。
    缺失时触发后台自动下载（core.node_runtime），供后续调用重试即可。"""
    from core import node_runtime
    node = node_runtime.find_node()
    if node is None:
        node_runtime.startup_ensure()
    return node


class BridgeError(Exception):
    """服务不可用 / 音源取回失败等业务错误"""


class DownloadCanceled(Exception):
    """用户主动取消下载（2.0 M4）。

    与 BridgeError 分开：取消**不是故障**，调用方不应换源重试，也不该记成
    "下载失败"。`core/download_service.py` 据此把任务标成 `canceled`。
    """


class RateLimitedError(BridgeError):
    """取址被**本地限流**拦下（§项 H）：单位时间内取址次数过多。

    与普通"音源故障"的区别很关键：这不是音源坏了，而是我们自己请求太密（服务端 429，
    未触达上游）。UI 收到它应**立即停止"换源重试"**——继续重试只会继续被限，
    还会把源惹得更凶；正确动作是提示等待、或让用户点「刷新音源」显式重置。
    """

    def __init__(self, message, retry_after_s=0, scope=""):
        super().__init__(message)
        self.retry_after_s = int(retry_after_s or 0)
        self.scope = scope or ""

    def friendly(self):
        """给用户看的一句话（带等待秒数）"""
        if self.retry_after_s > 0:
            return f"取址过于频繁，请约 {self.retry_after_s} 秒后重试"
        return "取址过于频繁，请稍后重试"


# ---------------------------------------------------------------- HTTP 底层


def _http_get(path, params=None, timeout=15.0, port=DEFAULT_PORT):
    """GET 请求并返回解析后的 JSON；失败抛 BridgeError。
    服务端 502（音源取回失败）会携带 tried 详情，尽量带回供 UI 展示原因；
    服务端 429（§项 H 限流）转成 RateLimitedError，便于 UI 区分处理。"""
    url = BASE_URL.format(port=port)
    if params:
        q = "&".join(f"{urllib.parse.quote(k)}={urllib.parse.quote(str(v))}" for k, v in params.items())
        url += path + "?" + q
    else:
        url += path
    req = urllib.request.Request(url, headers={"User-Agent": "AVPlayer-lx-bridge"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # HTTPError 是 URLError 子类，须先于 URLError 捕获以读取响应体详情
        detail = ""
        body = {}
        try:
            parsed = json.loads(e.read().decode("utf-8") or "{}")
            # AUD-047：错误体可能不是 JSON 对象（列表/null/数字），后面还要 `.get`，
            # 必须显式归一成 dict，否则 AttributeError 会盖掉真正的 HTTP 错误。
            body = parsed if isinstance(parsed, dict) else {}
            detail = body.get("error") or ""
            tried = body.get("tried") or []
            if isinstance(tried, list):
                parts = [f"{t.get('source')}: {t.get('error')}" for t in tried
                         if isinstance(t, dict)]
                if parts:
                    detail += "（" + "; ".join(parts) + "）"
        except (UnicodeDecodeError, ValueError, OSError):
            body = {}
        if e.code == 429 or body.get("rateLimited"):
            raise RateLimitedError(detail or "取址过于频繁",
                                   retry_after_s=body.get("retryAfterS") or 0,
                                   scope=body.get("scope") or "") from None
        raise BridgeError(f"桥接服务错误({e.code}): {detail or e.reason}") from None
    except (urllib.error.URLError, OSError, json.JSONDecodeError,
            UnicodeDecodeError, ValueError) as e:
        raise BridgeError(f"桥接服务请求失败: {e}") from None


# ---------------------------------------------------------------- 子进程管理


def _proc_alive(proc):
    return proc is not None and proc.poll() is None


def _reap_proc(proc=None, timeout=1.0):
    """终止并回收一个桥接子进程，并把 `_proc` 置空。返回是否真的处理了进程。

    AUD-044：进程"活着"不代表服务可用 —— 半死/被杀软挂起/卡在音源加载时，
    `poll()` 仍是 None、端口仍被占，但 HTTP 已经不响应。这类进程必须回收，
    否则后续 `ensure_server()` 会一直把它当可用服务，永不重拉。
    """
    global _proc
    p = proc if proc is not None else _proc
    if p is None:
        return False
    try:
        p.terminate()
    except Exception:  # noqa: BLE001
        pass
    try:
        p.wait(timeout=timeout)
    except Exception:  # noqa: BLE001
        try:
            p.kill()
            p.wait(timeout=timeout)
        except Exception:  # noqa: BLE001
            pass
    if _proc is p:
        _proc = None
    return True


def is_server_up(timeout=1.0, port=DEFAULT_PORT):
    """探测桥接服务当前是否可访问（port 可指定，供探针用独立端口时使用）"""
    try:
        _http_get("/health", timeout=timeout, port=port)
        return True
    except Exception:
        return False


def _log_line(msg):
    """往桥接日志追加**一行**自有诊断（不碰 node 那个常驻句柄，失败一律吞掉）。

    为什么不直接用 `_open_bridge_log()` 那个句柄：它是 node 子进程的 stdout/stderr 落点，
    由 `ensure_server()` 持有；而本模块的清理动作有时发生在"还没起桥"之前
    （启动时预清理），那时候句柄还不存在。这里自己按同一路径追加一行、写完即关，
    绝不因为"记日志"把清理流程拖挂。
    """
    try:
        path = bridge_log_path()
        with open(path, "ab") as fp:
            fp.write(("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)).encode("utf-8"))
    except Exception:  # noqa: BLE001
        pass


def _port_owner_pids(port):
    """占用该 TCP 端口且处于 **LISTENING** 的进程 PID 集合（`netstat` 解析，纯标准库）。

    §8.192 从 `_kill_port()` 里抽出来单独一个函数，是因为现在**有两处**要用：
    ① 清理（`clear_stale`）② 起不来时**把"谁占着端口"写进报错文案**（排查全靠这一句）。
    `netstat -ano` 每行形如
        TCP  127.0.0.1:38121  0.0.0.0:0  LISTENING  12345
    取第 2 列（本地地址）判断端口、第 4 列（状态）、第 5 列（PID）；`0` 是系统进程占位，跳过。

    AUD-048：必须筛 `LISTENING`，且本地地址是回环/通配 —— 否则某个客户端只是把
    **源端口**恰好用成 38121 去连别的服务，也会被当成"占着桥接端口的残留"误杀。
    """
    _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], text=True,
                                      errors="ignore", timeout=10, creationflags=_flags)
    except Exception:  # noqa: BLE001
        return set()
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        if parts[3].upper() != "LISTENING" or parts[4] == "0":
            continue
        local = parts[1]
        if not local.endswith(f":{port}"):
            continue
        host = local.rsplit(":", 1)[0].strip("[]").lower()
        if host not in ("127.0.0.1", "0.0.0.0", "::", "::1"):
            continue
        pids.add(parts[4])
    return pids


def _kill_port(port):
    """终止占用指定 TCP 端口的进程（专用本地端口，占用者只能是本程序
    异常退出时残留的 node 桥接服务；复用旧服务会导致音源/接口过期——
    见 2026-09-18 主程序崩溃残留 node 后 /reload 404 的记录）。

    §8.175：`netstat` / `taskkill` 都是**控制台程序**，不加 `CREATE_NO_WINDOW`
    就会**弹两个黑框闪一下**（用户报的"切歌时控制台窗口闪烁两下"里那两下就是它们）。
    同文件起 node 时本来就加了，这两处当初漏了。

    §8.192：只负责"杀"，"等端口真的释放"交给 `clear_stale()`。
    """
    _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    killed = False
    for pid in _port_owner_pids(port):
        try:
            subprocess.run(["taskkill", "/F", "/PID", pid],
                           capture_output=True, timeout=10, creationflags=_flags)
            killed = True
        except Exception:  # noqa: BLE001
            pass
    return killed


def clear_stale(port=DEFAULT_PORT, wait_s=3.0, log=True):
    """**清掉任何占着桥接端口的残留进程**，并等端口真的释放。返回一个小结字典。

    §8.192（用户 2026-10-02 报："没有证书被杀毒软件干掉，手动信任后**残留 node 进程**，
    导致再次启动时在线音乐无效、不能点歌"）：旧实现只在 `/health` **有响应**时才清理

        if is_server_up(timeout=0.5, port=port):
            _kill_port(port)

    而这恰好漏掉最要命的一种残留：**进程还活着、端口还占着，但 HTTP 已经不响应**
    （被杀软强杀过 / 半死 / 卡住）。于是：探活失败 → 不清理 → 直接 `Popen` 新 node →
    新进程 bind 失败（EADDRINUSE）→ 自己退出 → 6 秒后报"桥接服务启动超时"，
    用户看到的就是"在线音乐无效、不能点歌"。

    现在改成**不看响应、只看端口**：只要端口被占就先清掉（谁占的都清 —— 该端口是本程序
    专用，见 `DEFAULT_PORT` 上面那段"刻意与 AVPlayer 错开"的注释），并轮询等它释放，
    免得"刚杀完立刻起"又被残留的 TIME_WAIT/未回收句柄绊一下。

    `log=True` 时把"杀了几个 PID / 等了几轮"写进桥接日志，方便下次排查是不是它救的场。
    """
    pids = _port_owner_pids(port)
    result = {"port": int(port), "pids": sorted(pids), "killed": False,
              "released": not pids, "waited_s": 0.0}
    if not pids:
        return result
    result["killed"] = _kill_port(port)
    deadline = time.time() + max(0.0, float(wait_s))
    while time.time() < deadline:
        if not _port_owner_pids(port):
            break
        time.sleep(0.2)
    result["released"] = not _port_owner_pids(port)
    result["waited_s"] = round(max(0.0, float(wait_s) - max(0.0, deadline - time.time())), 2)
    if log:
        _log_line(f"[桥接] 清理残留占用：端口 {port} "
                  f"PID={','.join(result['pids']) or '—'} "
                  f"killed={result['killed']} released={result['released']}")
    return result


def ensure_server(port=DEFAULT_PORT):
    """确保 node 桥接服务已启动，返回 True/False。线程安全，重复调用只拉起一次。"""
    global _proc
    # AUD-044：`_proc_alive` 分支必须再做一次短探活。只看进程存活会把
    # "半死/被杀软挂起/卡在加载音源"的 node 当成可用服务，后续请求全部撞死且永不重拉。
    if _proc_alive(_proc):
        if is_server_up(timeout=0.5, port=port):
            return True
        _log_line(f"[桥接] 子进程存活但 /health 不响应（端口 {port}），回收后重拉")
        _reap_proc()
        clear_stale(port)
    with _lock:
        if _proc_alive(_proc):
            if is_server_up(timeout=0.5, port=port):
                return True
            _log_line(f"[桥接] 子进程存活但 /health 不响应（端口 {port}），回收后重拉")
            _reap_proc()
            clear_stale(port)
        node = _node_path()
        if not node:
            from core import node_runtime
            _source, _dl, _err = node_runtime.node_status()
            if _dl:
                raise BridgeError("Node 运行时下载中，请稍后重试（首次使用需下载一次）")
            if _err:
                raise BridgeError(f"内置 Node 下载失败：{_err}。请安装 Node.js 20+ 后重试")
            raise BridgeError("未找到 node 运行时，请安装 Node.js 20+（启动时将自动下载）")
        if not os.path.isfile(SERVER_JS):
            raise BridgeError(f"桥接脚本缺失: {SERVER_JS}")
        # 端口可能被上次异常退出残留的 node 服务占用（本进程未管理）。
        # §8.192：**不再看 `/health` 是否响应来决定清不清** —— 旧写法
        # `if is_server_up(): _kill_port()` 恰好漏掉最要命的一类：进程活着、端口占着、
        # 但 HTTP 已经不响应（被杀软强杀/半死/卡住）。那类残留会让新 node bind 失败、
        # 自己退出，最终表现为"在线音乐无效、不能点歌"。
        # 现在直接按**端口占用**清：该端口是本程序专用（见 DEFAULT_PORT 上面那段
        # "刻意与 AVPlayer 错开"），谁占着都清；清完再等它真的释放，避免刚杀完立刻起。
        clear_stale(port)
        creationflags = 0
        try:
            creationflags = subprocess.CREATE_NO_WINDOW
        except AttributeError:
            pass
        try:
            # §2026-09-23（项①）：stdout/stderr 落盘到 TingXue_Bridge.txt，而不是 DEVNULL。
            # 写不进去（只读目录/权限）时退回 DEVNULL，绝不因为"记日志"把桥接拖挂。
            log_fp = _open_bridge_log(port)
            out = log_fp if log_fp is not None else subprocess.DEVNULL
            _proc = subprocess.Popen(
                [node, SERVER_JS, "--serve", str(port)],
                cwd=BRIDGE_DIR,
                stdout=out,
                stderr=out,
                creationflags=creationflags,
            )
        except OSError as e:
            _proc = None
            _close_bridge_log()        # AUD-049：Popen 失败时关掉刚打开的日志句柄
            raise BridgeError(f"启动桥接服务失败: {e}") from None
        # 最多等 6 秒探活，避免启动竞态
        deadline = time.time() + 6.0
        while time.time() < deadline:
            if is_server_up(timeout=0.5, port=port):
                return True
            if not _proc_alive(_proc):
                break
            time.sleep(0.2)
        # 超时报错时把"谁还占着端口"带上 —— 下次再出这类问题，日志里一眼能看出是残留没清掉
        # （§8.192：杀软杀过之后最典型的就是"新 node 起不来、旧占用还在"），
        # 而不是像以前那样只给一句"启动超时"让人猜。
        _owners = _port_owner_pids(port)
        # AUD-044：启动超时也要回收本次拉起的子进程（可能活着但永远不健康），
        # 否则它会被下一次 `ensure_server()` 当成可用服务，形成"永久卡死"。
        _log_line(f"[桥接] 启动超时，回收本次子进程（端口 {port}，"
                  f"占用 PID={','.join(sorted(_owners)) or '—'}）")
        _reap_proc()
        clear_stale(port, wait_s=1.0)
        raise BridgeError("桥接服务启动超时（请确认 node 与音源脚本正常）"
                          + (f"；端口 {port} 仍被 PID={','.join(sorted(_owners))} 占用"
                             if _owners else ""))


def shutdown():
    """关闭 node 桥接服务（主程序退出时调用）"""
    global _proc
    with _lock:
        if _proc_alive(_proc):
            try:
                _proc.terminate()
            except Exception:
                pass
            try:
                _proc.wait(timeout=3)
            except Exception:
                try:
                    _proc.kill()
                except Exception:
                    pass
        _proc = None
        # 子进程已退出 → 关掉诊断日志句柄（flush 并释放；下次 ensure_server 会重新打开）
        _close_bridge_log()


# ---------------------------------------------------------------- 业务接口


def list_sources(port=DEFAULT_PORT):
    """列出已加载音源及可用平台/音质/健康状态"""
    ensure_server(port)
    # 服务端 /sources 会等全部音源后台加载完成（16+ 个音源冷启动可能超 15s），
    # 超时须放宽，否则首开设置「音源管理」会误报失败
    data = _http_get("/sources", timeout=90.0, port=port)
    return data.get("sources", [])


def list_sources_full(port=DEFAULT_PORT):
    """列出音源（完整载荷）：{loading, cooldown, latency, sources, ratelimit}。

    §2026-09-19（项 E）：`list_sources()` 只返回 sources 数组，把服务端的 `loading` 与
    失败源 `cooldown`（剩余 ms）丢掉了 → UI 无法提示"仍有音源在加载/哪些源当前不可用"。
    这里保留完整载荷供状态展示；`list_sources()` 保持原返回形状（兼容既有调用）。

    §2026-09-23：`cooldown` 改为按 **(平台 × 音源)** 记账，键是可读的 `平台·音源`
    （如 `kw·monster`），值仍是剩余 ms —— 所以"取键 + 判正值"的老代码无需改动，
    只是提示文案会带上平台。另新增诊断用的 `latency`（`动作:平台·音源` → 平均成功耗时 ms），
    「秒连加分」的排序依据即来自它。
    """
    ensure_server(port)
    data = _http_get("/sources", timeout=90.0, port=port)
    if isinstance(data, dict):
        return data
    return {"sources": data if isinstance(data, list) else []}


def clear_cooldown(port=DEFAULT_PORT):
    """清空服务端的失败源冷却表（点"刷新音源"后立即重试全部音源，不等冷却过期）。

    §项 H：服务端该入口**同时清空限流桶**，因此用户被限流时点「刷新音源」即可立即恢复。
    返回 {ok, rateLimitCleared?}。"""
    try:
        return _http_get("/clear-cooldown", timeout=5.0, port=port)
    except BridgeError:
        return {"ok": False}


def reload_sources(port=DEFAULT_PORT):
    """热重载音源目录（POST /reload）：新增/更新/删除 sources/*.js 后调用，
    无需重启程序。返回 {ok, loaded, sources(可用列表), failed}。"""
    ensure_server(port)
    url = BASE_URL.format(port=port) + "/reload"
    req = urllib.request.Request(url, method="POST",
                                 headers={"User-Agent": "AVPlayer-lx-bridge"})
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
        raise BridgeError(f"音源热重载失败: {e}") from None


def search(platform="kw", keyword="", limit=20, page=1, port=DEFAULT_PORT):
    """平台搜索歌曲（分页），返回统一结构列表：
    [{platform, id, name, artist, album, duration, qualitys, extra?}]
    """
    ensure_server(port)
    if not keyword:
        return []
    data = _http_get("/search", {"platform": platform, "q": keyword,
                                 "limit": limit, "page": page}, port=port)
    return data.get("songs", [])


# ---------------------------------------------------------------- 榜单（§2026-09-23）
# 用户："各平台的榜单可以做吗？洛雪有这个功能，评估一下。"
# 四个平台的榜单接口今天全部可用（实测见 `tools/lx-source-bridge/search.js::CHARTS`
# 与 `tests/_tmp_board_check.py`：160/161 张能取到歌）。两条路径分开的理由见 server.js。
def charts(platform="kw", port=DEFAULT_PORT):
    """某个平台有哪些榜：`[{id, name}]`。

    纯静态表 —— 由 bridge 直接返回，**不发任何网络请求**（各平台"拉榜单列表"的接口
    洛雪自己都注释掉了，我们实测确认它是对的：酷我/腾讯那两个返回 0 条）。
    """
    ensure_server(port)
    data = _http_get("/charts", {"platform": platform}, port=port)
    return data.get("boards", [])


def chart(platform="kw", board="", limit=30, page=1, port=DEFAULT_PORT):
    """取某张榜的歌，返回结构与 `search()` **完全一致**：

    `[{platform, id, name, artist, album, duration, qualitys, extra?}]`

    正因为 `id` 用的就是各平台取址认的那个字段（kw/tx=songmid、kg=hash、wy=id），
    榜单里的歌可以直接走既有那套"点歌 / 收藏 / 下载 / 歌词"链路，界面也复用同一个行控件。
    """
    ensure_server(port)
    if not board:
        return []
    data = _http_get("/chart", {"platform": platform, "board": board,
                                "limit": limit, "page": page}, port=port)
    return data.get("songs", [])


# ---------------------------------------------------------------- 歌单（§2026-09-23 第 3 轮）
# 用户："再来看看歌单怎么实现，歌单可以不要歌单封面，其他跟排行榜差不多，多个页号选择。"
# 歌单是**三层**（分类分组 → 歌单列表 → 歌单详情），比排行榜深一层；四平台三层接口
# 今天全部可用且免加密（逐层实测见 `tests/_probe_playlist.js` 与文档 §8.121.6）。
def playlist_tags(platform="kg", port=DEFAULT_PORT):
    """某平台的歌单**分类分组**：`{"groups": [{name, list: [{id, name}]}], "sorts": [...]}`。

    · `groups[0]` 固定是「热门推荐」（`id` 为空 = 不带分类），所以切进去就有内容；
    · `sorts` 是该平台**真正支持**的排序（`["hot"]` 表示没有"最新"—— 网易就是这样：
      它的老列表接口传 `order=new` 会**静默返回 0 条**，界面据此把「最新」隐藏）。
    """
    ensure_server(port)
    data = _http_get("/pl-tags", {"platform": platform}, port=port)
    return {"groups": data.get("groups", []), "sorts": data.get("sorts", ["hot"])}


def playlists(platform="kg", group="", tag="", sort="hot", page=1, limit=0, port=DEFAULT_PORT):
    """某个分类下的**歌单列表**（可翻页）：

    `{"total": int, "page": int, "limit": int, "list": [{id, name, author, song_count, play_count}]}`

    `tag` 为空串 = 「热门推荐」（走"无分类"那条路）。`sort` ∈ 平台原生取值（见 `PL_SORT_LIST`）。

    `limit` = 每页条数：界面按歌单网格视口算"整行整列"后传下来（用户 2026-11-08
    "每页显示的数量希望能按窗口尺寸计算"），传 0 用桥接默认值（酷狗 20 / 其余 30）。
    """
    ensure_server(port)
    params = {"platform": platform, "group": group, "tag": tag,
              "sort": sort, "page": page}
    try:
        n = int(limit or 0)
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        params["limit"] = n
    return _http_get("/playlists", params, port=port)


def playlist_songs(platform="kg", id="", page=1, port=DEFAULT_PORT):
    """**歌单详情**（歌）：`{"info": {name, author, desc}, "total", "page", "songs": [...]}`。

    `songs` 的结构与 `search()` / `chart()` **完全一致**（id 是各平台取址认的那个字段），
    所以点歌 / 收藏 / 下载 / 歌词链路照样原样复用。
    """
    ensure_server(port)
    if not id:
        return {"info": {}, "total": 0, "page": 1, "songs": []}
    return _http_get("/playlist", {"platform": platform, "id": id, "page": page}, port=port)


def playlist_search(platform="kg", keyword="", page=1, limit=30, port=DEFAULT_PORT):
    """**搜歌单**（用户 §2026-09-23 第 4 轮："在线音乐增加歌单搜索"）。

    返回结构与 `playlists()` **完全一致**（`{total, page, limit, list}`）—— 界面上
    "歌单搜索结果"与"分类歌单列表"因此共用同一个列表控件与行渲染，
    点进去也都是同一个 `playlist_songs()`。
    """
    ensure_server(port)
    kw = (keyword or "").strip()
    if not kw:
        return {"total": 0, "page": 1, "limit": limit, "list": []}
    return _http_get("/pl-search", {"platform": platform, "q": kw,
                                    "page": page, "limit": limit}, port=port)


# ---------------------------------------------------------------- 歌手（§8.250）
# 用户（2026-11-07）："『歌手』选项卡其实最终是按『歌手』搜索歌曲……完全可以一次把歌手
# 在线缓存到本地，每次打开软件联网时更新一次就行。"
#
# `artist_list` 用于**建缓存**（按 A-Z 逐字母取一批），`artist_search` 用于搜索框即时搜；
# 两者返回统一的 `{name, cover, platform, id, songCount}`（见 `tools/lx-source-bridge/artists.js`）。
def artist_list(platform="wy", initial="A", limit=80, page=1, port=DEFAULT_PORT):
    """某平台按拼音首字母的一批歌手（`initial` 取 A-Z 或 '#'）。"""
    ensure_server(port)
    key = "tx" if str(platform).lower() in ("tx", "qq", "tencent") else "wy"
    return _http_get("/artist-list", {"platform": key, "initial": str(initial or "A").upper(),
                                      "limit": limit, "page": page}, port=port)


def artist_search(keyword="", limit=20, port=DEFAULT_PORT, platform="wy"):
    """关键词搜歌手，返回 `{total, list}`。

    `platform` ∈ `'wy' | 'tx' | 'kg' | 'kw'`（默认网易）。只有网易用于"按名字补歌手库"；
    其余三个是给"右键刷新头像 → 屏蔽当前平台、换下一个平台取"用的（§8.250 用户 2026-11-07）。
    """
    ensure_server(port)
    kw = (keyword or "").strip()
    if not kw:
        return {"total": 0, "list": []}
    return _http_get("/artist-search", {"q": kw, "limit": limit,
                                        "platform": platform or "wy"}, port=port)


def artist_songs(platform="wy", id="", page=1, limit=100, port=DEFAULT_PORT):
    """**按歌手 id 直取热歌**（用户 2026-11-07："每个歌手是否有固定的歌曲列表可以直接取"）。

    实测三家的返回都是"固定列表"，不需要按歌手名搜歌：
      · 网易 `/api/artist/{id}` → hotSongs（固定 50 首）；
      · 腾讯 `get_singer_detail_info`（sort=5 热度序，可翻页）；
      · 酷狗 `singer/song?singerid=`（可翻页）。

    `songs` 的结构与 `search()` / `chart()` 完全一致 → 点歌/收藏/下载/换源链路原样复用。
    """
    ensure_server(port)
    if not id:
        return {"platform": platform, "page": 1, "total": 0, "songs": []}
    data = _http_get("/artist-songs", {"platform": platform, "id": str(id),
                                       "page": page, "limit": limit}, port=port)
    # 桥接里统一叫 `list`，本项目的播放/列表链路统一叫 `songs` —— 这里对齐一次。
    data["songs"] = data.get("list") or []
    return data


# ---------------------------------------------------------------- 右键"搜索歌名/作者"
# 把"歌曲名 / 歌手"整理成**更适合直接拿去搜**的关键词（在线音乐右键 "搜索"歌名"" / "搜索"作者""）。
# 设计取向：**只做保守的清理，不"猜"**。理由是关键词会原样填进搜索框、用户能看见也能改，
# 但一旦我们猜错（比如把歌名当歌手），用户会以为是软件的 bug。所以：
#   · 歌名：只去掉括号及其内容（版本标注留下了会搜不准）；
#   · 歌手：多歌手只取第一位 + 过长截断（整串拿去搜等于搜不到）。
_BRACKET_RE = re.compile(r"[\(（\[【《][^\)）\]】》]*[\)）\]】》]")
# 歌名里的分隔符（破折号/连接号的各种写法）
_NAME_SEP_RE = re.compile(r"\s*[-–—－]\s*")
# 多歌手分隔：`\&`/`\\&`（洛雪对 `&` 做了转义，实测 artist 里是 `周杰伦\\\&五月天`）、
# 以及中文/全角分隔符 `、` `；` `;` `|` `｜` 与全角空格。
# AUD-050：**普通 `&` 与 `/` 不再当分隔符** —— 否则 `Simon & Garfunkel`、`AC/DC`、
# `Above & Beyond` 会被截成半截，搜索直接不准。宁可把整串拿去搜。
_ARTIST_SPLIT_RE = re.compile(r"(?:\\+&|、|；|;|\||｜|\u3000)+")
_ARTIST_MAX_LEN = 18
_NAME_MIN_HEAD = 2


def name_for_search(name) -> str:
    """歌曲名 → 搜索关键词：**去掉括号及其内容**，再取**第一个分隔符之前**的部分。

    1. 去括号：`(DJ何鹏版)`、`(KTV版伴奏)`、`【片段】` 这类版本标注留下会搜不准。括号可能多层
       （`(Live)(Remastered)`），故循环剥离到稳定。
    2. 取分隔符之前：实测 180 条真实搜索结果里，去括号后仍含破折号的 10 条**全部**是
       `歌名-版本/演唱会/钢琴版` 或 `歌名-歌手`（例如 `爱情主演(DJ何鹏版) - 欧阳尚尚`、
       `起风了 (旧版)-原曲：《ヤキモチ》—高桥优`、`晴天-文武贝钢琴版`）——破折号前才是真正的歌名。
       前面不足 `_NAME_MIN_HEAD` 个字时不切，避免把 `X-Ray` 这种名字切成 `X`。
    3. 全剥完若为空则退回原文——宁可给个不完美的关键词，也不要给个空词。
       同理，剥完只剩标点（如 `([{嵌套}])` → `)`）也退回原文：标点拿去搜等于搜不到。
    """
    text = str(name or "").strip()
    if not text:
        return ""
    out = text
    for _ in range(6):                     # 上限 6 轮，防病态输入
        new = _BRACKET_RE.sub("", out)
        if new == out:
            break
        out = new
    out = re.sub(r"\s{2,}", " ", out).strip(" \t-—_|")
    head = _NAME_SEP_RE.split(out, maxsplit=1)[0].strip(" \t-—_|")
    if len(head) >= _NAME_MIN_HEAD:
        out = head
    if not re.search(r"\w", out):          # 空 或 只剩标点 → 退回原文
        return text
    return out


def artist_for_search(artist) -> str:
    """歌手 → 搜索关键词：**多歌手只留第一位，过长再截断**。

    为什么要取第一位：实测有音源把一串艺人全塞进 artist 字段
    （`SILENT SIREN\\&miu-clips\\&陈壹千\\&高橋優\\&买辣椒也用券`），整串拿去搜等于搜不到；
    只取第一位命中率最高。截断只是兜底（正常歌手名远短于上限）。
    """
    text = str(artist or "").strip()
    if not text:
        return ""
    first = _ARTIST_SPLIT_RE.split(text, maxsplit=1)[0].strip()
    if not first:
        first = text
    return first[:_ARTIST_MAX_LEN].strip() or first[:_ARTIST_MAX_LEN]


# ---------------------------------------------------------------- 音质（码率）
# §项 J 下载音质选择：洛雪 userApi 生态的音质 key → 中文显示名。
# 各平台声明的音质不同（酷我 128k/320k/flac，企鹅还有 master/atmos…），所以选择列表必须
# 来自**歌曲自身声明的 qualitys**，不能用全局固定列表（否则会出现"选了但该歌不支持"）。
QUALITY_LABELS = {
    "128k": "128K（标准 mp3）",
    "192k": "192K（较高 mp3）",
    "320k": "320K（高品 mp3）",
    "flac": "FLAC（无损）",
    "flac24bit": "FLAC 24bit（Hi-Res 无损）",
    "hires": "Hi-Res（高解析）",
    "24bit": "24bit（高解析）",
    "wav": "WAV（无损未压缩）",
    "ape": "APE（无损）",
    "dsd": "DSD（无损）",
    "dolby": "杜比全景声",
    "atmos": "全景声 Atmos",
    "master": "臻品母带 Master",
}
# 由低到高（索引越大音质越高），用于下载音质下拉的排序（高 → 低），也就是洛雪里
# "128k → 320k → FLAC → Hi-Res"的档位顺序
_QUALITY_ORDER = ["128k", "192k", "320k", "flac", "flac24bit", "24bit",
                  "hires", "ape", "wav", "dsd", "dolby", "atmos", "master"]
_LOSSLESS_EXTS = {"flac": ".flac", "flac24bit": ".flac", "hires": ".flac",
                  "24bit": ".flac", "wav": ".wav", "ape": ".ape", "dsd": ".dsf"}
_KNOWN_AUDIO_EXT = (".mp3", ".ogg", ".flac", ".m4a", ".aac", ".wav", ".opus",
                    ".wma", ".ape", ".dsf", ".dff", ".aiff")


def quality_label(q) -> str:
    """音质 key → 显示名（未知 key 原样返回，新音质无需改代码即可显示）"""
    q = (q or "").strip()
    return QUALITY_LABELS.get(q.lower(), q) if q else ""


def quality_rank(q) -> int:
    """音质高低权重（越大越高）；未知 key 取高品级附近的保守值，保证已知档位排序稳定"""
    try:
        return _QUALITY_ORDER.index((q or "").strip().lower())
    except ValueError:
        return len(_QUALITY_ORDER) - 4


def sort_qualities(qualities) -> list:
    """把歌曲声明的音质按**由高到低**排序去重（下载选择下拉用）"""
    seen, out = set(), []
    for q in (qualities or []):
        q = (q or "").strip()
        k = q.lower()
        if q and k not in seen:
            seen.add(k)
            out.append(q)
    return sorted(out, key=quality_rank, reverse=True)


def audio_ext(quality="", url_hint="") -> str:
    """该音质/直链应使用的音频扩展名：**优先直链真实后缀**，其次按音质推断。

    实测教训：音质声明 ≠ 容器格式——同一首 128k，有的源给 `.mp3`、有的给 `.ogg`。所以有
    直链时以后缀为准；无损档位缺省给对应无损后缀（.flac/.wav/…），避免"无损被存成 .mp3"。
    """
    try:
        from urllib.parse import urlparse
        name = (urlparse(url_hint or "").path or "").rsplit("/", 1)[-1].lower()
        ext = os.path.splitext(name)[1]
        if ext in _KNOWN_AUDIO_EXT:
            return ext
    except Exception:  # noqa: BLE001
        pass
    return _LOSSLESS_EXTS.get((quality or "").strip().lower(), ".mp3")


# 只有这些档位才要求"文件内容必须真是 FLAC"（§8.223 假无损校验）
_FLAC_QUALITIES = frozenset({"flac", "flac24bit", "hires", "24bit"})


def assert_lossless_file(path, quality=""):
    """无损档位的**内容**校验：声称 flac/flac24bit/hires 的文件必须真是 `fLaC`。

    为什么不能只看时长：不少音源对 "flac" 请求直接回 mp3，扩展名由调用方按音质拼出来，
    时长校验会全部通过，用户最后拿到"名字是 .flac、里面是 mp3"的假无损。
    允许 ID3v2 标签排在 `fLaC` 之前（少数音源会先塞标签），按 ID3 头里的 syncsafe 长度
    精确跳过再验魔数；非无损档位不做判断（mp3/ogg 本来就没有统一魔数）。
    通过返回 True，不通过抛 BridgeError（由调用方按坏文件处理并换源）。
    """
    q = (quality or "").strip().lower()
    if q not in _FLAC_QUALITIES:
        return True
    try:
        with open(path, "rb") as f:
            head = f.read(10)
            off = 0
            if len(head) >= 10 and head[:3] == b"ID3" and head[3] in (2, 3, 4):
                # ID3v2 的 size 是 syncsafe 整数（每字节只用低 7 位）
                size = ((head[6] & 0x7F) << 21) | ((head[7] & 0x7F) << 14) | \
                       ((head[8] & 0x7F) << 7) | (head[9] & 0x7F)
                off = 10 + size
            f.seek(off)          # 没 ID3 时回到文件开头（否则会把判过的 10 字节当成魔数）
            magic = f.read(4)
    except OSError as e:
        raise BridgeError(f"无法读取文件校验无损格式：{e}") from None
    if magic != b"fLaC":
        raise BridgeError("不是真正的 FLAC（疑似假无损/音源降级），已按坏文件处理")
    return True


def is_lossless_quality(quality) -> bool:
    """该音质 key 是否声称无损（§8.224：只有这类档位才额外做"真解码 2 秒"校验）"""
    return (quality or "").strip().lower() in _FLAC_QUALITIES


def resolve_url(platform="kw", id="", quality=None, source=None, name=None,
                album_id=None, port=DEFAULT_PORT, refresh=False, exclude=None):
    """用已加载音源把歌曲 ID 换成可播放 URL；**先查持久化 URL 缓存**（对齐洛雪）。

    返回 {url, viaSource, quality, engine, fromCache?}；所有音源失败时抛 BridgeError。

    §2026-09-19 缓存语义（对照洛雪 dbService/modules/music_url + online.ts:getMusicUrl）：
    - `refresh=False`（默认）：命中缓存 → **直接返回，不发任何请求**（秒开，且音源失效也
      不影响已缓存歌曲）；未命中才走音源解析，成功后写缓存。
    - `refresh=True`：跳过缓存强制重解析（播放失败后由 UI 调用），并覆盖旧条目。
    - 重解析时自动带上"该平台最近成功的音源"作为 preferred，避免每次从慢源开始试。

    §2026-09-19 新增 `exclude`：「播放失败换源」用。传音源名（可多个，逗号分隔或列表）
    时服务端**本次尝试直接跳过**这些源 —— 因为多个源常常解析到**同一条直链**
    （实测酷我系 13 个源都返回同一个 `*-lv.kuwo.cn/...mp3`），只是"排到队尾"仍会被选中，
    导致"重新解析还是这个音源链接、依然播不了"。硬跳过才能真正换到不同来源。
    """
    ex = exclude or []
    if isinstance(ex, str):
        ex = [x.strip() for x in ex.split(",") if x.strip()]
    # ---- L1/L2 缓存命中：零网络返回（exclude 存在时不走缓存，避免又把坏源结果拿回来）----
    # ⚠ `ensure_server` 必须放在缓存检查**之后**（AUD-051）：命中缓存时不应为了一次本地
    # 读取去拉起 node 子进程；否则 node 缺失/被杀/启动超时时，已缓存歌曲也放不了，
    # 冷启动时还要白等最多 6 秒。
    if not refresh and not ex:
        hit = _url_cache.get(platform, id, quality)
        if hit and hit.get("url"):
            return {"url": hit["url"], "viaSource": hit.get("viaSource") or "",
                    "quality": hit.get("quality") or (quality or ""),
                    "engine": hit.get("engine") or "", "fromCache": True}

    # 未命中缓存（或强制刷新/换源）才需要 node 桥接
    ensure_server(port)

    params = {"platform": platform, "id": id}
    if quality:
        params["quality"] = quality
    # §C 源优先级：显式 source 优先；否则用该平台最近成功的音源（缓存里记的）
    pref = source or _url_cache.preferred_source(platform)
    if pref and pref not in ex:
        params["source"] = pref
    if ex:
        params["exclude"] = ",".join(ex)
    if name:
        params["name"] = name
    if album_id:
        params["album_id"] = album_id
    data = _http_get("/url", params, timeout=_RESOLVE_TIMEOUT_S, port=port)
    if "error" in data:
        tried = data.get("tried") or []
        detail = "; ".join(f"{t.get('source')}: {t.get('error')}" for t in tried) or data["error"]
        raise BridgeError(f"{data['error']}（{detail}）")
    # ---- 解析成功 → 写缓存 + 记录 preferred 源 ----
    try:
        # §2026-09-21 代码审查修复：`quality`（服务端**实际**音质）只存进条目，
        # **缓存键用请求音质** —— 与上面的 `_url_cache.get(..., quality)` 和
        # `invalidate_url_cache(..., quality)` 保持同一个键，否则缓存永不命中、
        # 坏链也删不掉（详见 `lx_url_cache.put` 的说明）。
        _url_cache.put(platform, id, data.get("quality") or quality,
                       data.get("url") or "", data.get("viaSource") or "",
                       data.get("engine") or "", key_quality=quality)
    except Exception as e:  # noqa: BLE001
        # §2026-09-22（修"静默吞异常"）：这里出错**不影响本次播放**（已经拿到直链了），
        # 但会让"下次点播零网络秒播"这条承诺悄悄失效 —— 原来是个裸 `except: pass`，
        # 用户只会感觉"缓存好像没用"。仍不抛（缓存失败不该让播放失败），但记一次。
        _log_once("lx_bridge.url_cache_put",
                  f"[在线音乐] URL 缓存写入失败（不影响本次播放，但下次无法秒播）：{e!r}")
    return data


def invalidate_url_cache(platform="", id="", quality=None):
    """播放失败时清除缓存条目（下次 resolve_url 会强制重解析）。
    不传 platform/id 时清空全部（供"清理歌曲 URL 缓存"入口）。返回删除条目数。"""
    if platform and id:
        return 1 if _url_cache.invalidate(platform, id, quality) else 0
    return _url_cache.clear()


def invalidate_url_cache_song(platform="", id=""):
    """§8.188：删掉这首歌**所有音质**的直链缓存（右键「重新缓存」用）。返回删除条目数。

    与 `invalidate_url_cache`（要指定音质、只删一条）的区别：这个按 `平台:id:` 前缀整首清，
    用户不必知道当初那份坏链是哪个音质解析出来的。
    """
    if platform and id:
        return int(_url_cache.invalidate_song(platform, id))
    return _url_cache.clear()


def url_cache_stats():
    """URL 缓存诊断：{count, path, preferred}"""
    return _url_cache.stats()



# ---------------------------------------------------------------- 音源管理


def _http_post(path, payload, timeout=40.0, port=DEFAULT_PORT):
    """POST JSON 并返回解析后的 JSON；失败抛 BridgeError"""
    url = BASE_URL.format(port=port) + path
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, method="POST", data=data,
        headers={"User-Agent": "AVPlayer-lx-bridge", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
        raise BridgeError(f"桥接服务请求失败: {e}") from None


def set_source_enabled(file, enabled, port=DEFAULT_PORT):
    """启用/停用指定音源（勾选管理）：立即热生效，返回 {ok, enabled, source}"""
    ensure_server(port)
    return _http_post("/set-source", {"file": file, "enabled": bool(enabled)}, port=port)


def _sanitize_js_filename(name):
    """音源文件名清洗：去掉 Windows 非法字符与空白，保留 .js"""
    name = os.path.basename(name or "").strip()
    for ch in '<>:"/\\|?*':
        name = name.replace(ch, "_")
    name = name.strip()
    if not name:
        name = "source.js"
    if not name.lower().endswith(".js"):
        name += ".js"
    return name


def _normalize_github_url(url):
    """GitHub 音源链接规范化：blob 页面 → raw 直链（github.com/xxx/blob/... 返回 HTML）"""
    url = (url or "").strip()
    if "github.com/" in url and "/blob/" in url:
        url = url.replace("/blob/", "/raw/")
    return url


# ---------------------------------------------------------------- 歌词（§项 O）
# 移植自洛雪 `renderer/worker/download/lrcTool.ts` + `store/download/action.ts`（用户建议参考原软件）。
# 洛雪的关键做法（我们照搬，并注明出处）：
#   1. **无时间戳的歌词视为无效**（`existTimeExp`）→ 当作失败、可换源。对字幕来说没有时间的
#      歌词本来就没用，早失败早换源。
#   2. **翻译/音译歌词要按主歌词的时间戳过滤**（`filterExtendedLyricLabel`）——两者时间轴常常
#      对不齐，直接把翻译整段贴上去会出现"字幕跳动/错位"。这是最容易被忽略、也最影响观感的一步。
#   3. **同名 .lrc**（音频路径换扩展名）+ **UTF-8 带 BOM**（Windows 播放器靠 BOM 识别编码），
#      洛雪另提供 GBK 选项。
#   4. 酷狗源歌词是 `[00:MM:SS.xx]`（多一个 00 小时段）→ `fixKgLyric` 去掉前导 `00:`。
_LYRIC_TIME_FIELD_RE = re.compile(r"^(?:\[[\d:.]+\])+")
_LYRIC_TIME_TOKEN_RE = re.compile(r"\d{1,3}(?::\d{1,3}){0,2}(?:\.\d{1,3})")
# 洛雪 existTimeExp = /\[\d{1,2}:.*\d{1,4}\]/
_EXIST_TIME_RE = re.compile(r"\[\d{1,2}:.*\d{1,4}\]")


def lyric_has_timestamps(lrc: str) -> bool:
    """歌词是否含时间标签（洛雪 existTimeExp 语义）：无时间轴 = 对字幕无用 → 视为无效"""
    return bool(_EXIST_TIME_RE.search(lrc or ""))


def fix_kg_lyric(lrc: str) -> str:
    """修正酷狗源歌词 `[00:MM:SS.xx]` → `[MM:SS.xx]`（洛雪 fixKgLyric）。

    洛雪原正则里的 `.` 未转义（匹配任意字符）；这里写作 `\\.` 更严格——实测源给的就是
    普通小数点，严格版不会漏匹配，也不会误伤。
    """
    return re.sub(r"\[00:(\d\d:\d\d\.\d+)\]", r"[\1]", lrc or "")


def _format_time_label(label: str) -> str:
    """时间标签规范化，用于主/扩展歌词时间轴比对。

    洛雪 `formatTimeLabel` 只去**前导** 0（`00:12.34` → `0:12.34`）。我们多做一步：
    同时去**小数尾随** 0（`0:25.600` → `0:25.6`）。原因：主歌词写 `[00:25.60]`、翻译写
    `[00:25.600]` 在同一瞬间（都是 25600ms）却因位数不同被判为"对不上"→ 整行翻译被丢弃，
    用户看到的就是"某几句没有翻译"。同一瞬间的不同写法必须视为相等。
    注意：只做**等价变换**，不同瞬间（如 `12.34` vs `12.35`）仍然不匹配——那正是洛雪
    要过滤掉的"错位翻译"。
    """
    label = re.sub(r"^0+(\d+)", r"\1", label or "")
    label = re.sub(r":0+(\d+)", r":\1", label)
    label = re.sub(r"\.0+(\d+)", r".\1", label)
    label = re.sub(r"\.(\d+?)0+$", r".\1", label)
    return label


def parse_lrc_time_labels(lrc: str) -> set:
    """收集主歌词里出现的全部时间标签（规范化后），供扩展歌词过滤用"""
    labels = set()
    for raw in re.split(r"\r\n|\n|\r", lrc or ""):
        line = raw.strip()
        m = _LYRIC_TIME_FIELD_RE.match(line)
        if not m:
            continue
        text = line[m.end():].strip()
        if not text:
            continue
        for t in _LYRIC_TIME_TOKEN_RE.findall(m.group(0)):
            labels.add(_format_time_label(t))
    return labels


def filter_extended_lyric_label(lrc_time_labels: set, extended_lyric: str) -> str:
    """只保留"时间戳在主语歌词里存在"的扩展歌词行（洛雪 filterExtendedLyricLabel）。

    对每行：若其部分时间戳不在主语歌词中，就用**匹配得上**的时间戳重建该行；一个都不匹配则丢弃。
    """
    out = []
    for raw in re.split(r"\r\n|\n|\r", extended_lyric or ""):
        line = raw.strip()
        m = _LYRIC_TIME_FIELD_RE.match(line)
        if not m:
            continue
        text = line[m.end():].strip()
        if not text:
            continue
        times = _LYRIC_TIME_TOKEN_RE.findall(m.group(0))
        if not times:
            continue
        keep = [t for t in times if _format_time_label(t) in lrc_time_labels]
        if not keep:
            continue
        if len(keep) != len(times):
            line = "".join(f"[{t}]" for t in keep) + text
        out.append(line)
    return "\n".join(out)


def build_lrc(lrc_data, with_translation=True, with_romanization=False,
              with_lxlyric=False) -> str:
    """组装最终 .lrc 文本（洛雪 buildLyrics 的对应实现）。

    - `with_translation`：合并翻译歌词（tlyric），按主歌词时间轴过滤
    - `with_romanization`：合并音译歌词（rlyric），同上过滤
    - `with_lxlyric`：附带洛雪**逐字**歌词（lxlyric）。§8.141 起**落盘链路默认开启**
      （`fetch_and_save_lyric*` 都传 True）：逐字数据打包成 `[wx:<base64>]` 一行追加到
      末尾 —— 它**不带时间标签**，标准播放器当元信息忽略，本项目 `lyrics.parse_lrc_ex`
      解回来喂给桌面歌词做真·逐字填充（见 `lyrics.encode_lxlyric` 的说明）。
      为什么不直接写洛雪的 `[awlrc:…]`：那个是洛雪私有格式、且我们自己的解析器也不认。
    """
    lrc_data = lrc_data or {}
    lyric = (lrc_data.get("lyric") or "").strip()
    tlyric = lrc_data.get("tlyric") or ""
    rlyric = lrc_data.get("rlyric") or ""
    lxlyric = lrc_data.get("lxlyric") or ""
    if not (with_translation and tlyric) and not (with_romanization and rlyric) \
            and not (with_lxlyric and lxlyric):
        return lyric
    labels = parse_lrc_time_labels(lyric)
    lrc = lyric
    if with_translation and tlyric:
        part = filter_extended_lyric_label(labels, tlyric)
        if part:
            lrc = lrc.strip() + "\n\n" + part + "\n"
    if with_romanization and rlyric:
        part = filter_extended_lyric_label(labels, rlyric)
        if part:
            lrc = lrc.strip() + "\n\n" + part + "\n"
    if with_lxlyric and lxlyric:
        tag = _encode_lxlyric(lxlyric)
        if tag:
            lrc = lrc.strip() + f"\n\n{tag}\n"
    return lrc


def _encode_lxlyric(lxlyric) -> str:
    """洛雪逐字歌词 → `[wx:<base64>]` 一行（`_lyr` 不可用时安静返回空串）。

    编码实现放在 `core/lyrics.py`（读它的是同一模块的 `parse_lrc_ex`），这样
    "写"和"读"只用维护一份格式定义。
    """
    if _lyr is None:
        return ""
    try:
        return _lyr.encode_lxlyric(lxlyric)
    except Exception:  # noqa: BLE001
        return ""


def build_awlrc(lrc_data) -> str:
    """洛雪 `buildAwlyric`：把各字段 base64 打包成 `[awlrc:lrc:<b64>,tlrc:<b64>,...]`。

    **默认不写进 .lrc**（见 `build_lrc`）：这是洛雪私有格式，标准播放器/字幕解析器不认。
    保留实现只为与洛雪逐字段对齐（真要逐字效果，我们的字幕功能直接读原始字段更合适）。
    """
    import base64
    lrc_data = lrc_data or {}
    parts = []
    for key, tag in (("lyric", "lrc"), ("tlyric", "tlrc"),
                     ("rlyric", "rlrc"), ("lxlyric", "awlrc")):
        v = (lrc_data.get(key) or "").strip()
        if v:
            b64 = base64.b64encode(v.encode("utf-8")).decode("ascii")
            parts.append(f"{tag}:{b64}")
    return f"[awlrc:{','.join(parts)}]" if parts else ""


def fetch_lyric(platform="kw", id="", name=None, album_id=None, source=None,
                port=DEFAULT_PORT, full=False, timeout=None):
    """取歌词（服务端 /lyric）：优先"提供音频的那个源"，再试其它支持 lyric 的源。

    返回 {lyric, tlyric, rlyric, lxlyric, viaSource, tried}；拿不到时 lyric 为空串
    （**不抛错**——歌词缺失不该让整个下载失败）。

    `full=True`（§歌词纠错）：服务端走**全量模式**（`full=1`）—— 一次把所有支持的歌词
    类型/逐字数据都取回来，供后台"第二遍全量再扫一遍"用。默认 `False` 与旧行为一致。
    `timeout`：覆盖默认的 `_LYRIC_TIMEOUT_S`（全量模式更慢，调用方可放宽）。
    """
    # §8.177 官方直连优先（wy/kg）：**手工候选列表**里带的正是平台 id，直连正好用得上。
    # 这样"搜歌词"窗里那些「歌词未加载 (待手动获取)」的网易云/酷狗行，点一下就有词了。
    # `source` 明确指定了某个音源时不抢 —— 那是调用方在定向验证某个源。
    if (not full and not source and _direct_lyric is not None and _direct_lyric.enabled()
            and platform in _direct_lyric.SUPPORTED and id):
        try:
            _d = _direct_lyric.lyric_by_id(platform, id, name or "", "")
        except Exception:  # noqa: BLE001
            _d = None
        if _d and (_d.get("lyric") or "").strip():
            _dl = fix_kg_lyric((_d["lyric"] or "").strip())
            if lyric_has_timestamps(_dl):
                return {"lyric": _dl, "tlyric": _d.get("tlyric") or "",
                        "rlyric": _d.get("rlyric") or "",
                        # §2026-11-09：直连酷狗现在会给 KRC 解出来的真逐字，**优先带上**
                        "lxlyric": fix_kg_lyric(_d.get("lxlyric") or ""),
                        "viaSource": _d.get("viaSource") or "", "tried": []}
    try:
        ensure_server(port)
        params = {"platform": platform, "id": id}
        if name:
            params["name"] = name
        if album_id:
            params["album_id"] = album_id
        if source:
            params["source"] = source
        if full:
            params["full"] = "1"
        data = _http_get("/lyric", params, timeout=(timeout or _LYRIC_TIMEOUT_S), port=port)
    except Exception as e:  # noqa: BLE001
        # AUD-055：兑现 docstring 的"不抛错"——桥接未起/限流/网络错误一律按空歌词返回，
        # 让调用方不会因为"没有歌词"而中断下载或播放。
        _log_once("lx_bridge.fetch_lyric",
                  f"[歌词] 获取失败（按空歌词返回）：{str(e)[:120]}")
        return {"lyric": "", "viaSource": "",
                "tried": [{"source": "", "error": str(e)[:120]}]}
    if not isinstance(data, dict):
        return {"lyric": "", "viaSource": "", "tried": []}
    lyric = data.get("lyric") or ""
    # 洛雪 existTimeExp：无时间轴的歌词对字幕无用 → 视为拿不到（便于上层说明原因）
    if lyric and not lyric_has_timestamps(lyric):
        return {"lyric": "", "tlyric": "", "rlyric": "", "lxlyric": "",
                "viaSource": data.get("viaSource") or "",
                "tried": (data.get("tried") or []) + [{"source": data.get("viaSource") or "",
                                                       "error": "歌词无时间轴（对字幕无用）"}]}
    return {"lyric": lyric,
            "tlyric": data.get("tlyric") or "",
            "rlyric": data.get("rlyric") or "",
            "lxlyric": data.get("lxlyric") or "",
            "viaSource": data.get("viaSource") or "",
            "tried": data.get("tried") or []}


def lyric_path_for(audio_path) -> str:
    """歌词文件路径：与音频**同名**、扩展名换 .lrc（洛雪同做法）"""
    base = os.path.splitext(audio_path or "")[0]
    return base + ".lrc" if base else ""


# ------------------------------------------------------------ 封面（§2026-09-21）
# 洛雪做法：下载歌曲时顺带取封面。它把封面**嵌入音频文件标签**（mp3 APIC / FLAC），
# 本项目照做（`core/pic_embed.py`，mutagen 写标签）—— **不再落盘同名 .jpg**
# （用户 §2026-09-21："jpg 不用留，没封面也没事"）。取封面失败**不影响下载**。


def fetch_pic(platform="kw", id="", name=None, album_id=None, source=None,
              cover=None, port=DEFAULT_PORT):
    """取封面 URL（服务端 /pic）。

    §2026-09-21（洛雪同思路）：服务端**优先平台原生封面** —— `cover`（搜索结果自带、
    最准，零额外请求）→ 腾讯按 albummid 拼 / 网易查详情；都拿不到才退回音源 pic。

    返回 {url, viaSource, tried}；拿不到时 url 为空串（**不抛错**）。"""
    ensure_server(port)
    params = {"platform": platform, "id": id}
    if name:
        params["name"] = name
    if album_id:
        params["album_id"] = album_id
    if source:
        params["source"] = source
    if cover:
        params["cover"] = cover
    try:
        data = _http_get("/pic", params, timeout=_LYRIC_TIMEOUT_S, port=port)
    except Exception:  # noqa: BLE001
        return {"url": "", "viaSource": "", "tried": []}
    if not isinstance(data, dict):
        return {"url": "", "viaSource": "", "tried": []}
    return {"url": data.get("url") or "",
            "viaSource": data.get("viaSource") or "",
            "tried": data.get("tried") or []}


def fetch_pic_bytes(url, timeout=20.0, max_bytes=8 * 1024 * 1024):
    """把封面 URL 读成 **bytes（只在内存里）**。

    §2026-09-21 用户："jpg 不用留，没封面也没事" —— 封面**直接嵌进音频文件标签**
    （`core/pic_embed.py`），不再落盘同名 .jpg。失败静默返回 None。
    """
    if not url or not url.startswith(("http://", "https://")):
        return None
    try:
        from urllib.parse import urlparse
        u = urlparse(url)
        headers = {"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*"}
        if u.scheme and u.netloc:
            headers["Referer"] = f"{u.scheme}://{u.netloc}/"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read(max_bytes + 1)
        if not data or len(data) < 64 or len(data) > max_bytes:
            return None
        return data
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------ §项 Q 跨平台取歌词

# 试的先后：网易云(wy) 歌词最全 → 腾讯(tx) → 酷狗(kg) → 酷我(kw)。
# 实测（用户 §2026-09-21）：同一首歌"选酷狗音乐时歌词下载不到，切成腾讯音乐就成功" ——
# 所以**不能只在当前平台的 id 上找**，要按名字去别的平台搜出新 id 再取。
LYRIC_PLATFORM_ORDER = ("wy", "tx", "kg", "kw")
_LYRIC_NAME_MIN_SCORE = 0.55          # 曲名相似度低于此值就不认这条件，免得张冠李戴
# §2026-09-23（用户）："歌词匹配错误率有点高，提升时长匹配的优先级"。
# 同一首歌常有多版本（DJ版/现场版/伴奏版）同名不同长度，只靠曲名分不开 —— 用**时长**
# 做决胜。
# §8.135（用户 2026-09-24）：容差提高到 **10%**（各平台时长口径的差异"只会相差一点点"），
# 但短歌/前奏曲要有绝对下限，否则 20 秒的歌只给 2 秒余量。
_LYRIC_DUR_TOL_MS = 3000              # 绝对下限
_LYRIC_DUR_TOL_RATIO = 0.10           # 相对容差（用户："时长相差 10% 以内的才会进一步比较"）
# §8.136（用户）：平台候选"**够不够好**"的门槛。低于它（或时长对不上）就要请 LRCLIB
# 来比一次 —— 见 `fetch_lyric_any`。0.80 是"曲名+歌手基本一致"的量级；
# `_LYRIC_NAME_MIN_SCORE`(0.55) 只是"别张冠李戴"的下限，不是"够好"。
_LYRIC_GOOD_SCORE = 0.80


def _lyric_dur_tol_ms(target_ms=0) -> int:
    """"时长一致"的容差：`max(3 秒, 目标时长 × 10%)`（§8.135 用户口径）。"""
    try:
        t = int(target_ms or 0)
    except Exception:  # noqa: BLE001
        t = 0
    if t <= 0:
        return _LYRIC_DUR_TOL_MS
    return max(_LYRIC_DUR_TOL_MS, int(t * _LYRIC_DUR_TOL_RATIO))


def _lyric_judge_key(sc, dur_ms, target_ms=0):
    """挑歌词的**统一判据**：`(tier, -相似度, 时长差)`。

    §8.136（用户）—— 这里换过一次口径，两轮的含义要对齐才不打架：
      · **时长是"闸门"**（`tier`）：只在容差内的候选进入首选层。用户原话
        "时长相差 10% 以内的**才会进一步比较**"。
      · **相似度是"胜负"**：闸门之内，**名字越像的越优先**。
      上一轮我把 `Δ` 放在相似度前面，等于让"时长相符但名字不太像"的候选压过
      "名字几乎一样、时长只差一点点"的 —— 用户实测到的正是这个：默认选中的那条
      相似度排到第 7、8 位。现在层内改成**相似度优先**、`Δ` 只做同分兜底。
    """
    tgt = int(target_ms or 0)
    d = float(dur_ms or 0)
    if tgt > 0 and d > 0:
        dist = abs(d - tgt)
        tier = 0 if dist <= _lyric_dur_tol_ms(tgt) else 1
    else:
        dist, tier = float("inf"), 2
    return (tier, -float(sc or 0), dist)


def _pick_lyric_candidate(scored, target_ms=0):
    """在"曲名已过关"的候选里挑一个：**时长当闸门、相似度决胜**。

    分层（§8.135 用户口径）：
      0 层 时长已知且 |Δ| ≤ 容差（`max(3s, 10%)`）→ 首选层
      1 层 时长已知但超出容差                     → 其次（"当然『时长已知』排在前"）
      2 层 时长未知                               → 最后（"时长未知只有前面的条件不符合才会考虑它"）
    层内**按曲名相似度降序**、同分再比 Δ（§8.136）。曲名门槛在调用方已经卡过，
    所以不会出现"时长碰巧一样、其实不是同一首"被选中。

    ⚠ 超容差**不做硬排除**（第 1 层就是兜底）：万一所有候选都超容差，
    硬排除会让用户"彻底没歌词"。
    """
    return min(scored, key=lambda item: _lyric_judge_key(
        item[1], item[0].get("duration"), target_ms))


def _lyric_match_good(sc, dur_ms, target_ms) -> bool:
    """这条候选"够不够好，不必再请外援"（§8.136）。

    判据两条：**名字够像** 且 **时长对得上**（任一方拿不到时长就不拿时长罚它）。
    不满足就要请 LRCLIB 来比一次 —— 只在"可疑"时发生，正常情况一次外部请求都不发。
    """
    if float(sc or 0) < _LYRIC_GOOD_SCORE:
        return False
    tgt = int(target_ms or 0)
    d = int(dur_ms or 0)
    if tgt <= 0 or d <= 0:
        return True
    return abs(d - tgt) <= _lyric_dur_tol_ms(tgt)


# ------------------------------------------------- §歌词纠错（第二遍全量再扫一遍）
# 用户诉求："第一遍取词之后，后台再全量扫一遍并纠错"。要点是**绝不瞎换**：
#   第一遍的 .lrc 已经能用（有时间轴），这里的职责只是"发现有明显更好的版本时才换"。
# 所以下面三个函数是**同一套判据**的三段：描述现状（`lyric_meta`）→ 打分排序
# （`lyric_quality_meta`，口径与 `_lyric_judge_key` / `_lyric_match_good` 一致）→
# 保守的"是否值得换"（`lyric_clearly_better`）。
_LXLYRIC_RE = re.compile(r"\[wx:")


def _time_token_to_ms(tok: str) -> int:
    """一个时间标签（`1:23` / `1:23.45` / `00:01:23.45`）→ 毫秒。

    与 `_LYRIC_TIME_TOKEN_RE` 同源：至多三段（时:分:秒）+ 可选小数。取**最后一段**为秒、
    倒数第二段为分、倒数第三段为时 —— 酷狗的 `[00:MM:SS.xx]` 那种多一段也能解析。
    """
    head, _, frac = (tok or "").partition(".")
    try:
        parts = [int(p) for p in head.split(":") if p != ""]
    except Exception:  # noqa: BLE001
        return 0
    if not parts:
        return 0
    sec = parts[-1]
    mn = parts[-2] if len(parts) >= 2 else 0
    hr = parts[-3] if len(parts) >= 3 else 0
    f = 0.0
    if frac:
        try:
            f = float("0." + frac)
        except Exception:  # noqa: BLE001
            f = 0.0
    return int((((hr * 60) + mn) * 60 + sec + f) * 1000)


def lyric_meta(lrc_text) -> dict:
    """一份 .lrc 文本的"体检结果"：`{lines, last_ms, has_time, lxlyric, bytes}`。

    刻意**复用既有解析件**（`_LYRIC_TIME_FIELD_RE` / `_LYRIC_TIME_TOKEN_RE` /
    `lyric_has_timestamps`），不另造一套解析器 —— 否则"是不是有时间轴"会有两种口径。
      · `lines`   非空行数；
      · `last_ms` 最后一个时间戳（ms，用于"覆盖到哪儿 / 与目标时长差多少"）；
      · `has_time` 是否含时间轴（`lyric_has_timestamps` 语义，与取词时的判据一致）；
      · `lxlyric`  是否含逐字数据（`[wx:]` 行，见 `lyrics.encode_lxlyric`）；
      · `bytes`    UTF-8 字节数。
    """
    text = lrc_text or ""
    lines, last_ms = 0, 0
    for raw in re.split(r"\r\n|\n|\r", text):
        line = raw.strip()
        if not line:
            continue
        lines += 1
        m = _LYRIC_TIME_FIELD_RE.match(line)
        if not m:
            continue
        for t in _LYRIC_TIME_TOKEN_RE.findall(m.group(0)):
            ms = _time_token_to_ms(t)
            if ms > last_ms:
                last_ms = ms
    # 2026-11-30：除了 `[wx:]` 载体，标准增强 LRC（行内 `<mm:ss.xxx>`）也算逐字。
    has_word = bool(_LXLYRIC_RE.search(text))
    if not has_word and _lyr is not None:
        try:
            has_word = bool(_lyr.has_word_lyric(text))
        except Exception:  # noqa: BLE001
            pass
    return {"lines": lines, "last_ms": last_ms,
            "has_time": lyric_has_timestamps(text),
            "lxlyric": has_word,
            "bytes": len(text.encode("utf-8"))}


def lyric_quality_meta(meta, score=0.0, target_ms=0) -> tuple:
    """歌词质量的**可排序键**：**越大越好**（`max` 取优）。

    方向与 `_lyric_judge_key`（越小越好、配 `min`）相反，但**判据口径完全一致**：
    "时长当闸门、相似度决胜"。这里额外把"有没有时间轴 / 有没有逐字 / 覆盖全不全"也编进去
    （它们是既定事实，不是"够不够好"的价值判断）：

      1. 有时间轴 > 没时间轴（洛雪 `existTimeExp`：没时间轴对字幕没用）；
      2. 有逐字 > 没有（`[wx:]`，桌面歌词真·逐字填充靠它）；
      3. 时长：落在容差内 > 已知但超容差 > 未知（`_lyric_dur_tol_ms`，与
         `_lyric_match_good` 同一容差）；
      4. 相似度分数高 > 低（第一决胜项）；
      5. 覆盖更全（`last_ms` 越接近 `target_ms`）> 更差；
      6. 行数多 > 少（同分兜底）。

    `meta` 取自 `lyric_meta()`；`score` 是命中的相似度（`matched.score`，0~1）；
    `target_ms` 是当前曲目时长（拿不到传 0，此时第 3/5 项退化为"未知"）。
    """
    m = meta or {}
    has_time = bool(m.get("has_time"))
    lx = bool(m.get("lxlyric"))
    last_ms = int(m.get("last_ms") or 0)
    lines = int(m.get("lines") or 0)
    tgt = int(target_ms or 0)
    if tgt > 0 and last_ms > 0:
        tier = 0 if abs(last_ms - tgt) <= _lyric_dur_tol_ms(tgt) else 1
        cover = 1.0 - min(1.0, abs(last_ms - tgt) / float(max(tgt, 1)))
    else:
        tier, cover = 2, 0.0
    return (1 if has_time else 0,
            1 if lx else 0,
            {0: 2, 1: 1}.get(tier, 0),
            round(float(score or 0), 4),
            round(cover, 4),
            lines)


def lyric_clearly_better(new_meta, old_meta, target_ms=0,
                        new_score=0.0, old_score=0.0) -> bool:
    """新版是否**明显更好**（保守：宁可少换，也不瞎换）。

    只有下面任一条成立才返回 True（都是"维度上的硬提升"，不是细微分差）：
      · 旧版没时间轴、新版有（能不能当字幕的底线，反过来则**一律不换**）；
      · 分数高出 **≥ 0.10**（同一套相似度，0.10 已是"另一条候选"的量级）；
      · 旧版时长超容差、新版落在容差内（同名多版本在这里被纠正）；
      · 新版有逐字、旧版没有（`[wx:]`）。

    刻意**不**用 `lyric_quality_meta` 的整体大小比较：那会把"分数高 0.01"也算作更好，
    在后台自动换词这种"用户看不见决策过程"的场景里太激进。
    """
    nm = new_meta or {}
    om = old_meta or {}
    n_time, o_time = bool(nm.get("has_time")), bool(om.get("has_time"))
    if o_time and not n_time:
        return False
    if n_time and not o_time:
        return True
    if float(new_score or 0) - float(old_score or 0) >= 0.10:
        return True
    tgt = int(target_ms or 0)
    n_last, o_last = int(nm.get("last_ms") or 0), int(om.get("last_ms") or 0)
    if tgt > 0 and n_last > 0 and o_last > 0:
        tol = _lyric_dur_tol_ms(tgt)
        if abs(o_last - tgt) > tol and abs(n_last - tgt) <= tol:
            return True
    return bool(nm.get("lxlyric")) and not bool(om.get("lxlyric"))


def _lrclib_score(lg, nm, artist) -> float:
    """LRCLIB 那条的"名字相似度"，供与平台候选同台评比（§8.136）。

    正常情况下库自己给了（`lrclib.fetch_best` 返回 `score`，已 round 2 位）；
    **万一没有就用平台那套 `_name_score` 现场算一个** —— 别把"字段缺失"当成 0 分
    （那会让 LRCLIB 永远输，而且输得毫无痕迹）。两套实现都是"与查询的归一化相似度"、
    阈值也都是 0.55，量级可比。
    """
    try:
        v = lg.get("score")
        if v is not None:
            return float(v)
    except Exception:  # noqa: BLE001
        pass
    return _name_score(nm, lg.get("trackName") or "", artist, lg.get("artistName") or "")


def _norm_name(s: str) -> str:
    """归一化用于比对：去括号补充说明、去空白/标点、小写、全角转半角。

    `笑纳 (DJ版)` → `笑纳`；`A-Lin` → `alin`；`起风了 (旧版)` → `起风了`。
    """
    s = (s or "").strip()
    # 全角 → 半角（只处理常见区间，不引依赖）
    out = []
    for ch in s:
        o = ord(ch)
        if o == 0x3000:
            out.append(" ")
        elif 0xFF01 <= o <= 0xFF5E:
            out.append(chr(o - 0xFEE0))
        else:
            out.append(ch)
    s = "".join(out)
    # 去括号内容（中英文括号都要）
    s = re.sub(r"[\(\（\[\【][^\)\）\]\】]*[\)\）\]\】]", "", s)
    s = re.sub(r"[\s\-_·、,，.。!！?？'\"“”‘’|/&+]+", "", s)
    return s.lower()


# 版本/音质/伴奏之类的"补充说明"：出现在曲名尾部时**不影响是同一首歌**。
# 例：`赤伶` vs `赤伶dj版`、`起风了` vs `起风了现场版`、`笑纳` vs `笑纳伴奏`。
# 判分只在**剥掉这些词之后**还剩东西时才算不匹配 —— 这正是区分
# "真·同一首加了个后缀" 和 "候选只是碰巧是查询串的子串" 的关键。
_VER_NOISE = (
    "dj", "live", "remix", "cover", "inst", "instrumental", "karaoke", "acoustic",
    "unplugged", "demo", "offvocal", "tv", "op", "ed", "ost", "mv", "ver",
    "version", "edit", "mix", "remaster", "remastered", "8d", "3d", "hd",
    "版", "版本", "正式版", "原版", "新版", "旧版", "修复版", "完整版", "完整",
    "伴奏", "纯音乐", "伴唱", "和声", "清唱", "合唱", "对唱", "独唱", "翻唱",
    "现场", "演唱会", "女声", "男声", "童声", "童声版", "钢琴", "吉他",
    "古筝", "二胡", "尤克里里", "口琴", "萨克斯", "小提琴", "片段", "抖音",
    "加速", "减速", "慢速", "慢摇", "串烧", "混音", "重制", "高清", "无损",
    "铃声", "试听", "电视", "电影", "剧场", "主题曲", "片头", "片尾",
    "插曲", "宣传曲", "推广曲", "原唱", "高音质",
)


def _leftover_is_noise(extra: str, *artists) -> bool:
    """`extra` 是不是能忽略的补充（版本后缀 / 歌手名）？剥不干净就说明不是同一首。

    为什么必须这么做（§2026-09-21 实测）：只判断子串包含会**大面积误配** ——
    查询 `zzz不存在的歌名qqq` 里恰好含有候选 `不存在的歌`，`aaaaaaaaa` 里含 `faaaaaaaaak`，
    于是乱名字也"匹配成功"并写下一份毫不相干的歌词。剥噪声词能把这类碰巧包含挡掉。

    `*artists`：查询侧/候选侧的歌手名。有些平台把歌手拼在曲名里（`赤伶李袁杰`），
    多出来的那段正好是歌手名时，也算同一首。
    """
    e = extra
    if not e:
        return True
    for ar in artists:
        aes = _norm_name(ar or "")
        if aes and (aes in e or e in aes):
            return True                   # 多出来的是歌手名（`赤伶李袁杰`），也是同一首
    while e:
        hit = ""
        for w in _VER_NOISE:
            if not w:
                continue
            if e.startswith(w) or e.endswith(w):
                hit = w
                break
        if not hit:
            return False
        e = e[len(hit):] if e.startswith(hit) else e[:-len(hit)]
    return True


def _contain_extra(a: str, b: str) -> str:
    """`a` 与 `b` 互相包含时，返回多出来的那段（`短` 在 `长` 里的前后残余）"""
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    i = long_.find(short)
    if i < 0:
        return long_
    return long_[:i] + long_[i + len(short):]


def _name_score(want_title, got_title, want_artist="", got_artist="") -> float:
    """0~1 的"像不像同一首歌"评分（曲名为主 + 歌手加成）"""
    a, b = _norm_name(want_title), _norm_name(got_title)
    if not a or not b:
        return 0.0
    if a == b:
        base = 1.0
    elif a in b or b in a:
        # 一个包含另一个：**多出来的必须只是版本后缀/歌手名**才算同一首
        # （"赤伶" vs "赤伶dj版" → 0.75；"zzz不存在的歌名qqq" vs "不存在的歌" → 0）
        base = 0.75 if _leftover_is_noise(_contain_extra(a, b), want_artist, got_artist) else 0.0
    else:
        base = 0.0
    wa, ga = _norm_name(want_artist), _norm_name(got_artist)
    if wa and ga:
        if wa == ga or wa in ga or ga in wa:
            base = min(1.0, base + 0.15)
        else:
            base -= 0.25                  # 歌手对不上 → 大概率是另一首同名歌
    return max(0.0, base)


def guess_title_artist(file_path_or_stem) -> list:
    """从文件名猜 (曲名, 歌手) 候选，按可能性排序。

    本项目里的命名多是 **曲名 - 歌手**（`护花使者 - 李克勤.flac`、`笑纳 - 花僮.mp3`），
    但也有 `歌手 - 曲名` 的，所以**两种都返回**，让调用方按顺序试（找不到再试下一种）。
    纯文件名/扩展名/音质后缀之类的干扰先清掉。
    """
    stem = os.path.splitext(os.path.basename(file_path_or_stem or ""))[0]
    stem = re.sub(r"[_]+", " ", stem).strip()
    if not stem:
        return []
    out = []
    # 常见分隔符：` - ` / `-` / `–` / `—`（最多切一刀，保留后半段的破折号）
    parts = re.split(r"\s*[-–—]\s*", stem, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        a, b = parts[0].strip(), parts[1].strip()
        out.append((a, b))                # 曲名 - 歌手（本项目最常见）
        out.append((b, a))                # 歌手 - 曲名
    else:
        out.append((stem, ""))
        # 退一步：把括号外的部分当曲名，括号里的当歌手（`歌名(歌手)`）
        m = re.match(r"^(.+?)[\(\（]([^\)\）]+)[\)\）]\s*$", stem)
        if m:
            out.append((m.group(1).strip(), m.group(2).strip()))
    # 去重且保持顺序
    seen, uniq = set(), []
    for t in out:
        if t not in seen and t[0]:
            seen.add(t)
            uniq.append(t)
    return uniq


def _try_lrclib(name, artist="", target_duration=0, tried=None):
    """用 **LRCLIB**（专业歌词库）取一份带时间轴的歌词；不适合/未命中返回 `None`。

    §2026-09-23（用户："看看能否借用专业的歌词网站"）。为什么只能自己做、不能靠音源插件：
    洛雪官方明确 `lyric`/`pic` **只对 local 源开放**，在线源的 actions 被硬性限制为
    `['musicUrl']`。详见 `core/lrclib.py` 顶部。

    定位是**兜底**：只在各 lx 平台都取不到时才被调用，所以对现有成功路径零影响。
    失败一律如实记进 `tried`（否则用户只看到"都没找到"，不知道还试过 LRCLIB）。
    """
    if _lrclib is None:
        if tried is not None:
            tried.append({"platform": "lrclib", "error": "歌词库模块不可用"})
        return None
    if not _lrclib.enabled():
        return None                     # 用户关掉了，不必在 tried 里刷存在感
    try:
        r = _lrclib.fetch_best(name, artist_name=artist, duration_ms=target_duration)
    except Exception as e:  # noqa: BLE001
        if tried is not None:
            tried.append({"platform": "lrclib", "error": f"异常：{str(e)[:60]}"})
        return None
    if r.get("ok") and (r.get("lyric") or "").strip():
        return r
    if tried is not None and r.get("error"):
        tried.append({"platform": "lrclib", "error": r["error"]})
    return None


def fetch_lyric_any(name, artist="", platforms=None, per_limit=6,
                    target_duration=0, port=DEFAULT_PORT, full=False) -> dict:
    """§项 Q：**跨平台**按"曲名 + 歌手"取歌词（不依赖当前播放平台）。

    为什么要它（用户 §2026-09-21）："选择酷狗音乐，歌词下载不到，但是切换成腾讯音乐，
    歌词就立刻下载成功了。我建议歌词的下载应不用拘泥于本平台，只要符合，可选择其他平台源。"

    原先的 `/lyric` 只拿"当前平台的 id"去要歌词，服务端也只在该平台内换源 —— 同一首歌
    在别的平台有 LRC，这里也拿不到。现在改成：按名字在 `LYRIC_PLATFORM_ORDER` 里逐个平台
    **搜出新 id**，再用那个 id 取歌词；曲名/歌手比对不上的候选直接跳过（宁缺勿错配）。

    §2026-09-23（用户）：新增 `target_duration`（毫秒，当前曲目的时长）。同名多版本
    （DJ版/现场版…）**只靠曲名分不开**，所以选定候选时改成**时长优先**（见
    `_pick_lyric_candidate`）。为 0 时行为与原先完全一致（纯曲名相似度）。

    返回与 `fetch_lyric` 同形的 dict，另加 `matched`（命中平台/id/曲名）与 `tried`（试过谁）。

    `full=True`（§歌词纠错）：透传给内部的 `fetch_lyric`，走服务端**全量模式**。
    """
    res = {"lyric": "", "tlyric": "", "rlyric": "", "lxlyric": "",
           "viaSource": "", "tried": [], "matched": {}}
    nm = (name or "").strip()
    if not nm:
        return res
    keyword = f"{nm} {artist}".strip()

    # ---- §8.177 官方直连**优先**（网易云 / 酷狗）----
    # 用户："网易云的那个直链取词也加入吧，不要删那些第三方的，反正连不上也会红名。"
    # 为什么放最前（§8.176 逐源记分卡）：源池里实际只有 1 个源真能供词、且只覆盖 wy/tx，
    # `kw`/`kg` 全灭；而官方接口直连**不需要音源、不需要第三方代理** ⇒ 先问它最稳。
    # 拿不到就照旧走"音源 → LRCLIB"，第三方源一个都不删（连不上自然会被记红/坏链）。
    # ⚠ `full=True`（后台纠错）**不走这个快路** —— 那一遍要的正是"把各平台都比一遍"。
    # ---- 检查一份歌词有没有逐字（lxlyric 独立数据 或 主歌词行内 <mm:ss.xxx>）----
    def _res_has_word(lyric_text, lxlyric_text="") -> bool:
        """§2026-11-30：判断一份歌词**有没有真逐字**。两种都算：
          · lxlyric 独立数据（酷狗 KRC 的 `[wx:]`）；
          · 主歌词行内 `<mm:ss.xxx>`（腾讯等源直接给的标准增强 LRC）。
        """
        if (lxlyric_text or "").strip():
            return True
        if _lyr is not None:
            try:
                return bool(_lyr.has_word_lyric(lyric_text or ""))
            except Exception:  # noqa: BLE001
                pass
        return False

    if not full and _direct_lyric is not None and _direct_lyric.enabled():
        for _p in (platforms or LYRIC_PLATFORM_ORDER):
            if _p not in _direct_lyric.SUPPORTED:
                continue
            try:
                _d = _direct_lyric.fetch_best(_p, nm, artist, duration_ms=target_duration)
            except Exception as e:  # noqa: BLE001
                res["tried"].append({"platform": f"{_p}(直连)", "error": f"异常：{str(e)[:60]}"})
                continue
            if not (_d and _d.get("ok")):
                res["tried"].append({"platform": f"{_p}(直连)",
                                     "error": (_d or {}).get("error") or "未命中"})
                continue
            _dsc = float(_d.get("score") or 0)
            _ddur = int(_d.get("durationMs") or 0)
            if _lyric_match_good(_dsc, _ddur, target_duration):
                _raw = fix_kg_lyric((_d.get("lyric") or "").strip())
                if lyric_has_timestamps(_raw):
                    # §2026-11-30：直连够好，但没逐字的话，**不立刻 return** ——
                    # 继续看下一个平台是不是带逐字的（最多多等一个请求，4 个平台里有逐字就赚）。
                    _d_has_word = _res_has_word(_raw, _d.get("lxlyric") or "")
                    if not _d_has_word:
                        _pending = {
                            "lyric": _raw,
                            "tlyric": _d.get("tlyric") or "",
                            "rlyric": _d.get("rlyric") or "",
                            "lxlyric": fix_kg_lyric(_d.get("lxlyric") or ""),
                            "viaSource": _d.get("viaSource") or "",
                            "matched": {"platform": _p, "id": _d.get("id") or "",
                                        "name": _d.get("trackName") or nm,
                                        "artist": _d.get("artistName") or artist,
                                        "score": round(_dsc, 2), "durationMs": _ddur,
                                        "targetMs": int(target_duration or 0),
                                        "how": "direct"},
                        }
                        res["tried"].append({"platform": f"{_p}(直连)",
                                             "error": (f"命中够好但无逐字（评分{_dsc:.2f}），"
                                                       "继续试下一个平台"
                                                       if not getattr(_direct_lyric, "_word_pending", False)
                                                       else "")})
                        # 只挂一次：已经有一个"够好但没逐字"的候选挂着，后面的继续找逐字
                        setattr(_direct_lyric, "_word_pending", True)
                        continue
                    res["lyric"] = _raw
                    res["tlyric"] = _d.get("tlyric") or ""
                    # §2026-11-09：直连酷狗带回来的 KRC 逐字（有就优先用）
                    res["rlyric"] = _d.get("rlyric") or ""
                    res["lxlyric"] = fix_kg_lyric(_d.get("lxlyric") or "")
                    res["viaSource"] = _d.get("viaSource") or ""
                    res["matched"] = {"platform": _p, "id": _d.get("id") or "",
                                      "name": _d.get("trackName") or nm,
                                      "artist": _d.get("artistName") or artist,
                                      "score": round(_dsc, 2), "durationMs": _ddur,
                                      "targetMs": int(target_duration or 0),
                                      "how": "direct"}
                    return res
            res["tried"].append({"platform": f"{_p}(直连)",
                                 "error": f"命中但存疑（评分{_dsc:.2f}）"})
        # §2026-11-30：直连所有平台都走完了还没逐字 → 用挂起的那个够好候选
        _pending = getattr(_direct_lyric, "_word_pending", None)
        setattr(_direct_lyric, "_word_pending", False)
        if _pending:
            res["lyric"] = _pending["lyric"]
            res["tlyric"] = _pending["tlyric"]
            res["rlyric"] = _pending["rlyric"]
            res["lxlyric"] = _pending["lxlyric"]
            res["viaSource"] = _pending["viaSource"]
            res["matched"] = _pending["matched"]
            return res

    # ---- §8.136（用户）：LRCLIB 从"纯兜底"升级为"**可疑时的仲裁者**" ----
    # 用户："LRCLIB 歌词库准确率很高，完全可以加入自动搜索比较"。方向对，但**不能改成
    # 每次都先问它**：它是外网（Cloudflare）、串行且最少间隔 250ms（`lrclib.MIN_INTERVAL_S`），
    # 而自动取词发生在每次起播/补词 —— 每次都问会给常态路径平白加一次外部请求。
    # 所以口径是：
    #   · 平台候选**够好**（`_lyric_match_good`：名字 ≥0.80 且时长对得上）→ 直接采用，
    #     LRCLIB **一次都不发**（速度与旧版完全一致）；
    #   · 平台候选**可疑**（名字不够像 / 时长对不上）→ 请 LRCLIB 比一次，
    #     用**同一套判据** `_lyric_judge_key` 决胜（准确率的增量就在这里）。
    lrclib_tried = []

    def _ask_lrclib():
        """请 LRCLIB 来一次（幂等：同一次取词最多请求一遍）。"""
        if lrclib_tried:
            return None
        lrclib_tried.append(1)
        return _try_lrclib(nm, artist, target_duration, res["tried"])

    def _accept_lrclib(lg):
        """采用 LRCLIB 的结果；没时间轴就不采用（返回 None，交调用方继续）。"""
        raw = fix_kg_lyric((lg.get("lyric") or "").strip())
        if not lyric_has_timestamps(raw):
            res["tried"].append({"platform": "lrclib", "error": "返回的歌词没有时间轴"})
            return None
        res["lyric"] = raw
        res["viaSource"] = "LRCLIB"
        res["matched"] = {"platform": "lrclib", "id": "lrclib",
                          "name": lg.get("trackName") or nm,
                          "artist": lg.get("artistName") or artist,
                          "durationMs": int(lg.get("durationMs") or 0),
                          "targetMs": int(target_duration or 0),
                          "how": lg.get("how") or "",
                          "score": round(_lrclib_score(lg, nm, artist), 2)}
        return res

    # §8.159（用户）：全量模式（后台纠错）**必须真的比**。"第一个够好的平台就 return" 这条默认路径
    # 在纠错场景下等于白跑 —— 各平台都是按速度排的，第二遍多半又命中同一份，永远换不掉。
    # 所以 `full=True` 时改成：**每个平台都问一遍**，把"够好"的候选收起来，
    # 最后按同一套判据挑最优（先看够不够好 → 再看有没有真逐字 → 最后比 `_lyric_judge_key`）。
    _full_cands = []
    _full_suspect = False       # AUD-052：全量模式下出现过"存疑"候选 → 结尾要请 LRCLIB 仲裁
    # §2026-11-30：非全量默认路径也不立刻 return —— 够好但没逐字就挂起，
    # 继续看下一个平台；后面有逐字的就把挂起的换掉。最多多等 (N-1) 次请求，换真逐字歌词。
    _plat_pending = None          # 挂起的够好候选（字典）
    _plat_pending_info = None     # 对应的 matched 信息

    for plat in (platforms or LYRIC_PLATFORM_ORDER):
        try:
            cands = search(plat, keyword, limit=per_limit, port=port) or []
        except Exception as e:  # noqa: BLE001
            res["tried"].append({"platform": plat, "error": f"搜索失败：{str(e)[:60]}"})
            continue
        if not cands:
            res["tried"].append({"platform": plat, "error": "无搜索结果"})
            continue
        scored = []
        for s in cands:
            sc = _name_score(nm, s.get("name") or "", artist, s.get("artist") or "")
            if sc >= _LYRIC_NAME_MIN_SCORE:
                scored.append((s, sc))
        if not scored:
            # 一个都没过曲名门槛：把"最接近的那个"写进 tried，便于用户看出到底搜到了啥
            got, got_sc = max(
                ((s, _name_score(nm, s.get("name") or "", artist, s.get("artist") or ""))
                 for s in cands), key=lambda x: x[1])
            res["tried"].append({"platform": plat,
                                 "error": f"最接近的也不匹配（{got.get('name') or ''}，"
                                          f"评分{got_sc:.2f}）"})
            continue
        best, best_sc = _pick_lyric_candidate(scored, target_duration)
        try:
            r = fetch_lyric(platform=plat, id=best.get("id") or "",
                            name=best.get("name") or nm,
                            album_id=(best.get("extra") or {}).get("album_id"),
                            port=port, full=full)
        except Exception as e:  # noqa: BLE001
            res["tried"].append({"platform": plat, "error": f"取歌词失败：{str(e)[:60]}"})
            continue
        if (r.get("lyric") or "").strip():
            _pdur = int(best.get("duration") or 0)
            _plat_matched = {"platform": plat, "id": best.get("id") or "",
                             "name": best.get("name") or "", "score": round(best_sc, 2),
                             "durationMs": _pdur,
                             "targetMs": int(target_duration or 0)}
            if _lyric_match_good(best_sc, _pdur, target_duration):
                if not full:
                    # §2026-11-30：够好，检查有没有真逐字
                    _has_word = _res_has_word(r.get("lyric"), r.get("lxlyric") or "")
                    if _has_word:
                        # 有逐字 → 直接用（比挂起的那个好）
                        res.update(r)
                        res["matched"] = _plat_matched
                        return res
                    # 没逐字 → 挂起这个够好候选，继续看后面的平台有没有逐字
                    if _plat_pending is None:
                        _plat_pending = dict(r)
                        _plat_pending_info = _plat_matched
                        res["tried"].append({"platform": plat,
                                             "error": (f"命中够好但无逐字（评分{best_sc:.2f}），"
                                                       "继续试下一个平台")})
                    else:
                        res["tried"].append({"platform": plat,
                                             "error": (f"命中够好但无逐字（评分{best_sc:.2f}），"
                                                       "已有挂起候选，继续试下一个")})
                    continue
                # §8.159：全量模式**不提前返回** —— 收进候选，继续问下一个平台
                _full_cands.append((best, best_sc, _pdur, dict(_plat_matched), dict(r)))
                continue
            if full:
                # AUD-052：全量模式下"存疑"也不能提前 return —— 否则后面的平台
                # 根本没被搜索/比较。先计入候选，结尾统一和 LRCLIB 一起判优。
                _full_cands.append((best, best_sc, _pdur, dict(_plat_matched), dict(r)))
                _full_suspect = True
                res["tried"].append({"platform": plat, "error": (
                    f"命中但存疑（评分{best_sc:.2f}），留待全量比较")})
                continue
            # §8.136：**可疑** → 让 LRCLIB 用同一套判据仲裁一次
            lg = _ask_lrclib()
            if lg:
                _lr = _lyric_judge_key(_lrclib_score(lg, nm, artist),
                                       lg.get("durationMs"), target_duration)
                _pl = _lyric_judge_key(best_sc, _pdur, target_duration)
                if _lr < _pl and _accept_lrclib(lg) is not None:
                    res["tried"].append({"platform": plat, "error": (
                        f"命中但存疑（评分{best_sc:.2f}"
                        f"{'，时长对不上' if _pdur else '，无时长'}），"
                        "改用 LRCLIB（判据更优）")})
                    return res
            res["tried"].append({"platform": plat, "error": (
                f"命中但存疑（评分{best_sc:.2f}），LRCLIB 未更优 → 仍用平台结果")})
            res.update(r)
            res["matched"] = _plat_matched
            return res
        res["tried"].append({"platform": plat, "error": "该平台无可用歌词"})

    # ---- §8.159 全量模式：把各平台"够好"的候选放一起选最优 ----
    if full and _full_cands:
        def _cand_key(c):
            """越小越好。正确性**永远第一**：够好候选（名字+时长都过门槛）统一排在存疑前面；
            只有在**同一 correctness tier 内**（都够好 或 都存疑），才看有没有真逐字。
            这样一个"存疑但有逐字"的候选不会爬到"够好但没逐字"的前面 —— 正确性优先。

            细分：
              ① correctness tier：够好(0) > 存疑(1)
                 够好 = `_lyric_match_good(score, duration, target_ms)` 通过
                 （名字 ≥ 0.80 且时长落在容差内）。
              ② 够好层内：有逐字(0) > 无逐字(1)；存疑层里逐字不加分（别让逐字洗白存疑候选）。
                 逐字两种都算：`lxlyric` 独立数据 + 主歌词行内 `<mm:ss.xxx>`。
              ③ `_lyric_judge_key`：同一 tier 内部再按时长闸门、相似度决胜。
            """
            # ① correctness tier
            is_good = 0 if _lyric_match_good(c[1], c[2], target_duration) else 1
            # ② 逐字 tiebreaker（只在够好层里生效）
            _m = c[4] or {}
            _lyr_txt = str(_m.get("lyric") or "")
            _lx_txt = str(_m.get("lxlyric") or "")
            _has_word = bool(_lx_txt) or (
                bool(_lyr_txt) and _res_has_word(_lyr_txt, ""))
            word_tie = 0 if (is_good == 0 and _has_word) else 1
            # ③ 同一 tier 内部的细节排序（与自动选歌单平台路径完全同一套口径）
            return (is_good, word_tie,
                    _lyric_judge_key(c[1], c[2], target_duration))

        _win = min(_full_cands, key=_cand_key)
        # AUD-052：本轮只要出现过"存疑"候选，就再和 LRCLIB 用同一套 judge_key 比一次；
        # LRCLIB 更优则整体改用 LRCLIB（与单平台路径口径一致）。
        if _full_suspect:
            lg = _ask_lrclib()
            if lg:
                _lr = _lyric_judge_key(_lrclib_score(lg, nm, artist),
                                       lg.get("durationMs"), target_duration)
                _pl = _lyric_judge_key(_win[1], _win[2], target_duration)
                if _lr < _pl and _accept_lrclib(lg) is not None:
                    for _c in _full_cands:
                        res["tried"].append({
                            "platform": _c[3].get("platform") or "",
                            "error": (f"候选被 LRCLIB 取代（评分{_c[1]:.2f}，"
                                      "判据劣于 LRCLIB）")})
                    return res
        for _c in _full_cands:
            if _c is not _win:
                res["tried"].append({
                    "platform": _c[3].get("platform") or "",
                    "error": (f"也是够好的候选但未选中（评分{_c[1]:.2f}"
                              f"{'，有逐字' if str((_c[4] or {}).get('lxlyric') or '').strip() else ''}）")})
        res.update(_win[4])
        res["matched"] = _win[3]
        if len(_full_cands) > 1:
            res["compared"] = len(_full_cands)     # §8.159：这一遍真比了几个平台（日志/自检用）
        return res

    # ---- §2026-11-30：各平台都走完了还没逐字 → 用挂起的那个够好候选 ----
    if _plat_pending is not None:
        res.update(_plat_pending)
        res["matched"] = _plat_pending_info or {}
        return res

    # ---- §2026-09-23（用户）：各 lx 平台都没有 → 试 LRCLIB 专业歌词库兜底 ----
    # §8.136 起：若上面已经为"存疑"请过它一次，这里不再重复请求（`_ask_lrclib` 幂等）。
    lg = _ask_lrclib()
    if lg:
        _accept_lrclib(lg)
    return res


def fetch_and_save_lyric_any(audio_path, name, artist="", encoding=None,
                             with_translation=True, platforms=None,
                             target_duration=0, port=DEFAULT_PORT,
                             full=False) -> dict:
    """§项 Q：跨平台取歌词并写成"与音频同名的 .lrc"。

    与 `fetch_and_save_lyric` 的唯一区别是**不要求平台 id**（本地歌曲没有平台 id）——
    这正是"自动补充下载歌词"（设置里的开关，用户第 2 条）能对**本地文件**生效的前提。

    §2026-09-23：`target_duration`（毫秒）透传给 `fetch_lyric_any`，让同名多版本按**时长**
    决胜（用户："错误率有点高，提升时长匹配的优先级"）。

    `full=True`（§歌词纠错）：透传给 `fetch_lyric_any` → `fetch_lyric`，走服务端**全量模式**。
    """
    if not audio_path:
        return {"ok": False, "path": "", "reason": "音频路径为空", "tried": [],
                "matched": {}, "bytes": 0, "hasTranslation": False}
    data = fetch_lyric_any(name, artist=artist, platforms=platforms,
                           target_duration=target_duration, port=port, full=full)
    raw = data.get("lyric") or ""
    if not raw:
        return {"ok": False, "path": "", "viaSource": data.get("viaSource") or "",
                "reason": "各平台均未找到匹配歌词", "tried": data.get("tried") or [],
                "matched": data.get("matched") or {},
                "bytes": 0, "hasTranslation": False}
    if not lyric_has_timestamps(raw):
        return {"ok": False, "path": "", "reason": "歌词无时间轴（对字幕无用）",
                "tried": data.get("tried") or [],
                "matched": data.get("matched") or {},
                "bytes": 0, "hasTranslation": False}
    raw = fix_kg_lyric(raw)
    text = build_lrc({"lyric": raw, "tlyric": data.get("tlyric") or "",
                      "rlyric": data.get("rlyric") or "",
                      # §8.141：逐字歌词也一起落盘（`[wx:]` 行）。酷狗的逐字同样有
                      # `[00:MM:SS.xx]` 那种三段时间戳，跟着主歌词一起修。
                      "lxlyric": fix_kg_lyric(data.get("lxlyric") or "")},
                     with_translation=with_translation,
                     with_lxlyric=True)
    path = save_lyric(text, audio_path, encoding=encoding)
    if not path:
        return {"ok": False, "path": "", "reason": "歌词写入失败",
                "tried": data.get("tried") or [],
                "matched": data.get("matched") or {},
                "bytes": 0, "hasTranslation": False}
    return {"ok": True, "path": path, "viaSource": data.get("viaSource") or "",
            "matched": data.get("matched") or {}, "tried": data.get("tried") or [],
            "bytes": os.path.getsize(path),
            "hasTranslation": bool((data.get("tlyric") or "").strip() and with_translation)}


def search_lyric_candidates(keyword, platforms=None, per_limit=6,
                            target_duration=0, port=DEFAULT_PORT) -> list:
    """§2026-09-21（用户）：按关键词跨平台搜出**可供人工挑选的歌词候选**（只搜不取词）。

    与 `fetch_lyric_any()` 的区别（这是本函数存在的理由）：
      · `fetch_lyric_any` 是**自动**挑"最像的那一条"，判不准就放弃；
      · 而用户遇到的情况恰恰是"自动挑不出来" —— 关键词本身不对（本地文件名不规范、
        曲名带一堆后缀），或原平台就是没有。这时候**只能把候选都摆出来让人挑**。
    所以这里不做"匹配不上就丢"，而是全都返回，并把相似度作为**排序依据**给出来。

    只做搜索是刻意的：搜索很快（一次 HTTP），而**取词很慢**（每条一次）。
    分成两步，界面才能"先把列表铺出来，再一条条把歌词填进去"。
    取词请用 `enrich_lyric_candidate()`。

    返回 `[{platform, id, name, artist, album_id, duration, score, key,
             lyric, line_count, first_line, has_time, error}, …]`
    """
    out = []
    kw = (keyword or "").strip()
    if not kw:
        return out
    order = list(platforms or LYRIC_PLATFORM_ORDER)
    for pi, plat in enumerate(order):
        try:
            cands = search(plat, kw, limit=per_limit, port=port) or []
        except Exception as e:  # noqa: BLE001
            out.append({"platform": plat, "error": f"搜索失败：{str(e)[:60]}",
                        "name": "", "id": "", "key": f"{plat}:"})
            continue
        for s in cands:
            sid = s.get("id") or ""
            out.append({
                "platform": plat,
                "id": sid,
                # `key` 是**稳定标识**：UI 侧要拿它把"后取到的歌词"贴回原来那一行。
                # 不能用 `id(dict)` —— 取词若另起一次搜索，返回的是**新字典对象**，对不上
                # （这是第一版的真实缺陷：列表铺出来了却永远不更新）。
                "key": f"{plat}:{sid}",
                "name": s.get("name") or "",
                "artist": s.get("artist") or "",
                "album_id": (s.get("extra") or {}).get("album_id"),
                # §2026-09-23：把搜索结果自带的封面地址也带上。酷狗的搜索接口自带
                # `union_cover`（服务端 `search.js::kgCover` 已拼好），带着它去 `/pic`
                # 就是**零额外请求**直接命中（见 server.js `/pic` 的"平台原生优先"）。
                "cover": s.get("cover") or "",
                "duration": s.get("duration") or 0,
                "score": round(_name_score(kw, s.get("name") or "", "", ""), 2),
                "_order": pi,
                "lyric": "", "line_count": 0, "first_line": "", "has_time": False,
                "error": "",
            })
    # §2026-09-23（用户）：把 **LRCLIB** 也作为一个候选源摆进列表。
    # 它排在最末（`_order=99`）：一来它是兜底性质，二来用户最常用的还是那几个音乐平台。
    # 但它的**时长信息通常更准**（专业歌词库按录音版本登记），所以人工挑的时候很有用。
    out.extend(_lrclib_candidates(kw, target_ms=target_duration, limit=per_limit))
    # 相似度高的在前；同分按平台优先级（网易云歌词最全），兜底源（lrclib）垫在同分末尾
    out.sort(key=lambda x: (-float(x.get("score") or 0), int(x.get("_order") or 0)))
    return out


def _lrclib_candidates(keyword, target_ms=0, limit=6):
    """把 **LRCLIB** 的搜索结果也做成候选（§2026-09-23 用户："借用专业歌词网站"）。

    与兜底那条路（`_try_lrclib`）的区别：这里是为了让用户在**列表里看见并挑选**，
    所以只要名字对得上就摆出来，不替他决定。
    返回结构与 `search_lyric_candidates` 一致，`platform="lrclib"`。

    它**已经自带歌词**（LRCLIB 的 search 接口直接返回 `syncedLyrics`），所以我把
    `lyric/has_time/line_count/first_line` 就地填好 —— `enrich_lyric_candidate()` 看到
    已有歌词会跳过再次请求（省一次配额）。
    """
    if _lrclib is None or not _lrclib.enabled():
        return []
    try:
        rs = _lrclib.search_candidates(keyword, target_ms=target_ms, limit=limit) or []
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in rs:
        raw = (r.get("lyric") or "").strip()
        if not raw:
            continue
        it = {"platform": "lrclib", "id": r.get("id") or "",
              "key": f"lrclib:{r.get('id')}",
              "name": r.get("trackName") or "",
              "artist": r.get("artistName") or "",
              "album": r.get("albumName") or "",
              "album_id": None, "cover": "",
              "duration": int(r.get("durationMs") or 0),
              "score": r.get("score") or 0.0,
              "_order": 99,                    # 兜底源，排在所有 lx 平台之后
              "lyric": "", "line_count": 0, "first_line": "", "has_time": False,
              "error": ""}
        _fill_lyric_fields(it, raw)
        out.append(it)
    return out


def enrich_lyric_candidate(item, port=DEFAULT_PORT) -> dict:
    """把**一条**候选的歌词取回来，**原地**填进 `lyric / line_count / first_line /
    has_time / error`，并返回同一个 dict。

    原地填是关键：UI 手里那份对象与列表行是绑定的，换新对象就等于把行丢了。
    """
    if not isinstance(item, dict) or not item.get("id"):
        return item
    # §2026-09-23：LRCLIB 的候选**在搜索阶段就把词带回来了**（它的 search 接口直接返回
    # `syncedLyrics`）→ 不必再发一次请求，就地算好列表要显示的字段。
    if (item.get("lyric") or "").strip():
        return _fill_lyric_fields(item, item.get("lyric"),
                                  item.get("lxlyric") or "")
    try:
        r = fetch_lyric(platform=item.get("platform") or "", id=item.get("id") or "",
                        name=item.get("name") or "", album_id=item.get("album_id"),
                        port=port)
    except Exception as e:  # noqa: BLE001
        item["error"] = f"取词失败：{str(e)[:60]}"
        return item
    raw = (r.get("lyric") or "").strip()
    if not raw:
        # 区分"这首歌确实没有歌词"与"音源侧整个都挂了"（用户与我们都得看得出来）：
        # 前者 `tried` 为空，后者会带上一串失败明细。
        tried = r.get("tried") or []
        item["tried"] = tried
        item["error"] = (f"音源侧无返回（{len(tried)} 个源都失败）" if tried
                         else "该平台无可用歌词")
        return item
    return _fill_lyric_fields(item, raw, r.get("lxlyric") or "")


def _fill_lyric_fields(item, raw, lxlyric=""):
    """把歌词正文**原地**填进候选项，并算好列表要显示的字段。

    抽出来是为了让"取词回来"（`enrich_lyric_candidate`）与"搜索时就带词"
    （`_lrclib_candidates`）走**同一套**判定 —— 否则两处的 `has_time/line_count`
    口径一漂移，列表上就会出现"看着有效、点替换却被拦"。

    2026-11-30（用户）：`lxlyric` 是**独立返回的逐字歌词**（酷狗 KRC 等）。
    以前这里把它丢了，所以歌词搜索列表永远看不出哪条是真逐字。现在：
      · 原样存进 `item["lxlyric"]`（应用替换时一起写进 .lrc，真逐字才不丢）；
      · `has_word` = 有独立逐字数据 或 主歌词里带行内 `<mm:ss.xxx>`（标准增强 LRC）。
    """
    raw = fix_kg_lyric((raw or "").strip())
    item["lyric"] = raw
    item["lxlyric"] = (lxlyric or "").strip()
    item["has_word"] = bool(
        item["lxlyric"]
        or (_lyr is not None and _lyr.has_word_lyric(raw)))
    item["has_time"] = bool(lyric_has_timestamps(raw))
    lines = []
    if _lyr is not None:
        try:
            lines = _lyr.parse_lrc(raw)
        except Exception:  # noqa: BLE001
            lines = []
    item["line_count"] = len(lines)
    item["first_line"] = lines[0][1] if lines else ""
    item["error"] = ""
    return item


def _lyric_line_label(item) -> str:
    """候选 → 列表里那行"时间信息"文字（供 UI 复用，保证格式一致）"""
    if item.get("error"):
        return item["error"]
    if not item.get("lyric"):
        return "歌词未取到"
    n = int(item.get("line_count") or 0)
    if not item.get("has_time") or n <= 0:
        return f"{n} 行 · 无时间轴（不能当字幕用）"
    # 2026-11-30（用户）：真逐字候选要能一眼认出来（加在行数后面）
    word = " · 逐字歌词" if item.get("has_word") else ""
    first = (item.get("first_line") or "")[:24]
    return f"{n} 行{word} · 首句「{first}」"


def lyric_candidate_usable(item) -> bool:
    """这条候选的歌词**能不能当字幕用**（有效）：取到了词、有时间轴、且解析出了行。

    与 UI 的 `_sync_buttons`（`lyric` + `has_time`）判据**保持同一套标准**：三处
    （此处 / UI / `fetch_lyric` 的过滤）若各写各的，就会出现"列表说有效、点替换却被拦"。
    """
    return bool(item.get("lyric") and item.get("has_time")
                and int(item.get("line_count") or 0) > 0)


# ---------------------------------------------------------------- 封面候选（§2026-09-23 用户）
def search_cover_candidates(keyword, platforms=None, per_limit=3,
                            port=DEFAULT_PORT) -> list:
    r"""按关键词跨平台搜出**可供挑选的封面候选**（只搜，不取图）。

    与 `search_lyric_candidates` 同构，差别只在"最终要的是图"：
      · **保留 `cover` 与 `album_id`** —— 它们能让随后的 `/pic` **免联网**直接命中
        （`tools/lx-source-bridge/search.js::coverUrl`：`cover` 是 http 就直接返回、
        腾讯有 `album_id` 就按 albummid 拼、网易查一次详情）。丢掉它们的话，每张图都
        要额外跑一轮音源 `pic`（预算 5s），一张一张等就太慢了；
      · 默认 `per_limit=3`：封面是**看图挑**的，每个平台给 3 张够用了；
      · **不做相似度过滤**（与歌词页一致）：用户开这个功能本就是因为"现在这张不对"，
        把候选都摆出来让人眼睛挑，比我们猜要可靠。

    返回 `[{platform, id, name, artist, album_id, cover, duration, score, key,
             pic_url, data, error}, …]`；取图请用 `enrich_cover_candidate()`。
    """
    out = []
    kw = (keyword or "").strip()
    if not kw:
        return out
    order = list(platforms or LYRIC_PLATFORM_ORDER)
    for pi, plat in enumerate(order):
        try:
            cands = search(plat, kw, limit=per_limit, port=port) or []
        except Exception as e:  # noqa: BLE001
            out.append({"platform": plat, "error": f"搜索失败：{str(e)[:60]}",
                        "name": "", "id": "", "key": f"{plat}:"})
            continue
        for s in cands:
            sid = s.get("id") or ""
            if not sid:
                continue
            out.append({
                "platform": plat,
                "id": sid,
                # 稳定标识：UI 要拿它把"后取到的图"贴回原来那个格子（同歌词页）。
                "key": f"{plat}:{sid}",
                "name": s.get("name") or "",
                "artist": s.get("artist") or "",
                "album": s.get("album") or "",
                "album_id": (s.get("extra") or {}).get("album_id"),
                "cover": s.get("cover") or "",
                "duration": s.get("duration") or 0,
                "score": round(_name_score(kw, s.get("name") or "", "", ""), 2),
                "_order": pi,
                "pic_url": "", "data": None, "error": "",
            })
    # 相似度高的在前；同分按平台优先级 —— 与歌词页同一套排序口径，用户看着一致
    out.sort(key=lambda x: (-float(x.get("score") or 0), int(x.get("_order") or 0)))
    for it in out:
        it.pop("_order", None)
    return out


def enrich_cover_candidate(item, timeout=20.0, port=DEFAULT_PORT) -> dict:
    r"""把**一条**候选的封面图取回来，**原地**填进 `pic_url / data / error`，返回同一个 dict。

    原地填的理由与 `enrich_lyric_candidate` 完全相同：UI 手里那份对象与格子是绑定的，
    换成新对象就等于把格子丢了。
    `data` 是图片**原始字节**（UI 侧 `QImage.fromData()` 即可），不落盘。
    """
    if not isinstance(item, dict) or not item.get("id"):
        return item
    try:
        pic = fetch_pic(platform=item.get("platform") or "", id=item.get("id") or "",
                        name=item.get("name") or "", album_id=item.get("album_id"),
                        cover=item.get("cover") or "", port=port)
    except Exception as e:  # noqa: BLE001
        item["error"] = f"取封面地址失败：{str(e)[:60]}"
        return item
    url = (pic or {}).get("url") or ""
    item["pic_url"] = url
    item["via"] = (pic or {}).get("viaSource") or ""
    if not url:
        tried = (pic or {}).get("tried") or []
        item["error"] = (f"音源侧无返回（{len(tried)} 个源都失败）" if tried
                         else "该平台无可用封面")
        return item
    try:
        data = fetch_pic_bytes(url, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        item["error"] = f"下载封面失败：{str(e)[:60]}"
        return item
    if not data:
        item["error"] = "封面下载为空"
        return item
    item["data"] = data
    item["error"] = ""
    return item


def cover_candidate_usable(item) -> bool:
    """这条候选能不能拿来替换封面：**图已经取到了**且不像垃圾图。

    与歌词页 `lyric_candidate_usable` 同一个思路 —— 判据只此一处，
    免得"格子里看着有图、点替换却被拦"。

    `len(data) < 64` 视作无效（与 `pic_embed.embed_cover_bytes` 的下限一致，
    免得写进去一张空/损坏的图）。
    """
    d = item.get("data") if isinstance(item, dict) else None
    return bool(d) and len(d) >= 64


def sort_lyric_candidates(items, target_duration=0, current_key=""):
    """§2026-09-21（用户）：**全部取词完成后**按 当前使用 → 有效 → 相似度 → 时长 → 逐字 排一次序。

    为什么必须放在取词之后：取词（`enrich_lyric_candidate`）才会把 `has_time /
    line_count / has_word` 填出来，在那之前"有效 / 逐字"这两键无从谈起 ——
    这正是用户说的"歌词测试完成后做一次排序"。

    **正确性优先于逐字歌词**（2026-11-30 用户明确）：人工挑歌窗口里，
    用户能眼睛认出哪条歌词最像这首歌、时长也对，这比"有没有逐字"重要得多。
    所以相似度 / 时长差排在逐字前面，逐字只做 **tiebreaker** ——
    相似度和时长都接近的候选里，有逐字的更值得选。

    六键（都在前的更好）：
      ⓿ **当前使用项**：`key == current_key` 的那条置顶（这首歌上次手动替换选中的）。
      ① **有效**：能当字幕用的在前（取不到词 / 无时间轴一律沉底）。
      ② **相似度**（正确性核心）：曲名相似度降序；同分按平台优先级。
         与 `_pick_lyric_candidate` 的"时长当闸门、相似度决胜"口径对齐 ——
         相似度是区分"是不是同一首歌"的最直观信号。
      ③ **时长**（正确性辅助）：与正在播放曲目时长越接近越前。同名歌常有原版/Live/翻唱
         多版，时长最接近的通常就是同一版。
      ④ **逐字歌词**（tiebreaker）：有效候选里，相似度+时长都接近时，有逐字的排前面。
         两种都算：`lxlyric` 独立数据（酷狗 KRC）+ 主歌词行内 `<mm:ss.xxx>`（腾讯等源）。

    原地 `list.sort()`（稳定）—— 各键全并列的保持原有相对顺序。
    """
    if not items:
        return items
    tgt = 0
    try:
        tgt = max(0, int(target_duration or 0))
    except Exception:  # noqa: BLE001
        tgt = 0
    cur = (current_key or "").strip()

    def _key(x):
        is_cur = 0 if (cur and (x.get("key") or "") == cur) else 1
        usable = 0 if lyric_candidate_usable(x) else 1
        if tgt > 0:
            d = float(x.get("duration") or 0)
            dist = abs(d - tgt) if d > 0 else float("inf")
        else:
            dist = 0.0
        # 逐字只做 tiebreaker（相似度/时长都接近时才起作用），别抢正确性的风头
        has_word_tie = 0 if (x.get("has_word") or False) else 1
        return (is_cur, usable, -float(x.get("score") or 0), dist,
                has_word_tie, int(x.get("_order") or 0))

    items.sort(key=_key)
    return items


def save_lyric(lrc_text, audio_path, encoding=None) -> str:
    """把歌词写到"与音频同名的 .lrc"，返回路径；内容为空则返回空串、不动文件。

    编码默认 **UTF-8 带 BOM**（洛雪 `iconv.encode(lrc,'utf8',{addBOM:true})` 的等价物）——
    Windows 上的播放器/字幕软件多靠 BOM 判定 UTF-8，不带 BOM 常被当成 ANSI 而出现乱码。
    `encoding="gbk"` 时写 GBK（洛雪也有该选项）。
    """
    if not (lrc_text or "").strip() or not audio_path:
        return ""
    dest = lyric_path_for(audio_path)
    if not dest:
        return ""
    enc = (encoding or "").strip().lower()
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if enc == "gbk":
            with open(dest, "w", encoding="gbk", errors="replace", newline="\n") as f:
                f.write(lrc_text)
        else:
            # utf-8-sig = UTF-8 + BOM
            with open(dest, "w", encoding="utf-8-sig", newline="\n") as f:
                f.write(lrc_text)
        return dest
    except Exception:  # noqa: BLE001
        return ""


def fetch_and_save_lyric(audio_path, platform="kw", id="", name=None, album_id=None,
                         source=None, encoding=None, with_translation=True,
                         with_romanization=False, port=DEFAULT_PORT, artist="",
                         cross_fallback=True, target_duration=0, full=False):
    """下载歌曲时的"顺带存歌词"：取歌词 → 组装 → 写成与音频同名的 .lrc。

    §项 Q（用户 §2026-09-21）：**当前平台取不到时，自动去别的平台按名字再找一遍**
    （`cross_fallback=True`）。用户的实测是"选酷狗音乐时歌词下载不到，切成腾讯音乐就成功"，
    原因是这一步以前只认"当前平台的 id"，别的平台有 LRC 也够不着。

    返回 {ok, path, viaSource, matched, reason, tried}；`ok=False` 时 `reason` 说明原因
    （无歌词/无时间轴/写文件失败），**不抛错**——歌词失败不应影响歌曲下载本身。

    `matched`（§2026-09-21 补）：兜底换了平台时会写上命中的平台/id/曲名，调用方据此能告诉
    用户"这份歌词其实取自腾讯音乐"；走本平台 id 成功时为空 dict。

    `full=True`（§歌词纠错）：透传给 `fetch_lyric` / 跨平台兜底，走服务端**全量模式**。
    """
    if not audio_path:
        return {"ok": False, "path": "", "reason": "音频路径为空", "tried": []}
    data = {}
    err = ""
    try:
        data = fetch_lyric(platform=platform, id=id, name=name, album_id=album_id,
                           source=source, port=port, full=full)
    except Exception as e:  # noqa: BLE001
        err = f"取歌词失败：{str(e)[:80]}"
    raw = (data.get("lyric") or "") if isinstance(data, dict) else ""

    # ---- §项 Q 跨平台兜底：本平台没拿到（或拿到的没时间轴）就换别的平台按名字找 ----
    if cross_fallback and name and (not raw or not lyric_has_timestamps(raw)):
        try:
            alt = fetch_lyric_any(name, artist=artist,
                                  target_duration=target_duration, port=port, full=full)
        except Exception:  # noqa: BLE001
            alt = {}
        if isinstance(alt, dict) and (alt.get("lyric") or "").strip():
            data = alt
            raw = alt.get("lyric") or ""
            if not err:
                err = ""      # 兜底成功，前面那次失败不再作为最终原因

    if not raw:
        return {"ok": False, "path": "",
                "reason": err or "未找到可用歌词（各源均无返回或无时间轴）",
                "viaSource": (data or {}).get("viaSource") or "",
                "matched": (data or {}).get("matched") or {},
                "tried": (data or {}).get("tried") or []}
    # 双保险：`fetch_lyric` 已经筛过一遍，这里再挡一次——万一调用方传入的是别的来源
    # （例如我们自己解析出的歌词），也不能把"没有时间轴"的歌词落盘成 .lrc（对字幕没用）。
    if not lyric_has_timestamps(raw):
        return {"ok": False, "path": "", "reason": "歌词无时间轴（对字幕无用）",
                "viaSource": data.get("viaSource") or "",
                "matched": data.get("matched") or {},
                "tried": data.get("tried") or []}
    # 洛雪 fixKgLyric：酷狗源 `[00:MM:SS.xx]` → `[MM:SS.xx]`
    raw = fix_kg_lyric(raw)
    text = build_lrc({"lyric": raw, "tlyric": data.get("tlyric") or "",
                      "rlyric": data.get("rlyric") or "",
                      # §8.141：逐字歌词一并落盘（`[wx:]` 行），酷狗的三段时间戳同样要修
                      "lxlyric": fix_kg_lyric(data.get("lxlyric") or "")},
                     with_translation=with_translation,
                     with_romanization=with_romanization,
                     with_lxlyric=True)
    path = save_lyric(text, audio_path, encoding=encoding)
    if not path:
        return {"ok": False, "path": "", "reason": "歌词写入失败",
                "viaSource": data.get("viaSource") or "",
                "matched": data.get("matched") or {},
                "tried": data.get("tried") or []}
    return {"ok": True, "path": path, "viaSource": data.get("viaSource") or "",
            "matched": data.get("matched") or {},
            "bytes": os.path.getsize(path), "tried": data.get("tried") or [],
            "hasTranslation": bool((data.get("tlyric") or "").strip() and with_translation)}


# AUD-053：socket 读超时压到 2s（只决定"多久醒一次、检查取消"），
# 真正的空闲失败仍是"连续 180s 完全没有新字节"，由读循环自己累计。
_DL_READ_POLL_S = 2.0
_DL_IDLE_TIMEOUT_S = 180.0
_PART_SUFFIX = ".part"
# §8.224 下载响应里**明确不是音频**的 Content-Type（网页/接口错误页；空/octet-stream 不拦）
_NON_AUDIO_CONTENT_TYPES = frozenset({
    "application/json", "application/xml", "application/xhtml+xml",
    "application/javascript", "application/problem+json", "application/problem+xml",
})


def _reject_non_audio_response(resp, part, key_path):
    """§8.224：Content-Type/Content-Encoding 不是音频 → 判废并清半成品。

    防盗链/CDN 常以 200 返回登录页或 JSON 错误，如果不看类型就会把网页存成 mp3，
    等到时长校验才失败（还白白写了几百 KB）。这里在写盘前就拦掉。
    """
    ctype = str(resp.headers.get("Content-Type") or "").strip()
    main = ctype.split(";")[0].strip().lower()
    if main.startswith("text/") or main in _NON_AUDIO_CONTENT_TYPES:
        _remove_quiet(part)
        _remove_quiet(key_path)
        raise BridgeError(f"服务器返回的不是音频（Content-Type: {ctype or '空'}）")
    cenc = str(resp.headers.get("Content-Encoding") or "").strip().lower()
    if cenc and cenc != "identity":
        _remove_quiet(part)
        _remove_quiet(key_path)
        raise BridgeError(
            f"服务器返回了压缩内容（Content-Encoding: {cenc}），不是音频直链")


# §AUD-056：在线导入音源下的是 `.js` 源码，不能套用"只收音频"的 MIME 校验。
# GitHub raw 的 JS 常见 `text/plain` / `text/javascript` / `application/javascript`，
# 这些都必须放行；真正要拦的是"返回了网页登录页/接口错误"的情况。
_NON_SOURCE_CONTENT_TYPES = frozenset({
    "text/html", "application/xhtml+xml",
    "application/json", "application/xml",
    "application/problem+json", "application/problem+xml",
})


def _reject_html_response(resp, part, key_path):
    """音源脚本下载的 MIME 校验：只拦网页/JSON/XML，放行文本与 JS 类型。"""
    ctype = str(resp.headers.get("Content-Type") or "").strip()
    main = ctype.split(";")[0].strip().lower()
    if main in _NON_SOURCE_CONTENT_TYPES:
        _remove_quiet(part)
        _remove_quiet(key_path)
        raise BridgeError(f"服务器返回的不是音源脚本（Content-Type: {ctype or '空'}）")
    cenc = str(resp.headers.get("Content-Encoding") or "").strip().lower()
    if cenc and cenc != "identity":
        _remove_quiet(part)
        _remove_quiet(key_path)
        raise BridgeError(
            f"服务器返回了压缩内容（Content-Encoding: {cenc}），不是音源脚本")


def _check_resume_offset(resp, offset, part, key_path):
    """§8.224：206 的 `Content-Range` 起点必须等于本地 `.part` 长度。

    若服务器回了一段**别的区间**（换源后复用同名半成品、CDN 分片错位），直接 append 会把
    两个偏移拼在一起，文件"看起来完整"但内容错乱；这里直接丢弃半成品重下。
    """
    cr = str(resp.headers.get("Content-Range") or "").strip()
    m = re.match(r"bytes\s+(\d+)-", cr, re.I)
    if not m or int(m.group(1)) != int(offset):
        _remove_quiet(part)
        _remove_quiet(key_path)
        raise BridgeError(
            f"续传响应偏移不符（Content-Range: {cr or '空'}，本地已下 {offset} 字节），"
            "已丢弃半成品重下")


def _remove_quiet(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _part_key(url):
    """直链的"稳定指纹"：host + path（忽略每次都会变的 token/query）。

    同一首歌重新解析常得到"路径相同、token 不同"的新直链，这种应该**接着续传**；
    换了音源/平台则是不同的 host/path，必须**丢弃半成品重下** —— 否则把两首歌的
    字节拼在一起，时长校验还未必拦得住（同码率的 mp3 拼起来时长只是变长）。
    """
    try:
        u = urllib.parse.urlparse(url or "")
        return f"{u.netloc}{u.path}"
    except Exception:  # noqa: BLE001
        return (url or "")[:120]


def _remote_content_length(url, timeout=10.0):
    """用 HEAD 补查远端总长度；服务器不支持 HEAD/无长度时返回 0。

    AUD-054：下载响应既没有 `Content-Length` 也不是 206 时，无法从响应本身判断
    是否被截断。下载完成后用 HEAD 再核对一次，能在服务器支持时拦住半截文件。
    """
    try:
        req = urllib.request.Request(
            url, method="HEAD",
            headers={"User-Agent": "Mozilla/5.0",
                     "Referer": "http://www.kuwo.cn/",
                     "Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            n = int(resp.headers.get("Content-Length") or 0)
            return n if n > 0 else 0
    except Exception:  # noqa: BLE001
        return 0


def _set_read_idle_timeout(resp, sec):
    """把已建立连接的读超时改成指定值，返回是否设置成功。

    urllib 只给 `urlopen` 一个总 timeout，它同时卡"建连/等响应"和"每次阻塞读"。
    AUD-053 起这里传的是 2s 的**轮询粒度**：读超时只用来周期性醒来检查取消事件，
    真正的"空闲失败"由读循环累计 `_DL_IDLE_TIMEOUT_S`（180s）判定。
    拿不到底层 socket 就保持原样（退了等于没改，不影响正确性）。
    """
    for attrs in (("fp", "raw", "_sock"), ("fp", "_sock"), ("raw", "_sock")):
        obj = resp
        try:
            for a in attrs:
                obj = getattr(obj, a)
            obj.settimeout(sec)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _download_to_file(url, dest_path, timeout=90.0, check_min_size=0, resume=True,
                      on_progress=None, cancel_event=None, expect="audio"):
    """流式下载到 `dest_path.part`，**全部写完才原子替换**成 dest_path。

    · 已有 `.part` 且直链指纹一致 → 带 `Range: bytes=<已下字节>-` 续传；服务器回 200
      （忽略 Range）时按"这份响应就是完整文件"从头写；回 416 则丢掉半成品重下一次；
    · 建连/等响应按 `timeout`（默认 90s）；连上后按"连续 180s 没数据"判空闲超时
      （AUD-053：socket 读超时是 2s，循环里借此及时响应 `cancel_event`）；
    · 失败**保留** `.part` 供下次同址重试续传；`resume=False`（音源脚本这类小文件）失败即清理；
    · §8.224 响应校验：`Content-Type` 是网页/JSON/XML 或 `Content-Encoding` 非 identity
      → 判废；206 的 `Content-Range` 起点必须等于本地 `.part` 长度，否则丢弃半成品；
      `expect="source"`（AUD-056：导入音源脚本）时改用"只拦网页/JSON"的宽松校验；
    · 防盗音拦截按"已下字节 + Content-Length"算**总大小**，续传时不会被误判成片段。

    2.0 M4 新增（都可选，不传时行为与从前完全一致）：
    · `on_progress(done_bytes, total_bytes)`：每块后回调；`total=0` 表示总长未知；
    · `cancel_event`（threading.Event）：置位后删掉 `.part/.key` 并抛 `DownloadCanceled`
      —— 取消不留半成品，与"失败保留半成品续传"的语义刻意区分。

    返回最终字节数；失败抛 BridgeError。
    """
    dest_path = str(dest_path)
    part = dest_path + _PART_SUFFIX
    key_path = part + ".key"
    url_key = _part_key(url)
    offset = 0
    if resume and os.path.isfile(part):
        try:
            offset = os.path.getsize(part)
        except OSError:
            offset = 0
        old_key = ""
        try:
            with open(key_path, "r", encoding="utf-8") as f:
                old_key = f.read().strip()
        except OSError:
            pass
        if offset <= 0 or not old_key or old_key != url_key:
            offset = 0
    if offset <= 0:
        _remove_quiet(part)
        _remove_quiet(key_path)
    if resume:
        try:
            with open(key_path, "w", encoding="utf-8") as f:
                f.write(url_key)
        except OSError:
            pass

    def _give_up(err):
        """失败收尾：本次没留下可用的半成品就一起清掉；留下的则把路径挂到异常上，
        供调用方（下载会话）在整轮结束后统一清理 —— 下载目录最终不留 `.part`。"""
        keep = False
        try:
            keep = bool(resume and os.path.isfile(part) and os.path.getsize(part) > 0)
        except OSError:
            keep = False
        if not keep:
            _remove_quiet(part)
            _remove_quiet(key_path)
        elif isinstance(err, BridgeError):
            try:
                err.part_path = part     # 调用方按此清理；同址重试时也是续传的落点
            except Exception:  # noqa: BLE001
                pass

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                                   "Referer": "http://www.kuwo.cn/",
                                                   "Accept-Encoding": "identity"})
        if offset:
            req.add_header("Range", f"bytes={offset}-")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            _set_read_idle_timeout(resp, _DL_READ_POLL_S)
            status = getattr(resp, "status", None) or resp.getcode()
            if offset and status not in (206,):
                # 服务器不支持 Range（或回 200 整包）：这份响应就是完整文件，从头写。
                offset = 0
            # §8.224：网页/JSON/压缩内容不写入，直接判废（避免白写几百 KB 再等时长校验失败）
            # §AUD-056：音源脚本（.js）不能按"只收音频"判，改用宽松的网页/JSON 校验
            if expect == "source":
                _reject_html_response(resp, part, key_path)
            else:
                _reject_non_audio_response(resp, part, key_path)
            # §8.224：206 续传必须核对起始偏移，防止把两个不同偏移的字节拼在一起
            if offset and status == 206:
                _check_resume_offset(resp, offset, part, key_path)
            size_hint = 0
            try:
                size_hint = int(resp.headers.get("Content-Length") or 0)
            except Exception:  # noqa: BLE001
                pass
            if size_hint <= 0 and status == 206:
                # AUD-054：206 的 `Content-Range: bytes a-b/TOTAL` 自带总长度，
                # 不必等下载结束才知道该收多少字节。
                m = re.search(r"/\s*(\d+)\s*$",
                              str(resp.headers.get("Content-Range") or ""))
                if m:
                    total_remote = int(m.group(1))
                    size_hint = max(0, total_remote - offset)
            expected = offset + size_hint if size_hint > 0 else 0
            if check_min_size > 0 and 0 < expected < check_min_size:
                _remove_quiet(part)
                _remove_quiet(key_path)
                raise BridgeError(
                    f"疑似防盗提示音/试听片段（仅 {expected / 1024:.0f}KB < {check_min_size / 1024:.0f}KB），已拒绝下载")
            total = offset
            # 2.0 M4：续传时先报一次已下字节，界面立刻有进度（不必等第一块）
            if callable(on_progress):
                try:
                    on_progress(total, expected or 0)
                except Exception:  # noqa: BLE001
                    pass
            with open(part, "ab" if offset else "wb") as f:
                last_data = time.monotonic()
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        # 用户取消：清掉半成品，且不走"失败保留续传"的老路
                        f.close()
                        _remove_quiet(part)
                        _remove_quiet(key_path)
                        raise DownloadCanceled("已取消")
                    try:
                        chunk = resp.read(65536)
                    except (socket.timeout, TimeoutError):
                        # AUD-053：读超时只说明"这 2 秒没等到数据"，不是失败 ——
                        # 借它让取消事件最多 2s 就能生效（原来 socket 读超时是 180s，
                        # 服务器卡住时点"取消"要等三分钟才有反应）。
                        if cancel_event is not None and cancel_event.is_set():
                            f.close()
                            _remove_quiet(part)
                            _remove_quiet(key_path)
                            raise DownloadCanceled("已取消")
                        if time.monotonic() - last_data >= _DL_IDLE_TIMEOUT_S:
                            raise BridgeError(
                                f"下载空闲超时（{int(_DL_IDLE_TIMEOUT_S)}s 无数据），"
                                "已保留半成品可续传")
                        continue
                    if not chunk:
                        break
                    last_data = time.monotonic()
                    f.write(chunk)
                    total += len(chunk)
                    if callable(on_progress):
                        try:
                            on_progress(total, expected or 0)
                        except Exception:  # noqa: BLE001
                            pass
            if expected and total < expected:
                raise BridgeError(
                    f"下载中断（{total}/{expected} 字节，已保留半成品可续传）")
            if not expected and expect != "source":
                # AUD-054：服务器没给长度（chunked）时，EOF 不等于"下完"。
                # 用 HEAD 补查一次；查到总长且不符就按"不完整"处理，避免把半截音频
                # 原子替换成正式文件。HEAD 不可用的服务器只能维持原行为。
                remote = _remote_content_length(url, timeout=min(15.0, max(3.0, timeout)))
                if remote and total < remote:
                    raise BridgeError(
                        f"下载不完整（{total}/{remote} 字节，服务器未提供 Content-Length），"
                        "已保留半成品可续传")
            if check_min_size > 0 and 0 < total < check_min_size:
                _remove_quiet(part)
                _remove_quiet(key_path)
                raise BridgeError(
                    f"下载内容过小（{total / 1024:.0f}KB），疑似防盗提示音/试听片段，已删除")
            os.replace(part, dest_path)
            _remove_quiet(key_path)
            return total
    except BridgeError as e:
        _give_up(e)
        raise
    except urllib.error.HTTPError as e:
        # 416 = 半成品已经比服务器上的文件还长（文件被换过）→ 丢掉它，下次从头下
        if getattr(e, "code", 0) == 416:
            _remove_quiet(part)
            _remove_quiet(key_path)
        err = BridgeError(f"下载失败: {e}")
        _give_up(err)
        raise err from None
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        err = BridgeError(f"下载失败: {e}")
        _give_up(err)
        raise err from None



def import_online_source(url, proxy="", port=DEFAULT_PORT):
    """在线导入音源：下载 js 脚本到 sources/ 目录并热重载。
    proxy 为公共代理前缀（如 https://gh-proxy.com/，空串=直连）。
    返回 {file, name, loaded}；失败抛 BridgeError。"""
    url = _normalize_github_url(url)
    if not (url.startswith("http://") or url.startswith("https://")):
        raise BridgeError("在线导入地址必须以 http:// 或 https:// 开头")
    if proxy:
        # AUD-059：代理前缀缺少末尾 `/` 时补上，避免拼出 https://gh-proxy.comhttps://…
        url = str(proxy).strip().rstrip("/") + "/" + url.lstrip("/")
    fname = _sanitize_js_filename(urllib.parse.urlparse(url).path or "source.js")
    dest = os.path.join(BRIDGE_DIR, "sources", fname)
    # AUD-057：先下到临时文件，校验通过才 `os.replace` 到目标名。
    # 原来直接写 `dest`（成功才替换，但失败分支又无条件删 `dest`）——
    # 用户"用同名文件更新一个已安装音源"而新文件下载失败时，旧音源会被删掉。
    tmp_dest = dest + ".dl"
    _remove_quiet(tmp_dest)
    try:
        # 音源脚本只有几十 KB，重下成本几乎为零 → 不做续传（失败即清理，不留 `.part`
        # 在音源目录里被热重载扫描到）。`_download_to_file` 内部已负责清半成品。
        # §AUD-056：下载的是 JS 源码，必须用 `expect="source"` 放宽音频 MIME 校验，
        # 否则 GitHub raw 的 `text/plain` / `application/javascript` 会被当成非音频拒绝。
        _download_to_file(url, tmp_dest, timeout=90.0, resume=False, expect="source")
    except BridgeError:
        _remove_quiet(tmp_dest)
        raise
    # §AUD-056：部分 raw 站点会把 HTML 登录/错误页以 200 + `text/plain` 返回，
    # 响应头阶段识别不出来 —— 落盘后按内容再把关一次（HTML 前缀 / 空文件 / 体积异常）。
    try:
        size = os.path.getsize(tmp_dest)
        with open(tmp_dest, "rb") as f:
            head = f.read(4096)
    except OSError as e:
        _remove_quiet(tmp_dest)
        raise BridgeError(f"音源脚本读取失败: {e}") from None
    low = head.lstrip().lower()
    if (not head.strip() or size > 8 * 1024 * 1024
            or low.startswith(b"<!doctype html") or low.startswith(b"<html")):
        _remove_quiet(tmp_dest)
        raise BridgeError("下载内容不是音源脚本（疑似 HTML 页面或体积异常），已丢弃")
    try:
        os.replace(tmp_dest, dest)
    except OSError as e:
        _remove_quiet(tmp_dest)
        raise BridgeError(f"保存音源脚本失败: {e}") from None
    # 触发桥接服务热重载（若服务未启动则先拉起）
    try:
        r = reload_sources(port=port)
        return {"file": fname, "name": os.path.splitext(fname)[0], "loaded": r.get("loaded", 0)}
    except BridgeError as e:
        raise BridgeError(f"音源已下载到 {dest}，但热重载失败：{e}") from None


def import_local_source(path, port=DEFAULT_PORT):
    """本地导入音源：复制 js 文件到 sources/ 目录并热重载。
    返回 {file, name, loaded}；失败抛 BridgeError。"""
    r = import_local_sources([path], port=port)
    if not r.get("files"):
        raise BridgeError("该文件已在音源目录中")
    return {"file": r["files"][0], "name": r["name"], "loaded": r["loaded"]}


def import_local_sources(paths, port=DEFAULT_PORT):
    """批量本地导入音源（支持多选）：复制多个 js 文件到 sources/ 目录并热重载一次。
    已在目录中的文件跳过。返回 {files, name, loaded}；失败抛 BridgeError。

    AUD-058：两阶段处理 —— 先把整批校验完（存在性/后缀/批内重名），再统一复制；
    中途失败会回滚本次已写出的文件（原本已存在的同名音源先备份、失败时还原），
    最后只热重载一次。避免"后面的非法文件让前面文件已复制却未生效"的半成品状态。
    """
    paths = [p for p in (paths or []) if p]
    if not paths:
        return {"files": [], "name": "", "loaded": 0}
    sources_dir = os.path.join(BRIDGE_DIR, "sources")
    plan = []
    seen = {}
    for p in paths:
        if not os.path.isfile(p):
            raise BridgeError(f"本地导入的文件不存在: {p}")
        if not p.lower().endswith(".js"):
            raise BridgeError(f"本地导入必须是 .js 脚本文件: {os.path.basename(p)}")
        fname = _sanitize_js_filename(p)
        dest = os.path.join(sources_dir, fname)
        if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(dest)):
            continue  # 该文件已在音源目录中，跳过
        key = os.path.normcase(fname)
        if key in seen:
            raise BridgeError(
                f"同一批导入中有两个同名音源：{fname}（{seen[key]} 与 {p}），请先改名")
        seen[key] = p
        plan.append((p, dest, fname))
    if not plan:
        return {"files": [], "name": "", "loaded": 0}

    import shutil
    copied = []          # [(dest, backup_path|None)]，失败时逐个还原
    try:
        for p, dest, _fname in plan:
            backup = None
            if os.path.exists(dest):
                backup = dest + ".impbak"
                _remove_quiet(backup)
                shutil.copy2(dest, backup)
            try:
                shutil.copy2(p, dest)
            except OSError:
                # AUD-058 复核：失败的这个目标也可能已被 copy2 截断 ——
                # 有备份就还原，不能直接删备份（否则旧音源丢失）。
                if backup is not None:
                    try:
                        os.replace(backup, dest)
                    except OSError:
                        _remove_quiet(backup)
                else:
                    _remove_quiet(dest)
                raise
            copied.append((dest, backup))
    except OSError as e:
        for dest, backup in reversed(copied):
            if backup is not None:
                try:
                    os.replace(backup, dest)   # 还原被覆盖的旧音源
                    continue
                except OSError:
                    pass
            _remove_quiet(dest)
        raise BridgeError(f"复制音源失败: {e}") from None

    imported = [fname for _p, _dest, fname in plan]
    # 复制全部成功后才清掉备份，再做唯一一次热重载
    for _dest, backup in copied:
        if backup is not None:
            _remove_quiet(backup)
    try:
        r = reload_sources(port=port)
        return {"files": imported, "name": "、".join(os.path.splitext(f)[0] for f in imported),
                "loaded": r.get("loaded", 0)}
    except BridgeError as e:
        raise BridgeError(f"音源已复制到 {BRIDGE_DIR}\\sources，但热重载失败：{e}") from None


def scan_sources(files=None, port=DEFAULT_PORT, on_progress=None,
                 batch=SCAN_BATCH_DEFAULT):
    """扫描已勾选音源：重新加载并回报每项可用性，返回 {ok, results:[{file,name,ok,note}]}。
    files 为空时服务端默认扫描全部已启用（勾选）音源。

    §2026-09-23（项②）两处改动：
      · **超时**：/scan 要给每个音源跑一遍完整加载，原默认 40s 根本不够（35 个音源、即使
        服务端并发也可能逼近或超过）——这正是「桥接服务请求失败：timed out」的成因。
        现用 `_SCAN_TIMEOUT_S`（默认 120s）。
      · **分批 + 进度**：一次把所有音源塞进一个请求，用户在整个过程中只能看到一个
        "扫描中"，且单请求耗时不可控。改为按 `batch` 分批提交，每批回来就回调
        `on_progress(done, total)` —— UI 因此能显示"扫描 12/35"，每批耗时也短得多。
        传 `batch=0`（或 None）即退回"一次全交"的老行为。

    `on_progress` 由**调用方**负责线程安全（它在后台线程里被调用）。
    """
    ensure_server(port)
    todo = [str(f) for f in (files or [])]
    if not todo:
        # 不指定文件 = 让服务端自己扫"全部已勾选"，此时无法分批（客户端不知道清单）
        return _http_post("/scan", {}, timeout=_SCAN_TIMEOUT_S, port=port)
    total = len(todo)
    step = (int(batch) if batch else total) or total
    step = max(1, min(step, total))
    results = []
    done = 0
    for i in range(0, total, step):
        chunk = todo[i:i + step]
        r = _http_post("/scan", {"files": chunk}, timeout=_SCAN_TIMEOUT_S, port=port)
        results.extend(r.get("results") or [])
        done += len(chunk)
        if on_progress is not None:
            try:
                on_progress(done, total)
            except Exception:  # noqa: BLE001
                pass   # 进度回调失败不能影响扫描本身
    return {"ok": True, "results": results}


# §2026-09-23（用户）「初次进入先扫一遍，留个初步排序」：
#  · `_WARMUP_KICK_TIMEOUT_S` 是"点火"那一下的超时 —— 服务端**立即返回**、后台跑，
#    所以这里只要几百毫秒就够（给 10s 是留足余量，正常都是毫秒级）。
#  · `_WARMUP_TIMEOUT_S` 只在 `wait=True`（探针/命令行）时用作"最多等多久"。
_WARMUP_KICK_TIMEOUT_S = float(os.environ.get("AV_LX_WARMUP_KICK_TIMEOUT", "10"))
_WARMUP_TIMEOUT_S = float(os.environ.get("AV_LX_WARMUP_TIMEOUT", "600"))
# 「优先级管理」里点一次「检测」= 一次探针歌搜索（首次）+ 一次单源取址，给足 30s
_PRIORITY_PROBE_TIMEOUT_S = float(os.environ.get("AV_LX_PRIORITY_PROBE_TIMEOUT", "30"))


def warmup_sources(platforms=None, port=DEFAULT_PORT, wait=False):
    """「音源速度初评」：每个音源 × 每个平台各探一次取址，结果写进桥接的排序表**并落盘**
    （`tools/lx-source-bridge/sources/_rank.json`），这样第一次点播就不是盲试。

    §2026-09-23（用户）："初次进入软件时，把各个源在各个平台扫描一次，留个初步的排序。"

    **默认只"点火"，不等结果**（`POST /warmup` 立刻返回，桥接在后台跑完再落盘）：
    这条长尾工作留在桥接进程里，应用侧毫秒级返回。为什么必须这样 —— 让客户端把请求挂着
    等 ~45 秒时，**打包版（Nuitka）会在响应回来的那一刻整个进程消失**（开发版不复现；
    无控制台、`sys.stderr=None`、跨线程碰控件都单独验过，都不是）。
    想知道跑完没有：看 `bridge_state()` / `/sources` 的 `rank`。

    `wait=True` 时才轮询等它跑完并返回摘要（给探针/命令行用，别在界面上用）。
    """
    ensure_server(port)
    payload = {"platforms": list(platforms)} if platforms else {}
    r = _http_post("/warmup", payload, timeout=_WARMUP_KICK_TIMEOUT_S, port=port)
    if not wait:
        return r
    deadline = time.time() + _WARMUP_TIMEOUT_S
    while time.time() < deadline:
        try:
            st = bridge_state(port=port)
        except Exception:  # noqa: BLE001
            break
        if not st.get("warmupRunning"):
            return st.get("rank") or r
        time.sleep(2.0)
    return bridge_state(port=port).get("rank") or r


def bridge_state(timeout=1.0, port=DEFAULT_PORT):
    """探活 + 取桥接的轻量状态：`{ok, loading, rank, warmupRunning, sources}`。

    §2026-09-23：`/health` **不等音源加载完**（而 `/sources` 要等），所以它适合放在
    会阻塞界面的路径上 —— "初次进入的点火前探路"就是用它，绝不卡住 UI。
    """
    return _http_get("/health", timeout=timeout, port=port)


# ------------------------------------------------ §2026-09-23（用户）音源优先级管理
#
# 用户报的 bug：某音源"连通性很好"，但对**任何**歌曲都返回**同一条直链** —— 三道校验全过，
# 于是被「秒连加分」扶到第一位，点哪首歌都播同一首。桥接侧新增两道防线（自动「同址标红」+
# 人工「优先级管理」），这里是对应的客户端接口。
#
# 语义（用户口径，别改）：
#   · 手动顺序是**加权不是硬覆盖** —— "以后失效或者延迟大了可以自动用其他的替换"；
#   · **标红**（同址源）降级垫底、**不自动禁用**，且不受手动加权抬升 —— "除了标红的"。

def priority_state(port=DEFAULT_PORT):
    """「优先级管理」的完整快照：每平台按**生效顺序**排好的行 + 记账状态。

    返回 `{ok, ts, platforms: {平台: {label, rows: [{name, manualRank, disabled, flagged,
    flagInfo, latencyMs, cooledMs, qualitys}]}}, probe: {平台: {id, name}}, env: {...}}`。
    `rows` 的顺序就是**实际生效顺序**（桥接用与取址同一个排序口径算的，不是第二套算法）。
    """
    ensure_server(port)
    return _http_get("/priority", {}, timeout=20.0, port=port)


def priority_set(platform, order=None, disable=None, clear_flags=False,
                 clear_order=False, action="url", port=DEFAULT_PORT):
    """保存人工优先级（局部更新，返回最新快照）。

    · `order`：该平台完整顺序（音源名列表）；桥接会把不支持的名字丢掉、把漏掉的补到后面；
    · `disable`：`{"name": 音源名, "value": True/False}` —— **按平台**禁用/恢复
      （§8.180：禁用是**源级**属性，与 `action` 无关，三个动作页签共用同一份禁用状态）；
    · `clear_flags`：清掉该平台的"标红"与同址计数，让它重新开始判断（同样源级）；
    · `clear_order`：**撤销**该平台的手动顺序 → 回到"自动管理"；
      ⚠ 不能用 `order=[]` 表达清空：桥接会把漏掉的名字补全，那样反而写进一份完整的手动顺序。
    · §8.180（用户）：`action` ∈ url/lyric/pic —— **手动顺序是按动作分开排的**
      （"音源优先级管理"里三个页签各一张表）。缺省 `url` = 老行为。
    """
    ensure_server(port)
    body = {"platform": platform, "action": action}
    if order is not None:
        body["order"] = list(order)
    if disable:
        body["disable"] = disable
    if clear_flags:
        body["clearFlags"] = True
    if clear_order:
        body["clearOrder"] = True
    return _http_post("/priority", body, timeout=20.0, port=port)


def priority_reset(port=DEFAULT_PORT):
    """恢复自动排序：清空手动顺序 / 按平台禁用 / 标红（返回最新快照）。"""
    ensure_server(port)
    return _http_post("/priority/reset", {}, timeout=20.0, port=port)


def priority_clear_bad(port=DEFAULT_PORT):
    """§8.140（用户）：清空**坏链表** —— 所有音源的"连续失败计数"归零。

    与「清理歌曲 URL 缓存」放在一起（设置 → 音源管理 → 缓存），一起用红色字：
    用户口径"坏链表无需可见，增加一个清理按钮即可"。
    """
    ensure_server(port)
    return _http_post("/priority", {"platform": "all", "clearBad": True},
                      timeout=20.0, port=port)


def priority_probe(platform, source, port=DEFAULT_PORT):
    """「检测」**单个**音源：用该平台固定的探针歌（与初评同一首）强制走它解析一次。

    返回 `{ok, costMs, url, quality, sizeNote, target: {id, name}, flagged, disabled}`，
    或 `{ok: False, error, rateLimited?, retryAfterS?}`。
    注意：**失败不记该源冷却**（用户手动试一下不该把源打死）—— 见服务端 `tryOneSource`。
    """
    ensure_server(port)
    return _http_get("/priority/probe", {"platform": platform, "source": source},
                     timeout=_PRIORITY_PROBE_TIMEOUT_S, port=port)


# ---------------------------------------------------------------- 在线歌曲下载

# 下载文件名格式：移植洛雪 `common/utils/tools.ts::formatMusicName`。洛雪的做法很巧——
# **格式串本身就是模板**（`format.replace('歌手', singer).replace('歌名', name)`），
# 默认 `歌名 - 歌手`，另可选 `歌手 - 歌名` / 仅 `歌名`。
# 我们保留同样三种格式，但**按分支显式拼接**而不是裸模板替换：模板替换在"歌手为空"时会留下
# 一个悬空的 ` - `（`歌名 - `），显式分支顺手把这个尾巴处理干净。
FILENAME_FORMATS = ("歌名 - 歌手", "歌手 - 歌名", "歌名")
FILENAME_FORMAT_DEFAULT = "歌名 - 歌手"


def format_music_name(name, artist="", fmt=None) -> str:
    """按格式拼"下载文件名主体"（不含扩展名、未做非法字符清洗）。

    §2026-09-20：原先两处各自拼 `f"{artist} - {title}"`（**歌手在前**），与结果列表展示
    （`歌名 - 歌手`）、以及洛雪默认（`歌名 - 歌手`）都不一致 → 统一走本函数，避免再各自漂移。

    歌手为空时退化成"只有歌名"（不留空分隔符）；歌名也为空时给个兜底名。
    """
    nm = (name or "").strip() or "未命名歌曲"
    ar = (artist or "").strip()
    f = fmt if fmt in FILENAME_FORMATS else FILENAME_FORMAT_DEFAULT
    if f == "歌名" or not ar:
        return nm
    return f"{nm} - {ar}" if f == "歌名 - 歌手" else f"{ar} - {nm}"


def _resolve_download_dest(download_dir, title="", artist="", filename=None,
                           ext_default=".mp3"):
    """算「下载到目录」的落点（同名自动加序号）。

    `download_audio` 与 §8.212 的「把播放缓存另存为下载文件」共用同一套命名规则，
    避免两处各自拼名字导致同一天里的下载出现两种文件名。
    """
    download_dir = download_dir or config.audio_download_dir()
    os.makedirs(download_dir, exist_ok=True)
    title = (title or "未命名歌曲").strip() or "未命名歌曲"
    artist = (artist or "").strip()
    if filename:
        nm = os.path.basename(filename)
        base = os.path.splitext(nm)[0].strip() or "song"
        ext = os.path.splitext(nm)[1].strip().lower()
        if ext not in _KNOWN_AUDIO_EXT:
            ext = ext_default if ext_default in _KNOWN_AUDIO_EXT else ".mp3"
    else:
        # §2026-09-20：统一走 `format_music_name`（默认 `歌名 - 歌手`，与列表展示/洛雪一致）
        base = format_music_name(title, artist)
        base = _sanitize_js_filename(base).replace(".js", "").strip() or "song"
        ext = ext_default if ext_default in _KNOWN_AUDIO_EXT else ".mp3"
    for ch in '<>:"/\\|?*':
        base = base.replace(ch, "_")
    base = base[:120] or "song"
    dest = os.path.join(download_dir, f"{base}{ext}")
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(download_dir, f"{base}({n}){ext}")
        n += 1
    return dest


def download_audio(url, title="", artist="", download_dir=None, filename=None,
                   port=DEFAULT_PORT, on_progress=None, cancel_event=None):
    """把解析到的在线音频下载到指定目录（含防盗音拦截），返回本地文件路径。
    文件名：filename 优先，否则 artist - title.mp3（同名自动去重加序号）。

    §项 J：**尊重 filename 里的扩展名**（原先恒拼 .mp3 → 选 FLAC 也会存成 .mp3）。调用方
    用 `audio_ext(quality, url_hint)` 决定后缀；无扩展名或不可识别的后缀一律回落 .mp3。

    2.0 M4：`on_progress(done, total)` / `cancel_event` 透传给 `_download_to_file`。"""
    dest = _resolve_download_dest(download_dir, title, artist, filename)
    try:
        _download_to_file(url, dest, check_min_size=300 * 1024,
                          on_progress=on_progress, cancel_event=cancel_event)
    except BridgeError:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise
    return dest


def save_cached_audio(src, title="", artist="", download_dir=None, filename=None):
    """把**已播放过的整首缓存文件**直接另存到下载目录（§8.212 用户）。

    用户现场："已经缓存成功开始播放了，下载依然失败"。此时重新取址 -> 下载这条网络路
    会因为直链过期 / 音源限流 / 防盗音拦截而失败，但本地那份缓存**已经校验过能播**。
    所以这里零网络地把它复制过去；命名与 `download_audio` 完全一致（含同名加序号），
    扩展名取缓存文件的真实后缀（避免"mp3 内容存成 .flac"）。
    """
    if not src or not os.path.isfile(src):
        raise BridgeError("下载失败：缓存文件不存在")
    ext = os.path.splitext(src)[1].lower()
    if ext not in _KNOWN_AUDIO_EXT:
        ext = ".mp3"
    if filename:
        # 用户给的扩展名若与缓存真实格式不符，按**真实格式**纠正（内容才是准的）。
        filename = os.path.splitext(os.path.basename(filename))[0] + ext
    dest = _resolve_download_dest(download_dir, title, artist, filename, ext_default=ext)
    shutil.copy2(src, dest)
    return dest


def download_audio_to(url, dest, min_bytes=300 * 1024, timeout=90.0,
                      on_progress=None):
    """把 URL 下载到**指定路径**（§项 I 本地音频缓存用），返回字节数。

    与 `download_audio` 的区别：不做"同名去重加序号"、不生成文件名——调用方已决定落点，
    便于"一次播放成功后整首落盘、下次零网络直接播本地文件"。保留防盗音拦截
    （小于 min_bytes 视为试听片段，抛 BridgeError 并删除半成品）。

    2.0 §8.310：`on_progress(done_bytes, total_bytes)` 透传给 `_download_to_file`
    （总长未知时 `total=0`）。进度条/状态行要显示"缓存中 x%"，靠的就是它。
    """
    if not url:
        raise BridgeError("下载失败：空地址")
    dest = os.path.abspath(dest)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    # AUD-057：记录进入下载前目标是否已存在 —— 失败时只能清理"本次新建"的文件，
    # 不能把旧的完整缓存删掉（重下/修复失败会因此破坏一份本来可用的缓存）。
    existed = os.path.isfile(dest)
    try:
        # 缓存目录没有"按会话清理代际"的机制（`lx_audio_cache` 只扫已知音频扩展名，
        # 不认 `.part`）→ 这里不做续传，失败即清掉半成品，避免缓存目录越攒越脏。
        return _download_to_file(url, dest, timeout=timeout,
                                 check_min_size=min_bytes, resume=False,
                                 on_progress=on_progress)
    except BridgeError:
        if not existed:
            try:
                if os.path.isfile(dest):
                    os.remove(dest)
            except OSError:
                pass
        raise


# ---------------------------------------------------------------- 歌词（§项 O）
# 注意：歌词相关的实现**全部集中在文件上方**的"歌词（§项 O）"区块（移植自洛雪
# `lrcTool.ts` / `store/download/action.ts`）：`lyric_has_timestamps` / `fix_kg_lyric` /
# `parse_lrc_time_labels` / `filter_extended_lyric_label` / `build_lrc` /
# `fetch_lyric` / `lyric_path_for` / `save_lyric` / `fetch_and_save_lyric`。
# 这里不再重复定义——早先那版"逐行插翻译"的 `merge_lrc` / `write_lyric_file` 已被
# 洛雪方案取代并删除（详见 AV开发维护文档.md §项 O）。


# 延迟导入避免顶层循环（urllib.parse/error 在函数内引用）
import urllib.parse  # noqa: E402
import urllib.error  # noqa: E402
import http.client  # noqa: E402