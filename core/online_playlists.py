# -*- coding: utf-8 -*-
r"""在线音乐**歌单收藏**（§2026-11-07 用户提出）。

用户原话：
> 歌单点击"收藏"则在此处新建一个列表，名称为歌单名称

也就是：把"某个歌单（平台 + 歌单 id + 名称 + 封面 + 歌里的歌）"整份存进「我的列表」，
成为左侧列表里的一行；点它就能看歌、播歌。

为什么**连歌一起存**（而不是只存 id 到时候再拉）：
  · 用户点「收藏」时歌单已经在他眼前了，再拉一次纯属浪费；
  · 歌单会变（作者增删歌曲）甚至下架 —— 存快照才符合"收藏"的直觉；
  · 快照里存的是**歌曲身份**（平台 + 歌曲 id），不是直链（直链会过期，见 `lx_url_cache`），
    播放时照旧现场取址。

落盘：`AV_PERSIST_DIR/online_playlists.json`
  · `lists`：**有序**列表，每项 `{key, platform, id, name, cover, author, desc,
    song_count, songs:[...], ts}`；顺序 = 收藏先后（左侧列表按这个顺序排）。

约定与 `online_favorites` 一致：路径惰性求值、RLock、原子写、到上限拒绝新增（不淘汰旧的）、
不做"启动 N 次自动清理"（这是用户数据，不是缓存）。
"""
import json
import os
import threading
import time

try:
    import config  # 应用内 core/ 在 sys.path
except ImportError:  # pragma: no cover
    from core import config  # 独立脚本/probe 仅加根目录

try:
    from online_favorites import item_from as _song_item_from
except ImportError:  # pragma: no cover
    from core.online_favorites import item_from as _song_item_from

_FILENAME = "online_playlists.json"
MAX_LISTS = 200                      # 上限兜底（到顶拒绝新增，不淘汰旧的）
_VERSION = 1

_lock = threading.RLock()
_state = None                        # {"version", "lists": [...]}


def _index_path() -> str:
    """索引文件路径。**每次现算** —— 测试会把 `config.AV_PERSIST_DIR` 改到临时目录。"""
    return os.path.join(config.AV_PERSIST_DIR, _FILENAME)


def key_for(platform, pl_id) -> str:
    """歌单身份键：`平台:歌单id`（与搜索/取址的键口径一致）。"""
    p = str(platform or "").strip()
    i = str(pl_id or "").strip()
    return f"{p}:{i}" if (p and i) else ""


def _load_locked():
    global _state
    if _state is not None:
        return _state
    _state = {"version": _VERSION, "lists": []}
    try:
        with open(_index_path(), "r", encoding="utf-8") as f:
            got = json.load(f)
        if isinstance(got, dict) and isinstance(got.get("lists"), list):
            lists = [x for x in got["lists"] if isinstance(x, dict) and x.get("key")]
            _state = {"version": got.get("version", _VERSION), "lists": lists}
    except Exception:  # noqa: BLE001
        pass                          # 首次运行/文件坏了 → 空列表重来（不抛）
    return _state


def _save_locked():
    try:
        p = _index_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- 对外
def all_lists() -> list:
    """全部已收藏歌单（**有序**）。返回深拷贝。"""
    with _lock:
        try:
            _load_locked()
            return [dict(x) for x in _state["lists"]]
        except Exception:  # noqa: BLE001
            return []


def count() -> int:
    with _lock:
        try:
            _load_locked()
            return len(_state["lists"])
        except Exception:  # noqa: BLE001
            return 0


def has(platform, pl_id) -> bool:
    k = key_for(platform, pl_id)
    if not k:
        return False
    with _lock:
        try:
            _load_locked()
            return any(x.get("key") == k for x in _state["lists"])
        except Exception:  # noqa: BLE001
            return False


def get(platform_or_key, pl_id="") -> dict:
    """取一份歌单收藏（没有就返回空 dict）。"""
    k = key_for(platform_or_key, pl_id) if pl_id else str(platform_or_key or "")
    if not k:
        return {}
    with _lock:
        try:
            _load_locked()
            for x in _state["lists"]:
                if x.get("key") == k:
                    return dict(x)
        except Exception:  # noqa: BLE001
            pass
    return {}


def save(platform, pl_id, name, songs, cover="", author="", desc="") -> bool:
    """收藏 / 更新一个歌单。同键已存在则**整份覆盖**（歌单内容可能变过），顺序不变。"""
    k = key_for(platform, pl_id)
    if not k:
        return False
    norm = []
    for s in (songs or []):
        if not isinstance(s, dict):
            continue
        norm.append(_song_item_from(s, s.get("platform") or platform))
    item = {
        "key": k,
        "platform": str(platform or ""),
        "id": str(pl_id or ""),
        "name": str(name or ""),
        "cover": str(cover or ""),
        "author": str(author or ""),
        "desc": str(desc or ""),
        "song_count": len(norm),
        "songs": norm,
        "ts": time.time(),
    }
    with _lock:
        try:
            _load_locked()
            for i, x in enumerate(_state["lists"]):
                if x.get("key") == k:
                    _state["lists"][i] = item
                    return _save_locked()
            if len(_state["lists"]) >= MAX_LISTS:
                return False                  # 满了：拒绝新增，不淘汰旧的
            _state["lists"].append(item)
            return _save_locked()
        except Exception:  # noqa: BLE001
            return False


def remove(platform_or_key, pl_id="") -> bool:
    """取消收藏（删掉整份歌单收藏）。"""
    k = key_for(platform_or_key, pl_id) if pl_id else str(platform_or_key or "")
    if not k:
        return False
    with _lock:
        try:
            _load_locked()
            old = len(_state["lists"])
            _state["lists"] = [x for x in _state["lists"] if x.get("key") != k]
            if len(_state["lists"]) == old:
                return False
            _save_locked()
            return True
        except Exception:  # noqa: BLE001
            return False


def clear() -> None:
    with _lock:
        global _state
        _state = {"version": _VERSION, "lists": []}
        _save_locked()
