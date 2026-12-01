# -*- coding: utf-8 -*-
"""时长探测（**不用 ffprobe**）。

原 AVPlayer 用 `ffprobe` 回填列表时长——那要带 201MB 的 ffprobe.exe，而且对音频来说
完全没必要：`QMediaPlayer` 自己就能给出时长（实测 4 个本地音频文件全部准确：
140.7s / 181.0s / 183.9s / 312.2s）。这里用一个复用的 QMediaPlayer **串行**探测队列：
一次只探一个文件，拿到 duration 或超时就换下一个，全程不阻塞界面。

用法：
    prober = DurationProber()
    prober.duration_ready.connect(lambda path, sec: ...)
    prober.probe([...paths...])
"""
import os

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput

_PER_FILE_MS = 4000        # 单文件超时（网络盘/损坏文件不会卡死队列）


class DurationProber(QObject):
    """串行时长探测队列。"""

    duration_ready = Signal(str, float)      # (path, seconds)
    finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._player = QMediaPlayer(self)
        # 静音输出：只为读元信息，不发声（不设 output 在部分平台不给 duration）
        out = QAudioOutput(self)
        out.setVolume(0.0)
        self._player.setAudioOutput(out)
        self._player.durationChanged.connect(self._on_duration)
        self._player.mediaStatusChanged.connect(self._on_status)
        self._queue = []
        self._cur = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._next)
        self._running = False

    # ---------------------------------------------------------------- 对外
    def probe(self, paths):
        """把待探测路径加入队列（重复调用会追加）"""
        for p in (paths or []):
            if p and p not in self._queue and p != self._cur:
                self._queue.append(p)
        if not self._running:
            self._next()

    def release(self, path) -> bool:
        """把 `path` 从探针手里**放开**（队列里排着的剔掉 / 正在探的立刻卸载源）。

        为什么需要（§2026-09-21 用户报"正在播放的那首右键删不掉"）：本项目自己有
        **两个** QMediaPlayer 会持有音频文件句柄 —— 播放引擎，以及这里的时长探针
        （每首最长 `_PER_FILE_MS`）。删除文件时只要还有一处占着，Windows 就报
        `WinError 32`（"另一个程序正在使用此文件"）。所以删除前两处都要放开。

        返回 True = 确实处理过它（正在探，或原本排在队列里）。
        """
        if not path:
            return False
        try:
            np = os.path.normcase(os.path.abspath(path))
        except Exception:  # noqa: BLE001
            return False
        hit = False
        # ① 还在队列里排着的：直接剔掉（反正要删了，没必要再探它）
        kept = []
        for q in self._queue:
            try:
                if os.path.normcase(os.path.abspath(q)) == np:
                    hit = True
                    continue
            except Exception:  # noqa: BLE001
                pass
            kept.append(q)
        self._queue = kept
        # ② 正在探的：**立刻把源置空**（真正卸载，句柄才还给系统）并跳下一个
        try:
            cur = os.path.normcase(os.path.abspath(self._cur)) if self._cur else ""
        except Exception:  # noqa: BLE001
            cur = ""
        if cur and cur == np:
            hit = True
            self._timer.stop()
            self._cur = ""
            try:
                self._player.setSource(QUrl())
            except Exception:  # noqa: BLE001
                pass
            QTimer.singleShot(0, self._next)
        # ③ 队列空了但**源还挂着**（探完不卸载的老行为）→ 也要放开
        if not hit:
            try:
                s = self._player.source()
                if (s.isValid() and s.isLocalFile()
                        and os.path.normcase(os.path.abspath(s.toLocalFile())) == np):
                    hit = True
                    self._player.setSource(QUrl())
            except Exception:  # noqa: BLE001
                pass
        return hit

    # ---------------------------------------------------------------- 内部
    def _next(self):
        if not self._queue:
            self._running = False
            self._cur = ""
            # 探完就**把 source 也放开**：否则最后一个文件的句柄会一直被这个 player
            # 占着，用户想删它就报 WinError 32（§2026-09-21 用户报"正在播放的那首删不掉"，
            # 实测非播放的那首也可能是它占着）。
            try:
                self._player.setSource(QUrl())
            except Exception:  # noqa: BLE001
                pass
            self.finished.emit()
            return
        self._running = True
        self._cur = self._queue.pop(0)
        try:
            self._player.setSource(QUrl.fromLocalFile(self._cur))
        except Exception:  # noqa: BLE001
            self._timer.start(10)
            return
        self._timer.start(_PER_FILE_MS)

    def _on_duration(self, dur_ms):
        if self._cur and dur_ms and dur_ms > 0:
            self.duration_ready.emit(self._cur, float(dur_ms) / 1000.0)
            self._timer.stop()
            QTimer.singleShot(0, self._next)

    def _on_status(self, status):
        # 出错/无效也直接跳下一个，避免白等超时
        try:
            if status in (QMediaPlayer.InvalidMedia, QMediaPlayer.NoMedia) and self._cur:
                self._timer.stop()
                QTimer.singleShot(0, self._next)
        except Exception:  # noqa: BLE001
            pass
