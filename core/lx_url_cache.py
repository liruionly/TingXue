# -*- coding: utf-8 -*-
"""在线音乐 URL 缓存（§2026-09-19，对齐洛雪 dbService/modules/music_url 的设计）

背景（对照洛雪源码 `lx-music-desktop/src/main/worker/dbService/modules/music_url/`）：
洛雪把**解析成功的歌曲 URL 持久化**到 SQLite（key = 歌曲 id + 音质，无过期时间），
`core/music/online.ts:getMusicUrl()` 第一步就查缓存，命中即 `return cachedUrl`，
**不发任何网络请求**；设置页还提供「歌曲 URL 数量 / 清理歌曲 URL 缓存」入口。
这正是"某个音源早已失效，但老洛雪里那首歌依旧秒开"的原因 —— 播的是当年缓存下来的
CDN 直链，根本没去连那个已死的音源。

本模块为 AVPlayer 的在线音乐补上同一层缓存：
- L1 内存 dict（进程内热路径，零 IO）
- L2 JSON 落盘（`AV_PERSIST_DIR/lx_url_cache.json`，跨进程/跨天可用，原子写）
- key = `platform:id:quality`；value = `{url, viaSource, quality, ts, hits}`
- **失效**：播放失败时 `invalidate()`（对齐洛雪 `isRefresh` 语义，下次强制重解析）
- 另记"每平台最近成功的音源"`preferred`，供重解析时优先命中（省掉从慢源开始试）
- 容量上限 `_MAX_ENTRIES`，超出按最久未用（ts 最旧）淘汰，防止文件无限增长

线程安全：所有读写持模块级 RLock（UI 线程 + 取址工作线程都会访问）。
不依赖 Qt，可在任意线程调用。
"""
import json
import os
import threading
import time

try:
    import config  # 应用内 core/ 在 sys.path
except ImportError:
    from core import config  # 独立脚本/probe 仅加根目录

_PATH = os.path.join(config.AV_PERSIST_DIR, "lx_url_cache.json")
_MAX_ENTRIES = 500          # 条目上限（超出淘汰 ts 最旧者）
_DEFAULT_TTL_S = 0.0        # 0 = 永不过期（对齐洛雪）；>0 时按秒判定过期
# AUD-018：命中缓存只更新内存中的 ts/hits，落盘最多每 30 秒一次（退出前 `flush()` 兜底）。
# 原来每次命中都整份写 ~120KB，100 次命中近 1 秒磁盘 IO。
_SAVE_INTERVAL_S = 30.0

_lock = threading.RLock()
_mem = None                 # {key: {url, viaSource, quality, ts, hits}}
_pref = {}                  # {platform: {"source": name, "ts": ts}}
_dirty = False              # 有"只改了内存、还没落盘"的命中
_last_save = 0.0            # 上次成功落盘的时间戳（time.time()）


def _key(platform, song_id, quality):
    return f"{platform}:{song_id}:{quality or ''}"


def _num(v, default=0.0) -> float:
    """安全转 float（AUD-022）：手改缓存/旧版本的脏 `ts`、NaN、inf 一律回退默认值。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


def _clean_entry(v):
    """加载时清洗条目（AUD-022）：缺 url 或不是 dict 的直接丢弃；ts/hits 归一到数字。"""
    if not isinstance(v, dict) or not v.get("url"):
        return None
    out = dict(v)
    out["ts"] = _num(v.get("ts"))
    out["hits"] = int(_num(v.get("hits")))
    return out


def _load_locked():
    """懒加载磁盘缓存到内存（只做一次）。损坏/缺失时静默按空处理。"""
    global _mem, _pref
    if _mem is not None:
        return
    _mem, _pref = {}, {}
    try:
        with open(_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            ent = d.get("entries")
            if isinstance(ent, dict):
                for k, v in ent.items():
                    clean = _clean_entry(v)
                    if clean is not None:
                        _mem[k] = clean
            pr = d.get("preferred")
            if isinstance(pr, dict):
                _pref = {k: v for k, v in pr.items() if isinstance(v, dict)}
    except Exception:  # noqa: BLE001
        pass


def _save_locked():
    """原子写盘（.tmp + replace）；失败静默（缓存不可用不应影响播放）。"""
    global _dirty, _last_save
    try:
        d = os.path.dirname(_PATH)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = _PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "entries": _mem, "preferred": _pref},
                      f, ensure_ascii=False)
        os.replace(tmp, _PATH)
        _dirty = False
        _last_save = time.time()
    except Exception:  # noqa: BLE001
        pass


def _save_soon_locked():
    """命中缓存后的延迟落盘（AUD-018）：最多每 `_SAVE_INTERVAL_S` 秒整份写一次。"""
    global _dirty
    _dirty = True
    if time.time() - _last_save >= _SAVE_INTERVAL_S:
        _save_locked()


def flush():
    """退出前兜底：把节流期间只改在内存里的 ts/hits 写一次。"""
    with _lock:
        if _dirty:
            _save_locked()


def _evict_locked():
    """超出上限时淘汰 ts 最旧的条目（近似 LRU）。"""
    if len(_mem) <= _MAX_ENTRIES:
        return
    items = sorted(_mem.items(), key=lambda kv: _num(kv[1].get("ts")))
    for k, _v in items[:len(_mem) - _MAX_ENTRIES]:
        _mem.pop(k, None)


def get(platform, song_id, quality=None, ttl=None):
    """查缓存。命中返回条目 dict（含 url/viaSource/quality/fromCache=True），否则 None。"""
    if not platform or not song_id:
        return None
    k = _key(platform, song_id, quality)
    with _lock:
        _load_locked()
        e = _mem.get(k)
        if not e:
            return None
        _ttl = _DEFAULT_TTL_S if ttl is None else float(ttl)
        if _ttl > 0:
            ts = _num(e.get("ts"))
            if ts > 0 and (time.time() - ts) > _ttl:
                _mem.pop(k, None)
                _save_locked()
                return None
        # §2026-09-21 代码审查修复：命中要**刷新 ts**（`hits` 也累加）。原来只 `hits += 1`
        # 且不写盘 → `_evict_locked` 按 ts 淘汰就退化成"按**写入**时间淘汰"，
        # 文件头注释声称的 LRU 并不成立（常用的老条目反而先被淘汰），
        # `hits` 也在重启后归零。
        # AUD-018：ts/hits 只改内存，落盘改 30 秒节流（`_save_soon_locked`）——
        # 命中是热路径，不能每次写 100KB+。
        e["hits"] = int(_num(e.get("hits"))) + 1
        e["ts"] = time.time()
        _save_soon_locked()
        out = dict(e)
        out["fromCache"] = True
        return out


def put(platform, song_id, quality, url, via_source="", engine="", key_quality=None):
    """写入/覆盖缓存，并记录该平台最近成功的音源（preferred）。返回 True=已写入。

    `quality`      —— **服务端实际返回**的音质（存进条目，供展示/诊断）。
    `key_quality`  —— **请求时**用的音质（用作缓存键）；不传则与 `quality` 相同。

    §2026-09-21 代码审查修复：键必须与 `get()` / `invalidate()` 一致 —— 都用**请求音质**。
    原来 `resolve_url` 是"读用请求音质、写用服务端实际音质"，一旦两者不同
    （请求 flac 被回退成 320k，或请求时 quality 为空），键就对不上：
      · 缓存**永远不命中** → 每次播放都重新联网解析；
      · `invalidate_url_cache` 也删不掉那条坏链 → "换源"实际上换不动。
    """
    if not platform or not song_id or not url:
        return False
    k = _key(platform, song_id, quality if key_quality is None else key_quality)
    now = time.time()
    with _lock:
        _load_locked()
        _mem[k] = {"url": url, "viaSource": via_source or "", "engine": engine or "",
                   "quality": quality or "", "ts": now,
                   "hits": int(_num((_mem.get(k) or {}).get("hits")))}
        if via_source:
            _pref[platform] = {"source": via_source, "ts": now}
        _evict_locked()
        _save_locked()
    return True


def invalidate(platform, song_id, quality=None):
    """删除指定条目（播放失败时调用；对齐洛雪 isRefresh 语义）。返回 True=确有删除。"""
    if not platform or not song_id:
        return False
    k = _key(platform, song_id, quality)
    with _lock:
        _load_locked()
        entry = _mem.pop(k, None)          # 需保留条目内容：下面要读它的 viaSource
        hit = entry is not None
        # 该音源刚失败 → 撤销它的 preferred 身份，避免重解析又优先撞上它
        pref = _pref.get(platform) or {}
        if hit and pref.get("source") and pref.get("source") == (entry.get("viaSource") or ""):
            _pref.pop(platform, None)
        if hit:
            _save_locked()
    return hit


def invalidate_song(platform, song_id):
    """删掉这首歌**所有音质**的直链缓存（§8.188 右键「重新缓存」用）。返回删除条目数。

    `invalidate()` 的键里**含音质**（`平台:id:音质`），一次只能删一个音质；而用户点
    「重新缓存」时未必知道当初那份坏链是按哪个音质解析的（点播取 `qualitys[0]`，
    下载可能选了别的）—— 所以这里按 `平台:id:` **前缀整首清掉**。
    与 `invalidate()` 同款：顺带撤销"该音源 preferred"身份，免得重解析又优先撞上坏源。
    """
    if not platform or not song_id:
        return 0
    pre = f"{platform}:{song_id}:"
    with _lock:
        _load_locked()
        keys = [k for k in list(_mem.keys()) if k.startswith(pre)]
        for k in keys:
            entry = _mem.pop(k, None)
            pref = _pref.get(platform) or {}
            if (isinstance(entry, dict) and pref.get("source")
                    and pref.get("source") == (entry.get("viaSource") or "")):
                _pref.pop(platform, None)
        if keys:
            _save_locked()
    return len(keys)


def preferred_source(platform):
    """该平台最近一次成功解析所用的音源名（无则空串）。"""
    if not platform:
        return ""
    with _lock:
        _load_locked()
        return str((_pref.get(platform) or {}).get("source") or "")


def clear():
    """清空全部缓存（供"清理歌曲 URL 缓存"入口）。返回删除条目数。"""
    with _lock:
        _load_locked()
        n = len(_mem)
        _mem.clear()
        _pref.clear()
        _save_locked()
    return n


def stats():
    """诊断用：{count, path, preferred}"""
    with _lock:
        _load_locked()
        return {"count": len(_mem), "path": _PATH,
                "preferred": {k: v.get("source") for k, v in _pref.items()}}
