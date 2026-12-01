# -*- coding: utf-8 -*-
"""歌手头像的字节缓存（§8.250；2026-11-12 改为单文件 SQLite）。

用户 2026-11-12：
> "cache 有 8000+ 文件，一共才几十兆，能不能在不影响程序运行的情况减少文件数量？"

根因：头像原来按 `sha1(url).img` **一条一个文件**，另加一个 `.src` 旁注记录来源；
4124 位歌手 ≈ 8300 个文件。现在统一放进 `cache/artist_covers.db`（SQLite）：
  · 一条头像一行（key / data / source / ts），文件数 8000+ → 1；
  · 对外 API 不变：`read / write / source_of / delete / fetch / name_key`；
  · 首次运行在后台把旧 `.img/.src` 迁进数据库并删掉旧文件（不阻塞界面）；
  · 数据库不可用时仍回退旧的按文件读写，功能不受影响。

目录位置不变：`config.AV_PERSIST_DIR/cache/`，文件名取 URL 的 SHA1。
"""
import hashlib
import json
import os
import sqlite3
import threading
import time
import urllib.request

try:
    import config
except ImportError:  # pragma: no cover
    import core.config as config

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
_DB_NAME = "artist_covers.db"

_conn_local = threading.local()          # 每线程一个连接（SQLite 连接不能跨线程共享）
_migrate_lock = threading.Lock()
_migrate_started = False


def _cache_dir():
    """旧版按文件缓存的目录（只用于迁移/兜底，惰性求值以便测试改持久目录）。"""
    return os.path.join(config.AV_PERSIST_DIR, "cache", "artist_covers")


# 兼容旧引用（本模块已不再往这里写新文件）
CACHE_DIR = _cache_dir()


def _db_path():
    return os.path.join(config.AV_PERSIST_DIR, "cache", _DB_NAME)


def _key(url):
    return hashlib.sha1(str(url).encode("utf-8")).hexdigest()


def _legacy_path(url):
    return os.path.join(_cache_dir(), _key(url) + ".img")


def _connect():
    """当前线程的 SQLite 连接（库/表不存在时自动建）。"""
    path = _db_path()
    conn = getattr(_conn_local, "conn", None)
    if conn is not None and getattr(_conn_local, "path", "") == path:
        return conn
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=8.0)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS covers ("
        "key TEXT PRIMARY KEY, data BLOB NOT NULL, "
        "source TEXT NOT NULL DEFAULT '', ts REAL NOT NULL DEFAULT 0)")
    conn.commit()
    _conn_local.conn = conn
    _conn_local.path = path
    return conn


def name_key(name):
    """歌手头像的缓存键（按**歌手名**存，而不是按某个 URL）。

    §8.250 用户（2026-11-07）要求"取头像 → 失败换源 → 失败取最热歌曲封面 → 文本兜底"：
    最终成功的那份字节可能来自任意一个候选 URL，按名字存才能"一张头像一条缓存"，
    右键刷新时也只要删掉这一个键就能强制重取。
    """
    return "artist:" + "".join(str(name or "").lower().split())


def read(url):
    """缓存命中返回 bytes，否则 None（任何异常都当未命中）。"""
    key = _key(url)
    try:
        row = _connect().execute(
            "SELECT data FROM covers WHERE key=?", (key,)).fetchone()
        if row and row[0] and len(row[0]) > 64:
            # 命中 DB 也要踢一次迁移：上次迁到一半退出时旧文件还留着
            _kick_migration()
            return bytes(row[0])
    except Exception:  # noqa: BLE001
        pass
    # 迁移还没跑完 / 数据库不可用：读旧文件兜底
    try:
        p = _legacy_path(url)
        if os.path.isfile(p) and os.path.getsize(p) > 64:
            with open(p, "rb") as f:
                data = f.read()
            _kick_migration()
            return data
    except Exception:  # noqa: BLE001
        pass
    _kick_migration()
    return None


def write(url, data, source=""):
    """落盘（一条头像一行）；失败回退旧的"临时文件 + 原子替换"。"""
    if not data:
        return False
    key = _key(url)
    try:
        conn = _connect()
        with conn:
            conn.execute(
                "INSERT INTO covers (key, data, source, ts) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET data=excluded.data, "
                "source=excluded.source, ts=excluded.ts",
                (key, sqlite3.Binary(data), str(source or ""), time.time()))
        _kick_migration()
        return True
    except Exception:  # noqa: BLE001
        pass
    # 数据库不可用 → 旧文件兜底（保证功能不退化）
    tmp = None
    try:
        p = _legacy_path(url)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
        _write_source_file(p, source)
        return True
    except Exception:  # noqa: BLE001
        try:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        except Exception:  # noqa: BLE001
            pass
        return False


def _write_source_file(path, source):
    """旧文件兜底用的 `.src` 旁注（数据库正常时不会走到）。"""
    meta = path + ".src"
    try:
        if not source:
            if os.path.isfile(meta):
                os.remove(meta)
            return
        with open(meta, "w", encoding="utf-8") as f:
            json.dump({"platform": str(source)}, f, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        pass


def source_of(url):
    """这张头像**来自哪个平台**（`'kg'/'wy'/'tx'/'kw'`）；不知道返回 ''。"""
    key = _key(url)
    try:
        row = _connect().execute(
            "SELECT source FROM covers WHERE key=?", (key,)).fetchone()
        if row is not None:
            return str(row[0] or "")
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(_legacy_path(url) + ".src", "r", encoding="utf-8") as f:
            return str((json.load(f) or {}).get("platform") or "")
    except Exception:  # noqa: BLE001
        return ""


def delete(url):
    """删掉一条缓存（右键"刷新头像"用）。删不掉也不抛。"""
    key = _key(url)
    hit = False
    try:
        conn = _connect()
        with conn:
            cur = conn.execute("DELETE FROM covers WHERE key=?", (key,))
            hit = bool(cur.rowcount)
    except Exception:  # noqa: BLE001
        pass
    try:
        p = _legacy_path(url)
        for f in (p, p + ".src"):
            if os.path.isfile(f):
                os.remove(f)
                hit = True
    except Exception:  # noqa: BLE001
        pass
    return hit


# ---------------------------------------------------------------- 旧缓存迁移
def _kick_migration():
    """第一次访问缓存后，在后台把旧 `.img/.src` 收进数据库（每个进程只跑一次）。"""
    global _migrate_started
    if _migrate_started:
        return
    with _migrate_lock:
        if _migrate_started:
            return
        _migrate_started = True
    try:
        if not os.path.isdir(_cache_dir()):
            return
        threading.Thread(target=_migrate_legacy, name="artist-cover-migrate",
                         daemon=True).start()
    except Exception:  # noqa: BLE001
        pass


def _migrate_legacy():
    """把旧目录里的头像与来源导入数据库，**提交成功后再删旧文件**。"""
    d = _cache_dir()
    try:
        names = os.listdir(d)
    except Exception:  # noqa: BLE001
        return
    files = [n for n in names if n.endswith(".img")]
    if not files:
        return
    try:
        conn = _connect()
        rows = []
        for n in files:
            p = os.path.join(d, n)
            try:
                if not os.path.isfile(p) or os.path.getsize(p) <= 64:
                    continue
                with open(p, "rb") as f:
                    data = f.read()
                src = ""
                sp = p + ".src"
                if os.path.isfile(sp):
                    try:
                        with open(sp, "r", encoding="utf-8") as f:
                            src = str((json.load(f) or {}).get("platform") or "")
                    except Exception:  # noqa: BLE001
                        src = ""
                rows.append((n[:-4], sqlite3.Binary(data), src, time.time(), p, sp))
            except Exception:  # noqa: BLE001
                continue
        if not rows:
            return
        with conn:
            conn.executemany(
                "INSERT OR IGNORE INTO covers (key, data, source, ts) "
                "VALUES (?, ?, ?, ?)", [r[:4] for r in rows])
        # 落库成功后再删旧文件（中途退出也只是下次再迁一遍，不会丢头像）
        for _k, _d, _s, _t, p, sp in rows:
            try:
                os.remove(p)
            except Exception:  # noqa: BLE001
                pass
            try:
                if os.path.isfile(sp):
                    os.remove(sp)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        return
    # 迁移期间可能留下 .tmp；目录空了就删掉
    try:
        for n in os.listdir(d):
            if n.endswith(".tmp"):
                try:
                    os.remove(os.path.join(d, n))
                except Exception:  # noqa: BLE001
                    pass
        if not os.listdir(d):
            os.rmdir(d)
    except Exception:  # noqa: BLE001
        pass


def _thumb(url):
    """网易原图动辄 500×500+：头像只显示 86px，取 200×200 缩略图即可（体积约 1/6）。

    酷狗的头像模板里带 `{size}` 占位（`singerimg.kugou.com/uploadpic/softhead/{size}/…`），
    这里兜底替换一次；其它平台（腾讯 `T001R300x300M000…`、酷我 `…/240/…`）本身就是缩略图。
    """
    u = str(url or "").strip()
    if "{size}" in u:
        return u.replace("{size}", "240")
    if "music.126.net" in u and "?" not in u:
        return u + "?param=200y200"
    return u


_MAX_IMAGE_BYTES = 4 * 1024 * 1024        # AUD-149：头像单张上限 4MB


def _looks_like_image(data) -> bool:
    """粗嗅探图片魔数（AUD-149）：错误页/HTML 被 CDN 200 返回时不能当头像入库。"""
    if not data or len(data) < 64:
        return False
    head = bytes(data[:16])
    return (head.startswith(b"\xff\xd8\xff")                  # JPEG
            or head.startswith(b"\x89PNG\r\n\x1a\n")          # PNG
            or head.startswith(b"GIF87a") or head.startswith(b"GIF89a")
            or (head[:4] == b"RIFF" and bytes(data[8:12]) == b"WEBP"))


def fetch(url, timeout=8, cache=True):
    """取头像字节：先磁盘，再网络（成功即落盘）。失败返回 b""，不抛异常。

    `cache=False`：只走网络、不读写"URL 键"缓存 —— 歌手头像最终是按**名字键**落盘的
    （见 `name_key`），避免同一张图在磁盘上存两份。

    AUD-149：响应必须是 `image/*`、不超过 4MB，且魔数是常见图片格式，否则丢弃。
    """
    url = str(url or "").strip()
    if not url:
        return b""
    if cache:
        data = read(url)
        if data:
            return data
    try:
        req = urllib.request.Request(_thumb(url), headers={
            "User-Agent": UA,
            "Referer": "https://y.qq.com/",
        })
        with urllib.request.urlopen(req, timeout=timeout) as r:
            ctype = str(r.headers.get("Content-Type") or "").lower()
            if ctype and not ctype.startswith("image/"):
                return b""
            try:
                clen = int(r.headers.get("Content-Length") or 0)
            except Exception:  # noqa: BLE001
                clen = 0
            if clen > _MAX_IMAGE_BYTES:
                return b""
            data = r.read(_MAX_IMAGE_BYTES + 1)      # 多读 1 字节用于判断超限
        if len(data) > _MAX_IMAGE_BYTES or not _looks_like_image(data):
            return b""
        if data and cache:
            write(url, data)
        return data or b""
    except Exception:  # noqa: BLE001
        return b""

