# -*- coding: utf-8 -*-
"""听雪 2.0 主页（A 方案：推荐流）。

结构（自上而下）：
  · 问候语 + 大搜索框（回车直接跳到「搜索」页搜）
  · 今日推荐：四平台榜单聚合，横向封面卡，按日期轮换（可「换一批」）
  · 猜你喜欢：按播放历史（在线 + 本地）猜口味，歌手为主、曲风榜补齐
  · 歌单推荐：四平台热门歌单聚合，横向封面卡，点击进「歌单」页详情
  · 排行榜：酷狗/网易云/腾讯六张指定榜（封面取榜单第一首），
    右上角「进入榜单列表」跳排行榜页；点某张榜直达该榜
  · 最近播放 / 我的收藏：两列各 5 条

每行卡片数量按窗口宽度计算（列数固定、卡宽均分），不再写死 6 张。
背景：每天从四个平台轮流取一张封面，压成色块后铺满整页（模糊底）。

数据全部来自现有通道，不需要账号：
  · 今日推荐 → `lxbridge.chart()` 取 kg/tx/kw/wy 的公开榜
  · 歌单推荐 → `lxbridge.playlists()` 取四平台「热门推荐」
  · 排行榜 → `lxbridge.chart()` 取六张指定榜的第一首封面
  · 最近播放 → `core.play_history`
  · 我的收藏 → `core.online_favorites`
"""
import datetime
import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPixmap,
)

from PySide6.QtNetwork import (
    QNetworkAccessManager, QNetworkReply, QNetworkRequest,
)
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

import config

try:
    import lx_bridge as lxbridge
    import play_history as play_history
    import online_favorites as fav_store
    import cover_art as _cover_art
    import recommend as _recommend
except ImportError:  # pragma: no cover
    from core import lx_bridge as lxbridge
    from core import play_history as play_history
    from core import online_favorites as fav_store
    from core import cover_art as _cover_art
    from core import recommend as _recommend

try:
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import theme as _theme

from utils import main_icon_path

# 今日推荐的来源：只用各平台**公开**榜单（“每日推荐”都要登录，见调研结论）
_BOARDS = (
    ("kg", "6666", "飙升"),
    ("tx", "26", "热歌"),
    ("kw", "16", "热歌"),
    ("wy", "3778678", "热歌"),
)
# 背景图每天从这些平台轮流取（按日期序数取模）
_BG_PLATFORMS = ("kg", "tx", "kw", "wy")
# 2026-11-10（用户）：主页「排行榜」固定六张榜（酷我不选：榜单接口不返回封面）。
# 封面取该榜第一首的封面（三平台榜单接口都自带）。
_HOME_CHARTS = (
    ("kg", "8888", "TOP500", "酷狗"),
    ("kg", "23784", "网络红歌榜", "酷狗"),
    ("wy", "3778678", "热歌榜", "网易云"),
    ("wy", "7785066739", "黑胶VIP热歌榜", "网易云"),
    ("tx", "26", "热歌榜", "腾讯"),
    ("tx", "28", "网络歌曲榜", "腾讯"),
)
# 2026-11-10（用户）：主页问候改成"时段主推句 + 问候语"。时段边界取左闭右开，
# 深夜 23:00~02:00、凌晨 02:00~06:00；晚上/深夜/凌晨统一用「晚上好」。
_GREETING_SLOTS = (
    (2, 6, "晚上好", "夜深了，该睡了。"),
    (6, 9, "早上好", "晨光入户琴先醒，一曲清风伴你行。"),
    (9, 11, "早上好", "案头卷展茶烟直，一曲清商助笔思。"),
    (11, 14, "中午好", "半日忙碌且停杯，半室笙歌趁食时。"),
    (14, 18, "下午好", "日影西移茶未凉，一帘乐声过短墙。"),
    (18, 23, "晚上好", "灯下人归声渐软，一曲余温送入眠。"),
)


def _greeting_for(hour):
    """按小时返回 (问候语, 主推句)。深夜/凌晨都用「晚上好」。"""
    for start, end, greet, poem in _GREETING_SLOTS:
        if start <= hour < end:
            return greet, poem
    return "晚上好", "万户灯深空坐久，一弦如诉对何人。"


# 2026-11-11（用户）：首页封面首启空白。除了让音源初评让路，再落一层本地缓存：
#   · 六张固定榜的元数据快照 → 下次启动先出卡片（联网结果到了再覆盖）；
#   · 封面按 URL 哈希落盘 → 重启/回主页直接读本地，不再等 CDN。
_HOME_CACHE_DIR = os.path.join(config.AV_PERSIST_DIR, "cache")
_HOME_CHARTS_SNAPSHOT = os.path.join(_HOME_CACHE_DIR, "home_charts.json")
_HOME_COVERS_DIR = os.path.join(_HOME_CACHE_DIR, "home_covers")
_HOME_COVERS_MAX = 600          # 磁盘封面缓存上限（按最旧先删，避免无限增长）
_covers_pruned = False


def _cover_disk_path(url):
    """封面 URL → 本地缓存文件路径（空 URL 返回空串）。"""
    if not url:
        return ""
    return os.path.join(_HOME_COVERS_DIR,
                        hashlib.sha1(str(url).encode("utf-8")).hexdigest() + ".img")


def _save_cover_bytes(disk, data):
    """原子写封面缓存；本进程第一次写时顺手把超量的旧图清掉。"""
    global _covers_pruned
    try:
        os.makedirs(_HOME_COVERS_DIR, exist_ok=True)
        tmp = disk + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, disk)
    except Exception:  # noqa: BLE001
        return
    if _covers_pruned:
        return
    _covers_pruned = True
    try:
        names = [os.path.join(_HOME_COVERS_DIR, n)
                 for n in os.listdir(_HOME_COVERS_DIR) if n.endswith(".img")]
        if len(names) <= _HOME_COVERS_MAX:
            return
        names.sort(key=os.path.getmtime)
        for path in names[:len(names) - _HOME_COVERS_MAX]:
            try:
                os.remove(path)
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        pass


_PL_PAGE_N = 12          # 每个平台取多少张歌单参与聚合
_SPACING = 14            # 卡片横向间距
_BODY_L = 28             # 内容区左右留白（与 _build 一致）
_CARD_MIN = 116          # 卡片最小宽度：再窄就减少列数
_COLS_MAX = 9
# 2026-11-18（用户："听雪程序占用内存好高"）：封面缓存原来无上限、且存原图，
# 长时间逛分类/换一批会累积上百张 500~1000px 的 QPixmap。现在统一缩到 320px
# 并限制条数（FIFO，每类约 33MB 上限）。
_MAX_COVER_PX = 320
_COVER_CACHE_MAX = 80


def _hex(v) -> str:
    q = QColor(v)
    return q.name() if q.isValid() else "#888888"


def _norm(s) -> str:
    return re.sub(r"[\s\-_·、,，.。!！?？'\"“”‘’()（）\[\]【】《》<>/\\|+~`]+",
                  "", str(s or "").lower())


def _dedupe(songs):
    out, seen = [], set()
    for s in songs:
        if not isinstance(s, dict):
            continue
        k = (_norm(s.get("name")), _norm(s.get("artist")))
        if not k[0] or k in seen:
            continue
        seen.add(k)
        out.append(s)
    return out


class _SongCard(QFrame):
    """一张封面卡：封面 + 歌名 + 歌手（歌单卡显示作者/曲目数），整卡可点。"""

    clicked = Signal(dict)

    def __init__(self, song, width=138, cover=138, parent=None):
        super().__init__(parent)
        self.song = song
        self.setObjectName("homeCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(width)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.cover = QLabel(self)
        self.cover.setObjectName("homeCardCover")
        self.cover.setFixedSize(cover, cover)
        self.cover.setScaledContents(False)
        self.cover.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.cover)
        self.name_lab = QLabel(self)
        self.name_lab.setObjectName("homeCardName")
        self.name_lab.setWordWrap(False)
        self.artist_lab = QLabel(self)
        self.artist_lab.setObjectName("homeCardArtist")
        lay.addWidget(self.name_lab)
        lay.addWidget(self.artist_lab)
        self.set_tooltip()

    def set_tooltip(self):
        s = self.song or {}
        self.setToolTip(f"{s.get('name', '')}"
                        + (f" - {s.get('artist')}" if s.get("artist") else ""))

    def set_text(self, name, artist, width_px):
        self.name_lab.setText(
            self.name_lab.fontMetrics().elidedText(name or "—", Qt.ElideRight, width_px))
        self.artist_lab.setText(
            self.artist_lab.fontMetrics().elidedText(
                artist or " ", Qt.ElideRight, width_px))

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit(self.song or {})
        super().mouseReleaseEvent(e)


class HomePage(QWidget):
    _recs_ready = Signal(list)
    _like_ready = Signal(object)
    _pls_ready = Signal(list)
    _charts_ready = Signal(list)
    _file_cover_ready = Signal(str, object)
    # 2026-11-11（用户）：首页首屏（推荐 / 歌单 / 排行）第一轮数据都落定后发一次，
    # 主程序收到它再点火音源初评 —— 不再靠定时器轮询"是否还在加载"。
    first_screen_ready = Signal()

    def __init__(self, shell, parent=None):
        super().__init__(parent)
        # §8.304（用户）：主页原来是全透明（直接露背景图），和左侧栏的「面板色」差一档；
        # 现在自己铺一层同样的面板底色，整窗一个色。
        self.setObjectName("homeRoot")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.shell = shell
        # 跟随主壳当前明暗（写死 True 会在白天主题下出现"内容深、边框浅"的染色断层）
        self.dark = bool(getattr(shell, "dark_mode", True))
        self._online = None
        self._net = QNetworkAccessManager(self)
        self._cover_cache = {}
        self._file_cover_cache = {}       # 路径 → QPixmap / None（None=没封面）
        self._file_cover_pending = {}     # 路径 → [(label, size, song), …]
        # 今日推荐
        self._rec_pool = []
        self._rec_day = ""
        self._rec_shift = 0
        self._rec_loading = False
        # 猜你喜欢（2026-11-16 用户）：按播放历史个性化
        self._like_pool = []
        self._like_pos = 0
        self._like_loading = False
        self._like_loading_more = False
        # 歌单推荐
        self._pl_pool = []
        self._pl_day = ""
        self._pl_shift = 0
        self._pl_loading = False
        # 排行榜（主页六张固定榜）
        self._charts_pool = []
        self._charts_day = ""
        self._charts_loading = False
        self._chart_retry_count = 0
        self._first_loaded = {"recs": False, "pls": False, "charts": False}
        self._first_ready_emitted = False
        # 布局：列数 / 卡宽由窗口宽度算
        self._cols = 6
        self._card_w = 130
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(120)
        self._layout_timer.timeout.connect(self._relayout)
        self._recs_ready.connect(self._on_recs)
        self._like_ready.connect(self._on_like)
        self._pls_ready.connect(self._on_pls)
        self._charts_ready.connect(self._on_charts)
        self._file_cover_ready.connect(self._on_file_cover)
        self._build()
        self.set_dark_mode(self.dark)

    # ---------------------------------------------------------------- 构建
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        root.addWidget(self.scroll)

        body = QWidget()
        body.setObjectName("homeBody")
        body.setAutoFillBackground(False)
        self.scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(_BODY_L, 20, _BODY_L, 24)
        lay.setSpacing(16)

        _greet, _poem = _greeting_for(datetime.datetime.now().hour)
        self.greet = QLabel(_poem)
        self.greet.setObjectName("homeGreeting")
        self.sub = QLabel(f"{_greet}，今天想听点什么？")
        self.sub.setObjectName("homeSub")
        # 右上角「刷新主页」：刷新背景图 + 全部项目封面（§8.287 为图标按钮）
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self.greet)
        top.addStretch(1)
        self.btn_bg = QPushButton()
        self.btn_bg.setObjectName("homeLink")
        self.btn_bg.setFixedSize(26, 26)
        self.btn_bg.setIconSize(QSize(16, 16))
        self.btn_bg.setCursor(Qt.PointingHandCursor)
        self.btn_bg.setToolTip("刷新主页（背景图 + 全部封面，含此前未取到的项目）")
        self.btn_bg.setAccessibleName("刷新主页")
        self.btn_bg.clicked.connect(self._refresh_bg)
        self._sync_bg_icon()
        top.addWidget(self.btn_bg, 0, Qt.AlignVCenter)
        lay.addLayout(top)
        lay.addWidget(self.sub)

        # 搜索
        srow = QHBoxLayout()
        srow.setSpacing(10)
        self.edit = QLineEdit()
        self.edit.setObjectName("homeSearch")
        self.edit.setPlaceholderText("搜索歌曲、歌手…")
        self.edit.setClearButtonEnabled(True)
        self.edit.returnPressed.connect(self._on_search)
        b = QPushButton("搜索")
        b.setObjectName("homeSearchBtn")
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(self._on_search)
        srow.addWidget(self.edit, 1)
        srow.addWidget(b)
        lay.addLayout(srow)

        # 今日推荐
        head, self.btn_more = self._section_head("今日推荐", "换一批")
        self.btn_more.clicked.connect(self._shuffle_recs)
        lay.addLayout(head)
        self.rec_grid = self._grid()
        lay.addLayout(self.rec_grid)
        self.rec_hint = QLabel("正在为你准备今日推荐…")
        self.rec_hint.setObjectName("homeHint")
        lay.addWidget(self.rec_hint)

        # 猜你喜欢（2026-11-16 用户）：按日常播放类型推荐同类型歌曲
        head, self.btn_like_more = self._section_head("猜你喜欢", "换一批")
        self.btn_like_more.clicked.connect(self._shuffle_like)
        lay.addLayout(head)
        self.like_grid = self._grid()
        lay.addLayout(self.like_grid)
        self.like_hint = QLabel("正在按你的口味挑歌…")
        self.like_hint.setObjectName("homeHint")
        lay.addWidget(self.like_hint)

        # 歌单推荐（第二行）
        head, self.btn_pl_more = self._section_head("歌单推荐", "换一批")
        self.btn_pl_more.clicked.connect(self._shuffle_pls)
        lay.addLayout(head)
        self.pl_grid = self._grid()
        lay.addLayout(self.pl_grid)
        self.pl_hint = QLabel("正在挑歌单…")
        self.pl_hint.setObjectName("homeHint")
        lay.addWidget(self.pl_hint)

        # 排行榜（2026-11-10 用户：原「继续收听」改成六张指定榜）
        self.chart_head, self.btn_chart_all = self._section_head(
            "排行榜", "进入榜单列表")
        self.btn_chart_all.clicked.connect(self._open_chart)
        lay.addLayout(self.chart_head)
        self.chart_grid = self._grid()
        lay.addLayout(self.chart_grid)
        self.chart_hint = QLabel("正在获取排行榜…")
        self.chart_hint.setObjectName("homeHint")
        lay.addWidget(self.chart_hint)

        # 最近播放 / 我的收藏
        cols = QHBoxLayout()
        cols.setSpacing(34)
        left = QVBoxLayout()
        left.setSpacing(2)
        self.recent_head, _ = self._section_head("最近播放", "")
        left.addLayout(self.recent_head)
        self.recent_box = QVBoxLayout()
        self.recent_box.setSpacing(2)
        left.addLayout(self.recent_box)
        right = QVBoxLayout()
        right.setSpacing(2)
        self.fav_head, _ = self._section_head("我的收藏", "")
        right.addLayout(self.fav_head)
        self.fav_box = QVBoxLayout()
        self.fav_box.setSpacing(2)
        right.addLayout(self.fav_box)
        cols.addLayout(left, 1)
        cols.addLayout(right, 1)
        # 2026-11-20（用户）：两列条目数不一样时，多余高度不能被均摊到标题上
        # （否则「我的收藏」会被往下推）。用尾部弹簧吃掉剩余高度，两个标题都贴顶对齐。
        left.addStretch(1)
        right.addStretch(1)
        lay.addLayout(cols)
        lay.addStretch(1)

    @staticmethod
    def _grid():
        g = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(_SPACING)
        g.setVerticalSpacing(16)
        g.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        return g

    def _section_head(self, title, right_text):
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel(title)
        lab.setObjectName("homeSection")
        row.addWidget(lab)
        row.addStretch(1)
        btn = QPushButton(right_text or "")
        btn.setObjectName("homeLink")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setVisible(bool(right_text))
        if right_text:
            row.addWidget(btn)
        return row, btn

    # ---------------------------------------------------------------- 外部
    def set_online(self, online):
        self._online = online

    def refresh(self):
        greet, poem = _greeting_for(datetime.datetime.now().hour)
        self.greet.setText(poem)
        self.sub.setText(f"{greet}，今天想听点什么？")
        self._render_recent()
        self._render_favs()
        today = datetime.date.today().isoformat()
        if self._rec_pool and self._rec_day == today:
            self._render_recs()
        else:
            self._load_recs()
        if self._like_pool:
            self._render_like()
        else:
            self._load_like()
        if self._pl_pool and self._pl_day == today:
            self._render_pls()
        else:
            self._load_pls()
        if self._charts_pool and self._charts_day == today:
            self._render_charts()
        else:
            self._load_charts()

    def _mark_first_loaded(self, key):
        """标记首页三块里的某一块首轮已落定；三块都好了就发一次信号。"""
        try:
            self._first_loaded[key] = True
            if self._first_ready_emitted or not all(self._first_loaded.values()):
                return
            self._first_ready_emitted = True
            self.first_screen_ready.emit()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 今日推荐
    def _load_recs(self):
        if self._rec_loading:
            return
        # 离屏探针不联网（不拉起音源桥、不拖慢回归）；真实运行照常取推荐
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.rec_hint.setText("今日推荐（离屏模式不联网）")
            self.rec_hint.setVisible(True)
            return
        self._rec_loading = True
        self.rec_hint.setText("正在为你准备今日推荐…")
        self.rec_hint.setVisible(True)

        def work():
            pool = []
            try:
                with ThreadPoolExecutor(max_workers=len(_BOARDS)) as ex:
                    futs = [ex.submit(lxbridge.chart, p, b, 12) for p, b, _n in _BOARDS]
                    for f in futs:
                        try:
                            pool.extend(f.result() or [])
                        except Exception:  # noqa: BLE001
                            pass
            except Exception:  # noqa: BLE001
                pool = []
            pool = _dedupe(pool)
            # 酷我榜单接口不带封面（酷狗/腾讯自带，网易已在桥里补上）——这里只对
            # 缺封面的条目问一次桥的 /pic（平台原生，零落盘），并发补上再渲染。
            need = [s for s in pool
                    if not s.get("cover") and s.get("platform") and s.get("id")]
            if need:
                def fill(s):
                    try:
                        r = lxbridge.fetch_pic(
                            s.get("platform"), str(s.get("id")),
                            name=s.get("name"),
                            album_id=((s.get("extra") or {}).get("album_id") or None))
                        u = str((r or {}).get("url") or "")
                        if u:
                            s["cover"] = u
                    except Exception:  # noqa: BLE001
                        pass

                with ThreadPoolExecutor(max_workers=6) as ex:
                    list(ex.map(fill, need))
            self._recs_ready.emit(pool)

        threading.Thread(target=work, daemon=True).start()

    def _on_recs(self, pool):
        self._rec_loading = False
        self._rec_pool = list(pool or [])
        self._rec_day = datetime.date.today().isoformat()
        self._rec_shift = 0
        self._render_recs()
        self._mark_first_loaded("recs")

    def _shuffle_recs(self):
        if not self._rec_pool:
            self._load_recs()
            return
        self._rec_shift += 1
        self._render_recs()

    def _render_recs(self):
        self._clear(self.rec_grid)
        pool = self._rec_pool
        if not pool:
            self.rec_hint.setText("正在为你准备今日推荐…" if self._rec_loading
                                  else "今日推荐暂时取不到，稍后再试")
            self.rec_hint.setVisible(True)
            return
        self.rec_hint.setVisible(False)
        n = min(self._cols, len(pool))
        start = (datetime.date.today().toordinal() + self._rec_shift * n) % len(pool)
        items = [pool[(start + i) % len(pool)] for i in range(n)]
        self._fill_grid(self.rec_grid, items, self._play)

    # ---------------------------------------------------------------- 猜你喜欢
    def _load_like(self, more=False):
        if self._like_loading:
            return
        # 离屏探针不联网（同今日推荐）
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.like_hint.setText("猜你喜欢（离屏模式不联网）")
            self.like_hint.setVisible(True)
            return
        self._like_loading = True
        self._like_loading_more = bool(more)
        self.like_hint.setText("正在再找一批…" if more else "正在按你的口味挑歌…")
        self.like_hint.setVisible(True)

        def work():
            if more:
                try:
                    res = _recommend.more(limit=36)
                except Exception:  # noqa: BLE001
                    res = {"items": list(self._like_pool), "start": self._like_pos,
                           "added": 0, "more": True}
                else:
                    res = dict(res, more=True)
            else:
                pool = []
                try:
                    pool = _recommend.cached(limit=36)
                except Exception:  # noqa: BLE001
                    pool = []
                res = {"items": list(pool or []), "start": 0,
                       "added": len(pool or []), "more": False}
            self._like_ready.emit(res)

        threading.Thread(target=work, daemon=True).start()

    def _on_like(self, res):
        self._like_loading = False
        more = self._like_loading_more
        self._like_loading_more = False
        if not isinstance(res, dict):
            res = {"items": list(res or []), "start": 0, "added": 0}
        items = list(res.get("items") or [])
        added = int(res.get("added") or 0)
        if more and added <= 0:
            # 换到底也找不到新歌：保留当前页，不重复展示旧歌
            self.like_hint.setText("暂时没有更多新歌了，过一会再点「换一批」")
            self.like_hint.setVisible(True)
            return
        self._like_pool = items
        if more:
            self._like_pos = max(0, int(res.get("start") or 0))
        else:
            self._like_pos = 0
        self._render_like()

    def _shuffle_like(self):
        if self._like_loading:
            return
        pool = self._like_pool
        n = min(max(1, self._cols), len(pool)) if pool else 1
        if not pool:
            self._load_like()
            return
        nxt = self._like_pos + n
        if nxt >= len(pool):
            # 这一池已经看完 → 去找新的一批，而不是从头重复
            self._load_like(more=True)
            return
        self._like_pos = nxt
        self._render_like()

    def _render_like(self):
        self._clear(self.like_grid)
        pool = self._like_pool
        if not pool:
            self.like_hint.setText(
                "还没有足够的播放记录 —— 多听几首，我才能猜得更准"
                if not self._like_loading else "正在按你的口味挑歌…")
            self.like_hint.setVisible(True)
            return
        self.like_hint.setVisible(False)
        n = min(self._cols, len(pool))
        pos = max(0, min(int(self._like_pos), len(pool) - 1))
        items = pool[pos:pos + n]
        if not items:
            items = pool[:n]
        self._fill_grid(self.like_grid, items, self._play)

    # ---------------------------------------------------------------- 歌单推荐
    def _load_pls(self):
        if self._pl_loading:
            return
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.pl_hint.setText("歌单推荐（离屏模式不联网）")
            self.pl_hint.setVisible(True)
            return
        self._pl_loading = True
        self.pl_hint.setText("正在挑歌单…")
        self.pl_hint.setVisible(True)

        def work():
            buckets = []
            try:
                with ThreadPoolExecutor(max_workers=len(_BG_PLATFORMS)) as ex:
                    futs = [ex.submit(lxbridge.playlists, p, limit=_PL_PAGE_N)
                            for p in _BG_PLATFORMS]
                    for p, f in zip(_BG_PLATFORMS, futs):
                        try:
                            lst = list((f.result() or {}).get("list") or [])
                        except Exception:  # noqa: BLE001
                            lst = []
                        one = []
                        for it in lst:
                            if not isinstance(it, dict) or not it.get("id"):
                                continue
                            s = dict(it)
                            s["platform"] = p
                            s["__playlist__"] = True
                            if not s.get("artist"):
                                author = str(s.get("author") or "").strip()
                                cnt = int(s.get("song_count") or 0)
                                s["artist"] = author or (f"{cnt} 首" if cnt else "")
                            one.append(s)
                        buckets.append(one)
            except Exception:  # noqa: BLE001
                buckets = []
            # 四个平台轮流取，避免第一排全是同一个平台
            pool, seen = [], set()
            for i in range(max((len(b) for b in buckets), default=0)):
                for b in buckets:
                    if i >= len(b):
                        continue
                    s = b[i]
                    key = (s.get("platform"), str(s.get("id")))
                    nk = _norm(s.get("name"))
                    if key in seen or (nk and nk in seen):
                        continue
                    seen.add(key)
                    if nk:
                        seen.add(nk)
                    pool.append(s)
            self._pls_ready.emit(pool)

        threading.Thread(target=work, daemon=True).start()

    def _on_pls(self, pool):
        self._pl_loading = False
        self._pl_pool = list(pool or [])
        self._pl_day = datetime.date.today().isoformat()
        self._pl_shift = 0
        self._render_pls()
        self._mark_first_loaded("pls")

    def _shuffle_pls(self):
        if not self._pl_pool:
            self._load_pls()
            return
        self._pl_shift += 1
        self._render_pls()

    def _render_pls(self):
        self._clear(self.pl_grid)
        pool = self._pl_pool
        if not pool:
            self.pl_hint.setText("正在挑歌单…" if self._pl_loading
                                 else "歌单推荐暂时取不到，稍后再试")
            self.pl_hint.setVisible(True)
            return
        self.pl_hint.setVisible(False)
        n = min(self._cols, len(pool))
        start = (datetime.date.today().toordinal() + self._pl_shift * n) % len(pool)
        items = [pool[(start + i) % len(pool)] for i in range(n)]
        self._fill_grid(self.pl_grid, items, self._open_playlist)

    # ---------------------------------------------------------------- 排行榜 / 本地数据
    def _load_charts(self):
        """六张指定榜的封面（各取第一首，三平台榜单接口自带封面）。"""
        if self._charts_loading:
            return
        # 先放本地快照：上次成功取到的六张榜先出卡片（联网结果到了再覆盖），
        # 这样重启后不会再出现"整块空着等十几分钟"。
        if not self._charts_pool:
            self._load_chart_snapshot()
        # 离屏探针不联网
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.chart_hint.setText("排行榜（离屏模式不联网）")
            self.chart_hint.setVisible(True)
            return
        self._charts_loading = True
        self.chart_hint.setText("正在获取排行榜…")
        # 有本地快照时先展示卡片，不再在下面压一行"正在获取…"
        self.chart_hint.setVisible(not bool(self._charts_pool))

        def work():
            def one(spec):
                p, bid, name, plat = spec
                cover = ""
                try:
                    songs = lxbridge.chart(p, bid, limit=1)
                    if songs:
                        cover = str((songs[0] or {}).get("cover") or "")
                except Exception:  # noqa: BLE001
                    cover = ""
                return {"name": name, "artist": f"{plat} · 榜单", "cover": cover,
                        "platform": p, "id": bid, "__chart__": True}

            # 先发第一轮结果（卡片立刻出来），缺封面的榜再在后台补两轮（2s / 5s）。
            # 不把"补图"挡在首帧前面，否则网络慢时整块榜单要多等 7 秒。
            last = {}

            def fetch(specs):
                try:
                    with ThreadPoolExecutor(max_workers=len(specs)) as ex:
                        for it in ex.map(one, specs):
                            last[(it.get("platform"), str(it.get("id")))] = it
                except Exception:  # noqa: BLE001
                    pass

            def emit_pool():
                pool = [last.get((p, str(bid))) or
                        {"name": name, "artist": f"{plat} · 榜单", "cover": "",
                         "platform": p, "id": bid, "__chart__": True}
                        for p, bid, name, plat in _HOME_CHARTS]
                self._charts_ready.emit(pool)

            fetch(_HOME_CHARTS)
            emit_pool()
            for delay in (2.0, 5.0):
                todo = [spec for spec in _HOME_CHARTS
                        if not str((last.get((spec[0], str(spec[1]))) or {})
                                   .get("cover") or "")]
                if not todo:
                    break
                time.sleep(delay)
                fetch(todo)
                emit_pool()

        threading.Thread(target=work, daemon=True).start()

    def _on_charts(self, pool):
        self._charts_loading = False
        new_pool = list(pool or [])
        # 新结果封面为空时保留旧 URL（磁盘缓存/上一轮成功的那张），不要越刷越空
        old = {(x.get("platform"), str(x.get("id"))): x
               for x in self._charts_pool if isinstance(x, dict)}
        for it in new_pool:
            if it.get("cover"):
                continue
            old_it = old.get((it.get("platform"), str(it.get("id")))) or {}
            if old_it.get("cover"):
                it["cover"] = old_it["cover"]
        if new_pool:
            self._charts_pool = new_pool
            self._save_chart_snapshot()
        self._charts_day = datetime.date.today().isoformat()
        missing = (not self._charts_pool) or any(
            not str(it.get("cover") or "") for it in self._charts_pool)
        if missing and self._chart_retry_count < 2:
            # 45s 后整体再补一次（最多两次），成功就清掉计数
            self._chart_retry_count += 1
            QTimer.singleShot(45000, self._retry_charts)
        elif not missing:
            self._chart_retry_count = 0
        self._render_charts()
        self._mark_first_loaded("charts")

    def _retry_charts(self):
        try:
            if self._charts_loading:
                return
            if self._charts_pool and all(str(it.get("cover") or "")
                                         for it in self._charts_pool):
                return
            self._load_charts()
        except RuntimeError:
            # 页面/窗口已销毁（定时器晚到一步）—— 忽略即可
            return

    def _load_chart_snapshot(self):
        """读上次成功取到的六张榜元数据（只负责首帧，联网结果随后覆盖）。"""
        try:
            with open(_HOME_CHARTS_SNAPSHOT, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = [dict(x) for x in (data or {}).get("items") or []
                     if isinstance(x, dict)]
        except Exception:  # noqa: BLE001
            return
        items = [x for x in items
                 if x.get("name") and x.get("platform") and x.get("id")]
        if not items:
            return
        for x in items:
            x["__chart__"] = True
        self._charts_pool = items
        self._render_charts()

    def _save_chart_snapshot(self):
        try:
            os.makedirs(_HOME_CACHE_DIR, exist_ok=True)
            keys = ("name", "artist", "cover", "platform", "id")
            items = [{k: str(it.get(k) or "") for k in keys}
                     for it in self._charts_pool if it.get("__chart__")]
            if not items:
                return
            tmp = _HOME_CHARTS_SNAPSHOT + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"date": datetime.date.today().isoformat(),
                           "items": items}, f, ensure_ascii=False)
            os.replace(tmp, _HOME_CHARTS_SNAPSHOT)
        except Exception:  # noqa: BLE001
            pass

    def _render_charts(self):
        self._clear(self.chart_grid)
        pool = self._charts_pool
        if not pool:
            self.chart_hint.setText("正在获取排行榜…" if self._charts_loading
                                    else "排行榜暂时取不到，稍后再试")
            self.chart_hint.setVisible(True)
            return
        self.chart_hint.setVisible(False)
        self._fill_grid(self.chart_grid, pool, self._open_chart_card)

    def _open_chart_card(self, song):
        """点某张榜 → 直接切到排行榜页并选中这张榜。"""
        if not song or self.shell is None:
            return
        try:
            self.shell.open_chart(song.get("platform"), song.get("id"))
        except Exception:  # noqa: BLE001
            pass

    def _render_recent(self):
        self._clear(self.recent_box)
        try:
            items = [play_history.to_song(x) for x in play_history.all_items()][:5]
        except Exception:  # noqa: BLE001
            items = []
        self._fill_rows(self.recent_box, items, "还没有播放记录")

    def _render_favs(self):
        self._clear(self.fav_box)
        try:
            items = [fav_store.to_song(x) for x in fav_store.all_items()][:5]
        except Exception:  # noqa: BLE001
            items = []
        self._fill_rows(self.fav_box, items, "收藏还是空的")

    def _fill_rows(self, box, items, empty_text):
        if not items:
            lab = QLabel(empty_text)
            lab.setObjectName("homeHint")
            box.addWidget(lab)
            return
        for s in items:
            name = str(s.get("name") or "—")
            artist = str(s.get("artist") or "")
            b = QPushButton(f"{name}  ·  {artist}" if artist else name, self)
            b.setObjectName("homeRow")
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(f"{name} - {artist}" if artist else name)
            b.clicked.connect(lambda _c=False, song=s: self._play(song))
            box.addWidget(b)

    # ---------------------------------------------------------------- 卡片 / 布局
    def _fill_grid(self, grid, items, handler):
        # 按当前列数换行：排行榜固定 6 张，窄窗口时不能挤在一行被裁掉
        cols = max(1, int(self._cols))
        for i, s in enumerate(items):
            card = _SongCard(s, self._card_w, self._card_w, self)
            card.set_text(str(s.get("name") or "—"),
                          str(s.get("artist") or ""), self._card_w)
            card.clicked.connect(handler)
            row, col = divmod(i, cols)
            grid.addWidget(card, row, col, Qt.AlignLeft | Qt.AlignTop)
            self._apply_cover(card.cover, s, self._card_w)

    def _metrics(self):
        """按内容区可用宽度算列数与卡宽（1100×770 下 = 6 列 / 约 129px）。"""
        vw = self.scroll.viewport().width() if self.scroll is not None else self.width()
        if vw < 200:
            vw = max(600, self.width() - 184) if self.width() else 904
        avail = max(280, vw - _BODY_L * 2)
        cols = int((avail + _SPACING) // (_CARD_MIN + _SPACING))
        cols = max(3, min(_COLS_MAX, cols))
        card = max(96, (avail - (cols - 1) * _SPACING) // cols)
        return cols, card

    def _relayout(self):
        cols, card = self._metrics()
        if cols == self._cols and card == self._card_w:
            return
        self._cols, self._card_w = cols, card
        self._render_recs()
        self._render_like()
        self._render_pls()
        self._render_charts()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout_timer.start()

    # ---------------------------------------------------------------- 封面
    def _placeholder(self, song, size):
        # 2026-11-11：六张榜即使还没拿到封面，也画一张"品牌兜底卡"，
        # 不再只显示一个字母 —— 首启第一眼不能是空块。
        if (song or {}).get("__chart__"):
            return self._chart_fallback(song, size)
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        c = _theme.theme_colors(self.dark)
        base = QColor(_hex(c["panel"]))
        base = base.darker(112) if not self.dark else base.lighter(112)
        path = QPainterPath()
        path.addRoundedRect(0, 0, size, size, 10, 10)
        p.setClipPath(path)
        p.fillRect(0, 0, size, size, base)
        p.setPen(QColor(_hex(c["sub"])))
        f = QFont()
        f.setPixelSize(max(20, size // 3))
        p.setFont(f)
        ch = str((song or {}).get("name") or "♪")[:1]
        p.drawText(0, 0, size, size, Qt.AlignCenter, ch)
        p.end()
        return pm

    def _chart_fallback(self, song, size):
        """榜单卡兜底图：主题渐变 + 榜名 + 平台，不依赖任何网络/文件。"""
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        c = _theme.theme_colors(self.dark)
        base = QColor(_hex(c["panel"]))
        accent = QColor(_hex(c["accent"]))
        grad = QLinearGradient(0, 0, size, size)
        if self.dark:
            grad.setColorAt(0.0, base.lighter(128))
            grad.setColorAt(1.0, accent.darker(155))
        else:
            grad.setColorAt(0.0, base.darker(108))
            grad.setColorAt(1.0, accent.lighter(112))
        path = QPainterPath()
        path.addRoundedRect(0, 0, size, size, 10, 10)
        p.setClipPath(path)
        p.fillRect(0, 0, size, size, grad)
        f = QFont()
        f.setPixelSize(max(11, size // 10))
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255, 235))
        name = p.fontMetrics().elidedText(
            str(song.get("name") or "榜单"), Qt.ElideRight, max(20, size - 16))
        p.drawText(0, int(size * 0.30), size, int(size * 0.28),
                   Qt.AlignCenter, name)
        f2 = QFont()
        f2.setPixelSize(max(8, size // 15))
        p.setFont(f2)
        p.setPen(QColor(255, 255, 255, 185))
        plat = str(song.get("artist") or "").replace(" · 榜单", "")
        p.drawText(0, int(size * 0.62), size, int(size * 0.16),
                   Qt.AlignCenter, plat)
        p.end()
        return pm

    def _rounded(self, pm, size):
        out = QPixmap(size, size)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0, 0, size, size, 10, 10)
        p.setClipPath(path)
        src = pm.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                        Qt.SmoothTransformation)
        p.drawPixmap((size - src.width()) // 2, (size - src.height()) // 2, src)
        p.end()
        return out

    @staticmethod
    def _shrink_cover(pm):
        """缓存前把封面裁到卡片够用的 320px，原图动辄 1000px 纯浪费内存。"""
        try:
            if pm is None or pm.isNull():
                return pm
            if max(pm.width(), pm.height()) <= _MAX_COVER_PX:
                return pm
            scaled = pm.scaled(_MAX_COVER_PX, _MAX_COVER_PX,
                               Qt.KeepAspectRatioByExpanding,
                               Qt.SmoothTransformation)
            x = max(0, (scaled.width() - _MAX_COVER_PX) // 2)
            y = max(0, (scaled.height() - _MAX_COVER_PX) // 2)
            return scaled.copy(x, y, min(_MAX_COVER_PX, scaled.width()),
                               min(_MAX_COVER_PX, scaled.height()))
        except Exception:  # noqa: BLE001
            return pm

    @staticmethod
    def _cache_put(cache, key, pm):
        """写入封面缓存并限制条数（FIFO，防止长时间运行无限增长）。"""
        cache[key] = pm
        try:
            while len(cache) > _COVER_CACHE_MAX:
                cache.pop(next(iter(cache)), None)
        except Exception:  # noqa: BLE001
            pass

    def _apply_cover(self, lab, song, size, attempt=0):
        try:
            url = str((song or {}).get("cover") or "")
            if not url and (song or {}).get("__local__"):
                self._apply_file_cover(lab, str(song.get("__local__") or ""), song, size)
                return
            if url and url in self._cover_cache:
                lab.setPixmap(self._rounded(self._cover_cache[url], size))
                return
            lab.setPixmap(self._placeholder(song, size))
            if not url:
                return
            # 先读本地缓存：上次下载过的封面（含打包前预热）直接秒出，不用等网络
            disk = _cover_disk_path(url)
            if disk and os.path.isfile(disk):
                pm = QPixmap(disk)
                if not pm.isNull():
                    pm = self._shrink_cover(pm)
                    self._cache_put(self._cover_cache, url, pm)
                    lab.setPixmap(self._rounded(pm, size))
                    return
            try:
                req = QNetworkRequest(QUrl(url))
                req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                                 QNetworkRequest.NoLessSafeRedirectPolicy)
                try:
                    req.setHeader(QNetworkRequest.UserAgentHeader,
                                  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                                  "Chrome/122.0 Safari/537.36")
                    req.setTransferTimeout(10000)   # 10s 不出图就重试，别干等
                except Exception:  # noqa: BLE001
                    pass
                rep = self._net.get(req)
            except Exception:  # noqa: BLE001
                return

            def done():
                ok = False
                try:
                    # 注意：`rep.error()` 返回的是 Qt 枚举成员，哪怕是 NoError 也**恒为真**
                    # （Python enum 的 bool 不看 value），必须显式比较 —— 之前写成
                    # `if rep.error(): return`，于是所有封面都被当成失败丢掉了。
                    if rep.error() == QNetworkReply.NetworkError.NoError:
                        data = bytes(rep.readAll())
                        pm = QPixmap()
                        if data and pm.loadFromData(data):
                            pm = self._shrink_cover(pm)
                            self._cache_put(self._cover_cache, url, pm)
                            ok = True
                            try:
                                lab.setPixmap(self._rounded(pm, size))
                            except RuntimeError:
                                pass
                            # 落盘：下次启动/重启直接读本地
                            _save_cover_bytes(disk, data)
                except Exception:  # noqa: BLE001
                    ok = False
                finally:
                    rep.deleteLater()
                # 失败重试两次（1.2s / 2.4s），避免一次抖动就长期停在占位图
                if not ok and attempt < 2:
                    QTimer.singleShot(
                        1200 * (attempt + 1),
                        lambda: self._apply_cover(lab, song, size, attempt + 1))

            rep.finished.connect(done)
        except RuntimeError:
            return

    def _apply_file_cover(self, lab, path, song, size):
        """本地曲：缓存里有就直接贴；没有就后台读内嵌封面，读完回主线程贴。"""
        if not path:
            lab.setPixmap(self._placeholder(song, size))
            return
        pm = self._file_cover_cache.get(path)
        if pm is not None:
            lab.setPixmap(self._rounded(pm, size) if pm else self._placeholder(song, size))
            return
        lab.setPixmap(self._placeholder(song, size))
        if path in self._file_cover_cache:      # 读过但确实没有封面 → 不再重试
            return
        self._file_cover_pending.setdefault(path, []).append((lab, size, song))
        if len(self._file_cover_pending[path]) > 1:
            return
        threading.Thread(target=self._read_file_cover, args=(path,), daemon=True).start()

    def _read_file_cover(self, path):
        data = b""
        try:
            data = _cover_art.cover_bytes_for_file(path) or b""
        except Exception:  # noqa: BLE001
            data = b""
        self._file_cover_ready.emit(path, data)

    def _on_file_cover(self, path, data):
        pm = QPixmap()
        ok = bool(data) and pm.loadFromData(bytes(data))
        self._cache_put(self._file_cover_cache, path,
                        self._shrink_cover(pm) if ok else None)
        for lab, size, song in self._file_cover_pending.pop(path, []):
            try:
                if ok:
                    lab.setPixmap(self._rounded(pm, size))
                else:
                    lab.setPixmap(self._placeholder(song, size))
            except RuntimeError:
                pass

    # ---------------------------------------------------------------- 动作
    def _refresh_bg(self):
        """主页右上角「刷新主页」：换背景图 + 强制重取全部项目封面。

        2026-11-18（用户）：不只是背景 —— 主页所有项目（最近播放 / 收藏 / 今日推荐 /
        猜你喜欢 / 歌单 / 榜单）的封面都要重新取一遍，此前失败或没取到的条目也要重试。
        做法是先清空内存缓存、丢掉四个数据池，再走 `refresh()` 重新取数与渲染：
        缺 `cover` 的条目会重新向平台补图，失败项按原有 1.2s / 2.4s 重试。
        """
        try:
            self._cover_cache.clear()
            # 本地文件封面的 `None` 负缓存也清掉，否则"确实没封面"的文件不会再读
            self._file_cover_cache.clear()
            self._file_cover_pending.clear()
            # 整池丢弃：让推荐/猜你喜欢/歌单/榜单重新向平台取数（缺图条目随之重补）
            self._rec_pool = []
            self._like_pool = []
            self._like_pos = 0
            self._pl_pool = []
            self._charts_pool = []
            self.refresh()
            self.shell.refresh_wallpaper()
        except Exception:  # noqa: BLE001
            pass

    def _sync_bg_icon(self):
        """刷新主页按钮的图标（§8.287）：深色底用白图标、浅色底用黑图标。

        图标走 `assets/Icons/rotate_cw_{black,white}.png`（与信息面板「重新匹配歌词」
        同一套主图标），换主题时必须重取，否则深底上压深色图标等于看不见。
        """
        try:
            self.btn_bg.setIcon(QIcon(main_icon_path("rotate_cw", bool(self.dark))))
        except Exception:  # noqa: BLE001
            pass

    def _play(self, song):
        if not song or self.shell is None:
            return
        try:
            self.shell.play_home_song(dict(song))
        except Exception:  # noqa: BLE001
            pass

    def _open_playlist(self, pl):
        if not pl or self.shell is None:
            return
        try:
            self.shell.open_playlist(pl.get("platform"), dict(pl))
        except Exception:  # noqa: BLE001
            pass

    def _on_search(self):
        kw = (self.edit.text() or "").strip()
        try:
            self.shell.open_search(kw)
        except Exception:  # noqa: BLE001
            pass

    def _open_chart(self):
        try:
            self.shell.open_chart()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 主题
    def set_dark_mode(self, dark):
        self.dark = bool(dark)
        c = _theme.theme_colors(self.dark)
        fg, sub = _hex(c["fg"]), _hex(c["sub"])
        panel, border = _hex(c["panel"]), _hex(c["border"])
        accent = _hex(c["accent"])
        scroll, scroll_hover = _hex(c["scroll"]), _hex(c["scroll_hover"])
        a = QColor(accent)
        hover = f"rgba({a.red()},{a.green()},{a.blue()},0.14)"
        input_bg = panel
        _page_bg = _theme.surface_css(self.dark, "panel",
                                     0.40 if self.dark else 0.30)
        self.setStyleSheet(
            f"QWidget#homeRoot {{ background:{_page_bg}; }}"
            "QWidget#homeBody { background:transparent; }"
            f"QLabel#homeGreeting {{ color:{fg}; font-size:22px; font-weight:bold; }}"
            f"QLabel#homeSub {{ color:{sub}; font-size:13px; }}"
            f"QLabel#homeSection {{ color:{fg}; font-size:16px; font-weight:bold; }}"
            f"QLabel#homeHint {{ color:{sub}; font-size:12px; padding:4px 2px; }}"
            f"QLabel#homeCardName {{ color:{fg}; font-size:12px; }}"
            f"QLabel#homeCardArtist {{ color:{sub}; font-size:11px; }}"
            f"QLabel#homeCardCover {{ background:{panel}; border-radius:10px; }}"
            f"QLineEdit#homeSearch {{ background:{input_bg}; color:{fg};"
            f" border:1px solid {border}; border-radius:18px; padding:8px 16px;"
            f" font-size:14px; }}"
            f"QLineEdit#homeSearch:focus {{ border-color:{accent}; }}"
            f"QPushButton#homeSearchBtn {{ background:{accent}; color:#ffffff;"
            f" border:none; border-radius:18px; padding:8px 22px; font-size:14px; }}"
            f"QPushButton#homeSearchBtn:hover {{ background:{accent}; }}"
            # §8.309（用户）：显式给字色 —— 原来只写了背景/边框，`color` 落回调色板的
            # ButtonText（黑夜模式仍是黑），「换一批」「进入榜单列表」就成了黑字。
            f"QPushButton#homeLink {{ background:transparent; border:none;"
            f" color:{fg}; padding:0; }}"
            f"QPushButton#homeLink:hover {{ background:{hover}; color:{accent};"
            " border-radius:13px; }"
            f"QPushButton#homeRow {{ background:transparent; border:none;"
            f" color:{fg}; text-align:left; padding:6px 8px; border-radius:6px;"
            f" font-size:12px; }}"
            f"QPushButton#homeRow:hover {{ background:{hover}; color:{accent}; }}"
            f"QFrame#homeCard {{ background:transparent; border-radius:10px; }}"
            f"QFrame#homeCard:hover {{ background:{hover}; }}"
            "QScrollArea, QScrollArea > QWidget > QWidget { background:transparent;"
            " border:none; }"
            # 超窄滚动条：与本地/在线列表同款（6px、3px 圆角、30px 最小滑块、无箭头）
            "QScrollArea QScrollBar:vertical { background:transparent; width:6px;"
            " margin:0; border:none; }"
            f"QScrollArea QScrollBar::handle:vertical {{ background:{scroll};"
            " border-radius:3px; min-height:30px; }"
            f"QScrollArea QScrollBar::handle:vertical:hover {{"
            f" background:{scroll_hover}; }}"
            "QScrollArea QScrollBar::add-line:vertical,"
            " QScrollArea QScrollBar::sub-line:vertical { height:0;"
            " background:transparent; border:none; }"
            "QScrollArea QScrollBar::add-page:vertical,"
            " QScrollArea QScrollBar::sub-page:vertical { background:transparent; }"
        )
        self._sync_bg_icon()      # §8.287：图标分黑/白两套，跟着主题重取
        try:
            self.scroll.viewport().setAutoFillBackground(False)
        except Exception:  # noqa: BLE001
            pass
        self.update()

    # ---------------------------------------------------------------- 工具
    @staticmethod
    def _clear(layout):
        while layout.count():
            it = layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
