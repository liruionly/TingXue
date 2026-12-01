# -*- coding: utf-8 -*-
"""
内置 Node.js 运行时管理（外部音源桥接依赖）

策略（无需用户手动安装）：
1. 优先使用随程序分发的内置便携版 node.exe（bin/node/node.exe，免安装免权限）；
2. 缺失时后台线程自动从官方 / 国内镜像下载补齐；
3. 系统 PATH 中的 node 作为最后兜底来源。

下载采用「临时文件 + 大小校验 + 原子改名」，避免半截/错误页面文件被误用。
"""
import os
import shutil
import threading
import urllib.request

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_THIS_DIR)
EMBEDDED_NODE_DIR = os.path.join(PROJECT_ROOT, "bin", "node")
EMBEDDED_NODE_EXE = os.path.join(EMBEDDED_NODE_DIR, "node.exe")

# 与开发环境一致的 LTS 版本；下载源依次尝试（国内镜像优先，官方兜底）
NODE_VERSION = "v22.16.0"
_NODE_URLS = [
    f"https://npmmirror.com/mirrors/node/{NODE_VERSION}/win-x64/node.exe",
    f"https://nodejs.org/dist/{NODE_VERSION}/win-x64/node.exe",
]
# AUD-045：完整 node.exe（v22 win-x64）约 81MB。原来只按 8MB 兜底，代理断流留下的
# 8~80MB 半截文件会被当成有效运行时，之后每次桥接启动都失败且不会重下。
# 这里把下限提到 40MB（对真实体积留足余量），并在下载时核对 Content-Length。
_MIN_EXE_SIZE = 40 * 1024 * 1024
_CHUNK = 64 * 1024

_lock = threading.Lock()
_downloading = False
_download_error = None


# ---------------------------------------------------------------- 查找


def embedded_node_path():
    """内置便携 node.exe 路径；文件有效（非半截/错误页）才返回"""
    if os.path.isfile(EMBEDDED_NODE_EXE) and os.path.getsize(EMBEDDED_NODE_EXE) >= _MIN_EXE_SIZE:
        return EMBEDDED_NODE_EXE
    return None


def system_node_path():
    return shutil.which("node")


def find_node():
    """内置 node 优先，其次系统 PATH。返回可执行路径或 None。"""
    p = embedded_node_path()
    if p:
        return p
    return system_node_path()


def node_status():
    """返回 (source, downloading, error)：
    source ∈ 'embedded' / 'system' / 'none'；downloading=后台下载进行中。"""
    if embedded_node_path():
        return ("embedded", False, None)
    if system_node_path():
        return ("system", False, None)
    with _lock:
        return ("none", _downloading, _download_error)


# ---------------------------------------------------------------- 下载


def startup_ensure():
    """程序启动时调用：内置/系统都没有 node 时，后台自动下载内置 node。
    幂等：下载已在途中则直接返回。返回 True 表示无需下载或已触发下载。"""
    global _downloading, _download_error
    if find_node():
        return True
    with _lock:
        if _downloading:
            return True
        _downloading = True
        _download_error = None
    threading.Thread(target=_download_worker, daemon=True, name="node-runtime-download").start()
    return True


def _download_worker():
    global _downloading, _download_error
    try:
        os.makedirs(EMBEDDED_NODE_DIR, exist_ok=True)
        tmp = EMBEDDED_NODE_EXE + ".tmp"
        last_err = None
        for url in _NODE_URLS:
            try:
                _download(url, tmp)
                if os.path.isfile(tmp) and os.path.getsize(tmp) >= _MIN_EXE_SIZE:
                    os.replace(tmp, EMBEDDED_NODE_EXE)
                    return
            except Exception as e:  # noqa: BLE001
                last_err = e
        _download_error = str(last_err) if last_err is not None else "下载失败"
    except Exception as e:  # noqa: BLE001
        _download_error = str(e)
    finally:
        with _lock:
            _downloading = False


def _download(url, dest):
    """流式下载并核对长度（AUD-045）：声明了 Content-Length 时，实际字节数必须一致。

    服务器提前断流但没抛异常时，urllib 会正常返回 EOF；只靠"文件 >= 下限"仍可能
    放过 40~80MB 的残缺 exe。这里在返回前把总字节数与响应头对齐，不一致就判失败，
    交给 `_download_worker` 换下一个镜像重试。
    """
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    written = 0
    with urllib.request.urlopen(req, timeout=30) as resp, open(dest, "wb") as f:
        try:
            expected = int(resp.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            expected = 0
        while True:
            chunk = resp.read(_CHUNK)
            if not chunk:
                break
            f.write(chunk)
            written += len(chunk)
    if 0 < expected != written:
        raise IOError(f"下载不完整：期望 {expected} 字节，实际 {written} 字节")
    return written
