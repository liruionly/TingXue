# -*- coding: utf-8 -*-
"""「歌单」页的交互逻辑（2.0 M1b 从 OnlineMusicDialog 原样搬出）。含分类/排序/分页/详情/收藏等全部 `_pl*` 方法，方法体未改动。名字解析依赖 `inject_from()`。"""

import sys as _sys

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


class PlaylistPageMixin:
    def _build_playlist_page(self):
        return _pages.build_playlist_page(self)
    def _make_pl_page_btn(self, text, slot):
        """左栏底部那个紧凑页码按钮（22px 见方，130px 里放 5 个正好）。"""
        b = QPushButton(text)
        b.setObjectName("plPageBtn")
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedSize(22, 22)
        b.clicked.connect(slot)
        return b

    def _make_pl_sort_btn(self, text, key):
        """一个排序按钮（点哪个哪个选中，且立即重拉列表）。"""
        b = QPushButton(text)
        b.setObjectName("plSort")
        b.setCheckable(True)
        b.setFixedHeight(26)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda _=False, k=key: self._on_pl_sort(k))
        return b

    def _pl_build_sort_btns(self):
        """按**平台给的排序表**重建那一排按钮。

        用户（§2026-09-23 第 4 轮）："榜单-酷狗平台缺了推荐、热藏、飙升三个排序分类，
        顺序应该是：推荐、最热、最新、热藏、飙升。（放置缺少的这三个按钮空间应该够）；
        腾讯音乐缺了推荐这个排序分类，顺序为：推荐、最热、最新。"
        —— 前一条照做（酷狗 5 个，与洛雪 `sortList` 完全一致）；后一条**做不到**：
        实测腾讯 `order` 只有 `5`/`2` 两个值能出结果，其余值一律 `total=0`，而且
        **省略 order 与 order=5 返回完全一样** —— 所以腾讯没有"推荐"这个排序，
        洛雪的 tx `sortList` 也只有最热/最新两个。这里照实给两个，
        不造一个点起来跟"最热"一模一样的假按钮（详见 bridge 的 `PL_SORT_LIST` 注释）。
        """
        for b, _sid in self._pl_sort_btns:
            self._pl_sort_bar.removeWidget(b)
            b.setParent(None)
            b.deleteLater()
        self._pl_sort_btns = []
        ids = [str(s.get("id") or "") for s in self._pl_sorts]
        if self._pl_sort not in ids:
            self._pl_sort = ids[0] if ids else ""
        for s in self._pl_sorts:
            sid = str(s.get("id") or "")
            b = self._make_pl_sort_btn(str(s.get("name") or sid), sid)
            b.setChecked(sid == self._pl_sort)
            self._pl_sort_bar.addWidget(b)
            self._pl_sort_btns.append((b, sid))

    # ------------------------------------------- §2026-09-23 第 3 轮「歌单」页（数据加载）

    def _pl_load_tags(self):
        """拉当前平台的"分类分组"（切进歌单页 / 切平台时）。"""
        self._pl_ready = True
        self._pltags_token += 1
        # §2026-09-23 第 4 轮缓存：分类分组（组名/标签/排序）一次就够
        hit = self._mem_get(("pltags", self._pl_platform))
        if hit is not None:
            self._on_pl_tags_done(self._pltags_token, hit)
            return
        self.lbl_status.setText("正在获取歌单分类...")
        _simple_worker(self._pltags_token, "pltags", platform=self._pl_platform).start()

    def _on_pl_tags_done(self, token, result):
        if token != self._pltags_token:
            return
        if isinstance(result, Exception):
            write_log(f"[在线音乐] 歌单分类获取失败（{self._pl_platform}）：{result}")
            self.lbl_status.setText(f"歌单分类获取失败：{result}")
            return
        res = result or {}
        self._pl_groups = res.get("groups") or []
        self._pl_sorts = res.get("sorts") or []
        self._mem_put(("pltags", self._pl_platform), res)     # §2026-09-23 第 4 轮缓存
        # 排序按钮按平台重建（酷狗 5 个 / 网易 1 个），顺带把不合法的当前值拉回第一项
        self._pl_build_sort_btns()
        # 分类抽屉按新平台重建；当前分类若不在新平台的分类表里 → 回到第一组第一项
        self._pl_rebuild_cat_popup()
        if not self._pl_cat_selected_valid():
            self._on_pl_cat_pick("", "", "默认")
        else:
            self._pl_load_list()

    def _on_pl_platform_changed(self, *_a):
        src = self.combo_pl_platform.currentData()
        if not src:
            return
        self._pl_platform = str(src)
        self._pl_page = 1
        self._pl_playlist = ""
        self._pl_reset_browse()
        self._pl_load_tags()

    def _pl_reset_browse(self):
        """回到"分类浏览第 1 页"：清搜索态、清返回栈、清详情页（换平台/分类时用）。"""
        self._pl_kind = "browse"
        self._pl_search_kw = ""
        self._pl_search_total = 0
        self._pl_cur_res = None
        self._pl_nav = []
        self.pl_grid.clear()
        self.pl_song_list.clear()
        self.lbl_pl_detail.setText("")
        self.lbl_pl_empty.setVisible(False)
        self._pl_show_grid()

    def _pl_clear_detail(self):
        """离开"某个歌单的详情"：清标题与歌单歌曲列表（换分类/平台/新搜索时）。"""
        self.pl_song_list.clear()
        self.lbl_pl_detail.setText("")
        self._pl_playlist = ""

    def _pl_apply_catalog(self, group, tag, tag_name):
        """选中一个分类（抽屉里点 chip）→ 收起抽屉、回到第 1 页重拉。"""
        self._pl_group = str(group or "")
        self._pl_tag = str(tag or "")
        self._pl_tag_name = str(tag_name or "")
        self.btn_pl_cat.setText(self._pl_tag_name or "默认")
        try:
            self._pl_cat_popup.hide()
        except Exception:  # noqa: BLE001
            pass
        self._pl_page = 1
        self._pl_nav = []           # 换分类 = 新的一轮浏览，之前的返回记录作废
        self._pl_kind = "browse"
        self._pl_search_kw = ""
        self._pl_clear_detail()
        self._pl_show_grid()
        self._pl_load_list()

    def _pl_rebuild_cat_popup(self):
        """把抽屉内容重建成"默认 + 每个分组一行 chips"（对齐洛雪的分类浮层）。"""
        lay = self._pl_cat_body
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
            elif it.layout() is not None:
                self._clear_layout(it.layout())
        self._pl_cat_widgets = []

        btn = self._make_pl_cat_chip("默认", "")
        btn.clicked.connect(lambda _=False: self._on_pl_cat_pick("", "", "默认"))
        row0 = QHBoxLayout()
        row0.setContentsMargins(0, 0, 0, 0)
        row0.setSpacing(6)
        row0.addWidget(btn)
        row0.addStretch(1)
        self._pl_cat_body.addLayout(row0)

        for g in (self._pl_groups or []):
            gname = str(g.get("name") or "")
            items = g.get("list") or []
            if not items:
                continue
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(6)
            lbl = QLabel(gname)
            lbl.setObjectName("plCatGroup")
            lbl.setFixedWidth(64)
            lbl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            hl.addWidget(lbl, 0, Qt.AlignTop)
            # §2026-11-08 第七轮（用户："分类列表太宽了，都快出屏幕，高度没什么限制，
            # 可以每个小分类满 8 个就换行"）：每组 chip 一行最多 8 个，超出就换行 ——
            # 抽屉宽度收窄到约 8 个 chip，高度随行数自然增长。
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(6)
            for start in range(0, len(items), 8):
                line = QHBoxLayout()
                line.setContentsMargins(0, 0, 0, 0)
                line.setSpacing(6)
                for it in items[start:start + 8]:
                    nm = str(it.get("name") or "")
                    tid = str(it.get("id") or "")
                    b = self._make_pl_cat_chip(nm, gname)
                    b.clicked.connect(
                        lambda _=False, g=gname, i=tid, n=nm: self._on_pl_cat_pick(g, i, n))
                    line.addWidget(b)
                line.addStretch(1)
                col.addLayout(line)
            hl.addLayout(col, 1)
            self._pl_cat_body.addWidget(row)
        self._pl_cat_body.addStretch(1)
        self._pl_refresh_cat_checked()

    def _clear_layout(self, lay):
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
            elif it.layout() is not None:
                self._clear_layout(it.layout())

    def _make_pl_cat_chip(self, text, group):
        b = QPushButton(text)
        b.setObjectName("plCatChip")
        b.setCheckable(True)
        b.setFixedHeight(24)
        b.setCursor(Qt.PointingHandCursor)
        # 用户 2026-11-08：按钮两端的半圆与中间之间出现"缝隙" —— 那是 Qt 画的焦点虚线框。
        # chip 只用于鼠标点选，直接不要焦点，虚线框就不再出现。
        b.setFocusPolicy(Qt.NoFocus)
        self._pl_cat_widgets.append((b, group, text))
        return b

    def _pl_refresh_cat_checked(self):
        for b, g, t in self._pl_cat_widgets:
            cur = (not g and not self._pl_tag and (self._pl_tag_name or "默认") == "默认")
            if g:
                cur = (g == self._pl_group) and (t == self._pl_tag_name)
            b.setChecked(bool(cur))

    def _on_pl_cat_pick(self, group, tag, tag_name):
        # 默认：取第一组的第一个标签（各平台接口都认"全部"）
        if not group and not tag:
            g0 = (self._pl_groups or [{}])[0]
            lst0 = g0.get("list") or [{}]
            group = str(g0.get("name") or "")
            tag = str((lst0[0] or {}).get("id") or "")
            tag_name = str((lst0[0] or {}).get("name") or "默认")
        self._pl_apply_catalog(group, tag, tag_name)

    def _set_pl_cat_arrow(self, opened):
        """§8.293（用户）：分类按钮的下拉箭头 —— 抽屉开着朝上，收起朝下；随主题取色。"""
        btn = getattr(self, "btn_pl_cat", None)
        if btn is None:
            return
        from utils import main_icon_path
        btn.setIcon(QIcon(main_icon_path(
            "chevron_up" if opened else "chevron_down",
            bool(getattr(self, "dark", True)))))

    def _on_pl_cat_open(self):
        """点分类按钮 → 在按钮下方弹出抽屉（宽高按内容算，每行最多 8 个 chip）。"""
        if not self._pl_cat_widgets:
            self._pl_rebuild_cat_popup()
        self._pl_refresh_cat_checked()
        # §2026-11-08（用户："抽屉选择窗口偏小，部分内容被截断，能否根据内容决定窗口尺寸"）：
        # 宽高都按**内容**算（不再固定 560/320 两个上限），只在屏幕可用区域内夹一下。
        _inner = self._pl_cat_scroll.widget()
        try:
            _ih = _inner.sizeHint()
            _w = _ih.width() + 34          # 内边距 20 + 竖直滚动条 8 + 边框余量
            _h = _ih.height() + 26         # 上下内边距 18 + 边框余量
        except Exception:  # noqa: BLE001
            _w, _h = 420, 260
        _scr = None
        try:
            _scr = self.screen() or self.window().screen()
        except Exception:  # noqa: BLE001
            _scr = None
        _avail_w, _avail_h = 1920, 900
        if _scr is not None:
            _ag = _scr.availableGeometry()
            _avail_w, _avail_h = _ag.width(), _ag.height()
        w = max(320, min(_w, _avail_w - 16))
        h = max(120, min(_h, _avail_h - 60))
        self._pl_cat_popup.setFixedSize(w, h)
        _p = self.btn_pl_cat.mapToGlobal(QPoint(0, self.btn_pl_cat.height() + 4))
        if _scr is not None:
            # 抽屉按内容撑高后可能顶出屏幕底/右边 → 往回收，保证整块可见
            if _p.y() + h > _ag.bottom():
                _p.setY(max(_ag.top(), _ag.bottom() - h))
            if _p.x() + w > _ag.right():
                _p.setX(max(_ag.left(), _ag.right() - w))
        self._pl_cat_popup.move(_p)
        self._pl_cat_popup.show()

    def _on_pl_sort(self, sid):
        self._pl_sort = str(sid or "")
        for b, s in self._pl_sort_btns:
            b.setChecked(s == self._pl_sort)
        self._pl_page = 1
        self._pl_nav = []
        self._pl_kind = "browse"
        self._pl_search_kw = ""
        self._pl_clear_detail()
        self._pl_show_grid()
        self._pl_load_list()

    def _pl_drop_session(self):
        """歌单页**换了列表**（换分类 / 翻页 / 换歌单）→ 正在跑的续播会话就此结束。

        为什么在这里主动结束、而不等 `_sess_resync` 兜底：换列表时右栏会被清空重建，
        等兜底的话会先撞上"列表空了"那条分支，状态栏说的是"列表已空"——
        用户看到的原因跟实际做的事（换了列表）对不上。这里给准确的说法。
        """
        if self._fav_session and self._sess_source == "playlist":
            write_log("[在线音乐] 歌单列表已切换 → 结束续播会话")
            self.lbl_status.setText("列表已切换，续播已停止")
            self._end_fav_session()

    def _pl_cat_selected_valid(self):
        """当前 `(_pl_group, _pl_tag)` 还在新平台的分类表里吗（换平台时校验用）。"""
        for g in (self._pl_groups or []):
            if str(g.get("name") or "") != str(self._pl_group or ""):
                continue
            for it in (g.get("list") or []):
                if str(it.get("id") or "") == str(self._pl_tag or ""):
                    return True
        return False

    def _pl_load_list(self, keep_session=False):
        """拉"当前分类 + 当前排序 + 当前页"的歌单（填进封面网格）。

        `keep_session=True`：窗口缩放导致的**同一列表重排**，不要结束正在续播的歌单会话
        （`_pl_drop_session` 只该在真正换列表/换页时用）。
        """
        if not keep_session:
            self._pl_drop_session()
        self._pl_kind = "browse"
        self._pl_search_kw = ""
        self._pllist_token += 1
        self._pl_show_grid()
        self.pl_song_list.clear()
        self.lbl_pl_detail.setText("")
        self._pl_playlist = ""
        # §2026-11-08：每页条数按网格视口算（整行整列），随请求一起发给桥接
        limit = self._pl_limit = self._pl_page_size()
        self._pl_req_limit = limit
        # §2026-09-23 第 4 轮缓存：翻回去看过的页、来回换分类都不再联网
        # （键里带上 limit：窗口尺寸变了，同页码装的不是同一批歌单）
        hit = self._mem_get(("pllist", self._pl_platform, self._pl_group,
                             self._pl_tag, self._pl_sort, int(self._pl_page), limit))
        if hit is not None:
            self._on_pl_list_done(self._pllist_token, hit)
            return
        _which = self._pl_tag_name.strip() or "热门推荐"
        self.lbl_status.setText(f"正在获取歌单（{_which}，第 {self._pl_page} 页）...")
        _simple_worker(self._pllist_token, "pllist", platform=self._pl_platform,
                      group=self._pl_group, tag=self._pl_tag, sort=self._pl_sort,
                      page=self._pl_page, limit=limit).start()

    def _on_pl_list_done(self, token, result):
        if token != self._pllist_token:
            return
        if isinstance(result, Exception):
            write_log(f"[在线音乐] 歌单列表获取失败（{self._pl_platform} / {self._pl_tag or '热门推荐'} / "
                      f"第 {self._pl_page} 页）：{result}")
            self.lbl_status.setText(f"歌单列表获取失败：{result}")
            return
        res = result or {}
        # §2026-11-08：请求途中视口变了（抽屉还在展开 / 首次进页布局未稳）→ 按当前视口重拉一次
        _now = self._pl_stale_limit(int(self._pl_req_limit or 0))
        if _now:
            self._pl_fixed = True
            self._pl_limit = _now
            write_log(f"[在线音乐] 歌单每页条数按视口校正：{self._pl_req_limit} → {_now}"
                      f"（第 {self._pl_page} 页重拉）")
            self._pl_load_list(keep_session=True)
            return
        self._pl_fixed = False
        lst = res.get("list") or []
        # 空结果不缓存（2026-11-24 用户："酷我的歌单老是取不到"）：接口偶发返回空时
        # 若落进进程内缓存，用户在本进程里怎么切分类/翻页都还是空的。只缓存真取到的页。
        if lst:
            self._mem_put(("pllist", self._pl_platform, self._pl_group, self._pl_tag,
                           self._pl_sort, int(self._pl_page), self._pl_req_limit or 0), res)
        self._pl_cur_res = res
        self._pl_total = int(res.get("total") or 0)
        # 以桥接回显的 `limit` 为准（平台可能夹取），缺了才用请求时的值
        limit = int(res.get("limit") or 0) or self._pl_req_limit or _PL_PAGE_LIST
        if self._pl_total:
            self._pl_pages = max(1, (self._pl_total + limit - 1) // limit)
        else:
            # 平台**不给总数**（酷狗那条列表接口就没有 total）→ 只能"乐观翻页"：
            # 本页是满的（拿到 limit 条）就认为后面还可能有一页；下一页若空着会把
            # `_pl_pages` 收回来（见下面那段），所以最多多翻一页，不会无限翻。
            self._pl_pages = self._pl_page + (1 if len(lst) >= limit else 0)
        self._pl_render_grid(lst)
        self._pl_update_pager()
        if not lst:
            # 翻到空页 = 到头了 → 把"乐观"的那一页收回来，免得用户卡在一个空页上
            if self._pl_page > 1:
                self._pl_pages = self._pl_page - 1
                self._pl_update_pager()
                self.lbl_status.setText("没有更多歌单了")
            else:
                self.lbl_status.setText("这个分类下没有歌单")
            return
        self.lbl_status.setText(
            f"{self._pl_group or '热门推荐'}：第 {self._pl_page}/{self._pl_pages} 页"
            f"（共 {self._pl_total or len(lst)} 个歌单），单击一个看它的歌")

    def _pl_update_pager(self):
        """紧凑页码行：以当前页居中开一个 5 格的窗口；越界的按钮藏起来。"""
        start = max(1, self._pl_page - (_PL_PAGER_WINDOW - 1) // 2)
        # 靠后的页码不要越过最后一页（否则第 40 页时会显示 36~40，前面空一格）
        start = min(start, max(1, self._pl_pages - _PL_PAGER_WINDOW + 1))
        for i, b in enumerate(self._pl_page_btns):
            num = start + i
            b.setText(str(num))
            b.setChecked(num == self._pl_page)
            b.setVisible(num <= self._pl_pages)
        self.btn_pl_prev.setEnabled(self._pl_page > 1)
        self.btn_pl_next.setEnabled(self._pl_page < self._pl_pages)

    def _pl_goto_page(self, num):
        """翻页：**先记下当前这一屏**（返回按钮能退回来），再按当前模式取那一页。"""
        num = int(num)
        if num < 1 or num > self._pl_pages or num == self._pl_page:
            return
        self._pl_push()
        self._pl_page = num
        if self._pl_kind == "search":
            self._pl_search_go(num)
        else:
            self._pl_load_list()

    def _on_pl_prev_page(self):
        self._pl_goto_page(self._pl_page - 1)

    def _on_pl_next_page(self):
        self._pl_goto_page(self._pl_page + 1)

    def _on_pl_page_btn(self):
        b = self.sender()
        if b is None:
            return
        try:
            num = int(b.text())
        except (TypeError, ValueError):
            return
        self._pl_goto_page(num)

    # ------------------------------------- 歌单页：搜索 / 返回栈 / 视图切换

    def _on_pl_search(self, *_a):
        """「歌单」页的搜索：按歌单名搜（与「在线音乐」页搜歌彻底解耦）。"""
        kw = (self.edit_pl_search.text() or "").strip()
        if not kw:
            self.lbl_status.setText("请先输入要搜的歌单关键词")
            self.edit_pl_search.setFocus()
            return
        self._pl_push()
        self._pl_kind = "search"
        self._pl_search_kw = kw
        self._pl_page = 1
        self._pl_show_grid()
        self.pl_song_list.clear()
        self.lbl_pl_detail.setText("")
        self.lbl_status.setText(f"正在搜索歌单：{kw} ...")
        self._pl_search_go(1)

    def _pl_search_go(self, page):
        """取歌单搜索的第 page 页（命中进程内缓存就不发请求）。"""
        self._pl_page = int(page)
        # §2026-11-08：搜索结果同样按视口算"整行整列"（平台侧上限 50）
        limit = self._pl_limit = self._pl_page_size()
        self._pl_req_limit = limit
        key = ("plsearch", self._pl_platform, self._pl_search_kw, self._pl_page, limit)
        hit = self._mem_get(key)
        if hit is not None:
            self._on_pl_search_done(self._pllist_token, hit)
            return
        self._pllist_token += 1
        _simple_worker(self._pllist_token, "plsearch", platform=self._pl_platform,
                      q=self._pl_search_kw, page=self._pl_page,
                      limit=limit).start()

    def _on_pl_search_done(self, token, result):
        if token != self._pllist_token:
            return
        if isinstance(result, Exception):
            self.lbl_status.setText(f"歌单搜索失败：{result}")
            return
        res = result or {}
        # §2026-11-08：与列表同一套自愈（见 `_pl_stale_limit`）
        _now = self._pl_stale_limit(int(self._pl_req_limit or 0))
        if _now:
            self._pl_fixed = True
            self._pl_limit = _now
            write_log(f"[在线音乐] 歌单搜索每页条数按视口校正：{self._pl_req_limit} → {_now}"
                      f"（第 {self._pl_page} 页重拉）")
            self._pl_search_go(self._pl_page)
            return
        self._pl_fixed = False
        items = res.get("list") or []
        self._mem_put(("plsearch", self._pl_platform, self._pl_search_kw,
                       self._pl_page, self._pl_req_limit or 0), res)
        self._pl_cur_res = res
        limit = int(res.get("limit") or 0) or self._pl_req_limit or _PL_PAGE_LIST
        total = int(res.get("total") or len(items))
        self._pl_search_total = total
        self._pl_total = total
        if total:
            self._pl_pages = max(1, (total + limit - 1) // limit)
        else:
            self._pl_pages = max(1, self._pl_page)
        self._pl_render_grid(items)
        self._pl_update_pager()
        if not items:
            self.lbl_status.setText(f"没有搜到「{self._pl_search_kw}」相关的歌单")
            return
        self.lbl_status.setText(
            f"歌单搜索「{self._pl_search_kw}」：第 {self._pl_page}/{self._pl_pages} 页"
            f"（共 {total} 个），单击一个看它的歌")

    def _pl_snapshot(self):
        """当前网格这一屏的快照（结果在内存里 → 返回时零联网重渲染）。"""
        if self._pl_view != "grid" or not self._pl_cur_res:
            return None
        return {"kind": self._pl_kind, "kw": self._pl_search_kw,
                "page": int(self._pl_page), "res": self._pl_cur_res,
                "total": int(self._pl_total), "pages": int(self._pl_pages)}

    def _pl_push(self):
        snap = self._pl_snapshot()
        if not snap:
            return
        if self._pl_nav:
            top = self._pl_nav[-1]
            if (top.get("kind"), top.get("kw"), top.get("page")) == \
                    (snap["kind"], snap["kw"], snap["page"]):
                return
        self._pl_nav.append(snap)
        if len(self._pl_nav) > _NAV_STACK_MAX:
            del self._pl_nav[0]
        self._sync_pl_back_btn()

    def _pl_restore(self, snap):
        if not snap:
            return
        self._pl_kind = snap.get("kind") or "browse"
        self._pl_search_kw = snap.get("kw") or ""
        self._pl_page = int(snap.get("page") or 1)
        self._pl_cur_res = snap.get("res")
        self._pl_total = int(snap.get("total") or 0)
        self._pl_pages = int(snap.get("pages") or 1)
        self._pl_render_grid((self._pl_cur_res or {}).get("list") or [])
        self._pl_update_pager()
        self._pl_show_grid()
        self.lbl_status.setText(
            f"已返回上一屏：{'搜索「' + self._pl_search_kw + '」' if self._pl_kind == 'search' else (self._pl_group or '热门推荐')}"
            f" 第 {self._pl_page}/{self._pl_pages} 页")

    def _on_pl_back(self):
        """「后退」：详情页 → 回网格；网格 → 退回上一屏（最多 30 步）。"""
        if self._pl_view == "songs":
            self._pl_show_grid()
            self.lbl_status.setText("已返回歌单列表")
            return
        if not self._pl_nav:
            return
        self._pl_restore(self._pl_nav.pop())
        self._sync_pl_back_btn()

    def _pl_show_grid(self):
        self._pl_view = "grid"
        self.pl_stack.setCurrentIndex(0)
        # §2026-11-07（用户第 3 条）：进了歌单详情就把"分类/排序/平台"整行收起来
        row = getattr(self, "_pl_filter_row", None)
        if row is not None:
            row.setVisible(True)
        self._sync_pl_back_btn()
        # §2026-11-08：在详情页/别的页签时窗口可能被缩放 → 回到网格后补一次"每页几条"核对
        # （防抖定时器，条数没变时 `_on_pl_grid_resized` 什么都不做）
        timer = getattr(self, "_pl_resize_timer", None)
        if timer is not None:
            timer.start()

    def _pl_show_detail(self):
        self._pl_view = "songs"
        self.pl_stack.setCurrentIndex(1)
        row = getattr(self, "_pl_filter_row", None)
        if row is not None:
            row.setVisible(False)
        self._sync_pl_back_btn()

    def _sync_pl_back_btn(self):
        btn = getattr(self, "btn_pl_back", None)
        if btn is None:
            return
        can = (self._pl_view == "songs") or bool(self._pl_nav)
        btn.setEnabled(can)
        btn.setIcon(self._icon("arrow_back_up", main=True) if can
                    else self._grayed_icon(self._icon("arrow_back_up", main=True)))
        if self._pl_view == "songs":
            btn.setToolTip("返回歌单列表")
        elif can:
            btn.setToolTip("返回上一屏（最多 30 步）")
        else:
            btn.setToolTip("还没有可返回的记录")

    # ------------------------------------- 歌单页：封面网格

    def _pl_page_size(self):
        """一页放几张歌单 = **列数 × 行数**（整行整列，不出现"最后一行只有两三个"）。

        用户（2026-11-08）："歌单每页显示的数量现在好像是固定20个，会造成比如：窗口尺寸
        现在每行显示6个，4行，那么最后一行就是2个……能否根据窗口尺寸计算显示多少个？"

        口径与用户给的例子一致：宽 / 格子宽 = 每行几个，高 / 格子高 = 几行。
        这里**不做"高度留 20% 余量"**：按视口整屏正好铺满算，一页刚好占满一屏、
        不出现需要滚动才看得见的隐藏行（翻页按钮就在下面，那才是"后面还有"的提示）。
        列数/行数取了 `setSpacing(2)` 的步长（176+2 / 148+2），与 Qt 图标模式的排布一致；
        向下取整保证不会因为多出几像素而冒出竖向滚动条。

        视口还是 0×0（页签没切过来 / 还没布局）时返回当前值或 `_PL_PAGE_LIST`，
        避免用 1×1 这种荒唐结果污染请求；等切进来触发的 Resize 会再算一次。
        """
        vp = self.pl_grid.viewport()
        sp = max(0, self.pl_grid.spacing())
        step_w = _PL_CELL_W + sp
        step_h = _PL_CELL_H + sp
        w, h = vp.width(), vp.height()
        if w < step_w or h < step_h:
            return int(self._pl_limit or _PL_PAGE_LIST)
        cols = max(1, w // step_w)
        rows = max(1, h // step_h)
        # 条数封顶 `_PL_PAGE_MAX`，但只能**减行**不能减列，否则最后一行又不齐了
        rows = max(1, min(rows, _PL_PAGE_MAX // cols))
        return int(cols * rows)

    def _pl_stale_limit(self, req):
        """请求发出后网格视口又变了？变了就返回当前该用的条数（0 = 不用改）。

        用户（2026-11-08）实测刷新后"还是 20 个"：抽屉展开动画 / 首次进页的布局还没稳时
        就把条数算好了，请求飞在路上窗口又变宽 —— 数据回来时仍按旧条数画，最后一行还是
        只剩两个。Resize 事件那会儿 `_pl_cur_res` 可能还是空的（数据没回来），只能等
        **响应到达时**再核一次；`_pl_fixed` 保证每页最多重拉一次（平台夹取条数时不来回死循环）。
        """
        now = self._pl_page_size()
        if not req or now == req or self._pl_fixed:
            return 0
        return now

    def _on_pl_grid_resized(self):
        """网格可视区域变了 → 每页条数跟着变，按"原来第一条落在哪"重算页码后重拉。

        防抖由 `_pl_resize_timer` 负责（拖窗口时不会每像素发一次请求）。
        只有网格页（不是歌单详情）且有内容时才重拉；条数没变就什么都不做。
        """
        if getattr(self, "_pl_view", "grid") != "grid" or not self._pl_cur_res:
            return
        new = self._pl_page_size()
        if new <= 0 or new == self._pl_limit:
            return
        old = int(self._pl_limit or new)
        try:
            page = int(self._pl_page)
        except (TypeError, ValueError):
            page = 1
        # 保持"换尺寸前这一页的第一张"仍在视野里：按序号反推新页码
        first = max(0, (page - 1) * old)
        self._pl_page = first // new + 1
        self._pl_limit = new
        if self._pl_kind == "search":
            self._pl_search_go(self._pl_page)
        else:
            # 只是尺寸变了、列表没换 → 不结束续播会话
            self._pl_load_list(keep_session=True)

    def _pl_placeholder(self):
        """没有封面时的占位图（圆角灰底 + 一个音符），按主题缓存。"""
        if self._pl_ph_pix is not None:
            return self._pl_ph_pix
        c = self._theme_colors()
        pm = QPixmap(_PL_COVER_W, _PL_COVER_H)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, _PL_COVER_W, _PL_COVER_H),
                            _PL_COVER_RADIUS, _PL_COVER_RADIUS)
        p.fillPath(path, QColor(c["sub"].red(), c["sub"].green(), c["sub"].blue(), 36))
        p.setPen(QColor(c["sub"]))
        f = p.font()
        f.setPointSize(18)
        p.setFont(f)
        p.drawText(QRectF(0, 0, _PL_COVER_W, _PL_COVER_H), Qt.AlignCenter, "♪")
        p.end()
        self._pl_ph_pix = pm
        return pm

    def _pl_fit_cover(self, pm):
        """等比铺满 160×90 再居中裁切，最后套圆角。"""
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

    def _pl_square(self, pm, w=None, h=None):
        """详情页封面：保持歌单列表封面的 16:9 比例（用户 2026-11-08："比例变了，
        图片被截取了很多，应还保持歌单列表的封面尺寸比例"）。

        做法与网格卡完全一样（等比铺满 + 居中裁切 + 圆角），只是尺寸小一号。
        """
        w = _PL_DETAIL_COVER_W if w is None else w
        h = _PL_DETAIL_COVER_H if h is None else h
        pm = pm.scaled(w, h, Qt.KeepAspectRatioByExpanding,
                       Qt.SmoothTransformation)
        x = max(0, (pm.width() - w) // 2)
        y = max(0, (pm.height() - h) // 2)
        pm = pm.copy(x, y, w, h)
        out = QPixmap(w, h)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h),
                            _PL_COVER_RADIUS, _PL_COVER_RADIUS)
        p.setClipPath(path)
        p.drawPixmap(0, 0, pm)
        p.end()
        return out

    def _pl_set_detail_cover(self, url):
        """详情页左侧那张 80×80 封面（复用同一份 160×90 缓存，裁方即可）。"""
        lb = getattr(self, "lbl_pl_cover", None)
        if lb is None:
            return
        lb.setProperty("coverUrl", url or "")
        if not url:
            lb.setPixmap(self._pl_square(self._pl_placeholder()))
            return
        pix = self._pl_covers.get(url)
        if pix is not None:
            lb.setPixmap(self._pl_square(pix))
            return
        lb.setPixmap(self._pl_square(self._pl_placeholder()))
        if url in self._pl_cover_pending:
            return
        self._pl_cover_pending.add(url)
        self._pl_pool.start(_PlCoverTask(url, self._pl_cover_signals))

    def _pl_set_cover(self, label, url):
        """给一张卡片铺封面：进程内有就直用；没有就排队下载（同一 URL 只下一次）。"""
        label.setProperty("coverUrl", url or "")
        if not url:
            label.setPixmap(self._pl_placeholder())
            return
        pix = self._pl_covers.get(url)
        if pix is not None:
            label.setPixmap(pix)
            return
        label.setPixmap(self._pl_placeholder())
        if url in self._pl_cover_pending:
            return
        self._pl_cover_pending.add(url)
        self._pl_pool.start(_PlCoverTask(url, self._pl_cover_signals))

    def _on_pl_cover(self, url, data):
        self._pl_cover_pending.discard(url)
        pm = QPixmap()
        if data and pm.loadFromData(data) and not pm.isNull():
            pix = self._pl_fit_cover(pm)
        else:
            pix = self._pl_placeholder()
        self._pl_covers[url] = pix
        # 同 URL 可能有多张卡（同一首歌单出现在不同页）→ 逐个贴上
        for i in range(self.pl_grid.count()):
            w = self.pl_grid.itemWidget(self.pl_grid.item(i))
            if w is None:
                continue
            lb = w.findChild(QLabel, "plCover")
            if lb is not None and lb.property("coverUrl") == url:
                lb.setPixmap(pix)
        # 详情页那张 80×80 也一起补上（同一 URL、同一份缓存）
        lb2 = getattr(self, "lbl_pl_cover", None)
        if lb2 is not None and lb2.property("coverUrl") == url:
            lb2.setPixmap(self._pl_square(pix))

    def _apply_pl_card_style(self, card):
        c = self._theme_colors()
        card.setStyleSheet(
            f"QLabel#plCover {{ border-radius:{_PL_COVER_RADIUS}px; background:transparent; }}"
            f"QLabel#plCardTitle {{ color:{c['fg'].name()}; font-size:12px; }}"
            f"QLabel#plCardSub {{ color:{c['sub'].name()}; font-size:11px; }}")

    def _make_pl_card(self, pl):
        """一张歌单卡：封面 + 歌单名 +「作者 · N 首」。"""
        card = QWidget()
        card.setObjectName("plCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)
        cover = QLabel()
        cover.setObjectName("plCover")
        cover.setFixedSize(_PL_COVER_W, _PL_COVER_H)
        cover.setAlignment(Qt.AlignCenter)
        self._pl_set_cover(cover, str(pl.get("cover") or ""))
        lay.addWidget(cover, 0, Qt.AlignHCenter)
        title = _ElideLabel(pl.get("name") or "")
        title.setObjectName("plCardTitle")
        title.setFixedWidth(_PL_COVER_W)
        lay.addWidget(title)
        bits = []
        if pl.get("author"):
            bits.append(str(pl["author"]))
        if pl.get("song_count"):
            bits.append(f"{pl['song_count']} 首")
        sub = _ElideLabel(" · ".join(bits))
        sub.setObjectName("plCardSub")
        sub.setFixedWidth(_PL_COVER_W)
        lay.addWidget(sub)
        card.setToolTip(f"{pl.get('name') or ''}\n作者：{pl.get('author') or '—'}"
                        f"\n歌曲数：{pl.get('song_count') or '—'}"
                        f"\n播放量：{pl.get('play_count') or '—'}\n单击选中，双击进入这个歌单")
        self._apply_pl_card_style(card)
        return card

    def _pl_render_grid(self, items):
        """把一页歌单画成卡片网格。"""
        self.pl_grid.clear()
        for pl in items:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, pl)
            item.setData(_ROLE_PL_ROW, True)
            item.setSizeHint(QSize(_PL_CELL_W, _PL_CELL_H))
            self.pl_grid.addItem(item)
            self.pl_grid.setItemWidget(item, self._make_pl_card(pl))
        empty = not items
        self.lbl_pl_empty.setVisible(empty)
        if empty:
            self.lbl_pl_empty.setText(
                "没有搜到歌单" if self._pl_kind == "search" else "这个分类下没有歌单")

    def _apply_pl_theme(self):
        """歌单页配色（网格底色/选中态/卡片文字/空提示）。"""
        c = self._theme_colors()
        grid = getattr(self, "pl_grid", None)
        if grid is None:
            return
        self._pl_ph_pix = None          # 占位图跟主题走 → 重画
        grid.setStyleSheet(
            f"QListWidget#plGrid {{ background:transparent; border:none; outline:none; }}"
            # §8.273：网格项必须清零 padding —— 全局 `::item { padding:12px 8px }`
            # 会把 176×148 的卡片挤小，封面与标题就叠在一起了（用户实报）。
            f"QListWidget#plGrid::item {{ background:transparent; padding:0px;"
            f" border-radius:8px; }}"
            f"QListWidget#plGrid::item:hover {{ background:{c['tab_hover']}; }}"
            f"QListWidget#plGrid::item:selected {{ background:{c['row_sel'].name()}; }}")
        self.lbl_pl_empty.setStyleSheet(
            f"color:{c['sub'].name()}; font-size:12px; padding:18px 0;")
        self.lbl_pl_detail.setStyleSheet(
            f"color:{c['fg'].name()}; font-size:15px; font-weight:600;")
        self.lbl_pl_sub.setStyleSheet(
            f"color:{c['sub'].name()}; font-size:11px;")
        self.lbl_pl_cover.setStyleSheet(
            f"QLabel#plDetailCover {{ border-radius:{_PL_COVER_RADIUS}px;"
            f" background:{c['tab_hover']}; }}")
        # §8.293（用户）：分类按钮文字原来用副色（`sub`）看着太暗 —— 改用主文字色，
        # 悬停才变强调色；`text-align:left` 让 RTL 布局下的文字仍靠左（箭头在右）。
        self.btn_pl_cat.setStyleSheet(
            f"QPushButton#plCatBtn {{ background:transparent; color:{c['fg'].name()};"
            f" border:none; border-radius:0; padding:0 6px 0 12px;"
            f" font-size:12px; text-align:left; }}"
            f"QPushButton#plCatBtn:hover {{ background:transparent;"
            f" color:{c['accent'].name()}; }}")
        # 图标是位图 → 换主题要按当前日夜重取；方向跟随抽屉当前开合状态
        self._set_pl_cat_arrow(bool(getattr(self, "_pl_cat_popup", None)
                                    is not None and self._pl_cat_popup.isVisible()))
        for b in (self.btn_pl_play_all, self.btn_pl_fav, self.btn_pl_back2):
            b.setStyleSheet(
                f"QPushButton#plInfoBtn {{ background:transparent;"
                f" color:{c['fg'].name()}; border:none; border-radius:0;"
                f" padding:0 14px; font-size:14px; }}"
                f"QPushButton#plInfoBtn:hover {{ background:transparent;"
                f" color:{c['accent'].name()}; }}")
        if hasattr(self, "_pl_cat_popup"):
            self._pl_cat_popup.setStyleSheet(
                f"QFrame#plCatPopup {{ background:{c['bg'].name()};"
                f" border:1px solid {c['sub'].name()}; border-radius:10px; }}"
                f"QScrollArea, QWidget#plCatInner {{ background:transparent; }}"
                f"QLabel#plCatGroup {{ color:{c['sub'].name()}; font-size:12px; }}"
                f"QPushButton#plCatChip {{ background:transparent;"
                f" color:{c['sub'].name()}; border:none; border-radius:0;"
                f" padding:0 10px; font-size:12px; outline:none; }}"
                f"QPushButton#plCatChip:hover {{ background:transparent;"
                f" color:{c['accent'].name()}; }}"
                f"QPushButton#plCatChip:checked {{ background:transparent;"
                f" color:{c['accent'].name()}; font-weight:bold; }}"
                f"QScrollBar:vertical {{ background:transparent; width:8px; }}"
                f"QScrollBar::handle:vertical {{ background:{c['sub'].name()};"
                f" border-radius:4px; min-height:24px; }}"
                f"QScrollBar::add-line, QScrollBar::sub-line {{ height:0; }}")
        for i in range(grid.count()):
            w = grid.itemWidget(grid.item(i))
            if w is None:
                continue
            self._apply_pl_card_style(w)
            lb = w.findChild(QLabel, "plCover")
            if lb is not None and not lb.property("coverUrl"):
                lb.setPixmap(self._pl_placeholder())
        self._sync_pl_back_btn()

    # ------------------------------------- 歌单页：详情（某个歌单的歌）

    def _on_pl_open(self, item):
        """点一张歌单卡 → 同一页切到"这个歌单的歌"。"""
        if item is None:
            return
        it = item.data(Qt.UserRole) or {}
        pid = str(it.get("id") or "")
        # §2026-11-08 修复（用户："双击进入，点返回后再双击此歌单就进不去了"）：
        # 不能再拿 `pid == self._pl_playlist` 当"已经在里面"的判据 —— 返回列表后这个字段
        # 仍留着上次的 id，于是同一张卡永远被拒。真正"已在里面"的唯一标识是当前视图。
        if not pid or self._pl_view == "songs":
            return
        self._pl_drop_session()     # 换歌单 = 换列表 → 旧会话结束
        self._pl_playlist = pid
        self._pl_detail = {"id": pid, "name": it.get("name") or "",
                           "platform": self._pl_platform,
                           "cover": it.get("cover") or "",
                           "author": it.get("author") or "",
                           "desc": it.get("desc") or "",
                           "song_count": it.get("song_count") or 0}
        self._plsongs_token += 1
        self.pl_song_list.clear()
        self._pl_fill_info(loading=True)
        self._pl_show_detail()
        # §2026-09-23 第 4 轮缓存：同一个歌单（同一进程内）取过一次就秒开
        hit = self._mem_get(("plsongs", self._pl_platform, pid))
        if hit is not None:
            self._on_pl_songs_done(self._plsongs_token, hit)
            return
        self.lbl_status.setText(f"正在加载歌单《{it.get('name') or ''}》...")
        _simple_worker(self._plsongs_token, "plsongs", platform=self._pl_platform,
                      id=pid, page=1).start()

    def _pl_fill_info(self, loading=False):
        """刷详情页信息行：标题 + 副标题（作者/简介）+ 80×80 封面 + 收藏态。"""
        d = self._pl_detail or {}
        name = str(d.get("name") or "")
        self.lbl_pl_detail.setText(f"《{name}》" + (" · 正在加载…" if loading else ""))
        sub = []
        if d.get("author"):
            sub.append(f"作者：{d['author']}")
        n = int(d.get("song_count") or self._pl_songs_total or 0)
        if n:
            sub.append(f"{n} 首")
        if d.get("desc"):
            sub.append(str(d["desc"]).replace("\n", " "))
        self.lbl_pl_sub.setText("  ·  ".join(sub))
        self.lbl_pl_sub.setToolTip("  ·  ".join(sub))
        self._pl_set_detail_cover(str(d.get("cover") or ""))
        saved = _plsave.has(self._pl_platform, d.get("id") or "")
        self.btn_pl_fav.setText("已收藏" if saved else "收藏")
        self.btn_pl_fav.setToolTip("已在「我的列表」中，点击更新" if saved
                                   else "收藏到「我的列表」")

    def _on_pl_songs_done(self, token, result):
        if token != self._plsongs_token:
            return
        self.pl_song_list.clear()
        name = self._pl_detail.get("name") or ""
        if isinstance(result, Exception):
            write_log(f"[在线音乐] 歌单详情获取失败（{self._pl_platform} / {self._pl_playlist}）：{result}")
            self.lbl_pl_detail.setText(f"《{name}》 · 加载失败")
            self.lbl_status.setText(f"歌单加载失败：{result}")
            return
        res = result or {}
        songs = res.get("songs") or []
        info = res.get("info") or {}
        self._pl_songs_total = int(res.get("total") or len(songs))
        # 空结果不缓存：偶发空响应缓存后，"再点一次"永远还是空（见列表页同款注释）
        if songs:
            self._mem_put(("plsongs", self._pl_platform, self._pl_playlist), res)  # §第 4 轮缓存
        name = info.get("name") or name
        self._pl_detail["name"] = name
        for _k in ("author", "desc", "cover"):
            if info.get(_k):
                self._pl_detail[_k] = info.get(_k)
        self._pl_detail["song_count"] = self._pl_songs_total
        self._pl_fill_info()
        if not songs:
            write_log(f"[在线音乐] 歌单详情为空（{self._pl_platform} / {self._pl_playlist} / 《{name}》）："
                      f"total={self._pl_songs_total}")
            self.lbl_status.setText(f"《{name}》没有取到歌曲")
            return
        # 与搜索/收藏/排行榜**同一套行控件**（用户："显示信息跟现在的…一样"）
        self._populate_song_list(self.pl_song_list, songs, show_plat=False)
        self.lbl_status.setText(
            f"《{name}》共 {self._pl_songs_total} 首，双击播放；"
            "「播放」从头播、「收藏」存进我的列表、「返回」回歌单列表")

    # ------------------------------------- 歌单页：卡片单击 / 详情三按钮

    def _on_pl_card_clicked(self, item):
        """单击卡片 = 选中（状态栏显示这首歌单的信息）；进歌单靠双击。"""
        if item is None:
            return
        it = item.data(Qt.UserRole) or {}
        # §8.297（用户）：只显示名称、作者、n 首 —— 播放量接口多半是 0，去掉；
        # 末尾「（双击进入歌单）」也不要了。
        parts = []
        if it.get("author"):
            parts.append(f"作者：{it['author']}")
        if it.get("song_count"):
            parts.append(f"{it['song_count']} 首")
        self.lbl_status.setText(
            f"《{it.get('name') or ''}》  " + "  ·  ".join(parts))

    def _on_pl_play_all(self, *_a):
        """「播放」：清空当前列表 → 整单加入 → 从第一首开始播。"""
        name = str((getattr(self, "_pl_detail", None) or {}).get("name") or "歌单")
        if self.pl_song_list.count() <= 0:
            self.lbl_status.setText("这个歌单还没加载出歌曲，稍等一下")
            return
        self._play_all_list(self.pl_song_list, name)

    def _on_pl_fav(self, *_a):
        """「收藏」：把这个歌单整份存进「我的列表」（同名键覆盖更新）。"""
        d = self._pl_detail or {}
        pid = str(d.get("id") or "")
        if not pid:
            return
        songs = []
        for i in range(self.pl_song_list.count()):
            s = (self.pl_song_list.item(i).data(Qt.UserRole) or {})
            if s:
                songs.append(s)
        if not songs:
            self.lbl_status.setText("这个歌单还没加载出歌曲，先别收藏")
            return
        name = str(d.get("name") or "")
        ok = _plsave.save(self._pl_platform, pid, name, songs,
                          cover=d.get("cover") or "", author=d.get("author") or "",
                          desc=d.get("desc") or "")
        if not ok:
            self.lbl_status.setText("收藏失败（可能是列表数量到上限了）")
            return
        self._pl_fill_info()
        self._refresh_mylist_nav()
        self.lbl_status.setText(
            f"已收藏《{name}》到「我的列表」（{len(songs)} 首）")
