r"""下载任务记录（2.0 M4）：全局下载服务的**落盘状态**。

用户（2026-11-08）：
> 下载中（进度/取消/重试） + 已完成（记录 + 磁盘校验，文件不在则标灰）

设计口径
--------
- 这里只做**数据**：不联网、不起线程、不碰 Qt。执行由 `core/download_service.py` 负责。
- 一条任务 = 一次"下载这首"的尝试；状态 `running / done / failed / canceled`。
- `spec` 保存发起时的下载参数（platform/id/quality/…），`retry()` 直接复用，
  不必让界面重新拼一遍。
- 落盘 `AV_PERSIST_DIR/downloads.json`：
      `{"version": 1, "tasks": [{...}, ...]}`
- 与 `custom_lists` / `online_favorites` 完全一致的约定：路径惰性求值（测试会改
  `config.AV_PERSIST_DIR`）、RLock、原子写 + fsync、坏文件当空重来（绝不抛）。

启动时调用 `mark_interrupted()`：上次退出时还 `running` 的任务不可能再继续，
统一标成 `failed / interrupted`，避免界面永远显示"下载中"。
"""
import json
import os
import threading
import time
import uuid

try:
    import config
except ImportError:  # pragma: no cover
    from core import config

_FILENAME = "downloads.json"
_VERSION = 1
MAX_TASKS = 500

_STATUSES = ("running", "done", "failed", "canceled")

# 可写字段（防止调用方塞进来一堆无关键）
# §8.297："speed" 给下载页展示"下载速度：x MB/s"用（字节/秒）
_FIELDS = ("name", "artist", "platform", "song_id", "quality", "dir", "path",
           "size", "status", "error", "percent", "created", "updated",
           "result", "tag", "spec", "speed")

_lock = threading.RLock()
_state = None                        # {"version": int, "tasks": [...]}
_dirty = False                       # 上次写盘失败、还没补写成功（AUD-023）


def _log_once(key, msg):
    """本模块的"只记一次"日志（延迟导入 utils，写日志失败绝不影响下载记录）。"""
    try:
        from utils import log_once
        log_once(key, msg)
    except Exception:  # noqa: BLE001
        pass


def _file_path() -> str:
    """**每次现算** —— 测试会把 `config.AV_PERSIST_DIR` 指到临时目录。"""
    return os.path.join(config.AV_PERSIST_DIR, _FILENAME)


def _num(v, default=0.0) -> float:
    """安全转 float（AUD-021）：手改配置/旧版本写入的 `"abc"`、NaN、inf 一律回退默认值。

    这些字段原来只在 `setdefault` 里补默认，既有脏值原样保留，随后
    `float(x.get("created") or 0)` 排序会抛 `ValueError` → 下载页整页空白。
    """
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


# ---------------------------------------------------------------- 读写
def _load_locked():
    global _state
    if _state is not None:
        return _state
    _state = {"version": _VERSION, "tasks": []}
    try:
        with open(_file_path(), "r", encoding="utf-8") as f:
            got = json.load(f)
        if isinstance(got, dict) and isinstance(got.get("tasks"), list):
            tasks = []
            for x in got["tasks"]:
                if not isinstance(x, dict) or not x.get("id"):
                    continue
                t = {k: x.get(k) for k in _FIELDS if k in x}
                t["id"] = str(x.get("id"))
                t["status"] = str(x.get("status") or "failed")
                if t["status"] not in _STATUSES:
                    t["status"] = "failed"
                # AUD-021：数值字段统一清洗成数字，脏值回 0，避免后续排序/展示抛异常
                t["created"] = _num(t.get("created"), 0.0)
                t["updated"] = _num(t.get("updated"), t["created"])
                t["size"] = _num(t.get("size"), 0.0)
                t["percent"] = _num(t.get("percent"), 0.0)
                t["speed"] = _num(t.get("speed"), 0.0)
                t.setdefault("spec", {})
                tasks.append(t)
            _state = {"version": got.get("version", _VERSION), "tasks": tasks}
    except Exception:  # noqa: BLE001
        pass                          # 首次运行 / 文件坏了 → 空列表重来
    return _state


def _save_locked():
    global _dirty
    try:
        p = _file_path()
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False, indent=1)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:  # noqa: BLE001
                pass
        os.replace(tmp, p)
        _dirty = False
        return True
    except Exception as e:  # noqa: BLE001
        # AUD-023：写盘失败不再静默 —— 记一次日志并置 dirty，退出前 `flush()` 会重试
        _dirty = True
        _log_once("downloads.save",
                  f"[下载记录] 写盘失败（内存记录仍在，退出前重试）：{str(e)[:120]}")
        return False


def reset_cache():
    """丢掉内存副本（测试用：换目录后重读）。"""
    global _state
    with _lock:
        _state = None


def _copy(t) -> dict:
    out = dict(t)
    if isinstance(out.get("result"), dict):
        out["result"] = dict(out["result"])
    if isinstance(out.get("spec"), dict):
        out["spec"] = dict(out["spec"])
    return out


# ---------------------------------------------------------------- 增删改查
def create(spec=None) -> str:
    """新建一条 running 任务；返回任务 id。"""
    spec = dict(spec or {})
    now = time.time()
    tid = uuid.uuid4().hex[:12]
    t = {
        "id": tid,
        "name": str(spec.get("name") or ""),
        "artist": str(spec.get("artist") or ""),
        "platform": str(spec.get("platform") or ""),
        "song_id": str(spec.get("song_id") or spec.get("id") or ""),
        "quality": str(spec.get("quality") or ""),
        "dir": str(spec.get("dir") or ""),
        "path": "",
        "size": 0,
        "status": "running",
        "error": "",
        "percent": 0,
        "created": now,
        "updated": now,
        "result": {},
        "tag": str(spec.get("tag") or ""),
        "spec": dict(spec.get("kw") or {}),
    }
    with _lock:
        st = _load_locked()
        st["tasks"].append(t)
        prune_locked()
        if not _save_locked():
            # AUD-023：落盘失败就回滚这条内存记录，避免界面显示"已发起"但重启即丢
            try:
                st["tasks"].remove(t)
            except ValueError:
                pass
            return ""
    return tid


def update(tid, persist=True, **fields) -> bool:
    """更新任务字段；返回是否命中。`id` 不可改。

    `persist=False` 只改内存（进度这类高频更新用），由调用方按秒级节流落盘（AUD-016）。
    """
    with _lock:
        st = _load_locked()
        for t in st["tasks"]:
            if t["id"] != str(tid):
                continue
            for k, v in (fields or {}).items():
                if k in _FIELDS and k != "id":
                    t[k] = v
            t["updated"] = time.time()
            if persist:
                _save_locked()
            return True
    return False


def persist() -> bool:
    """把当前内存状态整份落盘（进度节流用）。"""
    with _lock:
        return _save_locked()


def flush() -> bool:
    """退出前兜底（AUD-023）：上次写盘失败时再试一次；成功过则直接返回 True。"""
    with _lock:
        if not _dirty:
            return True
        return _save_locked()


def get(tid):
    with _lock:
        for t in _load_locked()["tasks"]:
            if t["id"] == str(tid):
                return _copy(t)
    return None


def tasks() -> list:
    """全部任务（副本，新的在前）。"""
    with _lock:
        got = [_copy(t) for t in _load_locked()["tasks"]]
    got.sort(key=lambda x: _num(x.get("created"), 0.0), reverse=True)
    return got


def active() -> list:
    with _lock:
        got = [_copy(t) for t in _load_locked()["tasks"] if t.get("status") == "running"]
    got.sort(key=lambda x: _num(x.get("created"), 0.0))
    return got


def remove(tid) -> bool:
    with _lock:
        st = _load_locked()
        for i, t in enumerate(st["tasks"]):
            if t["id"] == str(tid):
                st["tasks"].pop(i)
                _save_locked()
                return True
    return False


def clear_finished() -> int:
    """清掉所有已完成/失败/取消的记录；返回删除条数。"""
    with _lock:
        st = _load_locked()
        keep = [t for t in st["tasks"] if t.get("status") == "running"]
        n = len(st["tasks"]) - len(keep)
        if n:
            st["tasks"] = keep
            _save_locked()
        return n


def prune(max_tasks=MAX_TASKS) -> int:
    """只保留最近 `max_tasks` 条（按 created），running 永不淘汰。"""
    with _lock:
        n = prune_locked(int(max_tasks or MAX_TASKS))
        if n:
            _save_locked()
        return n


def prune_locked(max_tasks=MAX_TASKS) -> int:
    st = _load_locked()
    over = len(st["tasks"]) - int(max_tasks)
    if over <= 0:
        return 0
    # 从最旧的"非 running"开始删，直到回到上限
    st["tasks"].sort(key=lambda x: _num(x.get("created"), 0.0))
    removed = 0
    i = 0
    while over > 0 and i < len(st["tasks"]):
        if st["tasks"][i].get("status") != "running":
            st["tasks"].pop(i)
            removed += 1
            over -= 1
        else:
            i += 1
    return removed


def mark_interrupted() -> int:
    """启动时调用：上次遗留的 running 不可能继续 → failed/interrupted。"""
    with _lock:
        st = _load_locked()
        n = 0
        for t in st["tasks"]:
            if t.get("status") == "running":
                t["status"] = "failed"
                t["error"] = "interrupted"
                t["updated"] = time.time()
                n += 1
        if n:
            _save_locked()
        return n
