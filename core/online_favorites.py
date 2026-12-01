# -*- coding: utf-8 -*-
r"""在线音乐**收藏**（§2026-09-23 用户提出）。

用户诉求：
> 在线列表增加"收藏"功能（此列表保存在线链接，点击播放，主窗口的循环模式对此列表生效。）

存的是**在线歌曲的身份**（平台 + 歌曲 id + 曲名/歌手等展示信息），不是直链 ——
直链会过期（见 `lx_url_cache` 的说明），存了也没用；真正要"提前缓存链接"的那件事
由播放侧做（`ui_online_music` 里提前调 `resolve_url`，结果自然落进 URL 缓存）。

落盘：`AV_PERSIST_DIR/online_favorites.json`
  · `items`：**有序**列表，每项 `{key, platform, id, name, artist, album,
    duration, quality, album_id, ts}`；顺序就是用户收藏的先后（也是"顺序播放"的顺序）。

与其他几个存储模块的**有意差异**（这不是缓存，是用户数据）：
  · **不做自动淘汰**：`lx_audio_cache` 那样"启动 N 次后清理"对收藏是不可接受的
    （用户不会想到自己收藏的歌会自己消失）。所以只设一个**很高的**上限兜底，
    到顶就**拒绝新增并如实返回 False**（宁可加不进去，也绝不悄悄丢掉旧的）。
  · **没有环境变量开关**：能"关掉"用户数据的开关只会变成"数据莫名不见"的隐患。
  · 其余约定照旧：路径惰性求值（测试能改 `AV_PERSIST_DIR`）、RLock、
    原子写（`.tmp` + `os.replace`）、不依赖 Qt。
"""
import json
import os
import threading
import time

try:
    import config  # 应用内 core/ 在 sys.path
except ImportError:  # pragma: no cover
    from core import config  # 独立脚本/probe 仅加根目录

_FILENAME = "online_favorites.json"
MAX_ITEMS = 2000                     # 上限兜底（到顶拒绝新增，不淘汰旧的）
_VERSION = 1

_lock = threading.RLock()
_state = None                        # {"version", "items": [...]}


def _index_path() -> str:
    """索引文件路径。**每次现算** —— 测试会把 `config.AV_PERSIST_DIR` 改到临时目录。"""
    return os.path.join(config.AV_PERSIST_DIR, _FILENAME)


def key_for(platform, song_id) -> str:
    """歌曲身份键：`平台:id`。与 `lx_url_cache` / `lx_audio_cache` 的键口径一致。"""
    p = str(platform or "").strip()
    s = str(song_id or "").strip()
    return f"{p}:{s}" if (p and s) else ""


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
        os.replace(tmp, p)            # 原子：最坏也退回上一次的完整收藏
        return True
    except Exception:  # noqa: BLE001
        return False


def _item_from(song, platform) -> dict:
    """把"搜索结果字典"整理成收藏条目（只留展示与再次解析需要的字段）。"""
    s = song or {}
    # §2026-11-09（用户第 6 条）：收藏仓也收**本地文件**（平台记 "local"，id 就是路径）——
    # 于是「我的收藏」「当前列表」「自定义列表」都能放在线 + 本地混合的条目。
    local = str(s.get("__local__") or "")
    if local:
        return {
            "key": key_for("local", local),
            "platform": "local",
            "id": local,
            "local": local,
            "name": s.get("name") or os.path.basename(local),
            "artist": s.get("artist") or "",
            "album": "",
            "duration": s.get("duration") or 0,
            "quality": "",
            "album_id": None,
            "cover": "",
            "ts": time.time(),
        }
    extra = s.get("extra") or {}
    qs = s.get("qualitys") or []
    return {
        "key": key_for(platform, s.get("id")),
        "platform": str(platform or ""),
        "id": str(s.get("id") or ""),
        "name": s.get("name") or "",
        "artist": s.get("artist") or "",
        "album": s.get("album") or "",
        "duration": s.get("duration") or 0,
        "quality": (qs[0] if qs else "") or "",
        "album_id": extra.get("album_id"),
        # §2026-09-23（用户第 2 条："收藏列表的歌曲封面不跟随歌曲变化"）：
        # **必须把搜索结果自带的 `cover` 一起存下来**。原因是封面的"平台原生"这条路
        # 只认三样东西：`cover`（直用）、`tx` 的 albummid、`wy` 的歌曲详情接口 ——
        # 而酷狗(kg)的封面**只存在于搜索结果里**（`search.js::kgCover` 从
        # `trans_param.union_cover` 模板拼出来的那个 480 图），平台原生那条分支
        # （`coverUrl`）对 kg 直接返回空。以前收藏条目不存 cover，于是：
        # 从搜索页播放 → 有封面；从收藏页播放同一首 → `cover` 为空 → 只能退回音源取图
        # （音源常给通用图或空）→ 看起来就是"收藏里的封面不跟着歌曲变"。
        # `to_song()` 会把这一项原样带回去，收藏页播放就与搜索页完全一致了。
        "cover": s.get("cover") or "",
        "ts": time.time(),
    }


# §8.189：把 `_item_from` 公开一个名字 —— 在线音乐**播放历史**（`core/play_history.py`）
# 借用同一套字段整理，两处各写一份迟早走形（历史页的行控件与播放链路与收藏是同一条）。
item_from = _item_from


# ---------------------------------------------------------------- 对外
def all_items() -> list:
    """全部收藏（**有序**，按收藏先后）。返回深拷贝，调用方随便改。"""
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
    """已收藏的键集合（UI 用来点亮每首歌的收藏按钮）"""
    return {i.get("key") for i in all_items() if i.get("key")}


def has(platform, song_id) -> bool:
    k = key_for(platform, song_id)
    if not k:
        return False
    with _lock:
        try:
            _load_locked()
            return any(i.get("key") == k for i in _state["items"])
        except Exception:  # noqa: BLE001
            return False


def add(song, platform) -> bool:
    """收藏一首歌。返回是否**新增成功**（已在收藏里也算成功，不重复添加）。

    到上限（`MAX_ITEMS`）时返回 False 且**不动已有数据**。
    """
    it = _item_from(song, platform)
    if not it["key"]:
        return False
    with _lock:
        try:
            _load_locked()
            if any(x.get("key") == it["key"] for x in _state["items"]):
                return True                       # 已经在里面：幂等
            if len(_state["items"]) >= MAX_ITEMS:
                return False                      # 满了：拒绝新增，不淘汰旧的
            _state["items"].append(it)
            return _save_locked()
        except Exception:  # noqa: BLE001
            return False


def remove(platform_or_key, song_id="") -> bool:
    """取消收藏。两种调用方式：`remove(platform, id)` 或 `remove("平台:id")`。"""
    k = key_for(platform_or_key, song_id) if song_id else str(platform_or_key or "")
    if not k:
        return False
    with _lock:
        try:
            _load_locked()
            old = len(_state["items"])
            _state["items"] = [i for i in _state["items"] if i.get("key") != k]
            if len(_state["items"]) == old:
                return False                      # 本来就没收藏
            _save_locked()
            return True
        except Exception:  # noqa: BLE001
            return False


def move(rows, dst) -> bool:
    """拖动排序（§8.199 用户："收藏列表项应能拖拽顺序"）。

    `rows` 是**拖动前**的 0 基下标（多选拖时多个，按升序整块搬）；
    `dst` 是**把这些条目拿出去之后**的目标下标（与 `ui_reorder_list` 的落点约定一致）。

    顺序就是"收藏先后"，也正是顺序播放/自动续播的顺序 —— 所以改完**立刻落盘**，
    不做防抖（用户可能是"拖完就关程序"，丢了顺序比多写几次文件更难接受）。
    """
    with _lock:
        try:
            _load_locked()
            items = _state["items"]
            n = len(items)
            idx = sorted({int(r) for r in (rows or []) if 0 <= int(r) < n})
            if not idx or len(idx) == n:
                return False
            d = max(0, min(int(dst), n - len(idx)))
            if idx == list(range(idx[0], idx[0] + len(idx))) and d == idx[0]:
                return False              # 原地放回：不写盘
            drop = set(idx)
            moved = [items[i] for i in idx]
            rest = [it for i, it in enumerate(items) if i not in drop]
            rest[d:d] = moved
            _state["items"] = rest
            return _save_locked()
        except Exception:  # noqa: BLE001
            return False


def toggle(song, platform) -> bool:
    """收藏 ⇄ 取消收藏。返回**操作后是否处于"已收藏"**状态（UI 据此点亮按钮）。"""
    s = song or {}
    p = "local" if s.get("__local__") else platform
    sid = s.get("__local__") if s.get("__local__") else s.get("id")
    if has(p, sid):
        remove(p, sid)
        return False
    return add(s, p)


def set_duration(key, ms) -> bool:
    """补写某条收藏的**时长**（毫秒）。返回是否真的改了。

    §2026-09-23（第 5 轮，用户第 8 条："收藏的歌曲不能显示时长，加入的时候时长信息
    也应保留"）：`add()` 从一开始就存 `duration`，但**老条目**可能是在"该平台搜索取不到
    时长"那段时间入库的（`duration=0`），那种条目在收藏页永远显示 `--:--`。
    界面上再听到这首歌时引擎会报出真实时长，用它把 0 补上（只补 0/空，不覆盖已有值）。

    不联网、不猜：拿不到时长就不写。
    """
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
                        return False          # 已有真实时长，不动
                    it["duration"] = n
                    return _save_locked()
            return False
        except Exception:  # noqa: BLE001
            return False


def clear() -> int:
    """清空收藏（返回清掉的条数）"""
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
    """收藏条目 → `_on_play` 需要的那种"歌曲字典"。

    为什么要转：`OnlineMusicDialog._on_play` 收的是**搜索结果字典**
    （要 `id / name / qualitys / extra.album_id`）。收藏里存的是整理过的字段，
    播放时转回去，才能复用同一条取址/换源/缓存链路，而不另写一套。
    """
    it = item or {}
    q = it.get("quality") or ""
    out = {
        "platform": it.get("platform") or "",
        "id": it.get("id") or "",
        "name": it.get("name") or "",
        "artist": it.get("artist") or "",
        "album": it.get("album") or "",
        "duration": it.get("duration") or 0,
        "qualitys": ([q] if q else []),
        # §2026-09-23（用户第 2 条）：把收藏时存下的封面地址带回去 —— 见 `_item_from` 的说明。
        # 没有它，酷狗这类"封面只存在于搜索结果里"的平台从收藏页播放时就没有封面。
        "cover": it.get("cover") or "",
        "extra": {"album_id": it.get("album_id")} if it.get("album_id") else {},
    }
    # 本地收藏：把路径带回去，`_on_play` / 会话续播据此走本地播放而不是在线取址
    if it.get("local") or it.get("platform") == "local":
        out["__local__"] = it.get("local") or it.get("id") or ""
    return out
