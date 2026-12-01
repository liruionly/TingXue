r"""自定义列表（2.0 M3）：用户自建的"混合来源"歌单。

用户（2026-11-08）：
> 列表管理全放在「我的列表」里……增加自定义列表（也可以说自定义歌单），
> 可以自定义列表，支持加入各种来源的条目（在线与本地）

设计口径
--------
- **一个条目只有两种身份**：
  · `{"kind": "online", "platform", "id", "name", "artist", "album", "duration", "cover"}`
    —— 只存"歌曲身份"，不存直链（直链会过期，见 `lx_url_cache`）；
  · `{"kind": "local", "path", "name", "duration"}`
    —— 只存绝对路径（文件被移动/删除时由界面标灰，不在数据层猜）。
- **去重按身份键**：在线 `o:平台:id`、本地 `l:规范化绝对路径`（Windows 下大小写不敏感）。
- **顺序即用户看到/播放的顺序**，增删只动自己这一份，不碰收藏/历史/歌单收藏。

落盘：`AV_PERSIST_DIR/custom_lists.json`
    `{"version": 1, "lists": [{"id", "name", "ts", "items": [...]}]}`

约定与 `online_favorites` / `online_playlists` 完全一致：路径惰性求值（测试会改
`config.AV_PERSIST_DIR`）、RLock、原子写 + fsync、坏文件当空重来（绝不抛）。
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

_FILENAME = "custom_lists.json"
MAX_LISTS = 100                      # 上限兜底：到顶拒绝新增（不淘汰用户数据）
MAX_ITEMS = 5000                     # 单个列表的条目上限
_VERSION = 1

_lock = threading.RLock()
_state = None                        # {"version": int, "lists": [...]}


def _index_path() -> str:
    """索引文件路径。**每次现算** —— 测试会把 `config.AV_PERSIST_DIR` 指到临时目录。"""
    return os.path.join(config.AV_PERSIST_DIR, _FILENAME)


# ---------------------------------------------------------------- 身份键
def item_key(item) -> str:
    """条目的去重键；非法条目返回空串。"""
    if not isinstance(item, dict):
        return ""
    if item.get("kind") == "online":
        p = str(item.get("platform") or "").strip().lower()
        i = str(item.get("id") or "").strip()
        return f"o:{p}:{i}" if (p and i) else ""
    if item.get("kind") == "local":
        p = str(item.get("path") or "").strip()
        if not p:
            return ""
        try:
            p = os.path.normcase(os.path.abspath(p))
        except Exception:  # noqa: BLE001
            pass
        return f"l:{p}"
    return ""


def _safe_int(value, colon_scale=1) -> int:
    """时长等整数安全转换：支持 int/float/数字字符串/"mm:ss(.xxx)"，失败回 0。

    `colon_scale` 只在字符串是 mm:ss 形式时生效：在线时长是毫秒（传 1000），
    本地时长是秒（默认 1）。
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value or "").strip()
    if not s:
        return 0
    if ":" in s:
        try:
            parts = s.split(":")
            if len(parts) == 2:
                sec = float(parts[0]) * 60 + float(parts[1])
            elif len(parts) == 3:
                sec = float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
            else:
                return 0
            return int(sec * colon_scale)
        except (TypeError, ValueError):
            return 0
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return 0


def _safe_float(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def item_from_online(song, platform="") -> dict:
    """在线歌曲 → 条目（只收身份字段）。"""
    s = song if isinstance(song, dict) else {}
    return {
        "kind": "online",
        "platform": str(s.get("platform") or platform or "").lower(),
        "id": str(s.get("id") or s.get("songid") or s.get("song_id") or ""),
        "name": str(s.get("name") or s.get("title") or ""),
        "artist": str(s.get("artist") or s.get("singer") or ""),
        "album": str(s.get("album") or ""),
        "duration": _safe_int(s.get("duration"), colon_scale=1000),
        "cover": str(s.get("cover") or ""),
    }


def item_from_local(path="", name="", duration=0) -> dict:
    """本地文件 → 条目。`name` 缺省取文件名。"""
    p = str(path or "")
    return {
        "kind": "local",
        "path": p,
        "name": str(name or os.path.basename(p) or ""),
        "duration": _safe_int(duration),
    }


# ---------------------------------------------------------------- 读写
def _read_index(path):
    """读取并校验一份索引；损坏/结构不对时抛异常，交给上层决定回退。"""
    with open(path, "r", encoding="utf-8") as f:
        got = json.load(f)
    if not isinstance(got, dict) or not isinstance(got.get("lists"), list):
        raise ValueError("custom_lists: 索引结构不正确")
    lists = []
    for x in got["lists"]:
        # 单条列表独立容错：一条坏记录不再拖垮整个文件（AUD-007）
        try:
            if not isinstance(x, dict) or not x.get("id"):
                continue
            raw_items = x.get("items")
            items = []
            if isinstance(raw_items, list):
                for i in raw_items:
                    try:
                        if item_key(i):
                            items.append(dict(i))
                    except Exception:  # noqa: BLE001
                        continue
            lists.append({
                "id": str(x.get("id")),
                "name": str(x.get("name") or "未命名列表"),
                "ts": _safe_float(x.get("ts")),
                "items": items,
            })
        except Exception:  # noqa: BLE001
            continue
    return {"version": got.get("version", _VERSION), "lists": lists}


def _load_locked():
    global _state
    if _state is not None:
        return _state
    _state = {"version": _VERSION, "lists": []}
    p = _index_path()
    for path in (p, p + ".bak"):
        if not os.path.isfile(path):
            continue
        try:
            _state = _read_index(path)
            return _state
        except Exception:  # noqa: BLE001
            continue
    return _state                       # 首次运行 / 主备都坏 → 空列表重来（绝不抛）


def _save_locked():
    try:
        p = _index_path()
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
        # 先把上一次的完好文件轮转为 .bak，再原子替换主文件（AUD-007）
        if os.path.isfile(p):
            try:
                os.replace(p, p + ".bak")
            except OSError:
                pass
        os.replace(tmp, p)
        return True
    except Exception:  # noqa: BLE001
        return False


def reset_cache():
    """丢掉内存副本（测试用：换目录后重读）。"""
    global _state
    with _lock:
        _state = None


# ---------------------------------------------------------------- 查询
def lists() -> list:
    """全部列表（副本，调用方随便改不会污染内部状态）。"""
    with _lock:
        return [{"id": x["id"], "name": x["name"], "ts": x["ts"],
                 "items": [dict(i) for i in x["items"]]}
                for x in _load_locked()["lists"]]


def list_meta() -> list:
    """全部列表的**轻量**清单：只含 `id/name/ts/count`（AUD-012）。

    导航/右键菜单只关心名字和条目数；`lists()` 会为每个条目 `dict()` 复制一份，
    50 个列表 × 5000 条时一次能花几十毫秒，且都在主线程。
    """
    with _lock:
        return [{"id": x["id"], "name": x["name"], "ts": x["ts"],
                 "count": len(x["items"])}
                for x in _load_locked()["lists"]]


def get(lid) -> dict:
    with _lock:
        for x in _load_locked()["lists"]:
            if x["id"] == str(lid):
                return {"id": x["id"], "name": x["name"], "ts": x["ts"],
                        "items": [dict(i) for i in x["items"]]}
    return None


# ---------------------------------------------------------------- 列表增删改
def create(name, items=None) -> str:
    """新建列表；重名直接拒绝（返回空串）。成功返回新 id。"""
    n = str(name or "").strip()
    if not n:
        return ""
    with _lock:
        st = _load_locked()
        if len(st["lists"]) >= MAX_LISTS:
            return ""
        if any(x["name"] == n for x in st["lists"]):
            return ""
        lid = uuid.uuid4().hex[:12]
        clean, _skip = _normalize_items(items or [])
        st["lists"].append({"id": lid, "name": n, "ts": time.time(),
                            "items": clean[:MAX_ITEMS]})
        if not _save_locked():
            st["lists"].pop()            # 落盘失败回滚，避免“界面有、重启丢”
            return ""
        return lid


def rename(lid, name) -> bool:
    n = str(name or "").strip()
    if not n:
        return False
    with _lock:
        st = _load_locked()
        if any(x["name"] == n and x["id"] != str(lid) for x in st["lists"]):
            return False
        for x in st["lists"]:
            if x["id"] == str(lid):
                old = x["name"]
                x["name"] = n
                if not _save_locked():
                    x["name"] = old
                    return False
                return True
    return False


def delete(lid) -> bool:
    with _lock:
        st = _load_locked()
        for i, x in enumerate(st["lists"]):
            if x["id"] == str(lid):
                st["lists"].pop(i)
                if not _save_locked():
                    st["lists"].insert(i, x)
                    return False
                return True
    return False


def move_list(frm, to) -> bool:
    """调整列表顺序（左侧导航的上下移）。"""
    with _lock:
        st = _load_locked()
        n = len(st["lists"])
        a, b = int(frm), int(to)
        if not (0 <= a < n and 0 <= b < n) or a == b:
            return False
        x = st["lists"].pop(a)
        st["lists"].insert(b, x)
        if not _save_locked():
            st["lists"].pop(b)
            st["lists"].insert(a, x)
            return False
        return True


# ---------------------------------------------------------------- 条目
def _normalize_items(items):
    clean, skipped = [], 0
    seen = set()
    for it in items or []:
        k = item_key(it)
        if not k or k in seen:
            skipped += 1
            continue
        seen.add(k)
        clean.append(dict(it))
    return clean, skipped


def add_items(lid, items) -> tuple:
    """批量加入；返回 `(实际加入数, 被跳过数[重复/非法])`。"""
    with _lock:
        st = _load_locked()
        for x in st["lists"]:
            if x["id"] != str(lid):
                continue
            seen = {item_key(i) for i in x["items"]}
            added = skipped = 0
            for it in items or []:
                k = item_key(it)
                if not k or k in seen:
                    skipped += 1
                    continue
                if len(x["items"]) >= MAX_ITEMS:
                    skipped += 1
                    continue
                seen.add(k)
                x["items"].append(dict(it))
                added += 1
            if added and not _save_locked():
                del x["items"][-added:]
                return 0, skipped + added
            return added, skipped
    return 0, len(list(items or []))


def remove_at(lid, indexes) -> int:
    """按下标批量删除；返回实际删除数。"""
    if isinstance(indexes, int):
        indexes = [indexes]
    idx = sorted({int(i) for i in (indexes or [])}, reverse=True)
    with _lock:
        st = _load_locked()
        for x in st["lists"]:
            if x["id"] != str(lid):
                continue
            before = list(x["items"])
            n = 0
            for i in idx:
                if 0 <= i < len(x["items"]):
                    x["items"].pop(i)
                    n += 1
            if n and not _save_locked():
                # remove 是按下标从后往前删的，回滚只能按原快照恢复
                x["items"] = before
                return 0
            return n
    return 0


def move_items(lid, rows, dst) -> bool:
    """批量拖拽排序。`rows` 是拖动前的行号，`dst` 是**这些行拿出去之后**的目标下标
    —— 与 `ui_reorder_list` / `Playlist.move_many` 同一套落点约定。"""
    with _lock:
        st = _load_locked()
        for x in st["lists"]:
            if x["id"] != str(lid):
                continue
            n = len(x["items"])
            idx = sorted({int(r) for r in (rows or []) if 0 <= int(r) < n})
            if not idx or len(idx) == n:
                return False
            d = max(0, min(int(dst), n - len(idx)))
            if idx == list(range(idx[0], idx[0] + len(idx))) and d == idx[0]:
                return False                 # 原地放回：不折腾界面
            moved = [x["items"][i] for i in idx]
            drop = set(idx)
            before = x["items"]
            rest = [it for i, it in enumerate(x["items"]) if i not in drop]
            rest[d:d] = moved
            x["items"] = rest
            if not _save_locked():
                x["items"] = before
                return False
            return True
    return False


def move_item(lid, src, dst) -> bool:
    """单条拖拽排序（保持其他条目顺序）。仅兼容/测试用，生产走 `move_items`。"""
    with _lock:
        st = _load_locked()
        for x in st["lists"]:
            if x["id"] != str(lid):
                continue
            n = len(x["items"])
            a, b = int(src), int(dst)
            if not (0 <= a < n):
                return False
            b = max(0, min(b, n - 1))
            if a == b:
                return True
            before = list(x["items"])
            x["items"].insert(b, x["items"].pop(a))
            if not _save_locked():
                x["items"] = before
                return False
            return True
    return False
