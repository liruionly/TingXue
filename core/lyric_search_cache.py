# -*- coding: utf-8 -*-
"""歌词搜索窗的本地记忆（§2026-09-21 用户提出）。

用户诉求：
> 本次软件运行时搜索过，则保存到缓存，下次直接打开，点击搜索才会重新刷新搜索。

即：搜过一次的**关键词**，下次开窗直接把上次那批候选铺出来（**不联网**），
想换一批就点「搜索」强制重查。

另一条诉求：**"当前使用项"排在第一个并默认选中** —— 这里记的是"这首歌上次手动
替换时选中的那条候选"的 `key`（用户口径："只记手动替换过的那条"，不认自动补的）。

落盘位置：`AV_PERSIST_DIR/lyric_search_cache.json`
  · `searches`：`关键词 → {ts, items[]}`（items 就是 `search_lyric_candidates()` +
    `enrich_lyric_candidate()` 之后的候选字典，含歌词正文）
  · `current` ：`曲目键 → {key, name, ts}`（"这首歌在用哪条"）

设计要点（与 `lx_audio_cache` 同一套路，免得两套语义）
- 路径**惰性求值**：每次调用都读 `config.AV_PERSIST_DIR`，这样测试把持久目录改到
  临时目录时立刻生效（不在导入时把它钉死）
- 容量兜底：关键词条数上限，超出按 ts 最旧淘汰；单文件总字节上限
- 可关闭：环境变量 `AV_LX_LYRIC_SEARCH_CACHE=0`
- 线程安全：RLock；索引原子写（`.tmp` + replace）
- 不依赖 Qt，可在任意线程调用；返回**深拷贝**（json 往返），调用方随便改
"""
import json
import os
import shutil
import threading
import time

try:
    import config  # 应用内 core/ 在 sys.path
except ImportError:  # pragma: no cover
    from core import config  # 独立脚本/probe 仅加根目录

_FILENAME = "lyric_search_cache.json"
_MAX_KEYWORDS = 50                          # 关键词条数上限
_MAX_CURRENT = 3000                         # "这首歌用哪条"最多记多少首（按 ts 淘汰）
_MAX_BYTES = 8 * 1024 * 1024                # 索引总字节上限 8MB（歌词文本才几 KB/条）
_VERSION = 1

_lock = threading.RLock()
_state = None                               # {"version", "searches": {...}, "current": {...}}


def enabled() -> bool:
    """是否启用歌词搜索缓存（AV_LX_LYRIC_SEARCH_CACHE=0 可关闭）"""
    return os.environ.get("AV_LX_LYRIC_SEARCH_CACHE", "1") != "0"


def _index_path() -> str:
    """索引文件路径。**每次现算** —— 测试会把 `config.AV_PERSIST_DIR` 改到临时目录。"""
    return os.path.join(config.AV_PERSIST_DIR, _FILENAME)


def _norm_keyword(keyword) -> str:
    return (keyword or "").strip()


def _empty_state():
    return {"version": _VERSION, "searches": {}, "current": {}}


def _load_locked():
    global _state
    if _state is not None:
        return _state
    _state = _empty_state()
    try:
        with open(_index_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            if isinstance(data.get("searches"), dict):
                _state["searches"] = data["searches"]
            if isinstance(data.get("current"), dict):
                _state["current"] = data["current"]
    except Exception:  # noqa: BLE001  文件不存在/损坏 → 当空
        # AUD-146：索引存在但解析失败时先留一份 `.bad`，随后写回的空状态才不会
        # 把用户"手动选过哪版歌词"的整份记忆直接抹掉（也给排查留证据）。
        try:
            if os.path.isfile(_index_path()):
                shutil.copyfile(_index_path(), _index_path() + ".bad")
        except Exception:
            pass
    return _state


def _save_locked() -> bool:
    if _state is None:
        return False
    path = _index_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:  # noqa: BLE001
        return False


def _json_bytes(obj) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))
    except Exception:  # noqa: BLE001
        return 0


def _entry_size(entry) -> int:
    """单条搜索的近似字节数；存过 `bytes` 就直接用，避免每次都重新 dumps。"""
    if not isinstance(entry, dict):
        return 0
    b = entry.get("bytes")
    if isinstance(b, int) and b > 0:
        return b
    b = _json_bytes(entry.get("items") or []) + 64
    entry["bytes"] = b
    return b


def _enforce_caps_locked():
    """关键词条数 / 总字节 / 当前使用项条数超限时按 ts 最旧淘汰。

    用增量字节计数，避免以前“每淘汰一条就把整份状态 dumps 一遍”的 O(n²)（AUD-145）。
    """
    s = _state.get("searches") or {}
    cur = _state.get("current") or {}
    if len(s) > _MAX_KEYWORDS:
        for kw, _ in sorted(s.items(),
                            key=lambda kv: float((kv[1] or {}).get("ts") or 0.0)
                            )[:len(s) - _MAX_KEYWORDS]:
            s.pop(kw, None)
    if len(cur) > _MAX_CURRENT:
        for sk, _ in sorted(cur.items(),
                            key=lambda kv: float((kv[1] or {}).get("ts") or 0.0)
                            )[:len(cur) - _MAX_CURRENT]:
            cur.pop(sk, None)
    total = _json_bytes({"version": _VERSION, "current": cur})
    total += sum(_entry_size(v) for v in s.values())
    if total <= _MAX_BYTES:
        return
    for kw, entry in sorted(s.items(),
                            key=lambda kv: float((kv[1] or {}).get("ts") or 0.0)):
        if total <= _MAX_BYTES:
            break
        total -= _entry_size(entry)
        s.pop(kw, None)


def reset():
    """丢掉内存里的副本（下一次调用重新读盘）。测试用。"""
    global _state
    with _lock:
        _state = None


# ------------------------------------------------------------------ 搜索缓存
def load_search(keyword) -> list:
    """该关键词上次搜到的候选（**深拷贝**）；没有则 `[]`。

    有值就表示"可以直接铺出来、不必联网" —— 调用方据此跳过自动搜索。
    """
    kw = _norm_keyword(keyword)
    if not enabled() or not kw:
        return []
    with _lock:
        try:
            s = _load_locked()
            entry = (s.get("searches") or {}).get(kw)
            items = (entry or {}).get("items")
            if not isinstance(items, list) or not items:
                return []
            # json 往返 = 深拷贝，且顺带把非 JSON 值规整掉
            return json.loads(json.dumps(items, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            return []


def save_search(keyword, items) -> bool:
    """把一次**真实搜索**的结果存下来（键=关键词）。空结果不存。"""
    kw = _norm_keyword(keyword)
    if not enabled() or not kw or not items:
        return False
    with _lock:
        try:
            s = _load_locked()
            # 一次 dumps 同时完成“深拷贝 + 字节计数”，不再额外预演（AUD-145）
            blob = json.dumps(list(items), ensure_ascii=False)
            payload = json.loads(blob)
            s.setdefault("searches", {})[kw] = {
                "ts": time.time(), "items": payload,
                "bytes": len(blob.encode("utf-8")) + 64,
            }
            _enforce_caps_locked()
            return _save_locked()
        except Exception:  # noqa: BLE001
            return False


# -------------------------------------------------------------- 当前使用项
def get_current(song_key) -> str:
    """这首歌**上次手动替换**选中的候选 `key`；没有则 `''`。"""
    sk = (song_key or "").strip()
    if not enabled() or not sk:
        return ""
    with _lock:
        try:
            v = (_load_locked().get("current") or {}).get(sk)
            return (v or {}).get("key") or "" if isinstance(v, dict) else ""
        except Exception:  # noqa: BLE001
            return ""


def is_manual(song_key) -> bool:
    """这首歌**是否被用户人工挑过**（§歌词纠错护栏）。

    没有单独的布尔字段 —— `get_current()` 返回非空**就是**"上次手动替换选中的那条"。
    这里只是给它一个语义明确的名字，并把异常兜住（读盘损坏时当作"没挑过"，不影响播放）。
    """
    try:
        return bool(get_current(song_key))
    except Exception:  # noqa: BLE001
        return False


def put_current(song_key, candidate_key, name="") -> bool:
    """记下"这首歌当前用的是哪条候选"（只在用户**手工替换成功**后调用）。"""
    sk = (song_key or "").strip()
    ck = (candidate_key or "").strip()
    if not enabled() or not sk or not ck:
        return False
    with _lock:
        try:
            s = _load_locked()
            s.setdefault("current", {})[sk] = {"key": ck, "name": name or "",
                                               "ts": time.time()}
            _enforce_caps_locked()
            return _save_locked()
        except Exception:  # noqa: BLE001
            return False
