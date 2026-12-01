# -*- coding: utf-8 -*-
"""「排行榜」页的交互逻辑（2.0 M1b 从 OnlineMusicDialog 原样搬出）。方法体未改动；名字解析依赖 `inject_from()`。"""

import hashlib
import json
import os
import sys as _sys
import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFont, QFontMetrics, QLinearGradient

import config

try:
    from core import artist_cover as _artist_cover
except ImportError:  # pragma: no cover
    import artist_cover as _artist_cover


class _ChartCoverSignals(QObject):
    """后台取封面 → 主线程贴图（Qt 信号跨线程安全）。"""

    ready = Signal(str, object)


# 测试会把宿主的 `_SimpleWorker` 换成录制桩；这里必须**动态**取属性，不能吃注入时的快照。
_HOST = _sys.modules.get("ui_online_music") or _sys.modules.get("ui.ui_online_music")


def _simple_worker(*args, **kwargs):
    cls = getattr(_HOST, "_SimpleWorker", None) if _HOST is not None else None
    if cls is None:
        cls = globals()["_SimpleWorker"]
    return cls(*args, **kwargs)


_INJECTED = False


def inject_from(module_globals):
    """把 `ui_online_music` 的模块级名字注入到本模块（幂等）。"""
    global _INJECTED
    if _INJECTED:
        return
    g = globals()
    for k, v in module_globals.items():
        if k.startswith("__"):
            continue
        g.setdefault(k, v)
    _INJECTED = True


class ChartPageMixin:
    def _build_chart_page(self):
        return _pages.build_chart_page(self)
    def _chart_board_name(self) -> str:
        """左栏当前选中的榜单名（供状态栏文案用；取不到就退回 id）"""
        lw = getattr(self, "chart_board_list", None)
        if lw is not None:
            it = lw.currentItem()
            if it is not None:
                return it.text()
        return self._chart_board

    def _chart_show_grid(self):
        stack = getattr(self, "chart_stack", None)
        if stack is not None:
            stack.setCurrentIndex(0)
            QTimer.singleShot(0, self._chart_fetch_visible_covers)

    def _chart_show_songs(self):
        stack = getattr(self, "chart_stack", None)
        if stack is not None:
            stack.setCurrentIndex(1)

    def _refresh_chart_boards(self):
        """拉当前平台的榜单清单。清单在 bridge 侧是静态表 —— 快、且不依赖音源加载。"""
        lw = getattr(self, "chart_board_list", None)
        if lw is None:
            return
        self._boards_token += 1
        # 换平台/重拉清单时也把"取歌"令牌推进一格：在途的旧平台响应不能灌进新网格
        self._chart_token += 1
        lw.clear()
        self.chart_list.clear()
        self._chart_board = ""
        self._chart_boards = []
        self._chart_loading = False
        self._chart_info_init()
        self._chart_info_timer.stop()
        self._chart_info_item = None
        self._chart_info_mode = False
        self._chart_show_grid()
        lbl = getattr(self, "lbl_chart_detail", None)
        if lbl is not None:
            lbl.setText("")
        # §2026-09-23 第 4 轮缓存：清单是静态表，取过一次就够（同一进程内不再发请求）
        hit = self._mem_get(("charts", self._chart_source))
        if hit is not None:
            self._on_boards_done(self._boards_token, hit)
            return
        self.lbl_status.setText("正在获取排行榜清单...")
        _simple_worker(self._boards_token, "charts",
                      platform=self._chart_source).start()

    def _on_chart_platform_changed(self, *_a):
        src = self.combo_chart_platform.currentData()
        if not src:
            return
        self._chart_source = str(src)
        self._refresh_chart_boards()

    def open_chart_board(self, platform, board_id):
        """主页排行榜卡：切到该平台并选中指定榜（清单异步到达后自动选）。"""
        self._chart_pending_board = str(board_id or "")
        idx = self.combo_chart_platform.findData(str(platform or ""))
        if idx >= 0 and idx != self.combo_chart_platform.currentIndex():
            self.combo_chart_platform.setCurrentIndex(idx)   # 触发清单刷新
        else:
            if idx >= 0:
                self._chart_source = str(platform)
            self._refresh_chart_boards()

    def _on_boards_done(self, token, result):
        if token != self._boards_token:
            return
        lw = getattr(self, "chart_board_list", None)
        if lw is None:
            return
        lw.clear()
        self._chart_boards = []
        if isinstance(result, Exception):
            self.lbl_status.setText(f"排行榜清单获取失败：{result}")
            return
        boards = result or []
        self._mem_put(("charts", self._chart_source), boards)   # §2026-09-23 第 4 轮缓存
        self._chart_boards = list(boards)
        self._chart_render_grid(boards)
        if not boards:
            self.lbl_status.setText(
                f"{_PLATFORM_NAMES.get(self._chart_source, self._chart_source)} 没有可用排行榜")
            return
        # 2026-11-10：主页点某张榜 → 清单到达后直接打开它；
        # 2026-11-11（用户改版）：平时停留在网格页，但后台预取第一张榜的歌，
        # 用户点第一张时秒开（探针/旧逻辑也仍能看到 chart_list 有内容）。
        pend = str(getattr(self, "_chart_pending_board", "") or "")
        self._chart_pending_board = ""
        target = 0
        if pend:
            for i in range(lw.count()):
                if str(lw.item(i).data(Qt.UserRole) or "") == pend:
                    target = i
                    break
        lw.setCurrentRow(target)
        # 主页直达 → 真正打开详情；平时只在后台预取第一张，停留在网格、也不改状态栏文案。
        self._on_board_clicked(lw.item(target), show=bool(pend))

    # ------------------------------------- 排行榜：网格卡片（2026-11-11 用户改版）

    def _chart_card_pix(self, name=""):
        """榜单卡兜底封面：主题渐变强调色 + 榜单名称（取不到图片时用）。"""
        name = str(name or "")
        key = (bool(getattr(self, "dark", True)), str(self._chart_source), name)
        cache = getattr(self, "_chart_card_cache", None)
        if cache is None:
            cache = {}
            self._chart_card_cache = cache
        if key in cache:
            return cache[key]
        c = self._theme_colors()
        base = QColor(c["panel"])
        accent = QColor(c["accent"])
        pm = QPixmap(_PL_COVER_W, _PL_COVER_H)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, _PL_COVER_W, _PL_COVER_H),
                            _PL_COVER_RADIUS, _PL_COVER_RADIUS)
        p.setClipPath(path)
        grad = QLinearGradient(0, 0, _PL_COVER_W, _PL_COVER_H)
        if bool(getattr(self, "dark", True)):
            grad.setColorAt(0.0, base.lighter(150))
            grad.setColorAt(1.0, accent.darker(165))
        else:
            grad.setColorAt(0.0, base.darker(115))
            grad.setColorAt(1.0, accent.lighter(125))
        p.fillRect(0, 0, _PL_COVER_W, _PL_COVER_H, grad)
        # 图片中间显示榜单名称（最多两行，放不下第二行右侧省略）
        f = QFont()
        f.setPixelSize(14)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        fm = QFontMetrics(f)
        max_w = _PL_COVER_W - 20
        if fm.horizontalAdvance(name) <= max_w:
            lines = [name]
        else:
            cut = len(name)
            for i in range(1, len(name)):
                if fm.horizontalAdvance(name[:i]) > max_w:
                    cut = max(1, i - 1)
                    break
            lines = [name[:cut],
                     fm.elidedText(name[cut:], Qt.ElideRight, max_w)]
        dark = bool(getattr(self, "dark", True))
        p.setPen(QColor(255, 255, 255, 235) if dark else QColor(c["fg"]))
        lh = fm.height()
        y = (_PL_COVER_H - lh * len(lines)) // 2
        for line in lines:
            p.drawText(QRectF(10, y, max_w, lh), Qt.AlignCenter, line)
            y += lh
        p.end()
        cache[key] = pm
        return pm

    def _apply_chart_card_style(self, card):
        c = self._theme_colors()
        card.setStyleSheet(
            f"QLabel#chartCardTitle {{ color:{c['fg'].name()}; font-size:12px; }}"
            f"QLabel#chartCardSub {{ color:{c['sub'].name()}; font-size:11px; }}")

    def _make_chart_card(self, board):
        """一张榜单卡：封面格 + 榜名 +「平台 · 榜单」。"""
        card = QWidget()
        card.setObjectName("chartCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)
        key = f"{self._chart_source}:{board.get('id')}"
        cover = QLabel()
        cover.setObjectName("chartCardCover")
        cover.setFixedSize(_PL_COVER_W, _PL_COVER_H)
        cover.setAlignment(Qt.AlignCenter)
        cover.setProperty("coverBoard", key)
        cached = getattr(self, "_chart_covers", {}).get(key)
        cover.setPixmap(cached if cached is not None
                        else self._chart_card_pix(str(board.get("name") or "")))
        lay.addWidget(cover, 0, Qt.AlignHCenter)
        name = str(board.get("name") or "")
        title = _ElideLabel(name)
        title.setObjectName("chartCardTitle")
        title.setFixedWidth(_PL_COVER_W)
        lay.addWidget(title)
        plat = _PLATFORM_NAMES.get(self._chart_source, self._chart_source)
        sub = _ElideLabel(f"{plat} · 榜单")
        sub.setObjectName("chartCardSub")
        sub.setFixedWidth(_PL_COVER_W)
        lay.addWidget(sub)
        card.setToolTip(f"{name}\n平台：{plat}\n单击选中，双击进入榜单")
        self._apply_chart_card_style(card)
        return card

    def _chart_render_grid(self, boards):
        lw = getattr(self, "chart_board_list", None)
        if lw is None:
            return
        self._chart_cover_init()
        lw.clear()
        for b in boards:
            name = str(b.get("name") or "")
            it = QListWidgetItem(name)
            it.setData(Qt.UserRole, str(b.get("id") or ""))
            it.setToolTip(name)          # 长名字悬浮看全名
            it.setSizeHint(QSize(_PL_CELL_W, _PL_CELL_H))
            lw.addItem(it)
            lw.setItemWidget(it, self._make_chart_card(b))
        # 滚动到哪、取到哪的封面（先让布局跑一轮，visualItemRect 才有正确坐标）
        try:
            if not getattr(self, "_chart_cover_scroll", False):
                lw.verticalScrollBar().valueChanged.connect(
                    self._chart_fetch_visible_covers)
                self._chart_cover_scroll = True
        except Exception:  # noqa: BLE001
            pass
        QTimer.singleShot(0, self._chart_fetch_visible_covers)

    # ------------------------------------- 排行榜：封面（2026-11-11 用户）
    def _chart_cover_init(self):
        if getattr(self, "_chart_covers", None) is None:
            self._chart_covers = {}
        if getattr(self, "_chart_cover_urls", None) is None:
            self._chart_cover_urls = {}
        if getattr(self, "_chart_cover_pending", None) is None:
            self._chart_cover_pending = set()
        if getattr(self, "_chart_cover_sem", None) is None:
            self._chart_cover_sem = threading.Semaphore(4)
        if getattr(self, "_chart_cover_signals", None) is None:
            self._chart_cover_signals = _ChartCoverSignals(self)
            self._chart_cover_signals.ready.connect(self._on_chart_cover)
        if not hasattr(self, "_chart_home_covers"):
            # 首页已经取过的六张榜：直接当种子，省掉一次 chart 请求、也保证首屏秒出
            self._chart_home_covers = {}
            try:
                path = os.path.join(config.AV_PERSIST_DIR, "cache", "home_charts.json")
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for it in (data or {}).get("items") or []:
                    p = str(it.get("platform") or "")
                    bid = str(it.get("id") or "")
                    u = str(it.get("cover") or "")
                    if p and bid and u:
                        key = f"{p}:{bid}"
                        self._chart_home_covers[key] = u
                        self._chart_cover_urls.setdefault(key, u)
            except Exception:  # noqa: BLE001
                self._chart_home_covers = {}

    def _home_cover_bytes(self, url):
        """首页封面磁盘缓存（同一 URL 直接复用，不再下一次）。"""
        try:
            p = os.path.join(config.AV_PERSIST_DIR, "cache", "home_covers",
                             hashlib.sha1(str(url).encode("utf-8")).hexdigest() + ".img")
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    return f.read()
        except Exception:  # noqa: BLE001
            pass
        return b""

    def _chart_fetch_visible_covers(self, *_a):
        """只给当前视口里的卡片取封面；滚动时再补下一批。"""
        try:
            if getattr(self, "chart_stack", None) is None \
                    or self.chart_stack.currentIndex() != 0:
                return
            lw = self.chart_board_list
            vp = lw.viewport().rect()
            for i in range(lw.count()):
                it = lw.item(i)
                rect = lw.visualItemRect(it)
                if rect.isEmpty() or not rect.intersects(vp):
                    continue
                bid = str(it.data(Qt.UserRole) or "")
                if not bid:
                    continue
                key = f"{self._chart_source}:{bid}"
                self._chart_start_cover(key, self._chart_source, bid)
        except RuntimeError:
            return

    def _chart_start_cover(self, key, platform, bid, url=""):
        """后台取一张榜的封面：首页快照/磁盘缓存优先，其次 chart(limit=1) + 图片下载。"""
        self._chart_cover_init()
        url = str(url or self._chart_cover_urls.get(key) or "")
        if url:
            self._chart_cover_urls[key] = url
        if key in self._chart_covers or key in self._chart_cover_pending:
            return
        self._chart_cover_pending.add(key)

        def fetch_bytes(u):
            if not u:
                return b""
            data = self._home_cover_bytes(u)
            if data:
                return data
            try:
                return _artist_cover.fetch(u) or b""
            except Exception:  # noqa: BLE001
                return b""

        def work():
            try:
                with self._chart_cover_sem:
                    u = url
                    data = fetch_bytes(u)
                    if not data:
                        # 榜单行没有封面（典型：酷我）或首页快照 URL 过期 → 向榜单接口
                        # 要一次最新结果；再没有就用 `/pic` 的平台原生封面兜底。
                        try:
                            songs = lxbridge.chart(platform, bid, limit=1)
                            first = (songs[0] if songs else {}) or {}
                            u2 = str(first.get("cover") or "")
                            if not u2:
                                pic = lxbridge.fetch_pic(
                                    platform, str(first.get("id") or bid),
                                    name=first.get("name"),
                                    album_id=((first.get("extra") or {}).get("album_id")
                                              or None))
                                u2 = str((pic or {}).get("url") or "")
                            if u2 and u2 != u:
                                u = u2
                                data = fetch_bytes(u2)
                        except Exception:  # noqa: BLE001
                            pass
                    if u:
                        self._chart_cover_urls[key] = u
                self._chart_cover_signals.ready.emit(key, data)
            except RuntimeError:
                return
            except Exception:  # noqa: BLE001
                try:
                    self._chart_cover_signals.ready.emit(key, b"")
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=work, daemon=True, name="chart-cover").start()

    def _chart_fit_cover(self, pm):
        pm = pm.scaled(_PL_COVER_W, _PL_COVER_H, Qt.KeepAspectRatioByExpanding,
                       Qt.SmoothTransformation)
        x = max(0, (pm.width() - _PL_COVER_W) // 2)
        y = max(0, (pm.height() - _PL_COVER_H) // 2)
        pm = pm.copy(x, y, _PL_COVER_W, _PL_COVER_H)
        out = QPixmap(_PL_COVER_W, _PL_COVER_H)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, _PL_COVER_W, _PL_COVER_H),
                            _PL_COVER_RADIUS, _PL_COVER_RADIUS)
        p.setClipPath(path)
        p.drawPixmap(0, 0, pm)
        p.end()
        return out

    def _on_chart_cover(self, key, data):
        self._chart_cover_pending.discard(key)
        data = bytes(data or b"")
        if not data:
            return
        pm = QPixmap()
        if not pm.loadFromData(data) or pm.isNull():
            return
        pix = self._chart_fit_cover(pm)
        self._chart_covers[key] = pix
        lw = getattr(self, "chart_board_list", None)
        if lw is None:
            return
        for i in range(lw.count()):
            card = lw.itemWidget(lw.item(i))
            if card is None:
                continue
            lb = card.findChild(QLabel, "chartCardCover")
            if lb is not None and str(lb.property("coverBoard") or "") == key:
                lb.setPixmap(pix)

    def _chart_set_cover_url(self, platform, bid, url):
        url = str(url or "")
        if not url:
            return
        key = f"{platform}:{bid}"
        self._chart_cover_init()
        self._chart_cover_urls[key] = url
        self._chart_start_cover(key, platform, bid, url=url)

    def _apply_chart_theme(self):
        """排行榜网格/详情页的局部主题（网格卡片、标题、返回按钮）。"""
        c = self._theme_colors()
        grid = getattr(self, "chart_board_list", None)
        if grid is not None:
            grid.setStyleSheet(
                "QListWidget#chartGrid { background:transparent; border:none;"
                " outline:none; }"
                "QListWidget#chartGrid::item { background:transparent; padding:0px;"
                " border-radius:8px; }"
                f"QListWidget#chartGrid::item:hover {{"
                f" background:{c['tab_hover']}; }}"
                f"QListWidget#chartGrid::item:selected {{"
                f" background:{c['row_sel'].name()}; }}")
        lbl = getattr(self, "lbl_chart_detail", None)
        if lbl is not None:
            lbl.setStyleSheet(
                f"QLabel#chartDetailTitle {{ color:{c['fg'].name()};"
                f" font-size:15px; font-weight:600; }}")
        back = getattr(self, "btn_chart_back", None)
        if back is not None:
            back.setStyleSheet(
                f"QPushButton#chartBackBtn {{ background:transparent;"
                f" color:{c['sub'].name()}; border:none; border-radius:0;"
                f" padding:2px 10px; font-size:12px; }}"
                f"QPushButton#chartBackBtn:hover {{ background:transparent;"
                f" color:{c['accent'].name()}; }}")
        # 封面格是位图（渐变随主题变）→ 重画现有卡片
        self._chart_card_cache = {}
        boards = getattr(self, "_chart_boards", None)
        if grid is not None and boards and grid.count():
            cur = grid.currentItem()
            cur_id = str(cur.data(Qt.UserRole) or "") if cur is not None else ""
            self._chart_render_grid(boards)
            if cur_id:
                for i in range(grid.count()):
                    if str(grid.item(i).data(Qt.UserRole) or "") == cur_id:
                        grid.setCurrentRow(i)
                        break

    def _chart_info_init(self):
        if getattr(self, "_chart_info_timer", None) is None:
            self._chart_info_timer = QTimer(self)
            self._chart_info_timer.setSingleShot(True)
            self._chart_info_timer.setInterval(280)     # 连点卡片时只取最后一张
            self._chart_info_timer.timeout.connect(self._chart_info_fire)
            self._chart_info_item = None
            self._chart_info_mode = False

    def _chart_info_text(self, name, count):
        plat = _PLATFORM_NAMES.get(self._chart_source, self._chart_source)
        return f"《{name}》｜{plat} · 榜单｜共 {count} 首，双击进入"

    def _on_chart_card_clicked(self, item):
        """单击选中：状态栏显示榜单信息（名称 / 平台 / 歌曲数）。"""
        if item is None:
            return
        self._chart_info_init()
        bid = str(item.data(Qt.UserRole) or "")
        if not bid:
            return
        self.chart_board_list.setCurrentItem(item)
        name = item.text() or bid
        songs = self._mem_get(("chart", self._chart_source, bid))
        if songs is not None:
            self.lbl_status.setText(self._chart_info_text(name, len(songs)))
            if songs:
                self._chart_set_cover_url(
                    self._chart_source, bid, str((songs[0] or {}).get("cover") or ""))
            return
        plat = _PLATFORM_NAMES.get(self._chart_source, self._chart_source)
        self.lbl_status.setText(f"《{name}》｜{plat} · 榜单｜正在获取歌曲信息…")
        self._chart_info_item = item
        self._chart_info_timer.start()

    def _chart_info_fire(self):
        """单击后稍等再拉一次歌曲信息（只填状态栏，不切页）。"""
        item = getattr(self, "_chart_info_item", None)
        if item is None:
            return
        try:
            if not self._chart_page.isVisible():
                return          # 已经切到别的页，别用迟到的信息覆盖别人的状态栏
        except Exception:  # noqa: BLE001
            pass
        try:
            bid = str(item.data(Qt.UserRole) or "")
            name = item.text()
        except RuntimeError:
            return
        if not bid:
            return
        self._chart_info_init()
        if bid == str(self._chart_board) and self.chart_list.count() > 0:
            self.lbl_status.setText(self._chart_info_text(name, self.chart_list.count()))
            self._chart_info_mode = False
            return
        self._chart_info_mode = True
        self._on_board_clicked(item, show=False)

    def _on_chart_card_activated(self, item):
        """双击 / 回车：进入该榜的歌曲页。"""
        self._chart_info_init()
        self._chart_info_timer.stop()
        self._chart_info_item = None
        self._chart_info_mode = False
        self._on_board_clicked(item, show=True)

    def _on_chart_board_menu(self, pos):
        """左栏榜单右键：播放此列表（2026-11-10 用户）。"""
        item = self.chart_board_list.itemAt(pos)
        if item is None:
            return
        m = QMenu(self)
        act = m.addAction("播放此列表")
        if m.exec(self.chart_board_list.mapToGlobal(pos)) is not act:
            return
        self.chart_board_list.setCurrentItem(item)
        if str(item.data(Qt.UserRole) or "") == str(getattr(self, "_chart_board", "")):
            # 这张榜已经加载好 → 直接整单播放；还在预取就等结果回来再播
            if self.chart_list.count() > 0:
                self._play_all_list(self.chart_list, self._chart_board_name())
            else:
                self._chart_autoplay = True
            return
        self._chart_autoplay = True
        self._on_board_clicked(item)

    def _on_chart_back(self):
        """从某张榜的歌返回榜单网格。"""
        self._chart_autoplay = False
        self._chart_info_init()
        self._chart_info_timer.stop()
        self._chart_info_item = None
        self._chart_info_mode = False
        self._chart_show_grid()
        self.lbl_status.setText(_PAGE_STATUS.get("chart", ""))

    def _on_board_clicked(self, item, show=True):
        """点一张榜 → 进入详情并取歌。同一张榜重复点不重取（clicked/activated 都会来）。

        `show=False` 只做后台预取（清单到达后预取第一张），不切页、不改状态栏。
        """
        if item is None:
            return
        bid = str(item.data(Qt.UserRole) or "")
        if not bid:
            return
        self.chart_board_list.setCurrentItem(item)
        name = item.text() or bid
        if show:
            self._chart_info_init()
            self._chart_info_timer.stop()
            self._chart_info_item = None
            self._chart_info_mode = False
            lbl = getattr(self, "lbl_chart_detail", None)
            if lbl is not None:
                lbl.setText(name)
            self._chart_show_songs()
        if bid == str(self._chart_board) and (
                self.chart_list.count() > 0 or getattr(self, "_chart_loading", False)):
            return
        self._chart_board = bid
        self._chart_token += 1
        self._chart_loading = True
        self.chart_list.clear()
        # §2026-09-23 第 4 轮缓存：同一张榜（同一进程内）取过一次就不再联网，秒开
        hit = self._mem_get(("chart", self._chart_source, self._chart_board))
        if hit is not None:
            self._on_chart_done(self._chart_token, hit)
            return
        if show:
            self.lbl_status.setText(f"正在加载《{name}》...")
        _simple_worker(self._chart_token, "chart", platform=self._chart_source,
                      board=self._chart_board, limit=_CHART_LIMIT).start()

    def _on_chart_done(self, token, result):
        if token != self._chart_token:
            return
        self._chart_loading = False
        self.chart_list.clear()
        detail_visible = bool(getattr(self, "chart_stack", None) is not None
                              and self.chart_stack.currentIndex() == 1)
        try:
            page_visible = self._chart_page.isVisible()
        except Exception:  # noqa: BLE001
            page_visible = True
        if isinstance(result, Exception):
            self._chart_autoplay = False
            if detail_visible and page_visible:
                self.lbl_status.setText(f"排行榜加载失败：{result}")
            elif getattr(self, "_chart_info_mode", False):
                self._chart_info_mode = False
                if page_visible:
                    plat = _PLATFORM_NAMES.get(self._chart_source, self._chart_source)
                    self.lbl_status.setText(
                        f"《{self._chart_board_name()}》｜{plat} · 榜单｜获取歌曲失败")
            return
        songs = result or []
        self._mem_put(("chart", self._chart_source, self._chart_board), songs)  # §第 4 轮缓存
        if not songs:
            self._chart_autoplay = False
            if detail_visible and page_visible:
                self.lbl_status.setText(f"《{self._chart_board_name()}》没有取到歌曲")
            elif getattr(self, "_chart_info_mode", False):
                self._chart_info_mode = False
                if page_visible:
                    plat = _PLATFORM_NAMES.get(self._chart_source, self._chart_source)
                    self.lbl_status.setText(
                        f"《{self._chart_board_name()}》｜{plat} · 榜单｜暂无歌曲")
            return
        # 榜单里各平台是固定的（单平台），所以**不标平台小标签**（与单平台搜索同一口径）
        self._populate_song_list(self.chart_list, songs, show_plat=False)
        # 顺手拿第一首的封面给网格卡（首页取过的那六张会命中同一份磁盘缓存）
        self._chart_set_cover_url(
            self._chart_source, self._chart_board,
            str((songs[0] or {}).get("cover") or ""))
        if detail_visible:
            self._chart_info_mode = False
            if page_visible:
                self.lbl_status.setText(
                    f"《{self._chart_board_name()}》共 {len(songs)} 首，双击播放")
        elif getattr(self, "_chart_info_mode", False):
            self._chart_info_mode = False
            if page_visible:
                self.lbl_status.setText(
                    self._chart_info_text(self._chart_board_name(), len(songs)))
        # 2026-11-10：右键「播放此列表」→ 等歌曲到了再整单播放
        if getattr(self, "_chart_autoplay", False):
            self._chart_autoplay = False
            self._play_all_list(self.chart_list, self._chart_board_name())
