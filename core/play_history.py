# -*- coding: utf-8 -*-
r"""§8.189 在线音乐**播放历史**（用户 2026-09-29 提出）。

用户诉求：
> 增加"历史"选项卡，放在"收藏"的右侧，保存播放过的在线歌曲列表，100首，
> 同样有时长显示、收藏、加入列表和下载按钮。

存什么：与收藏同一套"在线歌曲身份"（平台 + 歌曲 id + 曲名/歌手/时长/封面…），条目形状
**直接借用** `online_favorites.item_from` / `to_song` —— 这样「历史」页的行控件与播放链路
与收藏完全一致，不必各写一份。

与收藏的**有意差异**（收藏是"用户资产"，历史是"滚动日志"）：
  · 顺序：**最新在前**；重复播放同一首**移到最前**（用户拍板"重播置顶"）。
  · 上限：`MAX_ITEMS = 1000`，**满了淘汰最旧的**（收藏是"到顶拒绝新增"，因为它不该悄悄
    丢用户数据；历史本来就是个日志，丢最旧的正是它该有的行为）。
    **列表只显示最近 `UI_LIMIT = 100` 条**（2026-11-17 用户口径：保留更多数据供
    猜你喜欢画画像，但历史页不用拉成一长条）。
  · **不参与"按列表续播"**：双击历史里的歌 = 播这一首、**播完即停**（同搜索结果）。
    理由：历史会边播边重排（重播置顶），若同时续播，"下一首"会随着重排在列表里乱走。

落盘：`AV_PERSIST_DIR/online_history.json`
  · `items`：**有序**列表，`items[0]` 是最新播的那首。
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
    import online_favorites as _fav      # 借用条目形状（见文件头）
except ImportError:  # pragma: no cover
    from core import online_favorites as _fav

_FILENAME = "online_history.json"
MAX_ITEMS = 1000                     # 数据上限：保留最近 1000 首（画像用）
UI_LIMIT = 100                       # 历史页只显示最近 100 条
_VERSION = 1

_lock = threading.RLock()
_state = None                        # {"version", "items": [...]}


def _index_path() -> str:
    """索引文件路径。**每次现算** —— 测试会把 `config.AV_PERSIST_DIR` 改到临时目录。"""
    return os.path.join(config.AV_PERSIST_DIR, _FILENAME)


def key_for(platform, song_id) -> str:
    """歌曲身份键：`平台:id`（与收藏 / `lx_url_cache` / `lx_audio_cache` 同口径）。"""
    return _fav.key_for(platform, song_id)


def _load_locked():
    global _state
    if _state is not None:
        return _state
    _state = {"version": _VERSION, "items": []}
    try:
        with open(_index_path(), "r", encoding="utf-8") as f:
            got = json.load(f)
        if isinstance(got, dict) and isinstance(got.get("items"), list):
            items = [i for i in got["items"] if isinstance(i, dict) and i.get("key")]
            _state = {"version": got.get("version", _VERSION), "items": items}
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
        os.replace(tmp, p)            # 原子写
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- 对外
def all_items() -> list:
    """全部历史（**最新在前**）。返回深拷贝，调用方随便改。"""
    with _lock:
        try:
            _load_locked()
            return [dict(i) for i in _state["items"]]
        except Exception:  # noqa: BLE001
            return []


def count() -> int:
    with _lock:
        try:
            _load_locked()
            return len(_state["items"])
        except Exception:  # noqa: BLE001
            return 0


def keys() -> set:
    """历史里的键集合（`平台:id`）"""
    return {i.get("key") for i in all_items() if i.get("key")}


def add(song, platform) -> bool:
    """记一次播放。**最新在前**；同一首**移到最前**（重播置顶）；超出 `MAX_ITEMS` 淘汰最旧的。

    返回是否写入成功（拿不到"平台:id"时返回 False，不写）。
    重播同一首时，新条目缺的字段用旧条目的补上（比如这次的歌曲字典没带 `cover`，
    就别把上次存下来的封面抹掉）。
    """
    it = _fav.item_from(song, platform)
    if not it.get("key"):
        return False
    with _lock:
        try:
            _load_locked()
            items = _state["items"]
            old = None
            for i, x in enumerate(items):
                if x.get("key") == it["key"]:
                    old = items.pop(i)
                    break
            if isinstance(old, dict):
                for k, v in old.items():
                    if not it.get(k):
                        it[k] = v
            items.insert(0, it)
            if len(items) > MAX_ITEMS:
                del items[MAX_ITEMS:]          # 满了淘汰最旧的（列表尾部）
            return _save_locked()
        except Exception:  # noqa: BLE001
            return False


def remove(platform_or_key, song_id="") -> bool:
    """删一条历史。两种调用方式：`remove(platform, id)` 或 `remove("平台:id")`。"""
    k = key_for(platform_or_key, song_id) if song_id else str(platform_or_key or "")
    if not k:
        return False
    with _lock:
        try:
            _load_locked()
            old = len(_state["items"])
            _state["items"] = [i for i in _state["items"] if i.get("key") != k]
            if len(_state["items"]) == old:
                return False
            _save_locked()
            return True
        except Exception:  # noqa: BLE001
            return False


def set_duration(key, ms) -> bool:
    """补写某条历史的**时长**（毫秒）。只补 0/空，不覆盖已有值（与收藏同款）。"""
    k = str(key or "")
    n = int(ms or 0)
    if not k or n <= 0:
        return False
    with _lock:
        try:
            _load_locked()
            for it in _state["items"]:
                if it.get("key") == k:
                    if int(it.get("duration") or 0) > 0:
                        return False
                    it["duration"] = n
                    return _save_locked()
            return False
        except Exception:  # noqa: BLE001
            return False


def mark_listened(key, ms, liked=False) -> bool:
    """记录这首歌**实际听了多久**（毫秒）；`liked=True` 表示达到"喜欢"阈值。

    2026-11-17（用户）：播放不足 30 秒不写历史；达到 30 秒写历史；
    达到 90 秒在条目上打 `liked` 标记（给「猜你喜欢」画像当强偏好用）。
    只在跨过阈值时调用，不会每个 tick 都落盘。
    """
    k = str(key or "")
    n = max(0, int(ms or 0))
    if not k:
        return False
    with _lock:
        try:
            _load_locked()
            for it in _state["items"]:
                if it.get("key") != k:
                    continue
                changed = False
                if n > int(it.get("listened_ms") or 0):
                    it["listened_ms"] = n
                    changed = True
                if liked and not it.get("liked"):
                    it["liked"] = True
                    changed = True
                return _save_locked() if changed else False
            return False
        except Exception:  # noqa: BLE001
            return False


def clear() -> int:
    """清空历史（返回清掉的条数）"""
    with _lock:
        try:
            _load_locked()
            n = len(_state["items"])
            _state["items"] = []
            if n:
                _save_locked()
            return n
        except Exception:  # noqa: BLE001
            return 0


def to_song(item) -> dict:
    """历史条目 → `_on_play` 认的"歌曲字典"（与收藏同一条转换，见 `online_favorites.to_song`）"""
    return _fav.to_song(item)
