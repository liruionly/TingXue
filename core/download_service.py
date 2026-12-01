r"""全局下载服务（2.0 M4）：一个单例、一个线程/任务。

用户（2026-11-08）：
> 下载任务由全局单例服务执行，切页/关页不中断

职责边界
--------
- **执行**：给每个任务起一个 daemon 线程，调用外部注入的 `runner`。
- **状态**：进度/结束态写 `core/downloads.py`，并通过 Qt 信号通知界面。
- **不依赖 UI**：runner 由 `main.py` 注入（`ui_online_music.run_download_task`），
  所以 core 里没有任何 `ui_*` 导入，也不会出现双实例时"下载逻辑跟着界面走"。

信号都在主线程接收（Qt 跨线程自动排队），界面可以放心改控件。
"""
import os
import threading
import time

from PySide6.QtCore import QObject, Signal

try:
    from core import downloads as _downloads
except ImportError:  # pragma: no cover
    import downloads as _downloads

try:
    import lx_bridge as _lxbridge
except ImportError:  # pragma: no cover
    from core import lx_bridge as _lxbridge

# AUD-024：同时执行的任务上限。超出后进等待队列，完成一个再启动一个。
# 下载是网络 + 磁盘密集型，开太多线程只会互相抢带宽/把机械盘打满。
_MAX_ACTIVE = 3


class DownloadService(QObject):
    """全局下载服务（单例，见 `get_service()`）。"""

    task_added = Signal(str)
    task_updated = Signal(str)
    task_finished = Signal(str)
    active_count_changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._runner = None
        self._lock = threading.RLock()
        self._cancel = {}          # tid → threading.Event
        self._threads = {}         # tid → threading.Thread（正在跑的）
        self._pending = []         # [(tid, kw, ev, runner)] 等待空闲槽位（AUD-024）
        # 上次退出遗留的 running 不可能再继续 → 先归档，避免界面永远"下载中"
        try:
            _downloads.mark_interrupted()
            _downloads.prune()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 注入
    def set_runner(self, fn):
        """`fn(kw, on_progress, cancel_event) -> dict | Exception`。"""
        self._runner = fn

    # ---------------------------------------------------------------- 对外
    def enqueue(self, spec) -> str:
        """新建任务并立即排队；返回任务 id（创建失败返回空串）。"""
        spec = dict(spec or {})
        kw = dict(spec.get("kw") or {})
        runner = self._runner
        if runner is None:
            return ""
        tid = _downloads.create(spec)
        if not tid:
            return ""                      # AUD-023：记录落盘失败 → 不假装已发起
        ev = threading.Event()
        with self._lock:
            self._cancel[tid] = ev
            self._pending.append((tid, kw, ev, runner))
        self.task_added.emit(tid)
        self._start_pending()
        self.active_count_changed.emit(self.active_count())
        return tid

    def _start_pending(self):
        """把等待队列里的任务补到并发上限（AUD-024）；启动失败按 failed 收尾。"""
        while True:
            with self._lock:
                if len(self._threads) >= _MAX_ACTIVE or not self._pending:
                    return
                tid, kw, ev, runner = self._pending.pop(0)
                if ev.is_set():
                    # 排队期间已被取消：不启动线程，直接按 canceled 收尾
                    self._cancel.pop(tid, None)
                    th = None
                else:
                    th = threading.Thread(target=self._run, args=(tid, kw, ev, runner),
                                          daemon=True, name=f"dl-{tid}")
                    self._threads[tid] = th
            if th is None:
                self._finish_unstarted(tid, "canceled", "canceled")
                continue
            try:
                th.start()
            except Exception as e:  # noqa: BLE001
                self._finish_unstarted(tid, "failed", f"线程启动失败：{str(e)[:120]}")

    def _finish_unstarted(self, tid, status, error):
        """线程没起来（或排队时取消）的任务收尾：清表 + 落状态 + 通知界面。"""
        with self._lock:
            self._threads.pop(tid, None)
            self._cancel.pop(tid, None)
        try:
            _downloads.update(tid, status=status, error=error)
        except Exception:  # noqa: BLE001
            pass
        self.task_updated.emit(tid)
        self.task_finished.emit(tid)
        self.active_count_changed.emit(self.active_count())

    def cancel(self, tid) -> bool:
        """请求取消；真正状态由 runner 退出时落定。排队中的任务立即按 canceled 收尾。"""
        tid = str(tid)
        with self._lock:
            ev = self._cancel.get(tid)
            if ev is None:
                return False
            ev.set()
            pending_hit = False
            for i, item in enumerate(self._pending):
                if item[0] == tid:
                    self._pending.pop(i)
                    self._cancel.pop(tid, None)
                    pending_hit = True
                    break
        if pending_hit:
            self._finish_unstarted(tid, "canceled", "canceled")
        return True

    def retry(self, tid) -> str:
        """按旧任务的参数重新下一次；返回新任务 id。"""
        rec = _downloads.get(tid)
        if not rec or rec.get("status") == "running":
            return ""
        spec = {
            "name": rec.get("name") or "",
            "artist": rec.get("artist") or "",
            "platform": rec.get("platform") or "",
            "song_id": rec.get("song_id") or "",
            "quality": rec.get("quality") or "",
            "dir": rec.get("dir") or "",
            "tag": rec.get("tag") or "",
            "kw": dict(rec.get("spec") or {}),
        }
        return self.enqueue(spec)

    def active_count(self) -> int:
        try:
            return len(_downloads.active())
        except Exception:  # noqa: BLE001
            return 0

    def get_task(self, tid):
        """任务记录（界面查完成结果用；不在 UI 里另导入数据层，避免双实例）。"""
        try:
            return _downloads.get(tid)
        except Exception:  # noqa: BLE001
            return None

    def tasks(self) -> list:
        """全部任务记录（新的在前）。"""
        try:
            return _downloads.tasks()
        except Exception:  # noqa: BLE001
            return []

    def remove_task(self, tid) -> bool:
        try:
            return _downloads.remove(tid)
        except Exception:  # noqa: BLE001
            return False

    def clear_finished(self) -> int:
        try:
            return _downloads.clear_finished()
        except Exception:  # noqa: BLE001
            return 0

    def shutdown(self, timeout=2.0):
        """退出前收尾：全部请求取消，并限时等待线程退出。"""
        with self._lock:
            events = list(self._cancel.values())
            threads = list(self._threads.values())
            pending = list(self._pending)
            self._pending.clear()
        for ev in events:
            try:
                ev.set()
            except Exception:  # noqa: BLE001
                pass
        # 排队中的任务根本没起线程 → 直接落成 canceled，别留给下次启动当"断点续传"
        for tid, _kw, ev, _runner in pending:
            try:
                ev.set()
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self._cancel.pop(tid, None)
            try:
                _downloads.update(tid, status="canceled", error="canceled")
            except Exception:  # noqa: BLE001
                pass
        deadline = time.time() + max(0.0, float(timeout or 0))
        for th in threads:
            left = deadline - time.time()
            if left <= 0:
                break
            try:
                th.join(left)
            except Exception:  # noqa: BLE001
                pass
        # AUD-023：若此前有写盘失败，退出前再补写一次
        try:
            _downloads.flush()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 线程
    def _run(self, tid, kw, cancel_event, runner):
        last = [0.0, -1]           # [上次发信号时间, 上次百分比]
        last_persist = [0.0]       # 进度落盘节流（2s 一次，状态变化时立即写）
        # §8.297（用户）：下载页要显示"21.2MB 下载速度：0.8 MB/s"。
        # 进度回调只给已下载/总字节，速度和总大小在这里算出来一并落库。
        meter = {"t": 0.0, "bytes": 0, "speed": 0.0}

        def _progress(done, total):
            try:
                pct = int(max(0, done) * 100 / total) if total and total > 0 else 0
            except Exception:  # noqa: BLE001
                pct = 0
            pct = max(0, min(100, pct))
            now = time.time()
            if pct == last[1] and (now - last[0]) < 0.2:
                return
            last[0], last[1] = now, pct
            # 速度用 0.5s 窗口算一次，再做指数平滑；字节数回退（重试/断点）不计负速度
            try:
                done_b = max(0, int(done or 0))
            except (TypeError, ValueError):
                done_b = 0
            if meter["t"] > 0 and now - meter["t"] >= 0.5:
                inst = (done_b - meter["bytes"]) / max(0.01, now - meter["t"])
                if inst > 0:
                    meter["speed"] = (inst if meter["speed"] <= 0
                                      else meter["speed"] * 0.6 + inst * 0.4)
                meter["t"], meter["bytes"] = now, done_b
            elif meter["t"] <= 0:
                meter["t"], meter["bytes"] = now, done_b
            try:
                total_b = max(0, int(total or 0))
            except (TypeError, ValueError):
                total_b = 0
            _kw = {"percent": pct, "speed": round(meter["speed"], 1)}
            if total_b > 0:
                _kw["size"] = total_b       # 拿不到总大小时别把已有值覆盖成 0
            _downloads.update(tid, persist=False, **_kw)
            # 进度只改内存 + 发信号；磁盘 2s 落一次，避免 5Hz 整份重写 + fsync（AUD-016）
            if now - last_persist[0] >= 2.0:
                last_persist[0] = now
                try:
                    _downloads.persist()
                except Exception:  # noqa: BLE001
                    pass
            self.task_updated.emit(tid)

        result = None
        try:
            result = runner(kw, _progress, cancel_event)
        except Exception as e:  # noqa: BLE001
            result = e

        canceled_cls = getattr(_lxbridge, "DownloadCanceled", None)
        status, error, payload = "failed", "", {}
        try:
            if cancel_event.is_set():
                status = "canceled"
            elif isinstance(result, Exception):
                if canceled_cls is not None and isinstance(result, canceled_cls):
                    status = "canceled"
                else:
                    error = str(result)[:200] or result.__class__.__name__
            elif isinstance(result, dict):
                path = str(result.get("path") or "")
                if path and os.path.isfile(path):
                    status = "done"
                    payload = result
                    try:
                        size = os.path.getsize(path)
                    except OSError:
                        size = 0
                    _downloads.update(tid, path=path, size=size, percent=100,
                                      result=payload, status="done", error="")
                else:
                    error = "文件不存在"
            else:
                error = "下载结果无效"
        except Exception as e:  # noqa: BLE001
            status, error = "failed", str(e)[:200]

        try:
            if status != "done":
                _downloads.update(tid, status=status, error=error)
        except Exception:  # noqa: BLE001
            pass

        with self._lock:
            self._cancel.pop(tid, None)
            self._threads.pop(tid, None)
        if status in ("done", "canceled", "failed"):
            self.task_updated.emit(tid)
            self.task_finished.emit(tid)
        self.active_count_changed.emit(self.active_count())
        # AUD-024：腾出槽位 → 立刻补跑等待队列里的下一个
        self._start_pending()


_svc = None


def get_service() -> DownloadService:
    """进程内单例。"""
    global _svc
    if _svc is None:
        _svc = DownloadService()
    return _svc


def reset_service():
    """丢掉单例（测试用）。先取消所有任务，避免留下后台线程。"""
    global _svc
    old = _svc
    _svc = None
    if old is not None:
        try:
            old.shutdown(1.0)
        except Exception:  # noqa: BLE001
            pass
