# -*- coding: utf-8 -*-
"""在线音乐「本地音频缓存」（§项 I）——播放成功后整首落盘，下次零网络秒播。

**用户诉求**：直链会过期、音源会限流，"解析成功却播不了/要换源"很烦；既然已经播成功
一次，就把整首歌存下来，下次直接播本地文件。保留策略：**3 次启动软件后清除**。

与 `lx_url_cache.py`（存"地址"）的分工：
  · lx_url_cache  ：`歌曲 → 直链 URL`，命中可省一次解析，但直链仍可能到期/被限流；
  · lx_audio_cache：`歌曲 → 本地音频文件`，命中则**完全不碰网络**（不受直链过期/音源限流影响）。
两者互补：先看文件缓存 → 再看 URL 缓存 → 最后才解析。

设计要点
- 落盘位置：`AV_PERSIST_DIR/lx_audio_cache/`，索引 `AV_PERSIST_DIR/lx_audio_cache.json`
- 键：`platform:id`（不把音质放进键：本软件固定用 `qualitys[0]`，音质只作为条目的展示信息；
  这样即使音源换了音质顺序，缓存依然命中）
- 保留策略：**沿用转码缓存同一套设置** `config.cache_retention_launches()`（默认 3）
  与 `cache_retention_days()`（默认 3 天），所以"3 次启动后清除"就是默认行为，且用户可在
  既有缓存设置里调整；元数据里记 `launches`（写入时的启动次数），启动时对比当前次数清理。
  （与 `core/video_preprocess.cleanup_expired_caches` 的策略保持一致，避免两套语义。）
- 容量兜底：条目数与总字节双上限，超出按 ts 最旧淘汰（防止无限涨盘）
- 可关闭：环境变量 `AV_LX_AUDIO_CACHE=0`
- 线程安全：RLock；索引原子写（`.tmp` + replace）
- 不依赖 Qt，可在任意线程调用

§项 P（2026-09-21）歌词索引
--------------------------
原先歌词能不能被"按曲名反查"（`lyric_for_title`）**完全依赖音频缓存条目**：歌词是跟着
"整首缓存"一起落盘的，而整首音频有几 MB、要等几秒（失败就永远没有）。用户反馈
"在线音乐没有歌词"，要的是**播放时顺手把歌词也存下来**（歌词才几 KB，不该排在音频后面）。

所以索引里多了一张 `lyrics` 表：`曲名 → {file, ts}`，在歌词**一落盘就登记**，
不要求音频已存在。于是：

  · 歌词可以在**起播后立刻**（独立线程、并行于整首缓存）取回来并存到"该歌曲将来要用的
    那个缓存文件名旁边"（路径由 `target_path` 决定，是确定性的）；
  · 播放中就能按曲名反查显示，不必等整首下完、也不必等下次点播；
  · 音频后来真的缓存成功时，`put()` 会按"同名"规则把它认领为条目的歌词。

代价是可能出现"有 .lrc 但音频最终没缓存成"的孤儿文件 → 启动时随其它清理一起扫掉（见
`ensure_launch`）。歌词只有几 KB，不计入容量上限。
"""
import json
import os
import shutil
import threading
import time
from datetime import datetime

try:
    import config  # 应用内 core/ 在 sys.path
except ImportError:
    from core import config  # 独立脚本/probe 仅加根目录

_DIR = os.path.join(config.AV_PERSIST_DIR, "lx_audio_cache")
_INDEX = os.path.join(config.AV_PERSIST_DIR, "lx_audio_cache.json")

_MAX_ENTRIES = 300                       # 条目上限
_MAX_BYTES = 2 * 1024 * 1024 * 1024      # 总字节上限 2GB
_EXT_BY_QUALITY = {"flac": ".flac", "flac24bit": ".flac", "320k": ".mp3", "128k": ".mp3"}
# 实测教训：音源声明的音质（如 128k）**不等于容器格式**——同一首 128k 有的源给 .mp3、
# 有的给 .ogg。所以优先按直链真实后缀决定落盘扩展名，避免"ogg 内容存成 .mp3"这种混淆。
_KNOWN_EXT = (".mp3", ".ogg", ".flac", ".m4a", ".aac", ".wav", ".opus", ".wma")

_lock = threading.RLock()
_state = None                            # {"launches": int, "entries": {key: {...}},
                                         #  "lyrics": {曲名: {"file": lrc, "ts": float}}}


def enabled() -> bool:
    """是否启用本地音频缓存（AV_LX_AUDIO_CACHE=0 可关闭）"""
    return os.environ.get("AV_LX_AUDIO_CACHE", "1") != "0"


def _key(platform, song_id):
    return f"{platform}:{song_id}"


# ---------------------------------------------------------------- §8.115 收藏联动
#
# 用户（2026-09-23）："收藏列表的文件缓存永久保存，在线音乐列表的缓存按现有策略实施
# （3天或3次启动未使用），退出软件时检查收藏列表文件名单，不在收藏列表中的缓存删除
# （包括音乐、歌词、封面）"。
#
# 随后用户把口径收敛成**一条规则 + 一条豁免**（详见开发维护文档 §8.115）：
#   · 规则：条目**过期**就删（判据 `_is_expired`，启动与退出共用）；
#   · 豁免：收藏条目的键在 `fav_keys` 里 → **永不过期**（淘汰/容量兜底都跳过）。
# 对应两处落地：
#   ① `ensure_launch()`（启动）—— 到期条目清掉，收藏跳过；
#   ② `sweep_expired()`（退出）—— 同源判据再评估一次，顺带收孤儿残骸。
# ⚠ 封面记忆（`cover_memory`）**不在这里清**：它是用户手动挑的数据、比音频缓存活得久。
# 键口径与 `_key` 完全一致（都是 `平台:id`），所以两边的键能直接比。
#
# 为什么用"运行时查收藏名单"而不是给条目落一个"免疫标记"字段：标记要跟着收藏的增删改
# 同步（收藏/取消/清空/换机器导入），漏一处就静默出错；查名单只有一个数据源。


def _fav_module():
    """取到 UI 用的那一份 `online_favorites`（双路导入取同一份，见其它模块的同类处理）"""
    try:
        import online_favorites as m      # 应用内 core/ 在 sys.path
        return m
    except ImportError:  # pragma: no cover
        from core import online_favorites as m
        return m


def favorites_snapshot():
    """`(是否读到, 收藏键集合)`。

    §8.115：**读不到收藏数据时 `ok=False`** —— 调用方必须因此**放弃破坏性清理**。
    宁可这轮不清理（缓存多留一轮，下次启动照旧按策略淘汰），也绝不误删用户收藏的缓存。
    """
    try:
        m = _fav_module()
        return True, set(m.keys() or set())
    except Exception:  # noqa: BLE001
        return False, set()


def keep_favorites() -> bool:
    """§8.115 功能开关：设置项 `cache_keep_favorites`（默认开）+ 环境变量兜底。

    `AV_LX_CACHE_FAV=0` 可强制关闭（测试/排障用，与 `AV_LX_AUDIO_CACHE` 同一套路）。
    """
    if os.environ.get("AV_LX_CACHE_FAV", "1") == "0":
        return False
    try:
        return bool(config.cache_keep_favorites())
    except Exception:  # noqa: BLE001
        return True


def _caps_protect():
    """容量兜底要豁免的键 + **这轮允不允许淘汰**：`(protect, allow)`。

    `allow=False` 只在"功能开着、却读不到收藏数据"时出现 —— 这时**不敢淘汰**
    （淘汰可能删掉收藏的缓存），宁可先让它超限，下次启动再收拾。
    """
    if not keep_favorites():
        return set(), True
    ok, keys = favorites_snapshot()
    if not ok:
        return set(), False
    return keys, True


def _load_locked():
    global _state
    if _state is not None:
        return
    _state = {"launches": 0, "entries": {}, "lyrics": {}}
    try:
        with open(_INDEX, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            # AUD-020：`launches` 脏值（非数字字符串等）不能把整份索引带崩 —— 安全转换并限范围。
            try:
                launches = int(d.get("launches") or 0)
            except (TypeError, ValueError, OverflowError):
                launches = 0
            _state["launches"] = max(0, min(launches, 10 ** 9))
            # entries / lyrics 各自独立解析：一段脏数据只跳过该段，不影响另一段。
            try:
                ent = d.get("entries")
                if isinstance(ent, dict):
                    _state["entries"] = {k: v for k, v in ent.items()
                                         if isinstance(v, dict) and v.get("file")}
            except Exception:  # noqa: BLE001
                pass
            try:
                lyr = d.get("lyrics")
                if isinstance(lyr, dict):
                    # §项 P：曲名 → 歌词文件。脏数据一律跳过（缺 file 的没法用）
                    _state["lyrics"] = {str(k): v for k, v in lyr.items()
                                        if isinstance(v, dict) and v.get("file")}
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass


def _save_locked():
    try:
        os.makedirs(os.path.dirname(_INDEX), exist_ok=True)
        tmp = _INDEX + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _INDEX)
    except Exception:  # noqa: BLE001
        pass


def _file_ok(path) -> bool:
    try:
        return bool(path) and os.path.isfile(path) and os.path.getsize(path) > 0
    except Exception:  # noqa: BLE001
        return False


def lyric_path_for(file_path) -> str:
    """与缓存音频**同名**的歌词路径（`kw_123.mp3` → `kw_123.lrc`）。

    与 `lx_bridge.lyric_path_for` 同一规则（改扩展名），故两条路径（下载目录 / 缓存目录）
    产出的歌词都能被"同名找歌词"的字幕功能直接命中。
    """
    base = os.path.splitext(file_path or "")[0]
    return base + ".lrc" if base else ""


def put_lyric(platform, song_id, title, lrc_path) -> bool:
    """§项 P：登记"某曲名对应的歌词文件"，**不要求音频已缓存**。

    为什么要单独一张表：歌词是几 KB、几秒内就能取到，而整首音频有几 MB、要等更久
    （甚至失败）。原先只有"音频缓存条目"能反查歌词，于是播放中一直是"暂无歌词"。
    现在歌词一落盘就登记，播放中即可按曲名反查显示。

    返回值只表示"登记成功"；脏参数（空曲名/空路径/文件不存在）一律返回 False 不动索引。
    """
    if not title or not lrc_path:
        return False
    if not _file_ok(lrc_path):
        return False
    with _lock:
        try:
            _load_locked()
            _state.setdefault("lyrics", {})[str(title)] = {
                "file": lrc_path, "ts": time.time(),
                "platform": platform or "", "id": song_id or ""}
            _save_locked()
            return True
        except Exception:  # noqa: BLE001
            return False


def _sweep_orphan_lyrics_locked():
    """§项 P：清掉"没人认领"的 .lrc。

    两种孤儿：① `lyrics` 表里指向的文件已不在；② 缓存目录里的 .lrc，既不是某条音频条目的
    歌词、也不在 `lyrics` 表里 —— 典型来源是"歌词取到了但整首音频最终没缓存成"。
    歌词虽小，也不该越攒越多（与音频条目一样按"文件不在就清"的原则处理）。
    """
    try:
        lyrics = _state.get("lyrics") or {}
        for t in [t for t, v in lyrics.items() if not _file_ok(v.get("file"))]:
            lyrics.pop(t, None)
        owned = set()
        for v in _state["entries"].values():
            for p in (v.get("lyric"), lyric_path_for(v.get("file"))):
                if p:
                    owned.add(os.path.normcase(os.path.abspath(p)))
        for v in lyrics.values():
            owned.add(os.path.normcase(os.path.abspath(v.get("file") or "")))
        if not os.path.isdir(_DIR):
            return
        for fn in os.listdir(_DIR):
            if not fn.lower().endswith(".lrc"):
                continue
            p = os.path.join(_DIR, fn)
            if os.path.normcase(os.path.abspath(p)) in owned:
                continue
            try:
                os.remove(p)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass


def _retention_cfg():
    """当前的保留策略：`(保留启动次数, 保留天数)`；读不到就用默认 3/3。"""
    try:
        keep_launches = config.cache_retention_launches()
    except Exception:  # noqa: BLE001
        keep_launches = 3
    try:
        keep_days = config.cache_retention_days()
    except Exception:  # noqa: BLE001
        keep_days = 3
    return keep_launches, keep_days


def _is_expired(entry, cur, keep_launches, keep_days, today) -> bool:
    """**唯一的过期判据**（启动清理与退出清理共用，免得两条路各写一套而口径漂移）。

    · 启动次数差：用户口径是"3 次启动软件后清除"，即"写入于启动 N，则在启动 N+3 时清除"
      （可用窗口 = 启动 N/N+1/N+2 共 3 次）。注：`core/video_preprocess.cleanup_expired_caches`
      用的是 `>`（多留一次），这里刻意用 `>=` 以符合用户明确表述；两者共用同一个可配置次数。
    · 天数：按条目写入日期算，超过 `keep_days` 天即过期。

    两条是**或**关系（任一条命中即过期）。字段读不出来时**按过期处理**（宁可清掉，
    也不要留下一个永远不失效的僵尸条目）。
    """
    try:
        if (int(cur) - int((entry or {}).get("launches") or 0)) >= int(keep_launches):
            return True
    except Exception:  # noqa: BLE001
        return True
    try:
        created = datetime.strptime(str((entry or {}).get("created") or ""),
                                    "%Y-%m-%d").date()
        if (today - created).days > int(keep_days):
            return True
    except Exception:  # noqa: BLE001
        pass                      # 日期缺失/坏掉 → 这条判据不成立（上面那条已经兜过）
    return False


def _sweep_stray_files_locked() -> int:
    """§8.115：删掉缓存目录里"没有任何条目指向"的音频/歌词残骸，返回删掉的文件数。

    与 `_sweep_orphan_lyrics_locked` 的分工：那个只管 `.lrc` 且**启动时**也跑；
    这个把**音频**残骸也一起收（退出清理时才有意义），并且**只碰认识的扩展名**
    （`_KNOWN_EXT` + `.lrc`）—— 用户在缓存目录里放的别的东西一律不动。

    ⚠ `owned` 必须**同时**收"音频条目"与 §项 P 的 `lyrics` 表（曲名 → 歌词）：后者的
    音频可能压根没缓存成功，只认音频条目会把这类**还在用的**歌词当成残骸删掉。
    """
    if not os.path.isdir(_DIR):
        return 0
    owned = set()
    for v in _state["entries"].values():
        for p in (v.get("file"), v.get("lyric"), lyric_path_for(v.get("file"))):
            if p:
                owned.add(os.path.normcase(os.path.abspath(p)))
    for v in (_state.get("lyrics") or {}).values():
        if isinstance(v, dict) and v.get("file"):
            owned.add(os.path.normcase(os.path.abspath(v["file"])))
    n = 0
    try:
        for fn in os.listdir(_DIR):
            ext = os.path.splitext(fn)[1].lower()
            if ext != ".lrc" and ext not in _KNOWN_EXT:
                continue
            p = os.path.join(_DIR, fn)
            if os.path.normcase(os.path.abspath(p)) in owned:
                continue
            try:
                os.remove(p)
                n += 1
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return n


def _drop_locked(key, entry, delete_file=True):
    """从索引移除条目（可同时删音频文件与同名 .lrc）；返回是否删掉了音频文件。

    §项 O：歌词与缓存音频**同名共存**，所以删音频必须连 .lrc 一起删——否则每次淘汰/清空
    都会在缓存目录里留下一堆无主的孤儿歌词（既不显示也永不回收）。
    """
    removed_file = False
    if delete_file and isinstance(entry, dict):
        audio = entry.get("file")
        # 音频 + 条目里记的歌词路径
        for p in (audio, entry.get("lyric")):
            if not p:
                continue
            try:
                if os.path.isfile(p):
                    os.remove(p)
                    if p == audio:
                        removed_file = True
            except Exception:  # noqa: BLE001
                pass
        # 兜底：旧条目没有 lyric 字段时，按"同名"规则再试一次
        lp = lyric_path_for(audio)
        if lp and lp != entry.get("lyric"):
            try:
                if os.path.isfile(lp):
                    os.remove(lp)
            except Exception:  # noqa: BLE001
                pass
    # §项 P：条目没了 → 指向这些歌词的"按曲名"映射也一并摘掉，
    # 否则 `lyric_for_title` 会一直返回一个已被删除（或将被回收）的路径。
    if isinstance(entry, dict):
        gone = {entry.get("lyric"), lyric_path_for(entry.get("file"))}
        gone.discard("")
        gone.discard(None)
        if gone:
            for t in [t for t, v in _state.get("lyrics", {}).items()
                      if v.get("file") in gone]:
                _state["lyrics"].pop(t, None)
    _state["entries"].pop(key, None)
    return removed_file


def _enforce_caps_locked(protect=None):
    """超出条目数/总字节上限 → 按 ts 最旧淘汰。

    `protect`：**豁免淘汰**的键集合（§8.115：收藏条目永久保存）。
    只有"受保护条目孤零零地超限"时才会带着超限收场 —— 那是对的：宁可撑破上限，
    也不能把用户收藏的缓存删掉。
    """
    entries = _state["entries"]
    protect = protect or set()
    # 先剔除"文件已不在"的僵尸条目（用户手动删目录等）。
    # AUD-019：这里必须**同样跳过收藏键** —— 与 `ensure_launch()` 主循环的注释口径一致；
    # 缓存放在移动盘/网络盘、盘暂时不可用时，不能因此把收藏条目的索引删掉。
    for k in [k for k, v in entries.items()
              if k not in protect and not _file_ok(v.get("file"))]:
        _drop_locked(k, entries[k], delete_file=False)
    if len(entries) <= _MAX_ENTRIES and _total_bytes_locked() <= _MAX_BYTES:
        return
    items = sorted(((k, v) for k, v in entries.items() if k not in protect),
                   key=lambda kv: float(kv[1].get("ts") or 0))
    total = _total_bytes_locked()
    for k, v in items:
        if len(entries) <= _MAX_ENTRIES and total <= _MAX_BYTES:
            break
        total -= int(v.get("bytes") or 0)
        _drop_locked(k, v)


def _total_bytes_locked() -> int:
    return sum(int(v.get("bytes") or 0) for v in _state["entries"].values())


# ------------------------------------------------------------------ 生命周期


def ensure_launch() -> dict:
    """**启动时调用一次**：启动次数 +1，并清理过期条目（启动次数/天数，沿用转码缓存设置）。

    §8.115：本功能开启时**收藏条目豁免淘汰**（永久保存）；此时若**读不到收藏数据**，
    则这一轮**完全不做破坏性清理**（宁可缓存多留一轮，也绝不误删收藏）。

    返回 {launches, removed, kept, bytes[, favorites, skipped]}，供启动日志用。
    异常一律吞掉——缓存清理绝不该影响启动。
    """
    if not enabled():
        return {"launches": 0, "removed": 0, "kept": 0, "bytes": 0, "disabled": True}
    keep_fav = keep_favorites()
    fav_ok, fav_keys = favorites_snapshot() if keep_fav else (True, set())
    if keep_fav and not fav_ok:
        with _lock:
            try:
                _load_locked()
                _state["launches"] = int(_state.get("launches") or 0) + 1
                _save_locked()
                return {"launches": _state["launches"], "removed": 0,
                        "kept": len(_state["entries"]), "bytes": _total_bytes_locked(),
                        "favorites": 0, "skipped": "favorites-unreadable"}
            except Exception:  # noqa: BLE001
                return {"launches": 0, "removed": 0, "kept": 0, "bytes": 0,
                        "skipped": "favorites-unreadable"}
    with _lock:
        try:
            _load_locked()
            _state["launches"] = int(_state.get("launches") or 0) + 1
            cur = _state["launches"]
            keep_launches, keep_days = _retention_cfg()
            today = datetime.now().date()
            removed = 0
            for k, v in list(_state["entries"].items()):
                if k in fav_keys:
                    # §8.115：收藏的缓存**永久保存** —— 不参与"启动次数/天数"淘汰，
                    # 连"文件已丢就清条目"也跳过（下次文件回来了条目还在）。
                    continue
                if _is_expired(v, cur, keep_launches, keep_days, today):
                    if _drop_locked(k, v):
                        removed += 1
                elif not _file_ok(v.get("file")):
                    _drop_locked(k, v, delete_file=False)   # 文件已丢 → 只清条目
            _enforce_caps_locked(protect=fav_keys)
            _sweep_orphan_lyrics_locked()      # §项 P：顺带清孤儿歌词
            _save_locked()
            return {"launches": cur, "removed": removed,
                    "kept": len(_state["entries"]), "bytes": _total_bytes_locked(),
                    "favorites": sum(1 for k in _state["entries"] if k in fav_keys)}
        except Exception:  # noqa: BLE001
            return {"launches": 0, "removed": 0, "kept": 0, "bytes": 0}


# ------------------------------------------------------------------ 读写


def entry_info(platform, song_id) -> dict:
    """该歌曲缓存条目的只读快照（`file` / `quality` / `lyric` / `title` / `bytes`）。

    §8.212（用户）：播放已经在用本地缓存、但重新取址"下载"却失败 —— 下载那条路需要
    拿到"缓存文件在哪、是什么音质"，才能直接把它另存到下载目录。与 `get()` 的区别：
    **不计数、不清理坏条目**（下载失败不能顺手把正在播的缓存删掉）。
    """
    if not enabled() or not platform or not song_id:
        return {}
    with _lock:
        try:
            _load_locked()
            e = _state["entries"].get(_key(platform, song_id))
            if not isinstance(e, dict) or not _file_ok(e.get("file")):
                return {}
            return {"file": e.get("file") or "",
                    "quality": e.get("quality") or "",
                    "lyric": e.get("lyric") or "",
                    "title": e.get("title") or "",
                    "bytes": int(e.get("bytes") or 0)}
        except Exception:  # noqa: BLE001
            return {}


def get(platform, song_id) -> str:
    """已缓存且文件存在 → 返回本地路径，否则 ''（零网络）"""
    if not enabled() or not platform or not song_id:
        return ""
    with _lock:
        try:
            _load_locked()
            e = _state["entries"].get(_key(platform, song_id))
            if not e:
                return ""
            p = e.get("file")
            if _file_ok(p):
                e["ts"] = time.time()          # 触摸：参与 LRU 淘汰
                e["hits"] = int(e.get("hits") or 0) + 1
                return p
            _drop_locked(_key(platform, song_id), e, delete_file=False)
            _save_locked()
            return ""
        except Exception:  # noqa: BLE001
            return ""


def _ext_from_url(url) -> str:
    """从直链路径取真实音频后缀（不认识的后缀返回空）"""
    try:
        from urllib.parse import urlparse
        name = (urlparse(url or "").path or "").rsplit("/", 1)[-1].lower()
        ext = os.path.splitext(name)[1]
        return ext if ext in _KNOWN_EXT else ""
    except Exception:  # noqa: BLE001
        return ""


def target_path(platform, song_id, quality="", url_hint="") -> str:
    """本缓存给该歌曲用的目标文件名（确定性，便于并发去重/覆盖）。

    扩展名优先取 `url_hint`（直链）的真实后缀，其次按音质映射（见 `_KNOWN_EXT` 注释）。
    """
    ext = _ext_from_url(url_hint) or _EXT_BY_QUALITY.get((quality or "").lower(), ".mp3")
    safe = "".join(ch for ch in f"{platform}_{song_id}" if ch.isalnum() or ch in "_-")
    return os.path.join(_DIR, f"{safe}{ext}")


def put(platform, song_id, file_path, quality="", title="", lyric="") -> bool:
    """登记一条缓存（文件应已存在）。返回是否成功。

    `lyric`：同名 .lrc 的路径（§项 O 播放时顺带缓存歌词）。传空则按"同名"规则推导；
    推导出来的文件不存在时记为空串（不记挂一个不存在的路径）。
    """
    if not enabled() or not platform or not song_id or not _file_ok(file_path):
        return False
    with _lock:
        try:
            _load_locked()
            key = _key(platform, song_id)
            lp = lyric or lyric_path_for(file_path)
            if not _file_ok(lp):
                lp = ""
            old = _state["entries"].get(key)
            if old and old.get("file") and old["file"] != file_path:
                _drop_locked(key, old)          # 换了扩展名/路径 → 删旧文件（含旧歌词）
            _state["entries"][key] = {
                "file": file_path,
                "bytes": os.path.getsize(file_path),
                "quality": quality or "",
                "title": title or "",
                "lyric": lp,                    # §项 O：同名歌词（无则空）
                "launches": int(_state.get("launches") or 0),   # 供"3 次启动后清除"
                "created": datetime.now().strftime("%Y-%m-%d"),
                "ts": time.time(),
                "hits": 0,
            }
            # §8.115：**写入路径的容量兜底也要豁免收藏** —— 否则"刚好写满上限"时
            # 新歌会把收藏的老条目挤掉（用户看到的就是"我收藏的缓存自己没了"）。
            _protect, _allow = _caps_protect()
            if _allow:
                _enforce_caps_locked(protect=_protect)
            _save_locked()
            return True
        except Exception:  # noqa: BLE001
            return False


def lyric_for_title(title) -> str:
    """按**曲名**反查已存的歌词路径（找不到返回 ''）。

    用途：在线流第一次播放时放的是远端直链，调用方拿不到本地缓存文件路径，
    但缓存里记着曲名 → 用它反查就能把歌词显示到信息区（见 core/lyrics.py）。

    查两处（§项 P 起）：
      1. `entries`（音频缓存条目）——只记得到"音频已缓存"的歌；
      2. `lyrics` 表——**歌词一落盘就登记**，所以音频还没缓存完（甚至永远没缓存成）
         也能反查到。这正是"播放在线音乐时顺手把歌词存下来、当场就能显示"的依据。
    同名多条目时取"最近一次"的（都有 ts，取最新的）。
    """
    t = (title or "").strip()
    if not enabled() or not t:
        return ""
    with _lock:
        try:
            _load_locked()
            best_lp, best_ts = "", -1.0
            for e in (_state.get("entries") or {}).values():
                if not isinstance(e, dict) or (e.get("title") or "").strip() != t:
                    continue
                lp = e.get("lyric") or lyric_path_for(e.get("file"))
                if not _file_ok(lp):
                    continue
                ts = float(e.get("ts") or 0.0)
                if ts >= best_ts:
                    best_lp, best_ts = lp, ts
            # §项 P：歌词表兜底（音频没缓存/还在缓存时也命中）
            v = (_state.get("lyrics") or {}).get(t)
            if isinstance(v, dict):
                lp = v.get("file") or ""
                ts = float(v.get("ts") or 0.0)
                if _file_ok(lp) and ts >= best_ts:
                    best_lp = lp
            return best_lp
        except Exception:  # noqa: BLE001
            return ""


def remove(platform, song_id) -> bool:
    """删除某首歌的缓存（含文件）"""
    with _lock:
        try:
            _load_locked()
            e = _state["entries"].get(_key(platform, song_id))
            if not e:
                return False
            _drop_locked(_key(platform, song_id), e)
            _save_locked()
            return True
        except Exception:  # noqa: BLE001
            return False


def clear() -> int:
    """清空全部缓存（删文件 + 清索引），返回清理条目数。目录保留。"""
    with _lock:
        try:
            _load_locked()
            n = len(_state["entries"])
            _state["entries"] = {}
            _state["lyrics"] = {}          # §项 P：歌词表一并清掉（文件随后整目录删）
            _save_locked()
            try:
                if os.path.isdir(_DIR):
                    shutil.rmtree(_DIR, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
            return n
        except Exception:  # noqa: BLE001
            return 0


def sweep_expired() -> dict:
    """§8.115：**退出时调用一次** —— 清掉**已过期**的缓存（收藏永不失效）+ 收掉残骸。

    用户（2026-09-23）：
    > 非收藏也按天数保留、退出只清"已过期"的。

    所以这里**不是**"清掉所有非收藏"，而是**复用同一个过期判据**（`_is_expired`）：
    一条规则（过期就删）+ 一条豁免（收藏不过期），不存在"退出清空 / 平时保留"这种
    两套规则打架的情况。新鲜的非收藏条目在这里原样保留，下次启动照旧按策略走。

    与 `ensure_launch()` 的分工：判据同源，只是"什么时候评估"不同 —— 启动时评估一次，
    退出时再评估一次（于是过期的文件不必等下次启动才腾出来）。万一程序被强杀，
    下次启动的那一次照样兜底。

    除了过期条目，还顺手收掉两类**残骸**（都不属于任何条目 → 也不可能属于收藏）：
    `_sweep_stray_files_locked()`（缓存目录里的孤儿音频/歌词）与封面记忆里的孤儿图片。
    ⚠ 封面记忆本体**不在这里删** —— 那是用户手动挑的数据，比音频缓存活得久（理由见
    `cover_memory.sweep_strays`）。

    返回 `{"removed","strays","kept","bytes","cover_strays","skipped"}`。
    `skipped` 非空表示**什么都没删**（缓存关 / 功能关 / 读不到收藏）。
    异常一律吞掉 —— 退出清理绝不该影响退出。
    """
    out = {"removed": 0, "strays": 0, "kept": 0, "bytes": 0,
           "cover_strays": 0, "skipped": ""}
    if not enabled():
        out["skipped"] = "cache-disabled"
        return out
    # AUD-026：功能关闭时不再整轮跳过 —— 按普通保留策略继续清理，只是不给收藏豁免，
    # 与 `ensure_launch()` 在同样配置下的行为保持一致（否则"退出不清理、下次启动才清理"）。
    if keep_favorites():
        ok, fav_keys = favorites_snapshot()
        if not ok:
            out["skipped"] = "favorites-unreadable"
            return out
    else:
        fav_keys = set()
    with _lock:
        try:
            _load_locked()
            cur = int(_state.get("launches") or 0)
            keep_launches, keep_days = _retention_cfg()
            today = datetime.now().date()
            for k, v in list(_state["entries"].items()):
                if k in fav_keys:
                    continue        # 收藏永不失效（这就是"免疫"的全部实现）
                if not _is_expired(v, cur, keep_launches, keep_days, today):
                    continue        # 新鲜的 → 原样留着，下次启动再按策略评估
                _drop_locked(k, v)  # 连音频 + 同名 .lrc 一起删
                out["removed"] += 1
            out["strays"] = _sweep_stray_files_locked()
            _sweep_orphan_lyrics_locked()          # 收尾：清掉没人认领的 .lrc
            _save_locked()
            out["kept"] = len(_state["entries"])
            out["bytes"] = _total_bytes_locked()
        except Exception:  # noqa: BLE001
            pass
    out["cover_strays"] = _sweep_cover_strays()
    return out


def _sweep_cover_strays() -> int:
    """§8.115：收掉封面记忆里**没人指向的图片残骸**（返回删掉的张数）。

    注意这里**不按"是不是收藏"删封面记忆** —— 那是用户手动挑的数据，模块自身的约定
    就是"比音频缓存的寿命更长"（见 `cover_memory.sweep_strays` 的说明）。
    封面记忆不可用时返回 0（不动手）。
    """
    try:
        try:
            import cover_memory as cm      # 应用内 core/ 在 sys.path
        except ImportError:  # pragma: no cover
            from core import cover_memory as cm
        return int(cm.sweep_strays() or 0)
    except Exception:  # noqa: BLE001
        return 0


def stats() -> dict:
    """诊断：{enabled, count, bytes, lyrics, lyrics_index, launches, favorites, dir, entries:[...]}

    `lyrics` = **音频条目里**带歌词的条数（§项 O）；
    `lyrics_index` = §项 P 的"曲名 → 歌词"登记条数（含音频还没缓存的那些）；
    `favorites` = 其中**属于收藏列表**（永久保存、不参与淘汰）的条数（§8.115）。
    """
    with _lock:
        try:
            _load_locked()
            items = []
            n_lyric = 0
            for k, v in _state["entries"].items():
                has_lrc = _file_ok(v.get("lyric") or lyric_path_for(v.get("file")))
                if has_lrc:
                    n_lyric += 1
                items.append({"key": k, "title": v.get("title") or "",
                              "bytes": int(v.get("bytes") or 0),
                              "quality": v.get("quality") or "",
                              "lyric": bool(has_lrc),
                              "hits": int(v.get("hits") or 0)})
            items.sort(key=lambda x: -x["bytes"])
            n_fav = 0
            if keep_favorites():
                _ok, _fk = favorites_snapshot()
                if _ok:
                    n_fav = sum(1 for k in _state["entries"] if k in _fk)
            return {"enabled": enabled(), "count": len(items),
                    "bytes": _total_bytes_locked(),
                    "lyrics": n_lyric,          # §项 O：其中带歌词的条数
                    "lyrics_index": len(_state.get("lyrics") or {}),
                    "launches": int(_state.get("launches") or 0),
                    "favorites": n_fav,         # §8.115：其中属于收藏（永久保存）的条数
                    "keep_favorites": keep_favorites(),
                    "dir": _DIR, "entries": items}
        except Exception:  # noqa: BLE001
            return {"enabled": enabled(), "count": 0, "bytes": 0, "lyrics": 0,
                    "lyrics_index": 0, "launches": 0, "favorites": 0,
                    "keep_favorites": False, "dir": _DIR, "entries": []}
