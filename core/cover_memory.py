# -*- coding: utf-8 -*-
r"""手动选定的封面**记忆**（§2026-09-23 用户提出）。

用户诉求：
> 封面搜索中，应用此封面时，如果是本地文件，能否直接写入到文件里。还有歌词搜索和
> 封面搜索，如果是在线歌曲，如果手动选择并应用后，能否缓存到记忆里，以后在线再次
> 点歌时直接调取记忆？

两句话对应两件事，这里只负责**第二件**的那个缺口：

  · **本地文件**：`main._apply_searched_cover` 直接把封面**嵌进音频文件标签**
    （`core/pic_embed`）—— 那是"文件自带"，换机器、换播放器都还在。**已经在做**。
  · **在线歌曲**：没有确定的本地文件时（远端直链还没缓存完），或者音频容器
    **不支持嵌入**（wma/ape/aiff 等），嵌不进去 → 用户辛苦挑的那张图就丢了。
    而且即便嵌进去了，音频缓存本身会被"启动 N 次后清理"淘汰，封面跟着一起没。

所以这里存一份**独立于音频缓存**的记忆：按歌曲身份存图片本体，下次点同一首歌直接取用。
用户**手动挑的**东西应当比"平台自带封面"更优先，也比音频缓存的寿命更长。

落盘位置：`AV_PERSIST_DIR/cover_memory/`（图片）+ `AV_PERSIST_DIR/cover_memory.json`（索引）
  · `entries`：`键 → {file, bytes, ts, title, platform, id}`；**一张图会注册多个键**
    （见 `keys_for`）—— 因为不同场景能拿到的信息不同：在线播放有 platform/id，
    本地播放只有路径，远端直链可能只剩曲名。

键的三种形态（按"越精确越先查"排序）：
  · `平台:id`    ← 在线曲最准（同曲名不同歌也能分清）
  · `path:路径`  ← 本地文件最准
  · `title:曲名` ← 兜底（拿不到前两者时）

设计要点（与 `lyric_search_cache` / `lx_audio_cache` 同一套路，免得三套语义）
- 路径**惰性求值**：每次读 `config.AV_PERSIST_DIR`，测试改到临时目录立刻生效
- 容量兜底：键数上限 + 图片总字节上限，超出按 ts 最旧淘汰
- 可关闭：环境变量 `AV_LX_COVER_MEMORY=0`
- 线程安全：RLock；索引原子写（`.tmp` + replace）
- 不依赖 Qt：图片只当**字节**搬运，交给 UI 侧 `QImage.fromData()`
"""
import hashlib
import json
import os
import shutil
import threading
import time

try:
    import config  # 应用内 core/ 在 sys.path
except ImportError:  # pragma: no cover
    from core import config  # 独立脚本/probe 仅加根目录

_FILENAME = "cover_memory.json"
_DIRNAME = "cover_memory"
_MAX_KEYS = 300                            # 键数上限（一张图占多个键，见 keys_for）
_MAX_BYTES = 64 * 1024 * 1024              # 图片总字节上限 64MB
_MAX_ONE_BYTES = 8 * 1024 * 1024           # 单张上限（与 lx_bridge 取图时一致）
_IMG_EXT = (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp")
_VERSION = 1

_lock = threading.RLock()
_state = None                              # {"version", "entries": {key: {...}}}


def enabled() -> bool:
    """是否启用封面记忆（AV_LX_COVER_MEMORY=0 可关闭）"""
    return os.environ.get("AV_LX_COVER_MEMORY", "1") != "0"


def _dir() -> str:
    return os.path.join(config.AV_PERSIST_DIR, _DIRNAME)


def _index_path() -> str:
    """索引文件路径。**每次现算** —— 测试会把 `config.AV_PERSIST_DIR` 改到临时目录。"""
    return os.path.join(config.AV_PERSIST_DIR, _FILENAME)


# ---------------------------------------------------------------- 键
def _norm_path(path) -> str:
    try:
        return os.path.normcase(os.path.abspath(path))
    except Exception:  # noqa: BLE001
        return str(path or "")


def keys_for(platform="", song_id="", path="", title="") -> list:
    """能标识这首歌的**全部**键（越精确的越靠前）。

    为什么一张图要注册多个键：不同播放场景手里握的信息不一样 ——
    在线播放知道 platform/id；本地播放只有文件路径；在线**远端直链**可能只剩曲名
    （`core/lyrics.py` 那边用 `lyric_for_title` 兜底就是同一个道理）。
    全存下来，哪种场景都能命中。
    """
    out = []
    if platform and song_id:
        out.append(f"{platform}:{song_id}")
    if path:
        out.append("path:" + _norm_path(path))
    t = (title or "").strip()
    if t:
        out.append("title:" + t)
    # 去重且保序
    seen = set()
    return [k for k in out if not (k in seen or seen.add(k))]


# ---------------------------------------------------------------- 索引
_load_failed = False       # 索引存在但解析失败：禁止清扫/写入，避免把用户封面当野文件删掉


def _mark_bad_index(path):
    """把损坏的索引另存一份 `.bad`（原文件保留，避免下次启动误清扫）。"""
    try:
        shutil.copyfile(path, path + ".bad")
    except Exception:  # noqa: BLE001
        pass


def _load_locked():
    global _state, _load_failed
    if _state is not None:
        return _state
    _state = {"version": _VERSION, "entries": {}}
    p = _index_path()
    if not os.path.isfile(p):
        _load_failed = False
        return _state
    try:
        with open(p, "r", encoding="utf-8") as f:
            got = json.load(f)
        if not isinstance(got, dict) or not isinstance(got.get("entries"), dict):
            raise ValueError("cover_memory: 索引结构不正确")
        _state = got
        _state.setdefault("version", _VERSION)
        _load_failed = False
    except Exception:  # noqa: BLE001
        # 索引坏了：本次会话不清理目录、不写索引，也不把它覆盖成空（AUD-148）
        _load_failed = True
        _mark_bad_index(p)
        try:
            import utils
            utils.write_log("[封面记忆] 索引损坏，已停用本轮清理/写入（原文件另存为 .bad）")
        except Exception:  # noqa: BLE001
            pass
    return _state


def _save_locked():
    try:
        p = _index_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_state, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)                      # 原子：最坏也退回上一次的完整索引
        return True
    except Exception:  # noqa: BLE001
        return False


def _file_ok(path) -> bool:
    try:
        return bool(path) and os.path.isfile(path) and os.path.getsize(path) > 0
    except Exception:  # noqa: BLE001
        return False


def _ext_for(data) -> str:
    """按文件头定扩展名（**不信任来源**：很多源给的 .jpg 其实是 png）。

    只为"落盘文件名看着像图"，读取侧走 `QImage.fromData()` 是认内容的，不依赖它。
    """
    if bytes(data[:8]) == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if bytes(data[:6]) in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if bytes(data[:2]) == b"BM":
        return ".bmp"
    if bytes(data[:4]) == b"RIFF" and bytes(data[8:12]) == b"WEBP":
        return ".webp"
    return ".jpg"


def _drop_locked(keys) -> int:
    """删掉这些键（并删掉它们共用的图片文件，若已无人指向）；返回删掉的键数。"""
    n = 0
    files = []
    for k in list(keys):
        e = _state["entries"].pop(k, None)
        if e is None:
            continue
        n += 1
        f = e.get("file")
        if f:
            files.append(f)
    # 文件只在该图"已无任何键指向"时才真删（一张图有多个键）
    still = {v.get("file") for v in _state["entries"].values()}
    for f in set(files):
        if f in still:
            continue
        try:
            if os.path.isfile(f):
                os.remove(f)
        except Exception:  # noqa: BLE001
            pass
    return n


def _total_bytes_locked() -> int:
    s = 0
    seen = set()
    for v in _state["entries"].values():
        f = v.get("file")
        if not f or f in seen:
            continue                        # 一张图多个键：只算一次
        seen.add(f)
        try:
            s += int(v.get("bytes") or 0)
        except Exception:  # noqa: BLE001
            pass
    return s


def _enforce_caps_locked():
    if _load_failed:
        return
    # 先剔"文件已不在"的僵尸键（用户手动删了目录等）
    _drop_locked([k for k, v in _state["entries"].items() if not _file_ok(v.get("file"))])
    if len(_state["entries"]) <= _MAX_KEYS and _total_bytes_locked() <= _MAX_BYTES:
        return
    # 按 ts 最旧淘汰；淘汰以"图片"为单位（同一张图的其它键一起清）
    items = sorted(_state["entries"].items(), key=lambda kv: float(kv[1].get("ts") or 0))
    total = _total_bytes_locked()
    for k, v in items:
        if k not in _state["entries"]:
            continue                    # 同一张图的其它键已在上一轮被一起删掉
        if len(_state["entries"]) <= _MAX_KEYS and total <= _MAX_BYTES:
            break
        same = [k2 for k2, v2 in _state["entries"].items()
                if v2.get("file") and v2.get("file") == v.get("file")]
        if _drop_locked(same or [k]):
            total -= int(v.get("bytes") or 0)


# ---------------------------------------------------------------- 对外
def put(keys, data, title="", platform="", song_id="") -> bool:
    """记住一张封面（**用户手动选定**的那张）。返回是否真的记下来了。

    `keys` 用 `keys_for(...)` 算；一张图会被注册到**所有**这些键上（同一个文件）。
    空数据 / 超单张上限 / 关闭状态 → 返回 False，不动索引。
    """
    if not enabled():
        return False
    if not keys or not data:
        return False
    try:
        raw = bytes(data)
    except Exception:  # noqa: BLE001
        return False
    if len(raw) < 64 or len(raw) > _MAX_ONE_BYTES:
        return False
    with _lock:
        try:
            _load_locked()
            if _load_failed:
                return False
            os.makedirs(_dir(), exist_ok=True)
            # 文件名用**首个键**的摘要：同一个键重复应用是覆盖，不会越堆越多
            h = hashlib.sha1(str(keys[0]).encode("utf-8")).hexdigest()[:16]
            fn = os.path.join(_dir(), f"{h}{_ext_for(raw)}")
            tmp = fn + ".tmp"
            with open(tmp, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, fn)
            # 同一首歌换了图 → 旧的图片文件与键全部清掉（避免留下孤儿）
            old = _state["entries"].get(keys[0]) or {}
            if old.get("file") and old.get("file") != fn:
                same = [k for k, v in _state["entries"].items()
                        if v.get("file") == old.get("file")]
                _drop_locked(same or [keys[0]])
            entry = {"file": fn, "bytes": len(raw), "ts": time.time(),
                     "title": title or "", "platform": platform or "",
                     "id": song_id or ""}
            for k in keys:
                _state["entries"][k] = dict(entry)
            _enforce_caps_locked()
            return _save_locked()
        except Exception:  # noqa: BLE001
            return False


def get(keys):
    """按候选键依次取图片字节；都没有返回 None。

    传 `keys_for(...)` 的结果即可 —— 顺序就是**精确度优先级**。
    """
    if not enabled() or not keys:
        return None
    with _lock:
        try:
            _load_locked()
            for k in keys:
                e = _state["entries"].get(k)
                if not isinstance(e, dict):
                    continue
                f = e.get("file")
                if not _file_ok(f):
                    continue                    # 文件没了 → 当作没有（下次 put 会清掉僵尸键）
                with open(f, "rb") as fh:
                    return fh.read()
        except Exception:  # noqa: BLE001
            return None
    return None


def has(keys) -> bool:
    """是否记着封面（不读图片本体，供"要不要联网取"这类判断用）"""
    if not enabled() or not keys:
        return False
    with _lock:
        try:
            _load_locked()
            return any(isinstance(_state["entries"].get(k), dict)
                       and _file_ok(_state["entries"][k].get("file")) for k in keys)
        except Exception:  # noqa: BLE001
            return False


def forget(keys) -> int:
    """忘掉这些键（返回删掉的键数）。用于"把封面改回平台默认"。"""
    if not keys:
        return 0
    with _lock:
        try:
            _load_locked()
            if _load_failed:
                return 0
            n = _drop_locked(list(keys))
            if n:
                _save_locked()
            return n
        except Exception:  # noqa: BLE001
            return 0


def clear() -> int:
    """清空全部记忆（返回删掉的键数）"""
    with _lock:
        try:
            _load_locked()
            if _load_failed:
                return 0
            n = _drop_locked(list(_state["entries"].keys()))
            _save_locked()
            return n
        except Exception:  # noqa: BLE001
            return 0


def _sweep_stray_images_locked() -> int:
    """删掉记忆目录里"没有任何键指向"的图片残骸，返回删掉的文件数。

    只碰**认识的图片扩展名**（`_IMG_EXT`）—— `.tmp` 之类的半成品与用户放的别的东西不动。
    与 `lx_audio_cache._sweep_stray_files_locked` 同一口径。
    """
    d = _dir()
    if not os.path.isdir(d):
        return 0
    refs = {_norm_path(v.get("file")) for v in _state["entries"].values() if v.get("file")}
    n = 0
    try:
        for fn in os.listdir(d):
            if os.path.splitext(fn)[1].lower() not in _IMG_EXT:
                continue
            p = os.path.join(d, fn)
            if _norm_path(p) in refs:
                continue
            try:
                os.remove(p)
                n += 1
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return n


def sweep_strays() -> int:
    """§8.115：清掉记忆目录里"没有任何键指向"的图片残骸，返回删掉的图片数。

    为什么这里**只清残骸**、而不按"是不是收藏"删记忆（用户 2026-09-23 裁定）：

      · 封面记忆是**用户手动挑的**东西，不是可再生的缓存 —— 这个模块之所以独立存在，
        本就是为了"在线曲还没本地文件 / 容器不支持嵌入 / **音频缓存后来被清理**"时
        还能把你挑的那张调回来（见 `cover_art.remember_cover` 的说明）。让"退出清理
        缓存"顺手把它带走，正好否掉它存在的理由；
      · 它有自己的 300 键 / 64MB 上限（`_enforce_caps_locked`，按 ts 最旧淘汰），
        不会无界增长，不需要"退出时清一遍"来兜底。

    于是退出清理在这里只做一件事：收掉**没人指向的图片文件**（真正的残骸）。
    """
    with _lock:
        try:
            _load_locked()
            if _load_failed:
                return 0                    # 索引没读出来，无法判断谁是野文件
            return _sweep_stray_images_locked()
        except Exception:  # noqa: BLE001
            return 0


def stats() -> dict:
    """{'keys', 'images', 'bytes'}（供设置里显示/测试用）"""
    with _lock:
        try:
            _load_locked()
            files = {v.get("file") for v in _state["entries"].values() if v.get("file")}
            return {"keys": len(_state["entries"]), "images": len(files),
                    "bytes": _total_bytes_locked()}
        except Exception:  # noqa: BLE001
            return {"keys": 0, "images": 0, "bytes": 0}
