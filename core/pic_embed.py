# -*- coding: utf-8 -*-
r"""把封面图片嵌入音频文件标签（§2026-09-21，洛雪同款功能）。

洛雪的做法：下载时用 `node-id3`（mp3）/ 自研 `FlacProcessor`（flac）把封面写进
音频文件的 picture 块，临时图写完即删。本项目改用**纯 Python 的 mutagen**
（一个很小的库，mp3/flac/m4a/ogg 通吃），行为对齐洛雪。

三条原则：
  · **绝不因为嵌入失败影响下载** —— 任何异常都吞掉，返回 False，调用方保留同名
    `.jpg` 兜底；
  · mutagen 缺失时同样返回 False（**不是硬依赖**）；
  · 嵌入是**改写音频文件**，所以只在"音频已完整落盘"之后调用。
"""
import os
import shutil

_MIME_JPEG = "image/jpeg"
_MIME_PNG = "image/png"
_MIME_GIF = "image/gif"

# mutagen 只在真正要读写标签时才导入。这里只用 `importlib.util.find_spec`
# **探测是否存在**，不真的 import 它（mutagen 连带一串子包，而"显示封面"这条高频路径
# 其实多数只读同名 jpg 或根本没封面）。
# §2026-09-21 代码审查修复：原来顶层直接 `import mutagen`，与"只在真正要嵌入时才导入"
# 这句注释自相矛盾；而 `cover_art` 又在顶层导入本模块 → 只要显示一次封面，mutagen
# 整包就被拉起来了。
try:
    import importlib.util as _ilu
    _HAS_MUTAGEN = _ilu.find_spec("mutagen") is not None
except Exception:  # noqa: BLE001
    _HAS_MUTAGEN = False


def available() -> bool:
    """mutagen 是否可用（不可用时嵌入静默跳过，保留同名 .jpg）"""
    return _HAS_MUTAGEN


def read_artist(audio_path) -> str:
    """§8.158（用户）：读音频标签里的**歌手**（信息区显示"文件名 - 歌手"用）。

    `easy=True` 让 mutagen 把 ID3 / MP4 / FLAC / Vorbis 的歌手统一成 `artist` 键，
    不用自己按格式分支。**拿不到就返回空串、绝不抛**（标签损坏、格式不支持、
    mutagen 缺失都走这条路）；只读不写，与 `embed_picture()` 一样不是硬依赖。
    """
    if not _HAS_MUTAGEN or not audio_path or not os.path.isfile(audio_path):
        return ""
    try:
        from mutagen import File as _MutagenFile
        mf = _MutagenFile(audio_path, easy=True)
        if not mf:
            return ""
        v = mf.get("artist")
        if isinstance(v, (list, tuple)):
            v = v[0] if v else ""
        return str(v or "").strip()
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------- 容器嗅探
# §8.236（用户 2026-11-06）："小码率歌曲写封面时容易把歌曲文件写坏"。
#
# 根因：**按扩展名判断容器**。用户这批"小码率"文件其实是 **MP4（mp42）容器**，
# 扩展名却是 `.mp3`；`_embed_mp3()` 于是给 MP4 强行套了一个 52 KB 的 ID3v2 头。
# ID3v2 只能前置在 MPEG 音频流前面，MP4 的 `ftyp`/`moov` 被整体后移之后，
# ffmpeg / mpv 都找不到 moov —— 实测该文件 `moov atom not found`、
# mutagen `can't sync to MPEG frame`，就是"不能播放"。
#
# 现在一律**看文件头**判断真实容器：先跳过文件开头可能存在的 ID3v2 块，再识别
# `ftyp` / `fLaC` / `OggS` / MPEG 同步字。扩展名只在嗅探不出来时兜底。

_KIND_EXT = {
    ".mp3": "mp3", ".flac": "flac", ".m4a": "mp4", ".mp4": "mp4",
    ".aac": "mp4", ".ogg": "ogg", ".opus": "opus", ".wav": "wav",
}


def _classify_head(h: bytes) -> str:
    """按一段文件头字节判断容器（'mp3'/'flac'/'mp4'/'ogg'/'opus'/'wav'/''）"""
    if h[:4] == b"fLaC":
        return "flac"
    if h[:4] == b"OggS":
        return "opus" if b"OpusHead" in h[:64] else "ogg"
    if h[:4] == b"RIFF" and h[8:12] == b"WAVE":
        return "wav"
    # MP4：第一个 box 一般是 ftyp；也有 free/wide/skip/moov 打头的
    if len(h) >= 8 and h[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip"):
        return "mp4"
    # MPEG 音频帧同步字：0xFF 后高 3 位全 1（MPEG1/2/2.5、Layer I/II/III 通用）
    if len(h) >= 2 and h[0] == 0xFF and (h[1] & 0xE0) == 0xE0:
        return "mp3"
    return ""


def _id3_size(h: bytes) -> int:
    """ID3v2 头 10 字节里的 syncsafe 长度（不含头本身）；非法返回 -1"""
    if len(h) < 10 or h[:3] != b"ID3":
        return -1
    if any(b & 0x80 for b in h[6:10]):
        return -1
    return ((h[6] & 0x7F) << 21) | ((h[7] & 0x7F) << 14) | ((h[8] & 0x7F) << 7) | (h[9] & 0x7F)


def sniff_container(path) -> str:
    """读文件头判断**真实**容器（不看扩展名）；认不出返回 ""。"""
    try:
        with open(path, "rb") as f:
            pos = 0
            for _ in range(3):
                f.seek(pos)
                h = f.read(12)
                if len(h) < 12:
                    return ""
                if h[:3] != b"ID3":
                    break
                sz = _id3_size(h)
                if sz < 0:
                    return ""
                pos += 10 + sz + (10 if h[5] & 0x10 else 0)   # 0x10 = 有 footer
            f.seek(pos)
            head = f.read(64)
    except Exception:  # noqa: BLE001
        return ""
    return _classify_head(head)


def resolved_kind(path) -> str:
    """真实容器；嗅探失败时退回扩展名（再失败返回 ""）"""
    kind = sniff_container(path)
    if kind:
        return kind
    return _KIND_EXT.get(os.path.splitext(path)[1].lower(), "")


def _sniff_mime(data: bytes) -> str:
    """按文件头判断图片类型（不信任扩展名——很多源给的 .jpg 其实是 png）"""
    if data[:3] == b"\xff\xd8\xff":
        return _MIME_JPEG
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return _MIME_PNG
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return _MIME_GIF
    return _MIME_JPEG


def _image_size(data: bytes, mime: str):
    """取图片宽高（flac 的 picture 块需要）。解析失败返回 (0, 0)。"""
    try:
        if mime == _MIME_PNG and len(data) >= 24:
            w = int.from_bytes(data[16:20], "big")
            h = int.from_bytes(data[20:24], "big")
            return w, h
        if mime == _MIME_JPEG:
            i = 2
            n = len(data)
            while i < n - 9:
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                # SOF0..SOF15（排除 DHT/DAC/RST 等非 SOF）
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h = int.from_bytes(data[i + 5:i + 7], "big")
                    w = int.from_bytes(data[i + 7:i + 9], "big")
                    return w, h
                seg = int.from_bytes(data[i + 2:i + 4], "big")
                i += 2 + seg
    except Exception:  # noqa: BLE001
        pass
    return 0, 0


# ---------------------------------------------------------------- 各格式写入
def _embed_mp3(path, data, mime):
    from mutagen.id3 import ID3, APIC, ID3NoHeaderError
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    tags.delall("APIC")
    tags.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=data))
    tags.save(path)
    return True


def _embed_flac(path, data, mime):
    from mutagen.flac import FLAC, Picture
    f = FLAC(path)
    f.clear_pictures()
    pic = Picture()
    pic.type = 3              # front cover
    pic.mime = mime
    pic.desc = "Cover"
    w, h = _image_size(data, mime)
    pic.width, pic.height = w, h
    pic.depth = 24
    pic.data = data
    f.add_picture(pic)
    f.save()
    return True


def _embed_mp4(path, data, mime):
    from mutagen.mp4 import MP4, MP4Cover
    m = MP4(path)
    fmt = MP4Cover.FORMAT_PNG if mime == _MIME_PNG else MP4Cover.FORMAT_JPEG
    m["covr"] = [MP4Cover(data, imageformat=fmt)]
    m.save()
    return True


def _embed_ogg(path, data, mime, is_opus=False):
    import base64
    from mutagen.flac import Picture
    if is_opus:
        from mutagen.oggopus import OggOpus as _Cls
    else:
        from mutagen.oggvorbis import OggVorbis as _Cls
    a = _Cls(path)
    pic = Picture()
    pic.type = 3
    pic.mime = mime
    pic.desc = "Cover"
    w, h = _image_size(data, mime)
    pic.width, pic.height = w, h
    pic.depth = 24
    pic.data = data
    a["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
    a.save()
    return True


# ---------------------------------------------------------------- 安全写入
def _audio_length(path, kind) -> float:
    """用 mutagen 读音频时长（秒）；读不出返回 0"""
    try:
        if kind == "mp3":
            from mutagen.mp3 import MP3 as _C
        elif kind == "flac":
            from mutagen.flac import FLAC as _C
        elif kind == "mp4":
            from mutagen.mp4 import MP4 as _C
        elif kind == "opus":
            from mutagen.oggopus import OggOpus as _C
        else:
            from mutagen.oggvorbis import OggVorbis as _C
        return float(_C(path).info.length)
    except Exception:  # noqa: BLE001
        return 0.0


def _embed_safely(path, kind, data, mime):
    """**绝不原地写**：先复制临时副本 → 写标签 → 校验音频还在 → 原子替换。

    §8.236（用户 2026-11-06）："小码率歌曲写封面时容易把歌曲文件写坏"。
    旧实现直接 `tags.save(path)`，一旦容器判断失误（把 MP4 当 MP3 写入 ID3），
    原文件当场就被毁、无法回退。现在任何一步失败都只丢掉临时副本，
    原文件字节**一个都不变**，并把原因带回给用户。
    """
    tmp = path + ".txcover.tmp"
    try:
        shutil.copy2(path, tmp)
    except OSError as e:
        return False, f"无法创建写入副本（{str(e)[:50]}）"
    try:
        before = _audio_length(tmp, kind)
        if kind == "mp3":
            _embed_mp3(tmp, data, mime)
        elif kind == "flac":
            _embed_flac(tmp, data, mime)
        elif kind == "mp4":
            _embed_mp4(tmp, data, mime)
        elif kind == "opus":
            _embed_ogg(tmp, data, mime, is_opus=True)
        else:
            _embed_ogg(tmp, data, mime)
        after = _audio_length(tmp, kind)
        if before > 0:
            # 写前能读出时长 → 时长必须还在、且不能大幅缩水
            # （写标签只会加不会减；留 2 s / 2% 容差给解析误差）
            if after <= 0 or after < before - max(2.0, before * 0.02):
                return False, (f"写入后校验失败（音频时长 {before:.1f}s → {after:.1f}s），"
                               f"已保留原文件")
        else:
            # 写前就读不出时长（文件本身残缺 / 编码特殊）：退化为"容器头不能被换掉"。
            # 这条能抓住最要命的情况 —— 例如把 MP4 当 MP3 写，容器会从 mp4 变成 mp3。
            k_after = sniff_container(tmp)
            if k_after and k_after != kind:
                return False, (f"写入后校验失败（容器 {kind} → {k_after}），已保留原文件")
        os.replace(tmp, path)
        return True, ""
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def has_cover(audio_path) -> bool:
    """音频文件里是否已有嵌入封面（用于"已有就别再刮"的去重判断）。

    §2026-09-21 代码审查修复：原实现就是 `read_cover(...) is not None` —— 而
    `read_cover` 会把**整张图片的字节**读进内存。本函数是"每次补封面之前"的去重判断
    （见 `ui_online_music` 的补图分支），于是每次都白读一张几十~几百 KB 的图 + 完整
    解析一遍文件。这里改成只看**标签里有没有封面字段**，不取 `data`。
    """
    if not _HAS_MUTAGEN or not audio_path or not os.path.isfile(audio_path):
        return False
    try:
        # §8.236：按**真实容器**判断（扩展名可能是错的，例如 MP4 被命名成 .mp3）
        kind = resolved_kind(audio_path)
        if kind == "mp3":
            from mutagen.id3 import ID3
            return bool(ID3(audio_path).getall("APIC"))
        if kind == "flac":
            from mutagen.flac import FLAC
            return bool(FLAC(audio_path).pictures)
        if kind == "mp4":
            from mutagen.mp4 import MP4
            return bool((MP4(audio_path).tags or {}).get("covr"))
        if kind in ("ogg", "opus"):
            if kind == "opus":
                from mutagen.oggopus import OggOpus as _Cls
            else:
                from mutagen.oggvorbis import OggVorbis as _Cls
            return bool(_Cls(audio_path).get("metadata_block_picture"))
        return False
    except Exception:  # noqa: BLE001
        return False


def read_cover(audio_path):
    """读出音频里嵌入的封面**原始字节**（没有则 None）。

    §2026-09-21：播放时把封面显示到频谱区域，就靠这里读（本地文件/已缓存的在线曲）。
    """
    if not _HAS_MUTAGEN or not audio_path or not os.path.isfile(audio_path):
        return None
    try:
        # §8.236：同上，按**真实容器**读（否则 MP4 被命名成 .mp3 时永远读不到封面，
        # 用户就会以为"这首没封面"，再去手动补图 —— 正是写坏的触发路径）
        kind = resolved_kind(audio_path)
        if kind == "mp3":
            from mutagen.id3 import ID3
            for tag in ID3(audio_path).getall("APIC"):
                if tag.data:
                    return bytes(tag.data)
            return None
        if kind == "flac":
            from mutagen.flac import FLAC
            pics = FLAC(audio_path).pictures
            return bytes(pics[0].data) if pics and pics[0].data else None
        if kind == "mp4":
            from mutagen.mp4 import MP4
            # §2026-09-21 代码审查修复：原来写成
            # `MP4(path).tags.get("covr") if MP4(path).tags else None` —— 条件里和
            # 取值里各 `MP4(path)` 一次，等于把整个文件**完整解析两遍**。
            m = MP4(audio_path)
            covr = (m.tags or {}).get("covr")
            return bytes(covr[0]) if covr else None
        if kind in ("ogg", "opus"):
            from mutagen.flac import Picture
            if kind == "opus":
                from mutagen.oggopus import OggOpus as _Cls
            else:
                from mutagen.oggvorbis import OggVorbis as _Cls
            import base64
            blocks = _Cls(audio_path).get("metadata_block_picture") or []
            if blocks:
                return bytes(Picture(base64.b64decode(blocks[0])).data)
            return None
        return None
    except Exception:  # noqa: BLE001
        return None


def embed_cover_bytes_ex(audio_path, data):
    """同 `embed_cover_bytes`，但**带回失败原因**：返回 `(ok, reason)`。

    §2026-09-23（用户）：原来所有失败都吞成 `False`，上层只能笼统报"这个音频格式不支持
    嵌入封面" —— 可**文件被占用 / 只读 / 磁盘满** 也都是 `False`，用户按提示换格式当然
    换不好。这里把真实原因带出来（`reason` 只在失败时非空）。
    """
    if not _HAS_MUTAGEN:
        return False, "缺少 mutagen 组件"
    if not audio_path:
        return False, "没有本地文件"
    if not os.path.isfile(audio_path):
        return False, "文件不存在"
    if not data:
        return False, "图片数据为空"
    if len(data) < 64:
        return False, "图片数据过小（不足 64 字节）"
    ext = os.path.splitext(audio_path)[1].lower()
    try:
        # §8.236：**先看真实容器**，扩展名只用来写错误消息。
        # 旧实现按扩展名分派：`.mp3` 一律走 ID3 —— 遇到"MP4 内容 + .mp3 扩展名"的
        # 文件就会把 ID3v2 头前置到 MP4 前面，`ftyp`/`moov` 被推后 50 KB，
        # 播放器再也找不到 moov，文件当场报废（用户实际踩到）。
        kind = resolved_kind(audio_path)
        if kind not in ("mp3", "flac", "mp4", "ogg", "opus"):
            return False, f"该容器（{ext or kind or '未知'}）不支持嵌入封面"
        return _embed_safely(audio_path, kind, data, _sniff_mime(data))
    except PermissionError as e:
        # 最典型的一种：正在被播放器读着，Windows 不给写句柄
        return False, f"文件被占用（{str(e)[:60]}）"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {str(e)[:60]}"


def embed_cover_bytes(audio_path, data) -> bool:
    """把**内存里的图片字节**嵌入音频标签（§2026-09-21：不再落盘同名 .jpg）。

    返回是否真的嵌入成功；任何失败都返回 False（不影响下载）。
    需要知道**为什么**失败时用 `embed_cover_bytes_ex()`。
    """
    return embed_cover_bytes_ex(audio_path, data)[0]


def embed_cover(audio_path, image_path=None) -> bool:
    """把**图片文件**嵌入音频标签（`image_path` 为空时用与音频同名的 .jpg）。

    返回是否真的嵌入成功；任何失败（mutagen 缺失/格式不支持/图片不存在/写失败）
    都返回 False —— 调用方不必做什么（没封面也不影响播放）。
    """
    if not _HAS_MUTAGEN or not audio_path or not os.path.isfile(audio_path):
        return False
    if not image_path:
        base = os.path.splitext(audio_path)[0]
        for ext in (".jpg", ".jpeg", ".png"):
            if os.path.isfile(base + ext):
                image_path = base + ext
                break
    if not image_path or not os.path.isfile(image_path):
        return False
    try:
        with open(image_path, "rb") as f:
            data = f.read()
    except Exception:  # noqa: BLE001
        return False
    return embed_cover_bytes(audio_path, data)
