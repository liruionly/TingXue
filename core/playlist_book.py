# -*- coding: utf-8 -*-
"""多个本地播放列表（选项卡）的管理者。

设计要点（为什么这么做，而不是"每个列表一个 Playlist 对象"）
-----------------------------------------------------------
全应用（引擎、信息区、列表窗、电平表）都持有**同一个** `Playlist` 实例并按它接线。
如果给每个列表各建一个 `Playlist`，切页时就得把引擎、窗口、频谱那一堆信号**全部重连**
—— 任何一处漏接都是隐蔽的回归。

所以这里换一种更稳的做法：`Playlist` 始终是"**当前列表的视图**"，
`PlaylistBook` 负责在切页时把内容**整块搬进搬出**：

    切页 = 把 live 的内容存回旧槽位 → 把新槽位的内容装进 live → 发一次 changed

对上层来说什么都没变（引用的还是同一个 Playlist 对象），零改线。

持久化：列表名 + 文件路径存进本项目配置文件（`MusicPlayer_Config.json` 的
`local_lists` 键），重启后自动恢复。只存路径不存时长（时长启动后会重新探测）。
"""
import os

from PySide6.QtCore import QObject, QTimer, Signal

from core.playlist import MediaItem


class PlaylistBook(QObject):
    """多个本地列表的集合 + 当前页切换。"""

    lists_changed = Signal()      # 列表集合变化（新增/删除/改名/排序）
    active_changed = Signal(int)  # 当前选项卡变化

    # 选项卡命名（用户 §2026-09-20："「默认」文本修改为本地列表，后续为「本地列表」+序号"）。
    # 注意 `NEW_PREFIX` 与 `DEFAULT_NAME` 用同一个字面量：第 1 个列表叫「本地列表」，
    # 之后是「本地列表2」「本地列表3」…（`unique_new_name` 从 count()+1 开始试）。
    DEFAULT_NAME = "本地列表"      # 首个选项卡的名字
    NEW_PREFIX = "本地列表"        # 新增选项卡的名字前缀：本地列表2 / 本地列表3 …
    LEGACY_NAMES = ("默认",)       # 旧版本的首个列表名；恢复时迁移成 DEFAULT_NAME
    _SAVE_DELAY_MS = 700
    _MAX_LISTS = 50                # 防呆上限（配置被手改坏时不至于卡死界面）

    def __init__(self, live, parent=None):
        super().__init__(parent)
        self._live = live
        self._slots = [self._blank(self.DEFAULT_NAME)]
        self._active = 0
        self._switching = False    # 切页期间抑制"回存"
        self._restoring = False    # 恢复配置期间不发信号/不落盘
        # AUD-043：路径 → 条目列表的索引（时长回填用），槽位内容变化时置空重建
        self._path_index = None

        # live 内容一变就把当前槽位同步过来，并排队落盘
        live.changed.connect(self._on_live_changed)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self.flush)

    # ================================================== 基础查询
    @staticmethod
    def _blank(name):
        return {"name": str(name), "items": [], "index": -1}

    def count(self) -> int:
        return len(self._slots)

    def active_index(self) -> int:
        return self._active

    def names(self) -> list:
        return [s["name"] for s in self._slots]

    def name(self, i) -> str:
        return self._slots[i]["name"] if 0 <= i < len(self._slots) else ""

    def active_name(self) -> str:
        return self.name(self._active)

    # ================================================== 同步 live ↔ 槽位
    def save_active(self):
        """把 live 的当前内容写回它所属的槽位"""
        if not (0 <= self._active < len(self._slots)):
            return
        snap = self._live.snapshot()
        self._slots[self._active]["items"] = snap["items"]
        self._slots[self._active]["index"] = snap["index"]
        self._slots[self._active]["name"] = self._live.name
        self._path_index = None        # AUD-043：条目对象可能已换，索引重建

    def _on_live_changed(self):
        if self._switching or self._restoring:
            return
        self.save_active()
        self._schedule_save()

    def _schedule_save(self):
        if not self._restoring:
            self._save_timer.start(self._SAVE_DELAY_MS)

    # ================================================== 切换
    def set_active(self, i) -> bool:
        """切到第 i 个列表（内容整块换进 live）。返回是否真的切了。"""
        try:
            i = int(i)
        except Exception:  # noqa: BLE001
            return False
        if not (0 <= i < len(self._slots)) or i == self._active:
            return False
        self.save_active()                     # 旧页先存好
        self._switching = True
        try:
            self._active = i
            slot = self._slots[i]
            self._live.load(slot["items"], slot["index"], name=slot["name"])
        finally:
            self._switching = False
        self.active_changed.emit(self._active)
        self._schedule_save()
        return True

    # ================================================== 增 / 改 / 删 / 排序
    def unique_new_name(self) -> str:
        """生成不与现有重名的默认名：列表2 / 列表3 …（删掉再建也不会撞名）"""
        used = set(self.names())
        n = self.count() + 1
        while f"{self.NEW_PREFIX}{n}" in used:
            n += 1
        return f"{self.NEW_PREFIX}{n}"

    def add_list(self, name=None, activate=True) -> int:
        """新增一个空列表，返回它的下标；默认切过去"""
        if self.count() >= self._MAX_LISTS:
            return -1
        nm = (str(name).strip() if name else "") or self.unique_new_name()
        self._slots.append(self._blank(nm))
        self._path_index = None
        new_i = len(self._slots) - 1
        self.lists_changed.emit()
        if activate:
            self.set_active(new_i)
        else:
            self._schedule_save()
        return new_i

    def rename(self, i, name) -> bool:
        try:
            i = int(i)
        except Exception:  # noqa: BLE001
            return False
        nm = (str(name or "")).strip()
        if not (0 <= i < len(self._slots)) or not nm:
            return False
        if self._slots[i]["name"] == nm:
            return False
        # AUD-014：与 `custom_lists.rename()` 的重名策略保持一致 —— 不悄悄产生
        # 两个同名选项卡，自动加序号（"工作" → "工作 (2)"）。
        names = {s["name"] for j, s in enumerate(self._slots) if j != i}
        if nm in names:
            base, k = nm, 2
            while f"{base} ({k})" in names:
                k += 1
            nm = f"{base} ({k})"
        self._slots[i]["name"] = nm
        if i == self._active:
            self._live.name = nm
        self.lists_changed.emit()
        self._schedule_save()
        return True

    def remove(self, i) -> bool:
        """删除第 i 个列表。只剩一个时拒绝（否则界面会没有选项卡可选）。"""
        try:
            i = int(i)
        except Exception:  # noqa: BLE001
            return False
        if not (0 <= i < len(self._slots)) or len(self._slots) <= 1:
            return False
        was_active = (i == self._active)
        del self._slots[i]
        self._path_index = None
        if was_active:
            # 删的是当前页 → 落到**前一个**（没有前一个就落到第一个），并重新装载内容
            self._active = max(0, i - 1)
            self._switching = True
            try:
                slot = self._slots[self._active]
                self._live.load(slot["items"], slot["index"], name=slot["name"])
            finally:
                self._switching = False
            self.active_changed.emit(self._active)
        elif i < self._active:
            self._active -= 1
        self.lists_changed.emit()
        self._schedule_save()
        return True

    def move(self, src, dst) -> bool:
        """拖拽排序：把第 src 个选项卡移到 dst 位置。

        关键点：当前页要**跟着它自己那个槽位走**。做法是先按"对象身份"记住当前槽位，
        挪完位置后再按身份查回它的新下标 —— 比按名字/下标推断都可靠
        （名字可能重复、下标在挪动后本身就变了）。
        这样用户把当前选项卡拖到别处，界面仍停在同一个列表上。
        """
        try:
            src, dst = int(src), int(dst)
        except Exception:  # noqa: BLE001
            return False
        n = len(self._slots)
        if not (0 <= src < n and 0 <= dst < n) or src == dst:
            return False
        # 先记住"当前页是哪个对象"（取之前防越界：`_active` 可能是 -1）
        active_slot = (self._slots[self._active]
                       if 0 <= self._active < len(self._slots) else None)
        s = self._slots.pop(src)
        self._slots.insert(dst, s)
        if active_slot is not None:
            # 按**对象身份**查回新下标。§2026-09-21 代码审查修复：原来写的是
            # `self._slots.index(active_slot)` —— `list.index` 是按 `==` 比较的，
            # 而槽位元素是 dict，**两个内容相同的列表**（改名成同名 + 同样的条目/下标）
            # 会互相"相等"，于是 index() 返回的是**第一个**相等项 → 拖完选项卡后
            # 当前页串到另一个列表上（内容张冠李戴）。
            self._active = next((i for i, x in enumerate(self._slots)
                                 if x is active_slot), self._active)
        self.lists_changed.emit()
        self._schedule_save()
        return True

    def append_items(self, dest, items) -> int:
        """§8.228（用户 2026-11-02）：把一批条目**追加到第 dest 个列表的末尾**（不切页）。

        入参通常是组合根刚从 live 里摘下来的 `MediaItem`（同一批对象）。
        这里**不做去重**：用户是主动"移动"，目标列表里已有同名文件也该如实出现，
        否则会出现"点了移动到却没看到那一首"。
        """
        try:
            dest = int(dest)
        except Exception:  # noqa: BLE001
            return 0
        self.save_active()            # 保证调用方刚改过的 live 已回写到当前槽位
        if not (0 <= dest < len(self._slots)) or dest == self._active:
            return 0
        n = 0
        for it in items or []:
            if isinstance(it, MediaItem):
                self._slots[dest]["items"].append(it)
                n += 1
        if n:
            self._path_index = None
            self._schedule_save()
        return n

    # ================================================== 持久化
    def snapshot(self) -> dict:
        """导出为可 JSON 化结构（名字 + 文件路径 + 时长 + 当前下标）

        为什么要把**时长**也存下来（用户 §2026-09-20："歌曲时长不能正确显示"）：
        以前只存路径，恢复出来的 `MediaItem` 时长全是 0 → 列表整列显示 `00:00`，
        而"加入列表"那条路才会去探测 —— 于是**重启之后所有时长都变成 00:00**，
        要重新添加一遍才正常。现在时长随列表落盘，恢复即正确显示；
        只有确实没有时长的条目（新加的、上次没探完的）才需要重新探测（见 `_parse`）。
        """
        self.save_active()
        lists = []
        for s in self._slots:
            items = [it for it in s["items"] if getattr(it, "file_path", "")]
            lists.append({"name": s["name"],
                          "index": int(s["index"]),
                          "paths": [it.file_path for it in items],
                          "durs": [round(float(getattr(it, "duration", 0) or 0), 3)
                                   for it in items]})
        return {"active": int(self._active), "lists": lists}

    def flush(self):
        """立即落盘（退出前调用，绕过防抖）"""
        if self._restoring:
            return
        try:
            import config
            cfg = config.av_load_config_strict()
            if cfg is None:
                # 主/备都解析失败：绝不能拿“只有 local_lists”的空配置覆盖整份设置（AUD-006）
                try:
                    import utils
                    utils.write_log("[歌本] 配置主/备均损坏，已跳过本次写入以免覆盖设置")
                except Exception:  # noqa: BLE001
                    pass
                return
            cfg["local_lists"] = self.snapshot()
            config.av_save_config(cfg)
        except Exception:  # noqa: BLE001
            pass

    def restore(self, data=None):
        """从配置恢复。任何异常/脏数据都退回"只有一个默认列表"，绝不让界面起不来。"""
        self._restoring = True
        self._path_index = None
        try:
            if data is None:
                try:
                    import config
                    data = (config.av_load_config() or {}).get("local_lists")
                except Exception:  # noqa: BLE001
                    data = None
            slots = self._parse(data)
            if not slots:
                slots = [self._blank(self.DEFAULT_NAME)]
            self._slots = slots
            try:
                act = int((data or {}).get("active", 0))
            except Exception:  # noqa: BLE001
                act = 0
            self._active = max(0, min(act, len(self._slots) - 1))
            slot = self._slots[self._active]
            self._live.load(slot["items"], slot["index"], name=slot["name"])
        except Exception:  # noqa: BLE001
            self._slots = [self._blank(self.DEFAULT_NAME)]
            self._active = 0
            self._live.load([], -1, name=self.DEFAULT_NAME)
        finally:
            self._restoring = False

    def _parse(self, data):
        """把配置里的 local_lists 解析成槽位；非法输入返回空列表"""
        if not isinstance(data, dict):
            return []
        raw = data.get("lists")
        if not isinstance(raw, list) or not raw:
            return []
        out = []
        for item in raw[:self._MAX_LISTS]:
            if not isinstance(item, dict):
                continue
            nm = str(item.get("name") or "").strip() or self.unique_name_for(out)
            if nm in self.LEGACY_NAMES:
                nm = self.DEFAULT_NAME        # 旧版的「默认」→「本地列表」（见 DEFAULT_NAME 说明）
            paths = item.get("paths")
            paths = paths if isinstance(paths, list) else []
            durs = item.get("durs")
            durs = durs if isinstance(durs, list) else []
            items = []
            for k, p in enumerate(paths):
                if not isinstance(p, str) or not p:
                    continue
                # 时长：新格式随列表一起存；旧配置没有这个键 → 得 0，启动后由
                # `Project._probe_missing_durations()` 补探（不会一直停在 00:00）。
                d = 0.0
                if k < len(durs):
                    try:
                        d = max(0.0, float(durs[k] or 0))
                    except Exception:  # noqa: BLE001
                        d = 0.0
                # 注意：这里**不**过滤"文件不存在"——移动硬盘/网络盘暂时不在时，
                # 路径要留着，插回来就能直接播（列表行会照常显示）。
                items.append(MediaItem(file_path=p, duration=d))
            try:
                idx = int(item.get("index", -1))
            except Exception:  # noqa: BLE001
                idx = -1
            out.append({"name": nm, "items": items, "index": idx})
        return out

    def unique_name_for(self, existing):
        """给已有槽位列表生成不重名的默认名"""
        used = {s["name"] for s in existing}
        n = len(existing) + 1
        while f"{self.NEW_PREFIX}{n}" in used:
            n += 1
        return f"{self.NEW_PREFIX}{n}"

    # ================================================== 统计
    def apply_duration(self, path, seconds):
        """把探测到的时长写回**所有槽位**里同路径的条目，返回改了几条。

        为什么不能只改当前页（用户 §2026-09-20："歌曲时长不能正确显示"）：探测是异步的
        （串行队列，每个文件最多等 4s），用户很可能在探测完成前就切到了别的列表 ——
        只改 live 的话那次结果就随着切页丢了，而"本次会话已排过队的路径"又不会再排一次，
        于是切回来时那一首**永远是 00:00**。

        槽位与 live 里放的是**同一批 MediaItem 对象**（`save_active` 是浅拷贝、
        `load` 直接把槽位的 items 交给 live），所以这里改完，live 那边也跟着变。
        """
        try:
            d = max(0.0, float(seconds or 0))
        except Exception:  # noqa: BLE001
            return 0
        if not path:
            return 0
        # AUD-043：按路径索引回填，避免每个探测结果都全槽位扫描（启动探测上千首时
        # 是 O(总曲目数)/次）。索引在槽位内容变化时置空，下次调用会重建。
        idx = self._path_index
        if idx is None:
            idx = {}
            for s in self._slots:
                for it in s.get("items") or []:
                    p = getattr(it, "file_path", "")
                    if p:
                        idx.setdefault(p, []).append(it)
            self._path_index = idx
        hits = idx.get(path) or []
        for it in hits:
            it.duration = d
        n = len(hits)
        if n:
            self._schedule_save()      # 让补探到的时长也尽快落盘（下次启动直接就是对的）
        return n

