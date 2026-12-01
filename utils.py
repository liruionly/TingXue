# -*- coding: utf-8 -*-
"""通用工具（MusicPlayer 精简版）。

只保留音频链路实际用到的：日志、格式化、窗口控制图标、打开文件夹。
（原 AVPlayer 的图片/压缩包/通配符排除等业务工具已随视频功能一并去掉。）

§2026-09-21 代码审查清理：删掉三个**全项目零引用**的死函数（`format_size`、
`safe_filename` 及其正则 `_SAFE_NAME_RE`）与只写不读的 `_log_buffer`（注释说
"供日志窗口回看"，但本项目根本没有日志窗口）；图标取值加了缓存（见下）。
"""
import functools
import logging
import os
import threading

import config

# ====================== 日志 ======================
logger = logging.getLogger("MusicPlayer")
logger.setLevel(logging.INFO)
logger.propagate = False
try:
    _fh = logging.FileHandler(config.LOG_FILE_PATH, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s",
                                       datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(_fh)
except Exception:  # noqa: BLE001
    pass
# §2026-09-21 代码审查修复：打包成**无控制台**程序后 `sys.stderr` 是 None，
# 无条件挂 StreamHandler 会让每条日志都走一次注定失败的流写入（异常被 logging
# 内部吞掉，不崩但纯浪费）。没有 stderr 就不挂。
import sys as _sys
if getattr(_sys, "stderr", None) is not None:
    _ch = logging.StreamHandler()
    _ch.setFormatter(logging.Formatter("[%(asctime)s] %(message)s",
                                       datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(_ch)


_LOG_LOCK = threading.RLock()


def write_log(message: str):
    """写日志（文件 + 控制台）。

    §2026-09-21 代码审查清理：原来还往 `_log_buffer` 里塞一份（上限 5 万条），
    但没有**任何**读取方 —— 纯属常驻内存泄漏，已删。

    AUD-005：与 `cleanup_expired_logs()` 共用一把锁，避免"裁剪整份重写"时别的线程
    正好写进来（旧实现会交错/丢行）。
    """
    try:
        with _LOG_LOCK:
            logger.info(message)
    except Exception:  # noqa: BLE001
        pass


_LOGGED_KEYS = set()
_LOGGED_LOCK = threading.Lock()


def log_once(key, message):
    """同一个 `key` 在**本进程内只写一次**日志（给"每帧/每缓冲都会跑"的热路径用）。

    §2026-09-22（修"静默吞异常"）：这类路径（音频线程、每秒几十次）一旦出错就是
    **每秒几十条**，直接写日志会把文件刷爆、把有用的信息挤掉 —— 所以这些地方
    "出错记一次就够了"：首条给出原因（含异常原文），后续同类不再重复。

    现在用它的地方：`core/lx_bridge.py` 的 URL 缓存写入失败。
    （原来还有 `core/projectm.py::feed` 与 `core/list_meter.py` 的 `pcm_sink` ——
    可视化功能已于 §2026-09-23 整块移除，那两处随之删除。）

    `key` 用"位置标识"即可（如 `"lx_bridge.url_cache_put"`），不必唯一定位到具体对象。
    """
    with _LOGGED_LOCK:
        if key in _LOGGED_KEYS:
            return
        _LOGGED_KEYS.add(key)
    write_log(message)


def cleanup_expired_logs():
    """仅保留最近 LOG_KEEP_SESSIONS 次运行（会话以 [程序启动] 标记划分）"""
    log_path = config.LOG_FILE_PATH
    if not os.path.isfile(log_path):
        return
    try:
        # AUD-005：整份重写期间拿住日志锁，后台线程的 write_log 会排队，不会交错。
        with _LOG_LOCK:
            # §2026-09-21 代码审查修复：裁剪前先把 FileHandler 的缓冲刷下去。
            # 它是带缓冲的，而本函数在启动日志刚写完之后就被调用 —— 不 flush 的话
            # 读到的内容里**还没有本次会话**，于是 `marks[-keep:]` 裁掉的是"上一次之前"
            # 的会话，磁盘上稳定多留一个会话（承诺 3 个、实际 4 个）。
            for h in logger.handlers:
                try:
                    h.flush()
                except Exception:  # noqa: BLE001
                    pass
            with open(log_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            marks = [i for i, ln in enumerate(lines) if "[程序启动]" in ln]
            keep = max(int(getattr(config, "LOG_KEEP_SESSIONS", 3)), 1)
            if len(marks) <= keep:
                return
            with open(log_path, "w", encoding="utf-8") as f:
                f.writelines(lines[marks[-keep]:])
    except Exception:  # noqa: BLE001
        pass


# ====================== 格式化 ======================
def format_ms(ms) -> str:
    """毫秒 → MM:SS（负数/None 归零）"""
    try:
        sec = max(0, int((ms or 0) / 1000))
    except Exception:  # noqa: BLE001
        sec = 0
    return f"{sec // 60:02d}:{sec % 60:02d}"


# ====================== 图片 ======================
def blur_pixmap(pm, radius):
    """对位图做一次高斯模糊（`QGraphicsBlurEffect` 离屏渲染）。

    §8.301（用户："放大后加个模糊效果"）：先"缩小再放大"能去掉细节，但放大后
    每块之间有台阶感；再补一次真模糊，过渡就顺了。

    做法与 `QGraphicsBlurEffect` 同一套（Qt 自带的模糊算法，观感与
    `QGraphicsDropShadowEffect` 一致）。四周先按 radius 留一圈余量并把图**拉满**
    填充，避免模糊后边缘变透明；渲染完再裁回原尺寸。
    """
    try:
        radius = float(radius)
        if pm is None or pm.isNull() or radius <= 0:
            return pm
    except Exception:  # noqa: BLE001
        return pm
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QImage, QPainter, QPixmap
    from PySide6.QtWidgets import QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene

    w, h = pm.width(), pm.height()
    pad = int(radius) + 2
    pw, ph = w + pad * 2, h + pad * 2
    src = QPixmap(pw, ph)
    src.fill(Qt.transparent)
    p = QPainter(src)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    # 拉满到带余量的画布：边缘那圈就是被拉长的原图，模糊后不会露出透明
    p.drawPixmap(0, 0, pw, ph, pm)
    p.end()

    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(src)
    eff = QGraphicsBlurEffect()
    eff.setBlurRadius(radius)
    eff.setBlurHints(QGraphicsBlurEffect.QualityHint)
    item.setGraphicsEffect(eff)
    scene.addItem(item)
    scene.setSceneRect(0, 0, pw, ph)
    out = QImage(pw, ph, QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    p2 = QPainter(out)
    p2.setRenderHint(QPainter.Antialiasing, True)
    scene.render(p2, QRectF(out.rect()), QRectF(scene.sceneRect()))
    p2.end()
    return QPixmap.fromImage(out).copy(pad, pad, w, h)


# ====================== 窗口控制图标 ======================
# §2026-09-21 代码审查优化：这些取值全部加了缓存。实测**切一次主题**会触发
# 20+ 次"拼路径 + 探测文件 + new QIcon"，是主题切换肉眼可见卡顿与闪烁的主要来源之一。
# `functools.lru_cache` 直接缓存 QIcon 对象是安全的：QIcon 是隐式共享的值语义，
# 且全项目只把它交给 `setIcon()`（没有任何调用方去改返回的图标）。
@functools.lru_cache(maxsize=256)
def _icon_path(subdir: str, name: str, dark: bool) -> str:
    """图标路径（正斜杠，供 QSS 直接使用）；同一组合只算一次。

    §2026-11-12：打包版图标已合并成 `assets/icons.rcc` 单文件，
    `config.icon_path()` 会自动返回 `:/icons/...`；开发环境仍是散图。
    """
    suffix = "_white" if dark else "_black"
    return config.icon_path(f"{name}{suffix}.png", subdir or "")


@functools.lru_cache(maxsize=64)
def window_control_icon(name, dark):
    """窗口控制按钮图标（随浅/深主题取黑白版）。name: minimize/maximize/restore/x"""
    from PySide6.QtGui import QIcon
    return QIcon(_icon_path("", f"window_{name}", bool(dark)))


def music_icon_path(name, dark=True):
    """播放控件图标路径（music_icon 目录）"""
    return _icon_path("music_icon", name, bool(dark))


def main_icon_path(name, dark=True):
    """主图标路径（assets/Icons 目录）"""
    return _icon_path("", name, bool(dark))


def app_icon_path():
    """主程序图标（左上角主菜单按钮用）。

    §8.209（用户）：优先取 `assets/Icons` 下的那一份 —— 打包脚本本来就会把整个
    `assets` 目录带进产物（`--include-data-files` 的后缀过滤不剔 `.ico`），
    所以图标**一定在包里**。先前的写法只认 `app_path` 根目录：开发环境有
    `MusicPlayer.ico`（碰巧在根目录）能显示，但打包时 `TingXue.ico` 只被当成
    exe 的图标资源编译进去、**没有作为数据文件发布**，于是按钮拿不到图标、
    回退成普通音乐图标 —— 这就是"代码运行正常、打包后不对"的原因。

    根目录仍留作兜底（旧的 `TingXue.ico` / `MusicPlayer.ico` 若能找到就用）。
    都找不到返回空串，由调用方回退到普通音乐图标。
    """
    try:
        # §2026-11-12：打包版散图已并入 icons.rcc，只保留 assets 根下这一份 .ico；
        # 开发环境仍在 assets/Icons 下找。
        for name in ("MusicPlayer.ico", "TingXue.ico"):
            p = os.path.join(config.ASSETS_DIR, name)
            if os.path.exists(p):
                return p.replace("\\", "/")
        for name in ("MusicPlayer.ico", "TingXue.ico"):
            p = os.path.join(config.ASSETS_DIR, "Icons", name)
            if os.path.exists(p):
                return p.replace("\\", "/")
        for name in ("TingXue.ico", "MusicPlayer.ico"):
            p = os.path.join(config.app_path, name)
            if os.path.exists(p):
                return p.replace("\\", "/")
    except Exception:  # noqa: BLE001
        pass
    return ""


def open_folder(path):
    """打开文件夹；**传入文件时打开它所在的文件夹并选中该文件**。"""
    import platform
    import subprocess
    if not path:
        return
    p = os.path.normpath(str(path))
    is_file = os.path.isfile(p)
    if not is_file and not os.path.isdir(p):
        return
    system = platform.system()
    if system == "Windows":
        if is_file:
            # explorer 的 /select 必须写成 `explorer /select,"完整路径"`。
            # 用列表参数时 subprocess 会给整个 "/select,路径" 加引号（路径含空格/中文时
            # 尤其明显），explorer 解析失败就会退回到"文档"目录 —— 所以这里传整条命令串。
            subprocess.Popen(f'explorer /select,"{p}"')
        else:
            subprocess.Popen(["explorer", p])
    elif system == "Darwin":
        subprocess.Popen(["open", "-R", p] if is_file else ["open", p])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(p) if is_file else p])
