# -*- coding: utf-8 -*-
"""播放列表模型（单分区版）。

从 AVPlayer 的 `PlaybackZone` / `MediaItem` 抽出**音频那一半**：视频列表、大屏绑定、
亮度、输出路由等全部去掉。单分区固定用 zone_id="A"。

保持与原实现同名的字段（`audio_volume` / `audio_start` / `audio_end` /
`online_track_title` / `audio_loop_mode`），这样从 AVPlayer 搬过来的音频引擎与信息区
逻辑可以少改甚至不改。
"""
import os

from PySide6.QtCore import QObject, Signal

# 循环模式（与原 AVPlayer 完全一致）
LOOP_ORDER = ("list", "one", "once", "shuffle", "none")
LOOP_LABELS = {
    "list": "列表循环",
    "one": "单曲循环",
    "once": "单曲播放",
    "shuffle": "随机播放",
    "none": "顺序播放",
}
LOOP_ICONS = {
    "list": "repeat",
    "one": "repeat_1",
    # §2026-09-23（用户第 6 条）："「单曲播放」图标更改为 arrow_right_to_line"。
    # 原来的 `arrow_big_right`（一个粗右箭头）单看像是"下一首"，与「单曲播放=播完就停」
    # 的语义对不上；`arrow_right_to_line`（箭头撞上竖线）一眼就是"到此为止"。
    "once": "arrow_right_to_line",
    "shuffle": "shuffle",
    "none": "arrows_right",
}


class MediaItem:
    """一条音频（只存路径，不复制文件）。

    `audio_volume` / `audio_start` / `audio_end` 是条目级播放参数（目前没有独立的
    UI 入口，起播时读取）：音量 None = 跟随总音量；区间 (start, end) 用于区间循环。
    """

    def __init__(self, file_path="", file_name="", duration=0.0,
                 audio_volume=None, audio_start=0.0, audio_end=None):
        self.file_path = file_path
        self.file_name = file_name or (os.path.basename(file_path) if file_path else "")
        self.duration = duration                      # 秒（0=未知，待探测回填）
        self.audio_volume = audio_volume              # 0-100 或 None（跟随总音量）
        self.audio_start = audio_start                # 秒
        self.audio_end = audio_end                    # 秒 或 None（到末尾）
        self.missing = False                          # 运行时标记：文件不存在

    def duration_text(self) -> str:
        try:
            d = int(self.duration or 0)
        except Exception:  # noqa: BLE001
            d = 0
        if d <= 0:
            return "00:00"
        return f"{d // 60:02d}:{d % 60:02d}"

    def copy(self):
        return MediaItem(file_path=self.file_path, file_name=self.file_name,
                         duration=self.duration, audio_volume=self.audio_volume,
                         audio_start=self.audio_start, audio_end=self.audio_end)


class Playlist(QObject):
    """单分区播放列表：内容变化/当前曲变化用信号通知 UI。"""

    changed = Signal()             # 列表增删/清空/顺序变化
    current_changed = Signal(int)  # 当前曲下标变化
    mode_changed = Signal(str)     # 循环模式变化

    ZONE_ID = "A"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.zone_id = self.ZONE_ID
        self.display_name = "音乐"
        # 选项卡上显示的名字（多列表用）。改它只影响标题，不影响任何播放逻辑。
        self.name = "默认"
        self.audio_playlist = []        # list[MediaItem]（沿用原名，便于搬运代码）
        self.current_audio_index = -1
        self.audio_volume = 100         # 总音量
        self.audio_mute = False
        self.audio_loop_mode = "list"   # 默认列表循环
        self.online_track_title = ""    # 在线曲名（为空=本地曲/未播放）
        self.bind_audio_device_id = ""  # 输出设备 id（""=默认设备）

    # ---------------------------------------------------------------- 取值
    @property
    def current_audio(self):
        if 0 <= self.current_audio_index < len(self.audio_playlist):
            return self.audio_playlist[self.current_audio_index]
        return None

    def __len__(self):
        return len(self.audio_playlist)

    # ---------------------------------------------------------------- 增删
    def add_files(self, paths):
        """批量加入本地文件（去重同路径；返回实际加入数）"""
        # AUD-015：Windows 大小写/斜杠不同也算同一文件
        exist = {os.path.normcase(os.path.abspath(it.file_path))
                 for it in self.audio_playlist if it.file_path}
        added = 0
        for p in paths or []:
            if not p or not os.path.isfile(p):
                continue
            ap = os.path.abspath(p)
            if os.path.normcase(ap) in exist:
                continue
            exist.add(os.path.normcase(ap))
            self.audio_playlist.append(MediaItem(file_path=ap))
            added += 1
        if added:
            if self.current_audio_index < 0:
                self.current_audio_index = 0
                self.current_changed.emit(self.current_audio_index)
            self.changed.emit()
        return added

    def remove_many(self, indexes):
        """批量删除（下标集合）；返回删除条数"""
        idx = sorted({int(i) for i in (indexes or []) if i is not None}, reverse=True)
        n = 0
        before = 0                      # 删掉的项里有多少个排在"当前曲"之前
        for i in idx:
            if 0 <= i < len(self.audio_playlist):
                self.audio_playlist.pop(i)
                if i < self.current_audio_index:
                    before += 1
                n += 1
        if n:
            # 同上：当前下标整体前移"被删且排在我前面"的个数（-1 表示"无当前曲"，不越界）
            self.current_audio_index = max(-1, self.current_audio_index - before)
            if self.current_audio_index >= len(self.audio_playlist):
                self.current_audio_index = len(self.audio_playlist) - 1
            self.current_changed.emit(self.current_audio_index)
            self.changed.emit()
        return n

    def replace_audio(self, index, item):
        """就地替换一条（§8.219：转换为 MP3 后保持原位置）。

        只发 `changed`（行数、当前下标的含义都没变），所以不需要 `current_changed`。
        """
        if not (0 <= index < len(self.audio_playlist)) or not isinstance(item, MediaItem):
            return False
        self.audio_playlist[index] = item
        self.changed.emit()
        return True

    def clear_audio(self):
        self.audio_playlist.clear()
        self.current_audio_index = -1
        self.online_track_title = ""
        self.current_changed.emit(self.current_audio_index)
        self.changed.emit()

    # ---------------------------------------------------------------- 整块换内容
    def snapshot(self):
        """导出内容快照（切换选项卡前保存当前列表用）"""
        return {"items": list(self.audio_playlist),
                "index": int(self.current_audio_index)}

    def load(self, items, index=-1, name=None):
        """整块换掉列表内容（切换选项卡用）。

        与逐项 `add_audio` 的区别：这里**只发一次** `changed`/`current_changed`，
        避免切页时列表被重建十几次；同时清掉在线曲名（新列表还没在播任何东西）。

        `items` 里可以是 `MediaItem`，也可以直接给**路径字符串**（会就地转成 MediaItem）。
        原先只接受 MediaItem 且不做校验，传字符串时会一路静默通过、直到某个
        `item.file_path` 才炸（探针踩过），这里补上转换。

        `index` 越界/为负时：列表非空则取 0（与"加入文件后自动指向第一首"的既有行为一致），
        空列表则取 -1。
        """
        norm = []
        for it in (items or []):
            if isinstance(it, MediaItem):
                norm.append(it)
            elif isinstance(it, str) and it:
                norm.append(MediaItem(file_path=it))
        self.audio_playlist = norm
        if name is not None:
            self.name = str(name)
        n = len(self.audio_playlist)
        try:
            idx = int(index)
        except Exception:  # noqa: BLE001
            idx = -1
        if idx < 0 or idx >= n:
            idx = 0 if n else -1
        self.current_audio_index = idx
        self.online_track_title = ""
        self.current_changed.emit(self.current_audio_index)
        self.changed.emit()

    def move_many(self, rows, dst):
        """拖动排序（§8.199 用户："本地列表项应能拖拽顺序"）：把 `rows` 整块挪到 `dst`。

        `rows` 是**拖动前**的 0 基行号（多选拖时是多个，按升序整块搬）；
        `dst` 是**把这些行拿出去之后**的目标下标 —— 与 `ui_reorder_list` 的落点约定一致，
        所以这里不用再算偏移。

        当前曲按**对象身份**跟着走：拖排序只该换顺序，不该把"正在播的那首"换成别的歌
        （`current_audio_index` 因此要重新定位，否则高亮/下一首全错一行）。
        """
        n = len(self.audio_playlist)
        idx = sorted({int(r) for r in (rows or []) if 0 <= int(r) < n})
        if not idx or len(idx) == n:
            return False
        dst = max(0, min(int(dst), n - len(idx)))
        if idx == list(range(idx[0], idx[0] + len(idx))) and dst == idx[0]:
            return False                  # 原地放回：不折腾界面
        cur = self.current_audio
        drop = set(idx)
        moved = [self.audio_playlist[i] for i in idx]
        rest = [it for i, it in enumerate(self.audio_playlist) if i not in drop]
        rest[dst:dst] = moved
        self.audio_playlist = rest
        if cur is not None:
            for i, it in enumerate(rest):
                if it is cur:
                    self.current_audio_index = i
                    break
        self.changed.emit()
        self.current_changed.emit(self.current_audio_index)
        return True

    def move_item(self, src, dst):
        """拖动排序（单行）：把 src 移到 dst 位置（保持当前曲不变）"""
        return self.move_many([src], dst)

    # ---------------------------------------------------------------- 播放位置
    def set_current_index(self, index):
        if 0 <= index < len(self.audio_playlist) and index != self.current_audio_index:
            self.current_audio_index = index
            self.current_changed.emit(index)

    # ---------------------------------------------------------------- 循环模式
    def cycle_loop_mode(self) -> str:
        """按 列表循环 → 单曲循环 → 单曲播放 → 随机播放 → 顺序播放 轮转"""
        cur = self.audio_loop_mode if self.audio_loop_mode in LOOP_ORDER else "list"
        self.audio_loop_mode = LOOP_ORDER[(LOOP_ORDER.index(cur) + 1) % len(LOOP_ORDER)]
        self.mode_changed.emit(self.audio_loop_mode)
        return self.audio_loop_mode

    def loop_label(self) -> str:
        return LOOP_LABELS.get(self.audio_loop_mode, "列表循环")

    def loop_icon(self) -> str:
        return LOOP_ICONS.get(self.audio_loop_mode, "repeat")

    # ---------------------------------------------------------------- 音量
    def set_volume(self, v):
        try:
            self.audio_volume = max(0, min(100, int(v)))
        except Exception:  # noqa: BLE001
            return
