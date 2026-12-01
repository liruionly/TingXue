# -*- coding: utf-8 -*-
"""当前列表（影子列表）持久化。

用户（2026-11-08）：
> 当前列表相当于原程序中的"影子列表"……其他任何列表都只是歌曲列表管理，
> 需要播放都要加入当前列表播放。另外，当前列表需能持久化，能播放上次关闭前的列表。

条目形状沿用在线会话/本地条目，**不新建 schema**：
  · 在线：`{"platform","id","name","artist",...}`（保留 qualitys/extra，恢复后仍能按原音质取址）
  · 本地：`{"__local__": 绝对路径, "name": 文件名, "duration": 秒}`

落盘 `AV_PERSIST_DIR/current_list.json`：
    {"version": 1, "label": "经典老歌", "index": 1, "items": [...]}

约定与 `custom_lists` / `online_favorites` 一致：路径惰性求值（测试会改
`config.AV_PERSIST_DIR`）、RLock、原子写 + fsync、坏文件当空（绝不抛）。
"""
import json
import os
import threading

try:
    import config
except ImportError:  # pragma: no cover
    from core import config

_FILENAME = "current_list.json"
_VERSION = 1
MAX_ITEMS = 5000

_lock = threading.RLock()
_cache = None                        # 内存缓存，减少同一首歌切上切下的重复读盘
_dirty = False                       # 上次落盘失败（内存有、磁盘没有）


def _path() -> str:
    return os.path.join(config.AV_PERSIST_DIR, _FILENAME)


def _blank() -> dict:
    return {"version": _VERSION, "label": "", "index": -1, "items": [], "playing": ""}


def _json_safe(v, depth=0) -> bool:
    """轻量 JSON 类型校验（不构造字符串，替代逐条 `json.dumps` 预演）。"""
    if depth > 8:
        return False
    if v is None or isinstance(v, (str, int, float, bool)):
        return True
    if isinstance(v, (list, tuple)):
        if len(v) > 5000:
            return False
        return all(_json_safe(x, depth + 1) for x in v)
    if isinstance(v, dict):
        return all(isinstance(k, str) and _json_safe(x, depth + 1)
                   for k, x in v.items())
    return False


def _clean(items) -> list:
    """只留可 JSON 序列化的 dict 条目；坏条目直接丢（不让一份脏数据毁掉整张列表）。"""
    out = []
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        if not (it.get("__local__") or (it.get("platform") and it.get("id"))):
            continue
        if not _json_safe(it):
            continue
        out.append(it)
        if len(out) >= MAX_ITEMS:
            break
    return out


def load() -> dict:
    """读上次关闭前的当前列表；没有/坏文件 → 空列表。"""
    global _cache
    with _lock:
        if _cache is not None:
            return {"version": _VERSION,
                    "label": str(_cache.get("label") or ""),
                    "index": int(_cache.get("index", -1)),
                    "items": list(_cache.get("items") or []),
                    "playing": str(_cache.get("playing") or "")}
        data = None
        try:
            p = _path()
            if os.path.isfile(p):
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
        except Exception:  # noqa: BLE001
            data = None
        if not isinstance(data, dict):
            data = _blank()
        items = _clean(data.get("items"))
        try:
            idx = int(data.get("index", -1))
        except Exception:  # noqa: BLE001
            idx = -1
        if idx >= len(items):
            idx = len(items) - 1
        _cache = {"label": str(data.get("label") or ""),
                  "index": idx, "items": items,
                  "playing": str(data.get("playing") or "")}
        return {"version": _VERSION, "label": _cache["label"],
                "index": _cache["index"], "items": list(items),
                "playing": _cache["playing"]}


def save(items, index=-1, label="", playing="") -> bool:
    """整份覆盖保存（当前列表本来就小，不做增量）。写失败返回 False 并留日志。

    `playing`（2026-11-10）：**关闭前正在播的那一首**的键（本地 `l:路径` / 在线
    `platform:id`）。只用 `index` 不够稳 —— 拖拽排序或列表内容微调后下标会漂，
    恢复时先按这个键反查，命中优先于下标。
    """
    global _cache, _dirty
    items = _clean(items)
    try:
        index = int(index)
    except Exception:  # noqa: BLE001
        index = -1
    if index >= len(items):
        index = len(items) - 1
    label = str(label or "")
    playing = str(playing or "")
    with _lock:
        snap = {"label": label, "index": index, "items": items,
                "playing": playing}
        # 内存缓存立即反映当前会话（即使写盘失败，本次运行也不能回退到旧列表）
        _cache = snap
        try:
            p = _path()
            d = os.path.dirname(p)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"version": _VERSION, "label": label,
                           "index": index, "items": items,
                           "playing": playing},
                          f, ensure_ascii=False, indent=1)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:  # noqa: BLE001
                    pass
            os.replace(tmp, p)
            _dirty = False
            return True
        except Exception as e:  # noqa: BLE001
            _dirty = True
            try:
                import utils
                utils.log_once("current_list.save_fail",
                               f"[当前列表] 保存失败：{str(e)[:120]}")
            except Exception:  # noqa: BLE001
                pass
            return False


def flush() -> bool:
    """退出前补一次：若上次写盘失败，用内存快照重试（成功则清 dirty）。"""
    global _dirty
    with _lock:
        if not _dirty or _cache is None:
            return True
        if save(_cache.get("items"), _cache.get("index", -1),
                _cache.get("label", ""), _cache.get("playing", "")):
            _dirty = False
            return True
        return False


def clear() -> bool:
    """清空当前列表（退出重置/测试用）。"""
    return save([], -1, "", "")


def reset_cache():
    """测试换 `config.AV_PERSIST_DIR` 后强制重读。"""
    global _cache, _dirty
    with _lock:
        _cache = None
        _dirty = False
