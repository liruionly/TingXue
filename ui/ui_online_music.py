# -*- coding: utf-8 -*-
"""
在线音乐搜索播放对话框（外部音源桥接 / 洛雪 userApi 生态）

入口：主窗体"工具 → 在线音乐"。支持按平台搜索歌曲、双击播放到指定分区（A/B）
的音频输出。基于 tools/lx-source-bridge 的 Node HTTP 服务（core/lx_bridge 管理）。

架构：
- 搜索 / 取播放URL 均在后台线程执行（core.lx_bridge 的 HTTP 调用为阻塞式），
  通过 Qt 信号投递回主线程更新 UI，避免卡界面。
- 播放走分区 ZonePlayer.play_audio_url()，复用 AVPlayer 音频输出与分区主音量。
- 无边框自绘窗口：标题栏含 A/B 分区切换按钮（背景色随分区色）+ 最小化/最大化/关闭。
- 下载时弹出"保存文件"对话框（可编辑文件名），选择结果持久化到配置 audio_download_dir（后续默认沿用）。
- 关闭窗口时停止在线音乐播放。
"""
import html
import os
import re
import shutil
import tempfile
import threading
import time

from PySide6.QtCore import (
    Qt, Signal, QObject, QTimer, QSize, QEvent, QStringListModel,
    QThread, QRunnable, QThreadPool, QRectF, QPoint,
)
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QComboBox, QPushButton,
    QListWidget, QListWidgetItem, QLabel, QWidget, QToolButton, QMenu, QSlider,
    QFileDialog, QCheckBox, QFrame, QGraphicsDropShadowEffect,
    QTabBar, QStackedWidget, QCompleter, QLineEdit, QListView, QAbstractItemView,
    QScrollArea,
)
from PySide6.QtGui import QColor, QIcon, QPalette, QPixmap, QPainter, QPainterPath

import config
import core.lx_bridge as lxbridge
# §2026-11-09：搜索联想（直连各平台建议词接口，不经过音源桥）
import core.search_tip as search_tip

# §项 I 本地音频缓存（播放成功后整首落盘 → 下次零网络秒播；3 次启动后自动清除）。
# 与 lx_bridge/lx_url_cache 同款双路导入，避免同一模块被加载成两份实例（状态不一致）。
try:
    import lx_audio_cache as _audio_cache
except ImportError:
    from core import lx_audio_cache as _audio_cache
try:
    import pic_embed as _pic_embed
except ImportError:  # pragma: no cover
    from core import pic_embed as _pic_embed
# §2026-09-23 在线收藏（用户数据，落盘 AV_PERSIST_DIR/online_favorites.json）
try:
    import online_favorites as _fav
except ImportError:  # pragma: no cover
    from core import online_favorites as _fav
# §8.189 在线**播放历史**（用户数据，落盘 AV_PERSIST_DIR/online_history.json）
try:
    import play_history as _hist
except ImportError:  # pragma: no cover
    from core import play_history as _hist
# §2026-11-07 在线**歌单收藏**（用户数据，落盘 AV_PERSIST_DIR/online_playlists.json）
try:
    import online_playlists as _plsave
except ImportError:  # pragma: no cover
    from core import online_playlists as _plsave
# 2.0 M3：自定义列表（在线 + 本地混合，用户数据）
try:
    import custom_lists as _clist
except ImportError:  # pragma: no cover
    from core import custom_lists as _clist
# 2.0 M5.5：当前列表（影子列表）持久化
try:
    import current_list as _curlist
except ImportError:  # pragma: no cover
    from core import current_list as _curlist
# §8.259：封面兜底（平台原生拿不到时按曲名/歌手跨平台搜一张）
try:
    import cover_art as _cover_art
except ImportError:  # pragma: no cover
    from core import cover_art as _cover_art
# 2.0 M4：全局下载服务（任务记录 + 后台执行；切页/关页不断）
try:
    from core import download_service as _dl_service
except ImportError:  # pragma: no cover
    import download_service as _dl_service
# §8.250「歌手」选项卡：本地只增不减的歌手索引 + 头像字节缓存
try:
    import artist_cache as _artist_cache
except ImportError:  # pragma: no cover
    from core import artist_cache as _artist_cache
try:
    import artist_cover as _artist_cover
except ImportError:  # pragma: no cover
    from core import artist_cover as _artist_cover
# 2.0 M0：颜色令牌统一到 `core/theme.py`，本窗的 `_theme_colors()` 只做转发
try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme
# 2.0 M1：页面构建函数拆到 `ui/online/pages.py`（交互逻辑暂留本类，M2 再按页搬）
try:
    from ui.online import pages as _pages
except ImportError:  # pragma: no cover
    from online import pages as _pages
# 2.0 M1b：各页交互逻辑搬到 `ui/online/page_*.py`（Mixin，方法体零改动）
try:
    from ui.online import page_artist, page_playlist, page_chart
except ImportError:  # pragma: no cover
    from online import page_artist, page_playlist, page_chart
# 用户 2026-11-11：历史/收藏/歌单等大列表只给视口附近挂行控件，打开不再卡一下
try:
    from ui_lazy_rows import LazyRowWidgets
except ImportError:  # pragma: no cover
    from ui.ui_lazy_rows import LazyRowWidgets
from ui_frameless_dialog import (
    ChineseLineEdit, FramelessMixin, FramelessDialog, FramelessWindow,
)
# §2026-09-23：确认框必须用本项目的无边框消息框（中文按钮、样式统一）——
# 直接用 `QMessageBox` 会弹出英文按钮 + 系统边框（见 ui_frameless_msgbox 的说明）。
try:
    from ui_frameless_msgbox import FramelessInputBox, FramelessMessageBox
except ImportError:  # pragma: no cover
    from ui.ui_frameless_msgbox import FramelessInputBox, FramelessMessageBox
# §8.199：收藏列表要能拖拽排序（与本地列表共用同一个控件，见 ui_reorder_list 的说明）
from ui_reorder_list import ReorderListWidget, RowWidgetDelegate
# 2026-11-23（用户）：「▶播放此列表」按钮（三角大一号、正文小一号、悬停强调色）
try:
    from ui_play_list_btn import PlayListButton
except ImportError:  # pragma: no cover
    from ui.ui_play_list_btn import PlayListButton
# AUD-135：单行省略标签统一到公共控件
try:
    from ui_elide_label import ElideLabel
except ImportError:  # pragma: no cover
    from ui.ui_elide_label import ElideLabel
from utils import window_control_icon, write_log

# 外壳阴影留白（必须与 ui/ui_tiled_window.py 的 SHADOW_MARGIN 一致 —— 三窗口拼接
# 是按"内容边缘"对齐的，留白不一致就会错位）
_TILE_MARGIN = 10

# §项 G：在线流"起播校验"窗口（秒）。实测可用直链首帧音频 0.1~0.3s 就到；
# 取址成功但超过该窗口仍无 duration/position → 判定该直链不可用，换源。
_FO_VERIFY_S = 6.0

# §项 H：一次点播最多换源多少步。用户源有十几个（2026-09-19 反馈），8 步不够走遍，
# 故默认 20（配合服务端单曲桶突发 24 次 ≈ "4 次点播 + 20 次换源"）。
_FO_MAX_DEFAULT = 20
# §项 H：换源总时长上限（秒）。步数放宽到 20 后，若每步都吃满 9s 取址预算会拖到 3 分钟，
# 所以再加一道墙钟兜底：超过它就停止换源（失败源头多时会提前因"无源可试"快速收敛）。
_FO_TOTAL_BUDGET_S = 45.0

# §2026-09-23（用户第 4 条）：收藏列表"提前解析下一首链接"的重试次数。用户明确要求
# **重试 3 次，如失效则跳过** —— 3 次都拿不到地址就记成"失效"，续播时跳过这一首。
_FAV_PREFETCH_TRIES = 3

# 2026-11-17（用户）：听够 30 秒才写播放历史；听够 90 秒才算"喜欢"
# （在历史条目上打 `liked`，给「猜你喜欢」画像当强偏好；收藏仍由用户手动点）。
_LISTEN_HISTORY_MS = 30 * 1000
_LISTEN_LIKE_MS = 90 * 1000
# 单次 tick 允许计入的进度增量上限：正常播放 500ms；拖进度条跳变（>2s）不计入
_LISTEN_MAX_DELTA_MS = 2000

# 平台 key → 显示名；下拉只显示「已加载音源支持的 ∩ 有搜索器的平台」
# （mg 咪咕老接口已 301 失效、新接口需 sign 签名，暂不提供搜索器，故不列入）
#
# ⚠ **这个字典的键序就是下拉顺序**（用户 §2026-09-23："平台顺序调整一下：酷狗音乐、
# 网易云音乐、酷我音乐、腾讯音乐、聚合搜索"）。榜单/歌单的平台下拉也照这个顺序，
# 只是不含聚合（见 `_chart_platform_keys()`）。桥接侧 `search.js::SEARCHERS` 的键序
# 必须与它一致 —— 聚合搜索按那份键序拼接结果。
_PLATFORM_NAMES = {
    "kg": "酷狗音乐",
    "wy": "网易云音乐",
    "kw": "酷我音乐",
    "tx": "腾讯音乐",
}


def _plat_name(p) -> str:
    """平台码 → 中文名（本地收藏条目不在下拉里，只在这里显示）"""
    return "本地" if p == "local" else _PLATFORM_NAMES.get(p, p or "")

# §2026-09-23（用户："洛雪还有个聚合，那是啥？"）：**聚合搜索**。
#
# 它不是平台、也不提供内容 —— 是搜索时的一次"多搜几次再拼起来"：并发搜全部平台，
# 结果按平台顺序拼接（同一首歌跨平台会各留一条），每行标出自己来自哪个平台。
# 这样"换源"就变成了"换一行"：某条链坏了，旁边就有别的平台的副本 —— 这正是
# 洛雪那边"一直点歌速度还不错"的原因（详见 `tools/lx-source-bridge/search.js::searchMulti`）。
#
# 与洛雪的两处对齐：① 'all' 固定**排在最后**（洛雪是 `sources.push('all')`）；
# ② 它是平台下拉里的一个普通选项，不是单独的入口。
_AGG_KEY = "all"
_AGG_LABEL = "聚合搜索"
# 行内"平台小标签"用短名：聚合结果里同一首歌会多条并列，必须能一眼分清来源
_PLATFORM_SHORT = {"kw": "酷我", "wy": "网易", "kg": "酷狗", "tx": "腾讯",
                   "mg": "咪咕", "xm": "虾米", "local": "本地"}
_LIMIT = 30
# 分页窗口：最多同时显示的页码按钮数（居中滚动窗口，第 6 页时第 1 页自动隐藏）
_PAGER_WINDOW = 5

# §2026-09-23（用户第 1 条：各平台榜单）—— 「排行榜」页左栏宽度。
#
# 页签文案是**「排行榜」**（用户第 2 轮："榜单文本改名为排行榜"）；代码里的标识仍用
# `chart` / `_chart_*`（英文里 chart 就是排行榜），不跟着改 —— 改名会牵动 100 多处，
# 而"文本"与"标识"分开本来就是这个项目的既有做法（如 `fav_list` 对应的页签叫「收藏」）。
#
# 口径来自用户："我大致看了下，90%的榜单都在 6 个汉字以内，绝大部分在 8 个汉字以内，
# 极少部分在 8 个汉字以上，所以左栏能显示 8 个汉字即可，太长的截断即可，有悬浮文字
# 可以兜底。" 按正文 12px 算 8 字 ≈ 96px，加左右内边距与竖直滚动条 ≈ 130px。
# 这一栏加上布局间距（8px）= 138px，正好抵掉旧单窗口抽屉宽度从 450 涨到 588 的量，
# 这样"右栏仍与原来的搜索结果一样宽"（用户："右栏为现在的尺寸"）。
_CHART_LEFT_W = 130
# 一张榜一次取多少首。各平台接口上限不同（酷我 rn / 酷狗 pagesize / 腾讯 num），
# bridge 侧统一夹到 ≤100；网易那条老接口不接受分页，是一次给全再本地截。
_CHART_LIMIT = 100

# 标题栏页签顺序（用户 §2026-09-23 第 3 条）：在线音乐 → 歌单 → 排行榜 → 收藏。
# §8.189（用户 2026-09-29）：再加「历史」，放在「收藏」**右侧**。
# **元组顺序即页签顺序**，加页/换序只改这一行。
#
# 为什么用"页键"而不是裸下标：页签下标、内容区（`stack`）下标、`_active_list()` 该返回
# 哪个列表 —— 这三者必须永远一致。上一轮加「榜单」时就是靠"下标 2"散落在几处，加一页
# 要改好几处（`_active_list` 那次就差点漏）。改成页键后，插页只动 `_PAGES`。
_PAGES = (
    ("search", "在线音乐"),
    # §2026-11-07（用户："收藏和历史合并 合并后叫「我的列表」，该选项卡放置于「歌单」选项卡左侧"）
    ("mylist", "我的列表"),
    ("playlist", "歌单"),
    ("chart", "排行榜"),
    ("artist", "歌手"),          # §8.250（用户 2026-11-07）
)

# §8.297（用户）：各页进入时底部状态栏的说明文案（我的列表按其子页单独处理）
_PAGE_STATUS = {
    "search": "搜索你想听的歌",
    "playlist": "网友分享的歌单",
    "chart": "各大平台排行榜",
    "artist": "搜索你喜欢的歌手",
}


# --------------------------------------------------------------- 歌手页（§8.250）
# 用户（2026-11-07）："『歌手』选项卡其实最终是按『歌手』搜索歌曲……完全可以一次把歌手
# 在线缓存到本地，每次打开软件联网时更新一次就行……头像：在线取头像 + 热门歌曲封面 +
# 字母兜底。" 展示形态选的是「头像网格 + 字母索引」。
#
# 三个小部件都在这里：一个下载信号、一个取图任务、一个刷新线程。

# 头像尺寸（用户 2026-11-07："歌手图标太小了，尺寸增大 20%"）：
# 72 → 86（+19.4%），格子与行高同步放大，保持四周留白比例不变。
_ARTIST_ICON = 86
_ARTIST_CELL_W = 108
_ARTIST_CELL_H = 132
_ARTIST_RADIUS = 12
# 「刷新头像」换平台的顺序（用户 2026-11-07："屏蔽现有平台、换下一个平台取"）：
# 酷狗 → 网易云 → 腾讯 → 酷我 → 转回酷狗。只换"歌手头像"这一层，**不**下降去取热歌封面/字母。
_ARTIST_COVER_CYCLE = ("kg", "wy", "tx", "kw")
# 双击歌手取热歌的平台优先级（用户 2026-11-07）：网易云 → 腾讯 → 酷狗 →（都失败）退回按名字搜。
_ARTIST_SONG_PLATFORMS = ("wy", "tx", "kg")
_ARTIST_SONG_LIMIT = 100
# 平台短名（状态行/标题用）。与 `tools/lx-source-bridge/search.js::PLATFORM_NAMES` 同义。
_PLATFORM_LABEL = {"wy": "网易云", "tx": "腾讯", "kg": "酷狗", "kw": "酷我"}
# 界面侧只认信号，不直接碰线程/网络，避免"工作线程里改控件"那类崩溃。

class _ArtistCoverSignals(QObject):
    """头像下载完成（工作线程 → 主线程），参数是**歌手名**与字节。"""
    done = Signal(str, bytes)


class _ArtistRotateSignals(QObject):
    """「换平台刷新头像」单独一路信号。

    不能跟懒加载共用 `done`：进页时排队的懒加载任务可能正好在刷新期间完成，
    两边都按歌手名，无法区分是谁结束的（实测会串台——刷新提示会显示成懒加载的结果）。
    """
    rotated = Signal(str, bytes)


def _artist_norm(name):
    return "".join(str(name or "").lower().split())


def _artist_rotate_order(current):
    """"刷新头像"本轮要试的平台顺序：**屏蔽当前来源平台**，从它的下一个开始。

    例（用户给的口径）：头像来自酷狗 → 依次试 网易云/腾讯/酷我；来源是酷我 → 转回酷狗。
    来源未知（老缓存没有旁注）→ 从轮换表头开始。
    """
    cur = str(current or "").lower()
    try:
        i = _ARTIST_COVER_CYCLE.index(cur)
    except ValueError:
        return list(_ARTIST_COVER_CYCLE)
    return list(_ARTIST_COVER_CYCLE[i + 1:]) + list(_ARTIST_COVER_CYCLE[:i])


def _artist_cover_candidates(name, cover, platform):
    """头像候选链（用户 2026-11-07 的口径）：

    ① 歌手列表自带的头像（`cover`）；
    ② **失败换源**：搜歌手，找同名（归一化后相等）的那条，否则取第一条；
    ③ **失败取最热歌曲封面**：先原平台搜歌取第一条，再换另一个平台；
    ④ 都以失败告终 → 由界面画"字母兜底"。
    """
    urls = []

    def add(u):
        u = str(u or "").strip()
        if u.startswith("http") and u not in urls:
            urls.append(u)

    add(cover)
    try:
        res = lxbridge.artist_search(name, limit=5)
        rows = (res or {}).get("list") or []
        best = next((r for r in rows if _artist_norm(r.get("name")) == _artist_norm(name)),
                    rows[0] if rows else None)
        if best:
            add(best.get("cover"))
    except Exception:  # noqa: BLE001
        pass
    first, other = (platform or "wy"), ("tx" if platform != "tx" else "wy")
    for plat in (first, other):
        try:
            songs = lxbridge.search(plat, name, limit=1)
            if songs:
                add(songs[0].get("cover"))
                break
        except Exception:  # noqa: BLE001
            pass
    return urls


def _platform_of_url(url):
    """按域名反推"这张图是哪个平台的"（记进头像旁注，供下次刷新时屏蔽该平台）。"""
    u = str(url or "").lower()
    if "126.net" in u or "music.163.com" in u:
        return "wy"
    if "gtimg.cn" in u or "y.qq.com" in u or "qq.com" in u:
        return "tx"
    if "kugou.com" in u:
        return "kg"
    if "kuwo.cn" in u:
        return "kw"
    return ""


class _ArtistCoverTask(QRunnable):
    """一张头像的取图任务：名字键缓存 → 候选链（见 `_artist_cover_candidates`）。

    先查"按名字"的磁盘缓存；没有才依次试候选 URL，成功那份按名字落盘。
    自动退出、失败不抛 —— 工作线程里任何异常都不能影响界面。
    """

    def __init__(self, name, cover, platform, signals):
        super().__init__()
        self._name = name
        self._cover = cover
        self._platform = platform
        self._sig = signals

    def run(self):
        data = b""
        try:
            key = _artist_cover.name_key(self._name)
            data = _artist_cover.read(key) or b""
            if not data:
                for url in _artist_cover_candidates(self._name, self._cover, self._platform):
                    data = _artist_cover.fetch(url, cache=False)
                    if data:
                        _artist_cover.write(key, data, source=_platform_of_url(url))
                        break
        except Exception:  # noqa: BLE001
            data = b""
        # 窗口可能已经关了（任务还在池里跑）——发射目标被销毁时 Qt 会抛
        # `RuntimeError: Signal source has been deleted`，在 QRunnable 里没人接就会
        # 直接终止进程。这里吞掉即可。
        try:
            self._sig.done.emit(self._name, data or b"")
        except RuntimeError:
            pass


class _ArtistCoverRotateTask(QRunnable):
    """右键「刷新头像」：**屏蔽当前头像来源平台**，换下一个平台重新取一张（§8.250）。

    用户（2026-11-07）："当此歌手已有头像时，点击刷新排除掉现有头像源直接换平台取，
    但不会下降层级取热歌封面和字母……刷新到最后一个酷我后，再刷新则又重新开始从酷狗取。"

    所以这里**只**走"搜同名歌手拿头像"这一层（`artist_search(platform=…)`），
    取不到就保持原图（不画字母、不拿热歌封面顶替）。
    """

    def __init__(self, name, current, signals):
        super().__init__()
        self._name = name
        self._current = current
        self._sig = signals

    def run(self):
        data = b""
        src = ""
        try:
            key = _artist_cover.name_key(self._name)
            for plat in _artist_rotate_order(self._current):
                try:
                    res = lxbridge.artist_search(self._name, limit=5, platform=plat)
                except Exception:  # noqa: BLE001
                    continue
                rows = (res or {}).get("list") or []
                best = next((r for r in rows
                             if _artist_norm(r.get("name")) == _artist_norm(self._name)),
                            rows[0] if rows else None)
                url = str((best or {}).get("cover") or "")
                if not url.startswith("http"):
                    continue
                data = _artist_cover.fetch(url, cache=False)
                if data:
                    src = plat
                    _artist_cover.write(key, data, source=src)
                    break
        except Exception:  # noqa: BLE001
            data = b""
        try:                                    # 同 `_ArtistCoverTask`：窗口已关就不要发射
            self._sig.rotated.emit(self._name, data or b"")
        except RuntimeError:
            pass


class _PlCoverSignals(QObject):
    """歌单封面下载完成（工作线程 → 主线程），参数是封面 URL 与字节。"""
    done = Signal(str, bytes)


class _PlCoverTask(QRunnable):
    """取一张歌单封面（§2026-11-07 第四轮：歌单页改成封面网格）。

    走 `artist_cover.fetch` 那条"按 URL 落盘"的缓存：歌单封面 URL 是稳定的，
    同一张卡第二次进页（或翻回去）就不必再联网。
    """

    def __init__(self, url, signals):
        super().__init__()
        self._url = url
        self._sig = signals

    def run(self):
        data = b""
        try:
            data = _artist_cover.fetch(self._url) or b""
        except Exception:  # noqa: BLE001
            data = b""
        try:                                    # AUD-088：窗口已关/切页时不发射
            self._sig.done.emit(self._url, data)
        except RuntimeError:
            pass


class _ArtistSongsThread(QThread):
    """双击歌手 → 后台按 **网易云 → 腾讯 → 酷狗** 的顺序取该歌手的热歌。

    每家都是"先用名字搜到歌手 id、再按 id 直取热歌"（`lxbridge.artist_songs`）——
    用户 2026-11-07 问的正是这一点：有固定列表，不需要按名字搜歌。
    三家都空/失败 → `result=None`，界面侧退回"切到在线音乐按名字搜"。
    """

    done = Signal(int, str, object)      # token, 歌手名, {platform, songs} 或 None

    def __init__(self, name, token=0, parent=None):
        super().__init__(parent)
        self._name = name
        self._token = token

    def run(self):
        result = None
        for plat in _ARTIST_SONG_PLATFORMS:
            if self.isInterruptionRequested():
                return
            try:
                res = lxbridge.artist_search(self._name, limit=5, platform=plat)
                rows = (res or {}).get("list") or []
                best = next((r for r in rows
                             if _artist_norm(r.get("name")) == _artist_norm(self._name)),
                            rows[0] if rows else None)
                aid = str((best or {}).get("id") or "")
                if not aid:
                    continue
                data = lxbridge.artist_songs(plat, aid, page=1, limit=_ARTIST_SONG_LIMIT)
                songs = (data or {}).get("songs") or []
                if songs:
                    result = {"platform": plat, "songs": songs,
                              "artist": (best or {}).get("name") or self._name}
                    break
            except Exception:  # noqa: BLE001
                continue
        if not self.isInterruptionRequested():
            # AUD-088：与两个头像任务一致 —— 关窗后信号宿主已销毁时 emit 会抛
            # RuntimeError，在 QThread/QRunnable 里逃逸可能直接终止进程。
            try:
                self.done.emit(self._token, self._name, result)
            except RuntimeError:
                pass


class _ArtistCoverSyncThread(QThread):
    """**软件打开后**在后台把缺的头像慢慢补齐（用户 2026-11-07："缩略图在每次打开软件时
    自动后台懒下载同步"）。

    只做"直链头像"这一步（最便宜、覆盖绝大多数），失败的留给进页后的按需任务去走完整
    候选链；已缓存的直接跳过，所以稳态下这个线程几乎瞬间跑完。用 `msleep` 限速，
    不跟用户正在看的那些图抢带宽。
    """

    def __init__(self, parent=None):
        super().__init__(parent)

    def run(self):
        try:
            rows = [r for r in _artist_cache.artists() if (r.get("cover") or "")]
        except Exception:  # noqa: BLE001
            return
        for r in rows:
            if self.isInterruptionRequested():
                return
            try:
                key = _artist_cover.name_key(r.get("name"))
                if _artist_cover.read(key):
                    continue
                data = _artist_cover.fetch(r.get("cover"), cache=False)
                if data:
                    _artist_cover.write(key, data, source=r.get("platform") or "")
            except Exception:  # noqa: BLE001
                pass
            self.msleep(180)


# AUD-091：退出时 2s 内没收住的歌手后台线程不能继续挂成对话框的子对象 ——
# 父对象销毁时会触发 "QThread: Destroyed while thread is still running"（Qt 可能直接
# abort）。这里先把它们从窗口生命周期摘出来，由模块级注册表持有，跑完自动回收。
_ORPHAN_THREADS = set()


def track_orphan_thread(th):
    """把一个后台 QThread 交给模块级注册表，`finished` 后自动 `deleteLater`。"""
    _ORPHAN_THREADS.add(th)

    def _done():
        _ORPHAN_THREADS.discard(th)
        try:
            th.deleteLater()
        except RuntimeError:
            pass

    try:
        th.finished.connect(_done)
    except Exception:  # noqa: BLE001
        pass
    return th


class _ThreadCancel:
    """把 `QThread.isInterruptionRequested()` 适配成 `is_set()`（AUD-152）。

    `artist_cache.refresh()` 只要求一个带 `is_set()` 的对象，这样关窗/退出时
    `requestInterruption()` 就能让 A-Z 与补齐段停下来。
    """

    def __init__(self, th):
        self._th = th

    def is_set(self):
        return bool(self._th.isInterruptionRequested())


class _ArtistRefreshThread(QThread):
    """后台刷新歌手缓存（A-Z × 网易/腾讯），结果 `(changed, ok, errs)` 回主线程。"""

    done = Signal(object)

    def __init__(self, force=False, parent=None):
        super().__init__(parent)
        self._force = force

    def run(self):
        try:
            res = _artist_cache.refresh(force=self._force,
                                        cancel_event=_ThreadCancel(self))
        except Exception as e:  # noqa: BLE001
            res = (0, 0, [str(e)[:120]])
        try:                                    # AUD-088：窗口已销毁时不发射
            self.done.emit(res)
        except RuntimeError:
            pass

# §2026-09-23（用户第 3 轮：歌单）—— 「歌单」页的几个尺寸/口径。
# §2026-11-07 第四轮：歌单页推倒重做（仿洛雪：搜索行 → 分类/排序/平台行 → 封面网格 → 详情页），
# 原来的 130px 左栏（`_PL_LEFT_W`）不再使用。
# 卡片格子：封面 160×90（16:9）+ 标题 + 作者·数量；3 列刚好铺满 588 宽的抽屉。
_PL_CELL_W = 176
_PL_CELL_H = 148
_PL_COVER_W = 160
_PL_COVER_H = 90
_PL_COVER_RADIUS = 8
# 详情页信息行左侧的封面：**保持 16:9**（用户 2026-11-08："歌单列表是横版长方形，
# 这里变成了竖版的，图片被截取了很多，应还保持歌单列表的封面尺寸比例（这里不缺空间）"）。
# 行高 100，上下各留 14 → 72 高；按 16:9 得 128 宽。
_PL_DETAIL_COVER_W = 128
_PL_DETAIL_COVER_H = 72
# 底部那排页码按钮（窗口宽了，放 5 个）
_PL_PAGER_WINDOW = 5
# 歌单列表每页多少条：**按网格视口实时算**（列数 × 行数，见 `_pl_page_size`）。
# 用户（2026-11-08）："歌单每页显示的数量现在好像是固定20个……窗口尺寸现在每行显示6个，
# 4行，那么最后一行就是2个……能否根据窗口尺寸计算显示多少个？"
# 下面两个只是兜底/上限：
_PL_PAGE_LIST = 30          # 视口还没布局（0×0）时的默认值（与桥接侧默认一致）
_PL_PAGE_MAX = 50           # 一页最多 50 条（与 `playlistSearch` 的平台上限对齐）

# §2026-11-07 第五轮：「我的列表」左栏宽度。用户："左边约 150px，为各列表名称项"。
# 与排行榜左栏（`_CHART_LEFT_W`=130）同一种左右结构，只是这一栏要放「我的收藏（N）」
# 「历史试听（N）」这类带计数的标题，130 会被省略号吃掉，故按用户口径取 150。
_MYLIST_LEFT_W = 150

# §2026-11-07 第四轮：在线音乐页**不再有**「歌曲/歌单」切换按钮（用户要求解耦）——
# 搜歌留在「在线音乐」，搜歌单搬到「歌单」页自己的搜索行。
_SEARCH_MODE_SONG = "song"

# §2026-09-23（第 4 轮）"这次会话内的小缓存"上限（条）。
# 用户："榜单列表应能缓存，加快下次打开速度（洛雪应该是有缓存，软件关闭清空）"——
# 所以是**进程内**缓存：不放配置文件、退出即没了（与 §8.96 那个"写盘的 URL 缓存"是两回事）。
_MEM_CACHE_MAX = 80

# §2026-09-23（第 6 轮，用户第 1 条）：搜索页的**返回历史栈**深度上限。
# 栈里每个快照**只存引用**（歌曲列表本来就是 `_mem_cache` 里那几个对象），
# 所以一层只多几十字节 + 一个 list 外壳；30 层连一页歌单的零头都不到。
_NAV_STACK_MAX = 30

# 搜索按钮浮在搜索框**内部右端**时，右边要留出的文字内边距（像素）。
# 运行时按按钮的实际宽度再算（见 `_layout_search_btn`），这里只是兜底下限。
_SEARCH_BTN_MIN_PAD = 34

# §2026-09-23 搜索结果每行那个自定义控件（`setItemWidget`）里挂的东西，存在 item data 上：
#   · 按钮直接用 item data 引用（不用另建"行→按钮"的注册表，列表清空时一并释放）；
#   · 收藏页每行存自己的收藏键，便于"取消收藏"时精确定位（下标会随增删漂移）。
#
# ⚠ **role 分配表 —— 加新 role 必须往下排，别复用**：
#   +0 歌曲/歌单字典 · +1 时长文本 · +3 收藏按钮 · +4 下载按钮 · +5 收藏键 · +6 加列表按钮
#   · +7 **行控件本体**（`_ROLE_ROW`）· +8 这一行是歌单（`_ROLE_PL_ROW`）
#   踩过的坑：第 4 轮给"歌单行"打标记时顺手写了 `+7`，跟已有的 `_ROLE_ROW` 撞在一起 ——
#   于是 `item.data(+7)` 拿到的是行控件（非 None），`_on_play` 的守卫把**所有歌**都挡了。
_ROLE_FAV_BTN = Qt.UserRole + 3      # 行 → 收藏按钮
_ROLE_DL_BTN = Qt.UserRole + 4       # 行 → 下载按钮
_ROLE_FAV_KEY = Qt.UserRole + 5      # 收藏页行 → 收藏键（平台:id）
_ROLE_ADD_BTN = Qt.UserRole + 6      # 行 → 「添加到本地列表」按钮
_ROLE_ROW = Qt.UserRole + 7          # 行 → 行控件本体（主题切换时重刷图标）
_ROLE_PL_ROW = Qt.UserRole + 8       # 行 → 这一行是**歌单**（不是歌，双击别去播它）
_ROW_H = 42                          # 每行高度（行内放 22px 按钮 + 上下各 10px）
_ROW_BTN = 22                        # 行内小图标按钮边长
# §8.308（用户："对齐本地项和在线项的时长列"）：行尾那一列固定同宽 ——
# 本地项放"文件大小"、在线项放"下载按钮"，宽度不同的话时长列右边缘就会两边错开。
_ROW_TAIL_W = 64


def _safe_int(value, default=0):
    """AUD-100：配置/旧数据里的时长、计数可能是 "03:45"、"245.5s"、None。

    与 `custom_lists._safe_int` 同口径（支持 int/float/`mm:ss`），非法值回 default。
    """
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return default
    s = str(value or "").strip().rstrip("sS秒").strip()
    if not s:
        return default
    try:
        return int(float(s))
    except (TypeError, ValueError):
        pass
    try:
        parts = s.split(":")
        if len(parts) == 2:
            return int(float(parts[0]) * 60 + float(parts[1]))
        if len(parts) == 3:
            return int(float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2]))
    except (TypeError, ValueError):
        return default
    return default


def _fmt_dur(ms):
    if not ms or ms <= 0:
        return ""
    sec = round(ms / 1000.0)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _dur_ms_of_song(song) -> int:
    """歌曲/收藏条目的时长（毫秒）。

    在线条目本来就是毫秒；**本地文件**（收藏页/当前列表里的 `platform=local`）
    存的是秒，直接按毫秒解释就会显示成 00:00（用户 2026-11-11："我的收藏全是
    0 秒"）。这里统一折算，调用方永远按毫秒用。
    """
    s = song or {}
    try:
        v = float(s.get("duration") or 0)
    except Exception:  # noqa: BLE001
        return 0
    if v <= 0:
        return 0
    if (s.get("platform") == "local" or s.get("__local__")) and v < 100000:
        v *= 1000.0
    return int(v)


def _fmt_ms(ms):
    """进度时间 mm:ss（ms 为毫秒）"""
    ms = max(0, int(ms or 0))
    sec = ms // 1000
    return f"{sec // 60:02d}:{sec % 60:02d}"


# ============================================================ §8.225 下载完成状态行
# 用户 2026-11-02：状态行改版 —— 路径只写一次（路径里本来就有文件名）、补文件大小、
# 歌词/封面各给一个「OK/错误」（绿/红），不再罗列歌词文件名与失败原因。
_OK_COLOR = "#3cba54"      # 醒目绿（两套主题下都够亮）
_ERR_COLOR = "#d9534f"     # 醒目红


def _fmt_size_mb(nbytes):
    """文件大小 → MB 文本：个位数保留两位（1.86MB），否则一位（35.1MB）。"""
    try:
        mb = float(nbytes or 0) / (1024.0 * 1024.0)
    except Exception:  # noqa: BLE001
        return ""
    if mb <= 0:
        return ""
    return f"{mb:.2f}MB" if mb < 10 else f"{mb:.1f}MB"


def _q_short(q):
    """音质 key → 状态行用的**短名**（§8.228 用户："（高品mp3）…等信息文本不用显示"）。

    `lx_bridge.quality_label` 是给下拉框用的，带「（高品 mp3）」「（无损）」这类括注；
    状态行只要"码率/格式本身"（320K、FLAC、FLAC 24bit…），所以把括号段切掉。
    未知音质原样返回，新档位不加代码也能显示。
    """
    try:
        label = (lxbridge.quality_label(q) if lxbridge else "") or (q or "")
    except Exception:  # noqa: BLE001
        label = q or ""
    for sep in ("（", "("):
        i = label.find(sep)
        if i > 0:
            label = label[:i]
    return label.strip()


def _ok_bad(ok, label):
    """状态行里的「歌词/封面 OK|错误」片段 —— 只给 OK/错误 着色，标签用默认色"""
    color = _OK_COLOR if ok else _ERR_COLOR
    return f'{label} <span style="color:{color}">{"OK" if ok else "错误"}</span>'


def _status_line(text, marks):
    """纯文本状态 + 着色标记 → QLabel 富文本（没有标记时保持纯文本，免得转义）"""
    if not marks:
        return text
    return html.escape(text) + "".join(" " + m for m in marks)


# ============================================================ §8.217 下载/播放校验
# 用户 2026-11-01 第 3、4 条：在线列表"不播放直接下载/加入列表"时，各平台容易出错 ——
# 酷狗容易下到坏文件、别的平台容易下到**时长不符的另一个版本**。所以下载后与元数据
# 时长比对；在线播放起播成功后同样比对一次，不符就换源。
#
# 容差取「适中」：max(5 秒, 5%)。差几秒的同版本（前后奏差异）不换，差几十秒的
# （现场版/DJ 版/串烧）才是真错版本。
_DL_TOL_MIN_S = 5.0
_DL_TOL_RATIO = 0.05
# 下载最多换这么多个音源（含首次）；坏文件删掉重下，时长不符但能播的留作兜底。
_DL_MAX_SOURCES = 3
# 小于这个字节数基本是坏文件 / 防盗链占位页（与 lx_bridge 的 300KB 下限同口径取更低，
# 短歌（<1 分钟的低码率 mp3）也可能只有 ~200KB，所以真正判坏靠下面的"读不出时长"）。
_DL_MIN_BYTES = 64 * 1024


def _duration_tolerance(expect_s):
    """时长容差（秒）：max(5 秒, 5%)"""
    return max(_DL_TOL_MIN_S, _DL_TOL_RATIO * max(0.0, float(expect_s or 0)))


def _probe_audio_duration(path):
    """读文件真实时长（秒）；坏文件/读不到返回 0.0。

    走剪辑模块的 `audio_editor.probe_duration`（ffmpeg -i 解析，不依赖 ffprobe），
    与剪辑窗、波形用的是同一个二进制，所以"能读出时长"就等价于"这个文件能解码"。
    """
    try:
        from editor import audio_editor as _ae
    except Exception:  # noqa: BLE001
        try:
            import audio_editor as _ae
        except Exception:  # noqa: BLE001
            return 0.0
    try:
        return float(_ae.probe_duration(path))
    except Exception:  # noqa: BLE001
        return 0.0


def _decode_audio_ok(path):
    """真解码 2 秒（§8.224：只对无损档用）；环境缺剪辑模块时**放行**（已有魔数/时长校验）。

    与 `_probe_audio_duration` 的区别：那个只解析头部，截断/坏帧也可能报出时长；
    这个真解码，能识别"头正常、音频流已损坏"的文件。
    """
    try:
        from editor import audio_editor as _ae
    except Exception:  # noqa: BLE001
        try:
            import audio_editor as _ae
        except Exception:  # noqa: BLE001
            return True
    try:
        return bool(_ae.decode_ok(path, seconds=2.0))
    except Exception:  # noqa: BLE001
        return False


def _check_downloaded(path, expect_ms=0, quality=""):
    """校验下载结果：(ok, 实际秒数, 说明)。

    四条判据：
      · 坏文件 —— 文件不存在/过小/ffmpeg 读不出时长 → 直接判坏（实际秒数 0）；
      · 假无损 —— `quality` 声称 flac/flac24bit/hires (=24bit) 但文件头不是 `fLaC`
        → 同样判坏（`quality` 必须是**音源实际声称的音质**，不能传"用户想要的那个"，
        否则音源诚实降级给的 mp3 会被反复误判）；
      · 解码失败（§8.224）—— 无损档位文件头正常，但 ffmpeg 真解码 2 秒报错（截断/坏帧）
        → 同样判坏；只对无损档做，避免对 mp3 的误杀与额外耗时；
      · 时长不符 —— 与元数据偏差超过容差 → 判"版本不对"（实际秒数 > 0，仍能播）。
    """
    try:
        size = os.path.getsize(path) if path and os.path.isfile(path) else 0
    except Exception:  # noqa: BLE001
        size = 0
    if size < _DL_MIN_BYTES:
        return False, 0.0, f"文件过小（{size} 字节），疑似坏文件"
    actual = _probe_audio_duration(path)
    if actual <= 0:
        return False, 0.0, "读不出音频时长，疑似坏文件"
    try:
        lxbridge.assert_lossless_file(path, quality)
    except Exception as e:  # noqa: BLE001
        # §8.223：伪装无损的音源降级 → 当坏文件处理（会被删除并换源重下）
        return False, 0.0, str(e) or "不是真正的无损文件（疑似假无损）"
    if lxbridge.is_lossless_quality(quality) and not _decode_audio_ok(path):
        return False, 0.0, "无损音频解码失败（文件头正常但音频流已损坏）"
    exp = max(0.0, float(expect_ms or 0) / 1000.0)
    if exp <= 0:
        return True, actual, ""        # 没有元数据时长可比 → 只做坏文件校验
    tol = _duration_tolerance(exp)
    if abs(actual - exp) > tol:
        return False, actual, (f"时长不符（元数据 {_fmt_dur(expect_ms)}，"
                               f"实际 {_fmt_dur(actual * 1000)}，容差 {tol:.0f}s）")
    return True, actual, ""


def _silent_remove(path):
    """删文件（失败只吞掉；调用方负责把原因写进日志）"""
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except Exception:  # noqa: BLE001
        pass


def _url_file_key(url):
    """直链"文件指纹"：netloc + 文件名（**去掉会变动的 token/query**）。

    用途：实测 13 个音源解析同一首歌只得到 4 条不同直链，而"同一条链"的 token 每次
    都不同（`/b44eb30.../6aae68e2/resource/...`）。要判断"换源是不是还是同一条链接"，
    必须按 host+文件名 比较，比较整串 URL 会永远得出"不同"。
    """
    try:
        from urllib.parse import urlparse
        u = urlparse(url or "")
        name = (u.path or "").rsplit("/", 1)[-1]
        return f"{u.netloc}/{name}"
    except Exception:  # noqa: BLE001
        return (url or "")[:80]


# ============================================================ §8.223 T3 跨平台同音质补源
# 同平台音源换尽仍失败时，去**其它平台**找这首歌的同名副本再试（柠檬音乐
# `tryCrossPlatformSameQuality` 的做法）。匹配规则照抄
# `C:\Temp\lemon\lemon-muisc-main\server\utils\crossPlatformMatch.js`：
# 规范化（小写、去括号内容、去空白）后按曲名/歌手打分，低于 60 分不认。
_CROSS_MIN_SCORE = 60
# 最多再试几个**平台**（每个平台内部仍按 _DL_MAX_SOURCES 换源）。
# 取 2：失败路径本来就已经拖了 3 次，再翻三个平台的收益远小于耗时。
_DL_CROSS_ROUNDS = 2


def _normalize_match_text(s):
    """匹配用文本规范化：小写、去掉（…）/[…] 里的版本说明、去掉所有空白。"""
    s = str(s or "").lower()
    s = re.sub(r"[（(].*?[）)]", "", s)
    s = re.sub(r"[\[【].*?[\]】]", "", s)
    return re.sub(r"\s+", "", s).strip()


def _track_match_score(cand_name, cand_artist, name, artist):
    """曲名+歌手匹配分（与柠檬音乐 `trackNameArtistScore` 同口径）。

    曲名完全相同 +100、包含 +60、否则 0；歌手相同/包含再 +40，只是都有歌手 +5。
    """
    cn, ca = _normalize_match_text(cand_name), _normalize_match_text(cand_artist)
    n, a = _normalize_match_text(name), _normalize_match_text(artist)
    if not cn or not n:
        return 0
    if cn == n:
        score = 100
    elif cn in n or n in cn:
        score = 60
    else:
        return 0
    if a and ca:
        score += 40 if (ca == a or ca in a or a in ca) else 5
    return score


def _song_has_quality(song, quality):
    """该搜索结果是否声明了目标音质（`quality` 为空 = 不限制）。"""
    q = (quality or "").strip().lower()
    if not q:
        return True
    qs = {str(x).strip().lower() for x in (song.get("qualitys") or [])}
    return q in qs


def _find_cross_platform_song(name, artist, quality, exclude_platforms):
    """按平台顺序在其它平台找"同名 + 同音质"的副本；找不到返回 None。

    搜索词顺序与柠檬一致：先"曲名 歌手"，再"曲名"；曲名完全相同（≥100）就不再换词。
    单平台失败（音源没配搜索器/网络错）直接跳到下一个平台，不影响本平台已有的结论。
    """
    name = (name or "").strip()
    if not name:
        return None
    artist = (artist or "").strip()
    keywords = [f"{name} {artist}".strip()] if artist else []
    keywords.append(name)
    for plat in _PLATFORM_NAMES:
        if plat in exclude_platforms:
            continue
        # AUD-089：关键词去重集合必须**按平台独立**。原来放在平台循环外，
        # 第一个平台就把所有关键词耗光，后续平台 `kw in seen_kw` 全命中 → 一次搜索都不发。
        seen_kw = set()
        best, best_score = None, 0
        for kw in keywords:
            if kw in seen_kw:
                continue
            seen_kw.add(kw)
            try:
                rows = lxbridge.search(plat, kw, limit=12)
            except Exception:  # noqa: BLE001
                continue
            for row in rows or []:
                if not _song_has_quality(row, quality):
                    continue
                score = _track_match_score(row.get("name"), row.get("artist"), name, artist)
                if score > best_score:
                    best, best_score = row, score
            if best_score >= 100:
                break
        if best is not None and best_score >= _CROSS_MIN_SCORE:
            return best
    return None


# ============================================================ §8.224 假无损降档重试
# 借鉴 fnos_music_ext：某个无损档位解码/魔数校验失败后，**记住"这首(平台:id)的这个档坏了"**
# （6 小时），后续直接降到下一档，不再反复撞同一堵墙；当前这一次下载则立刻降档重试。
_DL_FAKE_LOSSLESS_MARK = "不是真正的 FLAC"
_DL_BADQ_TTL_S = 6 * 3600
_DL_BADQ_MAX_KEYS = 2000
_dl_badq = {}                  # {(platform, id): {quality: 到期时间戳}}
_dl_badq_lock = threading.Lock()


def _dl_quality_bad(platform, sid, quality):
    """该曲的该音质是否被标记为"坏"（到期自动失效；读取时顺手清理）。"""
    q = (quality or "").strip().lower()
    if not q or not platform or not sid:
        return False
    key = (platform, sid)
    now = time.time()
    with _dl_badq_lock:
        d = _dl_badq.get(key) or {}
        exp = float(d.get(q) or 0)
        if exp > now:
            return True
        if exp:
            d.pop(q, None)
            if not d:
                _dl_badq.pop(key, None)
    return False


def _dl_mark_quality_bad(platform, sid, quality):
    """记住"该曲的该无损档坏了"；表过大时按插入顺序淘汰最旧的一批。"""
    q = (quality or "").strip().lower()
    if not q or not platform or not sid:
        return
    key = (platform, sid)
    with _dl_badq_lock:
        if len(_dl_badq) >= _DL_BADQ_MAX_KEYS:
            for k in list(_dl_badq.keys())[:200]:
                _dl_badq.pop(k, None)
        d = _dl_badq.setdefault(key, {})
        d[q] = time.time() + _DL_BADQ_TTL_S


def _next_lower_quality(cur, qualitys):
    """从歌曲声明的 `qualitys` 里取比 `cur` 低一档的音质；没有更低档返回 ""。

    `cur` 为空（自动音质）时按 `_song_has_quality` 的实际档位来：调用方传 q_actual。
    """
    qs = [str(q).strip() for q in (qualitys or []) if str(q or "").strip()]
    if not qs:
        return ""
    cur_rank = lxbridge.quality_rank(cur) if cur else 10 ** 9
    lower = [q for q in qs if lxbridge.quality_rank(q) < cur_rank]
    if not lower:
        return ""
    return max(lower, key=lxbridge.quality_rank)


class _SrcStatusLabel(QLabel):
    """外部音源状态标签：**不占界面位置**，文本镜像到"平台下拉"的 tooltip 上。

    为什么留这个对象（用户 §2026-09-20："在线音乐窗口 - 刷新音源行删除，把刷新音源按钮
    移动到设置 - 音源管理里去"）：那一行原本是"状态文字 + 刷新音源按钮"，按钮搬去设置后
    整行都该撤掉；但状态文字本身有用 —— 全文十来处 `self.lbl_src.setText(...)` 在报告
    "几个可用/几个失败/是否在冷却/热重载进度"。所以这里不显示、不占位，只把文本转到
    平台下拉的 tooltip 上：鼠标悬停即可看到，调用处一行都不用改（也就不会漏掉某条状态）。
    """

    def __init__(self, owner, text=""):
        super().__init__(owner)
        self._owner = owner
        self._full = text or ""
        self.setVisible(False)
        self.setText(text)

    def setText(self, text):                 # noqa: N802（Qt 命名）
        self._full = str(text or "")
        combo = getattr(self._owner, "combo_platform", None)
        if combo is not None:
            try:
                combo.setToolTip(f"外部音源状态：{self._full}"
                                 "\n（刷新音源：设置 → 音源管理）")
            except Exception:  # noqa: BLE001
                pass

    def text(self):                          # noqa: N802（Qt 命名）
        return self._full


class _ElideLabel(ElideLabel):
    """本模块的省略标签：完整文本放 tooltip（与在线列表/卡片一致）。"""

    def __init__(self, text="", parent=None, mode=Qt.ElideRight):
        super().__init__(text, parent, mode, tooltip=True)


class _Emitter(QObject):
    """后台线程结果投递回主线程"""
    search_done = Signal(object, object)     # (token, songs_or_err)
    url_done = Signal(object, object)        # (token, url_result_or_err)
    download_done = Signal(object, object)   # (token, download_result_or_err)
    cache_done = Signal(object, object)      # (token, 本地缓存落盘结果)（§项 I 后台静默）
    lyric_done = Signal(object, object)      # (token, 缓存歌词结果)（§项 O 后台静默）
    lyric_verify_done = Signal(object, object)  # (token, 歌词纠错结果)（§歌词纠错 后台静默）
    pic_done = Signal(object, object)        # (token, 缓存封面结果)（§2026-09-21 后台静默）
    prefetch_done = Signal(object, object)   # (token, 收藏列表"提前解析下一首"结果)
    recache_done = Signal(object, object)    # (token, 右键「重新缓存」结果)（§8.188）
    boards_done = Signal(object, object)     # (token, 榜单清单)（§2026-09-23「榜单」页左栏）
    chart_done = Signal(object, object)      # (token, 某张榜的歌曲)（§2026-09-23「榜单」页右栏）
    pltags_done = Signal(object, object)     # (token, 歌单分类分组)（§2026-09-23 第 3 轮）
    pllist_done = Signal(object, object)     # (token, 歌单列表某一页)
    plsongs_done = Signal(object, object)    # (token, 某歌单的歌)
    plsearch_done = Signal(object, object)   # (token, 歌单搜索结果)
    sources_done = Signal(object)            # (sources_or_err)
    tip_done = Signal(object, object)        # (token, 搜索联想词列表)（§2026-11-09）
    # §8.310：整首缓存进度（token, 已下字节, 总字节[未知=0]）
    cache_progress = Signal(object, object, object)


_EMITTER = _Emitter()

# AUD-118：区分"调用方没传 zone/editor"与"显式传 None（仅下载/不打开剪辑）"
_UNSET = object()


def _lyric_result_extra(res=None) -> dict:
    """`_save_cache_lyric` 要透传给上层的**富字段**（§歌词纠错闸门靠它们判断）。

    上游 `lx_bridge.fetch_and_save_lyric*` 本来就带回 `matched / tried / bytes /
    hasTranslation`，但 `_save_cache_lyric` 原先只挑了 5 个键（`ok/path/reason/
    viaSource/skipped`）—— 于是上层**无从判断**"命中平台是不是跨平台兜底""第一遍有几个源
    返回""有没有翻译"。这里统一补齐；`skipped=True`（未劳动）的分支给默认值即可。
    """
    r = res if isinstance(res, dict) else {}
    try:
        by = int(r.get("bytes") or 0)
    except Exception:  # noqa: BLE001
        by = 0
    matched = r.get("matched")
    tried = r.get("tried")
    return {"matched": matched if isinstance(matched, dict) else {},
            "tried": tried if isinstance(tried, list) else [],
            "bytes": by,
            "hasTranslation": bool(r.get("hasTranslation"))}


def _read_text_any(path) -> str:
    """读一个文本文件（.lrc 可能是 UTF-8 带 BOM / 无 BOM / GBK，都要认）。

    先试 `utf-8-sig`（本项目默认写法，`save_lyric` 带 BOM），失败再试 `gbk`
    （洛雪/老文件常见），最后兜底 `errors="replace"` —— 绝不抛错打断后台任务。
    """
    if not path or not os.path.isfile(path):
        return ""
    for enc in ("utf-8-sig", "gbk"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except Exception:  # noqa: BLE001
            continue
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            return f.read()
    except Exception:  # noqa: BLE001
        return ""


def _is_manual_lyric(song_key) -> bool:
    """这首歌是否被用户**人工挑过**（§歌词纠错护栏 1：人工选的版本永不覆盖）。

    走**包限定**导入（与 `main._lyric_song_key` / `ui_lyric_search` 必须是同一个模块对象，
    否则会出现"两套内存状态"——§8.72.4 双份模块的老坑）。
    """
    try:
        try:
            from core import lyric_search_cache as _lsc
        except ImportError:  # pragma: no cover
            import lyric_search_cache as _lsc
        return bool(_lsc.is_manual(song_key))
    except Exception:  # noqa: BLE001
        return False


def _lyric_verify_enabled() -> bool:
    """歌词纠错总开关（默认开；`AV_LYRIC_VERIFY=0` 可关，本轮不加设置项）。"""
    return os.environ.get("AV_LYRIC_VERIFY", "1") != "0"


# 第一遍"已经足够好"的分数门槛（与 `lx_bridge._LYRIC_GOOD_SCORE` 同量级，这里更严一点）
_LYRIC_VERIFY_SCORE_GOOD = 0.85
# 时间窗：只在"这条歌词刚拿到后 N 秒内"才起纠错，避免播到一半突然换词
_LYRIC_VERIFY_WINDOW_S = 45.0


def _should_verify_lyric(result) -> tuple:
    """第一遍歌词到手后，**值不值得**再起一次"第二遍全量纠错"？返回 `(bool, 原因)`。

    判据口径与 `lx_bridge._lyric_match_good` 一致（时长当闸门）：
    **不值得（跳过）** —— 第一遍已经完备：
      · 有时间轴 **且** 有逐字（`[wx:]`）**且** 相似度 ≥ 0.85 **且** 时长已知且落在容差内
        **且** 命中的就是起播平台（非跨平台兜底）**且** 第一遍有 ≥2 个源返回（多源交叉过）；
      · 或命中 `LRCLIB` 且分数很高（它是专业歌词库，再扫也难更好）。
    **其余都算值得**（没有时间轴 / 没有逐字 / 跨平台兜底 / 分数偏低 / 时长未知 /
    第一遍只有 ≤1 个源返回）。宁可多扫一次（后台、串行、每首只跑一次），也别漏掉错词。
    """
    matched = result.get("matched") if isinstance(result.get("matched"), dict) else {}
    tried = result.get("tried") if isinstance(result.get("tried"), list) else []
    path = result.get("path") or ""
    try:
        meta = lxbridge.lyric_meta(_read_text_any(path)) if path else {}
    except Exception:  # noqa: BLE001
        meta = {}
    try:
        score = float(matched.get("score") or 0.0)
    except Exception:  # noqa: BLE001
        score = 0.0
    try:
        dur = int(matched.get("durationMs") or 0)
    except Exception:  # noqa: BLE001
        dur = 0
    try:
        tgt = int(result.get("duration") or matched.get("targetMs") or 0)
    except Exception:  # noqa: BLE001
        tgt = 0
    plat = result.get("platform") or ""
    m_plat = matched.get("platform") or ""
    how = matched.get("how") or ""
    # ---- 不值得 ----
    if how == "lrclib" and score >= _LYRIC_VERIFY_SCORE_GOOD:
        return False, f"命中 LRCLIB 且分数高（{score:.2f}）"
    dur_ok = bool(tgt > 0 and dur > 0
                  and abs(dur - tgt) <= lxbridge._lyric_dur_tol_ms(tgt))
    same_plat = bool(m_plat and plat and m_plat == plat)
    if (meta.get("has_time") and meta.get("lxlyric")
            and score >= _LYRIC_VERIFY_SCORE_GOOD and dur_ok and same_plat
            and len(tried) >= 2):
        return False, "第一遍已完备（同平台 + 多源 + 时间轴 + 逐字 + 高分）"
    # ---- 值得 ----
    if not meta.get("has_time"):
        return True, "没有时间轴"
    if not meta.get("lxlyric"):
        return True, "没有逐字（无 [wx:]）"
    if not same_plat:
        return True, f"跨平台兜底（命中 {m_plat or '-'} ≠ 起播 {plat or '-'}）"
    if score < _LYRIC_VERIFY_SCORE_GOOD:
        return True, f"相似度偏低（{score:.2f}）"
    if tgt <= 0:
        return True, "时长未知"
    if len(tried) <= 1:
        return True, f"第一遍只有 {len(tried)} 个源返回"
    return False, "第一遍结果已足够好"


def _verify_cached_lyric(kw) -> dict:
    """§歌词纠错：**第二遍全量取词**，只有"明显更好"才替换已落盘的 .lrc。

    为什么用**临时路径写盘**再比：`fetch_and_save_lyric_any` 是"无条件覆盖"的（洛雪同款），
    直接对着真身写就有"写完了发现不如原来"的窗口。所以让它先把新结果落到一个临时目录，
    我们读回来比对（`lyric_clearly_better`，保守判据），只有确实更好才 `save_lyric` 到真身。
    **不是**"先写后再回滚"——真身在决定之前**一个字节都不动**（护栏 1/2 都靠这一点）。

    护栏（顺序即优先级）：
      1. 用户**人工挑过**这一版（`lyric_search_cache.is_manual`）→ 直接放弃，永不覆盖；
      2. 新版不"明显更好" → 保留原版，日志说明；
      3. `AV_LYRIC_VERIFY=0` → 上层根本不会起这个 worker。

    返回 `{ok, replaced, skipped, reason, dest, path, platform, id, title, song_key,
          matched, tried, old_meta, new_meta}`；**异常一律消化成返回值**（后台静默任务）。
    """
    out = {"ok": False, "replaced": False, "skipped": False, "reason": "",
           "dest": kw.get("dest") or "", "path": kw.get("path") or "",
           "platform": kw.get("platform") or "", "id": kw.get("id") or "",
           "title": kw.get("title") or "", "song_key": kw.get("song_key") or "",
           "matched": {}, "tried": [], "old_meta": {}, "new_meta": {}}
    dest = out["dest"]
    path = out["path"] or (lxbridge.lyric_path_for(dest) if dest else "")
    title = out["title"]
    out["path"] = path
    if not dest or not path:
        out["reason"] = "目标路径为空"
        return out
    # 护栏 1：人工挑过 → 连取词都不必，绝不碰文件
    if _is_manual_lyric(out["song_key"]):
        out["skipped"] = True
        out["reason"] = "用户人工挑过，不介入"
        return out
    old_text = _read_text_any(path)
    old_meta = lxbridge.lyric_meta(old_text)
    out["old_meta"] = old_meta
    target_ms = 0
    try:
        target_ms = int(kw.get("duration") or 0)
    except Exception:  # noqa: BLE001
        target_ms = 0
    tmp_dir = ""
    try:
        tmp_dir = tempfile.mkdtemp(prefix="mp_lv_")
        tmp_audio = os.path.join(tmp_dir, os.path.basename(dest) or "song.mp3")
        try:
            res = lxbridge.fetch_and_save_lyric_any(
                tmp_audio, title, artist=kw.get("artist") or "",
                target_duration=target_ms, full=True,
                encoding=config.lyric_file_format(),
                with_translation=config.download_lyric_translation())
        except Exception as e:  # noqa: BLE001
            out["reason"] = f"全量取词异常：{str(e)[:60]}"
            return out
        if not isinstance(res, dict) or not res.get("ok"):
            out["reason"] = ((res or {}).get("reason") if isinstance(res, dict)
                             else "全量取词返回异常")
            if isinstance(res, dict):
                out["matched"] = res.get("matched") or {}
                out["tried"] = res.get("tried") or []
            return out
        out["matched"] = res.get("matched") or {}
        out["tried"] = res.get("tried") or []
        new_text = _read_text_any(res.get("path") or "")
        new_meta = lxbridge.lyric_meta(new_text)
        out["new_meta"] = new_meta
        if not new_text:
            out["reason"] = "全量结果为空"
            return out
        try:
            new_score = float((res.get("matched") or {}).get("score") or 0.0)
        except Exception:  # noqa: BLE001
            new_score = 0.0
        try:
            old_score = float(kw.get("old_score") or 0.0)
        except Exception:  # noqa: BLE001
            old_score = 0.0
        # 护栏 2：只有"明显更好"才换（保守判据，见 lx_bridge.lyric_clearly_better）
        if not lxbridge.lyric_clearly_better(new_meta, old_meta, target_ms=target_ms,
                                            new_score=new_score, old_score=old_score):
            out["reason"] = "新版未明显更好，保留原版"
            return out
        saved = lxbridge.save_lyric(new_text, dest, encoding=config.lyric_file_format())
        if not saved:
            out["reason"] = "新版写入失败，保留原版"
            return out
        out.update({"ok": True, "replaced": True, "path": saved,
                    "bytes": int(res.get("bytes") or 0),
                    "reason": "明显更好，已替换"})
        return out
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _save_cache_lyric(dest, platform="", song_id="", title="", album_id=None, source=None,
                      require_audio=True, artist="", duration_ms=0):
    """§项 O：给**已落盘的音频**补一份同名 .lrc（缓存目录与下载目录通用）。

    调用点：① 播放成功后的整首缓存（worker 的 `cache` 分支）；② 播放**已有缓存**时发现
    缺歌词补一份；③ **§项 P 起播就单独取歌词**（`lyric_pre` 分支，传 `require_audio=False`）。
    下载歌曲那条路（`download` 分支）直接调 `lx_bridge.fetch_and_save_lyric`，
    不经过本函数（它要额外处理音质纠错改名后的同步改名）。

    `require_audio=False`：**不要求音频文件已存在**，只按 `dest` 推出同名 .lrc 就写。
    这是"播放时顺手存歌词"能提前的原因——歌词才几 KB，没道理排在几 MB 的音频后面等。
    路径由 `lx_audio_cache.target_path()` 给出，是确定性的，所以音频稍后落盘时
    "同名"规则照样命中。

    返回 `{ok, path, reason, viaSource, skipped, matched, tried, bytes, hasTranslation}`：
      · `skipped=True` → "无需劳动"（已有歌词 / 未启用歌词下载 / 音频不存在），调用方安静跳过；
      · `skipped=False` 且 `ok=False` → 真的试过但没成功，`reason` 说明原因。
     后四个（§歌词纠错）是上游 `lx_bridge.fetch_and_save_lyric*` 的**富字段透传**——
     "值不值得再全量扫一遍"全靠它们判断（见 `_lyric_result_extra` 的说明）。
    **任何异常都消化成返回值**——歌词只是附带产物，绝不能影响播放或音频缓存本身。
    """
    try:
        if not dest:
            return {"ok": False, "path": "", "reason": "目标路径为空",
                    "skipped": True, **_lyric_result_extra()}
        if require_audio and not os.path.isfile(dest):
            return {"ok": False, "path": "", "reason": "音频文件不存在",
                    "skipped": True, **_lyric_result_extra()}
        lrc = lxbridge.lyric_path_for(dest)
        if lrc and os.path.isfile(lrc) and os.path.getsize(lrc) > 0:
            try:
                by = os.path.getsize(lrc)
            except Exception:  # noqa: BLE001
                by = 0
            return {"ok": True, "path": lrc, "reason": "", "skipped": True,
                    **_lyric_result_extra({"bytes": by})}
        if not (config.download_lyric_enabled() or config.lyric_autofill_enabled()):
            # §2026-09-21（用户第 2 条）：两个开关满足其一就取 —— "同时下载歌词"是
            # 下载/缓存时顺带存，"自动补充下载歌词"是发现缺歌词就补；后者开着就该干活。
            return {"ok": False, "path": "", "reason": "未启用歌词下载与自动补充",
                    "skipped": True, **_lyric_result_extra()}
        res = lxbridge.fetch_and_save_lyric(
            dest, platform=platform, id=song_id, name=title, album_id=album_id,
            source=source or None,
            # §项 Q：**带上歌手**——跨平台兜底是靠"曲名+歌手"去别的平台搜的，少了歌手
            # 很容易搜到同名的另一首（原实现这里没传，兜底等于闭着眼找）
            artist=artist or "",
            # §2026-09-23（用户）：跨平台兜底按名字搜时**带上时长**，同名多版本
            # （DJ版/现场版…）能靠时长决胜，降低配错率。
            target_duration=duration_ms or 0,
            encoding=config.lyric_file_format(),
            with_translation=config.download_lyric_translation())
        if not isinstance(res, dict):
            return {"ok": False, "path": "", "reason": "歌词返回异常",
                    "skipped": False, **_lyric_result_extra()}
        out = {"ok": bool(res.get("ok")), "path": res.get("path") or "",
               "reason": res.get("reason") or "", "viaSource": res.get("viaSource") or "",
               "skipped": False}
        out.update(_lyric_result_extra(res))
        return out
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "path": "", "reason": f"歌词异常：{str(e)[:60]}",
                "skipped": False, **_lyric_result_extra()}


def _prefetch_url(platform, song, tries=_FAV_PREFETCH_TRIES):
    """§2026-09-23：提前把一首收藏歌的**播放地址**解析出来（只取址，不播放）。

    目的：收藏列表续播时"下一首"已经躺在 URL 缓存里 → 切歌几乎零等待。

    重试语义（用户："重试 3 次，如失效则跳过"）：
      · 第 1 次按默认走缓存（命中即成功，最省网络）；
      · 之后 `refresh=True` 强制重解析 —— 首次失败多半是缓存条目已过期或那个音源抽风，
        不强制换源重试等于白试（沿用 `resolve_url` 的 refresh 语义）；
      · 撞上限流（`RateLimitedError`）**立刻放弃**：再试只会被限得更狠，还会连累
        正常点播（同 `_on_url_done` 里那条"停止换源"的判断）。

    返回 `{ok, attempts, reason, url}`；**异常一律消化成返回值** —— 这是后台静默任务，
    不允许把异常抛给上层（"失效"本身就是要反馈给调用方的正常结果）。
    """
    s = song or {}
    plat = platform or s.get("platform") or "kw"
    last = "未返回地址"
    n = 0
    for i in range(max(1, int(tries))):
        n = i + 1
        try:
            r = lxbridge.resolve_url(
                platform=plat, id=s.get("id") or "",
                quality=(s.get("qualitys") or [None])[0],
                name=s.get("name") or "",
                album_id=(s.get("extra") or {}).get("album_id"),
                refresh=(i > 0))
        except lxbridge.RateLimitedError as e:
            return {"ok": False, "attempts": n, "url": "",
                    "reason": f"被限流，已停止重试（{e.friendly() if hasattr(e, 'friendly') else e}）"}
        except Exception as e:  # noqa: BLE001
            last = str(e)[:80]
            continue
        url = (r or {}).get("url") or ""
        if url:
            return {"ok": True, "attempts": n, "url": url, "reason": ""}
        last = "解析结果没有地址"
    return {"ok": False, "attempts": n, "url": "", "reason": last}


class _SimpleWorker(threading.Thread):
    """执行一个阻塞调用（搜索/取URL/下载），完成后经信号回调。daemon 线程，不等待退出。"""

    def __init__(self, token, kind, **kw):
        super().__init__(daemon=True)
        self._token = token
        self._kind = kind
        self._kw = kw

    def _cache_progress_cb(self):
        """§8.310：整首缓存的进度回调（节流 ~2.5 次/秒，最后一次必发）。

        放在后台线程里执行，所以只能 emit 信号，不能碰控件。
        """
        last = [0.0]

        def _cb(done, total):
            now = time.monotonic()
            done_i, total_i = int(done or 0), int(total or 0)
            # 1) 距上次不足 0.4s 且还没下完 → 丢掉这次（否则每 8KB 刷一次信号）
            if now - last[0] < 0.4 and not (total_i > 0 and done_i >= total_i):
                return
            last[0] = now
            _EMITTER.cache_progress.emit(self._token, done_i, total_i)

        return _cb

    def run(self):
        result = None
        try:
            if self._kind == "search":
                result = lxbridge.search(
                    self._kw.get("platform", "kw"),
                    self._kw.get("keyword", ""),
                    limit=self._kw.get("limit", _LIMIT),
                    page=self._kw.get("page", 1))
            elif self._kind == "tip":
                # §2026-11-09：搜索联想（洛雪式"边打边出词"），失败返回 []
                try:
                    result = search_tip.suggest(
                        self._kw.get("platform", "kg"),
                        self._kw.get("keyword", ""),
                        limit=self._kw.get("limit", 8))
                except Exception:  # noqa: BLE001
                    result = []
            elif self._kind == "url":
                params = {"platform": self._kw["platform"], "id": self._kw["id"],
                          "name": self._kw.get("name", "")}
                if self._kw.get("quality"):
                    params["quality"] = self._kw["quality"]
                if self._kw.get("album_id"):
                    params["album_id"] = self._kw["album_id"]
                # §2026-09-19 缓存语义：refresh=True 跳过 URL 缓存强制重解析
                # （播放失败/用户重试时用），默认走缓存（命中即秒开、不发请求）
                if self._kw.get("refresh"):
                    params["refresh"] = True
                # §项 G 换源：排除已试过的音源（服务端硬跳过；有 exclude 时自动绕过缓存）
                if self._kw.get("exclude"):
                    params["exclude"] = ",".join(sorted(self._kw["exclude"]))
                result = lxbridge.resolve_url(**params)
            elif self._kind == "reload":
                result = lxbridge.reload_sources()
            elif self._kind == "download":
                # 下载：解析地址 → 下载到指定路径/目录 → **校验**（坏文件 / 时长不符）
                # → 不符则换源重下（§8.217 用户第 3 条）
                kw = self._kw
                # 2.0 M4：全局服务注入的进度/取消（对话框直连时两者都是 None）
                on_progress = kw.get("_on_progress")
                cancel_event = kw.get("_cancel_event")
                platform = kw.get("platform", "kw")
                sid = kw.get("id", "")
                req_q = kw.get("quality") or ""
                expect_ms = int(kw.get("duration") or 0)
                # §8.212（用户："已经缓存成功开始播放了，下载依然失败"）：
                # 播放已经在用本地整首缓存时，下载就零网络地把那份缓存另存过去。
                try:
                    cached = _audio_cache.entry_info(platform, sid)
                except Exception:  # noqa: BLE001
                    cached = {}
                cpath = (cached or {}).get("file") or ""
                cq = (cached or {}).get("quality") or ""
                # 用户在下拉里明确选了别的音质 → 先走网络；若网络也失败再退回缓存。
                use_cache = bool(cpath) and (not req_q or not cq or cq.lower() == req_q.lower())
                notes = []          # 换源过程（给状态行/日志用）
                stale_parts = []    # 失败源留下的 `.part`（整轮结束统一清掉，下载目录不留半成品）
                fallback = None     # {"path","actual_s","why","quality","r","from_cache"} 兜底
                path = ""
                r = {}
                from_cache = False
                actual_s = 0.0
                why = ""
                verified = False
                last_err = ""
                attempts = 0        # **整轮累计**（跨平台后仍连续计数，状态行"换源 N 次"才对）
                # §8.223 T3：第 1 轮 = 歌曲所在平台；该平台音源用尽后跨平台同音质补源。
                cur_platform = platform
                cur_id = sid
                cur_album = kw.get("album_id")
                used_platforms = {platform}
                # §8.224：本次实际请求的音质（假无损时会逐档下降）；qualitys 用于找"下一档"
                cur_q = req_q
                cur_qualitys = [str(x).strip() for x in (kw.get("qualitys") or [])
                                if str(x or "").strip()]
                if cur_q and _dl_quality_bad(platform, sid, cur_q):
                    lower = _next_lower_quality(cur_q, cur_qualitys)
                    if lower:
                        notes.append(f"该曲 {cur_q} 已知损坏，直接降档：{cur_q} → {lower}")
                        write_log(f"[在线音乐] {platform}:{sid} 的 {cur_q} 档已知损坏，"
                                  f"直接降档下载：{lower}")
                        cur_q = lower
                for round_no in range(1, _DL_CROSS_ROUNDS + 2):
                    tried = set()   # **本平台**已试过的音源（服务端硬跳过，避免又拿回同一条链）
                    for attempt in range(_DL_MAX_SOURCES):
                        # 2.0 M4：取消检查放在每轮最前 —— 缓存另存/网络下载都要能立刻停
                        if cancel_event is not None and cancel_event.is_set():
                            raise lxbridge.DownloadCanceled("已取消")
                        attempts += 1
                        n = attempts
                        path = ""
                        try:
                            if round_no == 1 and attempt == 0 and use_cache:
                                path = lxbridge.save_cached_audio(
                                    cpath, title=kw.get("name", ""),
                                    artist=kw.get("artist", ""),
                                    download_dir=kw.get("download_dir"),
                                    filename=kw.get("filename"))
                                from_cache = True
                                r = {"url": "", "viaSource": "本地缓存", "quality": cq}
                            else:
                                r = lxbridge.resolve_url(
                                    cur_platform, cur_id,
                                    quality=cur_q,
                                    name=kw.get("name", ""),
                                    album_id=cur_album,
                                    exclude=(set(tried) if tried else None),
                                    refresh=(attempt > 0))
                                src = r.get("viaSource") or ""
                                if src:
                                    tried.add(src)
                                path = lxbridge.download_audio(
                                    r.get("url") or "", title=kw.get("name", ""),
                                    artist=kw.get("artist", ""),
                                    download_dir=kw.get("download_dir"),
                                    filename=kw.get("filename"),
                                    on_progress=on_progress,
                                    cancel_event=cancel_event)
                                from_cache = False
                        except lxbridge.DownloadCanceled:
                            # 取消不是故障：不换源、不留半成品，直接结束整轮
                            raise
                        except Exception as e:  # noqa: BLE001
                            last_err = str(e)[:120]
                            # §8.223：下载失败的 `.part` 位置由 lxbridge 挂在异常上，
                            # 记下来供整轮结束后清掉（否则下载目录里会剩半成品）。
                            part = getattr(e, "part_path", "")
                            if part:
                                stale_parts.append(part)
                            # 取址/下载这条路失败，但本地已有**验证过能播**的整首缓存 →
                            # 直接另存，别让用户"看着在播却下不下来"（§8.212 行为保留）。
                            if round_no == 1 and attempt == 0 and not from_cache and cpath:
                                try:
                                    path = lxbridge.save_cached_audio(
                                        cpath, title=kw.get("name", ""),
                                        artist=kw.get("artist", ""),
                                        download_dir=kw.get("download_dir"),
                                        filename=kw.get("filename"))
                                    from_cache = True
                                    r = {"url": "", "viaSource": "本地缓存", "quality": cq}
                                except Exception:  # noqa: BLE001
                                    path = ""
                            if not path:
                                notes.append(f"第 {n} 次取址/下载失败：{last_err}")
                                continue        # 本平台换下一路音源
                        # ---- §8.217 校验：坏文件 / 假无损 / 时长不符
                        # §8.223：假无损只看**音源实际声称的音质**（r["quality"]），
                        # 不能传 req_q —— 音源诚实降级成 mp3 时会把它误判成假无损。
                        q_actual = cq if from_cache else (r.get("quality") or "")
                        ok, actual_s, why = _check_downloaded(path, expect_ms, q_actual)
                        if ok:
                            verified = True
                            break
                        if actual_s > 0:
                            # 能播但版本不对 → 留作兜底（换源成功后会把兜底删掉）
                            if fallback and fallback.get("path") and fallback["path"] != path:
                                _silent_remove(fallback["path"])
                            fallback = {"path": path, "actual_s": actual_s, "why": why,
                                        "quality": q_actual, "r": dict(r or {}),
                                        "from_cache": from_cache}
                        else:
                            _silent_remove(path)     # 坏文件：删掉，别留在下载目录
                        notes.append(f"第 {n} 次{why}")
                        write_log(
                            f"[在线音乐] 下载校验未通过（{os.path.basename(path or '')}）："
                            f"{why}；换源重下")
                        try:
                            lxbridge.invalidate_url_cache(cur_platform, cur_id, q_actual or cur_q)
                        except Exception:  # noqa: BLE001
                            pass
                        # §8.224：假无损 → 记住"这首的这个档坏了"，并**立刻降一档**重试
                        # （只对网络结果；缓存文件坏了只是缓存问题，重新解析可能拿到真无损）
                        if _DL_FAKE_LOSSLESS_MARK in why and not from_cache:
                            _dl_mark_quality_bad(cur_platform, cur_id, q_actual)
                            base = cur_q or q_actual
                            lower = _next_lower_quality(base, cur_qualitys)
                            if lower and lower.lower() != base.lower():
                                notes.append(f"假无损，降档重试：{base} → {lower}")
                                write_log(f"[在线音乐] {cur_platform}:{cur_id} 假无损"
                                          f"（{base}），降档重试：{lower}")
                                cur_q = lower
                        if from_cache:
                            # 坏缓存会一直命中 → 删掉，下次播放重新联网取
                            try:
                                _audio_cache.remove(platform, sid)
                            except Exception:  # noqa: BLE001
                                pass
                        path = ""
                        from_cache = False
                        r = {}
                    if verified:
                        break
                    # 本平台音源用尽 → 跨平台同音质补源（§8.223 T3）
                    if round_no > _DL_CROSS_ROUNDS:
                        break
                    hit = _find_cross_platform_song(
                        kw.get("name", ""), kw.get("artist", ""),
                        cur_q, used_platforms)
                    if not hit:
                        break
                    cur_platform = hit.get("platform") or cur_platform
                    cur_id = hit.get("id") or ""
                    cur_album = (hit.get("extra") or {}).get("album_id")
                    used_platforms.add(cur_platform)
                    hit_qs = [str(x).strip() for x in (hit.get("qualitys") or [])
                              if str(x or "").strip()]
                    if hit_qs:
                        cur_qualitys = hit_qs    # 换平台后按新平台声明的档位降级
                    notes.append(
                        f"本平台音源用尽，跨平台同音质补源："
                        f"{_PLATFORM_NAMES.get(cur_platform, cur_platform)}「{hit.get('name') or ''}」")
                    write_log(f"[在线音乐] 跨平台补源：{cur_platform}:{cur_id} "
                              f"{hit.get('name') or ''}/{hit.get('artist') or ''}")
                # 失败源的半成品：整轮结束后统一清掉
                for _p in stale_parts:
                    _silent_remove(_p)
                    _silent_remove(_p + ".key")
                stale_parts = []
                # 所有平台都没换成 → 用"能播但版本不对"的那一份，并在状态行如实提示
                if not path and fallback:
                    path = fallback["path"]
                    actual_s = fallback["actual_s"]
                    why = fallback["why"]
                    r = fallback["r"]
                    from_cache = fallback["from_cache"]
                if not path:
                    raise RuntimeError("；".join(notes) or "下载失败")
                if verified and fallback and fallback.get("path") and fallback["path"] != path:
                    _silent_remove(fallback["path"])
                result = {"url": "" if from_cache else (r.get("url") or ""),
                          "path": path,
                          "title": kw.get("name", ""),
                          "via": r.get("viaSource") or "",
                          "quality": cq if from_cache else (r.get("quality") or ""),
                          # §项 J：把"用户选了什么音质"也带回来，便于核对是否被回退
                          "requested": req_q,
                          "from_cache": from_cache,
                          # §8.217：校验结论（ok / 元数据与实际时长 / 换源次数 / 过程）
                          "verify": {"ok": verified, "expect_ms": expect_ms,
                                     "actual_ms": int(round(actual_s * 1000)),
                                     "reason": why, "attempts": attempts,
                                     "notes": notes}}
                # §项 O 顺带存歌词（同名 .lrc，为后续字幕功能备料）：**失败不影响下载**
                if kw.get("with_lyric"):
                    # §8.212：缓存文件旁边通常已经有一份歌词，直接复制；
                    # 没有才走网络（缓存能播说明这首歌之前成功取过词）。
                    clyr = (cached or {}).get("lyric") or ""
                    if from_cache and clyr and os.path.isfile(clyr):
                        try:
                            dest_lrc = lxbridge.lyric_path_for(path)
                            shutil.copy2(clyr, dest_lrc)
                            result["lyric"] = {"ok": True, "path": dest_lrc,
                                               "reason": "来自缓存"}
                        except Exception as e:  # noqa: BLE001
                            result["lyric"] = {"ok": False, "path": "",
                                               "reason": f"歌词异常：{str(e)[:60]}"}
                    else:
                        try:
                            result["lyric"] = lxbridge.fetch_and_save_lyric(
                                path,
                                platform=platform,
                                id=sid,
                                name=kw.get("name", ""),
                                album_id=kw.get("album_id"),
                                artist=kw.get("artist", ""),
                                # 优先用刚解析出音频的那个源（最可能有匹配歌词）
                                source=r.get("viaSource") or None,
                                encoding=kw.get("lyric_format"),
                                with_translation=kw.get("lyric_translation", True))
                        except Exception as e:  # noqa: BLE001
                            result["lyric"] = {"ok": False, "path": "",
                                               "reason": f"歌词异常：{str(e)[:60]}"}
                # §2026-09-21 顺带刮削封面（洛雪同款功能）：**失败不影响下载**
                # ① 优先平台原生封面（cover 来自搜索结果）→ ② 音源兜底；
                # ③ 取回字节**直接嵌入音频标签**（不落盘 .jpg —— 用户："jpg 不用留"）。
                if kw.get("with_pic"):
                    if from_cache:
                        # §8.212：缓存文件在落盘时已经嵌过封面，不必再联网重嵌。
                        result["pic"] = bool(_pic_embed.has_cover(path))
                        result["pic_embedded"] = result["pic"]
                    else:
                        try:
                            pic = lxbridge.fetch_pic(
                                platform=platform,
                                id=sid,
                                name=kw.get("name", ""),
                                album_id=kw.get("album_id"),
                                source=r.get("viaSource") or None,
                                cover=kw.get("cover") or None)
                            data = lxbridge.fetch_pic_bytes(pic.get("url") or "")
                            if not data:
                                # §8.259：平台/音源都没图 → 按曲名+歌手跨平台补一张
                                data = _cover_art.cover_bytes_by_search(
                                    kw.get("name") or kw.get("title") or "",
                                    kw.get("artist") or "")
                            result["pic"] = bool(data)
                            # §2026-09-23（用户报"下载后文件里没封面"）：这里原先**静默**什么都不留
                            # —— 现在把"为什么"写进日志，下次一眼能分清是"平台/音源根本没给图"、
                            # 还是"给了但嵌不进去（占用/格式）"。
                            if not data:
                                write_log("[在线音乐] 下载后未取到封面图（平台与音源都没给）："
                                          + os.path.basename(path))
                            else:
                                ok, why = _pic_embed.embed_cover_bytes_ex(path, data)
                                result["pic_embedded"] = ok
                                if not ok:
                                    result["pic_error"] = why
                                    write_log(f"[在线音乐] 下载后封面嵌入失败"
                                              f"（{os.path.basename(path)}）：{why}")
                        except Exception as e:  # noqa: BLE001
                            result["pic"] = False
                            result["pic_error"] = str(e)[:60]
                            write_log(f"[在线音乐] 下载后取封面异常：{str(e)[:80]}")
            elif self._kind == "cache":
                # §项 I 本地音频缓存：把"已验证能播"的直链整首下到缓存目录（含防盗音拦截）。
                # 静默后台：异常**在内部消化成 dict**（而非抛给上层），这样失败时仍能把
                # platform/id 带回来，便于从 inflight 集合里精确摘除、并在需要时重试。
                kw = self._kw
                info = {"dest": kw.get("dest") or "", "platform": kw.get("platform") or "",
                        "id": kw.get("id") or "", "quality": kw.get("quality") or "",
                        "title": kw.get("title") or ""}
                try:
                    n = lxbridge.download_audio_to(kw.get("url") or "", kw.get("dest") or "",
                                                   timeout=kw.get("timeout", 90.0),
                                                   on_progress=self._cache_progress_cb())
                    result = dict(info, ok=True, bytes=n)
                    # §项 O：音频落盘后顺带把歌词也存进缓存目录（与缓存文件同名）。
                    # 放在下载成功之后：歌词取不到不该让"整首缓存"整体算失败。
                    result["lyric"] = _save_cache_lyric(
                        kw.get("dest") or "", kw.get("platform") or "", kw.get("id") or "",
                        kw.get("title") or "", kw.get("album_id"), kw.get("source"),
                        artist=kw.get("artist") or "",
                        duration_ms=kw.get("duration") or 0)
                    # §2026-09-21：音频落盘后顺带刮削封面 + **嵌入音频标签**（洛雪同款）。
                    # 放在音频下载成功之后：封面取不到不该让"整首缓存"整体算失败。
                    try:
                        pic = lxbridge.fetch_pic(
                            platform=kw.get("platform") or "", id=kw.get("id") or "",
                            name=kw.get("title") or "", album_id=kw.get("album_id"),
                            source=kw.get("source") or None,
                            cover=kw.get("cover") or None)
                        data = lxbridge.fetch_pic_bytes(pic.get("url") or "")
                        if not data:
                            data = _cover_art.cover_bytes_by_search(
                                kw.get("title") or "", kw.get("artist") or "")
                        result["pic"] = bool(data)
                        if data:
                            result["pic_embedded"] = _pic_embed.embed_cover_bytes(
                                kw.get("dest") or "", data)
                    except Exception:  # noqa: BLE001
                        result["pic"] = False
                except Exception as e:  # noqa: BLE001
                    result = dict(info, ok=False, bytes=0, error=str(e))
            elif self._kind == "lyric":
                # §项 O：只补歌词（音频已在缓存里）。用于"早期缓存的歌当时还没有歌词功能"
                # 以及"上次取歌词失败"——播放时补一次，不用为此重下整首音频。
                kw = self._kw
                ly = _save_cache_lyric(kw.get("dest") or "", kw.get("platform") or "",
                                       kw.get("id") or "", kw.get("title") or "",
                                       kw.get("album_id"), kw.get("source"),
                                       artist=kw.get("artist") or "",
                                       duration_ms=kw.get("duration") or 0)
                result = dict(ly, dest=kw.get("dest") or "",
                              platform=kw.get("platform") or "",
                              id=kw.get("id") or "", title=kw.get("title") or "",
                              # §歌词纠错：闸门要用"曲目时长"和歌手，随结果一起带回
                              artist=kw.get("artist") or "",
                              duration=kw.get("duration") or 0)
                result["ok"] = bool(ly.get("ok"))
            elif self._kind == "lyric_pre":
                # §项 P：**起播就单独取歌词**，不等整首音频下完。
                # 歌词只有几 KB，而整首有几 MB（实测 2~5 秒，失败时永远没有）；原先歌词是
                # 排在音频下载**之后**做的，于是"播放中一直没歌词"。这里独立并行取，
                # 并且 `require_audio=False`——音频还没落盘也先把 .lrc 写到位。
                kw = self._kw
                ly = _save_cache_lyric(kw.get("dest") or "", kw.get("platform") or "",
                                       kw.get("id") or "", kw.get("title") or "",
                                       kw.get("album_id"), kw.get("source"),
                                       require_audio=False,
                                       artist=kw.get("artist") or "",
                                       duration_ms=kw.get("duration") or 0)
                result = dict(ly, dest=kw.get("dest") or "",
                              platform=kw.get("platform") or "",
                              id=kw.get("id") or "", title=kw.get("title") or "",
                              artist=kw.get("artist") or "",
                              duration=kw.get("duration") or 0)
                result["ok"] = bool(ly.get("ok"))
            elif self._kind == "lyric_verify":
                # §歌词纠错：**第二遍全量**取词复核。只有"明显更好"才替换已落盘的 .lrc
                # （人工挑过的版本、以及不比原来好的新版，一个字节都不动）。
                result = _verify_cached_lyric(self._kw)
            elif self._kind == "pic_ensure":
                # §2026-09-21：播放**已有缓存**时补封面并嵌入（与 `lyric` 补缺同款）。
                # 此刻音频已完整落盘（是在播的本地文件），嵌入安全。
                kw = self._kw
                pic = lxbridge.fetch_pic(
                    kw.get("platform") or "", kw.get("id") or "",
                    name=kw.get("title") or "", album_id=kw.get("album_id"),
                    source=kw.get("source") or None,
                    cover=kw.get("cover") or None)
                data = lxbridge.fetch_pic_bytes(pic.get("url") or "")
                if not data:
                    data = _cover_art.cover_bytes_by_search(
                        kw.get("title") or "", kw.get("artist") or "")
                emb = _pic_embed.embed_cover_bytes(kw.get("dest") or "", data) if data else False
                result = {"dest": kw.get("dest") or "",
                          "platform": kw.get("platform") or "",
                          "id": kw.get("id") or "", "title": kw.get("title") or "",
                          "ok": bool(data), "embedded": bool(emb)}
            elif self._kind == "prefetch":
                # §2026-09-23：收藏列表"提前解析下一首"（只取址，落在 URL 缓存里）
                result = _prefetch_url(self._kw.get("platform") or "",
                                       self._kw.get("song") or {})
            elif self._kind == "recache":
                # §8.188：右键「重新缓存」—— 先清这首歌的两层缓存，再强制重解析一次写回。
                plat = self._kw.get("platform") or "kw"
                sid = self._kw.get("id") or ""
                dropped = 0
                audio_removed = False
                try:
                    dropped = int(lxbridge.invalidate_url_cache_song(plat, sid))
                except Exception:  # noqa: BLE001
                    dropped = 0
                try:
                    audio_removed = bool(_audio_cache.remove(plat, sid))
                except Exception:  # noqa: BLE001
                    audio_removed = False
                r = _prefetch_url(plat, self._kw.get("song") or {})
                result = dict(r or {})
                result.update({"platform": plat, "id": sid,
                               "dropped": dropped, "audio_removed": audio_removed})
            elif self._kind == "charts":
                # §2026-09-23「榜单」页左栏：某平台有哪些榜（bridge 侧是静态表，零网络）
                result = lxbridge.charts(self._kw.get("platform", "kw"))
            elif self._kind == "chart":
                # §2026-09-23「榜单」页右栏：取某张榜的歌（结构与 `search()` 完全一致）
                result = lxbridge.chart(self._kw.get("platform", "kw"),
                                        self._kw.get("board", ""),
                                        limit=self._kw.get("limit", _CHART_LIMIT))
            elif self._kind == "pltags":
                # §2026-09-23 第 3 轮「歌单」页：分类分组（组名 + 组内标签 + 支持的排序）
                result = lxbridge.playlist_tags(self._kw.get("platform", "kg"))
            elif self._kind == "pllist":
                # 某一分类下的歌单列表（可翻页）；limit = 界面按视口算的每页条数
                result = lxbridge.playlists(self._kw.get("platform", "kg"),
                                            self._kw.get("group", ""),
                                            self._kw.get("tag", ""),
                                            self._kw.get("sort", "hot"),
                                            self._kw.get("page", 1),
                                            limit=self._kw.get("limit", 0))
            elif self._kind == "plsongs":
                # 某个歌单的歌（结构与 `search()` 完全一致）
                result = lxbridge.playlist_songs(self._kw.get("platform", "kg"),
                                                 self._kw.get("id", ""),
                                                 self._kw.get("page", 1))
            elif self._kind == "plsearch":
                # §2026-09-23 第 4 轮：**搜歌单**（在线音乐页「歌单」模式）
                result = lxbridge.playlist_search(self._kw.get("platform", "kg"),
                                                  self._kw.get("q", ""),
                                                  self._kw.get("page", 1),
                                                  self._kw.get("limit", _PL_PAGE_LIST))
            else:  # sources
                # §2026-09-19（项 E）：取完整载荷（含 loading/cooldown），供状态展示
                result = lxbridge.list_sources_full()
        except Exception as e:  # noqa: BLE001
            result = e
        finally:
            # 2.0 M4：全局下载服务要求"同步拿结果"，不走 _EMITTER（避免和对话框的
            # token 语义纠缠，也避免损坏下载流程随着界面生命周期变化）。
            sink = self._kw.get("_result_sink")
            if callable(sink):
                sink(result)
                return
            if self._kind == "search":
                _EMITTER.search_done.emit(self._token, result)
            elif self._kind == "tip":
                # §2026-11-09：搜索联想词（之前漏了这条分支 → 结果被当成 url 投递）
                _EMITTER.tip_done.emit(self._token, result)
            elif self._kind == "download":
                _EMITTER.download_done.emit(self._token, result)
            elif self._kind == "reload":
                _EMITTER.sources_done.emit(result)   # 复用 sources 回调（含重载后状态）
            elif self._kind == "sources":
                _EMITTER.sources_done.emit(result)
            elif self._kind == "cache":
                _EMITTER.cache_done.emit(self._token, result)
            elif self._kind in ("lyric", "lyric_pre"):
                # §项 P：`lyric_pre`（起播就取）与 `lyric`（补缺）走同一个回调
                _EMITTER.lyric_done.emit(self._token, result)
            elif self._kind == "lyric_verify":
                # §歌词纠错：第二遍全量的复核结果（单独一条信号，语义与"取到歌词"不同）
                _EMITTER.lyric_verify_done.emit(self._token, result)
            elif self._kind == "pic_ensure":
                # §2026-09-21：缓存补封面（与 lyric 补缺同款，静默）
                _EMITTER.pic_done.emit(self._token, result)
            elif self._kind == "prefetch":
                # §2026-09-23：收藏列表"提前解析下一首"结果
                _EMITTER.prefetch_done.emit(self._token, result)
            elif self._kind == "recache":
                # §8.188：右键「重新缓存」结果（清了多少 + 重解析成不成）
                _EMITTER.recache_done.emit(self._token, result)
            elif self._kind == "charts":
                _EMITTER.boards_done.emit(self._token, result)
            elif self._kind == "chart":
                _EMITTER.chart_done.emit(self._token, result)
            elif self._kind == "pltags":
                _EMITTER.pltags_done.emit(self._token, result)
            elif self._kind == "pllist":
                _EMITTER.pllist_done.emit(self._token, result)
            elif self._kind == "plsongs":
                _EMITTER.plsongs_done.emit(self._token, result)
            elif self._kind == "plsearch":
                _EMITTER.plsearch_done.emit(self._token, result)
            else:
                _EMITTER.url_done.emit(self._token, result)


def run_download_task(kw, on_progress=None, cancel_event=None):
    """2.0 M4：给全局下载服务注入的**同步运行器**。

    下载逻辑仍然只有一份 —— 就是 `_SimpleWorker` 的 `"download"` 分支。这里把
    `_SimpleWorker` 当普通函数调用（在服务自己的工作线程里），结果通过
    `_result_sink` 直接带回来，不再经过 `_EMITTER`。
    """
    k = dict(kw or {})
    k["_on_progress"] = on_progress
    k["_cancel_event"] = cancel_event
    box = {}
    k["_result_sink"] = lambda r: box.setdefault("r", r)
    _SimpleWorker(0, "download", **k).run()
    return box.get("r")


class _DownloadDialog(FramelessDialog):
    """下载目标选择（§项 J）：**音质（码率）** + 文件名 + 保存目录。

    为什么不用系统"保存文件"对话框：每首歌支持的音质不同（酷我 128k/320k/flac，企鹅还有
    master/atmos…），必须在**这首歌实际声明的音质**里选。系统对话框放不下这个选择，也就
    无从避免"选了 FLAC 但音源不支持 → 静默降级成 128k"的坑。这里只列歌曲自身的 qualitys，
    并在下载完成后由调用方核对**实际音质**、必要时修正扩展名。

    结果通过构造时传入的 `out` 字典带回（不依赖对话框对象存活——它带 WA_DeleteOnClose，
    exec() 返回后再从对象取属性有被提前销毁的风险）：
      out = {"path": 完整保存路径, "quality": 音质 key（""=自动）, "dir": 保存目录,
             "with_lyric": 是否顺带存歌词, "lyric_translation": 是否合并翻译,
             "lyric_format": "utf8"/"gbk"}
    """

    def __init__(self, parent, song, default_dir, default_quality="",
                 picked_quality="", out=None,
                 lyric_default=True, lyric_translation=True, lyric_format="utf8",
                 pic_default=True):
        super().__init__(parent, title="下载音乐", min_width=520)
        self._song = song or {}
        self._out = out if out is not None else {}
        self._dir = default_dir or ""
        self._default_quality = (default_quality or "").strip()
        # §项 O：歌词偏好（先于 _build_ui 赋值——勾选框初始化要用到）
        self._lyric_default = bool(lyric_default)
        self._lyric_translation = bool(lyric_translation)
        self._lyric_format = str(lyric_format or "utf8").lower()
        # §2026-09-21 封面：默认勾选（与歌词同口径）
        self._pic_default = bool(pic_default)
        self._build_ui(picked_quality)
        self._finalize_frameless()
        self._sync_ext()

    # ---------------------------------------------------------------- UI
    def _build_ui(self, picked_quality):
        main = self.content_layout
        name = (self._song.get("name") or "歌曲").strip() or "歌曲"
        artist = (self._song.get("artist") or "").strip()
        lbl = QLabel(name + (f"　-　{artist}" if artist else ""))
        lbl.setStyleSheet("color:#999;font-size:11px;")
        main.addWidget(lbl)

        # 音质（码率）：选项 = 歌曲自身声明的音质（由高到低）+ 自动
        q_row = QHBoxLayout()
        q_row.addWidget(QLabel("音质："))
        self.combo_quality = QComboBox()
        self.combo_quality.setMinimumWidth(280)
        dq = lxbridge.quality_label(self._default_quality)
        self.combo_quality.addItem(f"自动（跟随歌曲默认：{dq or '按音源'}）", "")
        for q in lxbridge.sort_qualities(self._song.get("qualitys")):
            self.combo_quality.addItem(lxbridge.quality_label(q), q)
        idx = self.combo_quality.findData(picked_quality) if picked_quality else 0
        self.combo_quality.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_quality.currentIndexChanged.connect(self._sync_ext)
        q_row.addWidget(self.combo_quality, 1)
        main.addLayout(q_row)

        self.lbl_q_hint = QLabel("")
        self.lbl_q_hint.setStyleSheet("color:#999;font-size:11px;")
        self.lbl_q_hint.setWordWrap(True)
        main.addWidget(self.lbl_q_hint)

        f_row = QHBoxLayout()
        f_row.addWidget(QLabel("文件名："))
        self.edit_name = ChineseLineEdit(self._default_filename())
        f_row.addWidget(self.edit_name, 1)
        main.addLayout(f_row)

        d_row = QHBoxLayout()
        d_row.addWidget(QLabel("保存到："))
        self.edit_dir = ChineseLineEdit(self._dir)
        d_row.addWidget(self.edit_dir, 1)
        self.btn_browse = QPushButton("浏览…")
        self.btn_browse.setCursor(Qt.PointingHandCursor)
        self.btn_browse.setFixedHeight(26)
        self.btn_browse.clicked.connect(self._on_browse)
        d_row.addWidget(self.btn_browse)
        main.addLayout(d_row)

        # §项 O 歌词：与歌曲一起存同名 .lrc（为后续字幕功能备料）
        l_row = QHBoxLayout()
        self.cb_lyric = QCheckBox("同时下载歌词（.lrc，与歌曲同名）")
        self.cb_lyric.setCursor(Qt.PointingHandCursor)
        self.cb_lyric.setChecked(bool(self._lyric_default))
        self.cb_lyric.setToolTip(
            "歌词会存成与歌曲同名的 .lrc 文件（UTF-8 带 BOM，播放器/字幕软件识别更稳）。\n"
            "翻译歌词会按主歌词的时间轴自动对齐后再合并；取不到歌词不影响歌曲下载。")
        l_row.addWidget(self.cb_lyric)
        self.cb_lyric_tr = QCheckBox("合并翻译")
        self.cb_lyric_tr.setCursor(Qt.PointingHandCursor)
        self.cb_lyric_tr.setChecked(bool(self._lyric_translation))
        self.cb_lyric_tr.setToolTip("把翻译歌词按主歌词时间轴过滤后合并进同一个 .lrc")
        l_row.addWidget(self.cb_lyric_tr)
        l_row.addStretch(1)
        main.addLayout(l_row)
        self.cb_lyric.toggled.connect(self.cb_lyric_tr.setEnabled)

        # 封面：嵌入音频标签（不落盘 .jpg —— 用户："jpg 不用留"）
        p_row = QHBoxLayout()
        self.cb_pic = QCheckBox("同时下载封面（嵌入音频标签）")
        self.cb_pic.setCursor(Qt.PointingHandCursor)
        self.cb_pic.setChecked(bool(self._pic_default))
        self.cb_pic.setToolTip(
            "封面**优先取音乐平台的原生封面**（腾讯按 albummid、网易查歌曲详情、酷狗用搜索自带），"
            "比音源兜底准（音源常返回一张通用图）。\n"
            "取到后会**嵌入音频文件标签**（mp3/flac/m4a/ogg，洛雪同款；需 mutagen），"
            "不额外保留 .jpg 图片文件。\n"
            "取不到封面不影响歌曲下载。")
        p_row.addWidget(self.cb_pic)
        p_row.addStretch(1)
        main.addLayout(p_row)
        self.cb_lyric_tr.setEnabled(self.cb_lyric.isChecked())

        b_row = QHBoxLayout()
        b_row.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setMinimumWidth(76)
        self.btn_cancel.clicked.connect(self.reject)
        b_row.addWidget(self.btn_cancel)
        self.btn_ok = QPushButton("下载")
        self.btn_ok.setCursor(Qt.PointingHandCursor)
        self.btn_ok.setMinimumWidth(96)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._on_ok)
        b_row.addWidget(self.btn_ok)
        main.addLayout(b_row)

    # ---------------------------------------------------------------- 取值
    def _selected_quality(self) -> str:
        return self.combo_quality.currentData() or ""

    def _effective_quality(self) -> str:
        """实际会请求的音质：选了就用选的；""=自动 → 用歌曲默认（qualitys[0]）"""
        return self._selected_quality() or self._default_quality

    def _default_filename(self) -> str:
        """默认文件名：`歌名 - 歌手`（§2026-09-20 修正——原先两处都拼成了"歌手在前"）。

        统一走 `lxbridge.format_music_name()`，好处是与列表展示、`download_audio` 的兜底命名
        完全一致，以后调整格式只有一个地方要改。
        """
        base = lxbridge.format_music_name(self._song.get("name") or "歌曲",
                                          self._song.get("artist") or "")
        for ch in '<>:"/\\|?*':
            base = base.replace(ch, "_")
        return base[:120] or "song"

    def _sync_ext(self, *args):
        """音质变化 → 文件名扩展名跟随（扩展名必须与内容一致，故强制同步）"""
        base = os.path.splitext(self.edit_name.text().strip() or self._default_filename())[0]
        ext = lxbridge.audio_ext(self._effective_quality())
        self.edit_name.setText(f"{base or 'song'}{ext}")
        q = self._selected_quality()
        if q and q not in (self._song.get("qualitys") or []):
            self.lbl_q_hint.setText(
                f"注意：该歌曲未声明「{lxbridge.quality_label(q)}」，将按音源可用音质回退。")
        elif q:
            self.lbl_q_hint.setText(
                "实际音质由音源决定；若该音源不支持所选音质，下载后会如实提示实际音质。")
        else:
            self.lbl_q_hint.setText("自动 = 跟随歌曲默认音质（与原来「默认下载」一致）。")

    # ---------------------------------------------------------------- 交互
    def _on_browse(self):
        d = QFileDialog.getExistingDirectory(self, "选择保存目录",
                                             self.edit_dir.text().strip() or self._dir)
        if d:
            self.edit_dir.setText(d)

    def _on_ok(self):
        d = self.edit_dir.text().strip() or self._dir
        nm = os.path.basename(self.edit_name.text().strip() or self._default_filename())
        if not os.path.splitext(nm)[1]:
            nm += lxbridge.audio_ext(self._effective_quality())
        try:
            os.makedirs(d, exist_ok=True)
        except Exception as e:  # noqa: BLE001
            self.lbl_q_hint.setText(f"保存目录不可用：{e}")
            return
        self._out.clear()
        self._out.update({"path": os.path.join(d, nm), "dir": d,
                          "quality": self._selected_quality(),
                          # §项 O：歌词选项随下载一起带回（调用方负责持久化）
                          "with_lyric": bool(self.cb_lyric.isChecked()),
                          "lyric_translation": bool(self.cb_lyric_tr.isChecked()),
                          "lyric_format": self._lyric_format,
                          # §2026-09-21 封面
                          "with_pic": bool(self.cb_pic.isChecked())})
        self.accept()


class OnlineMusicDialog(page_artist.ArtistPageMixin,
                          page_playlist.PlaylistPageMixin,
                          page_chart.ChartPageMixin,
                          FramelessWindow):
    """在线音乐搜索 + 播放（无边框常驻窗口；本项目单分区，无 A/B 切换）。

    从 AVPlayer 搬过来时只做了三处改动（其余保持原样，避免回归）：
      1. 基类由 `QDialog` 改为 `FramelessWindow`（本项目里它是右侧常驻栏，不是对话框）；
      2. `_build_ui` 外套 10px 阴影留白 + 圆角容器（与另两个窗口一致，拼接才无缝）；
      3. 隐藏 A/B 分区切换按钮（单分区下无意义）。
    """

    # 与 TiledWindow 同名信号：三窗口由 WindowGroup 统一编排，需要一致的接口
    closed = Signal(object)
    resized = Signal(object)
    moved = Signal(object)
    activated = Signal(object)       # 被点击/获得焦点 → 三窗一起置顶
    # 面板模式（作为 PanelShell 的子面板时）：窗口级动作交给宿主
    request_hide_panel = Signal()
    request_app_minimize = Signal()
    # §项 P：在线歌词**已落盘**（参数是曲名）→ 让信息区立刻刷新字幕。
    # 没有这个信号的话，歌词虽然存下来了，但界面要等"切歌"才会重新读一次，
    # 用户看到的就是"在线播放一直没有歌词"。
    lyric_cached = Signal(object)
    # 2.0 M5.5：当前列表内容/当前行变化 → 主壳抽屉刷新（参数：无）
    current_queue_changed = Signal(object)
    # 2026-11-23（用户反馈偶发卡顿）：播放历史写盘移到后台线程完成后通知 UI 刷新
    history_written = Signal()

    def showEvent(self, event):
        """重新显示时补刷被推迟的历史列表（播放模式期间窗口是隐藏的）。"""
        super().showEvent(event)
        if getattr(self, "_hist_dirty", False):
            lw = getattr(self, "history_list", None)
            if lw is not None and lw.isVisible():
                self._refresh_history_list()

    def set_dark_mode(self, dark):
        """与 TiledWindow 同名接口：主题由 Project 层统一广播给三个窗口。

        本类的配色是从 `self.mw.dark_mode` 推出来的（`_theme_colors()`），所以这里先
        把 host 的主题态改掉，再重刷样式；同时把 `dark_mode` 属性挂上，便于外部统一查询。
        """
        dark = bool(dark)
        _prev_dark = getattr(self, "dark", None)
        if self.mw is not None:
            try:
                self.mw.dark_mode = dark
            except Exception:  # noqa: BLE001
                pass
        self.dark = dark
        self.dark_mode = dark
        # §8.280：明暗没变（只是封面染色/强调色变了）→ 只刷当前页 + 标题栏；
        # 明暗真的切换才做整窗重抛光（还要换图标/所有隐藏页）。
        self._apply_theme(quick=(_prev_dark is not None and _prev_dark == dark))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resized.emit(self)

    def moveEvent(self, e):
        super().moveEvent(e)
        self.moved.emit(self)

    def closeEvent(self, event):
        """关闭：**常驻窗口只隐藏不销毁**；真正退出（`quit()` 已置 `_allow_close`）才关掉。

        §2026-09-21 代码审查修复：本类里**曾经定义过两个 `closeEvent`**（本方法一份、
        文件末尾"关闭"段还有一份），后者把前者整个覆盖掉了 —— 症状是：
          · "只隐藏不销毁"的语义失效 → 关一次再打开，搜索历史/结果全丢；
          · 覆盖版没有 `self.closed.emit(self)` → 组合根接的 `online_win.closed`
            成了**死连接**，关窗后主窗「在线音乐」开关不回弹；
          · 覆盖版结尾的 `disconnect` 未包 try，第二次关闭会抛 `RuntimeError`。
        现在把两份合并成这一份：**隐藏分支**保留常驻语义与 `closed` 通知，
        **真关分支**做收尾（停定时器 + 摘信号，且摘信号一律容错）。
        """
        if getattr(self, "_allow_close", False):
            self._teardown_on_close()
            super().closeEvent(event)
            return
        event.ignore()
        self.hide()
        self.closed.emit(self)

    def _teardown_on_close(self):
        """真正退出时的收尾：停本窗的轮询定时器、摘掉全局信号（幂等、不抛）。"""
        try:
            self._play_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        for sig, slot in ((_EMITTER.search_done, self._on_search_done),
                          (_EMITTER.url_done, self._on_url_done),
                          (_EMITTER.download_done, self._on_download_done),
                          (_EMITTER.sources_done, self._on_sources_done),
                          (_EMITTER.lyric_done, self._on_lyric_done),
                          (_EMITTER.lyric_verify_done, self._on_lyric_verify_done),
                          (_EMITTER.pic_done, self._on_pic_done)):
            try:
                sig.disconnect(slot)
            except Exception:  # noqa: BLE001  没连过/已摘掉都会抛，忽略
                pass
        # §8.250：歌手页的后台线程/线程池要在销毁前收住 —— 否则"QThread: Destroyed while
        # thread is still running"会在真退出时打出来（严重时直接 abort）。
        # AUD-091：请求中断后限时等待；仍未收敛的线程从本窗摘出来（父对象置空 +
        # 模块级注册表持有），绝不让"运行中的 QThread"跟着窗口一起销毁。
        def _reap(th, label):
            if th is None or not th.isRunning():
                return
            th.requestInterruption()
            if th.wait(3000):
                return
            write_log(f"[在线音乐] {label} 3s 未收敛，已脱离窗口生命周期")
            try:
                th.setParent(None)
            except Exception:  # noqa: BLE001
                pass
            track_orphan_thread(th)

        try:
            _reap(getattr(self, "_artist_thread", None), "歌手库刷新线程")
            _reap(getattr(self, "_artist_sync", None), "歌手头像补齐线程")
            # §8.250 第三轮：双击歌手后的"取热歌"线程（网络请求最长 12s，别无限等）。
            _reap(getattr(self, "_artist_song_thread", None), "歌手热歌线程")
        except Exception:  # noqa: BLE001
            pass
        try:
            pool = getattr(self, "_artist_pool", None)
            if pool is not None:
                pool.clear()               # 丢掉还没开始的取图任务
                pool.waitForDone(800)      # 正在跑的（8s 超时）最多再等 0.8s
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _ok_parent(main_window):
        from PySide6.QtWidgets import QWidget
        return main_window if isinstance(main_window, QWidget) else None

    def __init__(self, main_window=None, parent=None, as_panel=False):
        # parent 需为真实 QWidget；为兼容测试/无主窗场景，仅当其为 QWidget 才作父级
        parent = parent if isinstance(parent, QWidget) else self._ok_parent(main_window)
        super().__init__(parent)
        # as_panel=True → 作为宿主（PanelShell）里的**子面板**：不加 Qt.Window 标记，
        # 于是它保持为子控件；留白/圆角/透明底/独立缩放拖动全部关掉（拼缝才严丝合缝）。
        self.as_panel = bool(as_panel)
        # 作为独立顶层窗口（本项目的三窗之一）时，不能因为传了 parent 就被嵌成子控件
        if not self.as_panel:
            self.setWindowFlag(Qt.Window, True)
        self.mw = main_window
        # 主题态提前确定：`_build_ui()` 里创建图标按钮时就要据此取黑/白变体。
        # （原先 `self.dark` 是在 `_theme_colors()` 里**顺手**赋值的，而它首次被调用是在
        #  `_build_ui()` 中途——依赖"某个标签刚好排在图标按钮之前"这种巧合，很脆。）
        self.dark = bool(getattr(main_window, "dark_mode", True)
                         if main_window is not None else True)
        # §2026-09-20 用户："在线音乐窗口标题栏把「（外部音源）」文本删除"
        self.setWindowTitle("在线音乐")
        # 尺寸由 WindowGroup/PanelShell 统一安排（右侧一整栏）。最小尺寸只防"拖到看不见"。
        # 240 是"搜索结果区还能有约 4 行"的下限；抽屉宽高按 config 配置。
        self.setMinimumSize(320, 240)
        self._search_token = 0
        self._busy_play = False
        self._download_token = 0
        self._download_zone = None
        # §8.211（用户）：本次下载完成后是否要打开「音乐剪辑」（右键「下载并剪辑」）
        self._download_open_editor = False
        # 2.0 M4：下载走全局服务；这里记"任务 id → 本对话框的完成上下文"
        self._dl_svc = _dl_service.get_service()
        self._dl_ctx = {}
        try:
            self._dl_svc.task_finished.connect(self._on_service_download_finished)
        except Exception:  # noqa: BLE001
            pass
        self._last_platform = "kw"
        self._last_keyword = ""
        # §2026-09-23（第 6 轮，用户第 1 条）：搜索页的**返回历史栈** + 上一次的歌曲结果。
        # `_nav_stack` 里每层是"一个曾经显示过的搜索结果"（见 `_nav_snapshot`）；
        # `_search_songs` 是**当前**这次搜索的结果（快照时直接引用它，不深拷贝）。
        self._nav_stack = []
        self._search_songs = []
        # §2026-09-23：**这次搜索用的源**，可能是普通平台，也可能是 `_AGG_KEY`（聚合）。
        # 单独存一份：`_last_platform` 必须始终是**真实平台**（它是"歌曲没自带 platform 时的
        # 兜底"，用来拼收藏键、拿去取址）—— 让 'all' 漏进去会得到一个不存在的平台。
        self._search_source = "kw"
        self._page = 1
        # §2026-09-23（用户第 1 条：榜单）：榜单页自己的状态 —— 平台、当前榜、请求令牌。
        # **令牌分两个**（清单 / 取歌）：切平台会连着发两个请求，共用一个令牌的话
        # 旧响应会把新结果顶掉（同一个 `token != self._token` 守卫的问题）。
        self._chart_source = "kw"
        self._chart_board = ""
        self._boards_token = 0
        self._chart_token = 0
        # 2026-11-10：主页排行榜卡要"直达某张榜"——清单是异步拉的，先把目标 id 存这里，
        # `_on_boards_done` 选榜时优先用它（选完即清空）。
        self._chart_pending_board = ""
        # 右键「播放此列表」时先记一笔：榜单歌曲异步返回后才开始整单播放
        self._chart_autoplay = False
        # §2026-09-23（第 3 轮：歌单）：歌单页自己的状态。
        # `_pl_groups` 是"分类分组"（两层：组名 + 组内标签）；`_pl_tag` 是当前子分类的 id
        # （空串 = 「热门推荐」，走"无分类"那条路）；三个令牌同样分开（切平台会连发多个请求）。
        self._pl_platform = "kg"
        self._pl_groups = []            # [{name, list: [{id, name}]}]
        self._pl_sorts = []             # [{id, name}] 该平台真正支持的排序（按钮照它生成）
        self._pl_group = ""
        self._pl_tag = ""
        self._pl_sort = ""              # 当前排序取值（平台自己的值，如酷狗 '5'）
        self._pl_page = 1
        self._pl_total = 0
        self._pl_pages = 1
        self._pl_playlist = ""          # 当前打开的歌单 id
        self._pl_songs_total = 0
        self._pltags_token = 0
        self._pllist_token = 0
        self._plsongs_token = 0
        self._pl_ready = False          # 本页是否已经"开过张"（切进来第一次才开始拉）
        # §2026-11-07（第四轮：歌单页重做）：封面网格 + 详情页 + 自己的返回栈
        self._pl_view = "grid"          # grid=歌单网格 / songs=某个歌单的详情
        self._pl_nav = []               # [{"kind":"browse"|"search", ...}] 最多 `_NAV_STACK_MAX`
        self._pl_kind = "browse"        # 当前网格装的是"分类浏览"还是"搜索结果"
        self._pl_search_kw = ""         # 当前搜索结果的关键词（browse 时为空）
        self._pl_search_total = 0
        self._pl_cur_res = None         # 当前网格这一页的接口结果（返回时直接重渲染）
        # §2026-11-08：每页条数按网格视口算"整行整列"（用户："最后一行只有 2 个……
        # 容易给人造成误解本页就是最后一页"）。`_pl_limit` = 当前这一页用的条数。
        self._pl_limit = 0              # 0 = 还没算过（首次加载时按视口算）
        self._pl_req_limit = 0          # 最近一次请求用的条数（响应缺 limit 时兜底）
        self._pl_fixed = False          # 「响应回来后按新视口重拉一次」是否已经用掉（防循环）
        self._pl_resize_timer = QTimer(self)
        self._pl_resize_timer.setSingleShot(True)
        self._pl_resize_timer.setInterval(260)      # 拖窗口时防抖，松手后只重排一次
        self._pl_resize_timer.timeout.connect(self._on_pl_grid_resized)
        # 视口 Resize 事件之外再挂一道：外壳布局/抽屉展开动画改的是对话框尺寸。
        # 两道都只是"启动防抖"，重复启动无副作用（`_on_pl_grid_resized` 自己比对条数）。
        self.resized.connect(lambda *_a: self._pl_resize_timer.start())
        self._pl_detail = {}            # {"id","name","platform"} 详情页正在显示的歌单
        self._pl_covers = {}            # 封面 URL → QPixmap（本进程内）
        self._pl_cover_pending = set()  # 正在下载的封面 URL（去重）
        self._pl_ph_pix = None          # 占位封面（按主题缓存）
        self._pl_tag_name = ""          # 当前分类的显示名（抽屉按钮上那个词）
        self._pl_cat_widgets = []       # 抽屉里所有 chip：(按钮, 组名, tag_id, tag_name)
        # §2026-11-07（第五轮：我的列表）：`_mylist_kind` = fav/hist/pl（左栏当前选中的是哪一项），
        # `_plsave_key` = 当前正在看的"歌单收藏"键（pl 时有效）。
        self._mylist_kind = "fav"
        self._plsave_key = ""
        self._clist_key = ""            # 2.0 M3：当前选中的自定义列表 id（cl 时有效）
        self._plsave_songs = []
        # §2026-09-23（第 4 轮）在线音乐页的"搜索类型 + 歌单钻取":
        #   · `_search_mode`   恒为 'song'（第四轮已把歌单搜索解耦出去）
        #   · `_search_drill`  历史遗留字段（老探针可能还读），恒为 None
        #   · `_pl_search`     历史遗留字段，歌单搜索状态现在在 `_pl_*` 里
        self._search_mode = _SEARCH_MODE_SONG
        self._search_drill = None
        self._pl_search = {}
        # §2026-09-23（第 4 轮）进程内小缓存：键 → 已取到的结果（退出即清空，见 `_MEM_CACHE_MAX`）
        self._mem_cache = {}
        # §2026-11-09：搜索联想（洛雪式联网建议词）
        #   `_kw_tip_token` 防串：每次输入/取词都 +1，回来的结果对不上就丢弃（等价洛雪的
        #   cancelTipSearch）；`_kw_tip_timer` 做防抖（连打时只发最后一次）。
        self._kw_tip_token = 0
        # 2026-11-23（用户）：搜索框里的点击只做文本操作（落光标 / 选词 / 全选），
        # **不再弹历史/联想下拉** —— 下拉会抢走双击的第二下，选框一闪就没了。
        # 现在下拉只跟"打字"走（见 `_on_kw_text_edited`）。
        self._kw_tip_timer = QTimer(self)
        self._kw_tip_timer.setSingleShot(True)
        self._kw_tip_timer.setInterval(90)
        self._kw_tip_timer.timeout.connect(self._fetch_kw_tip)
        self._play_zone = None          # 当前在线流所在分区（进度条/播放暂停据此控制）
        self._pending_play_item = None  # 正在获取地址的列表项（地址回来后按它取标题）
        self._seek_drag = False         # 进度条拖动标志（控件已删，保留状态位供刷新逻辑判空）
        # 标题栏 A/B 切换：None=跟随主窗口当前激活分区；A/B=固定播放到该分区
        self._play_target = None
        self._last_url = None           # 最近一次成功播放的在线流地址（AB 切换时转移到新分区）
        self._last_title = ""
        self._last_artist = ""              # §8.158：与 `_last_title` 配套（A/B 切换重播时要带上）
        self._last_via = ""                 # AUD-117：最近一次成功取址的音源名（封面同源偏好用）
        # §2026-09-19 URL 缓存（对齐洛雪持久化设计）：待解析歌曲、是否强制重解析、
        # 以及"缓存失效只重试一次"的标记
        self._pending_song = None       # (platform, id, quality)
        # §2026-09-19（项 G）播放失败换源：一次点播会话内累计"已试音源 / 已试直链文件指纹"，
        # 逐次用 exclude 把已试音源硬排除，直到落到**另一条直链**或试尽为止。
        self._fo_tried_src = set()      # 已试过的音源名（传给服务端 exclude）
        self._fo_tried_key = set()      # 已试过的直链文件指纹（同一条链不再重复播）
        self._fo_attempt = 0            # 已发起的"换源步数"（**含取址失败**，这是上限依据）
        self._fo_played = 0             # 已真正送去播放的直链条数（仅用于状态文案）
        try:
            self._fo_max = max(1, int(os.environ.get("AV_LX_FO_MAX", _FO_MAX_DEFAULT)))
        except Exception:  # noqa: BLE001
            self._fo_max = _FO_MAX_DEFAULT
        self._fo_started_at = 0.0       # 本次点播会话开始时刻（墙钟兜底用）
        self._fo_pending = None         # 待校验的起播：{token,player,url,t0,label,key,...}
        self._fo_arm_at = 0.0           # 起播校验截止时刻（monotonic）
        # 2026-11-17（用户）：本首实际听了多久（30s 才进历史、90s 才算"喜欢"）
        self._listen = None
        # §项 I 本地音频缓存：正在后台缓存的键（防重复下载）、以及待缓存的直链
        self._cache_inflight = set()
        # §8.310：当前这批整首缓存的令牌 + 状态栏原文案（进度只在"还是这首歌"时追加）
        self._cache_token = 0
        self._cache_label = ""
        # §项 O：正在后台补歌词的键（`lyric:platform:id`），避免同一首重复发起
        self._lyric_inflight = set()
        # §项 P：已为哪几首"起播就取过歌词"（同一首重复点播不必重复取；已有歌词时
        # worker 内部会按"文件已存在"跳过，这里只是省一次线程启动）
        self._lyric_pre_done = set()
        # §2026-09-21：正在后台补封面的键（`pic:platform:id`）
        self._pic_inflight = set()
        # §歌词纠错（第二遍全量再扫一遍纠正）：
        #   · _lyric_verify_done     —— 已经纠错过的歌（`normcase(abspath(dest))`，每首只跑一次）；
        #   · _lyric_verify_inflight —— 正在跑的（**串行**：至多 1 个）；
        #   · _lyric_verify_pending  —— 排队中的下一首（只有 1 个待办位，后来者顶掉前者）；
        #   · _lyric_got_at          —— 歌 → "歌词刚拿到"的时刻（45s 时间窗用）。
        # 用**独立的一套键**，与 `_lyric_inflight` / `_lyric_pre_done`（取词的语义）互不污染。
        self._lyric_verify_done = set()
        self._lyric_verify_inflight = set()
        self._lyric_verify_pending = None
        self._lyric_got_at = {}
        # §2026-09-23 在线收藏（用户第 4 条）：
        #   · _fav_keys    —— 已收藏的 `平台:id` 集合（决定搜索结果每行的心形亮不亮）；
        #   · _fav_session —— 本次播放是否来自**本窗的某个列表**（决定曲终要不要按主窗口
        #     循环模式续播；搜索结果是"播完即停"，两者语义不同）；
        #   · _fav_index   —— 正在播的那一项下标（-1 = 不在会话里）；
        #   · _fav_failed  —— 本次会话里"提前解析 3 次仍失败"的键 → 自动续播时跳过；
        #   · _fav_ready   —— 已确认能拿到地址的键（不重复提前解析）；
        #   · _fav_skip_left —— 跳过预算（最多绕列表一圈，防止"全失效"时死循环）。
        #
        # ⚠ §2026-09-23（用户第 2 轮："歌单（实现后）和排行榜的播放逻辑也与收藏一样"）：
        # 上面这组 `_fav_*` 现在**是"在线会话"的通用状态**，不只服务收藏 —— 排行榜也走它。
        # 只有"列表是谁"会变，靠 `_sess_source`（''/'fav'/'chart'）区分，取数一律走
        # `_sess_items()` / `_sess_lw()` / `_sess_key()` / `_sess_to_song()` 这层间接。
        # 之所以不改名成 `_sess_*`：这组名字在代码里出现 100+ 处、探针里 60+ 处，
        # 纯改名会把这一轮的改动量翻好几倍；语义务必按"会话"来读。
        self._fav_keys = _fav.keys()
        self._fav_session = False
        self._sess_source = ""          # '' | 'fav' | 'chart' —— 会话列表来自哪一页
        self._sess_keys = []            # 会话开始那一份"键序列"快照（判排行榜有没有换榜）
        self._fav_index = -1
        self._fav_failed = set()
        self._fav_ready = set()
        self._fav_skip_left = _fav.count()
        self._fav_auto = False          # 瞬时标记：`_fav_play_index` 起播期间为 True
        self._fav_auto_cur = False      # 当前这一首是不是"自动续播"点起来的
        # §2026-09-23（第 5 轮，用户第 8 条）：老收藏条目可能没存时长 → 听过一次就用
        # 引擎报的真实时长补上。这个集合记录"已经补过/试过"的键，避免反复写盘。
        self._fav_dur_fixed = set()
        self._rows_refresh_pending = False   # 行刷新已排队（合并多次请求）
        # 提前解析下一首（重试 3 次）的在途状态：token → 收藏键
        self._prefetch_token = 0
        self._fav_inflight = set()
        self._prefetch_pending = {}
        # §8.134：收藏键 → 歌曲字典（预取链接成功后要"顺手取歌词"，需要歌名/歌手/时长）
        self._prefetch_songs = {}
        self._engine_hooked = False
        self._sources_pending = False   # 音源状态查询在途（供确定性兜底判断）
        self._sources_waited_ms = 0     # 异步音源查询已等待时长（轮询兜底用）
        self._build_ui()
        # 2.0 M5.5 当前列表（影子列表）：
        #   · `current_queue_list` 是**数据宿主**（不显示；主壳抽屉负责显示）
        #   · `_current_queue_src` 记住镜像来自哪个原始列表（fav/chart/...），
        #     为空 = 从持久化恢复的"上一次的当前列表"
        self.current_queue_list = QListWidget(self)
        self.current_queue_list.setObjectName("currentQueueList")
        self.current_queue_list.hide()
        self._current_queue_label = ""
        self._current_queue_src = ""
        if self.as_panel:
            # 面板模式：本块不是窗口，整窗的移动/缩放归宿主（PanelShell）。
            # 两个窗口按钮改义为"宿主动作"，见 TiledWindow._wire_panel_mode 的同款说明。
            try:
                self.btn_min.clicked.disconnect()
                self.btn_close.clicked.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self.btn_min.clicked.connect(self.request_app_minimize.emit)
            self.btn_close.clicked.connect(self.request_hide_panel.emit)
        else:
            # 无边框：标题栏为拖拽区，边缘 8px 缩放；UI 就绪后注册事件过滤器
            self.setup_frameless(drag_widgets=[self.title_bar])
        self._apply_theme()
        # 显式跟随主窗口主题切换：本类继承的是 FramelessMixin（不是 FramelessDialog），
        # 拿不到 `_finalize_frameless` 里那段"沿父链找 theme_changed"的自动连接。
        # 只靠 PaletteChange 有时序不确定性（图标可能刷新不到），这里补一条确定性通路。
        try:
            sig = getattr(self.mw, "theme_changed", None)
            if sig is not None:
                sig.connect(self._apply_theme)
        except Exception:  # noqa: BLE001
            pass
        _EMITTER.search_done.connect(self._on_search_done)
        _EMITTER.tip_done.connect(self._on_kw_tip_done)   # §2026-11-09 搜索联想
        _EMITTER.url_done.connect(self._on_url_done)
        _EMITTER.download_done.connect(self._on_download_done)
        _EMITTER.sources_done.connect(self._on_sources_done)
        _EMITTER.cache_done.connect(self._on_cache_done)      # §项 I 本地音频缓存落盘
        _EMITTER.cache_progress.connect(self._on_cache_progress)   # §8.310 缓存进度
        _EMITTER.lyric_done.connect(self._on_lyric_done)      # §项 O 缓存歌词（静默）
        _EMITTER.lyric_verify_done.connect(self._on_lyric_verify_done)  # §歌词纠错（静默）
        _EMITTER.pic_done.connect(self._on_pic_done)          # §2026-09-21 缓存封面（静默）
        _EMITTER.prefetch_done.connect(self._on_prefetch_done)   # §2026-09-23 提前解析下一首
        _EMITTER.recache_done.connect(self._on_recache_done)     # §8.188 右键「重新缓存」
        _EMITTER.boards_done.connect(self._on_boards_done)       # §2026-09-23 榜单清单（左栏）
        _EMITTER.chart_done.connect(self._on_chart_done)         # §2026-09-23 某张榜的歌（右栏）
        _EMITTER.pltags_done.connect(self._on_pl_tags_done)      # §2026-09-23 第 3 轮 歌单分类
        _EMITTER.pllist_done.connect(self._on_pl_list_done)      # 歌单列表某一页
        _EMITTER.plsongs_done.connect(self._on_pl_songs_done)    # 某个歌单的歌
        _EMITTER.plsearch_done.connect(self._on_pl_search_done)   # 歌单搜索
        # §2026-09-23：引擎报"在线流自然播完" → 收藏列表按主窗口循环模式续播
        self._hook_engine_online_finished()
        # 在线流进度/播放状态周期刷新（500ms，仅在对话框存活期间运行）
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(500)
        self._play_timer.timeout.connect(self._refresh_playback)
        # AUD-002：当前列表落盘防抖。切歌/点行/拖排序都会调 `_save_current_queue`，
        # 原来每次整份 JSON + fsync（主线程）；现在 600ms 内合并成一次，退出时
        # `save_current_queue()` 走同步写兜底。
        self._queue_save_timer = QTimer(self)
        self._queue_save_timer.setSingleShot(True)
        self._queue_save_timer.setInterval(600)
        self._queue_save_index = None
        self._queue_save_timer.timeout.connect(
            lambda: self._save_current_queue(self._queue_save_index, defer=False))
        self.history_written.connect(self._refresh_history_soon)
        # §项 G：另挂一个起播校验 tick（同一 500ms 计时器）——"取址成功"不等于"真的响了"
        self._play_timer.timeout.connect(self._fo_tick)
        # 2026-11-17（用户）：累计实际听歌时长，30s 才进历史、90s 才算"喜欢"
        self._play_timer.timeout.connect(self._listen_tick)
        self._play_timer.start()
        self._refresh_sources(initial=True)

    # ------------------------------------------------------------- UI

    def _theme_colors(self):
        """本窗的颜色令牌（2.0 M0 起转发到 `core/theme.py`）。

        1.x 时这些色值就写在本方法里；现在统一到 `core/theme.theme_colors()`，
        返回值**逐键逐值不变**（`_probe_online_fav` 的 C 段会逐值比）。
        `self.dark` 仍然在这里顺手赋值 —— 历史原因：`_apply_theme` 会直接读它。
        """
        dark = self.dark = bool(getattr(self.mw, "dark_mode", True)
                                if self.mw is not None else True)
        return _theme.theme_colors(dark)

    def _apply_theme(self, *args, quick=False):
        # §8.280：`quick=True` 只刷**当前页 + 标题栏**（几十毫秒），
        # 不再对整窗 369 个子控件重抛光；隐藏页等切过去时再补。
        # 明暗切换仍走完整 `_apply_theme()`（需要换图标/所有页）。
        try:
            from core import theme as _th
            # 以 `mw.dark_mode` 为准（旧探针/旧代码会直接改宿主再调 `_apply_theme`）
            _mdark = (bool(getattr(self.mw, "dark_mode", True))
                      if self.mw is not None else bool(self.dark))
            _key = (_mdark, tuple(sorted(_th.runtime_theme().items())))
            if quick:
                if getattr(self, "_quick_theme_key", None) == _key:
                    return
                self._quick_theme_key = _key
            else:
                if getattr(self, "_theme_key", None) == _key:
                    return
                self._theme_key = _key
                self._quick_theme_key = _key
        except Exception:  # noqa: BLE001
            pass
        c = self._theme_colors()
        _bp = config.button_palette(self.dark)
        # §8.276（用户）：主窗口所有按钮统一成「歌手」字母分类按钮那种**
        # 无背景、无边框、悬停/选中文字变强调色**的样式（不再有实心底）。
        _btn_qss = (
            f"QPushButton {{ background:transparent; border:none;"
            f" color:{c['sub'].name()}; padding:5px 12px; }}"
            f"QPushButton:hover {{ background:transparent; color:{c['accent'].name()}; }}"
            f"QPushButton:pressed {{ background:transparent; color:{c['accent'].name()}; }}"
            f"QPushButton:checked {{ background:transparent; color:{c['accent'].name()};"
            f" font-weight:bold; }}"
            f"QPushButton:disabled {{ background:transparent;"
            f" color:{_bp['btn_off_fg']}; }}"
        )
        za = config.ZONE_COLORS.get("A", "#4FC3F7")
        zb = config.ZONE_COLORS.get("B", "#66BB6A")
        # 面板模式：不要圆角、不要外边框；圆角会在拼缝处露缺口，边框会画出内部分隔线
        _r = 0 if self.as_panel else 8
        _box = "none" if self.as_panel else f"1px solid {c['border'].name()}"
        # 面板模式的底色统一到主题令牌（§8.262：随强调色整体染色）。
        # 旧版这里写死 #2b2b2b / #f0f0f0，所以换主题色时上半部分永远不变。
        _body = c['panel']
        _bg = _body if self.as_panel else c['bg']
        # 2026-11-10（用户）：主壳铺背景图时，页面/列表用半透明面板，让整窗背景透出来。
        _bg_css = _theme.surface_css(
            self.dark, "panel" if self.as_panel else "bg",
            0.55 if self.as_panel else 0.30)
        # §8.288（用户）：铺背景图时列表底色直接用主底色（透明），不再压一层面板色，
        # 否则「我的列表」等页面能看出一圈和周围不一致的方框。
        _list_css = _theme.list_panel_css(self.dark)
        if _theme.wallpaper_on():
            # §8.304（用户）：铺图时这 5 个页面原来是全透明，内容区比主壳侧栏暗一档
            # （"首页和本地窗口对了，其他 5 个页面列表区和其他区域颜色还是有差别"）。
            # 改成和侧栏同一档面板色。
            _bg_css = _theme.surface_css(
                self.dark, "panel", 0.40 if self.dark else 0.30)
            # 外壳那层交给 QDialog 的 QSS 铺一次就够（`#tileContainer` 的调色板填充
            # 会被随后的 setStyleSheet 清掉 autoFillBackground，实测 af=False），
            # 所以这里保持透明，避免两层 alpha 叠成 0.64。
        # §8.304：外壳底色的**唯一**来源就是下面 `#tileContainer` 的 QSS `background:`。
        # 原来走 `_apply_container_bg()` 用调色板填，但外壳本身有 QSS 规则（border），
        # QStyleSheetStyle 会把没写 background 的部分按"透明"画，autoFillBackground
        # 形同没开 —— 实测铺图时整块面板全透明，内容区比侧栏暗一档。这里直接写进 QSS。
        _bg = QColor(0, 0, 0, 0)
        _own = (
            # 外壳（圆角 + 边框）：三窗口拼接靠它看起来是一整块。
            f"#tileContainer {{ border:{_box}; border-radius:{_r}px;"
            f" background:{_bg_css}; }}"
            f"QDialog {{ background:{_bg_css}; }}"
            f"QLabel {{ color:{c['fg'].name()}; background:transparent; font-size:13px; }}"
            # §项 N：「伴奏」勾选框已删除（用户 2026-11-09）；通用勾选框配色保留。
            f"QCheckBox {{ color:{c['sub'].name()}; background:transparent; font-size:12px; }}"
            # §2026-11-09（用户）：平台下拉**无边框**、紧凑；箭头加大到 14px、
            # 容器 20px（文本与箭头之间的空隙跟着收窄）。
            f"QComboBox#platformCombo[bareCombo=\"true\"] {{ background:transparent;"
            f" border:none; color:{c['fg'].name()}; border-radius:0;"
            f" padding:2px 0px 2px 4px; }}"
            f"QComboBox#platformCombo[bareCombo=\"true\"]::drop-down {{"
            f" subcontrol-origin: padding; subcontrol-position: top right;"
            f" width: 20px; height: 25px; right: 2px; border:none;"
            f" background:transparent; }}"
            f"QComboBox#platformCombo[bareCombo=\"true\"]::down-arrow {{"
            f" width: 14px; height: 14px; }}"
            # 标题栏透明 = 与窗口同色（用户 §2026-09-20："3 个窗口标题栏使用透明背景或与
            # 窗口同色背景"）。原来这里是比底色浅的 panel 色。
            f"#titleBar {{ background:transparent;"
            f" border-bottom:1px solid {c['sub'].name()}; }}"
            # §2026-09-23（用户第 4 条）："「搜索」与「收藏」选项卡使用与「本地列表」
            # 选项卡相同的配色" —— 色值口径**逐条对齐** `ui_playlist_window._apply_theme`
            # 的那份（未选中：透明底 + 副色文字 + 透明边；悬停：淡灰；选中：与列表选中行
            # 同色的实底 + 主文字色 + 细边 + 加粗）。少了 `border:1px solid transparent`
            # 那条，未选中的页签会因为边框宽度差 1px 而随选中状态左右跳动。
            f"QTabBar#onlineTabs {{ background:transparent; }}"
            f"QTabBar#onlineTabs::tab {{ background:transparent; color:{c['sub'].name()};"
            f" border:1px solid transparent; border-bottom:none;"
            f" border-top-left-radius:5px; border-top-right-radius:5px;"
            f" padding:3px 10px; margin-right:2px; font-size:12px; }}"
            f"QTabBar#onlineTabs::tab:hover {{ background:{c['tab_hover']}; }}"
            f"QTabBar#onlineTabs::tab:selected {{ background:{c['row_sel'].name()};"
            f" color:{c['fg'].name()}; border-color:{c['border'].name()};"
            f" font-weight:bold; }}"
            f"#zoneBtn, #zoneBtnA, #zoneBtnB {{ background:transparent; color:{c['sub'].name()};"
            f" border:none; border-radius:0; padding:2px 10px;"
            f" font-size:12px; font-weight:bold; }}"
            f"#zoneBtn:hover, #zoneBtnA:hover, #zoneBtnB:hover {{ background:transparent;"
            f" color:{c['accent'].name()}; }}"
            f"#zoneBtnA:disabled, #zoneBtnB:disabled {{ background:transparent;"
            f" color:{_bp['btn_off_fg']}; border:none; }}"
            f"#zoneBtn:checked {{ background:transparent; color:{c['accent'].name()};"
            f" border:none; }}"
            f"#zoneBtnA:checked {{ background:transparent; color:{za}; border:none; }}"
            f"#zoneBtnB:checked {{ background:transparent; color:{zb}; border:none; }}"
            # §2026-09-23（用户）：窗口控制键（—/□/×）**与主窗口同款** —— 对象名统一
            # `#tileCtrl`（`ui_tiled_window.py` 那份规则的同一套色值），并去掉原来
            # `#winClose:hover` 的**红色悬停**（用户："X 按钮鼠标悬停色是红色，改成跟
            # 其他窗口一致"）。主窗口/本地列表的 × 悬停就是 `btn_hover` 这个灰。
            #
            # ⚠ `padding:0px;` **不能省**（§8.126.1）。本窗下面还有一条窗口级的
            # `QToolButton { padding:5px 12px; }`（从 AVPlayer 那边留下来的、本来给"文字
            # 工具按钮"用的）。`#tileCtrl` 只声明了颜色/边框，**没声明 padding** —— 于是
            # padding 就由那条泛规则提供：22×22 的按钮被塞进 12px 的左右内边距后，
            # 内容区宽度 = 22−24 < 0，Qt 干脆**不画图标**（按钮只剩一个圆角边框）。
            # 症状就是"在线音乐右上角的 —/□/× 一片空，看着像图标颜色反了"。
            # 反查要点：图标本身是好的（`btn.icon().pixmap()` 取出来黑白都对），
            # 只有"渲染出来的按钮"里找不到任何图标像素 —— 那就是被内边距挤没了。
            f"#tileCtrl {{ background:transparent; color:{_bp['btn_fg']};"
            f" border:none; border-radius:0;"
            f" padding:0px; }}"
            f"#tileCtrl:hover {{ background:transparent; }}"
            f"#tileCtrl:pressed {{ background:transparent; }}"
            f"QLineEdit, QComboBox {{ background:{c['panel'].name()}; color:{c['fg'].name()};"
            f" border:1px solid {c['sub'].name()}; border-radius:5px; padding:4px 8px; }}"
            # §2026-09-21（用户）：平台下拉（网易/酷狗…）**弹出的那层列表**在夜晚还是白底。
            # `QComboBox` 只管收起来时那个框，弹层是它内部的 `QAbstractItemView`，
            # 不显式给样式就会掉回系统浅色调色板。配方与 `FramelessDialog` 里那份保持一致
            # （本窗继承的是 `FramelessWindow`，拿不到那份）。
            f"QComboBox QAbstractItemView {{ background:{c['panel'].name()};"
            f" color:{c['fg'].name()}; border:1px solid {c['sub'].name()};"
            f" outline:none;"
            f" selection-background-color:{c['row_sel'].name()};"
            f" selection-color:{c['fg'].name()}; }}"
            # 弹层里那一行"当前音源"的高亮：只写 `selection-background-color` 实测
            # **不生效**（整行仍是面板色，用户看不出当前是哪个平台），必须显式给
            # `::item:selected`。hover 同理（否则鼠标划过没有反馈）。
            f"QComboBox QAbstractItemView::item:selected {{"
            f" background:{c['row_sel'].name()}; color:{c['fg'].name()}; }}"
            f"QComboBox QAbstractItemView::item:hover {{"
            f" background:rgba(128,128,128,0.18); }}"
            # §8.197（用户第 4 条）搜索框的历史/联想下拉 —— §8.198 修：**这里写样式没用**。
            # 那个 popup 是 `Qt::Popup` 顶级控件、`parentWidget()` 是 None，不在本窗的控件树里，
            # 窗口样式表级联不到它（用户报"下拉还是白底黑字"）。它的主题样式改由
            # `_style_kw_popup()` 对 popup 实例**单独** `setStyleSheet`，色值口径与上面
            # 平台下拉逐条对齐（面板底 / 主文字 / 选中行色 / 细边）。
            # §2026-09-23（用户第 5 条）：平台下拉的箭头容器曾按"接上下边框"调过
            # （高度 25 / 左移 2px）。§2026-11-09 起平台下拉已**无边框**，那套
            # "线不截断"的微调不再需要；现在统一由带 `bareCombo` 属性的规则接管
            # （宽 20 / 箭头 14px，见下）。旧规则删除，避免两套尺寸打架。
            # §8.272（用户）：所有列表去掉外边框；行距 ×1.5（padding 5→12）。
            f"QListWidget {{ background:{_list_css}; color:{c['fg'].name()};"
            f" border:none; border-radius:6px; outline:none; }}"
            f"QListWidget::item {{ padding:12px 8px; border-radius:4px; }}"
            # §2026-09-23：搜索结果列表每行是自定义控件（含 22px 按钮），必须把
            # `::item` 内边距清零 —— 否则行控件只剩 18px 高，按钮上下被裁（实测）。
            # 内边距交给行控件自己的布局（`_make_row_widget` 里的 setContentsMargins）。
            f"QListWidget#resultList::item, QListWidget#favList::item,"
            f" QListWidget#chartList::item, QListWidget#plSongs::item,"
            f" QListWidget#artistSongs::item, QListWidget#plsaveList::item,"
            f" QListWidget#historyList::item, QListWidget#clistList::item {{"
            f" padding:0px; }}"
            # §8.272（用户）：左右结构页面的竖向分隔线（列表/按钮本身不再画边框）
            f"QFrame#vSep {{ background:{c['border'].name()}; border:none; }}"
            # §8.273（用户）：排行榜/我的列表顶部标题下的横线
            f"QFrame#hSep {{ background:{c['border'].name()}; border:none; }}"
            f"QLabel#mylistTitle {{ color:{c['fg'].name()};"
            f" font-size:13px; font-weight:600; padding:2px 0px; }}"
            f"QPushButton#plSort {{ background:transparent; color:{_bp['btn_fg']};"
            f" border:none; border-radius:0; padding:2px 10px; }}"
            f"QPushButton#plSort:hover {{ background:transparent; color:{c['accent'].name()}; }}"
            f"QPushButton#plSort:checked {{ background:transparent;"
            f" color:{c['accent'].name()}; font-weight:bold; }}"
            f"QPushButton#plPageBtn {{ background:transparent; color:{_bp['btn_fg']};"
            f" border:none; border-radius:0; padding:0px;"
            f" font-size:11px; }}"
            f"QPushButton#plPageBtn:hover {{ background:transparent;"
            f" color:{c['accent'].name()}; }}"
            f"QPushButton#plPageBtn:checked {{ background:transparent;"
            f" color:{c['accent'].name()}; font-weight:bold; }}"
            f"QPushButton#iconBtn {{ background:transparent; color:{_bp['btn_fg']};"
            f" border:none; border-radius:0; padding:0px;"
            f" font-size:14px; }}"
            f"QPushButton#iconBtn:hover {{ background:transparent;"
            f" color:{c['accent'].name()}; }}"
            # §2026-09-23（第 6 轮，用户第 1 条）：「返回」没得回时要**变灰**。
            # 图标"压暗"由 `_sync_back_btn` 换灰度图实现（QSS 改不动 PNG），
            # 这里再把描边也调淡一档，两者一起才像"不可用"（`_probe_btn_style` 只查
            # 可用态，禁用态不在它的取样集合里）。
            f"QPushButton#iconBtn:disabled {{ background:transparent;"
            f" border-color:rgba(128,128,128,0.35); }}"
            # §2026-11-07 第四轮：「歌曲/歌单」切换按钮已删除（搜索解耦），这段配色随之作废。
            # ⚠ 这里必须是 `c['sub'].name()`。第 5 轮写成 `{c['sub']}`（漏了 `.name()`），
            # 插值出来是 `PySide6.QtGui.QColor.fromRgbF(...)` —— **不是合法 CSS 颜色**。
            # Qt 的样式表解析器碰到这个非法值会**从这里往后整段失效**，紧接着的
            # `QListWidget::item:selected` 一并被丢掉 → 四个列表（在线音乐/歌单/排行榜/收藏）
            # 的选中行背景统统不画（用户报告："选中项颜色都不变了"）。
            # 教训：QSS 里插色值**一律 `.name()`**（或 `config.*` 配方），别直接格式化 QColor。
            f"QLabel#rowSub {{ color:{c['sub'].name()}; font-size:11px; }}"
            f"QListWidget::item:hover {{ background:rgba(128,128,128,0.15); }}"
            f"QListWidget::item:selected {{ background:{c['row_sel'].name()}; color:{c['fg'].name()}; }}"
            # §2026-09-23（用户）：行内时长（在「收藏」按钮左侧）用"次要文字色"，
            # 与本地列表的时长同色，不抢曲名的主体地位。
            f"QLabel#rowDur {{ color:{c['sub'].name()}; font-size:11px; "
            f" background:transparent; }}"
            # §2026-09-23（聚合搜索）：行内"平台小标签"—— 次要色 + 淡底，做成小 chip。
            # 淡底用半透明灰（与行 hover 同一档），亮/暗两套都自然。
            f"QLabel#rowPlat {{ color:{c['sub'].name()};"
            f" background:rgba(128,128,128,0.18); border-radius:3px; font-size:10px; }}"
            f"QScrollBar:vertical {{ background:transparent; width:6px; margin:0; }}"
            f"QScrollBar::handle:vertical {{ background:{c['scroll'].name()};"
            f" min-height:30px; border-radius:3px; }}"
            f"QScrollBar::handle:vertical:hover {{ background:{c['scroll_hover'].name()}; }}"
            f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}"
            f"QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background:transparent; }}"
            f"QToolButton {{ background:transparent; color:{_bp['btn_fg']};"
            f" border:none; border-radius:0; padding:5px 12px; }}"
            f"QToolButton:hover {{ background:transparent; color:{c['accent'].name()}; }}"
            f"QSlider::groove:horizontal {{ height:6px; background:{c['panel'].name()};"
            f" border-radius:3px; }}"
            f"QSlider::sub-page:horizontal {{ background:{c['accent'].name()}; border-radius:3px; }}"
            f"QSlider::handle:horizontal {{ width:12px; height:12px; margin:-3px 0;"
            f" border-radius:6px; background:#e0e0e0; }}"
            f"QPushButton#pageBtn {{ background:transparent; color:{_bp['btn_fg']};"
            f" border:none; border-radius:0; padding:2px 10px; }}"
            f"QPushButton#pageBtn:hover {{ background:transparent;"
            f" color:{c['accent'].name()}; }}"
            f"QPushButton#pageBtn:checked {{ background:transparent;"
            f" color:{c['accent'].name()}; font-weight:bold; }}"
            # 2026-11-10（用户）：列表正上方的整单播放按钮（字大、与歌曲左对齐）
            # 2026-11-11（用户）：取消强调色，改用默认文字色
            f"QPushButton#listPlayBtn {{ background:transparent;"
            f" color:{c['fg'].name()}; border:none; border-radius:0;"
            f" padding:2px 8px; font-size:14px; font-weight:600; }}"
            f"QPushButton#listPlayBtn:hover {{ background:transparent;"
            f" color:{c['fg'].name()}; }}"
            # §2026-11-09（用户）：搜索/返回这类"贴在输入框里或旁边的图标按钮"不要边框。
            f"QPushButton#bareBtn {{ background:transparent; border:none;"
            f" border-radius:0; padding:0px; }}"
            f"QPushButton#bareBtn:hover {{ background:transparent;"
            f" color:{c['accent'].name()}; }}"
            f"QPushButton#bareBtn:disabled {{ background:transparent; }}"
            # §2026-11-09（用户）：搜索结果列表不要外边框。
            f"QListWidget#resultList {{ border:none; }}"
        )
        # 通用按钮/工具按钮 → 统一配方（放在 `#pageBtn` 等专用规则**之前**）
        # §2026-09-23：右键菜单的配色也从统一配方取（原先这里手写了一份 `QMenu` 规则，
        # 而本地列表面板那份漏了 → 用户报"本地列表右键菜单不跟亮暗主题"。配方只留一处）。
        _qss = (_btn_qss + _own + config.menu_qss(bool(self.dark))
                + config.combo_arrow_qss(bool(self.dark)))
        if quick and getattr(self, "stack", None) is not None \
                and getattr(self, "title_bar", None) is not None:
            # §8.280：只抛光"当前页 + 标题栏"两棵小树（实测 ≈7ms + ≈1ms）。
            # `self` 上仍是上一轮完整 QSS，但当前页自己的样式表优先级更高，
            # 会覆盖颜色；隐藏页保持旧色，切页时补刷（`_on_page_tab_changed`）。
            self._page_qss = _qss
            self.title_bar.setStyleSheet(_qss)
            page = self.stack.currentWidget()
            if page is not None:
                page.setStyleSheet(_qss)
            self._apply_container_bg(_bg)
            self._style_kw_popup()
            self._update_status_colors(c)
            self._apply_current_page_local_theme()
            return
        # 完整主题（启动/明暗切换）：窗口级 QSS 覆盖所有页，清掉页级覆盖，
        # 避免下次换染色时旧页级 QSS 反过来压住新色。
        self._page_qss = ""
        self.setStyleSheet(_qss)
        for _p in getattr(self, "_pages", {}).values():
            try:
                _p.setStyleSheet("")
            except Exception:  # noqa: BLE001
                pass
        if getattr(self, "title_bar", None) is not None:
            self.title_bar.setStyleSheet("")
        self._apply_container_bg(_bg)
        # §8.198：搜索历史下拉那个 popup **不在本窗控件树里**（`parentWidget()` 是 None），
        # 窗口样式表到不了它 → 每轮换主题都得**单独**给它刷一次，否则它永远停在白底黑字。
        self._style_kw_popup()
        self._update_status_colors(c)
        # 窗口控制图标随主题黑白变体
        # （守卫：`_apply_theme` 也可能被构建期的 PaletteChange 提前触发，此时标题栏还没建好）
        if not hasattr(self, "btn_min"):
            return
        dark = bool(getattr(self, "dark", True))
        self.btn_min.setIcon(window_control_icon("minimize", dark))
        self.btn_close.setIcon(window_control_icon("x", dark))
        self._update_max_icon()
        # 内容区图标按钮同样随主题换黑/白变体（原先漏了 → 切主题后图标留在旧变体上）
        self._refresh_icon_buttons()
        # §8.250：歌手页是**局部 setStyleSheet**（网格/字母条/搜索框），不跟窗口级 QSS 走，
        # 换主题必须单独刷一次；字母兜底头像也在这里重建（颜色变了）。
        try:
            self._apply_artist_theme()
            if getattr(self, "_artist_rows", None):
                self._rebuild_artist_icons()
        except Exception:  # noqa: BLE001
            pass
        # §2026-11-07 第四轮：歌单页同样是局部 setStyleSheet（网格/卡片/空提示）。
        try:
            self._apply_pl_theme()
        except Exception:  # noqa: BLE001
            pass
        # 2026-11-11（用户）：排行榜改成网格卡片，也有局部样式/位图封面要跟主题换。
        try:
            self._apply_chart_theme()
        except Exception:  # noqa: BLE001
            pass
        # §2026-11-07 第五轮：「我的列表」左栏与歌单收藏页
        try:
            self._apply_mylist_theme()
        except Exception:  # noqa: BLE001
            pass

    def _apply_container_bg(self, color):
        """§8.280：外壳底色用调色板填，避免每轮换染色对整棵子树重抛光。"""
        w = getattr(self, "_shell_container", None)
        if w is None:
            return
        try:
            pal = w.palette()
            pal.setColor(QPalette.Window, QColor(color))
            w.setPalette(pal)
            w.setAutoFillBackground(True)
            w.update()
        except Exception:  # noqa: BLE001
            pass

    def _update_status_colors(self, c):
        """底部状态行是直接 setStyleSheet 的，窗口级 QSS 换色时它不会自动跟。"""
        qss = f"color:{c['sub'].name()}; font-size:12px;"
        for _name in ("lbl_status", "lbl_target"):
            lbl = getattr(self, _name, None)
            if lbl is not None:
                try:
                    lbl.setStyleSheet(qss)
                except Exception:  # noqa: BLE001
                    pass
        # 2026-11-23（用户）：「▶播放此列表」的悬停强调色（文字自绘，QSS 管不到）
        for _name in ("btn_mylist_play", "btn_chart_play"):
            btn = getattr(self, _name, None)
            if btn is None:
                continue
            try:
                fn = getattr(btn, "set_hover_color", None)
                if callable(fn):
                    fn(c["accent"])
                fn = getattr(btn, "set_icon_dark", None)
                if callable(fn):
                    fn(bool(getattr(self, "dark", True)))
            except Exception:  # noqa: BLE001
                pass

    def _apply_current_page_local_theme(self):
        """当前页若还有局部 setStyleSheet（歌单/歌手/我的列表），跟着刷一次。"""
        try:
            key = self._cur_page()
        except Exception:  # noqa: BLE001
            return
        try:
            if key == "playlist":
                self._apply_pl_theme()
            elif key == "chart":
                self._apply_chart_theme()
            elif key == "artist":
                self._apply_artist_theme()
                # AUD-092：快速换色（只换强调色）也走这里 —— 字母兜底头像必须重建，
                # 否则会停在旧强调色，与同屏已变色的按钮形成色差。
                if getattr(self, "_artist_rows", None):
                    self._rebuild_artist_icons()
            elif key == "mylist":
                self._apply_mylist_theme()
        except Exception:  # noqa: BLE001
            pass

    # 内容区"无状态"图标按钮 → (图标名, 是否用主目录 assets/Icons)。
    # §2026-09-23（第 5 轮）：搜索 / 返回 两个按钮也改成图标了（`bx_search` /
    # `arrow_go_back_fill`，资产在 `assets/Icons/`），一并登记 —— 少了这两行，
    # 运行中切换亮暗主题时它们会**留在旧变体**上（白图标贴浅底看不见）。
    # §2026-09-23（第 6 轮）：原来那个 `btn_download` 已经删掉（用户第 3 条），从表里移除；
    # `btn_back` 还有"禁用态要压暗"的需求，登记完由 `_refresh_icon_buttons` 末尾的
    # `_sync_back_btn()` 再按可用性重设一次图标。
    _ICON_BTNS = (
        ("btn_search", "bx_search", True),
        # 2026-11-10（用户）：搜索栏右侧的「返回」统一换成 arrow_back_up 图标
        ("btn_back", "arrow_back_up", True),
        ("btn_artist_back", "arrow_back_up", True),
        # §2026-11-07 第四轮：歌手搜索栏右侧的「搜索」按钮
        ("btn_artist_search", "bx_search", True),
        # §2026-11-07 第四轮：歌单页自己的搜索/后退按钮
        ("btn_pl_search", "bx_search", True),
        ("btn_pl_back", "arrow_back_up", True),
    )

    def _refresh_icon_buttons(self):
        """按**当前主题**重设内容区图标按钮的黑/白变体。

        为什么必须显式刷新：`_apply_theme()` 原先只重设了标题栏的最小化/最大化/关闭
        （走 `window_control_icon`），**没管内容区的图标按钮**。于是"运行中切换主题（深↔浅）"时
        下载等按钮会**留在旧主题的变体**上——白天模式下白图标贴在浅色底上几乎看不见
        （用户反馈"白天模式的下载按钮错了"）。

        §2026-09-20：本方法只处理"无状态"图标按钮（§2026-09-23 第 6 轮起只剩搜索/返回）；
        播放/暂停、静音/音量、循环那几个控件已随播放行删除（AUD-119 连对应方法一并删除）。
        """
        for attr, name, main in self._ICON_BTNS:
            b = getattr(self, attr, None)
            if b is not None:
                b.setIcon(self._icon(name, main))
        # §2026-09-23（第 6 轮）：「返回」还分可用/禁用两种观感（禁用要压暗），
        # 上面那圈只会给它普通图标，这里按当前可用性再定一次。
        self._sync_back_btn()
        self._sync_artist_back_btn()   # §8.250 第三轮：歌手页的「后退」同样分可用/禁用
        self._sync_pl_back_btn()       # §2026-11-07 第四轮：歌单页的「后退」同理
        self._sync_row_btn_icons()     # §2026-09-23：搜索结果每行的心形/下载也要跟主题
        try:
            self._refresh_playback()   # 播放/暂停 + 静音/音量（带状态，复用既有逻辑）
        except Exception:  # noqa: BLE001
            pass

    def _build_title_bar(self):
        """自绘标题栏：选项卡（在线音乐 / 收藏）+ 最小化/最大化/关闭

        §2026-09-23（用户第 4 条）：标题栏原来是一个静态标题文字「在线音乐」，用户要求
        "把在线音乐标题改成选项卡，右侧增加「收藏」选项卡"，后又要求"「搜索」选项卡
        文本改为「在线音乐」" —— 于是两个页签是 **在线音乐 | 收藏**，窗口标题
        （`windowTitle`）也是「在线音乐」。配色与**本地列表**的选项卡一致
        （见 `_apply_theme` 里 `QTabBar#onlineTabs` 那几条，色值口径与
        `ui_playlist_window._apply_theme` 完全相同）。

        布局细节：选项卡条**按内容宽度**（`setExpanding(False)`）左对齐，其后照旧
        `addStretch(1)` 留出可拖动的空白。
        """
        title_bar = QWidget()
        title_bar.setObjectName("titleBar")
        # §2026-09-23（用户）："把它改成跟主窗口标题栏尺寸一致吧（包括按钮）"。
        # 主窗口那份在 `ui_tiled_window.py::_build_title_bar`：高 **32**、内边距
        # **(10, 4, 6, 4)**、间距 **4**、窗口控制键 **22×22**（图标 12×12）。
        # 原来这里是 34 / (12,8,10,2) / 6、按钮 28×24，比主窗口高一档、按钮大一圈，
        # 三块并排时看着不齐。内边距能与主窗口一样小，是因为外层还有 10px 阴影留白，
        # 按钮并不落在窗口边缘那圈 8px 缩放命中区里（同 `_TILE_MARGIN`）。
        title_bar.setFixedHeight(32)
        tb = QHBoxLayout(title_bar)
        tb.setContentsMargins(10, 4, 6, 4)
        tb.setSpacing(4)

        self.tab_bar = QTabBar()
        self.tab_bar.setObjectName("onlineTabs")
        self.tab_bar.setDrawBase(False)         # 不要贴边基线（标题栏自己已有下边框）
        self.tab_bar.setExpanding(False)        # 两个选项卡按内容宽度，不铺满整条
        self.tab_bar.setFocusPolicy(Qt.NoFocus)
        self.tab_bar.setCursor(Qt.PointingHandCursor)
        self.tab_bar.setUsesScrollButtons(False)
        # 高度 = 标题栏内容区高度（32 − 上 4 − 下 4 = 24），与「本地列表」的选项卡条同高；
        # 选项卡的 `padding` 也改成与它一致的 `3px 10px`（改前是 2px，比它矮 1px）
        self.tab_bar.setFixedHeight(24)
        # 页签**按 `_PAGES` 生成**（用户 §2026-09-23 第 3 条改顺序：在线音乐 → 歌单 →
        # 排行榜 → 收藏）。原来三行 `addTab` 写死在这里，顺序与"哪一页对应哪个列表"
        # 是两处独立事实，改顺序就会错位；现在两者同源（`_PAGES`）。
        for _key, _label in _PAGES:
            self.tab_bar.addTab(_label)
        self.tab_bar.currentChanged.connect(self._on_page_tab_changed)
        tb.addWidget(self.tab_bar)
        tb.addStretch(1)

        # A/B 分区切换按钮：本项目是**单分区**播放器，没有 B 区，故不创建（保持三窗布局整洁）
        self._zone_btn_map = {}

        # 窗口控制：最小化 / 最大化（还原）/ 关闭
        self.btn_min = self._make_win_ctrl_btn("minimize")
        self.btn_min.clicked.connect(self.showMinimized)
        self.btn_max = self._make_win_ctrl_btn("maximize")
        self.btn_max.clicked.connect(self.toggle_maximize)
        self.btn_close = self._make_win_ctrl_btn("x")
        self.btn_close.clicked.connect(self.close)
        tb.addWidget(self.btn_min)
        tb.addWidget(self.btn_max)
        tb.addWidget(self.btn_close)
        return title_bar

    def _page_index(self, key) -> int:
        """页键 → 内容区下标（找不到返回 -1）。页签下标与 `stack` 下标同源，见 `_PAGES`。"""
        for i, (k, _t) in enumerate(_PAGES):
            if k == key:
                return i
        return -1

    def _cur_page(self) -> str:
        """当前内容区是哪一页（页键）；还没建栈时按"在线音乐"算。"""
        stack = getattr(self, "stack", None)
        if stack is None:
            return _PAGES[0][0]
        i = stack.currentIndex()
        return _PAGES[i][0] if 0 <= i < len(_PAGES) else _PAGES[0][0]

    def _on_page_tab_changed(self, idx):
        """标题栏选项卡切换 —— 顺序见 `_PAGES`（在线音乐 → 歌单 → 排行榜 → 收藏）。

        守卫是必需的：`QTabBar.addTab()` 在**建选项卡条的时候**就会发一次
        `currentChanged(0)`，而那时 `self.stack` 还没建（`_build_title_bar` 早于
        `_build_ui` 里的内容区）—— 不守就会在启动时打一串槽内异常。
        """
        stack = getattr(self, "stack", None)
        if stack is None:
            return
        i = max(0, int(idx))
        if i < stack.count():
            stack.setCurrentIndex(i)
        # §8.280：快速换色时只有当前页有新的页级 QSS；切到隐藏页时在这里补刷。
        _pq = getattr(self, "_page_qss", "")
        if _pq:
            try:
                stack.currentWidget().setStyleSheet(_pq)
            except Exception:  # noqa: BLE001
                pass
        self._apply_current_page_local_theme()
        key = _PAGES[i][0] if i < len(_PAGES) else "search"
        # §8.297（用户）：进入页面先把状态栏换成该页的用途说明
        _def_status = _PAGE_STATUS.get(key)
        if _def_status:
            self.lbl_status.setText(_def_status)
        if key == "mylist":
            # §2026-11-07 第五轮：收藏/历史/歌单收藏三合一 —— 先刷新左栏列表名，
            # 再按当前选中的子页刷内容（`_mylist_kind` 由左栏点击维护）。
            self._refresh_mylist_nav()
            self._mylist_show_current(sub=self._mylist_kind)
        elif key == "chart":
            # 首次切进来才去拉排行榜清单（静态表，很快；之后切来切去不重复拉）
            if getattr(self, "chart_board_list", None) is not None \
                    and self.chart_board_list.count() == 0:
                self._refresh_chart_boards()
        elif key == "artist":                                       # §8.250
            self._enter_artist_page()
        elif key == "playlist":
            # 首次切进来才去拉歌单分类（之后切来切去不重复拉）
            if not getattr(self, "_pl_ready", False):
                self._pl_load_tags()
            # §2026-11-08：切回来时核一次"每页几条"（离开期间窗口可能被缩放，隐藏页收不到 Resize）
            _t = getattr(self, "_pl_resize_timer", None)
            if _t is not None:
                _t.start()
        else:
            # §8.200（用户）：切到「在线音乐」只把光标放进搜索框，**不主动弹下拉**
            # （要"输入文本"或"鼠标点搜索框"才弹）。顺手把上次留下的下拉收掉，
            # 免得从别的页切回来时它还挂在列表上面。
            self._hide_kw_popup()
            self.edit_kw.setFocus()

    def show_search_page(self):
        """切到「在线音乐」（搜索）页，已在则不动。

        §8.141（用户）：在**歌单 / 排行榜**列表里右键「搜索"…"」，搜索其实发出去了，但界面
        还停在原来那一页 —— 用户看不到结果，以为"没搜"。所以联动搜索前先把页签切过去。

        两个都设：`tab_bar.setCurrentIndex` 会（在**变化时**才）发 `currentChanged` →
        `_on_page_tab_changed` 同步 `stack`；已在目标页时那个信号不发，所以再兜一次
        `stack.setCurrentIndex`，保证"页签"和"内容区"永远一致（页键单一事实来源见 `_PAGES`）。
        """
        i = self._page_index("search")
        if i < 0:
            return
        try:
            if self.tab_bar.currentIndex() != i:
                self.tab_bar.setCurrentIndex(i)
        except Exception:  # noqa: BLE001
            pass
        try:
            stack = getattr(self, "stack", None)
            if stack is not None and stack.currentIndex() != i:
                stack.setCurrentIndex(i)
        except Exception:  # noqa: BLE001
            pass

    def _make_zone_btn(self, text, obj_name):
        b = QPushButton(text)
        b.setObjectName(obj_name)
        b.setCheckable(True)
        b.setFixedHeight(24)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(f"播放到 {text}")
        b.clicked.connect(self._on_zone_btn_clicked)
        return b

    def _make_win_ctrl_btn(self, icon_name):
        """窗口控制键 —— **与主窗口同款**：`QToolButton` + `#tileCtrl`、22×22、图标 12×12。

        §2026-09-23（用户）两件事一起修：
          · "改成跟主窗口标题栏尺寸一致（包括按钮）" —— 主窗口 `ui_tiled_window._ctrl_btn`
            就是 `QToolButton`/`#tileCtrl`/22×22/图标 12×12；
          · "在线音乐窗口的 X 按钮鼠标悬停色是红色，把它改成跟其他窗口一致" —— 红悬停是
            原来 `#winClose:hover` 那条规则，换成 `#tileCtrl` 后自然走统一次的
            `btn_hover`（主窗口/本地列表的 × 也是这个色）。
        另外 22×22 在"标题栏 32、内容区 4..27"里稳稳放得下（原来 28×24 是比谁都不像）。
        """
        b = QToolButton()
        b.setObjectName("tileCtrl")
        b.setFixedSize(22, 22)
        b.setCursor(Qt.PointingHandCursor)
        b.setIcon(window_control_icon(icon_name, bool(getattr(self, "dark", True))))
        b.setIconSize(QSize(12, 12))
        return b

    def _build_search_page(self):
        return _pages.build_search_page(self)
    def _build_fav_page(self):
        return _pages.build_fav_page(self)
    def _build_history_page(self):
        return _pages.build_history_page(self)
    def _build_mylist_page(self):
        return _pages.build_mylist_page(self)
    def _build_plsave_page(self):
        return _pages.build_plsave_page(self)
    def _apply_mylist_theme(self):
        """「我的列表」局部配色：左栏列表名 + 歌单收藏页标题。"""
        c = self._theme_colors()
        # §8.288（用户）：铺背景图时列表底色直接用主底色（透明），不再压一层面板色，
        # 否则「我的列表」等页面能看出一圈和周围不一致的方框。
        _list_css = _theme.list_panel_css(self.dark)
        nav = getattr(self, "mylist_nav", None)
        if nav is not None:
            nav.setStyleSheet(
                f"QListWidget#mylistNav {{ background:{_list_css};"
                f" color:{c['fg'].name()}; border:none;"
                f" border-radius:6px; outline:none; font-size:12px; }}"
                f"QListWidget#mylistNav::item {{ padding:12px 8px; border-radius:4px; }}"
                f"QListWidget#mylistNav::item:hover {{ background:rgba(128,128,128,0.15); }}"
                f"QListWidget#mylistNav::item:selected {{"
                f" background:{c['row_sel'].name()}; color:{c['fg'].name()}; }}")
        lbl = getattr(self, "lbl_plsave_title", None)
        if lbl is not None:
            lbl.setStyleSheet(
                f"color:{c['fg'].name()}; font-size:13px; font-weight:600;")

    def _refresh_mylist_nav(self):
        """重建左栏：我的收藏 / 历史试听 / 各个歌单收藏（保持选中项）。"""
        nav = getattr(self, "mylist_nav", None)
        if nav is None:
            return
        cur_kind = self._mylist_kind
        cur_key = self._clist_key if cur_kind == "cl" else self._plsave_key
        nav.blockSignals(True)
        nav.clear()
        self._mylist_add_item(f"我的收藏（{_fav.count()}）", "fav", "")
        self._mylist_add_item(f"历史试听（{_hist.count()}）", "hist", "")
        for lst in _plsave.all_lists():
            tip = "  ·  ".join(x for x in (
                str(lst.get("author") or ""),
                f"{_safe_int(lst.get('song_count'))} 首") if x)
            self._mylist_add_item(str(lst.get("name") or "未命名歌单"), "pl",
                                  str(lst.get("key") or ""), tip)
        # 2.0 M3：自定义列表（在线 + 本地混合）。放在歌单收藏之后，
        # 最后永远有「＋ 新建列表」——顺序与用户口径一致（列表管理都在「我的列表」里）。
        for lst in _clist.list_meta():
            # AUD-012：`list_meta()` 只返回 id/name/ts/count（不再复制全部条目），
            # 条目数直接读 `count`，不能再 `len(lst['items'])`。
            self._mylist_add_item(
                f"{lst['name']}（{int(lst.get('count') or 0)}）", "cl", lst["id"],
                "自定义列表（在线 + 本地混合）")
        self._mylist_add_item("＋ 新建列表", "new", "")
        row = 0
        for i in range(nav.count()):
            k, key = nav.item(i).data(Qt.UserRole) or ("", "")
            if k == cur_kind and (k not in ("pl", "cl") or key == cur_key):
                row = i
                break
        nav.setCurrentRow(row)
        nav.blockSignals(False)

    def _mylist_add_item(self, text, kind, key, tip=""):
        it = QListWidgetItem(text)
        it.setData(Qt.UserRole, (kind, key))
        if tip:
            it.setToolTip(tip)
        self.mylist_nav.addItem(it)

    def _on_mylist_nav_clicked(self, item):
        if item is None:
            return
        kind, key = item.data(Qt.UserRole) or ("fav", "")
        if kind == "new":
            self._mylist_new_custom()      # 2.0 M3：新建自定义列表
            return
        self._mylist_kind = kind
        if kind == "pl":
            self._plsave_key = key
        elif kind == "cl":
            self._clist_key = key
        self._mylist_show_current(sub=kind)

    def _mylist_show_current(self, sub="fav"):
        """把右栏切到 `sub` 对应的子页并刷内容（`fav` / `hist` / `pl`）。"""
        if sub == "hist":
            self._mylist_kind = "hist"
            self._mylist_stack.setCurrentIndex(1)
            self._refresh_history_list()
            self.lbl_status.setText(
                f"历史试听：最近 {int(getattr(_hist, 'UI_LIMIT', 100))} 条"
                f"（最多保留 {int(getattr(_hist, 'MAX_ITEMS', 1000))} 条）")
            return
        if sub == "cl":                          # 2.0 M3：自定义列表
            if not getattr(self, "_clist_key", ""):
                sub = "fav"
            else:
                self._mylist_kind = "cl"
                self._ensure_clist_page()
                self._mylist_stack.setCurrentWidget(self._clist_page)
                self._load_clist(self._clist_key)
                return
        if sub == "pl":
            if not getattr(self, "_plsave_key", ""):
                sub = "fav"                     # 没有选中的歌单收藏 → 退回我的收藏
            else:
                self._mylist_kind = "pl"
                self._mylist_stack.setCurrentIndex(2)
                self._load_plsave(self._plsave_key)
                return
        self._mylist_kind = "fav"
        self._mylist_stack.setCurrentIndex(0)
        self._refresh_fav_list()
        self.lbl_status.setText("我的收藏：你收藏的歌曲")

    # ------------------------------------------------ 2.0 M3：自定义列表
    def _ensure_clist_page(self):
        """自定义列表页（懒建）：标题 + 条目列表；复用「我的列表」右栏的堆栈。"""
        if getattr(self, "_clist_page", None) is not None:
            return self._clist_page
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        # 2026-11-10（用户）：列表上方那行"自定义列表名 · N 首 · 在线 + 本地混合"删除
        # 会自己算落点的拖拽列表（与收藏页同一个控件，见 ui_reorder_list 的说明）
        self.clist_list = ReorderListWidget()
        self.clist_list.setObjectName("clistList")
        # §8.298：行内多列由行控件画，委托别再叠画一遍 item text
        self.clist_list.setItemDelegate(RowWidgetDelegate(self.clist_list))
        self.clist_list.setAlternatingRowColors(False)
        self.clist_list.itemDoubleClicked.connect(self._on_clist_play)
        self.clist_list.rows_dropped.connect(self._on_clist_rows_dropped)
        self.clist_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.clist_list.customContextMenuRequested.connect(self._clist_item_menu)
        self._clist_loader = LazyRowWidgets(
            self.clist_list,
            lambda i: self._attach_clist_row(self.clist_list.item(i)),
            batch=24, parent=self)
        box.addWidget(self.clist_list, 1)
        self._mylist_stack.addWidget(page)
        self._clist_page = page
        return page

    def _load_clist(self, lid):
        d = _clist.get(lid) or {}
        items = d.get("items") or []
        name = str(d.get("name") or "未命名列表")
        self.clist_list.clear()
        for it in items:
            # AUD-100：坏行（不是 dict / 时长是字符串）跳过或安全转换，不再打断整页加载
            if not isinstance(it, dict):
                continue
            if it.get("kind") == "local":
                path = str(it.get("path") or "")
                row = QListWidgetItem(str(it.get("name") or ""))
                row.setData(Qt.UserRole, {
                    "__local__": path,
                    "name": str(it.get("name") or ""),
                    "duration": _safe_int(it.get("duration"))})
                row.setToolTip(path or "（路径为空）")
            else:
                song = {
                    "platform": str(it.get("platform") or ""),
                    "id": str(it.get("id") or ""),
                    "name": str(it.get("name") or ""),
                    "artist": str(it.get("artist") or ""),
                    "album": str(it.get("album") or ""),
                    "duration": _safe_int(it.get("duration")),
                    "cover": str(it.get("cover") or ""),
                }
                text = song["name"] + (f" - {song['artist']}" if song["artist"] else "")
                row = QListWidgetItem(text)
                row.setData(Qt.UserRole, song)
                row.setToolTip(
                    f"{song['name']} - {song['artist']}\n平台："
                    f"{_PLATFORM_NAMES.get(song['platform'], song['platform'] or '?')}")
            row.setSizeHint(QSize(0, _ROW_H))
            self.clist_list.addItem(row)
        # 用户 2026-11-11：自定义列表也可能几百首，行控件只挂视口附近
        self._clist_loader.reset()
        self.lbl_status.setText(f"自定义列表《{name}》：双击播放，右键可删除条目")

    def _attach_clist_row(self, item):
        """自定义列表行（§8.298 用户口径）：歌名（占满剩余） | 时长 | 大小/下载按钮。

        · 本地条目 → 第三列显示**文件大小**（先在磁盘上找不到就留 `--`）；
        · 在线条目 → 第三列是**下载按钮**，与搜索/收藏列表同一套 `_make_row_btn`。
        """
        if item is None or self.clist_list.itemWidget(item) is not None:
            return
        song = item.data(Qt.UserRole) or {}
        path = str(song.get("__local__") or "")
        name = str(song.get("name") or item.text() or "")
        duration_ms = _dur_ms_of_song(song)
        kind = "本地" if path else "在线"
        row = QWidget()
        row.setObjectName("resultRow")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(8, 10, 6, 10)
        lay.setSpacing(8)
        lb = _ElideLabel(name, row)
        lb.setObjectName("rowText")
        lay.addWidget(lb, 1)
        dur = QLabel(_fmt_dur(duration_ms), row)
        dur.setObjectName("rowDur")
        dur.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        dur.setFixedWidth(40)
        lay.addWidget(dur)
        # §8.308：行尾列统一由 `_make_row_tail` 产出（定宽 64）—— 本地项是文件大小、
        # 在线项是下载按钮，两种行的时长列右边缘才对得齐
        lay.addWidget(self._make_row_tail(item, song))
        item.setSizeHint(QSize(0, _ROW_H))
        self.clist_list.setItemWidget(item, row)
        if kind != "本地":
            self._sync_row_btns(item)

    def _on_clist_play(self, item):
        role = (item.data(Qt.UserRole) if item is not None else None) or {}
        if role.get("__local__"):
            path = str(role.get("__local__") or "")
            if not path or not os.path.isfile(path):
                self.lbl_status.setText("本地文件不存在（可能已被移动或删除）")
                return
            # 2026-11-18（用户）：主壳底部「收藏 / 下载」要知道当前放的是本地歌
            self._current_local = dict(role)
            # AUD-111：本地起播必须**同时清掉上一首在线歌的身份**。引擎的
            # `play_url(allow_local=True)` 仍会置 `_online_playing=True`，而
            # `current_song()` / `current_cover_context()` 以 `_current_song` 为主 →
            # 不清就会继续返回上一首在线歌（收藏/下载按钮与封面错位）。
            self._current_song = {}
            # 2026-11-10（用户）：用户点播本地条目 = 只把这一首加入当前列表最后
            # （已在里面就复用），并从它开始播；自动续播仍按当前列表原样走。
            if not getattr(self, "_fav_auto", False):
                idx = self.upsert_current_queue_entry(self._entry_of_queue_item(role))
                if idx >= 0 and self.play_current_queue_index(idx):
                    return
            # 2.0 M3：本地条目同样进"会话"，曲终按主窗口循环模式续播
            self._begin_session_for(item)
            try:
                zone = self._active_zone()
                player = self.mw.players.get(zone.zone_id)
                player.play_audio_url(path, title=str(role.get("name") or ""),
                                      allow_local=True)
                self.lbl_status.setText(f"本地播放：{role.get('name')}")
                # 2026-11-17（用户）：本地播放也计入收听时长 —— 听够 30 秒才写历史
                self._listen_begin(role, "local", player)
            except Exception as e:  # noqa: BLE001
                self.lbl_status.setText(f"本地播放失败：{str(e)[:40]}")
            return
        self._on_play(item)          # 在线条目：复用既有取址 / 换源链

    def _begin_session_for(self, item):
        """把自定义列表设成"播放会话"：曲终按主窗口循环模式续播（与收藏/歌单一致）。"""
        src, row = self._session_of_item(item)
        if row < 0:
            return
        self._fav_session = True
        self._sess_source = src
        self._fav_index = row
        self._fav_skip_left = max(1, len(self._sess_items()))
        self._sess_keys = [self._sess_key(x) for x in self._sess_items()]
        self._fav_auto_cur = False

    def _on_clist_rows_dropped(self, rows, dst):
        """自定义列表内拖拽排序（落点约定与本地列表/收藏一致）。"""
        lid = self._clist_key
        if not lid:
            return
        # 正在按这个列表续播时：先记下当前这首的键，重排后按它重新定位，
        # 否则「下一首」会从错位继续（与收藏页拖拽同一条判据）。
        cur_key = ""
        if self._fav_session and self._sess_source == "clist":
            cur = self.clist_list.currentItem()
            cur_key = self._sess_key((cur.data(Qt.UserRole) if cur else None) or {})
        if not _clist.move_items(lid, rows, dst):
            return
        self._load_clist(lid)
        if cur_key:
            self._sess_keys = [self._sess_key(x) for x in self._sess_items()]
            self._fav_index = next(
                (i for i, it in enumerate(self._sess_items())
                 if self._sess_key(it) == cur_key), -1)
            if 0 <= self._fav_index < self.clist_list.count():
                self.clist_list.setCurrentRow(self._fav_index)
        self.lbl_status.setText("自定义列表顺序已更新")

    def _clist_item_menu(self, pos):
        item = self.clist_list.itemAt(pos)
        if item is None:
            return
        m = QMenu(self)
        act = m.addAction("从本列表删除")
        if m.exec(self.clist_list.mapToGlobal(pos)) is act:
            if _clist.remove_at(self._clist_key, self.clist_list.row(item)) > 0:
                self._refresh_mylist_nav()
                self._load_clist(self._clist_key)

    def _mylist_new_custom(self):
        try:
            name = FramelessInputBox.get_text(self, "新建列表", "列表名称：")
        except Exception:  # noqa: BLE001
            name = None
        if not name:
            self._refresh_mylist_nav()
            return
        lid = _clist.create(str(name).strip())
        if not lid:
            self.lbl_status.setText("新建失败：名字为空或已存在")
            self._refresh_mylist_nav()
            return
        self._clist_key = lid
        self._mylist_kind = "cl"
        self._refresh_mylist_nav()
        self._mylist_show_current("cl")

    def _clist_ids(self):
        return [x["id"] for x in _clist.list_meta()]

    def _add_to_custom_list(self, item, lid):
        """把一行歌曲加入自定义列表；`lid == "__new__"` 时先问名字再建。"""
        song = item.data(Qt.UserRole) or {}
        self.add_song_to_custom_list(song, lid)

    def _clist_rename(self, lid):
        d = _clist.get(lid) or {}
        try:
            name = FramelessInputBox.get_text(self, "重命名列表", "列表名称：",
                                              str(d.get("name") or ""))
        except Exception:  # noqa: BLE001
            return
        if not name:
            return
        if not _clist.rename(lid, str(name).strip()):
            self.lbl_status.setText("重命名失败：名字为空或已存在")
            return
        self._refresh_mylist_nav()
        if self._clist_key == lid:
            self._load_clist(lid)

    def _clist_delete(self, lid):
        d = _clist.get(lid) or {}
        try:
            if not FramelessMessageBox.yes_no(
                    self, "删除列表",
                    f"确定删除《{d.get('name') or '这个列表'}》吗？"):
                return
        except Exception:  # noqa: BLE001
            # AUD-097：确认框不可用时按"否"处理，绝不跳过确认直接删用户数据
            return
        _clist.delete(lid)
        if self._clist_key == lid:
            self._clist_key = ""
            self._mylist_kind = "fav"
        self._refresh_mylist_nav()
        self._mylist_show_current(self._mylist_kind)

    def _clist_move(self, lid, delta):
        ids = self._clist_ids()
        if lid not in ids:
            return
        i = ids.index(lid)
        j = i + int(delta)
        if not (0 <= j < len(ids)):
            return
        _clist.move_list(i, j)
        self._refresh_mylist_nav()

    def _on_mylist_nav_menu(self, pos):
        """右键：播放此列表；歌单收藏 → 移除；自定义列表 → 重命名/删除/上移/下移。"""
        item = self.mylist_nav.itemAt(pos)
        if item is None:
            return
        kind, key = item.data(Qt.UserRole) or ("", "")
        if not kind or kind == "new":
            return
        m = QMenu(self)
        a_play = m.addAction("播放此列表")
        a_ren = a_del = a_up = a_dn = a_rm = None
        if kind == "cl":
            m.addSeparator()
            a_ren = m.addAction("重命名")
            a_del = m.addAction("删除这个列表")
            m.addSeparator()
            a_up = m.addAction("上移")
            a_dn = m.addAction("下移")
        elif kind == "pl":
            m.addSeparator()
            a_rm = m.addAction("移除这个列表")
        act = m.exec(self.mylist_nav.mapToGlobal(pos))
        if act is None:
            return
        if act is a_play:
            self.mylist_nav.setCurrentItem(item)
            self._on_mylist_nav_clicked(item)
            self._on_mylist_play_all()
        elif act is a_ren:
            self._clist_rename(key)
        elif act is a_del:
            self._clist_delete(key)
        elif act is a_up:
            self._clist_move(key, -1)
        elif act is a_dn:
            self._clist_move(key, +1)
        elif act is a_rm:
            self._plsave_remove(key)

    def _load_plsave(self, key):
        d = _plsave.get(key)
        songs = d.get("songs") or []
        self._plsave_songs = songs
        name = str(d.get("name") or "未命名歌单")
        self.lbl_plsave_title.setText(
            f"《{name}》  ·  {len(songs)} 首"
            + (f"  ·  作者：{d['author']}" if d.get("author") else ""))
        self.plsave_list.clear()
        if songs:
            self._populate_song_list(self.plsave_list, songs, show_plat=True)
        self.lbl_status.setText(
            f"歌单收藏《{name}》共 {len(songs)} 首，双击播放（按主窗口循环模式续播）")

    def _on_plsave_remove_btn(self, *_a):
        if not self._plsave_key:
            return
        self._plsave_remove(self._plsave_key)

    def _plsave_remove(self, key):
        d = _plsave.get(key)
        name = str(d.get("name") or "这个列表")
        try:
            if not FramelessMessageBox.yes_no(
                    self, "移除歌单收藏", f"确定把《{name}》从「我的列表」移除吗？"):
                return
        except Exception:  # noqa: BLE001
            # AUD-097：确认框不可用时按"否"处理，不跳过确认直接删
            return
        # AUD-098 复核：必须同时停在「歌单」子页才算当前项；
        # 切到收藏/历史/自定义列表后 `_plsave_key` 仍会残留旧歌单。
        was_current = (getattr(self, "_mylist_kind", "") == "pl"
                       and key == getattr(self, "_plsave_key", ""))
        _plsave.remove(key)
        if was_current:
            # AUD-098：只有移除当前正在看的那一项才把右栏切回「我的收藏」；
            # 移除别的歌单时保持当前视图（只刷新左栏）。
            self._plsave_key = ""
            self._mylist_kind = "fav"
            self._refresh_mylist_nav()
            self._mylist_stack.setCurrentIndex(0)
            self._refresh_fav_list()
        else:
            self._refresh_mylist_nav()
        self.lbl_status.setText(f"已移除《{name}》")

    # ------------------------------------------- §2026-09-23 第 4 轮 进程内小缓存
    #
    # 用户："榜单列表应能缓存，加快下次打开速度（洛雪应该是有缓存，软件关闭清空）。"
    # 所以是**进程内**的（`self._mem_cache`）—— 不写配置、不落盘，退出即没。
    # 缓存的是"已经取回来的结果"（榜单的歌 / 歌单分类 / 歌单列表页 / 歌单的歌 / 歌单搜索页），
    # 命中就不发请求，直接喂给同一个 `_on_*_done` 处理器 —— 界面路径与联网路径完全一致，
    # 不会出现"缓存命中的那一次长得跟联网那次不一样"。

    def _mem_get(self, key):
        return self._mem_cache.get(key)

    def _mem_put(self, key, val):
        if val is None:
            return
        if len(self._mem_cache) >= _MEM_CACHE_MAX:
            # 简单的 FIFO 淘汰（dict 保插入序）；够用，也省得引第三方 LRU
            try:
                self._mem_cache.pop(next(iter(self._mem_cache)))
            except (StopIteration, KeyError):
                pass
        self._mem_cache[key] = val

    # ------------------------------------------- §8.197 搜索历史 / 关联联想（用户第 4 条）
    #     §8.200（用户）："点击“在线音乐”选项卡时，焦点在搜索栏，但是下拉历史框不弹出；
    #       此时应可直接输入关键词，输入文本时关联下拉框弹出，或者不输入、鼠标点击
    #       搜索栏时才弹出下拉框。" —— 弹的时机只留两个：**输入文本** 与 **鼠标点击**。

    def _hide_kw_popup(self):
        """把搜索历史 / 联想下拉收起来（还没建好或已经收起时静默跳过）。"""
        comp = getattr(self, "_kw_completer", None)
        if comp is None:
            return
        try:
            comp.popup().hide()
        except Exception:  # noqa: BLE001
            pass

    def _on_kw_text_edited(self, _text):
        """用户在搜索框**敲了字** → 刷新联想下拉并弹出（§8.200 / §2026-11-09）。

        下拉只跟输入走：有字 → 去平台**联网取联想词**（洛雪式"边打边出词"）；
        没字 → 把下拉收起来（历史搜索已按用户要求删除，点击也不再弹层）。
        推迟一轮是因为 `textEdited` 是在按键处理**途中**发的，当场读前缀会读到处理前那串。
        """
        QTimer.singleShot(0, self._after_kw_typed)

    def _after_kw_typed(self):
        ed = getattr(self, "edit_kw", None)
        text = (ed.text() or "").strip() if ed is not None else ""
        if not text:
            self._kw_tip_token += 1          # 让在途的联想结果作废
            self._hide_kw_popup()
            return
        self._schedule_kw_tip()

    def _kw_tip_platform(self) -> str:
        """联想词用哪个平台：跟随当前搜索平台；"聚合"时退到上一个真实平台。"""
        for p in (getattr(self, "_search_source", ""),
                  getattr(self, "_last_platform", "")):
            if p in ("kg", "kw", "tx", "wy"):
                return str(p)
        return "kg"

    def _schedule_kw_tip(self):
        """防抖 90ms：连打时只发最后一次（洛雪原生是 50ms debounce）。"""
        self._kw_tip_token += 1
        try:
            self._kw_tip_timer.start()
        except Exception:  # noqa: BLE001
            self._fetch_kw_tip()

    def _fetch_kw_tip(self):
        """取联想词：先查进程内缓存；没有就让后台线程去问平台。"""
        ed = getattr(self, "edit_kw", None)
        text = (ed.text() or "").strip() if ed is not None else ""
        if not text:
            return
        plat = self._kw_tip_platform()
        self._kw_tip_query = (plat, text)
        cached = self._mem_get(("tip", plat, text))
        if cached is not None:
            self._apply_kw_tips(cached)
            return
        token = self._kw_tip_token
        try:
            _SimpleWorker(token, "tip", platform=plat, keyword=text, limit=8).start()
        except Exception:  # noqa: BLE001
            pass

    def _on_kw_tip_done(self, token, result):
        """后台联想词回来了：过期 token / 关键词已经变了 → 直接丢弃。"""
        if token != self._kw_tip_token:
            return
        plat, text = getattr(self, "_kw_tip_query", ("", ""))
        ed = getattr(self, "edit_kw", None)
        if ed is None or (ed.text() or "").strip() != text:
            return
        if result is None or isinstance(result, Exception):
            return
        try:
            items = [str(x).strip() for x in result if str(x).strip()]
        except Exception:  # noqa: BLE001
            return
        self._mem_put(("tip", plat, text), items)
        self._apply_kw_tips(items)

    def _apply_kw_tips(self, items):
        """把联想词灌进 `QCompleter` 并弹出。

        ⚠ 必须把 completionPrefix 设成**空**：这些词是平台给的**整句建议**
        （比如输入"爱情"返回"爱情太美又太伤"），并不是都以输入开头；留着前缀会被
        `MatchStartsWith` 二次筛掉，看起来就像"没联想"。空前缀 = 全部原样显示。
        """
        comp = getattr(self, "_kw_completer", None)
        model = getattr(self, "_kw_model", None)
        if comp is None or model is None:
            return
        items = list(items or [])
        if not items:
            self._hide_kw_popup()
            return
        model.setStringList(items)
        try:
            comp.setCompletionPrefix("")
            comp.complete()
        except Exception:  # noqa: BLE001
            pass

    def _restore_search_kw(self, kw):
        """把搜索框里的词**还原**成给定关键词（与当前相同就不动，免得扰动光标）。

        §8.197（用户第 1 条）："返回"时光把列表翻回去、搜索框却还留着刚敲的新词，
        屏幕上就是"框里写着 A、列表却是 B"的错位感。这条把框里的词也一并翻回去。
        """
        ed = getattr(self, "edit_kw", None)
        if ed is None:
            return
        text = str(kw or "").strip()
        if (ed.text() or "").strip() != text:
            ed.setText(text)

    def _on_kw_suggestion_picked(self, text):
        """从联想下拉里**点**了一条：回填搜索框并直接搜（与"在在线音乐中搜索"的交互一致）。

        ⚠ 只有"鼠标点选"会走到这里：回车已在 `eventFilter` 里被拦下（见那里的说明），
        所以"回车 = 搜我输入的词"这条既有习惯不受下拉影响。
        """
        kw = str(text or "").strip()
        if not kw:
            return
        self.edit_kw.setText(kw)
        self._hide_kw_popup()       # §8.200：选完就收，别挂在结果列表上面
        self.edit_kw.setFocus()
        self._on_search()

    # ------------------------------------------- §2026-09-23 第 4 轮 在线音乐·歌单搜索

    def _sync_search_extra_ui(self):
        """搜索栏右侧那一格 + 「返回」的可用性。

        §2026-11-09（用户）：搜索按钮浮进搜索框内部右端（「伴奏」已删除）；
        翻页行常显；「返回」仍只在"没得回"时变灰禁用（`_sync_back_btn`）。
        """
        self._layout_search_btn()
        self._sync_back_btn()
        row = getattr(self, "pager_row", None)
        if row is not None:
            row.setVisible(True)

    # ------------------------------------------- §2026-09-23 第 6 轮 「返回」+ 搜索按钮浮层

    def _layout_search_btn(self):
        """把搜索按钮摆到**输入框内部右端**，并给输入框留出右边的文字内边距。

        用 `setTextMargins` 而不是 QSS 的 `padding-right`：它是**运行时**接口，
        能按按钮的真实宽度算，换字体不会又压住文字（§8.124 的教训：写死像素迟早走形）。
        """
        btn = getattr(self, "btn_search", None)
        ed = getattr(self, "edit_kw", None)
        if btn is None or ed is None:
            return
        w, h = btn.width(), btn.height()
        y = max(0, (ed.height() - h) // 2)
        # 右边留 4px 呼吸位（输入框自己有 1px 边框）
        btn.move(max(0, ed.width() - w - 4), y)
        pad = max(_SEARCH_BTN_MIN_PAD, w + 10)
        m = ed.textMargins()           # 注意：`textMargins()` 返回 `QMargins`，不是元组
        if m.right() != pad:
            ed.setTextMargins(m.left(), m.top(), pad, m.bottom())
        btn.raise_()                   # 必须压在输入框内容之上

    def _grayed_icon(self, icon):
        """禁用态图标：把原图按 35% 不透明度重画一遍（QSS 改不动 PNG 图标的颜色）。

        §8.198（用户报"返回按钮灰色时图标跑到了左上角"）：**必须把原图的 DPR 也搬过来**。
        `QPixmap(pm.size())` 造出来的新画布是 **DPR=1** 的，而高 DPI 屏上
        `icon.pixmap(QSize(16,16))` 拿到的是「逻辑 16×16 / 物理 32×32、DPR=2」这种形态：
        DPR 不一致时 `drawPixmap(0,0,pm)` 只按**逻辑 16×16** 落笔，画布剩下的物理像素全透明，
        再被 `QIcon` 当成一张「32×32 的大图」缩到 16×16 —— 图标就缩进左上角那一小块了。
        铁证（`QT_SCALE_FACTOR=2` 下量墨迹包围盒）：
          原图 `(2,3)-(29,28)`，灰图 `(1,2)-(14,14)`（只占整张 32×32 的左上四分之一）。
        1 倍率屏上看不出来（两者都是 `(1,1)-(14,14)`），所以这个 bug 一直是"只有放大屏才现形"。
        """
        pm = icon.pixmap(QSize(16, 16))
        if pm.isNull():
            return icon
        out = QPixmap(pm.size())
        out.setDevicePixelRatio(pm.devicePixelRatio())   # ← §8.198 关键一行
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setOpacity(0.35)
        p.drawPixmap(0, 0, pm)
        p.end()
        return QIcon(out)

    def _style_kw_popup(self):
        """给搜索历史/联想下拉**单独**刷一层 QSS（它不吃本窗的窗口样式表）。

        §8.198（用户报"下拉还是白底黑字，不跟主题"）：`QCompleter` 的 popup 是个
        `Qt::Popup` 顶级控件，实测 `popup.parentWidget()` 是 **None** —— 它压根不在本窗的
        控件树里，所以 `self.setStyleSheet(...)` 里那条 `QListView#kwPopup` **永远匹配不上**
        （写了等于没写）。唯一可靠的办法就是对 popup 实例自己 `setStyleSheet`。
        色值口径与平台下拉（`QComboBox QAbstractItemView`）逐条对齐。
        """
        comp = getattr(self, "_kw_completer", None)
        if comp is None:
            return
        try:
            pop = comp.popup()
        except Exception:  # noqa: BLE001
            return
        if pop is None:
            return
        c = self._theme_colors()
        pop.setStyleSheet(
            f"QListView {{ background:{c['panel'].name()}; color:{c['fg'].name()};"
            f" border:1px solid {c['tab_border']}; outline:none; font-size:12px; }}"
            f"QListView::item {{ padding:3px 8px; color:{c['fg'].name()}; }}"
            f"QListView::item:selected {{ background:{c['row_sel'].name()};"
            f" color:{c['fg'].name()}; }}"
            f"QListView::item:hover {{ background:rgba(128,128,128,0.18); }}")

    def _sync_back_btn(self):
        """「返回」的可用性 + 观感：**永不隐藏**，没得回时变灰禁用（用户第 1 条）。

        §2026-11-07 第四轮：本页只搜歌曲（歌单已解耦到「歌单」页自己的返回按钮），
        所以"有得回"= 历史栈里还有记录。
        """
        btn = getattr(self, "btn_back", None)
        if btn is None:
            return
        can = bool(self._nav_stack)
        btn.setVisible(True)
        btn.setEnabled(can)
        btn.setIcon(self._icon("arrow_back_up", main=True) if can
                    else self._grayed_icon(self._icon("arrow_back_up", main=True)))
        btn.setToolTip("返回上一次搜索结果" if can else "还没有可返回的记录")

    def _nav_snapshot(self):
        """把**当前搜索页显示的内容**打包成一个可还原的快照；没东西可存返回 None。

        §2026-09-23（第 6 轮，用户第 1 条）：返回按钮要能"回到上一次搜索结果"。
        快照**只存引用**：`songs` 里那些字典本来就是 `_mem_cache` / 列表行里同一批对象，
        所以一层只多一个 list 外壳 + 几个字段，**几乎不占内存**。
        """
        if not self._last_keyword:
            return None
        snap = {"kw": self._last_keyword, "platform": self._search_source,
                "page": int(self._page or 1), "songs": list(self._search_songs)}
        snap["_key"] = (snap["kw"], snap["platform"], snap["page"])
        return snap

    def _nav_push(self):
        """进新搜索 / 翻页 / 换模式**之前**，把当前这一屏压进历史栈。"""
        snap = self._nav_snapshot()
        if snap is None:
            return
        # 同一次搜索的同一页不重复压栈（只比 `_key`，不深比歌曲列表 —— 那可能上千首）
        if self._nav_stack and self._nav_stack[-1].get("_key") == snap["_key"]:
            return
        self._nav_stack.append(snap)
        if len(self._nav_stack) > _NAV_STACK_MAX:
            del self._nav_stack[0]
        self._sync_back_btn()

    def _nav_apply(self, snap):
        """按快照**直接重渲染**搜索页（结果就在快照里，不联网、也不查缓存）。"""
        if not snap:
            return
        # AUD-093：返回时作废所有在途搜索 —— 否则旧请求回来后 token 相等，
        # 会按已被快照改写的 `_page/_search_source` 覆盖刚返回的画面。
        self._search_token += 1
        self._search_source = snap.get("platform") or self._last_platform
        # AUD-094：平台下拉也要跟着快照恢复 —— 否则结果来自 A、下拉却还显示 B。
        try:
            _idx = self.combo_platform.findData(self._search_source)
            if _idx >= 0:
                self.combo_platform.blockSignals(True)
                self.combo_platform.setCurrentIndex(_idx)
                self.combo_platform.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass
        self._last_keyword = snap.get("kw") or ""
        self._page = int(snap.get("page") or 1)
        songs = list(snap.get("songs") or [])
        self._search_songs = songs
        # 搜索框里的词也跟着回到那一次（否则"框里是 B、列表是 A"会让人摸不着头脑）
        self._restore_search_kw(self._last_keyword)
        self.list.clear()
        self._populate_song_list(self.list, songs,
                                 show_plat=(self._search_source == _AGG_KEY))
        self._sync_search_extra_ui()
        self._update_pager()
        self.lbl_status.setText(
            f"已返回上一次搜索：{self._last_keyword}（第 {self._page} 页，"
            f"共 {len(songs)} 首，来自内存缓存）" if songs
            else f"已返回上一次搜索：{self._last_keyword}（该页没有结果）")

    def _on_search_back(self):
        """「返回」：历史栈里退一步（结果在栈里，不联网）。"""
        if not self._nav_stack:
            return
        self._nav_apply(self._nav_stack.pop())
        self._sync_back_btn()

    def _build_ui(self):
        # 外壳：10px 阴影留白 + 圆角容器（与主播放器/列表窗口一致 —— 三窗口无缝拼接要靠它）。
        # 本项目里它是"右侧那一栏"的常驻窗口，不再是一个飘在屏幕上的对话框。
        # 面板模式下改成 0 留白、无圆角、无透明底：它是宿主里的子面板，
        # 留白/圆角/透明都会在拼缝处露馅（见 `TiledWindow` 的 `as_panel` 说明）。
        _m = 0 if self.as_panel else _TILE_MARGIN
        self._shadow_margin = _m      # 面板模式下为 0：留白就是拼缝（与另两块面板一致）
        _outer = QVBoxLayout(self)
        _outer.setContentsMargins(_m, _m, _m, _m)
        _outer.setSpacing(0)
        _container = QFrame()
        _container.setObjectName("tileContainer")
        self._shell_container = _container
        root = QVBoxLayout(_container)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.title_bar = self._build_title_bar()
        root.addWidget(self.title_bar)

        content = QVBoxLayout()
        content.setContentsMargins(12, 8, 12, 12)
        content.setSpacing(8)

        # 外部音源状态：**不再占界面位置**（用户 §2026-09-20：删掉"刷新音源"那一行）。
        # 状态文本仍然留得住 —— 见 `_SrcStatusLabel`：不显示、不占位，文本镜像到平台下拉
        # 的 tooltip 上。原来这一行是"状态文字 + 刷新音源按钮"，按钮已搬去
        # 设置 → 音源管理（`SettingsDialog._src_on_reload`）。
        # 注意它**不进任何布局**（隐藏且不占位），且必须在搜索页建好之后创建 ——
        # 它构造时会往 `combo_platform` 的 tooltip 写初始文案。
        self._search_page = self._build_search_page()
        self.lbl_src = _SrcStatusLabel(self, "外部音源：正在检测...")

        # §2026-09-23（用户第 4 条）：内容区改成两页 —— 0=搜索，1=收藏，
        # 由标题栏那个选项卡条（`self.tab_bar`）切换。两页**共用底部状态行**
        # （收藏列表续播的提示也走 `lbl_status`，用户在两页都能看到）。
        # §2026-09-23（用户第 1 条）：再加一页榜单。§2026-09-23（用户第 3 条）：
        # 页序改为 在线音乐 → 歌单 → 排行榜 → 收藏（歌单待做），见 `_PAGES`。
        # 三页同样共用底部状态行。
        self.stack = QStackedWidget()
        # §2026-11-07 第五轮：收藏与历史合并为「我的列表」一页（左栏选列表 + 右栏看歌），
        # 两个旧页面由 `_build_mylist_page()` 内部原样创建（见那里的说明）。
        self._mylist_page = self._build_mylist_page()
        self._chart_page = self._build_chart_page()
        self._pl_page = self._build_playlist_page()
        self._artist_page = self._build_artist_page()            # §8.250 歌手
        self._pages = {"search": self._search_page, "playlist": self._pl_page,
                       "chart": self._chart_page, "mylist": self._mylist_page,
                       "artist": self._artist_page}
        for _key, _label in _PAGES:
            self.stack.addWidget(self._pages[_key])
        content.addWidget(self.stack, 1)

        # ---- 播放控件行 / 进度条行：**已整体删除** ----
        # 用户 §2026-09-20："去除在线音乐窗口的播放控件、进度条、音量滑块等（与主窗口重复）"。
        # 在线流本身就是交给同一个音频引擎播的（`mw.players[zone]`），主窗口那一条
        # 播放/进度/音量控件管的正是它 —— 这里再来一套纯属重复。
        # 因此不再创建 `btn_prev/btn_play/btn_stop2/btn_next/btn_loop/btn_mute/
        # slider_volume/lbl_volume/slider/lbl_time`；AUD-119 已把只服务这些控件的
        # 循环/音量交互方法整组删除，`_refresh_playback` 只保留分区按钮与目标提示。

        # 底部：播放目标 + 状态
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.lbl_target = QLabel()
        self.lbl_target.setStyleSheet(f"color:{self._theme_colors()['sub'].name()}; font-size:12px;")
        self.lbl_status = QLabel("双击歌曲播放")
        self.lbl_status.setStyleSheet(f"color:{self._theme_colors()['sub'].name()}; font-size:12px;")
        # §8.225（用户 2026-11-02）：状态栏不再显示「播放到：X｜Y」。
        # 对象保留（分区切换逻辑与老探针还在用 `lbl_target`），但**隐藏且不进布局**。
        self.lbl_target.hide()
        bottom.addWidget(self.lbl_status, 1)
        content.addLayout(bottom)

        root.addLayout(content, 1)
        _outer.addWidget(_container)
        if not self.as_panel:
            _eff = QGraphicsDropShadowEffect(_container)
            _eff.setBlurRadius(22)
            _eff.setOffset(0, 2)
            _eff.setColor(QColor(0, 0, 0, 140))
            _container.setGraphicsEffect(_eff)
            self._shadow_effect = _eff      # 供 FramelessMixin.set_drag_light 在拖动期停用
            self.setAttribute(Qt.WA_TranslucentBackground, True)

        self._update_target()
        self._update_pager()
        self._refresh_fav_list()       # §2026-09-23：收藏页初始内容（顺序=收藏先后）
        self._refresh_history_list()   # §8.189：历史页初始内容（顺序=最新在前）
        # §2026-11-09（用户）：搜索按钮摆进搜索框右端、并让「返回」以**灰态**起步
        # （此刻还没有任何历史，用户第 1 条要的就是"没记录就变灰不可选"）。
        self._sync_search_extra_ui()
        self.edit_kw.setFocus()

    # ------------------------------------------------------------- 通用小控件

    def _make_page_btn(self, text, slot):
        b = QPushButton(text)
        b.setObjectName("pageBtn")
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedHeight(26)
        b.clicked.connect(slot)
        return b

    def _icon(self, icon_name, main=False):
        """取图标（随主题黑白变体）：main=True 用 assets/Icons/，否则用其 music_icon 子目录

        §2026-11-12：路径统一走 `config.icon_path()`（打包版为 icons.rcc 单文件资源）。
        """
        variant = "white" if bool(getattr(self, "dark", True)) else "black"
        sub = "" if main else "music_icon"
        return QIcon(config.icon_path(f"{icon_name}_{variant}.png", sub))

    # §2026-09-23（第 6 轮）：原先这里有个 `_make_icon_btn`（32×32 透明底图标按钮），
    # 唯一的使用者是右下角那个「下载」按钮 —— 按钮已按用户第 3 条删掉，工厂函数也一并去掉
    # （免得留下再没人调的死代码）。现在的图标按钮直接在搜索栏那里就地建（26×26）。

    # ------------------------------------------------------------- 无边框事件

    def eventFilter(self, obj, event):
        etype = event.type()
        # §8.293（用户）：下拉弹出时箭头朝上。QComboBox 由 QSS 的
        # `::down-arrow:on` 自动换图；歌单页的分类抽屉是自绘 `Qt.Popup`，
        # 这里按它的 Show/Hide 手动换（点外面收起也会走到 Hide）。
        if obj is getattr(self, "_pl_cat_popup", None) \
                and etype in (QEvent.Show, QEvent.Hide):
            self._set_pl_cat_arrow(etype == QEvent.Show)
        # §2026-11-08：歌单网格**可视区域**变了（窗口缩放 / 页签切换）→ 防抖重算每页条数，
        # 让一页始终是"整行整列"（见 `_pl_page_size` / `_on_pl_grid_resized`）。
        if etype == QEvent.Resize and getattr(self, "pl_grid", None) is not None \
                and obj is self.pl_grid.viewport():
            timer = getattr(self, "_pl_resize_timer", None)
            if timer is not None:
                timer.start()
        # §2026-11-09（用户）：搜索按钮是**输入框的子控件**（浮在它右端），
        # 所以输入框一改尺寸就得重摆一次（抽屉宽度可拖，它每次都会变）。
        if etype == QEvent.Resize and obj is getattr(self, "edit_kw", None):
            self._layout_search_btn()
        # 2026-11-23（用户）：搜索框的**鼠标点击不再弹任何下拉**（原历史/联想下拉会
        # 抢走双击的第二下，选词/全选一闪就丢）。下拉现在只由"打字"触发（`textEdited`），
        # 点击完全交还给 QLineEdit 处理，双击选词/三击全选都是原生行为。
        # §8.197（用户第 4 条）：下拉弹出时的回车 → 收下拉 + 搜输入框里的词（不搜联想词）。
        if etype == QEvent.KeyPress:
            comp = getattr(self, "_kw_completer", None)
            try:
                popup = comp.popup() if comp is not None else None
            except Exception:  # noqa: BLE001
                popup = None
            if popup is not None and obj is popup and popup.isVisible() \
                    and event.key() in (Qt.Key_Return, Qt.Key_Enter):
                popup.hide()
                self._on_search()
                return True
        if etype in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                     QEvent.MouseButtonDblClick, QEvent.MouseMove):
            if self._handle_mouse(obj, event):
                return True
        return super().eventFilter(obj, event)

    def _update_max_icon(self):
        maximized = bool(self.windowState() & Qt.WindowMaximized)
        self.btn_max.setIcon(window_control_icon(
            "restore" if maximized else "maximize", bool(getattr(self, "dark", True))))

    def changeEvent(self, event):
        """主题切换刷新配色 / 最大化图标切换 / 被激活时通知三窗一起置顶。

        §2026-09-21 代码审查修复：本类里**曾经定义过两个 `changeEvent`**（本方法一份、
        文件末尾"关闭"段还有一份只处理"激活"的），后者把前者整个覆盖掉 ——
        症状是**切主题时本窗不刷新配色**（PaletteChange 分支丢失）、**最大化后按钮图标
        不换成"还原"**（WindowStateChange 分支丢失）。这里把三件事合到一处：
          · `PaletteChange` → 重刷配色（守卫防 `setStyleSheet` 递归，见下）；
          · `WindowStateChange` → 更新最大化/还原图标；
          · `ActivationChange` → 发 `activated`，让 WindowGroup 把三窗一起抬到前台
            （在线音乐窗是独立顶层窗口，只抬它自己的话另两个可能还压别的程序底下）。
        """
        t = event.type()
        if t == QEvent.Type.WindowStateChange:
            self._update_max_icon()
        elif t == QEvent.Type.ActivationChange and self.isActiveWindow():
            try:
                self.activated.emit(self)
            except Exception:  # noqa: BLE001
                pass
        super().changeEvent(event)

    # ------------------------------------------------------------- 目标分区（标题栏 A/B 切换）

    def _active_zone(self):
        """播放目标分区：标题栏显式选定优先，否则跟随主窗口当前激活分区"""
        if self._play_target is not None:
            return self._play_target
        mw = self.mw
        if mw is not None and getattr(mw, "active_zone", None) is not None:
            return mw.active_zone
        if mw is not None and hasattr(mw, "zone_a"):
            return mw.zone_a
        return None

    def _set_play_target(self, zone):
        """标题栏 A/B 按钮：切换"播放到"的分区；若有在线流在播放则立即转移到新分区"""
        if zone is None:
            return
        if zone is self._play_target:
            # 重复点击同一分区：只同步高亮与目标文本，不重启播放流
            self._sync_zone_btns()
            self._update_target()
            return
        old = self._play_zone
        self._play_target = zone
        self._sync_zone_btns()
        # 当前有在线流在旧分区播放 → 停旧播新，声音跟手切换
        if (old is not None and old is not zone and self.mw is not None
                and self._last_url and self._play_zone is not None):
            player = self.mw.players.get(old.zone_id)
            if player is not None:
                try:
                    player.audio_stop()
                except Exception:  # noqa: BLE001
                    pass
            nplayer = self.mw.players.get(zone.zone_id)
            if nplayer is not None:
                # §项 I：_last_url 可能已是本地缓存文件路径 → 允许本地源
                if self._play_on(nplayer, self._last_url, self._last_title, allow_local=True,
                                 artist=self._last_artist):
                    self._play_zone = zone
                    self._apply_loop_to_players()   # §项 M：换分区后循环状态跟着走
        self._update_target()

    def _sync_zone_btns(self):
        """A/B 按钮高亮跟随当前播放目标。

        本项目单分区：标题栏不再放 A/B 按钮，本方法退化成空操作（保留是为了不改动
        `_refresh_playback` / `_set_play_target` 的既有调用链）。"""
        if not hasattr(self, "btn_zone_a") or not hasattr(self, "btn_zone_b"):
            return
        cur = self._active_zone()
        za = getattr(self.mw, "zone_a", None)
        zb = getattr(self.mw, "zone_b", None)
        self._zone_btn_map[self.btn_zone_a] = za
        self._zone_btn_map[self.btn_zone_b] = zb
        self.btn_zone_a.setEnabled(za is not None)
        self.btn_zone_b.setEnabled(zb is not None)
        if za is not None:
            self.btn_zone_a.setChecked(cur is za)
        if zb is not None:
            self.btn_zone_b.setChecked(cur is zb)

    def _on_zone_btn_clicked(self):
        b = self.sender()
        if b is None:
            return
        zone = self._zone_btn_map.get(b)
        if zone is not None:
            self._set_play_target(zone)

    def _update_target(self):
        zone = self._active_zone()
        if zone is not None:
            self.lbl_target.setText(f"播放到：{zone.zone_id}｜{zone.display_name}")
        else:
            self.lbl_target.setText("播放到：当前激活分区")

    # ------------------------------------------------------------- 音源检测

    def _refresh_sources(self, initial=False):
        """音源状态查询。**整条链路都在 worker 线程里**（§2026-09-22）。

        为什么改（实测数据）：`lxbridge.ensure_server()` 冷启动要**拉起 node 子进程**
        —— 实测 **1.46 s**（`tests/_probe_audio_load.py` 同款计时）。它原来被**同步**
        调在 UI 线程上，而在线音乐面板现在是常驻抽屉、**启动时就构造** → 主窗必须干等
        node 起来才出现，白占 6 s 启动里的 **1.46 s**（约占 1/4）。

        现在 UI 线程只做两件事：置占位文案、起 worker。`ensure_server()` 与取数都交给
        worker —— worker 调的 `lxbridge.list_sources_full()` **内部自己会 ensure_server()**
        （见 `core/lx_bridge.py`），所以不必在 UI 线程预调一次。结果照旧经 `sources_done`
        回调（`_on_sources_done` 更新状态行 + 平台下拉），并保留周期轮询兜底
        （兜底同样走 worker，不再在 UI 线程同步取数）。

        §2026-09-19 那段"确定性"的初衷仍然成立，靠三条一起兜住：
          ① 信号连接在 `__init__` 就建好（不依赖"打开时才接"）；
          ② worker 的 `finally` **必发**结果（成功发结果、失败发异常对象）；
          ③ `_ensure_sources_poll()` 的轮询兜底。
        """
        self.lbl_src.setText("外部音源检测中..."
                             + ("（若未安装 Node 将自动失败）" if initial else ""))
        self._sources_pending = True
        self._sources_waited_ms = 0
        try:
            _SimpleWorker(0, "sources").start()
        except Exception as e:  # noqa: BLE001
            self._sources_pending = False
            self.lbl_src.setText(f"外部音源检测失败：{e}")
            return
        self._ensure_sources_poll()

    def refresh_sources(self):
        """外部（设置 → 音源管理）热重载了音源目录 → 重查一次状态与可用平台。

        为什么需要这个入口：本面板是**常驻**的（单窗口宿主里的一个抽屉，不再每次开关都
        重建），只在启动时查一次可用平台。设置里启用了新音源后不通知它，平台下拉就会一直
        停在旧的可选集，用户必须重启才看得到新平台。

        走**方法调用**而不是模块级全局信号（踩过的坑）：本项目里 UI 模块同时存在
        `ui_xxx` 与 `ui.ui_xxx` 两种导入路径，两边是**两个不同的模块对象**，
        全局信号会发到另一份上 —— 通知静默丢失（实测：设置里刷新后平台下拉毫无变化）。
        现在由组合根（`main.open_settings`）把这条通路接进来。
        """
        self._refresh_sources(initial=False)

    def _ensure_sources_poll(self):
        """周期轮询兜底（确定性）：每 400ms 检查音源状态查询是否仍未返回，未返回则主动
        同步取一次。避免依赖"单次跨线程 emit 必达"或"一次性定时器恰好触发"。"""
        t = getattr(self, "_sources_poll", None)
        if t is None:
            t = QTimer(self)
            t.setInterval(400)
            t.timeout.connect(self._sources_fallback)
            self._sources_poll = t
        t.start()

    def _sources_fallback(self):
        """轮询：若仍等待结果，再起一个 worker 补取一次。

        §2026-09-22：兜底**也走 worker**。原来这里在 UI 线程同步调
        `lxbridge.list_sources_full()`（其内部 `ensure_server()` 冷启动 1.46s）——
        那正是要修的那个卡顿，搬掉一半没用。现在 UI 线程只负责起线程，结果照旧经
        `sources_done` 回来（`_on_sources_done` 会把 `_sources_pending` 清掉并停表）。
        """
        t = getattr(self, "_sources_poll", None)
        if not getattr(self, "_sources_pending", False):
            if t is not None:
                t.stop()
            return
        self._sources_waited_ms += 400
        if self._sources_waited_ms < 1200:   # 给异步路径 1.2s 机会，避免无谓重复请求
            return
        if t is not None:
            t.stop()
        try:
            _SimpleWorker(0, "sources").start()
        except Exception:  # noqa: BLE001
            pass

    def _on_sources_done(self, result):
        """音源列表/热重载结果 → 状态行。

        §2026-09-19（项 E）状态可见：显示 可用/失败/加载中 数量，并提示仍在冷却的源
        （冷却=近期解析失败，会被排到队尾）。兼容两种载荷：{sources:[...],loading,cooldown}
        与 /reload 返回的 {sources:[名字字符串]}（原实现直接 s.get() 会在字符串上抛异常 →
        刷新后状态行永远停在"热重载中..."）。

        §2026-09-23：服务端 `cooldown` 改为按 (平台×音源) 记账，键是可读的 `平台·音源`
        （如 `kw·monster`）、值仍是剩余 ms —— 所以下面"取键 + 判正值"的写法不用改，
        只是提示里会带上平台（因为失败本就是分平台的，同一源在别的平台可能还好）。"""
        self._sources_pending = False     # 已收到结果 → 撤销兜底
        if isinstance(result, Exception):
            self.lbl_src.setText(f"外部音源检测失败：{result}")
            return
        payload = result if isinstance(result, dict) else {}
        raw = payload.get("sources") if payload else (result if isinstance(result, list) else [])
        items = []
        for s in (raw or []):
            if isinstance(s, dict):
                items.append(s)
            elif isinstance(s, str):
                items.append({"name": s, "ok": True, "platforms": None})
        if not items:
            self.lbl_src.setText("外部音源：已启动但无可用音源（见实测报告）")
            return
        ok_items = [s for s in items if s.get("ok")]
        fail_items = [s for s in items if not s.get("ok")]
        avail = set()
        for s in ok_items:
            avail.update(s.get("platforms") or [])
        parts = [(f"{s.get('name')}({','.join(s.get('platforms') or [])})"
                  if s.get("platforms") else str(s.get("name")))
                 for s in ok_items]
        head = f"外部音源：{len(ok_items)} 可用"
        if fail_items:
            head += f" / {len(fail_items)} 失败"
        if payload.get("loading"):
            head += " / 加载中…"
        cd = payload.get("cooldown") or {}
        cd_names = [k for k, v in cd.items() if isinstance(v, (int, float)) and v > 0]
        if cd_names:
            head += f"（冷却中：{'、'.join(cd_names[:3])}{'…' if len(cd_names) > 3 else ''}）"
        # §2026-09-23：初次进入的"音源初评"状态 —— 这里就是**主线程本来就在跑的那条轮询**，
        # 所以从它取结果、写 tooltip 是安全的（工作线程碰控件在打包版上会把进程带走，
        # 见 `main.py::_warmup_sources_soon` 的说明）。
        rank = payload.get("rank") or {}
        if rank.get("combos"):
            head += (f"（初步排序已就绪：{rank.get('ok')}/{rank.get('combos')}"
                     " 个组合有实测耗时）")
        elif payload.get("warmupRunning"):
            head += "（正在后台评测各源速度…）"
        self.lbl_src.setText(head + "：" + " / ".join(parts) if parts else head)
        # 需求3：平台下拉 = 音源支持的 ∩ 有搜索器的平台（保留当前选择，无效则切第一个）
        if avail:
            self._update_platform_combo(avail)

    def _update_platform_combo(self, avail_platforms):
        """按可用平台重填下拉；无信号冲突地保留当前选择"""
        cur = self.combo_platform.currentData()
        keys = [k for k in _PLATFORM_NAMES if k in avail_platforms]
        if not keys:
            # AUD-104：音源上报的平台与已知平台无交集时，不能回落成"四个平台全可用"
            # 的假象；保留当前下拉并提示，等下一次音源上报再恢复。
            lbl = getattr(self, "lbl_status", None)
            if lbl is not None:
                try:
                    lbl.setText("当前音源没有可搜索的平台，请检查音源配置")
                except Exception:  # noqa: BLE001
                    pass
            return
        # §2026-09-23（用户）：聚合搜索固定排在**最后**（与洛雪 `sources.push('all')` 一致）。
        # 它不是平台、不受"音源是否支持"影响 —— 能进到这个函数说明至少有一个平台可用。
        if _AGG_KEY not in keys:
            keys.append(_AGG_KEY)
        # 阻断自动搜索，避免重填下拉时误触发（手动切换由 _on_platform_changed 处理）
        self.combo_platform.blockSignals(True)
        self.combo_platform.clear()
        for k in keys:
            self.combo_platform.addItem(_AGG_LABEL if k == _AGG_KEY else _PLATFORM_NAMES[k], k)
        if cur in keys:
            idx = keys.index(cur)
        else:
            idx = 0
            self._last_platform = keys[0]
        self.combo_platform.setCurrentIndex(idx)
        # 下拉的选择就是"当前平台"的来源 —— `setCurrentIndex` 被 blockSignals 挡着，
        # 走不到 `_on_platform_changed`，所以这里补一句，保证 `_last_platform` 与**界面上
        # 显示的那个平台**一致（顺序改过之后，"第一项是谁"不再固定，写死初值会错位）。
        chosen = self.combo_platform.currentData()
        if chosen and chosen != _AGG_KEY:
            self._last_platform = chosen
        self.combo_platform.blockSignals(False)

    def _on_platform_changed(self, idx):
        """需求5：切换播放源时若搜索框有内容立即重新搜索"""
        plat = self.combo_platform.currentData()
        if plat is None or plat == self._search_source:
            return
        # §2026-09-23：聚合（'all'）不是平台 → **不写进 `_last_platform`**
        # （那个字段只存真实平台，见 `_on_search` / `__init__` 的说明）。
        if plat != _AGG_KEY:
            self._last_platform = plat
        if self.edit_kw.text().strip():
            self._on_search()

    def _search_keyword(self):
        """本次实际用于搜索的关键词。

        §2026-11-09（用户）：删除「伴奏」勾选后不再追加任何后缀；空关键词返回空串，
        调用方据此不发起搜索。
        """
        return (self.edit_kw.text() or "").strip()

    # ------------------------------------------------------------- 搜索/翻页

    def _on_search(self, page=None):
        # §2026-11-07 第四轮：本页只搜歌曲（歌单搜索已解耦到「歌单」页，见 `_on_pl_search`）。
        kw = self._search_keyword()
        if not kw:
            self.lbl_status.setText("请先输入搜索关键词")
            return
        self._nav_push()               # §2026-09-23 第 6 轮：新搜索/翻页前把当前这一屏存进历史
        platform = self.combo_platform.currentData()
        page = max(1, int(page or 1))
        self._search_source = platform           # 聚合时行内要标平台（见 _make_row_widget）
        if platform != _AGG_KEY:
            self._last_platform = platform       # 只记真实平台（聚合时不覆盖）
        self._last_keyword = kw
        self._page = page
        self._search_token += 1
        self.list.clear()
        if platform == _AGG_KEY:
            self.lbl_status.setText(f"聚合搜索中：{kw}（第 {page} 页，并发搜全部平台）...")
        else:
            self.lbl_status.setText(f"搜索中：{kw}（第 {page} 页）...")
        _SimpleWorker(self._search_token, "search", platform=platform, keyword=kw,
                      limit=_LIMIT, page=page).start()
        self._update_pager()

    def _jump_page(self, page):
        # AUD-101：`_busy_search` 从未置位，判断恒真；这里只保留"同页不重搜"的语义。
        if page == self._page:
            return
        self._on_search(page=page)

    def _on_prev_page(self):
        if self._page > 1:
            self._on_search(page=self._page - 1)

    def _on_next_page(self):
        self._on_search(page=self._page + 1)

    def _on_page_btn_clicked(self):
        b = self.sender()
        if b is not None:
            try:
                self._jump_page(int(b.text()))
            except (TypeError, ValueError):
                pass

    def _update_pager(self):
        """页码动态窗口：当前页居中，最多同时显示 5 页；
        第 6 页时窗口为 4-8（第 1 页自动隐藏）；第一页/上一页在第 1 页禁用"""
        p = self._page
        # 「第 N 页」文字已撤掉（用户 §2026-09-20：位置让给下载按钮）——
        # 当前页由那几个页码按钮自身的高亮表达。守卫留着是为了兼容还有该标签的旧布局。
        lbl_page = getattr(self, "lbl_page", None)
        if lbl_page is not None:
            lbl_page.setText(f"第 {p} 页")
        start = max(1, p - (_PAGER_WINDOW - 1) // 2)
        for i, b in enumerate(self._page_btns):
            num = start + i
            b.setText(str(num))
            b.setChecked(num == p)
        self.btn_first_page.setEnabled(p > 1)
        self.btn_prev_page.setEnabled(p > 1)

    def _on_search_done(self, token, result):
        if token != self._search_token:
            return
        if isinstance(result, Exception):
            # AUD-095：失败时列表已被清空，结果缓存也要清 —— 否则下一次「返回」
            # 会把失败那次的关键词/页码和更早一页的旧结果拼成快照。
            self._search_songs = []
            self.lbl_status.setText(f"搜索失败：{result}")
            return
        songs = result or []
        self._fav_keys = _fav.keys()
        # §2026-09-23 第 6 轮：留住这一页的结果 —— 「返回」要靠它**不联网**重渲染上一次搜索结果
        self._search_songs = list(songs)
        self.list.clear()
        self._populate_song_list(self.list, songs,
                                 show_plat=(self._search_source == _AGG_KEY))
        if songs:
            if self._search_source == _AGG_KEY:
                self.lbl_status.setText(
                    f"聚合搜索：第 {self._page} 页共 {len(songs)} 首"
                    f"（行内标签＝来源平台，哪条点不动就换同名的另一条）")
            else:
                self.lbl_status.setText(f"第 {self._page} 页共 {len(songs)} 首，双击播放")
        else:
            self.lbl_status.setText(f"第 {self._page} 页没有更多结果了（当前共 {self._page} 页）")
        self._update_pager()

    # ------------------------------------------- §2026-09-23 行内按钮（搜索结果 / 收藏）

    def _populate_song_list(self, lw, songs, show_plat=False):
        """把统一结构的歌曲列表灌进某个 `QListWidget`（搜索结果 / 榜单 共用）。

        §2026-09-23（用户第 1 条：榜单）：从 `_on_search_done` 里抽出来 —— 「榜单」页右栏
        与搜索结果的每一行**必须是同一个东西**（用户："显示信息跟现在的「在线音乐」和
        「收藏」一样即可"），各抄一份迟早会走形。

        §2026-09-23 平台字段：把**平台**写进每首歌里。原来播放/下载都读
        `self._last_platform`（"当前下拉选中的平台"）—— 一旦用户搜完后又切了平台下拉，
        旧结果行就会按新平台去取址/收藏，张冠李戴。写进歌曲字典后，一行永远代表它自己
        那个平台（收藏条目也靠这个字段记住出处）。
        """
        for s in songs:
            if not s.get("platform"):
                s["platform"] = self._last_platform
            name = s.get("name") or ""
            artist = s.get("artist") or ""
            dur = _fmt_dur(_dur_ms_of_song(s))
            qs = ",".join((s.get("qualitys") or [])[:2])
            # 平台名取**这首歌自己的**（聚合结果里各平台混在一起，用下拉选中项会张冠李戴）
            _pn = _PLATFORM_NAMES.get(s.get("platform") or "", s.get("platform") or "?")
            item = QListWidgetItem()
            item.setData(Qt.UserRole, s)
            item.setData(Qt.UserRole + 1, f"{dur}" + (f"   [{qs}]" if qs else ""))
            item.setToolTip(f"{name} - {artist}\n平台：{_pn}\n音质：{qs}\n时长：{dur or '未知'}")
            item.setSizeHint(QSize(0, _ROW_H))
            lw.addItem(item)
        # 用户 2026-11-11：几百首的歌单/榜单不再一次建几百个行控件 —— item 全在
        # （播放顺序/整单播放/收藏歌单都按 item 走），行控件只挂视口附近。
        self._row_loader(lw).reset(
            lambda i: self._attach_song_row(lw, i, show_plat=show_plat))
        return len(songs)

    def _row_loader(self, lw):
        """某个 `QListWidget` 的行控件懒加载器（每个列表一个，复用）。"""
        cache = getattr(self, "_row_loaders", None)
        if cache is None:
            cache = self._row_loaders = {}
        loader = cache.get(id(lw))
        if loader is None:
            loader = LazyRowWidgets(lw, None, batch=24, parent=self)
            cache[id(lw)] = loader
        return loader

    def _attach_song_row(self, lw, idx, show_plat=False):
        """给第 idx 行挂控件（懒加载回调；已挂过就跳过）。"""
        item = lw.item(idx) if lw is not None else None
        if item is None or lw.itemWidget(item) is not None:
            return
        self._make_row_widget(item, item.data(Qt.UserRole) or {},
                              show_plat=show_plat)

    def _attach_plain_row(self, lw, idx):
        """收藏/历史页的懒加载回调（行数据就是歌曲字典）。"""
        self._attach_song_row(lw, idx, show_plat=False)

    def _make_row_widget(self, item, song, show_plat=False):
        """给一行装上自定义控件：曲名-歌手（超长省略） + 收藏 + 添加到本地列表 + 下载。

        **搜索结果与收藏列表共用这一个**（用户第 3 条："收藏列表也应有同样的图标项"）——
        两个列表的行结构完全一样，各自维护一份迟早会走形。

        为什么用 `setItemWidget` 而不是自绘 delegate：实测行控件**不会吞掉**列表自身的
        行为 —— 点行空白仍会选中该行并触发 `itemClicked`，双击仍触发 `itemDoubleClicked`，
        子按钮也照常收到点击（`tests/_probe_online_fav.py` 的 B 组逐条验过）。
        自己写 delegate 要处理选中/悬停/省略绘制，风险明显更高。

        按钮顺序照用户要求：**收藏 → 添加到本地列表 → 下载**（下载在最右）。
        按钮引用存在 item data 上（`_ROLE_*_BTN`）：`clear()` 会把 item 一起丢掉，
        引用随之释放，不必另建"行→按钮"的注册表。

        §2026-09-23（用户第 2 条"启动时下载图标颜色是反的"）：**建行时就把三个图标都设上**。
        原来这里只给收藏按钮设了图标，下载按钮是空的 —— 一直要等切一次主题
        （`_sync_row_btn_icons`）才补上，用户看到的就是"下载图标一开始不对/没有，
        切主题后才正常"。现在统一走 `_sync_row_btns()`，与主题无关的时序问题一起消失。
        """
        row = QWidget()
        row.setObjectName("resultRow")
        lay = QHBoxLayout(row)
        # `#resultList::item` 的内边距已清零（见 QSS），左右/上下内边距在这里给：
        # 上下 10px + 按钮 22px = 行高 42px（§8.272 行距 ×1.5）
        lay.setContentsMargins(8, 10, 6, 10)
        lay.setSpacing(2)
        name = song.get("name") or ""
        artist = song.get("artist") or ""
        lb = _ElideLabel(f"{name}  -  {artist}" if artist else name)
        lb.setObjectName("rowText")
        lay.addWidget(lb, 1)

        # §2026-09-23（聚合搜索，用户"标平台"）：行内小标签 = 这条来自哪个平台。
        # 定宽 + 居中 → 竖着排成一列，扫一眼就能挑平台（与洛雪把平台名缀在曲名后面同一目的）。
        if show_plat:
            _p = song.get("platform") or ""
            lb_plat = QLabel(_PLATFORM_SHORT.get(_p, (_p or "?").upper()))
            lb_plat.setObjectName("rowPlat")
            lb_plat.setAlignment(Qt.AlignCenter)
            lb_plat.setFixedWidth(34)
            lb_plat.setToolTip(f"本行来自：{_plat_name(_p)}")
            lay.addWidget(lb_plat)

        # §2026-09-23（用户："在线音乐列表和收藏列表，能否搜索时取得时长，显示在「收藏」
        # 按钮的左侧"）。**不需要额外联网** —— 时长本来就有两处来源：
        #   · 搜索结果：`lx_bridge.search()` 的统一结构里就带 `duration`（毫秒）；
        #   · 收藏条目：`online_favorites._item_from` 把它一起存下来了。
        # 所以这里只是把**已有的值**显示出来。取不到时显示 `--:--`（音源没给，
        # 不编造、也不留空 —— 留空会让这一列时有时无，行看着参差不齐）。
        # 定宽 + 右对齐：数字列要竖着对齐（本地列表的时长也是这么画的，见
        # `ui_playlist_window` 的 delegate），且不会因某行没时长而左右抖动。
        dur = _fmt_dur(_dur_ms_of_song(song))
        lb_dur = QLabel(dur or "--:--")
        lb_dur.setObjectName("rowDur")
        lb_dur.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lb_dur.setFixedWidth(40)
        lb_dur.setToolTip(f"时长 {dur}" if dur else "该音源未提供时长")
        lay.addWidget(lb_dur)

        # §2026-11-09（用户第 4 条）：所有在线列表的行内「收藏」「添加到本地列表」
        # 按钮**删除** —— 这两件事统一收进右键菜单（见 `_on_context_menu`），
        # 行内只留「下载」，列表更干净、也不会再出现"两个入口状态不同步"的问题。
        # §8.308（用户）：本地条目（收藏/历史里混进来的本地项）第三列显示**文件大小**，
        # 只有在线条目才有下载按钮（本地文件下载没有意义）。
        lay.addWidget(self._make_row_tail(item, song))
        item.setData(_ROLE_ROW, row)
        # 宽给 0（列表会按视口宽铺满整行），只约束行高 —— 行高不定的话按钮会把行撑开
        item.setSizeHint(QSize(0, _ROW_H))
        lw = self._list_of(item)
        lw.setItemWidget(item, row)
        self._sync_row_btns(item)
        return row

    def _make_row_tail(self, item, song):
        """行尾列（定宽 `_ROW_TAIL_W`）：本地项 = 文件大小，在线项 = 下载按钮。

        §8.308（用户）：收藏列表要能混本地项，且"本地项显示时长和大小，在线项显示时长和
        下载按钮"，与自定义列表一致。两行的行尾列**同宽**，时长列右边缘才对得齐。
        按钮在定宽盒子里右对齐 —— 它原来的右边缘位置一点没动，只是给左边留出了与
        "大小"同宽的列。
        """
        path = str((song or {}).get("__local__") or "")
        box = QWidget()
        box.setFixedWidth(_ROW_TAIL_W)
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        if path:
            # AUD-103：一次 os.stat 同时判断存在与取大小，避免 isfile+getsize 两次同步 I/O；
            # 网络盘/休眠机械盘上的单次停顿也减半。
            try:
                _st = os.stat(path)
                size = _fmt_size_mb(_st.st_size)
            except (OSError, ValueError):
                size = ""
            lb = QLabel(size or "--")
            lb.setObjectName("rowDur")
            lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            lb.setToolTip(path)
            box.setToolTip(f"本地文件：{path}" + (f"\n大小：{size}" if size else ""))
            lay.addWidget(lb, 1)
            return box
        b_dl = self._make_row_btn()
        b_dl.clicked.connect(lambda _=False, it=item: self._on_row_download(it))
        lay.addWidget(b_dl, 0, Qt.AlignRight | Qt.AlignVCenter)
        item.setData(_ROLE_DL_BTN, b_dl)
        return box

    def _make_row_btn(self):
        """行内小图标按钮（22px 见方，与行高贴合）。

        样式写在按钮自己身上（透明底 + 悬停淡灰）—— 这样它既不吃主题 QSS 里那套
        "带边框的通用按钮"配方，也不必随主题重设样式（只有图标需要换黑白变体）。
        """
        b = QPushButton()
        b.setObjectName("rowBtn")
        b.setFixedSize(_ROW_BTN, _ROW_BTN)
        b.setIconSize(QSize(_ROW_BTN - 7, _ROW_BTN - 7))
        b.setCursor(Qt.PointingHandCursor)
        b.setStyleSheet(
            "QPushButton { border:none; background:transparent; border-radius:4px; }"
            "QPushButton:hover { background:rgba(128,128,128,0.28); }")
        return b

    def _fav_key_of_song(self, song) -> str:
        """歌曲字典 → 收藏键（平台取歌曲自带的，兜底用当前下拉的平台）"""
        s = song or {}
        if s.get("__local__"):
            return _fav.key_for("local", s.get("__local__"))
        return _fav.key_for(s.get("platform") or self._last_platform, s.get("id"))

    def _sync_row_btns(self, item):
        """把行内按钮刷到位。§2026-11-09 起只剩「下载」（收藏/加列表已收进右键菜单）。"""
        if item is None:
            return
        b_dl = item.data(_ROLE_DL_BTN)
        if b_dl is not None:
            b_dl.setIcon(self._icon("download", True))
            b_dl.setToolTip("下载这首歌（弹出保存位置选择，选择后自动记住）")

    def _local_list_name(self) -> str:
        """「添加到本地列表」的目标列表名（就一个分区，取它的显示名）"""
        try:
            zone = getattr(self.mw, "zone_a", None)
            return zone.display_name if zone is not None else "本地列表"
        except Exception:  # noqa: BLE001
            return "本地列表"

    def _sync_row_btn_icons(self):
        """把所有带行控件的歌曲列表按当前主题刷一遍（切主题时调用）。

        行控件由 `_make_row_widget` 统一创建，切黑/白主题后必须重设图标；
        漏一个就会出现"图标是反的"（历史上踩过）。新增列表记得加进这个元组。
        """
        for lw in (getattr(self, "list", None), getattr(self, "fav_list", None),
                   getattr(self, "chart_list", None), getattr(self, "pl_song_list", None),
                   getattr(self, "history_list", None),
                   getattr(self, "clist_list", None),
                   # AUD-096：歌单收藏与歌手热歌页同样走 `_make_row_widget`
                   getattr(self, "plsave_list", None),
                   getattr(self, "artist_song_list", None)):
            if lw is None:
                continue
            for i in range(lw.count()):
                self._sync_row_btns(lw.item(i))

    def _sync_all_row_btns(self):
        """收藏集合变了 → 重刷所有行的收藏按钮（搜索列表 + 收藏列表）"""
        self._sync_row_btn_icons()

    def _toggle_favorite_item(self, item):
        """收藏 ⇄ 取消收藏（行内心形按钮 + 右键菜单都走这里）。"""
        if item is None:
            return
        song = item.data(Qt.UserRole) or {}
        key = self._fav_key_of_song(song)
        if not key:
            self.lbl_status.setText("这首歌缺少平台/歌曲 id，无法收藏")
            return
        lit = _fav.toggle(song, "local" if song.get("__local__") else
                          (song.get("platform") or self._last_platform))
        self._fav_keys = _fav.keys()
        if lit:
            self._fav_failed.discard(key)
        name = song.get("name") or ""
        self.lbl_status.setText(
            f"已收藏：{name}（收藏列表共 {_fav.count()} 首）" if lit
            else f"已取消收藏：{name}")
        # §2026-09-23：**延后**重建（`QTimer.singleShot(0)`）。
        # 为什么不能直接重建：收藏列表的行自己就带着心形按钮，点它会走到这里 →
        # 若同一次调用里 `fav_list.clear()`，就把**正在发信号的那个按钮**删掉了
        # （Qt 里在槽内销毁 sender 是典型的崩溃隐患）。延到本轮事件处理结束再重建。
        self._refresh_rows_soon()

    def _refresh_rows_soon(self):
        """把"重刷两个列表的按钮态 + 重建收藏列表"推到本轮事件之后做一次（合并多次请求）"""
        if getattr(self, "_rows_refresh_pending", False):
            return
        self._rows_refresh_pending = True

        def _do():
            self._rows_refresh_pending = False
            try:
                self._sync_all_row_btns()
                # AUD-102：只有正停在「我的列表 → 收藏」子页才重建收藏列表。
                # 在搜索结果页点一下心形就重建数千条 item 是纯浪费；切回收藏页时
                # `_mylist_show_current` 会自己重刷。
                try:
                    on_fav_page = (self._cur_page() == "mylist"
                                   and getattr(self, "_mylist_kind", "") == "fav")
                except Exception:  # noqa: BLE001
                    on_fav_page = False
                if on_fav_page:
                    self._refresh_fav_list()
            except Exception as e:  # noqa: BLE001
                write_log(f"[在线音乐] 刷新收藏行失败：{e!r}")
        QTimer.singleShot(0, _do)

    def _on_row_download(self, item):
        """搜索结果行内的"下载"按钮：下载这一行（不改变当前选中项）"""
        if item is not None:
            self._download_song(item.data(Qt.UserRole))

    # ------------------------------------------- §2026-09-23 收藏页（列表与增删）

    def _refresh_fav_list(self):
        """重建「收藏」页列表。顺序 = 收藏先后，也正是"顺序播放"的顺序。

        行的 `UserRole` 存 `_fav.to_song(...)` 的结果 —— 那样收藏页和搜索结果页的行
        对 `_on_play` / 右键菜单 / 下载**是同一套数据结构**，播放链路完全复用（换源、
        本地缓存、起播校验一概不用重写）。
        """
        items = _fav.all_items()
        self._fav_keys = _fav.keys()
        lw = getattr(self, "fav_list", None)
        if lw is None:
            return
        now_key = self._fav_now_key()
        lw.clear()
        for it in items:
            name = it.get("name") or ""
            artist = it.get("artist") or ""
            dur = _fmt_dur(_dur_ms_of_song(it))
            plat = _plat_name(it.get("platform"))
            row = QListWidgetItem()
            row.setData(Qt.UserRole, _fav.to_song(it))
            row.setData(Qt.UserRole + 1, dur)
            row.setData(_ROLE_FAV_KEY, it.get("key") or "")
            # §8.308：本地条目的悬浮提示带上路径（在线条目没有这一行）
            path = str(it.get("local") or "")
            tip = (f"{name} - {artist}\n平台：{plat}\n时长：{dur or '未知'}"
                   + (f"\n路径：{path}" if path else "")
                   + "\n双击播放（按主窗口的循环模式续播）")
            row.setToolTip(tip)
            row.setSizeHint(QSize(0, _ROW_H))
            lw.addItem(row)
        # 用户 2026-11-11：item 全在（拖拽排序/整单播放按 item 走），行控件懒挂
        self._row_loader(lw).reset(
            lambda i: self._attach_plain_row(lw, i))
        # 正在播的那一首：按**键**重新定位（增删收藏后下标会漂，不能沿用旧下标）
        if now_key:
            for i in range(lw.count()):
                if lw.item(i).data(_ROLE_FAV_KEY) == now_key:
                    self._fav_index = i if self._fav_session else -1
                    lw.setCurrentRow(i)
                    break
        hint = getattr(self, "lbl_fav_empty", None)
        if hint is not None:
            hint.setVisible(not items)
        # §2026-11-07 第五轮：左栏「我的收藏（N）」的计数跟着刷新
        self._refresh_mylist_nav()

    def _fav_now_key(self) -> str:
        """当前正在播的**收藏**项的键（不在收藏会话里 → 空串）

        §2026-09-23（用户第 2 轮）：必须同时判 `_sess_source` —— 会话状态是收藏与排行榜
        共用的，只看 `_fav_session` 的话，从排行榜起播时会拿 `_fav_index` 去收藏仓里取键，
        得到的是"收藏列表里第 N 首"，会把收藏页正在播的那一行指错。
        """
        if not self._fav_session or self._sess_source != "fav":
            return ""
        items = _fav.all_items()
        if 0 <= self._fav_index < len(items):
            it = items[self._fav_index]
            return _fav.key_for(it.get("platform"), it.get("id"))
        return ""

    def _on_fav_rows_dropped(self, rows, dst):
        """收藏页**拖拽排序**（§8.199 用户："收藏列表项应能拖拽顺序"）。

        两件事必须一起做：
          · 顺序本身就是用户数据（顺序播放/自动续播都按它走）→ `_fav.move()` 直接落盘；
          · 若正处在收藏会话里，`_fav_index` 是**会话列表的下标**，重排之后会指到别的歌 →
            必须按"当前这首的键"重新定位（否则「下一首」从错误的位置继续，表现为跳歌）。
        """
        cur_key = self._fav_now_key()          # 移动**之前**记下正在播的那首
        if not _fav.move(rows, dst):
            return
        if cur_key:
            items = _fav.all_items()
            self._fav_index = next(
                (i for i, it in enumerate(items)
                 if _fav.key_for(it.get("platform"), it.get("id")) == cur_key), -1)
        self._refresh_fav_list()
        self.lbl_status.setText("收藏顺序已更新")

    def _on_fav_play(self, item):
        """收藏页双击 → 播放。进入"收藏会话"：曲终按**主窗口循环模式**续播。"""
        if item is None:
            return
        self.fav_list.setCurrentItem(item)
        self._on_play(item)

    def _on_fav_play_btn(self):
        """（旧底部按钮）整单播放收藏；入口现由「我的列表」右上角播放接管。"""
        return self._play_all_list(getattr(self, "fav_list", None), "我的收藏")

    def _on_fav_remove_btn(self):
        lw = getattr(self, "fav_list", None)
        item = lw.currentItem() if lw is not None else None
        if item is None:
            self.lbl_status.setText("请先选择要取消收藏的歌曲")
            return
        self._remove_favorite(item)

    def _on_fav_clear_btn(self):
        n = _fav.count()
        if not n:
            self.lbl_status.setText("收藏列表本来就是空的")
            return
        ok = True
        try:
            # 用本项目的无边框消息框（中文按钮、样式统一），别用 QMessageBox
            ok = FramelessMessageBox.yes_no(
                self, "清空收藏", f"确定清空全部 {n} 首收藏吗？此操作不可撤销。")
        except Exception:  # noqa: BLE001
            ok = False      # AUD-106：弹窗不可用时视为"未确认"，绝不直接清空
            self.lbl_status.setText("确认框不可用，已取消清空收藏")
        if not ok:
            return
        got = _fav.clear()
        self._end_fav_session()          # 收藏清空 = 在线会话结束（会话列表没了）
        self._fav_index = -1
        self._fav_failed.clear()
        self._fav_ready.clear()
        self._refresh_fav_list()
        self._sync_all_row_btns()
        self.lbl_status.setText(f"已清空收藏（{got} 首）")

    def _remove_favorite(self, item):
        """取消收藏（收藏页的「取消收藏」按钮、收藏页/搜索页的右键菜单都走这里）。

        §2026-09-23：重建收藏列表这一步走 `_refresh_rows_soon()`（延后到本轮事件之后）——
        收藏列表的行自己也带心形按钮，点它会进到这里；当场 `clear()` 就会把**正在发
        信号的那个按钮**删掉（在槽内销毁 sender 是 Qt 里的经典崩溃隐患）。
        """
        if item is None:
            return
        song = item.data(Qt.UserRole) or {}
        key = item.data(_ROLE_FAV_KEY) or self._fav_key_of_song(song)
        if not key or not _fav.remove(key):
            self.lbl_status.setText("这首歌本来就不在收藏里")
            return
        self._fav_keys = _fav.keys()
        # 先把行上的心形灭掉（点得到的反馈），再延后重建列表
        self._sync_row_btns(item)
        self._refresh_rows_soon()
        self.lbl_status.setText(f"已取消收藏：{song.get('name') or ''}")

    # -------------------------------------------------- §8.189 播放历史
    # 2026-11-17（用户）：不再"起播即记历史"。改为累计**实际播放时长**：
    #   · 满 30 秒 → 写历史（重播置顶，最多 1000 条）；
    #   · 满 90 秒 → 在历史条目上打 `liked`（「猜你喜欢」画像当强偏好用）。
    # 拖进度条跳变不计入，暂停时进度不增长自然也不计。

    def _listen_begin(self, song, platform, player):
        """一首歌真的开始播了 → 重置本首的收听计时。"""
        s = dict(song or {})
        if not s or player is None:
            return
        plat = platform or s.get("platform") or self._last_platform
        if s.get("__local__") and not s.get("artist"):
            # 本地条目通常只有路径/文件名，补一次 ID3 歌手（读不到就算了）
            try:
                s["artist"] = _pic_embed.read_artist(str(s.get("__local__") or ""))
            except Exception:  # noqa: BLE001
                s["artist"] = ""
        try:
            key = _fav.item_from(s, plat).get("key") or ""
        except Exception:  # noqa: BLE001
            key = ""
        if not key:
            return
        old = self._listen
        if old and old.get("key") == key:
            # 同一首换源/从缓存重起：保留已听时长，只重新取基线，避免 30s 被清零
            old.update({"song": s, "platform": plat, "player": player,
                        "last_pos": -1})
            return
        self._listen = {"key": key, "song": s, "platform": plat,
                        "player": player, "listened": 0, "last_pos": -1,
                        "hist": False, "liked": False}

    def _listen_tick(self):
        """500ms tick：累计实际播放时长，跨过 30s / 90s 阈值时落历史。"""
        d = self._listen
        if not d:
            return
        st = self._fo_player_state(d.get("player"))
        if not st:
            return
        pos = int(st.get("pos") or 0)
        last = int(d.get("last_pos", -1))
        d["last_pos"] = pos
        if last < 0:
            return                          # 第一次只记基线
        delta = pos - last
        # 正常播放 500ms；拖进度条/换歌/重播的跳变不计入
        if bool(st.get("playing", True)) and 0 < delta <= _LISTEN_MAX_DELTA_MS:
            d["listened"] = int(d.get("listened") or 0) + delta
        listened = int(d.get("listened") or 0)
        if not d.get("hist") and listened >= _LISTEN_HISTORY_MS:
            d["hist"] = True
            # 2026-11-23（用户反馈偶发卡顿）：`add` + `mark_listened` 都是**整份
            # JSON 原子写（含 fsync）**，放在 500ms 的 UI tick 里会在听满 30 秒
            # 时卡一下。挪到后台线程，写完再用信号通知 UI 重建历史页。
            _song = dict(d.get("song") or {})
            _plat = d.get("platform") or ""
            _key = d.get("key") or ""
            _listened = listened

            def _write_history():
                try:
                    ok = _hist.add(_song, _plat)
                except Exception as e:  # noqa: BLE001
                    ok = False
                    write_log(f"[在线音乐] 写播放历史失败：{e!r}")
                if not ok:
                    return
                try:
                    _hist.mark_listened(_key, _listened)
                except Exception as e:  # noqa: BLE001
                    write_log(f"[在线音乐] 标记收听时长失败：{e!r}")
                write_log(f"[在线音乐] 听满 30s，写入历史：{_song.get('name') or ''}")
                try:
                    self.history_written.emit()
                except Exception:  # noqa: BLE001
                    pass

            try:
                threading.Thread(target=_write_history, daemon=True,
                                 name="hist-write").start()
            except Exception as e:  # noqa: BLE001
                write_log(f"[在线音乐] 历史写盘线程启动失败：{e!r}")
        if d.get("hist") and not d.get("liked") and listened >= _LISTEN_LIKE_MS:
            d["liked"] = True
            _key = d.get("key") or ""
            _listened = listened

            def _mark_liked():
                try:
                    _hist.mark_listened(_key, _listened, liked=True)
                except Exception as e:  # noqa: BLE001
                    write_log(f"[在线音乐] 标记喜欢失败：{e!r}")
                    return
                write_log("[在线音乐] 听满 90s，标记为喜欢")

            try:
                threading.Thread(target=_mark_liked, daemon=True,
                                 name="hist-like").start()
            except Exception as e:  # noqa: BLE001
                write_log(f"[在线音乐] 喜欢标记线程启动失败：{e!r}")

    def _refresh_history_soon(self):
        """把"重建历史列表"推到本轮事件之后做一次（同 `_refresh_rows_soon` 的理由：
        双击的 item / 行内按钮可能正处在信号派发中，当场 `clear()` 有崩溃隐患）。"""
        if getattr(self, "_hist_refresh_pending", False):
            return
        self._hist_refresh_pending = True

        def _do():
            self._hist_refresh_pending = False
            try:
                self._refresh_history_list()
            except Exception as e:  # noqa: BLE001
                write_log(f"[在线音乐] 刷新历史列表失败：{e!r}")
        QTimer.singleShot(0, _do)

    def _refresh_history_list(self):
        """重建「历史」页列表（**最新在前**）。

        行的 `UserRole` 存 `_hist.to_song(...)` —— 与收藏页同构，所以播放 / 右键菜单 /
        下载 / 行内三按钮**全部复用**同一条链路。
        """
        items = _hist.all_items()
        lw = getattr(self, "history_list", None)
        if lw is None:
            return
        # 2026-11-23（用户反馈偶发卡顿）：本页隐藏时（如正在播放模式）不建 100 行
        # 控件，只记脏；等切到「历史」子页或窗口重新显示时再刷。
        if not lw.isVisible():
            self._hist_dirty = True
            self._refresh_mylist_nav()
            return
        self._hist_dirty = False
        # 2026-11-17（用户）：历史最多保留 1000 首（画像用），列表只显示最近 100 条
        items = items[:int(getattr(_hist, "UI_LIMIT", 100))]
        lw.clear()
        for it in items:
            name = it.get("name") or ""
            artist = it.get("artist") or ""
            dur = _fmt_dur(_dur_ms_of_song(it))
            plat = _plat_name(it.get("platform"))
            row = QListWidgetItem()
            row.setData(Qt.UserRole, _hist.to_song(it))
            row.setData(Qt.UserRole + 1, dur)
            row.setToolTip(f"{name} - {artist}\n平台：{plat}\n时长：{dur or '未知'}\n"
                           "双击播放（播完即停，不按列表续播）")
            row.setSizeHint(QSize(0, _ROW_H))
            lw.addItem(row)
        # 用户 2026-11-11：100 首历史不再一次性建 100 个行控件
        self._row_loader(lw).reset(
            lambda i: self._attach_plain_row(lw, i))
        hint = getattr(self, "lbl_hist_empty", None)
        if hint is not None:
            hint.setVisible(not items)
        # §2026-11-07 第五轮：左栏「历史试听（N）」的计数跟着刷新
        self._refresh_mylist_nav()

    def _on_history_play(self, item):
        """历史页双击 → 播这一首（**播完即停**，同搜索结果）。"""
        if item is None:
            return
        self.history_list.setCurrentItem(item)
        self._on_play(item)

    def _on_history_play_btn(self):
        """（旧底部按钮）整单播放历史；入口现由「我的列表」右上角播放接管。"""
        return self._play_all_list(getattr(self, "history_list", None), "历史试听")

    def _on_history_clear_btn(self):
        n = _hist.count()
        if not n:
            self.lbl_status.setText("历史记录本来就是空的")
            return
        ok = True
        try:
            ok = FramelessMessageBox.yes_no(
                self, "清空历史", f"确定清空全部 {n} 条播放记录吗？此操作不可撤销。")
        except Exception:  # noqa: BLE001
            ok = False      # AUD-106：弹窗不可用时视为"未确认"
            self.lbl_status.setText("确认框不可用，已取消清空历史")
        if not ok:
            return
        got = _hist.clear()
        self._refresh_history_list()
        self.lbl_status.setText(f"已清空历史（{got} 首）")

    # ------------------------------------------- 列表归属（搜索结果 / 收藏 / 排行榜）

    def _active_list(self):
        """当前页签对应的列表（页序见 `_PAGES`：在线音乐 → 歌单 → 排行榜 → 收藏 → 历史）。

        按**页键**判断而不是裸下标 —— 页序一改（用户第 3 条就改过一次），
        写死下标的版本会把"当前列表"指错（主窗口播放控件、下载按钮都读它）。
        """
        key = self._cur_page()
        if key == "mylist":
            # §2026-11-07（第五轮）：三块子页共用一页，按左栏当前选中的那一项分流
            kind = self._mylist_kind
            if kind == "hist":
                return getattr(self, "history_list", None) or self.list
            if kind == "pl":
                return getattr(self, "plsave_list", None) or self.list
            # AUD-105：自定义列表也要有自己的"当前列表"，否则起播行号/控件都落到收藏上
            if kind == "cl":
                return getattr(self, "clist_list", None) or self.list
            return getattr(self, "fav_list", None) or self.list
        if key == "chart":
            return getattr(self, "chart_list", None) or self.list
        if key == "playlist":
            return getattr(self, "pl_song_list", None) or self.list
        if key == "artist":                                         # §8.250 第三轮
            return getattr(self, "artist_song_list", None) or self.list
        return self.list

    def _list_of(self, item):
        """item 属于哪个列表 —— 五个列表是各自独立的 `QListWidget`，不能混着用行号"""
        # `current_queue_list`（当前列表影子）也放进来：从队列起播时
        # 行号/控件能按队列那一行算，而不是落到搜索结果列表上变成 -1。
        for name in ("fav_list", "chart_list", "pl_song_list", "history_list",
                     "plsave_list", "clist_list", "artist_song_list",
                     "current_queue_list"):
            lw = getattr(self, name, None)
            if lw is None or item is None:
                continue
            try:
                if lw.row(item) >= 0:
                    return lw
            except Exception:  # noqa: BLE001
                pass
        return self.list

    def _fav_row_of(self, item) -> int:
        """item 在收藏列表里的行号；不是收藏项 → -1"""
        lw = getattr(self, "fav_list", None)
        if lw is None or item is None:
            return -1
        try:
            return lw.row(item)
        except Exception:  # noqa: BLE001
            return -1

    def _session_of_item(self, item):
        """item 来自哪个**在线会话列表** → `(来源, 行号)`；都不属于 → `("", -1)`。

        会话列表有三个：收藏页的 `fav_list`、排行榜右栏的 `chart_list`、
        歌单页右栏的 `pl_song_list`。搜索结果列表**不是**会话（用户要的是"搜索结果播完即停"），
        所以返回 `("", -1)`。

        §2026-09-23（用户第 2/3 轮）：排行榜与歌单的播放逻辑与收藏完全一样（曲终按主窗口
        循环模式续播、主窗口控件接手、提前解析下一首、失效跳过），差别只在这一个"来源"上。
        """
        r = self._fav_row_of(item)
        if r >= 0:
            return "fav", r
        for src, attr in (("chart", "chart_list"), ("playlist", "pl_song_list"),
                          ("plsave", "plsave_list"), ("clist", "clist_list"),
                          ("current", "current_queue_list")):
            lw = getattr(self, attr, None)
            if lw is None or item is None:
                continue
            try:
                r = lw.row(item)
                if r >= 0:
                    return src, r
            except Exception:  # noqa: BLE001
                pass
        # §8.250 第三轮（2026-11-07）：歌手页的"该歌手热歌"也是一个会话 ——
        # 用户："支持按当前播放器循环模式循环播放"。
        lw = getattr(self, "artist_song_list", None)
        if lw is not None and item is not None:
            try:
                r = lw.row(item)
                if r >= 0:
                    return "artist", r
            except Exception:  # noqa: BLE001
                pass
        return "", -1

    # ------------------------------------------- §2026-09-23 会话续播（主窗口循环模式）

    def _loop_mode(self) -> str:
        """主窗口当前的循环模式：list / one / once / shuffle / none。

        取不到就按 `list`（列表循环）兜底 —— 收藏本身就是一个列表，
        "放到底回到第一首"是最自然的默认（也是 `core/playlist.py` 里主窗口的默认值）。
        """
        try:
            zone = self._active_zone()
            m = getattr(zone, "audio_loop_mode", None)
            if m:
                return str(m)
        except Exception:  # noqa: BLE001
            pass
        return "list"

    # ------------------------------------------- 在线会话的"列表来源"（收藏 / 排行榜共用）
    #
    # 用户 §2026-09-23 第 2 轮："歌单（实现后）和排行榜的播放逻辑也与收藏一样，点击激活时按
    # 播放器主窗口控件控制（当前列表）。"
    #
    # 收藏那套"在线会话"（曲终按主窗口循环模式续播 + 主窗口控件接手 + 提前解析下一首 +
    # 失效跳过）其实**与"收藏"这个列表本身无关**，它需要知道的只有三件事：**一串曲目**、
    # **当前第几首**、**怎么把歌播起来**。所以这里把"列表是谁"抽成一层间接：
    # 会话开始时记下 `_sess_source`，之后所有取数都走下面四个方法 —— 排行榜因此**零重复实现**
    # 就拿到了与收藏完全一样的播放行为。

    def _sess_lw(self):
        """会话对应的 `QListWidget`（取不到返回 None）"""
        return {"fav": getattr(self, "fav_list", None),
                "chart": getattr(self, "chart_list", None),
                "playlist": getattr(self, "pl_song_list", None),
                # §2026-11-07（第五轮）：「我的列表」里"歌单收藏"那一页的歌单。
                "plsave": getattr(self, "plsave_list", None),
                # §8.250 第三轮：歌手页里"双击歌手 → 该歌手热歌"那个列表。
                "artist": getattr(self, "artist_song_list", None),
                # 2.0 M3：自定义列表（在线 + 本地混合）
                "clist": getattr(self, "clist_list", None),
                # 2.0 M5.5：当前列表（影子列表；双击抽屉/恢复后播放都走这里）
                "current": getattr(self, "current_queue_list", None)}.get(self._sess_source)

    def _sess_items(self) -> list:
        """会话里那一串曲目（顺序 = 列表顺序）。

        收藏走收藏仓（`_fav.all_items()`，条目自带 `key`）；**排行榜与歌单**都直接读
        右栏那个 `QListWidget` 里每行的歌曲字典（`item.data(Qt.UserRole)`）——
        三者都至少有 `platform`/`id`/`name`，所以后续逻辑完全一样。
        """
        if self._sess_source == "fav":
            return _fav.all_items()
        lw = self._sess_lw()
        if lw is None:
            return []
        out = []
        for i in range(lw.count()):
            it = lw.item(i)
            song = (it.data(Qt.UserRole) if it is not None else None) or {}
            if song:
                out.append(song)
        return out

    @staticmethod
    def _sess_key(it) -> str:
        """条目 → 全局唯一键：在线 `平台:id`，本地 `l:路径`（2.0 M3 混合列表）。

        AUD-108：本地路径统一走 `_queue_entry_key`（`normcase(abspath)`），
        与当前列表的去重口径一致；否则 `D:\\Music\\A.mp3` 与 `d:/music/a.mp3`
        会被当成两条，同一文件重复入列。
        """
        it = it or {}
        if it.get("__local__"):
            return OnlineMusicDialog._queue_entry_key(it)
        return _fav.key_for(it.get("platform"), it.get("id"))

    def _sess_to_song(self, it) -> dict:
        """条目 → `_on_play` 认的歌曲字典。

        只有收藏仓需要转换（它存的是整理过的字段）；排行榜/歌单里本来就是搜索结果那种
        字典（`qualitys` / `extra` 都在），原样给即可 —— 否则会把 `extra.album_id` 丢掉，
        腾讯的封面与取址都会受影响。
        """
        if self._sess_source == "fav":
            return _fav.to_song(it)
        return dict(it or {})

    # ------------------------------------------- 当前列表（影子列表，M5.5 用户第 3 条）
    _QUEUE_LABELS = {
        "fav": "我的收藏", "chart": "排行榜", "playlist": "歌单",
        "plsave": "歌单收藏", "artist": "歌手热歌", "clist": "自定义列表",
        "local": "本地", "current": "当前列表",
    }

    @staticmethod
    def _entry_of_queue_item(it) -> dict:
        """会话条目 → 当前列表条目（在线保留完整字段，本地保留 __local__）。"""
        it = it or {}
        if it.get("__local__"):
            return {"__local__": str(it.get("__local__") or ""),
                    "name": str(it.get("name") or ""),
                    "duration": int(it.get("duration") or 0)}
        return dict(it)

    def _fill_current_queue(self, entries, label="", src="", index=-1):
        """整份替换当前列表（影子列表）并落盘。

        `index`（2026-11-10）：重建后要选中的行。**必须在 `clear()` 之后、落盘之前设好**
        —— 旧版先 `_save_current_queue()` 再设行，等于把刚读出来的恢复下标又写成 -1。
        """
        lw = getattr(self, "current_queue_list", None)
        if lw is None:
            return
        sel = None
        lw.blockSignals(True)
        try:
            lw.clear()
            for e in (entries or []):
                if not isinstance(e, dict):
                    continue
                if not (e.get("__local__") or (e.get("platform") and e.get("id"))):
                    continue
                name = e.get("name") or os.path.basename(str(e.get("__local__") or ""))
                item = QListWidgetItem(name or "未知曲目")
                item.setData(Qt.UserRole, e)
                lw.addItem(item)
            self._current_queue_label = str(label or "")
            self._current_queue_src = str(src or "")
            try:
                _i = int(index)
            except Exception:  # noqa: BLE001
                _i = -1
            if 0 <= _i < lw.count():
                lw.setCurrentRow(_i)
                sel = _i
        finally:
            lw.blockSignals(False)
        self._save_current_queue(index=sel)
        try:
            self.current_queue_changed.emit(None)
        except Exception:  # noqa: BLE001
            pass

    def _sync_current_queue_row(self, idx):
        lw = getattr(self, "current_queue_list", None)
        if lw is None or lw.count() <= 0:
            return
        try:
            i = int(idx)
        except Exception:  # noqa: BLE001
            return
        if 0 <= i < lw.count():
            lw.setCurrentRow(i)
            self._save_current_queue(index=i)
            try:
                self.current_queue_changed.emit(None)
            except Exception:  # noqa: BLE001
                pass

    def current_queue_items(self):
        """主壳「当前列表」抽屉：`(entries, index, label)`。"""
        lw = getattr(self, "current_queue_list", None)
        if lw is None:
            return [], -1, ""
        entries = []
        for i in range(lw.count()):
            it = lw.item(i)
            d = (it.data(Qt.UserRole) if it is not None else None)
            if isinstance(d, dict):
                entries.append(d)
        return entries, lw.currentRow(), self._current_queue_label

    @staticmethod
    def _queue_entry_key(entry) -> str:
        """当前列表条目 → 落盘用的全局键（本地 `l:路径` / 在线 `平台:id`）。

        与 `_sess_key` 同一口径，只是本地路径多过一遍 `normcase(abspath)`：
        用户换盘符写法（`D:/Music/a.mp3` 与 `d:\\music\\A.mp3`）时仍能对上。
        """
        if not isinstance(entry, dict):
            return ""
        local = entry.get("__local__")
        if local:
            try:
                p = os.path.normcase(os.path.abspath(str(local)))
            except Exception:  # noqa: BLE001
                p = str(local)
            return "l:" + p
        return f"{entry.get('platform') or ''}:{entry.get('id') or ''}"

    def _playing_queue_index(self) -> int:
        """**实际在播那一首**在当前列表里的下标（-1 = 定位不到）。

        §2026-11-10（用户）：退出保存不能只看 `current_queue_list.currentRow()`——
        自然续播 / 控件切歌时那一行可能落后。优先用在线会话里的 `_fav_index`
        （当前列表本身或其镜像来源，顺序与当前列表一致），再按引擎实际持有的本地
        文件路径反查，最后才回落到列表当前行。
        """
        lw = getattr(self, "current_queue_list", None)
        if lw is None or lw.count() <= 0:
            return -1
        try:
            fi = int(getattr(self, "_fav_index", -1))
        except Exception:  # noqa: BLE001
            fi = -1
        src = str(getattr(self, "_sess_source", "") or "")
        if (getattr(self, "_fav_session", False) and 0 <= fi < lw.count()
                and (src == "current" or (src and src == self._current_queue_src))):
            return fi
        # 引擎真正拿在手上的源（本地缓存文件也能反查）
        try:
            p = self._transport_player()
            url = str(p.online_url() or "") if p is not None else ""
        except Exception:  # noqa: BLE001
            url = ""
        if url and os.path.isfile(url):
            key = self._queue_entry_key({"__local__": url})
            for i in range(lw.count()):
                it = lw.item(i)
                if self._queue_entry_key(
                        (it.data(Qt.UserRole) if it is not None else None) or {}) == key:
                    return i
        return int(lw.currentRow())

    def _save_current_queue(self, index=None, defer=True):
        """当前列表落盘。`defer=True`（默认）走 600ms 合并写（AUD-002）；
        退出/恢复这类必须立刻落盘的场合传 `defer=False`。

        合并期间状态按**触发时刻的实时值**写：`_sync_current_queue_row` 已经先
        `setCurrentRow`，`_fill_current_queue` 也已经改完内存行，所以延后写拿到的
        仍是用户看到的最后一版。
        """
        timer = getattr(self, "_queue_save_timer", None)
        if defer and timer is not None:
            self._queue_save_index = index      # 最后一次调用的口径（None = 实时算）
            timer.start()
            return
        if timer is not None:
            timer.stop()
        try:
            entries, _row, label = self.current_queue_items()
            if index is None:
                idx = self._playing_queue_index()
            else:
                try:
                    idx = int(index)
                except Exception:  # noqa: BLE001
                    idx = -1
            playing = (self._queue_entry_key(entries[idx])
                       if 0 <= idx < len(entries) else "")
            _curlist.save(entries, idx, label, playing)
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 落盘失败（不影响播放）：{str(e)[:80]}")

    def save_current_queue(self):
        """退出前由组合根调用（此时保存的是**实际在播**那一首的下标/键）。

        必须同步写：进程随后就退出了，等不到 600ms 的合并定时器。
        """
        self._save_current_queue(defer=False)

    def restore_current_queue(self):
        """启动时恢复上次关闭前的当前列表（不自动起播，只把上次那首载入播放条）。"""
        try:
            data = _curlist.load()
        except Exception:  # noqa: BLE001
            return False
        entries = data.get("items") or []
        if not entries:
            return False
        lw = self.current_queue_list
        label = data.get("label") or ""
        try:
            idx = int(data.get("index", -1))
        except Exception:  # noqa: BLE001
            idx = -1
        # `playing` 是"这一首"的键：列表被拖拽排序 / 内容微调后，它比裸下标可靠
        playing = str(data.get("playing") or "")
        if playing:
            for i, e in enumerate(entries):
                if self._queue_entry_key(e) == playing:
                    idx = i
                    break
        if not (0 <= idx < len(entries)):
            idx = len(entries) - 1
        # 一步完成：重建 → 选中 → 落盘 → 通知主壳抽屉刷新
        self._fill_current_queue(entries, label, "", index=idx)
        # 恢复是启动时的一次性动作，直接同步落盘（否则 600ms 合并窗内退出会丢掉下标）
        self._save_current_queue(index=idx, defer=False)
        # 恢复会话状态：之后按上一首/下一首仍在这张当前列表里走（与双击起播同一口径）
        try:
            self._fav_session = True
            self._sess_source = "current"
            self._fav_index = idx
            self._fav_skip_left = max(1, lw.count())
            self._sess_keys = [self._sess_key(x) for x in entries]
            self._fav_auto_cur = False
        except Exception:  # noqa: BLE001
            pass
        self._preload_current_queue_index(idx)
        return True

    def _preload_current_queue_index(self, idx) -> bool:
        """把上次关闭前那一首载入播放条，但**不自动出声**（2026-11-10 用户）。

        为什么必须载入：老 `Playlist` 启动会按 `local_lists.active/index` 恢复本地列表，
        于是播放条总是显示那一首（用户看到的是"虞兮叹"）。只有把当前列表这一首交给
        引擎，播放条才会显示"关闭前那首"。

        在线曲**不联网取址**（启动要快）：只有本地缓存命中时才载入。
        """
        lw = getattr(self, "current_queue_list", None)
        if lw is None:
            return False
        try:
            i = int(idx)
        except Exception:  # noqa: BLE001
            return False
        if not (0 <= i < lw.count()):
            return False
        item = lw.item(i)
        entry = ((item.data(Qt.UserRole) if item is not None else None) or {})
        name = str(entry.get("name") or "")
        path = ""
        if entry.get("__local__"):
            path = str(entry.get("__local__") or "")
            if not path or not os.path.isfile(path):
                return False
        else:
            try:
                path = _audio_cache.get(entry.get("platform"), entry.get("id")) or ""
            except Exception:  # noqa: BLE001
                path = ""
            if not path or not os.path.isfile(path):
                return False
        player = self._transport_player()
        if player is None:
            return False
        try:
            player.play_audio_url(path, title=name or os.path.basename(path),
                                  allow_local=True,
                                  artist=str(entry.get("artist") or ""))
            # 同一事件循环内立即暂停：配合 0.08s 淡入，用户听不到出声，只看到曲名
            player.audio_pause()
            # 2026-11-18（用户）：启动恢复的"上次播放"也要登记成当前歌曲 ——
            # 否则收藏/下载按钮在用户切歌之前一直不可用（点了播放也不行，
            # 因为播放只是把这首预载文件从暂停恢复，没有经过 `_on_play`）。
            if entry.get("__local__"):
                self._current_local = dict(entry)
            else:
                self._current_song = dict(entry)
                self._current_local = {}
            self.lbl_status.setText(f"上次播放：{name or os.path.basename(path)}")
            return True
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 预载上次播放曲失败（不影响启动）：{str(e)[:80]}")
            return False

    def play_current_queue_index(self, idx):
        """从当前列表双击/恢复播放：之后的上一首/下一首都在这张影子列表里走。"""
        lw = getattr(self, "current_queue_list", None)
        if lw is None or not (0 <= int(idx) < lw.count()):
            return False
        idx = int(idx)
        self._fav_session = True
        self._sess_source = "current"
        self._fav_index = idx
        self._fav_skip_left = max(1, lw.count())
        self._sess_keys = [self._sess_key(x) for x in self._sess_items()]
        self._fav_auto_cur = False
        lw.setCurrentRow(idx)
        self._save_current_queue()
        self._fav_play_index(idx)
        return True

    def set_current_queue_local(self, paths, index, label="本地"):
        """本地页双击：整目录替换当前列表，并播点击的那一首。"""
        entries = [{"__local__": str(p),
                    "name": os.path.basename(str(p)),
                    "duration": 0}
                   for p in (paths or []) if p]
        if not entries:
            return False
        self._fill_current_queue(entries, label, "local")
        idx = max(0, min(int(index), len(entries) - 1))
        self.current_queue_list.setCurrentRow(idx)
        return self.play_current_queue_index(idx)

    def play_local_path_now(self, path) -> bool:
        """本地页/下载完成的单曲：加入当前列表最后（已有则复用）并立即播放。"""
        path = str(path or "")
        if not path or not os.path.isfile(path):
            return False
        entry = {"__local__": path, "name": os.path.basename(path), "duration": 0}
        idx = self.upsert_current_queue_entry(entry)
        if idx < 0:
            return False
        return self.play_current_queue_index(idx)

    def append_current_queue_local(self, paths):
        """「加入当前列表」：只追加本地文件，不自动起播。"""
        lw = getattr(self, "current_queue_list", None)
        if lw is None:
            return 0
        entries, idx, label = self.current_queue_items()
        before = len(entries)
        # AUD-108：与 `_queue_entry_key` 同一口径（normcase+abspath），大小写/斜杠不同不再重复
        seen = {self._queue_entry_key(e) for e in entries if e.get("__local__")}
        for p in (paths or []):
            p = str(p or "")
            key = self._queue_entry_key({"__local__": p}) if p else ""
            if not key or key in seen:
                continue
            seen.add(key)
            entries.append({"__local__": p, "name": os.path.basename(p),
                            "duration": 0})
        added = len(entries) - before
        if added:
            self._fill_current_queue(entries, label or "本地", self._current_queue_src)
            if 0 <= idx < lw.count():
                lw.setCurrentRow(idx)
            # AUD-107：追加本地文件后同步会话快照，避免播完被误判"列表已切换"
            self._resync_queue_session()
        return added

    def open_local_paths_now(self, paths) -> int:
        """系统拖入 / 「打开方式」/ 启动参数：加入当前列表并立即播放第一首。

        与 `append_current_queue_local` 的区别只在"是否起播"：用户 2026-11-11
        第 2、3 条明确要求拖入 / 用听雪打开文件后直接播放。已在列表里的文件
        不重复添加，直接播它。
        """
        got, seen = [], set()
        for p in (paths or []):
            p = str(p or "")
            if not p or not os.path.isfile(p):
                continue
            key = self._queue_entry_key({"__local__": p})
            if key in seen:
                continue
            seen.add(key)
            got.append(p)
        if not got:
            return 0
        entries, _idx, label = self.current_queue_items()
        before = len(entries)
        have = {}
        for i, e in enumerate(entries):
            if e.get("__local__"):
                have[self._queue_entry_key(e)] = i
        start = -1
        for p in got:
            key = self._queue_entry_key({"__local__": p})
            if key in have:
                if start < 0:
                    start = have[key]
                continue
            have[key] = len(entries)
            if start < 0:
                start = len(entries)
            entries.append({"__local__": p, "name": os.path.basename(p),
                            "duration": 0})
        if len(entries) > before:
            self._fill_current_queue(entries, label or "本地", self._current_queue_src)
        if start < 0:
            return 0
        return 1 if self.play_current_queue_index(start) else 0

    def clear_current_queue(self) -> bool:
        """清空当前列表（主壳垃圾桶 / 右键「清空列表」）。

        只清列表和会话游标，**不打断正在响的这一首**；下一首起回到本地列表口径。
        """
        entries, _cur, _label = self.current_queue_items()
        if not entries:
            return False
        self._end_fav_session()
        self._fav_index = -1
        self._fill_current_queue([], "当前列表", "")
        return True

    # ------------------------------------------- 当前列表通用操作（主壳右键 / 拖拽共用）
    def _resync_queue_session(self, removed_index=None):
        """当前列表被增删后，同步会话快照与游标（AUD-107）。

        与 `reorder_current_queue` 同一口径：队列编辑只是内容变化，**不代表用户切换了
        列表**。重算 `_sess_keys` 并按"正在播那首的键"重新定位 `_fav_index`，否则
        `_sess_resync()` 会把键序列变化误判成"换列表"→ 提示"列表已切换，续播已停止"。
        `removed_index`：被移除的下标（用于**移除正在播那首**时，把游标落在删除位前一个，
        使下一首正好是原位置的下一首）。
        """
        if self._sess_source != "current" or not self._fav_session:
            return
        old_key = ""
        if 0 <= self._fav_index < len(self._sess_keys or []):
            old_key = self._sess_keys[self._fav_index]
        entries, _cur, _label = self.current_queue_items()
        keys = [self._sess_key(x) for x in entries]
        self._sess_keys = keys
        if old_key and old_key in keys:
            self._fav_index = keys.index(old_key)
            self._sync_current_queue_row(self._fav_index)
        elif removed_index is not None:
            self._fav_index = max(-1, int(removed_index) - 1)
        else:
            self._fav_index = -1

    def upsert_current_queue_entry(self, entry) -> int:
        """把一首歌加入当前列表（已在里面就复用），返回它的下标；失败 -1。"""
        entry = self._entry_of_queue_item(entry)
        if not (entry.get("__local__") or (entry.get("platform") and entry.get("id"))):
            return -1
        entries, _idx, label = self.current_queue_items()
        key = self._sess_key(entry)
        for i, e in enumerate(entries):
            if self._sess_key(e) == key:
                return i
        entries.append(entry)
        # 2026-11-23（用户）：这里只追加一行，不再每次 clear + 重建整份当前列表。
        # 列表越长，切歌时 QListWidgetItem 的创建/销毁量越大（表现为内存抖动与卡顿）。
        lw = getattr(self, "current_queue_list", None)
        if lw is None:
            self._fill_current_queue(entries, label or "当前列表",
                                     self._current_queue_src)
            self._resync_queue_session()
            return len(entries) - 1
        lw.blockSignals(True)
        try:
            name = (entry.get("name")
                    or os.path.basename(str(entry.get("__local__") or "")))
            item = QListWidgetItem(name or "未知曲目")
            item.setData(Qt.UserRole, entry)
            lw.addItem(item)
            self._current_queue_label = label or "当前列表"
        except Exception as e:  # noqa: BLE001
            write_log(f"[当前列表] 追加行失败（回退整表重建）：{str(e)[:80]}")
            self._fill_current_queue(entries, label or "当前列表",
                                     self._current_queue_src)
            self._resync_queue_session()
            return len(entries) - 1
        finally:
            lw.blockSignals(False)
        self._save_current_queue()
        # AUD-107：加入一首歌也要同步会话快照，否则播完会被误判成"列表已切换"
        self._resync_queue_session()
        try:
            self.current_queue_changed.emit(None)
        except Exception:  # noqa: BLE001
            pass
        return len(entries) - 1

    def insert_current_queue_next(self, entries) -> int:
        """「稍后播放」：插到当前播放的**下一首**；已在列表里的先摘出来再插。"""
        add = [self._entry_of_queue_item(e) for e in (entries or [])]
        add = [e for e in add
               if e.get("__local__") or (e.get("platform") and e.get("id"))]
        if not add:
            return 0
        cur_entries, cur_idx, label = self.current_queue_items()
        play_key = ""
        if 0 <= cur_idx < len(cur_entries):
            play_key = self._sess_key(cur_entries[cur_idx])
        drop = {self._sess_key(e) for e in add}
        rest = [e for e in cur_entries if self._sess_key(e) not in drop]
        at = len(rest)
        for i, e in enumerate(rest):
            if play_key and self._sess_key(e) == play_key:
                at = i + 1
                break
        self._fill_current_queue(rest[:at] + add + rest[at:],
                                 label or "当前列表", self._current_queue_src)
        new_idx = -1
        for i, e in enumerate(rest[:at] + add + rest[at:]):
            if play_key and self._sess_key(e) == play_key:
                new_idx = i
                break
        if new_idx >= 0:
            self._sync_current_queue_row(new_idx)
        # AUD-107：「稍后播放」改变了队列内容，同步会话快照
        self._resync_queue_session()
        return len(add)

    def remove_current_queue_index(self, idx) -> bool:
        entries, cur, label = self.current_queue_items()
        if not (0 <= int(idx) < len(entries)):
            return False
        entries.pop(int(idx))
        self._fill_current_queue(entries, label or "当前列表", self._current_queue_src)
        if entries:
            self._sync_current_queue_row(min(max(0, cur), len(entries) - 1))
        # AUD-107：移除后同步会话快照；若删的正是正在播那首，游标落在删除位前一个
        self._resync_queue_session(removed_index=int(idx))
        return True

    def remove_current_queue_entry(self, entry) -> bool:
        """按"键"移除当前列表条目（主壳右键用；拖拽后行号可能已过期）。"""
        key = self._sess_key(entry or {})
        if not key:
            return False
        entries, _cur, _label = self.current_queue_items()
        for i, e in enumerate(entries):
            if self._sess_key(e) == key:
                return self.remove_current_queue_index(i)
        return False

    def open_playlist_detail(self, platform, info):
        """外部入口（主页「歌单推荐」卡）：直接打开某个歌单的详情页。

        歌单页的 `_on_pl_open()` 只认 `QListWidgetItem[UserRole]`，这里按同一口径
        包一个临时条目；平台下拉同步到该平台，避免详情页顶部的作者/曲目数与
        返回后的网格对不上。
        """
        if not isinstance(info, dict) or not info.get("id"):
            return False
        pl = str(platform or info.get("platform") or self._pl_platform or "kg")
        combo = getattr(self, "combo_pl_platform", None)
        if combo is not None:
            try:
                idx = combo.findData(pl)
                if idx >= 0:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
            except Exception:  # noqa: BLE001
                pass
        self._pl_platform = pl
        if getattr(self, "_pl_view", "grid") == "songs":
            self._pl_show_grid()
        it = QListWidgetItem()
        it.setData(Qt.UserRole, dict(info))
        self._on_pl_open(it)
        return True

    def play_song(self, song):
        """外部入口（主页推荐卡/列表）直接点播一首歌。

        包一个临时 `QListWidgetItem` 走既有的 `_on_play`：`_session_of_item` 找不到
        所属列表会返回 `("", -1)`，与搜索结果同口径 → 当前列表只留这一首，之后
        上一首/下一首按主窗口循环模式走。本地条目（`__local__`）由 `_on_play`
        转给 `_on_clist_play`，播放/镜像逻辑完全复用。
        """
        if not isinstance(song, dict) or not song:
            return False
        it = QListWidgetItem()
        it.setData(Qt.UserRole, song)
        self._on_play(it)
        return True

    def play_entries_now(self, entries, label="猜你喜欢") -> bool:
        """外部入口（「随便听听」/主页「猜你喜欢」）：整单替换当前列表并播第一首。"""
        got = []
        for e in (entries or []):
            if not isinstance(e, dict):
                continue
            if not (e.get("__local__") or (e.get("platform") and e.get("id"))):
                continue
            got.append(self._entry_of_queue_item(e))
        if not got:
            return False
        self._fill_current_queue(got, label or "猜你喜欢", "current", index=0)
        return self.play_current_queue_index(0)

    def play_current_queue_entry(self, entry) -> bool:
        """按"键"播放当前列表条目（拖拽后行号可能已过期）。"""
        key = self._sess_key(entry or {})
        if not key:
            return False
        entries, _cur, _label = self.current_queue_items()
        for i, e in enumerate(entries):
            if self._sess_key(e) == key:
                return self.play_current_queue_index(i)
        return False

    def custom_lists(self) -> list:
        """自定义列表清单（主壳右键「添加到列表」子菜单用）"""
        try:
            return _clist.list_meta()
        except Exception:  # noqa: BLE001
            return []

    def reorder_current_queue(self, entries) -> bool:
        """主壳拖拽排序后回写；当前播放项按"键"跟过去。"""
        entries = [self._entry_of_queue_item(e) for e in (entries or [])]
        cur_entries, cur_idx, label = self.current_queue_items()
        play_key = ""
        if 0 <= cur_idx < len(cur_entries):
            play_key = self._sess_key(cur_entries[cur_idx])
        self._fill_current_queue(entries, label or "当前列表", self._current_queue_src)
        new_idx = -1
        for i, e in enumerate(entries):
            if play_key and self._sess_key(e) == play_key:
                new_idx = i
                break
        if new_idx >= 0:
            self._sync_current_queue_row(new_idx)
        # §8.297（用户）：拖动排序后"下一首不能播、直接停"——根因是会话快照
        # `_sess_keys` 还是排序前那份，`_sess_resync()` 把它判成"换列表了"并
        # `_end_fav_session()`；同时 `_fav_index` 也停在旧位置，下一首会算错。
        # 排序只是换顺序，正在播的歌没变：用旧快照里 `_fav_index` 那首的键跟过去。
        if self._sess_source == "current" and self._fav_session:
            _key = ""
            if 0 <= self._fav_index < len(self._sess_keys or []):
                _key = self._sess_keys[self._fav_index]
            self._sess_keys = [self._sess_key(x) for x in entries]
            if _key and _key in self._sess_keys:
                self._fav_index = self._sess_keys.index(_key)
                self._sync_current_queue_row(self._fav_index)
            elif new_idx >= 0:
                self._fav_index = new_idx
        return True

    def current_song(self):
        """主壳底部「收藏 / 下载」用：当前正在播放的歌（在线优先，其次本地）。

        本地播放时 `_current_song` 可能还留着上一首在线歌，所以单独记 `_current_local`；
        再以播放器当前源（`is_online_playing`）判断到底在放哪一类。
        """
        local = getattr(self, "_current_local", None) or {}
        try:
            player = self._transport_player()
            online = bool(player.is_online_playing()) if player is not None else False
        except Exception:  # noqa: BLE001
            online = False
        if local and not online:
            return dict(local)
        song = getattr(self, "_current_song", None) or {}
        if song:
            return dict(song)
        return dict(local) if local else None

    def is_favorite_song(self, song) -> bool:
        """这首歌是否已收藏（右键菜单文案用）。

        ⚠ 直接问收藏仓，不读 `_fav_keys` 缓存 —— 本地列表/当前列表也可能改收藏，
        缓存可能还没刷新，菜单文案就会显示反。
        """
        s = song or {}
        try:
            if s.get("__local__"):
                return _fav.has("local", s.get("__local__"))
            return _fav.has(s.get("platform") or self._last_platform, s.get("id"))
        except Exception:  # noqa: BLE001
            return False

    def toggle_favorite_song(self, song) -> bool:
        """右键「收藏这首歌 / 取消收藏」（在线、本地都支持）。返回操作后是否已收藏。"""
        song = song or {}
        key = self._fav_key_of_song(song)
        if not key:
            return False
        lit = _fav.toggle(song, "local" if song.get("__local__") else
                          (song.get("platform") or self._last_platform))
        self._fav_keys = _fav.keys()
        if lit:
            self._fav_failed.discard(key)
        self.lbl_status.setText(
            f"已收藏：{song.get('name') or ''}（收藏列表共 {_fav.count()} 首）" if lit
            else f"已取消收藏：{song.get('name') or ''}")
        self._refresh_rows_soon()
        return lit

    def add_song_to_custom_list(self, song, lid):
        """把一首歌（在线或本地）加入自定义列表；`lid == "__new__"` 时先问名字。"""
        song = song or {}
        if song.get("__local__"):
            entry = _clist.item_from_local(
                str(song.get("__local__")), str(song.get("name") or ""),
                int(song.get("duration") or 0))
        else:
            entry = _clist.item_from_online(
                song, platform=song.get("platform") or self._last_platform)
        if not (entry.get("id") or entry.get("path")):
            self.lbl_status.setText("这首歌缺少标识，无法加入列表")
            return
        if lid == "__new__":
            try:
                name = FramelessInputBox.get_text(self, "新建列表", "列表名称：")
            except Exception:  # noqa: BLE001
                return
            if not name:
                return
            lid = _clist.create(str(name).strip())
            if not lid:
                self.lbl_status.setText("新建失败：名字为空或已存在")
                return
        added, _skipped = _clist.add_items(lid, [entry])
        self._refresh_mylist_nav()
        d = _clist.get(lid) or {}
        if added:
            self.lbl_status.setText(f"已加入《{d.get('name') or ''}》")
            if self._mylist_kind == "cl" and self._clist_key == lid:
                self._load_clist(lid)
        else:
            self.lbl_status.setText(f"《{d.get('name') or ''}》里已有这首歌")

    def search_keyword_for(self, song, kind="name") -> str:
        """右键「搜索"歌名"/"歌手"」用的关键词（本地文件先从文件名猜）。"""
        song = song or {}
        title = str(song.get("name") or "")
        artist = str(song.get("artist") or "")
        if song.get("__local__"):
            try:
                cands = lxbridge.guess_title_artist(str(song.get("__local__"))) or []
                if cands:
                    title, artist = cands[0]
            except Exception:  # noqa: BLE001
                title = os.path.splitext(os.path.basename(
                    str(song.get("__local__"))))[0]
                artist = ""
        try:
            if kind == "artist":
                return lxbridge.artist_for_search(artist)
            return lxbridge.name_for_search(title)
        except Exception:  # noqa: BLE001
            return (artist or title).strip()

    def download_entry(self, song):
        """主壳右键「下载到…」：转给既有的下载链路。"""
        if song:
            self._download_song(song)

    def recache_entry(self, song):
        """主壳右键「重新缓存」：转给既有的清缓存 + 重解析链路。"""
        self._recache_by_song(song)

    def _sess_resync(self, total) -> bool:
        """会话列表与当前界面对不齐时的处理；返回 False = 会话已无法继续（已结束）。

        两类列表的"变了"含义完全不同，所以判据也不同：
          · 收藏：**条数**变了就是增删了收藏（用户在行内点心形是常态）→ 重建列表后接着续播。
            不能按"内容是否一致"判 —— 收藏增删正是它该跟随的东西。
          · 排行榜 / 歌单：只在**换榜、换分类、翻页、换歌单**时变，那是用户主动换了列表，
            本窗没法替他决定"接着放哪一首"，所以结束会话（当前这首继续放，只是不再自动续播）。
            判据是"当前列表的键序列 ≠ 会话开始那一份快照" —— 用快照而不是比条数：
            换一页之后的条数**往往还是一样多**（都 30 个歌单 / 都 100 首），比条数发现不了。
        """
        lw = self._sess_lw()
        if lw is None:
            return False
        if self._sess_source == "fav":
            if lw.count() != total:
                self._refresh_fav_list()
            return True
        cur = [self._sess_key(x) for x in self._sess_items()]
        if cur != self._sess_keys:
            write_log("[在线音乐] 列表已切换 → 结束续播会话")
            self.lbl_status.setText("列表已切换，续播已停止")
            self._end_fav_session()
            return False
        return True

    def _fav_next_index(self, cur, total):
        """按主窗口循环模式算**会话列表**的下一首下标；返回 None = **本次播放到此为止**。

        · list  列表循环 → 下一首，到末尾回到第一首；
        · none  顺序播放 → 下一首，**到末尾就停**（"顺序"的本意就是放到底为止）；
        · shuffle 随机   → 随机一首（两首以上时不与当前重复）；
        · once  单曲播放 → 停；
        · one   单曲循环 → None：这首由**引擎自己**重播（`set_online_loop(True)`），
                  本窗不该再插手，否则会变成"引擎重播 + 本窗又切下一首"。
        """
        if total <= 0:
            return None
        mode = self._loop_mode()
        if mode in ("one", "once"):
            return None
        if mode == "shuffle":
            if total == 1:
                return 0
            import random
            n = int(cur if cur is not None else 0)
            while n == int(cur if cur is not None else 0):
                n = random.randrange(total)
            return n
        nxt = int(cur or 0) + 1
        if mode == "none":
            return nxt if nxt < total else None
        return nxt % total

    def _hook_engine_online_finished(self):
        """把引擎的"在线流自然播完"接到本窗（幂等）。

        为什么需要这条通路：引擎只认识**本地播放列表**，在线流播完它只会
        `stop() + 清在线态`；"接着播收藏列表下一首"这件事只有本窗知道（列表在本窗）。
        """
        if self._engine_hooked or self.mw is None:
            return
        hooked = False
        for p in (getattr(self.mw, "players", None) or {}).values():
            fn = getattr(p, "connect_online_finished", None)
            if fn is None:
                continue
            try:
                fn(self._on_online_finished)
                hooked = True
            except Exception:  # noqa: BLE001
                pass
        self._engine_hooked = hooked

    def _on_online_finished(self):
        """在线流自然播完 → 收藏会话接着播下一首。

        为什么不用通用的 `track_finished`：那条**本地曲播完也会发**。用户从收藏列表听
        完一首后去主窗口放本地歌，本地歌播完同样会发 —— 那时若还接着播收藏，就是
        "莫名其妙跳到收藏列表"。引擎侧为此新增了只表示"在线流播完"的 `online_finished`
        （见 `core/audio_engine.py` 的 `_on_status`），判据精确。
        """
        if not self._fav_session:
            return
        if self._fo_pending is not None:
            return              # 起播校验还没结束（正在换源）→ 这不是"播完了"
        self._fav_advance()

    def _fav_advance(self):
        """会话续播一首：跳过"提前解析 3 次仍失败"的条目，最多绕列表一圈。"""
        items = self._sess_items()
        total = len(items)
        if total == 0:
            self._fav_session = False
            self._sess_source = ""
            self._fav_index = -1
            self.lbl_status.setText("列表已空，停止续播")
            return
        if not self._sess_resync(total):
            return
        idx = self._fav_next_index(self._fav_index, total)
        # 跳过失效曲目：每跳一个扣一次预算，扣完就停 —— 于是"全失效"时最多绕一圈，
        # 不会 A→B→A 地无限转（`_fav_skip_left` 在每首真的播起来后由 `_fav_on_play_ok` 重置）。
        while idx is not None and self._fav_skip_left > 0:
            it = items[idx]
            key = self._sess_key(it)
            if key and key in self._fav_failed:
                self._fav_skip_left -= 1
                write_log(f"[在线音乐] 续播跳过失效曲目：{it.get('name') or ''}"
                          f"（{it.get('platform')}:{it.get('id')}）")
                self.lbl_status.setText(f"跳过已失效的曲目：{it.get('name') or ''}")
                self._fav_index = idx
                idx = self._fav_next_index(idx, total)
                continue
            break
        if idx is None:
            self._fav_session = False
            self.lbl_status.setText("列表播放结束")
            return
        if self._fav_skip_left <= 0:
            self._fav_session = False
            self.lbl_status.setText("列表里没有还能播放的曲目了（其余都解析失败）")
            return
        self._fav_index = idx
        self._fav_play_index(idx)

    def _fav_play_index(self, idx):
        """播放会话列表第 idx 首（按列表项走 `_on_play`，复用整条取址/换源/缓存链路）"""
        lw = self._sess_lw()
        if lw is None:
            # 会话还没建立就走到这里 = 没有"列表"可播。产品路径不会这样（两个调用方
            # `_fav_advance` / `fav_transport_step` 都以"会话已建立"为前提），
            # 所以留一条日志便于定位，而不是静默什么都不做。
            write_log(f"[在线音乐] 会话列表不可用（source={self._sess_source!r}），跳过续播")
            return
        if not (0 <= int(idx) < lw.count()):
            return
        item = lw.item(int(idx))
        if item is None:
            return
        lw.setCurrentRow(int(idx))
        # §2026-11-10：当前列表是"正在走的队列"——只要它镜像的就是这个会话来源，
        # 自动续播/上一首/下一首时也要把那一行同步过去。否则退出保存的仍是旧下标，
        # 重启后选中的是错的（用户："播放时应该保存当前播放的歌曲"）。
        try:
            if self._sess_source == "current":
                self._sync_current_queue_row(int(idx))
            elif (self._sess_source and self._current_queue_src == self._sess_source
                  and self.current_queue_list is not None
                  and 0 <= int(idx) < self.current_queue_list.count()):
                self._sync_current_queue_row(int(idx))
        except Exception:  # noqa: BLE001
            pass
        role = (item.data(Qt.UserRole) or {}) if item is not None else {}
        if role.get("__local__"):
            # 2.0 M3：会话里的本地条目 —— 直接按本地文件播，不走在线取址。
            # 2026-11-10 修复卡死：这里必须按"自动续播"调用 `_on_clist_play`，
            # 否则它会把用户点播路径再走一遍（upsert → play_current_queue_index →
            # `_fav_play_index` → `_on_clist_play`…），双击本地歌直接递归卡死。
            self._fav_auto = True
            try:
                self._on_clist_play(item)
            finally:
                self._fav_auto = False
            return
        self._fav_auto = True          # 告诉 `_on_play`：这次是"自动续播"点起来的
        try:
            self._on_play(item)
        finally:
            self._fav_auto = False

    # ------------------------------------------- §2026-09-23 主窗口播放控件接手（用户第 1 条）
    #
    # 用户："点击收藏列表播放时，音乐控件应随之改变为控制收藏列表，现在控制的还是本地列表，
    # 只有手动切换列表时才会把播放控件控制权切过来。"
    #
    # 为什么需要这条：主窗口的播放控件原来**硬接线到 `engine`**，而引擎只认识本地播放列表 ——
    # 收藏是个在线会话（列表在本窗），引擎根本不知道它。所以路由判据必须由本窗给出：
    # `fav_transport_active()` = "这次播放来自本窗的某个列表"。主窗口只在它返回 True 时把
    # 四个动作（上一首/下一首/播放暂停/停止）转过来（见 `PlayerWindow._transport`）。
    #
    # §2026-09-23 第 2 轮（用户："歌单（实现后）和排行榜的播放逻辑也与收藏一样，点击激活时按
    # 播放器主窗口控件控制（当前列表）"）：这一整套**不再专属于收藏** —— 判据只看
    # `_fav_session`（在线会话是否进行中），列表是谁由 `_sess_source` 决定，
    # 所以从排行榜起播时主窗口控件同样立刻接手。`fav_` 前缀是历史命名。

    def _transport_player(self):
        """在线会话要驱动的播放器适配器（单分区实现下就一个；取不到返回 None）。"""
        try:
            zone = self._active_zone()
            if zone is None or self.mw is None:
                return None
            return (getattr(self.mw, "players", None) or {}).get(zone.zone_id)
        except Exception:  # noqa: BLE001
            return None

    def fav_transport_active(self):
        """主窗口的播放控件现在该由**在线会话**（收藏 / 排行榜）接手吗？"""
        return bool(self._fav_session) and self._sess_source != "" \
            and self._transport_player() is not None

    def fav_transport_play_pause(self):
        """会话内的播放/暂停（不重头开始播 —— 这是"暂停后继续"该有的行为）。"""
        p = self._transport_player()
        if p is None:
            return
        try:
            if p.audio_is_playing():
                p.audio_pause()
                self.lbl_status.setText("已暂停")
            else:
                p.audio_play()
                self.lbl_status.setText("继续播放")
        except Exception as e:  # noqa: BLE001
            write_log(f"[在线音乐] 收藏会话播放/暂停失败：{str(e)[:80]}")

    def fav_transport_stop(self):
        """收藏会话内的停止：停播 + **结束会话**（否则引擎再报曲终又会自己续播）。"""
        p = self._transport_player()
        if p is not None:
            try:
                p.audio_stop()
            except Exception as e:  # noqa: BLE001
                write_log(f"[在线音乐] 收藏会话停止失败：{str(e)[:80]}")
        self._end_fav_session()
        self.lbl_status.setText("已停止")

    def fav_transport_step(self, delta):
        """会话内切上/下一首（按**主窗口循环模式**走，与曲终续播同一套口径）。"""
        items = self._sess_items()
        total = len(items)
        if total == 0:
            self._end_fav_session()
            self.lbl_status.setText("列表已空")
            return
        if not self._sess_resync(total):
            return
        idx = self._fav_step_index(self._fav_index, total, delta)
        if idx is None:
            # 单曲模式（one/once）不切歌；顺序播放（none）到头也不切 —— 都是"不动"，
            # 但**不能**结束会话（用户只是按了一下，不该把播放会话也结束掉）。
            self.lbl_status.setText("当前循环模式不切歌" if self._loop_mode() in ("one", "once")
                                    else "已到列表尽头")
            return
        self._fav_index = idx
        self._fav_play_index(idx)

    def _fav_step_index(self, cur, total, delta):
        """按主窗口循环模式在收藏列表里走 `delta` 步；返回 None = 不动。

        `delta > 0` 直接复用 `_fav_next_index` —— 与**曲终续播**完全同一口径，
        避免"下一首"和"放完自动跳"两套行为。`delta < 0` 是它的镜像实现。
        """
        if total <= 0:
            return None
        if delta > 0:
            return self._fav_next_index(cur, total)
        mode = self._loop_mode()
        if mode in ("one", "once"):
            return None
        cur_n = int(cur if cur is not None else 0)
        if mode == "shuffle":
            if total == 1:
                return 0
            import random
            n = cur_n
            while n == cur_n:
                n = random.randrange(total)
            return n
        prv = cur_n - 1
        if prv < 0:
            return (total - 1) if mode == "list" else None
        return prv

    def _end_fav_session(self):
        """结束在线会话（停止 / 列表被清空 / 换榜时调用）。"""
        self._fav_session = False
        self._fav_auto_cur = False
        self._sess_source = ""

    def _fav_give_up_cur(self):
        """会话里"这一首彻底播不了" → 记成失效并接着放下一首（用户："如失效则跳过"）。

        **只在自动续播途中生效**：用户手动点的那一首失败时不跳 —— 手动点播要的是一个
        明确结果，而不是"点了 A 结果响起了 B"（此时上层已经给出"已换源 N 步仍无法播放"）。
        """
        if not self._fav_session or not self._fav_auto_cur:
            return
        if self._fav_skip_left <= 0:
            self.lbl_status.setText("列表里没有还能播放的曲目了（其余都解析失败）")
            self._fav_session = False
            return
        items = self._sess_items()
        if not (0 <= self._fav_index < len(items)):
            return
        key = self._sess_key(items[self._fav_index])
        if key:
            self._fav_failed.add(key)
            self._fav_ready.discard(key)
        self._fav_skip_left -= 1
        self._fav_advance()

    def _fav_on_play_ok(self):
        """会话里"这一首确实响了" → 清掉它的失效标记、重置跳过预算，并提前解析下一首。"""
        if not self._fav_session:
            return
        items = self._sess_items()
        if 0 <= self._fav_index < len(items):
            key = self._sess_key(items[self._fav_index])
            if key:
                self._fav_failed.discard(key)
                self._fav_ready.add(key)
        self._fav_skip_left = max(1, len(items))
        self._prefetch_next_favorite()

    def _fav_heal_duration(self, ms):
        """§2026-09-23（第 5 轮，用户第 8 条）：**给缺时长的老收藏补上时长**。

        为什么需要：`_item_from()` 一直在存 `duration`，但更早入库的条目可能是在
        "该平台搜索取不到时长"那段时间写下的（`duration=0`）—— 那种条目在收藏页永远
        显示 `--:--`。用户原话"收藏的歌曲不能显示时长，加入的时候时长信息也应保留"。
        新收藏不会缺，但老条目只能靠"再听一次"补：起播校验通过时引擎已经报出真实时长，
        顺手写回收藏并刷新那一行（不联网、不猜；拿不到就不写）。

        每个键只试一次（`_fav_dur_fixed`），不在 500ms 的 tick 里反复写盘。
        """
        if not ms or int(ms) <= 0:
            return
        song = self._current_song or {}
        key = _fav.key_for(song.get("platform"), song.get("id"))
        if not key or key in self._fav_dur_fixed:
            return
        self._fav_dur_fixed.add(key)
        try:
            if _fav.set_duration(key, int(ms)):
                self._fav_keys = _fav.keys()
                self._refresh_fav_list()
        except Exception:  # noqa: BLE001
            pass

    def _prefetch_next_favorite(self):
        """提前把"下一首"的播放地址解析好（重试 3 次），结果落进 URL 缓存。

        为什么值得做：切下一首时若还要现解析，用户会听到一段空白；提前解析后
        `resolve_url` 命中缓存 → 取址几乎瞬时（这正是用户"需能提前缓存下首歌曲链接"
        那条要求）。只取址、不预下载整首 —— 用户要的是"链接"，整首缓存另有 §项 I 那条路。
        """
        if not self._fav_session:
            return
        items = self._sess_items()
        total = len(items)
        idx = self._fav_next_index(self._fav_index, total)
        if idx is None or not (0 <= idx < total):
            return
        it = items[idx]
        if it.get("__local__"):
            return                  # 本地文件不用取址，也就没有"提前解析"这回事
        key = self._sess_key(it)
        if not key or key in self._fav_inflight or key in self._fav_ready:
            return
        # 已有整首本地缓存 → 播放走本地文件，根本不需要解析链接
        try:
            if _audio_cache.get(it.get("platform"), it.get("id")):
                self._fav_ready.add(key)
                return
        except Exception:  # noqa: BLE001
            pass
        self._fav_inflight.add(key)
        self._prefetch_token += 1
        _song = self._sess_to_song(it)
        self._prefetch_pending[self._prefetch_token] = key
        self._prefetch_songs[key] = _song          # §8.134：预取成功后顺手取歌词
        try:
            _SimpleWorker(self._prefetch_token, "prefetch",
                          platform=it.get("platform"),
                          song=_song).start()
        except Exception as e:  # noqa: BLE001
            self._fav_inflight.discard(key)
            self._prefetch_pending.pop(self._prefetch_token, None)
            write_log(f"[在线音乐] 提前解析下一首失败（起线程）：{e!r}")

    def _on_prefetch_done(self, token, result):
        """提前解析结果：成功 → 切歌时命中 URL 缓存（秒开）；失败 → 记成失效，续播时跳过。

        按 token 反查收藏键（而不是直接比 token 是否最新）：这样即使中途换了别的歌，
        这一次的结果也仍然算在它自己那一首头上，不会把失效/成功的标记张冠李戴。
        """
        key = self._prefetch_pending.pop(token, "")
        if key:
            self._fav_inflight.discard(key)
        _song = self._prefetch_songs.pop(key, None) if key else None
        if not isinstance(result, dict) or not key:
            return
        if result.get("ok"):
            self._fav_ready.add(key)
            self._fav_failed.discard(key)
            write_log(f"[在线音乐] 已提前解析下一首链接（尝试 {result.get('attempts')} 次）")
            # §8.134（用户建议①缺的那一半）：链接预取成功时**顺手把歌词也取了**。
            # 只取址的话，"声音"秒开、歌词仍要等起播后那条 `lyric_pre` —— 用户会看到
            # "先有歌、过一会儿才有词"。歌词只几 KB，跟取址同一个时机拿到最划算。
            if _song:
                self._start_lyric_prefetch(_song, result.get("url") or "")
        else:
            self._fav_failed.add(key)
            write_log(f"[在线音乐] 提前解析 {result.get('attempts')} 次仍失败，"
                      f"续播将跳过 {key}：{result.get('reason')}")

    def _on_recache_done(self, token, result):
        """§8.188：右键「重新缓存」的结果 —— 报清了多少、重新解析成不成。

        **不自动播放**（菜单里另有「播放」）：只把缓存换成新的好地址，双击即可正常播。

        AUD-116：用**独立令牌**判定是否最新一次重缓存 —— 播放令牌归 `_on_play` 的取址，
        重缓存若借用它，会把正在起播的另一首的取址结果误判成过期而丢掉。
        """
        if token != getattr(self, "_recache_token", -1):
            return                          # 过期结果（又点了别的重缓存）→ 丢弃
        if not isinstance(result, dict):
            self.lbl_status.setText("重新缓存失败：内部错误")
            return
        lead = f"已清旧缓存（直链 {int(result.get('dropped') or 0)} 条"
        if result.get("audio_removed"):
            lead += "、已缓存音频 1 份"
        lead += "）"
        _who = f"{result.get('platform')}:{result.get('id')}"
        if result.get("ok"):
            self.lbl_status.setText(f"{lead}，已重新解析到新地址 —— 双击即可播放")
            write_log(f"[在线音乐] 重新缓存成功：{_who}（清除 {result.get('dropped')} 条，"
                      f"尝试 {result.get('attempts')} 次）")
        else:
            self.lbl_status.setText(
                f"{lead}，但重新解析没拿到地址：{result.get('reason') or '未知原因'}")
            write_log(f"[在线音乐] 重新缓存后仍解析失败：{_who} —— {result.get('reason')}")

    def _recache_song(self, item):
        """§8.188（用户）：右键「重新缓存」—— 清掉这首歌的两层缓存并**强制重解析**一次。

        用户原话："防止遇到坏链接到同一首歌时，标红源后能重新正确播放。"

        只"换源"是不够的：URL 缓存里那条坏链还在，下次点播会**命中缓存**又播同一首坏的
        （`resolve_url` 默认走缓存）。所以这里：
          ① 清 `lx_url_cache`（这首歌**所有音质**的直链）—— 否则坏链还会被命中；
          ② 清 `lx_audio_cache` 的整首音频（万一坏的是缓存下来的那份文件）；
          ③ 清本会话把它记下的"失效 / 已就绪"标记（否则续播仍会跳过它）；
          ④ 重新解析一次并写回缓存（下次点播即秒开，且用的是**已排除坏源**的新地址）。
        """
        song = (item.data(Qt.UserRole) if item is not None else None) or {}
        self._recache_by_song(song)

    def _recache_by_song(self, song):
        """「重新缓存」的实体（右键菜单与主壳当前列表共用）。"""
        song = song or {}
        platform = song.get("platform") or self._last_platform
        sid = song.get("id") or ""
        if not sid:
            self.lbl_status.setText("这首歌没有 id，无法重新缓存")
            return
        try:
            key = _fav.key_for(platform, sid)
            self._fav_failed.discard(key)
            self._fav_ready.discard(key)
        except Exception:  # noqa: BLE001
            pass
        self.lbl_status.setText("重新缓存：正在清旧缓存并重新解析地址...")
        # AUD-116：独立令牌，不复用播放令牌（否则会让正在起播的另一首静默作废）
        self._recache_token = getattr(self, "_recache_token", 0) + 1
        _SimpleWorker(self._recache_token, "recache",
                      platform=platform, id=sid, song=song).start()

    def _start_lyric_prefetch(self, song, url_hint=""):
        """§8.134：续播预取下一首时，**顺手把歌词也取了**（用户建议①缺的那一半）。

        ⚠ 目标路径必须与**播放时**算出来的一致：`target_path()` 的扩展名**优先取直链后缀**，
        所以这里用"刚预取到的那条直链"当 `url_hint`（与 `_cache_after_play` 同一套算法）。
        万一直链没有可识别后缀、此刻又拿不到音质，路径可能对不上 —— 那份 .lrc 会变成
        "没人认领"，启动清理会收掉（见维护文档第 7 章第 8 条），不会污染缓存目录。
        """
        try:
            if not _audio_cache.enabled():
                return
            platform = song.get("platform") or ""
            sid = song.get("id")
            if not platform or not sid:
                return
            lk = f"lyric:{platform}:{sid}"
            if lk in self._lyric_pre_done:
                return
            dest = _audio_cache.target_path(platform, sid, "",
                                            url_hint=url_hint or "")
            lrc = _audio_cache.lyric_path_for(dest)
            if lrc and os.path.isfile(lrc) and os.path.getsize(lrc) > 0:
                self._lyric_pre_done.add(lk)
                return
            self._lyric_pre_done.add(lk)     # 与起播那条路同一个去重键（先到者写盘）
            self._lyric_token = getattr(self, "_lyric_token", 0) + 1
            _SimpleWorker(self._lyric_token, "lyric_pre", dest=dest,
                          platform=platform, id=sid,
                          title=song.get("name") or "",
                          album_id=(song.get("extra") or {}).get("album_id"),
                          artist=song.get("artist") or "",
                          duration=song.get("duration") or 0,
                          source=None).start()
            write_log(f"[在线音乐] 续播预取：顺手取歌词 {song.get('name')}")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------- 播放

    def _play_all_list(self, lw, label=""):
        """页面右上角「播放」：清空当前列表 → 整单加入 → 从第一首开始播。

        2026-11-10（用户）：所有列表播放统一走这里；单曲点播只追加那一首
        （见 `_on_play`），不再靠"点列表里的某一首顺带镜像整单"。
        """
        entries = []
        if lw is not None:
            for i in range(lw.count()):
                it = lw.item(i)
                if it is None or it.data(_ROLE_PL_ROW):
                    continue
                s = it.data(Qt.UserRole) or {}
                if s:
                    entries.append(self._entry_of_queue_item(s))
        if not entries:
            self.lbl_status.setText("这个列表还没有歌曲，稍等一下")
            return False
        self._fill_current_queue(entries, label or "当前列表", "current", index=0)
        return self.play_current_queue_index(0)

    def _on_mylist_play_all(self, *_a):
        """「我的列表」右上角播放：左边当前选中的那份列表整单播放。"""
        kind = str(getattr(self, "_mylist_kind", "fav") or "fav")
        if kind == "hist":
            return self._play_all_list(getattr(self, "history_list", None), "历史试听")
        if kind == "pl":
            d = {}
            try:
                d = _plsave.get(getattr(self, "_plsave_key", "")) or {}
            except Exception:  # noqa: BLE001
                d = {}
            return self._play_all_list(getattr(self, "plsave_list", None),
                                       str(d.get("name") or "歌单收藏"))
        if kind == "cl":
            d = {}
            try:
                d = _clist.get(getattr(self, "_clist_key", "")) or {}
            except Exception:  # noqa: BLE001
                d = {}
            return self._play_all_list(getattr(self, "clist_list", None),
                                       str(d.get("name") or "自定义列表"))
        return self._play_all_list(getattr(self, "fav_list", None), "我的收藏")

    def _on_chart_play_all(self, *_a):
        """「排行榜」右上角播放：当前榜单整单播放。"""
        return self._play_all_list(getattr(self, "chart_list", None),
                                   str(self._chart_board_name() or "排行榜"))

    def is_loading(self) -> bool:
        """是否正在等待音源地址或起播校验（主界面封面加载指示用）。

        2026-11-30（用户）：在线切歌时若直链未解析/缓存未就绪，播放会短暂停止，
        主界面原来没有任何反馈。这里只做只读查询，不改两个状态的既有生命周期。
        """
        return bool(getattr(self, "_busy_play", False)
                    or getattr(self, "_fo_pending", None) is not None)

    def _on_play(self, item, refresh=False, exclude=None, failover=False):
        """请求播放地址。refresh=True 强制跳过 URL 缓存重新解析（播放失败重试用）。

        §2026-09-19 缓存：默认走缓存（命中即秒开、不发网络请求）；命中与否由
        `_on_url_done` 读 result['fromCache'] 显示，便于区分"秒开=缓存"与"现解析"。

        §2026-09-19（项 G）failover=True：本次是"播放失败换源"再取址——
          · exclude = 已试过的音源名集合（服务端硬跳过，避免又拿回同一条链接）；
          · 不重置换源计数，只追加已试音源。
        用户主动点播（failover=False）时重置整套换源状态。
        """
        if self._busy_play:
            # AUD-113：不再静默丢弃 —— 新点播直接抢占，旧请求的结果由播放 token 校验丢弃
            self.lbl_status.setText("正在切换点播…")
        # §2026-09-23（第 4 轮）：**歌单行不是歌**（歌单行只存在于歌单页网格里，点它由
        # `_on_pl_open` 处理成"进入该歌单"）—— 双击别去播它、也别去取址。
        try:
            if item is None or item.data(_ROLE_PL_ROW):
                return
            song = item.data(Qt.UserRole)
        except RuntimeError:
            # AUD-113：抢占/换源时可能拿到已销毁的行（列表已重建或清空）→ 本次点播作废
            return
        if not song:
            return
        # §2026-11-09（用户第 6 条）：收藏/当前列表里可能混着**本地文件** ——
        # 本地条目不走在线取址，直接交给既有的本地播放分支（会话/续播逻辑一致）。
        if song.get("__local__"):
            self._on_clist_play(item)
            return
        # §2026-09-21：记下当前点播的歌——信息区要显示封面时从这里问 platform/id/album_id
        self._current_song = song
        self._current_local = {}
        if not failover:
            # 新的一次点播：清空换源会话
            self._fo_tried_src = set()
            self._fo_tried_key = set()
            self._fo_attempt = 0
            self._fo_played = 0
            self._fo_pending = None
            self._fo_arm_at = 0.0
            self._fo_started_at = time.monotonic()
        # 2026-11-10（用户）：所有单曲（双击 / 右键「播放」）只把**这一首**加入
        # 当前列表（已在里面就复用那一项，不重复、不挪位置），会话固定为「当前列表」；
        # 整单播放由各页右上角的「播放」按钮先清空并填好当前列表，再从这里播第一首。
        # 自动续播（`_fav_auto`）不走这条：会话来源/下标已由 `_fav_advance` 维护好，
        # 这里再改会把它从原列表拽到当前列表上。
        if not failover:
            if self._fav_auto:
                sess_src = self._sess_source
                sess_row = self._fav_index
            else:
                sess_row = self.upsert_current_queue_entry(self._entry_of_queue_item(song))
                sess_src = "current" if sess_row >= 0 else ""
                if sess_row < 0:
                    # 兜底：条目标识不完整（极少见）→ 当前列表只留这一首
                    self._fill_current_queue(
                        [self._entry_of_queue_item(song)], "单曲", "current")
                    if self.current_queue_list.count() > 0:
                        sess_row, sess_src = 0, "current"
                if sess_row >= 0:
                    self._sync_current_queue_row(sess_row)
        if not failover:
            # `_fav_auto`：这一首是不是"自动续播"点起来的（决定彻底失败时跳不跳下一首）
            self._fav_auto_cur = bool(self._fav_auto) and sess_row >= 0
            self._fav_session = sess_row >= 0
            self._sess_source = sess_src if sess_row >= 0 else ""
            self._fav_index = sess_row
            if self._fav_session:
                self._fav_skip_left = max(1, len(self._sess_items()))
                # 快照会话开始时的"键序列"：排行榜被换掉时靠它发现（见 `_sess_resync`）
                self._sess_keys = [self._sess_key(x) for x in self._sess_items()]
        # §2026-09-23：平台以**歌曲自带**的为准。搜索页每行已经打上了它自己的平台，
        # 收藏页更是可能混着好几个平台 —— 一律读 `self._last_platform`（"当前下拉选中"）
        # 会拿错平台去取址（搜完再切平台、播跨平台的收藏都会中招）。
        platform = song.get("platform") or self._last_platform
        quality = (song.get("qualitys") or [None])[0]
        # §项 I 本地文件缓存优先：命中则**完全不碰网络**（不受直链过期/音源限流影响）。
        # 仅在用户主动点播时走这条路；换源途中（failover）不会命中（同键，说明在播本地文件
        # 且起播失败了，需回网络换源）。
        if not failover:
            local = ""
            try:
                local = _audio_cache.get(platform, song.get("id"))
            except Exception:  # noqa: BLE001
                local = ""
            if local:
                self._pending_play_item = item
                self._busy_play = False
                if self._play_local_cached(item, song, local, platform):
                    return
        self._busy_play = True
        self._pending_play_item = item
        # 记住本次点播的 (平台, 歌曲id, 音质)：播放校验失败时按此清除缓存条目
        self._pending_song = (platform, song.get("id"), quality)
        if failover:
            n = self._fo_attempt
            self.lbl_status.setText(f"换源重试第 {n} 次（已排除 {len(self._fo_tried_src)} 个音源）...")
        else:
            self.lbl_status.setText("重新解析地址..." if refresh else "获取播放地址...")
        worker = _SimpleWorker(self._play_worker_token(), "url",
                               platform=platform,
                               id=song.get("id"),
                               name=song.get("name", ""),
                               album_id=(song.get("extra") or {}).get("album_id"),
                               quality=quality,
                               refresh=(True if failover else refresh),
                               exclude=(set(exclude) if exclude else None))
        try:
            worker.start()
        except Exception as e:  # noqa: BLE001
            # AUD-113：启动失败必须复位，否则 `_busy_play` 永久为 True，之后所有点播都被拦
            self._busy_play = False
            self._pending_play_item = None
            self.lbl_status.setText("启动取址任务失败，请重试")
            write_log(f"[在线音乐] 取址任务启动失败：{str(e)[:80]}")

    def _play_worker_token(self):
        """取地址任务 token：自增避免连续点播同 token 串台"""
        self._play_token = getattr(self, "_play_token", 0) + 1
        return self._play_token

    def _on_url_done(self, token, result):
        if token != getattr(self, "_play_token", -1):
            return          # 过期任务（用户已点了别的歌）→ 丢弃，避免串台
        # token 校验通过后才复位：过期任务不能把**新请求**的 busy 状态清掉
        self._busy_play = False
        if isinstance(result, Exception):
            # §项 H 限流优先处理：这不是音源故障，而是我们自己请求太密（服务端 429，
            # 未触达上游）。此时**必须立刻停止换源**——继续重试只会继续被限，还会把源
            # 惹得更凶。提示等待，或在「设置 → 音源管理」用「刷新音源」显式重置限流桶。
            if isinstance(result, lxbridge.RateLimitedError):
                self._fo_pending = None
                self._fo_arm_at = 0.0
                self.lbl_status.setText(
                    f"{result.friendly()}（已暂停换源；可在「设置 → 音源管理」点「刷新音源」立即重置）")
                try:
                    write_log(f"[在线音乐] 取址被限流 scope={result.scope} "
                              f"retry={result.retry_after_s}s，停止换源")
                except Exception:  # noqa: BLE001
                    pass
                return
            # §2026-09-19：解析失败（多半是全部音源都失败/超时）——给出可操作提示。
            # 只有"已经拿到过地址、但播不起来"（_fo_attempt>0）才继续换源；
            # 首次取址就直接失败的话再换源也是同样结果，只会让用户白等 6 轮，直接报错。
            # 统一走 _fo_step：它负责"还能换源→继续"与"用尽→给出终止文案"两种收尾。
            if self._fo_attempt > 0:
                self._fo_step(token, str(result))
                return
            self.lbl_status.setText(
                f"获取播放地址失败：{result}（可在「设置 → 音源管理」刷新音源后重试）")
            return
        url = result.get("url")
        item = self._pending_play_item
        title = self._last_keyword
        artist = ""
        if item is not None:
            song = item.data(Qt.UserRole)
            if song and song.get("name"):
                title = song["name"]
                artist = str(song.get("artist") or "").strip()   # §8.158：信息区要显示"文件名 - 歌手"
        # §项 I：把 (平台, 歌曲id, 请求音质) 解出来，供"起播成功后整首落盘"用
        _ps = getattr(self, "_pending_song", None) or ("", "", None)
        ps0, ps1, ps2 = _ps[0] if len(_ps) > 0 else "", _ps[1] if len(_ps) > 1 else "", \
            (_ps[2] if len(_ps) > 2 else None)
        zone = self._active_zone()
        if not url:
            # AUD-112：取址"成功"但没地址也是这条源失败，继续换源而不是提前终止。
            _via = result.get("viaSource") or ""
            if _via:
                self._fo_tried_src.add(_via)     # 排除这个源，下一步换别的
            self._fo_step(token, "取址返回空地址")
            return
        via = result.get("viaSource") or ""
        # §项 G：换源后若又拿回**同一条直链**（实测多源同链很常见），没必要再播一遍，
        # 直接把该音源排除后继续换源——这才是"重新解析还是这个音源链接"的解法。
        fkey = _url_file_key(url)
        if fkey in self._fo_tried_key:
            if via:
                self._fo_tried_src.add(via)
            # 已排除全部源/已到上限时 _fo_step 返回 False 并给出终止文案：
            # 此时**不要再把这条已知失败的链送去播放**（就是用户看到的"又播同一条、还是播不了"）。
            self._fo_step(token, f"音源「{via}」仍返回同一条直链（{fkey}）")
            return
        self._fo_tried_key.add(fkey)
        self._fo_played += 1
        if via:
            self._fo_tried_src.add(via)
        ok = False
        player = None
        if self.mw is not None and zone is not None:
            player = self.mw.players.get(zone.zone_id)
            if player is not None:
                # §8.275：先写"当前曲身份"再起播 —— `play_url()` 会同步发
                # `online_changed`，主窗此刻就会用封面上下文解析；晚写会拿到上一首。
                self._last_url = url
                self._last_title = title
                self._last_artist = artist
                ok = bool(player.play_audio_url(url, title, artist=artist))
        if ok:
            self._play_zone = zone
            # AUD-117：记下这首歌实际用的音源，封面按同源优先取（`current_cover_context` 读取）
            self._last_via = via or ""
            if item is not None:
                # §2026-09-23：行号要按 item **所在的那个列表**算（搜索结果 / 收藏页各一个）
                _lw = self._list_of(item)
                _lw.setCurrentItem(item)
            # 2026-11-17（用户）：起播后开始计时，听够 30 秒才写历史
            self._listen_begin((item.data(Qt.UserRole) if item is not None else {}) or {},
                               ps0, player)
            q = result.get("quality") or ""
            tag = "缓存" if result.get("fromCache") else "现解析"
            extra = f"，{via}" if via else ""
            if self._fo_played > 1:
                extra += f"，第{self._fo_played}条直链"
            final_label = f"播放中：{title}（{tag}{extra}，{q}）"
            # §项 G：取址成功 ≠ 真的响了，所以先给"正在起播"，校验通过再落到"播放中"
            # （旧实现直接写"播放中"，正是用户看到"显示播放中却没有声音"的来源）
            self.lbl_status.setText(f"正在起播：{title}（{tag}{extra}，{q}）…")
            self._fo_pending = {"token": token, "player": player, "url": url,
                                "t0": time.monotonic(), "label": final_label,
                                "title": title,
                                "key": (ps0, ps1, q or ps2),
                                # §项 O：供"整首缓存时顺带取歌词"用（更精准的专辑/源）
                                "album_id": ((item.data(Qt.UserRole) or {}).get("extra") or {}
                                             ).get("album_id") if item is not None else None,
                                # §项 Q：歌手也带上——跨平台兜底搜索要用（曲名+歌手才认得准）
                                "artist": ((item.data(Qt.UserRole) or {}).get("artist") or ""
                                           ) if item is not None else "",
                                # §2026-09-21：搜索结果带来的平台原生封面（刮削时优先用它）
                                "cover": ((item.data(Qt.UserRole) or {}).get("cover") or ""
                                          ) if item is not None else "",
                                # §8.134（用户）：**时长也必须带上**。歌词跨平台兜底是按
                                # "时长决胜"的（`_pick_lyric_candidate` 的第 1 键就是时长分层），
                                # 而 `_cache_after_play` 两个 worker 都读 `pend["duration"]`。
                                # 这一项以前漏了 → 恒为 0 → 所有候选都落进"时长未知"档，
                                # 时长判据**完全失效**、退化成纯曲名相似度（同名多版本必配错）。
                                "duration": ((item.data(Qt.UserRole) or {}).get("duration") or 0)
                                            if item is not None else 0,
                                "via": via,
                                "cached": False}
            self._fo_arm_at = time.monotonic() + _FO_VERIFY_S
            self._apply_loop_to_players()      # §项 M：把循环状态应用到本次播放
        else:
            # AUD-112：播放器当场拒绝起播同样是"这条直链不可用"，继续换源
            # （不删本地缓存 —— 这里放的是网络地址，缓存由 `_fo_fail_off` 负责）。
            self._fo_step(token, f"播放器拒绝起播（URL: {(url or '')[:40]}...）")

    # ------------------------------------------- 播放失败换源（§项 G）

    def _fo_in_progress(self):
        """本次点播会话是否还在换源流程中（未达步数上限、未超总时长）"""
        if self._fo_attempt >= self._fo_max:
            return False
        if (self._fo_started_at
                and (time.monotonic() - self._fo_started_at) > _FO_TOTAL_BUDGET_S):
            return False        # 墙钟兜底：步数放宽到 20 后防止整体拖太久
        return (getattr(self, "_pending_song", None) is not None
                and getattr(self, "_pending_play_item", None) is not None)

    def _fo_step(self, token, reason):
        """换一步源：清缓存 + 排除已试音源 + 重新取址。返回 True 表示已发起下一步。

        关键点（均已实测）：
          ① 多音源常返回同一条直链 → 必须按"文件指纹"去重，并把该源排除；
          ② QMediaPlayer 出错态下重设**同一 URL** 是空操作 → 服务端 exclude 让 URL 真的变；
          ③ 上限 `_fo_max` 步（默认 20，够走遍十几个源）+ 墙钟 `_FO_TOTAL_BUDGET_S` 兜底。
        """
        if token != getattr(self, "_play_token", -1):
            return False                    # 用户已点播别的歌，放弃
        if not self._fo_in_progress():
            used = time.monotonic() - (self._fo_started_at or time.monotonic())
            why = (f"已达换源上限 {self._fo_max} 步"
                   if self._fo_attempt >= self._fo_max
                   else f"已达换源总时长上限 {_FO_TOTAL_BUDGET_S:.0f}s")
            # 试尽仍失败：给出明确终止状态，不要静默停在"播放中"
            self.lbl_status.setText(
                f"已换源 {self._fo_attempt} 步仍无法播放，已停止重试（{why}，"
                f"用时 {used:.0f}s，试过 {len(self._fo_tried_src)} 个音源 / "
                f"{len(self._fo_tried_key)} 条直链）；可在「设置 → 音源管理」刷新音源后重试")
            self._fav_give_up_cur()
            return False
        # 关键：换源步数在此计入（**取址失败也算一步**）。否则"所有源都取不到地址"时
        # _fo_attempt 永不增长 → 无限重试（探针场景 2 实测到过：连续 20+ 轮 502 不收敛）。
        self._fo_attempt += 1
        ps = getattr(self, "_pending_song", None)
        if ps and ps[0] and ps[1]:
            try:
                lxbridge.invalidate_url_cache(ps[0], ps[1], ps[2])
            except Exception:  # noqa: BLE001
                pass
        self._fo_pending = None
        self._fo_arm_at = 0.0
        try:
            write_log(f"[在线音乐] 起播失败，换源重试（已试 {len(self._fo_tried_src)} 源/"
                      f"链接 {len(self._fo_tried_key)} 条）：{reason}")
        except Exception:  # noqa: BLE001
            pass
        item = self._pending_play_item
        if item is None:
            return False
        self._on_play(item, refresh=True, exclude=set(self._fo_tried_src), failover=True)
        return True

    def _fo_player_state(self, player):
        """取"在线流是否真的起播"的状态；播放器不支持时返回 None（=无法判断）。

        返回 None 时调用方**不换源**——宁可不动，也不要凭缺失信息把一条好链换掉。
        兼容两类播放器：有 online_play_state() 的（ZonePlayer，判据最全）；只有
        audio_duration()/audio_position() 的（旧实现），按"拿到时长=已取到流"判断。
        """
        if player is None:
            return None
        try:
            st = player.online_play_state()
            if isinstance(st, dict) and "dur" in st:
                return st
        except Exception:  # noqa: BLE001
            pass
        try:
            return {"dur": int(player.audio_duration() or 0),
                    "pos": int(player.audio_position() or 0),
                    "err": "", "invalid": False, "media_status": "?",
                    "playing": bool(player.audio_is_playing())}
        except Exception:  # noqa: BLE001
            return None

    def _fo_tick(self):
        """起播校验 tick（500ms）：取址成功但迟迟不响 → 判定该直链不可用并换源。"""
        pend = self._fo_pending
        if pend is None:
            return
        token, player = pend.get("token"), pend.get("player")
        if token != getattr(self, "_play_token", -1):
            self._fo_pending = None         # 已切歌
            return
        st = self._fo_player_state(player)
        if st is None:
            # 无法判断（播放器不支持该查询）→ 不换源，并把状态落到"播放中"
            self.lbl_status.setText(pend.get("label") or self.lbl_status.text())
            self._fo_pending = None
            return
        # 真的响了 → 校验通过，状态转为"播放中"，并（§项 I）开始整首落盘
        if st.get("dur", 0) > 0 or st.get("pos", 0) > 0:
            # §8.218：响了不代表是**这一版** —— 元数据时长与读到的实际时长比对，
            # 超过容差（max(5s, 5%)）就判"别的版本"并换源（与 §8.217 下载校验同一口径）。
            # 只比 dur（整首时长）：pos 在起播阶段没有参考价值。
            dur_ms = int(st.get("dur") or 0)
            expect_ms = int(pend.get("duration") or 0)
            if dur_ms > 0 and expect_ms > 0:
                tol_s = _duration_tolerance(expect_ms / 1000.0)
                if abs(dur_ms - expect_ms) > tol_s * 1000.0:
                    self._fo_fail_off(
                        pend,
                        f"时长 {_fmt_dur(dur_ms)} 与元数据 {_fmt_dur(expect_ms)} "
                        f"不符（容差 {tol_s:.0f}s，可能是别的版本）")
                    return
            self.lbl_status.setText(pend.get("label") or self.lbl_status.text())
            self._fo_pending = None
            if not pend.get("cached"):
                self._cache_after_play(pend)
            self._fav_on_play_ok()          # §2026-09-23 收藏会话：这一首确实响了
            # §2026-09-23（第 5 轮，用户第 8 条）：顺手把"老收藏缺的时长"补上
            self._fav_heal_duration(st.get("dur"))
            return
        if st.get("invalid") or st.get("err"):
            self._fo_fail_off(pend, f"媒体错误：{st.get('err') or 'InvalidMedia'}")
            return
        if time.monotonic() >= self._fo_arm_at:
            self._fo_fail_off(pend, f"{_FO_VERIFY_S:.0f}s 内未起播"
                                    f"（mediaStatus={st.get('media_status') or '?'}）")

    def _fo_fail_off(self, pend, reason):
        """起播失败收尾：本地缓存来的坏文件先删掉（否则下次又命中），再走换源"""
        if pend.get("cached"):
            key = pend.get("key") or ("", "", None)
            try:
                _audio_cache.remove(key[0], key[1])
                write_log(f"[在线音乐] 本地缓存文件起播失败，已删除并回退网络：{key[1]}")
            except Exception:  # noqa: BLE001
                pass
        self._fo_step(pend.get("token"), reason)

    # ------------------------------------------- §项 I 播放成功即整首缓存

    def _play_on(self, player, src, title, allow_local=False, artist=""):
        """兼容调用播放器：新签名带 `allow_local`（§项 I 本地缓存），旧实现只有两参。

        先按新签名调，遇到 TypeError（旧实现）再退回两参——这样既支持本地文件播放，
        又不会因为参数不匹配把 A/B 切换时的流转移打断。

        §8.158：`artist` 一并带上（信息区显示"文件名 - 歌手"）；旧实现不认这个 kwarg 时会
        走下面的 TypeError 分支，所以**必须**放在第一个调用里、且失败后能退回。
        """
        if player is None:
            return False
        try:
            return bool(player.play_audio_url(src, title, allow_local=allow_local,
                                              artist=artist))
        except TypeError:
            try:
                return bool(player.play_audio_url(src, title))
            except Exception:  # noqa: BLE001
                return False
        except Exception:  # noqa: BLE001
            return False

    def _play_local_cached(self, item, song, path, platform):
        """播放本地缓存文件（零网络）。返回 True 表示已发起（失败则回退网络解析）。

        起播仍走"在线流"语义（播完即停、曲名进 zone.online_track_title），并且仍然做
        起播校验——缓存文件也可能损坏；届时由 `_fo_fail_off` 删掉坏文件回到网络路径。
        """
        if self.mw is None:
            return False
        zone = self._active_zone()
        if zone is None:
            return False
        player = self.mw.players.get(zone.zone_id)
        if player is None:
            return False
        title = song.get("name") or ""
        artist = str(song.get("artist") or "").strip()
        # §8.275：这些"当前曲身份"必须在 `play_audio_url()` **之前**写好 ——
        # 它内部的 `online_changed` 会同步触发主窗 `track_changed → _refresh_cover`，
        # 晚写一步，封面上下文就还是上一首（"封面延后一首"的根因）。
        self._last_url = path
        self._last_title = title
        self._last_artist = artist
        self._last_via = ""            # AUD-117：本地缓存没有音源，别沿用上一首的源
        self._pending_song = (platform, song.get("id"),
                              (song.get("qualitys") or [None])[0])
        ok = self._play_on(player, path, title, allow_local=True, artist=artist)
        if not ok:
            try:
                _audio_cache.remove(platform, song.get("id"))
            except Exception:  # noqa: BLE001
                pass
            return False
        # 本地播放不经过 worker，但仍递增 token，作废任何在途的取址回调（避免串台）
        token = self._play_worker_token()
        self._busy_play = False
        self._play_zone = zone
        _lw = self._list_of(item)      # §2026-09-23：行号按 item 所在列表算（搜索/收藏）
        _lw.setCurrentItem(item)
        self._listen_begin(song, platform, player)   # 2026-11-17：听够 30s 才写历史
        self.lbl_status.setText(f"正在起播：{title}（本地缓存）…")
        self._fo_pending = {"token": token, "player": player, "url": path,
                            "t0": time.monotonic(),
                            "label": f"播放中：{title}（本地缓存，已缓存整首，不联网）",
                            "title": title, "cached": True,
                            "key": (platform, song.get("id"),
                                    (song.get("qualitys") or [None])[0]),
                            # §8.218：缓存文件同样要"是这一版"（不符则删缓存回退网络）
                            "duration": song.get("duration") or 0}
        self._fo_arm_at = time.monotonic() + _FO_VERIFY_S
        self._apply_loop_to_players()      # §项 M：把循环状态应用到本次播放
        # §项 O：这批缓存是"歌词功能之前"落的盘 → 播放时补一次歌词（只补歌词，不重下音频）
        self._ensure_cached_lyric(path, platform, song)
        # §2026-09-21：封面同理补一次（并嵌入音频标签）
        self._ensure_cached_pic(path, platform, song)
        return True

    def _cache_after_play(self, pend):
        """起播**校验通过**后，后台把整首下到缓存目录（§项 I）。

        选择"校验通过再下"而非"取到地址就下"：只有真的响过的直链才值得存整首，
        免得把一条播不了的链存成坏文件。下载静默进行，不影响当前播放。
        """
        try:
            if not _audio_cache.enabled():
                return
            key = pend.get("key") or ("", "", None)
            platform, sid, quality = key[0], key[1], (key[2] or "")
            url = pend.get("url") or ""
            if not platform or not sid:
                return
            if not url.startswith(("http://", "https://")):
                return                      # 本地文件/异常地址：无需缓存
            ck = f"{platform}:{sid}"
            if ck in self._cache_inflight:
                return
            if _audio_cache.get(platform, sid):
                return                      # 已有缓存
            dest = _audio_cache.target_path(platform, sid, quality, url_hint=url)
            self._cache_inflight.add(ck)
            self._cache_token = getattr(self, "_cache_token", 0) + 1
            self._cache_label = pend.get("label") or ""       # §8.310 状态栏追加进度的基串
            # §项 O：歌词与音频同批落盘（同一个后台线程里顺序做，不额外开线程）
            self._lyric_inflight.add(f"lyric:{ck}")
            try:
                cache_worker = _SimpleWorker(
                    self._cache_token, "cache", url=url, dest=dest,
                    platform=platform, id=sid, quality=quality,
                    title=pend.get("title") or "",
                    album_id=pend.get("album_id"),
                    artist=pend.get("artist") or "",
                    # §2026-09-21：走搜索结果带来的平台原生封面（更准，零额外请求）
                    cover=pend.get("cover") or "",
                    # §项 O：优先用"刚给出音频的那个源"取歌词（最可能有匹配歌词）
                    source=pend.get("via") or None,
                    # §2026-09-23（用户）：歌词跨平台兜底按名字搜时用**时长**决胜
                    duration=pend.get("duration") or 0)
                cache_worker.start()
            except Exception as e:  # noqa: BLE001
                # AUD-114：启动失败回滚刚加的在途标记（否则这首再也不会缓存/取词）
                self._cache_inflight.discard(ck)
                self._lyric_inflight.discard(f"lyric:{ck}")
                write_log(f"[在线音乐] 缓存任务启动失败：{str(e)[:80]}")
                return
            write_log(f"[在线音乐] 起播成功，开始后台缓存整首：{pend.get('title')}")
            # §项 P：**同时**另开一个线程单独取歌词（几 KB，不等上面那条整首下完）。
            # 用户 §2026-09-21："在线音乐没有歌词，播放在线音乐时顺手把歌词也缓存了，一般才几K"。
            # 上面那条 worker 仍会在下载完后再试一次歌词（先到者写盘，后到者按"已有"跳过），
            # 相当于免费的一次重试——网络抖动时能补上。
            ck_l = f"lyric:{ck}"
            if ck_l not in self._lyric_pre_done:
                self._lyric_pre_done.add(ck_l)
                self._lyric_token = getattr(self, "_lyric_token", 0) + 1
                try:
                    lyric_worker = _SimpleWorker(
                        self._lyric_token, "lyric_pre", dest=dest,
                        platform=platform, id=sid,
                        title=pend.get("title") or "",
                        album_id=pend.get("album_id"),
                        artist=pend.get("artist") or "",
                        duration=pend.get("duration") or 0,
                        source=pend.get("via") or None)
                    lyric_worker.start()
                except Exception as e:  # noqa: BLE001
                    # AUD-114：启动失败回滚标记，下次点播还能再试一次
                    self._lyric_pre_done.discard(ck_l)
                    self._lyric_inflight.discard(ck_l)
                    write_log(f"[在线音乐] 歌词任务启动失败：{str(e)[:80]}")
                else:
                    write_log(f"[在线音乐] 起播同时取歌词（不必等整首缓存）："
                              f"{pend.get('title')}")
        except Exception:  # noqa: BLE001
            pass

    def _ensure_cached_lyric(self, dest, platform, song):
        """§项 O：缓存音频**缺歌词**时后台补一份（播放已有缓存时调用）。

        为什么需要单独一条路：歌词缓存是后加的功能，**早先缓存的歌没有 .lrc**；直接播放
        这些缓存文件时不会再走"整首缓存"流程，歌词就永远缺席。这里只补歌词、不重下音频。
        """
        if not _audio_cache.enabled():
            return
        try:
            lrc = _audio_cache.lyric_path_for(dest)
            if lrc and os.path.isfile(lrc) and os.path.getsize(lrc) > 0:
                return                       # 已有歌词
            if not (config.download_lyric_enabled() or config.lyric_autofill_enabled()):
                return
            sid = song.get("id")
            ck = f"lyric:{platform}:{sid}"
            if ck in self._lyric_inflight:
                return
            self._lyric_inflight.add(ck)
            self._lyric_token = getattr(self, "_lyric_token", 0) + 1
            try:
                lyric_worker = _SimpleWorker(
                    self._lyric_token, "lyric", dest=dest, platform=platform,
                    id=sid, title=song.get("name") or "",
                    artist=song.get("artist") or "",
                    album_id=(song.get("extra") or {}).get("album_id"),
                    duration=song.get("duration") or 0)
                lyric_worker.start()
            except Exception as e:  # noqa: BLE001
                # AUD-114：启动失败回滚在途标记，避免这首的歌词永久不再补
                self._lyric_inflight.discard(ck)
                write_log(f"[在线音乐] 补歌词任务启动失败：{str(e)[:80]}")
        except Exception:  # noqa: BLE001
            pass

    def _ensure_cached_pic(self, dest, platform, song):
        """§2026-09-21：缓存音频**缺封面**时后台补一份并嵌入（播放已有缓存时调用）。

        与 `_ensure_cached_lyric` 同款：封面是后加的功能，早先缓存的歌没有封面；
        直接播放这些缓存文件时不会再走"整首缓存"流程，封面就永远缺席。
        这里只补封面（嵌入音频标签），不重下音频。
        """
        if not _audio_cache.enabled():
            return
        try:
            if not config.download_pic_enabled():
                return
            if not dest or not os.path.isfile(dest):
                return
            if _pic_embed.has_cover(dest):
                return                       # 音频里已有封面
            sid = song.get("id")
            ck = f"pic:{platform}:{sid}"
            if ck in self._pic_inflight:
                return
            self._pic_inflight.add(ck)
            self._pic_token = getattr(self, "_pic_token", 0) + 1
            _SimpleWorker(self._pic_token, "pic_ensure", dest=dest, platform=platform,
                          id=sid, title=song.get("name") or "",
                          album_id=(song.get("extra") or {}).get("album_id"),
                          cover=song.get("cover") or "").start()
        except Exception:  # noqa: BLE001
            pass

    def _on_pic_done(self, token, result):
        """§2026-09-21：后台刮削封面（+ 嵌入）的结果。静默，只写日志。"""
        if not isinstance(result, dict):
            # §2026-09-21 代码审查修复：worker 抛异常时发出的是**异常对象**（不是 dict），
            # 原来这里直接 return 而不撤在途标记 → `_pic_inflight` 里那个
            # `pic:{platform}:{id}` 永久保留，该曲**到重启前再也不会补封面**
            # （`_ensure_cached_pic` 每次都提前 return）。这里与 `_on_cache_done`
            # 保持一致：整表清掉（代价只是"可能多试一次"，远好于"再也不试"）。
            self._pic_inflight.clear()
            write_log(f"[在线音乐] 封面任务异常（已清在途标记，可重试）：{str(result)[:120]}")
            return
        try:
            self._pic_inflight.discard(
                f"pic:{result.get('platform') or ''}:{result.get('id') or ''}")
            if result.get("ok"):
                write_log(f"[在线音乐] 封面已缓存：{result.get('title')}"
                          + ("（并已嵌入音频标签）"
                             if (result.get("embedded") or result.get("pic_embedded"))
                             else ""))
        except Exception:  # noqa: BLE001
            pass

    def current_cover_context(self):
        """§2026-09-21（用户第 2 条）：当前在线曲的封面上下文。

        信息区要显示封面时从这里问：本地缓存路径（先读它的嵌入封面，最快）+
        platform/id/album_id/artist/cover（联网取平台原生封面用）。
        """
        try:
            song = getattr(self, "_current_song", None) or {}
            key = getattr(self, "_pending_song", None) or ("", "", None)
            # §8.275：`_current_song` 在 `_on_play()` 一进来就更新，而
            # `_pending_song`/`_last_title` 要等取址/本地缓存分支才写。封面刷新是由
            # `play_url()` 里的 `online_changed` 同步触发的 —— 那时后者还是**上一首**，
            # 若以它为准就会拿到上一首的 platform/id/标题，表现成"封面延后一首"。
            # 所以这里一律以 `_current_song` 为主，`_pending_song` 只作兜底。
            platform = str(song.get("platform") or key[0] or "")
            sid = str(song.get("id") or key[1] or "")
            url = getattr(self, "_last_url", "") or ""
            dest = ""
            if platform and sid:
                dest = _audio_cache.target_path(
                    platform, sid, (key[2] if len(key) > 2 else "") or "", url_hint=url) or ""
            return {"path": dest if dest and os.path.isfile(dest) else "",
                    "platform": platform, "id": sid,
                    "title": song.get("name") or getattr(self, "_last_title", "") or "",
                    "artist": song.get("artist") or "",
                    "album_id": (song.get("extra") or {}).get("album_id"),
                    "album": song.get("album") or (song.get("extra") or {}).get("album") or "",
                    "cover": song.get("cover") or "",
                    "source": getattr(self, "_last_via", "") or ""}
        except Exception:  # noqa: BLE001
            return {}

    def current_cache_target(self):
        """§2026-09-21：当前在线播放这首歌的**缓存文件目标路径**（歌词要写在它旁边）。

        为什么由本窗口提供：缓存文件名是按 `platform/id/音质 + 直链指纹` 生成的
        （`lx_audio_cache.target_path`），只有这里同时握着 platform/id/音质/直链这四样；
        应用层（`main.open_lyric_search`）拿不到，所以从这里问。

        返回 `(路径, platform, id, 曲名)`；拿不到就全空串。
        """
        try:
            key = getattr(self, "_pending_song", None) or ("", "", None)
            platform, sid = key[0] or "", key[1] or ""
            quality = (key[2] if len(key) > 2 else "") or ""
            url = getattr(self, "_last_url", "") or ""
            title = getattr(self, "_last_title", "") or ""
            if not platform or not sid:
                return "", "", "", ""
            dest = _audio_cache.target_path(platform, sid, quality, url_hint=url)
            return (dest or ""), platform, sid, title
        except Exception:  # noqa: BLE001
            return "", "", "", ""

    def _on_lyric_done(self, token, result):
        """§项 O/P：后台取歌词的结果。

        §项 P 起这里不只写日志，还要做两件事（否则歌词存了也"看不见"）：
          1. 把"曲名 → 歌词文件"登记进缓存索引 —— 在线远端直链播放时，信息区是按
             **曲名**反查歌词的（拿不到本地音频路径），而音频可能还没缓存完；
          2. 发 `lyric_cached` → 由应用层刷新信息区字幕，**当场显示**，不必等切歌。
        """
        if not isinstance(result, dict):
            # AUD-114：worker 异常（非 dict）也要清在途标记，否则这首歌词永远不再自动获取
            self._lyric_inflight.clear()
            write_log(f"[在线音乐] 歌词任务异常（已清在途标记）：{str(result)[:120]}")
            return
        ck = f"lyric:{result.get('platform') or ''}:{result.get('id') or ''}"
        self._lyric_inflight.discard(ck)
        try:
            if result.get("ok"):
                # ① 登记（曲名反查的兜底表；音频还没缓存也能命中）
                try:
                    _audio_cache.put_lyric(result.get("platform") or "",
                                           result.get("id") or "",
                                           result.get("title") or "",
                                           result.get("path") or "")
                except Exception:  # noqa: BLE001
                    pass
                write_log(f"[在线音乐] 已缓存歌词：{result.get('title')}"
                          f"（{os.path.basename(result.get('path') or '')}）")
                # ② 立刻刷新字幕
                try:
                    self.lyric_cached.emit(result.get("title") or "")
                except Exception:  # noqa: BLE001
                    pass
                # ③ §歌词纠错：**第一遍**歌词刚到手 → 判断值不值得后台再全量扫一遍。
                #    只在"真的取了一次词"（非 skipped）时考虑；"已有歌词"那条路不是第一遍。
                if not result.get("skipped"):
                    self._note_lyric_got(result)
                    self._maybe_start_lyric_verify(result)
            elif not result.get("skipped"):
                write_log(f"[在线音乐] 缓存歌词未成功（不影响播放）："
                          f"{result.get('title')}：{result.get('reason')}")
                # 真失败（不是"已有/未启用"）→ 允许下次点播再试一次，别把这首永久判死
                self._lyric_pre_done.discard(ck)
        except Exception:  # noqa: BLE001
            pass

    def _note_lyric_got(self, result):
        """§歌词纠错：记下"这条歌词刚拿到的时刻"（`_LYRIC_VERIFY_WINDOW_S` 时间窗用）。

        键与 `_lyric_search_cache` 的 `song_key` 同口径（`normcase(abspath(dest))`）——
        `main._lyric_song_key()` 对在线曲用的就是这个（歌词落地路径），两边必须一致，
        否则"人工挑过"的护栏会认不出来。
        """
        try:
            dest = result.get("dest") or ""
            if not dest:
                return
            key = os.path.normcase(os.path.abspath(dest))
            if len(self._lyric_got_at) > 200:      # 别让它无限涨（每首一条）
                self._lyric_got_at.clear()
            self._lyric_got_at[key] = time.monotonic()
        except Exception:  # noqa: BLE001
            pass

    def _maybe_start_lyric_verify(self, result):
        """§歌词纠错：判断"这一遍值不值得再全量扫一遍"，值得才起（串行 + 时间窗 + 每首一次）。

        **串行用"排队"而不是"跳过"**，理由：一次全量取词要几秒，而用户连着切歌时"待纠错"
        的歌常会互相重叠；直接跳过会让"这首歌本可以纠错"永远错过（`_lyric_verify_done`
        已把它判死）。所以留**一个待办位**接住它，等当前那个跑完再放出来（后来者顶掉前者 ——
        都是"刚起播"的歌，最新那首最可能还在播）。时间窗在**放行时还会复查一次**，
        所以排队也不会拖到"播到一半才换词"。
        """
        if not _lyric_verify_enabled():
            return
        try:
            dest = result.get("dest") or ""
            path = result.get("path") or ""
            title = result.get("title") or ""
            if not dest or not path or not title:
                return
            song_key = os.path.normcase(os.path.abspath(dest))
            if song_key in self._lyric_verify_done:
                return                       # 这首已经纠错过（每首只跑一次）
            got_at = self._lyric_got_at.get(song_key) or 0.0
            if got_at and (time.monotonic() - got_at) > _LYRIC_VERIFY_WINDOW_S:
                write_log(f"[歌词纠错] 已超过 {int(_LYRIC_VERIFY_WINDOW_S)}s 才轮到，"
                          f"跳过（不打扰正在听的这首）：{title}")
                return
            worth, why = _should_verify_lyric(result)
            if not worth:
                write_log(f"[歌词纠错] 第一遍已足够好，不纠错（{why}）：{title}")
                return
            payload = {"dest": dest, "path": path, "title": title,
                       "platform": result.get("platform") or "",
                       "id": result.get("id") or "",
                       "artist": result.get("artist") or "",
                       "duration": int(result.get("duration") or 0),
                       "song_key": song_key,
                       "old_score": (result.get("matched") or {}).get("score") or 0.0,
                       "reason": why}
            if self._lyric_verify_inflight:
                self._lyric_verify_pending = payload     # 串行：排队等前一个跑完
                write_log(f"[歌词纠错] 已有任务在跑，排队等待（原因：{why}）：{title}")
                return
            self._start_lyric_verify(payload, why)
        except Exception as e:  # noqa: BLE001
            write_log(f"[歌词纠错] 触发判断异常（忽略）：{str(e)[:80]}")

    def _start_lyric_verify(self, payload, why=""):
        """起「第二遍全量纠错」worker。**调用方保证**此刻没有在跑的（串行）。"""
        key = payload.get("song_key") or ""
        self._lyric_verify_inflight.add(key)
        self._lyric_verify_done.add(key)       # 立刻登记，防"跑的过程中"被重复排队
        self._lyric_verify_token = getattr(self, "_lyric_verify_token", 0) + 1
        try:
            _SimpleWorker(self._lyric_verify_token, "lyric_verify", **payload).start()
        except Exception as e:  # noqa: BLE001
            # AUD-114：启动失败回滚标记，否则歌词纠错会一直挂着 pending 不再启动
            self._lyric_verify_inflight.discard(key)
            self._lyric_verify_done.discard(key)
            write_log(f"[歌词纠错] 任务启动失败（已回滚标记）：{str(e)[:80]}")
            return
        write_log(f"[歌词纠错] 开始第二遍全量复核（原因：{why}）：{payload.get('title')}")

    def _drain_lyric_verify_pending(self):
        """放行排队中的那一首（若有）；**放之前复查时间窗**（排太久就不打扰了）。"""
        try:
            nxt = self._lyric_verify_pending
            self._lyric_verify_pending = None
            if not nxt:
                return
            key = nxt.get("song_key") or ""
            got_at = self._lyric_got_at.get(key) or 0.0
            if got_at and (time.monotonic() - got_at) > _LYRIC_VERIFY_WINDOW_S:
                write_log(f"[歌词纠错] 排队期间已超过 {int(_LYRIC_VERIFY_WINDOW_S)}s，"
                          f"放弃：{nxt.get('title')}")
                return
            self._start_lyric_verify(nxt, nxt.get("reason") or "排队")
        except Exception as e:  # noqa: BLE001
            write_log(f"[歌词纠错] 放行排队任务异常：{str(e)[:80]}")

    def _on_lyric_verify_done(self, token, result):
        """§歌词纠错 worker 的结果（静默）：替换成功则刷新两窗，最后放行队列里的下一首。"""
        try:
            if isinstance(result, dict):
                key = result.get("song_key") or ""
                self._lyric_verify_inflight.discard(key)
                title = result.get("title") or ""
                if result.get("replaced"):
                    # 索引更新（按曲名反查要拿新记录）+ 刷新两个窗口（复用现成链路）
                    try:
                        _audio_cache.put_lyric(result.get("platform") or "",
                                               result.get("id") or "", title,
                                               result.get("path") or "")
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        self.lyric_cached.emit(title)
                    except Exception:  # noqa: BLE001
                        pass
                    write_log(f"[歌词纠错] 已替换为更全的版本并刷新：{title}"
                              f"（{result.get('reason') or '明显更好'}）")
                else:
                    write_log(f"[歌词纠错] 保留原版：{title}：{result.get('reason')}")
            else:
                self._lyric_verify_inflight.clear()
                write_log(f"[歌词纠错] 任务异常（已清在途标记）：{str(result)[:120]}")
        except Exception as e:  # noqa: BLE001
            write_log(f"[歌词纠错] 结果处理异常：{str(e)[:80]}")
        finally:
            self._drain_lyric_verify_pending()

    def switch_to_cached_at(self, target_ms) -> bool:
        """2026-11-17（用户）：手动拖进度条时，若整首缓存已在本地 → 切缓存文件再 seek。

        平时不切（缓存完成那一刻切会把刚起播的歌拉回 0，听感是"重头播放"）；
        只在用户主动调进度时切，这时切源本来就是一次跳转，可接受，而且之后
        拖任意位置都能秒 seek。返回 True 表示这次 seek 已被接管。
        """
        try:
            if self._fo_pending is not None:
                return False                    # 起播校验/换源中，不搅局
            ps = getattr(self, "_pending_song", None) or ("", "", None)
            plat = str(ps[0] if len(ps) > 0 else "")
            sid = str(ps[1] if len(ps) > 1 else "")
            if not plat or not sid:
                return False
            cur = getattr(self, "_current_song", None) or {}
            if cur and (str(cur.get("platform") or "") != plat
                        or str(cur.get("id") or "") != sid):
                return False                    # 记录的歌不是当前这首，别切错
            path = ""
            try:
                path = _audio_cache.get(plat, sid) or ""
            except Exception:  # noqa: BLE001
                path = ""
            if not path or not os.path.isfile(path):
                return False
            zone = getattr(self, "_play_zone", None)
            if zone is None or self.mw is None:
                return False
            player = self.mw.players.get(zone.zone_id)
            if player is None or not player.is_online_playing():
                return False                    # 已经在放本地 / 没在放，都不用切
            last = str(getattr(self, "_last_url", "") or "")
            if last and os.path.normcase(os.path.abspath(last)) == \
                    os.path.normcase(os.path.abspath(path)):
                return False
            st = self._fo_player_state(player) or {}
            was_playing = bool(st.get("playing", True))
            pos = max(0, int(target_ms or 0))
            title = str(cur.get("name") or self._last_title or "")
            artist = str(cur.get("artist") or self._last_artist or "")
            prev_url = str(getattr(self, "_last_url", "") or "")
            self._last_url = path                # 先写身份，再起播（封面/进度口径一致）
            if not self._play_on(player, path, title, allow_local=True, artist=artist):
                # AUD-115：起播失败不能把 `_last_url` 继续指向坏缓存，否则下一次
                # 拖动会被 `last == path` 提前挡掉，永远不自愈。
                self._last_url = prev_url
                return False
            # AUD-115：手动切缓存也要有起播校验 —— 坏缓存会"静音继续走位置"。
            # 失败时 `_fo_fail_off` 删掉坏文件并回退网络重解析。
            ps2 = ps[2] if len(ps) > 2 else None
            if getattr(self, "_pending_play_item", None) is not None:
                self._fo_pending = {"token": getattr(self, "_play_token", -1),
                                    "player": player, "url": path,
                                    "t0": time.monotonic(),
                                    "label": f"播放中：{title}（本地缓存）",
                                    "title": title, "cached": True,
                                    "key": (plat, sid, ps2),
                                    "duration": cur.get("duration") or 0}
                self._fo_arm_at = time.monotonic() + _FO_VERIFY_S
            # 先暂停等 250ms 再 seek，避免用户听到缓存文件从头开始的 0.25 秒。
            # 恢复播放放在 `_seek_local_after_switch` 的 finally 里，seek 失败也必须恢复。
            self._call_player(player, ("audio_pause", "pause"))
            self._play_zone = zone
            self._apply_loop_to_players()
            QTimer.singleShot(250, lambda: self._seek_local_after_switch(
                player, pos, was_playing))
            write_log(f"[在线音乐] 手动调整进度 → 切本地缓存播放（{pos / 1000.0:.1f}s）")
            return True
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _call_player(player, names, *args) -> bool:
        """兼容不同播放器封装：依次试 `seek/seek_audio`、`audio_play/play` 等。"""
        for name in names:
            fn = getattr(player, name, None)
            if not callable(fn):
                continue
            try:
                fn(*args)
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    @classmethod
    def _seek_local_after_switch(cls, player, pos, was_playing):
        try:
            cls._call_player(player, ("seek", "seek_audio", "set_position",
                                      "setPosition"), int(pos))
        finally:
            if was_playing:
                cls._call_player(player, ("audio_play", "play", "resume"))

    def _on_cache_done(self, token, result):
        """§项 I 后台缓存结果：成功登记索引；失败只写日志（不打扰用户、不影响播放）"""
        if not isinstance(result, dict):
            self._cache_inflight.clear()
            return
        ck = f"{result.get('platform') or ''}:{result.get('id') or ''}"
        self._cache_inflight.discard(ck)
        # §项 O：歌词是在同一个 worker 里紧跟音频做的，所以这里一并撤掉在途标记
        ly = result.get("lyric") or {}
        self._lyric_inflight.discard(f"lyric:{ck}")
        if not result.get("ok"):
            try:
                write_log(f"[在线音乐] 本地缓存失败（不影响播放）："
                          f"{result.get('title')}：{result.get('error')}")
            except Exception:  # noqa: BLE001
                pass
            if token == getattr(self, "_cache_token", -1):
                self._cache_note("缓存失败（下次播放自动重试）")
            return
        try:
            ok_put = _audio_cache.put(result.get("platform") or "", result.get("id") or "",
                                      result.get("dest") or "",
                                      quality=result.get("quality") or "",
                                      title=result.get("title") or "",
                                      lyric=(ly.get("path") or "") if isinstance(ly, dict) else "")
            if ok_put:
                mb = int(result.get("bytes") or 0) / 1024.0 / 1024.0
                write_log(f"[在线音乐] 已缓存整首：{result.get('title')}（{mb:.1f}MB）"
                          f"{self._cache_lyric_note(ly)} → 下次点播零网络秒播")
        except Exception:  # noqa: BLE001
            pass
        if token == getattr(self, "_cache_token", -1):
            self._cache_note("缓存完成")
            # 2026-11-17（用户）：**不再在全曲缓存完成时切本地源**。
            # 实测整首下完往往就在起播 1 秒内，切源会把正在播的歌拉回 0 再 seek，
            # 听感就是"播放不到 1 秒又从头开始"。缓存留给下次点播零网络秒播即可。

    def _cache_note(self, note):
        """§8.310：在状态栏原文案后追加一句缓存状态；换过歌（文案已变）就不动。"""
        label = getattr(self, "_cache_label", "") or ""
        if not label:
            return
        try:
            cur = self.lbl_status.text() or ""
            # 只覆盖"仍是这首歌的播放中/缓存中"文案，别把报错、换源提示盖掉
            if not (cur.startswith(label) or cur.startswith("播放中")
                    or "缓存中" in cur):
                return
            self.lbl_status.setText(f"{label}，{note}")
        except Exception:  # noqa: BLE001
            pass

    def _on_cache_progress(self, token, done, total):
        """§8.310：整首缓存进度 → 状态栏追加"缓存中 42%（8.6/20.4MB）…"。"""
        if token != getattr(self, "_cache_token", -1):
            return                          # 已经换歌/换批，旧进度不显示
        label = getattr(self, "_cache_label", "") or ""
        if not label:
            return
        mb = float(done or 0) / 1048576.0
        try:
            if int(total or 0) > 0:
                pct = max(0, min(100, int(round(float(done) * 100.0 / float(total)))))
                note = (f"缓存中 {pct}%（{mb:.1f}/{float(total) / 1048576.0:.1f}MB）…")
            else:
                note = f"缓存中 {mb:.1f}MB…"
            self.lbl_status.setText(f"{label}，{note}")
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _cache_lyric_note(ly) -> str:
        """缓存日志里的歌词后缀：成功写文件名；**跳过（未启用/已有）不打扰**；失败才说原因"""
        if not isinstance(ly, dict) or not ly:
            return ""
        if ly.get("ok"):
            p = ly.get("path") or ""
            return f"，含歌词 {os.path.basename(p)}" if p else "，含歌词"
        if ly.get("skipped"):
            return ""                      # 已有歌词 / 未启用歌词下载：日志不必提
        return f"，歌词未取到（{ly.get('reason') or '未知'}）"

    # ------------------------------------------- §项 M 循环 / 静音 / 音量

    def _apply_loop_to_players(self):
        """把循环状态下发到相关分区播放器（决定在线流播完时是重播还是停止）

        §2026-09-23：这里现在只有一种语义 ——
          · **收藏列表会话**：跟随**主窗口的循环模式**。只有"单曲循环"需要引擎自己重播，
            其余模式（列表/顺序/随机/单曲播放）都由本窗在曲终时决定下一首
            （见 `_on_online_finished` → `_fav_advance`），所以只有 one 才开引擎的重播，
            否则会变成"引擎重播同一首 + 本窗又切下一首"两个动作打架。
          · 其余情况（搜索结果点播）：**播完停止**（窗内循环开关已随控件删除）。
        """
        if self.mw is None:
            return
        if self._fav_session:
            on = (self._loop_mode() == "one")
        else:
            on = False
        zids = set()
        for z in (self._play_zone, self._active_zone()):
            if z is not None:
                zids.add(z.zone_id)
        for zid in zids:
            p = self.mw.players.get(zid)
            fn = getattr(p, "set_online_loop", None)
            if fn is not None:
                try:
                    fn(on)
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------- 播放控件

    def _on_pause(self):
        zone = self._play_zone or self._active_zone()
        if zone is not None and self.mw is not None:
            player = self.mw.players.get(zone.zone_id)
            if player is not None:
                player.audio_pause()
        self.lbl_status.setText("已暂停")

    def _on_stop(self):
        zone = self._play_zone or self._active_zone()
        if zone is not None and self.mw is not None:
            player = self.mw.players.get(zone.zone_id)
            if player is not None:
                player.audio_stop()
        self._play_zone = None
        # §2026-09-23：停止 = 结束收藏会话（否则"停止"之后一旦引擎报曲终，又会自己续播）
        self._end_fav_session()
        # §项 G：停止 = 结束本次点播会话，清掉换源/起播校验状态（避免影响下次点播）
        self._fo_pending = None
        self._fo_arm_at = 0.0
        self._fo_tried_src = set()
        self._fo_tried_key = set()
        self._fo_attempt = 0
        self._fo_played = 0
        # AUD-120：停止必须作废在途取址 —— 否则慢源/网络差时地址回来后仍会起播。
        try:
            self._play_worker_token()       # 自增 token，旧 worker 的结果一律丢弃
        except Exception:  # noqa: BLE001
            pass
        self._busy_play = False
        self._pending_play_item = None
        self._pending_song = None
        self.lbl_status.setText("已停止")

    # ----------------------------------------------- 进度条 / 悬浮时间（已随控件删除）
    # §2026-09-20：进度条、`_on_seek_start/_on_seek_release`、`_hover_time_fmt` 都已删除
    # （用户要求去掉与主窗口重复的播放控件）。拖进度条那件事现在由主窗口的进度条承担，
    # 两者本来就是同一个引擎（`mw.players[zone]`）。

    def _refresh_playback(self):
        """周期刷新：播放目标、A/B 按钮高亮（+ 本地播放控件，如果界面上还有的话）

        §2026-09-20：界面上那套"播放/暂停 + 进度条 + 时间"控件已按用户要求删除
        （与主窗口重复）。本方法仍然每 500ms 跑（它还负责"播放到：X"提示与分区按钮高亮），
        所以下面所有对已删控件的访问一律走 `getattr` 守卫 —— 有控件就刷新、没有就只做提示。
        """
        self._sync_zone_btns()
        # 目标分区变化时刷新提示（前置：无在线流播放时也需跟随激活/选定分区）
        act = self._active_zone()
        if act is not None and self.lbl_target.text() != f"播放到：{act.zone_id}｜{act.display_name}":
            self.lbl_target.setText(f"播放到：{act.zone_id}｜{act.display_name}")

        btn_play = getattr(self, "btn_play", None)
        slider = getattr(self, "slider", None)
        lbl_time = getattr(self, "lbl_time", None)
        if btn_play is None and slider is None and lbl_time is None:
            return                       # 本地播放控件已全部移除 → 没有要刷的
        variant = "white" if self.dark else "black"
        # §2026-11-12：走 config.icon_path()（打包版为 icons.rcc 单文件资源）
        play_icon = config.icon_path(f"play_{variant}.png", "music_icon")
        pause_icon = config.icon_path(f"pause_{variant}.png", "music_icon")
        zone = self._play_zone
        if zone is None or self.mw is None:
            if btn_play is not None:
                btn_play.setIcon(QIcon(play_icon))
            if slider is not None:
                slider.setValue(0)
            if lbl_time is not None:
                lbl_time.setText("00:00 / 00:00")
            return
        player = self.mw.players.get(zone.zone_id)
        if player is None:
            return
        try:
            playing = bool(player.audio_is_playing())
            dur = int(player.audio_duration() or 0)
            pos = int(player.audio_position() or 0)
        except Exception:
            playing, dur, pos = False, 0, 0
        if btn_play is not None:
            btn_play.setIcon(QIcon(pause_icon if playing else play_icon))
        if slider is not None and lbl_time is not None:
            if dur > 0:
                if not self._seek_drag:
                    slider.setValue(max(0, min(1000, int(pos / dur * 1000))))
                lbl_time.setText(f"{_fmt_ms(pos)} / {_fmt_ms(dur)}")
            else:
                slider.setValue(0)
                lbl_time.setText("00:00 / 00:00")

    # ------------------------------------------------------------- 右键菜单

    def _on_context_menu(self, pos):
        """右键：播放 / 暂停 / 停止 / 搜索"歌名" / 搜索"作者" / 下载到... / 加入 A/B 列表

        §项 P："搜索"歌名"/"作者""把该项的歌名（去掉括号及内容）与歌手（多歌手取第一位、
        过长截断）**填进搜索栏并立即搜索**。关键词直接写在菜单文案里（`搜索"爱情主演"`），
        这样用户一眼能看出搜的是什么、不满意就改搜索框再搜。

        §2026-09-23：本菜单现在**两个列表共用**（搜索结果 / 收藏页），所以列表对象取
        `sender()` 而不是写死 `self.list` —— 否则在收藏页右键会拿到搜索结果里同坐标的
        那一行（两个列表内容、行高都不一样，张冠李戴）。同时补上「收藏 / 取消收藏」。
        """
        lw = self.sender()
        if not isinstance(lw, QListWidget):
            lw = self.list
        item = lw.itemAt(pos)
        if item is not None and item.data(_ROLE_PL_ROW):
            # §2026-09-23（第 4 轮）：**歌单行**没有"播放/收藏/下载"这些歌的动作
            # —— 右键只给一个"打开该歌单"。（菜单样式跟着本窗的 `menu_qss` 走，见 `_apply_theme`）
            m = QMenu(self)
            act = m.addAction("打开该歌单")
            if m.exec(lw.mapToGlobal(pos)) is act:
                self._on_pl_open(item)
            return
        menu = QMenu(self)
        action = None
        if item is None:
            act_pause = menu.addAction("暂停")
            act_stop = menu.addAction("停止")
            action = menu.exec(lw.mapToGlobal(pos))
            if action is act_pause:
                self._on_pause()
            elif action is act_stop:
                self._on_stop()
            return
        lw.setCurrentItem(item)
        song = item.data(Qt.UserRole) or {}
        is_local = bool(song.get("__local__"))
        act_play = menu.addAction("播放")
        act_next = menu.addAction("稍后播放")
        # §项 P：按歌名/歌手搜索（关键词为空则不显示该项，避免点了没反应）
        kw_name = self.search_keyword_for(song, "name")
        kw_artist = self.search_keyword_for(song, "artist")
        act_s_name = act_s_artist = None
        if kw_name or kw_artist:
            menu.addSeparator()
        if kw_name:
            act_s_name = menu.addAction(f'搜索“{kw_name}”')
            act_s_name.setToolTip("按歌名搜索（已去掉括号及里面的内容；不满意可改搜索框再搜）")
        if kw_artist and kw_artist != kw_name:
            act_s_artist = menu.addAction(f'搜索“{kw_artist}”')
            act_s_artist.setToolTip("按歌手搜索（多歌手只取第一位，过长会截断）")
        act_dl = act_recache = None
        if not is_local:
            menu.addSeparator()
            act_dl = menu.addAction("下载到...")
            act_recache = menu.addAction("重新缓存")
            act_recache.setToolTip(
                "清掉这首歌的直链缓存与已缓存音频，并重新解析一次地址。\n"
                "用于：某首歌每次都播到坏的同一首（源已被标红）—— 重缓存后双击即可正常播放。")
        _fk = self._fav_key_of_song(song)
        act_fav = None
        if _fk:
            menu.addSeparator()
            act_fav = menu.addAction("取消收藏" if _fk in self._fav_keys else "收藏这首歌")
        menu.addSeparator()
        sub = menu.addMenu("添加到列表")
        clist_acts = {}
        for _lst in _clist.list_meta():
            _a = sub.addAction(_lst["name"])
            clist_acts[_a] = _lst["id"]
        if clist_acts:
            sub.addSeparator()
        _a_new = sub.addAction("＋ 新建列表…")
        clist_acts[_a_new] = "__new__"
        act_remove = None
        if lw is getattr(self, "current_queue_list", None):
            menu.addSeparator()
            act_remove = menu.addAction("移除")
        action = menu.exec(lw.mapToGlobal(pos))
        if action is None:
            return
        if action in clist_acts:
            self.add_song_to_custom_list(song, clist_acts[action])
        elif action is act_play:
            self._on_play(item)
        elif action is act_next:
            self.insert_current_queue_next([self._entry_of_queue_item(song)])
        elif action is act_s_name:
            self.search_with_keyword(kw_name)
        elif action is act_s_artist:
            self.search_with_keyword(kw_artist)
        elif action is act_dl:
            self._download_song(song)
        elif action is act_recache:
            self._recache_by_song(song)
        elif action is act_fav:
            self._toggle_favorite_item(item)
        elif action is act_remove:
            self.remove_current_queue_index(lw.row(item))

    def search_with_keyword(self, keyword):
        """把关键词填进搜索栏并立即搜索（§项 P）。

        填入后**光标停在末尾**，方便直接补字/改字重搜（用户："不满意可修改"）；空词只提示、
        不发请求。关键词就是搜索框里的原文（§2026-11-09 起不再追加「伴奏」），
        状态行会显示实际用的关键词，不会出现"以为搜的是 A、其实是 B"。

        §2026-09-21（用户）：本地列表右键的"在在线音乐中搜索「…」"也走这里 ——
        所以是**对外入口**（不再叫 `_search_with_keyword`），组合根先把本面板显示出来、
        再调它。
        """
        kw = (keyword or "").strip()
        if not kw:
            self.lbl_status.setText("没有可用的搜索词")
            return
        # §8.141：从**歌单/排行榜**（或本地列表）右键搜过来时，先把页签切到「在线音乐」——
        # 否则搜索发出去了、界面还停在原来那页，用户看不到结果。
        self.show_search_page()
        self.edit_kw.setText(kw)
        self.edit_kw.setFocus()
        self._on_search()

    # ------------------------------------------------------------- 下载

    def _ask_download_target(self, song):
        """弹出下载对话框（**音质（码率）** + 文件名 + 保存目录）。

        §项 J：返回 {"path", "quality", "dir"}；取消返回 None。目录与音质都写回
        本项目的配置文件（下次默认沿用），与既有"记住保存目录"的行为保持一致。
        音质选项只列**这首歌实际声明的 qualitys**（见 `_DownloadDialog`）。
        §项 O：连歌词勾选（是否下载/是否合并翻译）也一并记忆。
        """
        try:
            cfg = config.av_load_config()
        except Exception:  # noqa: BLE001
            cfg = {}
        cur_dir = cfg.get("audio_download_dir") or config.AUDIO_DOWNLOAD_DIR
        out = {}
        try:
            dlg = _DownloadDialog(
                self, song, cur_dir,
                default_quality=(song.get("qualitys") or [None])[0] or "",
                picked_quality=config.download_quality(cfg), out=out,
                lyric_default=config.download_lyric_enabled(cfg),
                lyric_translation=config.download_lyric_translation(cfg),
                lyric_format=config.lyric_file_format(cfg),
                pic_default=config.download_pic_enabled(cfg))
            dlg.exec()
        except Exception as e:  # noqa: BLE001
            self.lbl_status.setText(f"打开下载对话框失败：{e}")
            return None
        if not out.get("path"):
            return None
        try:
            cfg2 = config.av_load_config()
            cfg2["audio_download_dir"] = out.get("dir") or cur_dir
            cfg2["download_quality"] = out.get("quality") or ""
            # §项 O：歌词偏好持久化（下次打开对话框 / "加入列表"路径沿用）
            cfg2["download_lyric"] = bool(out.get("with_lyric", True))
            cfg2["download_lyric_translation"] = bool(out.get("lyric_translation", True))
            if out.get("lyric_format"):
                cfg2["lyric_file_format"] = out.get("lyric_format")
            config.av_save_config(cfg2)
        except Exception:  # noqa: BLE001
            pass
        return out

    def _download_song(self, song):
        """按歌曲字典发起下载（每行的下载按钮、右键菜单、加入本地列表共用）。

        §2026-09-23：平台取**歌曲自带**的（搜索页各行写入、收藏条目本来就带）——
        否则收藏页里播放/下载别的平台的歌会按当前下拉的平台去取址。

        §2026-09-23（第 6 轮，用户第 3 条）：原先这里还有个 `_on_download_btn`（右下角那个
        按钮的回调），按钮已按用户要求删掉；下载入口只剩"行内按钮"与"右键菜单「下载到...」"。
        """
        if not song:
            return
        target = self._ask_download_target(song)
        if target is None:
            self.lbl_status.setText("已取消下载")
            return
        q = target.get("quality") or ""
        platform = song.get("platform") or self._last_platform
        self._download_token += 1
        self._download_zone = None   # None = 仅下载
        self._download_open_editor = False
        self.lbl_status.setText(
            f"下载中：{song.get('name') or ''}"
            + (f"（{lxbridge.quality_label(q)}）" if q else "") + " ...")
        self._enqueue_download(dict(
            platform=platform,
            id=song.get("id"),
            name=song.get("name", ""),
            artist=song.get("artist", ""),
            album_id=(song.get("extra") or {}).get("album_id"),
            quality=q,
            # §8.224：假无损降档重试需要知道这首声明了哪些档位
            qualitys=song.get("qualitys") or [],
            download_dir=target.get("dir") or config.audio_download_dir(),
            filename=os.path.basename(target.get("path") or ""),
            # §项 O：随歌曲一起存歌词（对话框里可勾选）
            with_lyric=bool(target.get("with_lyric", True)),
            lyric_format=target.get("lyric_format") or "utf8",
            lyric_translation=bool(target.get("lyric_translation", True)),
            # §2026-09-21：随歌曲一起刮削封面（对话框里可勾选）
            with_pic=bool(target.get("with_pic", True)),
            # 搜索结果带来的平台原生封面（比音源兜底准）
            cover=song.get("cover") or "",
            # §8.217：元数据时长（下载后校验"下到的是不是这一版"）
            duration=song.get("duration") or 0), song)

    def _download_and_edit(self, song):
        """右键「下载并剪辑」（§8.211 用户）：下载到下载目录 → 打开音乐剪辑并载入。

        这条路径**不弹下载对话框**（用户要的是"下载到下载目录"这一个动作），
        音质/歌词/封面沿用配置里记住的偏好（与「加入列表」那条路径同一口径）。
        """
        if not song or not song.get("id"):
            return
        try:
            q = config.download_quality()
        except Exception:  # noqa: BLE001
            q = ""
        self._download_token += 1
        self._download_zone = None      # 不入列表，只下载
        self._download_open_editor = True
        self.lbl_status.setText(
            f"下载并剪辑：{song.get('name') or ''}"
            + (f"（{lxbridge.quality_label(q)}）" if q else "") + " ...")
        self._enqueue_download(dict(
            platform=song.get("platform") or self._last_platform,
            id=song.get("id"),
            name=song.get("name", ""),
            artist=song.get("artist", ""),
            album_id=(song.get("extra") or {}).get("album_id"),
            quality=q,
            qualitys=song.get("qualitys") or [],
            download_dir=config.audio_download_dir(),
            with_lyric=config.download_lyric_enabled(),
            lyric_format=config.lyric_file_format(),
            lyric_translation=config.download_lyric_translation(),
            with_pic=config.download_pic_enabled(),
            cover=song.get("cover") or "",
            # §8.217：元数据时长（下载后校验"下到的是不是这一版"）
            duration=song.get("duration") or 0), song)

    # ------------------------------------------------------------- 加入本地列表

    def _add_song_to_local_list(self, song, zone=None):
        """把一首在线歌加进本地列表：先下载到保存目录（沿用已持久化位置，不弹窗），
        下载完成后由 `_on_download_done` 入列。

        为什么必须先下载：本地列表存的是**文件路径**（`MediaItem.file_path`），
        在线歌没有本地文件就无从入列。这条路径原先只挂在右键菜单上（「加入「音乐」列表」），
        §2026-09-23（用户第 3 条）把同一个动作提到**每行的按钮**上 ——
        行内「添加到本地列表」按钮、右键菜单、收藏列表三处共用这一段。
        """
        zone = zone if zone is not None else getattr(self.mw, "zone_a", None)
        if zone is None or self.mw is None:
            self.lbl_status.setText("加入列表失败：目标列表不存在")
            return
        song = song or {}
        if not song.get("id"):
            return
        self._download_token += 1
        self._download_zone = zone
        self._download_open_editor = False
        # §项 J：这条路径不弹对话框（否则每次入列都打断），沿用「下载音质」里记住的选择；
        # 若该歌不支持所选音质，服务端会按可用音质回退，下载后由 _on_download_done 如实提示。
        try:
            q = config.download_quality()
        except Exception:  # noqa: BLE001
            q = ""
        self.lbl_status.setText(
            f"下载并加入「{zone.display_name}」列表：{song.get('name') or ''}"
            + (f"（{lxbridge.quality_label(q)}）" if q else "") + " ...")
        self._enqueue_download(dict(
            platform=song.get("platform") or self._last_platform,
            id=song.get("id"),
            name=song.get("name", ""),
            artist=song.get("artist", ""),
            album_id=(song.get("extra") or {}).get("album_id"),
            quality=q,
            qualitys=song.get("qualitys") or [],
            download_dir=config.audio_download_dir(),
            # §项 O：这条路径不弹对话框 → 用配置里的歌词偏好
            with_lyric=config.download_lyric_enabled(),
            lyric_format=config.lyric_file_format(),
            lyric_translation=config.download_lyric_translation(),
            # §2026-09-21：封面同理走配置偏好
            with_pic=config.download_pic_enabled(),
            cover=song.get("cover") or "",
            # §8.217：元数据时长（下载后校验"下到的是不是这一版"）
            duration=song.get("duration") or 0), song)

    @staticmethod
    def _unique_path(p):
        """同名不覆盖：xxx.ext → xxx(1).ext（与 download_audio 的加序号规则一致）"""
        if not os.path.exists(p):
            return p
        base, ext = os.path.splitext(p)
        n = 1
        while os.path.exists(f"{base}({n}){ext}"):
            n += 1
        return f"{base}({n}){ext}"

    def _enqueue_download(self, kw, song=None):
        """把一次下载交给全局服务；完成上下文记在 `_dl_ctx`，由信号回调收尾。"""
        kw = dict(kw or {})
        spec = {
            "name": kw.get("name") or (song or {}).get("name") or "",
            "artist": kw.get("artist") or "",
            "platform": kw.get("platform") or "",
            "song_id": kw.get("id") or "",
            "quality": kw.get("quality") or "",
            "dir": kw.get("download_dir") or "",
            "tag": "dialog",
            "kw": kw,
        }
        tid = ""
        try:
            tid = self._dl_svc.enqueue(spec)
        except Exception as e:  # noqa: BLE001
            self.lbl_status.setText(f"下载失败：{str(e)[:120]}")
            return ""
        if tid:
            self._dl_ctx[str(tid)] = (self._download_token, self._download_zone,
                                      self._download_open_editor)
        else:
            # 服务没注入运行器（旧布局/测试）→ 退回原来的直连线程，行为不变
            try:
                _SimpleWorker(self._download_token, "download", **kw).start()
            except Exception as e:  # noqa: BLE001
                self.lbl_status.setText(f"下载失败：{str(e)[:120]}")
        return tid

    def _on_service_download_finished(self, tid):
        """全局服务报告任务结束 → 用**任务自己的上下文**收尾（AUD-118）。

        原来这里先 `if token != self._download_token: return`，于是「任务 A 未完成时又发起
        任务 B」会让 A 的收尾动作（加入列表 / 打开剪辑）被静默丢弃 —— 文件已落盘，
        列表里却没有。现在 token 只决定"要不要改写状态行"，动作一律按 ctx 执行。
        """
        ctx = self._dl_ctx.pop(str(tid), None)
        if ctx is None:
            return
        token, zone, editor = ctx
        rec = self._dl_svc.get_task(tid) or {}
        status = rec.get("status")
        if status == "done":
            result = dict(rec.get("result") or {})
            result.setdefault("path", rec.get("path") or "")
        elif status == "canceled":
            result = Exception("已取消")
        else:
            result = Exception(rec.get("error") or "下载失败")
        self._on_download_done(token, result, zone=zone, editor=editor,
                               update_status=(token == self._download_token))

    def _on_download_done(self, token, result, zone=_UNSET, editor=_UNSET,
                          update_status=None):
        # AUD-118：`zone/editor` 由下载上下文显式传入（全局服务路径）；未传时退回
        # 旧的全局字段（`_SimpleWorker` 直连线程路径）。
        from_ctx = zone is not _UNSET
        if not from_ctx:
            zone = self._download_zone
        if editor is _UNSET:
            editor = self._download_open_editor
        if update_status is None:
            update_status = (token == self._download_token)
        if not from_ctx and not update_status:
            return      # 直连线程旧路径：token 过期且没有自带上下文 → 与旧行为一致

        def _say(text):
            """状态行是"共享单行"，只允许最新任务改写；动作本身不受影响。"""
            if update_status:
                self.lbl_status.setText(text)

        if isinstance(result, Exception):
            _say(f"下载失败：{result}")
            return
        path = result.get("path") or ""
        if not path or not os.path.isfile(path):
            _say("下载失败：文件不存在（可能被防盗音拦截）")
            return
        # §项 J：核对**实际音质/容器**。音源不支持所选音质时会回退，此时：
        #   ① 扩展名按真实格式纠正（否则会出现"FLAC 名字里装 mp3"）；
        #   ② 状态里如实写出实际音质，避免用户以为拿到的是无损。
        # §8.228（用户 2026-11-02）：状态行只留"路径 / 大小 / 码率 / 歌词·封面"。
        # 音源换了档、"音源不支持 X"这类括注不再显示（扩展名照样按真实格式纠正）。
        actual_q = result.get("quality") or ""
        q_label = ""
        old_path = path
        try:
            real_ext = lxbridge.audio_ext(actual_q, url_hint=result.get("url") or "")
            cur_ext = os.path.splitext(path)[1].lower()
            if real_ext and cur_ext and real_ext != cur_ext:
                new_path = self._unique_path(os.path.splitext(path)[0] + real_ext)
                os.replace(path, new_path)
                path = new_path
            q_label = _q_short(actual_q)
        except Exception:  # noqa: BLE001
            q_label = _q_short(actual_q)
        # §项 O：歌词文件与音频**同名**，上面若因容器纠错改过名，.lrc 必须跟着改，
        # 否则字幕功能找不到（剩一个孤儿 .lrc）。
        lyr = result.get("lyric") or {}
        if isinstance(lyr, dict) and lyr.get("path") and path != old_path:
            try:
                new_lrc = lxbridge.lyric_path_for(path)
                if new_lrc and os.path.isfile(lyr["path"]) and new_lrc != lyr["path"]:
                    os.replace(lyr["path"], new_lrc)
                    lyr["path"] = new_lrc
            except Exception:  # noqa: BLE001
                pass
        # §8.225（用户 2026-11-02）：状态行改版 —— 路径只写一次（路径里本来就有文件名，
        # 不再「文件名 → 路径」）、补文件大小、歌词/封面各给一个 OK/错误（绿/红）。
        size_txt = _fmt_size_mb(os.path.getsize(path) if os.path.isfile(path) else 0)
        detail = path
        if size_txt:
            detail += f", {size_txt}"
        if q_label:
            detail += f", {q_label}"
        marks = []
        if isinstance(lyr, dict) and lyr:
            marks.append(_ok_bad(bool(lyr.get("ok")), "歌词"))
        if "pic" in result:
            # 取到图 + 嵌入成功才算 OK（"取到了但嵌不进去"对用户仍是没封面）
            marks.append(_ok_bad(bool(result.get("pic"))
                                 and bool(result.get("pic_embedded", True)), "封面"))
        # AUD-118：剪辑开关取自**本次任务上下文**（不再读写全局 `_download_open_editor`）
        want_editor = bool(editor)
        if zone is None:
            if want_editor:
                # §8.211（用户）：下载完成 → 打开「音乐剪辑」并载入刚下好的文件。
                open_fn = getattr(self.mw, "open_music_editor", None)
                opened = False
                if callable(open_fn):
                    try:
                        opened = bool(open_fn(path))
                    except Exception:  # noqa: BLE001
                        opened = False
                if opened:
                    _say(_status_line(
                        f"已下载并打开音乐剪辑：{detail}", marks))
                else:
                    _say(_status_line(
                        f"已下载：{detail}，但打开音乐剪辑失败", marks))
            else:
                _say(_status_line(
                    f"已下载：{detail}", marks))
            return
        if self.mw is None:
            _say(_status_line(
                f"已下载：{detail}，但主窗口不可用，未加入列表", marks))
            return
        # §2026-09-20 修复"加入列表无效"：不再直接 `zone.add_audio(MediaItem(...))`。
        # 原因见 `PlayerHost.add_audio_to_list()` 的说明（原写法 import 了本项目不存在的
        # `core.playback_zone`、且 `media_type` 参数本项目不接受 → 整段抛异常，
        # 文件下载成功但列表里空无一物）。改为交给宿主统一入列。
        add_fn = getattr(self.mw, "add_audio_to_list", None)
        added = False
        if callable(add_fn):
            try:
                added = bool(add_fn(path))
            except Exception:  # noqa: BLE001
                added = False
        if not added:
            _say(_status_line(
                f"已下载：{detail}，但加入列表失败", marks))
            return
        # 兼容 AVPlayer 的宿主（那边有分区音频面板 + 项目抽屉需要同步）。
        # 在本项目里这两个属性都是 None，这几段自然是空操作。
        panel = None
        if zone is getattr(self.mw, "zone_a", None):
            panel = getattr(self.mw, "audio_panel_a", None)
        elif zone is getattr(self.mw, "zone_b", None):
            panel = getattr(self.mw, "audio_panel_b", None)
        if panel is not None:
            panel._fill_list()
            panel.refresh()
            # §2026-09-19 音频时长回填（在线下载加入的曲目此前恒显示 00:00）
            try:
                if hasattr(panel, "_schedule_probe_for"):
                    panel._schedule_probe_for([path])
            except Exception:  # noqa: BLE001
                pass
            try:
                drawer = getattr(panel, "_project_drawer", None)
                if drawer is not None and hasattr(drawer, "_update_current_project"):
                    drawer._update_current_project(zone.audio_playlist)
                    if hasattr(drawer, "_save_projects"):
                        drawer._save_projects()
            except Exception:  # noqa: BLE001
                pass
        _say(_status_line(
            f"已下载并加入「{zone.display_name}」列表：{detail}", marks))

    # ------------------------------------------------------------- 关闭
    # §2026-09-21 代码审查修复：这里原本**又定义了一遍** `changeEvent` 与 `closeEvent`，
    # 把类前面那两个同名方法整个覆盖掉（Python 后者生效）——「隐藏不销毁」「刷新配色」
    # 「最大化图标」「发 closed」等行为全部失效，且那份 disconnect 未容错。
    # 已把两份合并到类前面的唯一实现里（见 `changeEvent` / `closeEvent` /
    # `_teardown_on_close`），此处不再重复定义。


def open_online_music(main_window):
    dlg = OnlineMusicDialog(main_window=main_window, parent=main_window)
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    return dlg

# 2.0 M1：把本模块的共享名字注入到页面构建模块（见 ui/online/pages.py 顶部说明）
_pages.inject_from(globals())
for _pgmod in (page_artist, page_playlist, page_chart):
    _pgmod.inject_from(globals())
