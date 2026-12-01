# -*- coding: utf-8 -*-
r"""封面（专辑图）解析：给"信息区频谱 ⇄ 封面"显示用（§2026-09-21 用户第 2 条）。

用户："播放歌曲的时候（在线和本地），如果歌曲有封面，可以显示封面，显示在频谱区域，
鼠标点击把频谱切换为封面，居中保持比例。"

封面从哪来（按优先级）：
  · **用户手动挑的那张**（`core/cover_memory`，§2026-09-23 用户提出）—— 最高优先，
    因为那是用户明确选的，不该被"平台自带封面"盖掉；
  · **本地曲 / 已缓存的在线曲**：① 音频文件里**嵌入的封面**（`core/pic_embed.read_cover`，
    下载时写进去的）；② 与音频同名的 `.jpg/.jpeg/.png`（用户自己放的，**只读不写**）；
  · **在线远端直流的曲**：③ 走 `lx_bridge.fetch_pic` 取平台原生封面 URL → 读成字节。

本模块只负责"拿到图片字节"，不碰 Qt —— UI 侧 `QImage.fromData()` 即可。
拿不到一律返回 None（**没封面不是错误**，用户明确说了"没封面也没事"）。
"""
import os

try:
    import cover_memory as _cmem
except ImportError:  # pragma: no cover
    from core import cover_memory as _cmem

try:
    import pic_embed as _pic_embed
except ImportError:  # pragma: no cover
    from core import pic_embed as _pic_embed

# §8.175 ★ **必须走 `core.` 这条**：`lx_bridge` 有**可变模块状态**（`_proc`），
# 裸导入会拿到**另一份模块对象** —— 那份的 `_proc` 永远是 None，于是
# `fetch_pic() → ensure_server()` 每次都误判"桥接不是我拉起的"，把**健康的**桥接
# `taskkill` 掉再重启（症状：切歌取封面时两个控制台窗口闪烁）。
# 模块本身也加了自愈（两个名字指向同一对象），但这里仍写成规范的那条。
try:
    from core import lx_bridge as _lx
except ImportError:  # pragma: no cover
    import lx_bridge as _lx


def cover_bytes_for_file(audio_path):
    """本地音频文件的封面字节：嵌入封面优先，其次同名图片文件。没有则 None。"""
    if not audio_path or not os.path.isfile(audio_path):
        return None
    data = _pic_embed.read_cover(audio_path)
    if data:
        return data
    base = os.path.splitext(audio_path)[0]
    for ext in (".jpg", ".jpeg", ".png"):
        p = base + ext
        try:
            if os.path.isfile(p) and os.path.getsize(p) > 64:
                with open(p, "rb") as f:
                    return f.read()
        except OSError:
            pass
    return None


def cover_bytes_for_online(platform, song_id, title="", artist="",
                           album_id=None, source=None, cover=None):
    """在线曲的封面字节：取平台原生封面 URL → 读成字节。失败静默返回 None。"""
    if not platform or not song_id:
        return None
    try:
        pic = _lx.fetch_pic(platform=platform, id=song_id, name=title or None,
                            album_id=album_id, source=source, cover=cover)
    except Exception:  # noqa: BLE001
        return None
    return _lx.fetch_pic_bytes((pic or {}).get("url") or "")


def cover_bytes_by_search(title, artist="", platforms=None, per_limit=2):
    """按「曲名 + 歌手」跨平台搜一张封面（§8.259 自动补封面兜底）。

    只在"平台原生封面拿不到 / 本地文件没有内嵌封面"时调用；找到第一张可用图就返回。
    默认只试网易→腾讯：两家的原生封面接口最稳，且不会让下载/播放等待太久。
    """
    title = str(title or "").strip()
    if not title:
        return None
    kw = f"{title} {str(artist or '').strip()}".strip()
    order = list(platforms or ("wy", "tx"))
    try:
        items = _lx.search_cover_candidates(kw, platforms=order, per_limit=per_limit)
    except Exception:  # noqa: BLE001
        return None
    for item in items or []:
        try:
            if item.get("error"):
                continue
            item = _lx.enrich_cover_candidate(item)
        except Exception:  # noqa: BLE001
            continue
        if _lx.cover_candidate_usable(item):
            return item.get("data")
    return None


def memory_keys(platform="", song_id="", path="", title="") -> list:
    """这首歌在封面记忆里的候选键（越精确越靠前）。`cover_memory.keys_for` 的转发。

    转发而不是让调用方直接 import `cover_memory`：写（`remember_cover`）与读
    （`cover_bytes`）必须用**同一套**键，转发一次就不会两边各写一份规则而错位。
    """
    try:
        return _cmem.keys_for(platform=platform, song_id=song_id,
                              path=path, title=title)
    except Exception:  # noqa: BLE001
        return []


def remember_cover(data, platform="", song_id="", path="", title="") -> bool:
    """记住"用户手动挑的这张封面"（§2026-09-23 用户提出）。

    存进 `core/cover_memory`（**独立于音频缓存**）：这样在线歌曲即便
    ①还没缓存出本地文件、②音频容器不支持嵌入封面，甚至③音频缓存后来被清理，
    下次点同一首歌仍能直接调出用户挑的那张，而不是回到平台自带封面。
    """
    keys = memory_keys(platform=platform, song_id=song_id, path=path, title=title)
    if not keys:
        return False
    try:
        return bool(_cmem.put(keys, data, title=title, platform=platform,
                             song_id=song_id))
    except Exception:  # noqa: BLE001
        return False


def cover_bytes(online, path, platform="", song_id="", title="", artist="",
                album_id=None, source=None, cover=None):
    """统一入口。查找顺序（**越精确的来源越靠前**，见模块开头的说明）：

      1. 记忆 · `平台:id`   —— 在线曲最准，同曲名不同歌也分得清
      2. 记忆 · `路径`      —— 本地文件最准
      3. 音频文件里**嵌入的**封面 / 同名图片
      4. 记忆 · `曲名`      —— 兜底：只有曲名可用时（远端直链），压过平台自带封面
      5. 在线取平台原生封面

    为什么"曲名"这条兜底要排在**文件之后**：曲名可能撞车（同名不同歌），
    而文件里的封面是**这首歌自己的**，可信度更高 —— 排序上避免"撞名的记忆"
    把正确的嵌入封面顶掉。
    """
    _k_plat = memory_keys(platform=platform, song_id=song_id)
    if _k_plat:
        _mem = _cmem.get(_k_plat)
        if _mem:
            return _mem
    _k_path = memory_keys(path=path) if path else []
    if _k_path:
        _mem = _cmem.get(_k_path)
        if _mem:
            return _mem
    data = cover_bytes_for_file(path) if path else None
    if data:
        return data
    _k_title = memory_keys(title=title) if title else []
    if _k_title:
        _mem = _cmem.get(_k_title)
        if _mem:
            return _mem
    if online:
        return cover_bytes_for_online(platform, song_id, title, artist,
                                      album_id, source, cover)
    return None
