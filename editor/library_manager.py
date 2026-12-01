# -*- coding: utf-8 -*-
"""音乐剪辑的**波形缓存**（§8.207 从懒图 `core/library_manager.py` 裁剪）。

独立剪辑版把缓存写在程序目录下的「音乐库/.waveforms」，而听雪没有"音乐库"目录、
也不该在安装目录里新建一个 —— 这里改放**持久化数据目录**（`config.AV_PERSIST_DIR`），
键仍是 `MD5(路径 + 修改时间)`，与文件内容一一对应。接口名保持原样，调用方不用改。
"""
import os
import json
import hashlib

import config


def _cache_dir() -> str:
    d = os.path.join(config.AV_PERSIST_DIR, "editor", "waveforms")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:  # noqa: BLE001
        pass
    return d


def music_wave_file(music_path: str) -> str:
    """波形缓存文件路径（MD5(路径+修改时间)，规避中文/非法字符）"""
    mtime = 0
    try:
        mtime = int(os.path.getmtime(music_path))
    except Exception:  # noqa: BLE001
        pass
    key = hashlib.md5(f"{music_path}_{mtime}".encode("utf-8")).hexdigest()
    return os.path.join(_cache_dir(), f"{key}.wave")


def load_music_wave(music_path: str):
    """读取波形缓存；无缓存或损坏返回 None"""
    p = music_wave_file(music_path)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        peaks = data.get("peaks")
        if isinstance(peaks, list) and peaks and \
                all(isinstance(v, (int, float)) for v in peaks):
            return [float(v) for v in peaks]
    except Exception:  # noqa: BLE001
        pass
    return None


def save_music_wave(music_path: str, peaks) -> None:
    """保存波形缓存（失败静默：缓存只是加速，不影响剪辑）"""
    try:
        p = music_wave_file(music_path)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"peaks": [round(float(v), 4) for v in peaks]}, f)
    except Exception:  # noqa: BLE001
        pass
