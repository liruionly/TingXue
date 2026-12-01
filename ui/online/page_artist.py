# -*- coding: utf-8 -*-
"""「歌手」页的交互逻辑（2.0 M1b 从 OnlineMusicDialog 原样搬出）。方法体一个字都没改：所有控件仍挂在宿主对话框上，`self` 就是宿主。搬出来的目的只是让 `ui_online_music.py` 变薄，并按页归档。名字解析依赖 `inject_from()`（宿主模块加载完成后一次性注入）。"""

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


class ArtistPageMixin:
    # ------------------------------------------------------------ 歌手（§8.250）
    def _build_artist_page(self):
        return _pages.build_artist_page(self)
    def _enter_artist_page(self):
        """首次进页：先显示本地缓存；缓存过期或为空才去后台刷。"""
        if not self._artist_built:
            self._artist_built = True
            self._rebuild_artist_grid()
            if _artist_cache.is_stale():
                self._start_artist_refresh(False)
        elif not self._artist_rows and not self._artist_refreshing:
            self._start_artist_refresh(False)

    def _rebuild_artist_grid(self):
        """按缓存重建网格。顺序：**知名歌手置顶**，其余按曲库数降序（`artist_cache._sort`）。"""
        self._artist_rows = _artist_cache.artists()
        self.artist_grid.clear()
        self._artist_pending.clear()
        self._artist_pix.clear()
        self._artist_row_platform = {}
        for r in self._artist_rows:
            name = str(r.get("name") or "")
            self._artist_row_platform[name] = str(r.get("platform") or "wy")
            it = QListWidgetItem(name)
            it.setData(Qt.UserRole, r.get("cover") or "")
            it.setData(Qt.UserRole + 1, r.get("initial") or _artist_cache.initial_of(name))
            it.setData(Qt.UserRole + 2, False)       # 是否已排过队/已装图标
            # 显式固定每一项的格子尺寸：头像稍后才异步到位，不能再让 delegate 用
            # "当前还没头像"的文字尺寸当唯一依据（那会把头像裁成一窄条）。
            it.setSizeHint(QSize(_ARTIST_CELL_W, _ARTIST_CELL_H))
            it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            cnt = int(r.get("songCount") or 0)
            it.setToolTip(name + (f" · 作品数 {cnt}" if cnt else ""))
            self.artist_grid.addItem(it)
        self._filter_artists(self.edit_artist.text())

    def _on_artist_search_text(self, text):
        """搜索框有输入：若正停在「该歌手热歌」页，先回网格（等于按一次「后退」）再过滤。"""
        if getattr(self, "_artist_view", "grid") != "grid":
            if self._artist_nav:
                self._on_artist_back()
            else:
                self._artist_show_grid()
        self._filter_artists(text)

    def _filter_artists(self, text=""):
        """按「字母过滤 + 名字子串」显示（大小写不敏感）。"""
        kw = (text or "").strip().lower()
        letter = getattr(self, "_artist_letter", "ALL")
        shown = 0
        for i in range(self.artist_grid.count()):
            it = self.artist_grid.item(i)
            ok = (not kw) or (kw in it.text().lower())
            if ok and letter != "ALL":
                ok = it.data(Qt.UserRole + 1) == letter
            it.setHidden(not ok)
            if ok:
                shown += 1
        total = self.artist_grid.count()
        self.lbl_artist_empty.setVisible(total > 0 and shown == 0 and self._artist_view == "grid")
        if self._artist_view == "grid":
            self._update_artist_status(shown=shown)
        QTimer.singleShot(0, self._load_visible_covers)

    def _filter_artist_letter(self, ch):
        """字母条：点一次只看该字母（再点「全部」恢复）。组内顺序仍是全局热度序。

        用户（2026-11-07）："当点击歌手分类字母时，自动清空搜索栏显示该分类歌手"——
        所以先清空搜索框（`textChanged` 会带着新字母重新过滤一次，这里再收尾一次即可）。
        """
        self._artist_letter = "ALL" if ch in (None, "", "ALL") else str(ch)[:1].upper()
        for key, btn in self._artist_letter_btns.items():
            btn.setChecked(key == self._artist_letter)
        if self.edit_artist.text():
            self.edit_artist.clear()
        if self._artist_view != "grid":
            self._artist_show_grid()
        self.artist_grid.scrollToTop()
        self._filter_artists(self.edit_artist.text())

    def _update_artist_status(self, errs=None, shown=None):
        if getattr(self, "_artist_view", "grid") != "grid":
            return          # 热歌页的状态行由 `_artist_show_songs` 自己写
        total = self.artist_grid.count()
        ts = _artist_cache.updated_at()
        when = time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "未更新"
        txt = f"共 {total} 位歌手 · 缓存 {when}"
        if shown is not None and shown != total:
            txt += f" · 筛选出 {shown} 位"
        if errs:
            txt += f" · {len(errs)} 项更新失败"
        self.lbl_artist_status.setText(txt)

    def _load_visible_covers(self):
        """只为可视区（上下各多 140px）的头像取图：先读本地名字缓存，未命中才排队。"""
        if getattr(self, "_artist_view", "grid") != "grid":
            return          # 正在看"该歌手热歌"页，网格不可见，没必要排队取图
        grid = self.artist_grid
        if grid.count() == 0:
            return
        rect = grid.viewport().rect().adjusted(0, -140, 0, 140)
        for i in range(grid.count()):
            it = grid.item(i)
            if it.isHidden() or it.data(Qt.UserRole + 2):
                continue
            vr = grid.visualItemRect(it)
            if not vr.isValid() or not rect.intersects(vr):
                continue
            it.setData(Qt.UserRole + 2, True)
            name = it.text()
            pix = self._artist_pix.get(name)
            if pix is None:
                data = b""
                try:
                    data = _artist_cover.read(_artist_cover.name_key(name))
                except Exception:  # noqa: BLE001
                    data = b""
                if data:
                    pm = QPixmap()
                    if pm.loadFromData(data) and not pm.isNull():
                        pix = self._avatar_pix(pm)
                        self._artist_pix[name] = pix
                if pix is None:
                    pix = self._letter_pix(it.data(Qt.UserRole + 1))
                    if name not in self._artist_pending:
                        self._artist_pending.add(name)
                        self._artist_pool.start(_ArtistCoverTask(
                            name, it.data(Qt.UserRole) or "",
                            self._artist_row_platform.get(name, "wy"),
                            self._artist_cover_signals))
            it.setIcon(QIcon(pix))

    def _on_artist_cover(self, name, data):
        self._artist_pending.discard(name)
        if not data:
            return
        self._set_artist_cover_pix(name, data)

    def _set_artist_cover_pix(self, name, data):
        """把一张头像字节装到网格里同名的所有 item 上（内存里也记一份）。"""
        pm = QPixmap()
        if not pm.loadFromData(data) or pm.isNull():
            return
        pix = self._avatar_pix(pm)
        self._artist_pix[name] = pix
        for i in range(self.artist_grid.count()):
            it = self.artist_grid.item(i)
            if it.text() == name:
                it.setIcon(QIcon(pix))
        # §2026-11-08：正停在这个歌手的"热歌"页时，左上角那张封面也跟着换
        if (getattr(self, "_artist_view", "") == "songs"
                and getattr(self, "_artist_song_name", "") == name):
            self._apply_artist_song_cover(pix)

    def _apply_artist_song_cover(self, pix):
        lb = getattr(self, "lbl_artist_cover", None)
        if lb is None or pix is None or pix.isNull():
            return
        lb.setPixmap(pix.scaled(lb.width(), lb.height(), Qt.KeepAspectRatio,
                                Qt.SmoothTransformation))

    def _set_artist_song_cover(self, name):
        """歌手热歌页：名称左边那张 80×80 头像。

        与网格共用同一份内存/磁盘缓存（`_artist_pix` → `_artist_cover.read`），
        都没有就先显示首字母兜底图，并排一个后台下载任务（回来时走 `_set_artist_cover_pix`）。
        """
        name = str(name or "")
        if not name:
            return
        pix = self._artist_pix.get(name)
        if pix is None:
            data = b""
            try:
                data = _artist_cover.read(_artist_cover.name_key(name)) or b""
            except Exception:  # noqa: BLE001
                data = b""
            if data:
                pm = QPixmap()
                if pm.loadFromData(data) and not pm.isNull():
                    pix = self._avatar_pix(pm)
                    self._artist_pix[name] = pix
        if pix is None:
            try:
                pix = self._letter_pix((name[:1] or "?").upper())
            except Exception:  # noqa: BLE001
                pix = None
            if name not in self._artist_pending:
                self._artist_pending.add(name)
                self._artist_pool.start(_ArtistCoverTask(
                    name, "", self._artist_row_platform.get(name, "wy"),
                    self._artist_cover_signals))
        self._apply_artist_song_cover(pix)

    def _on_artist_rotated(self, name, data):
        """「换平台刷新头像」结束（只在**这一路**信号上收尾，避免跟懒加载串台）。"""
        self._artist_rotating.discard(name)
        if not data:
            self.lbl_artist_status.setText(
                f"其它平台都没取到「{name}」的头像，已保留原图")
            return
        self._set_artist_cover_pix(name, data)
        src = _artist_cover.source_of(_artist_cover.name_key(name))
        self.lbl_artist_status.setText(
            f"「{name}」头像已换成{_PLATFORM_LABEL.get(src, '新平台')}的" if src
            else f"「{name}」头像已更新")

    def _on_artist_menu(self, pos):
        """右键歌手：查看热歌 / 刷新头像（用户 2026-11-07）。"""
        it = self.artist_grid.itemAt(pos)
        if it is None:
            return
        menu = QMenu(self.artist_grid)
        act_songs = menu.addAction("查看该歌手热歌")
        act_songs.triggered.connect(lambda: self._on_artist_activated(it))
        menu.addSeparator()
        act = menu.addAction("刷新头像")
        act.triggered.connect(lambda: self._refresh_artist_cover(it))
        menu.exec(self.artist_grid.viewport().mapToGlobal(pos))

    def _refresh_artist_cover(self, item):
        """右键「刷新头像」：**屏蔽当前头像来源平台**，换下一个平台重取一张（§8.250 第三轮）。

        用户（2026-11-07）："刷新歌手『边缘』的头像，现有的头像是酷狗平台，点击刷新则自动
        屏蔽酷狗，在网易云或腾讯等其他的平台取，再点刷新则屏蔽酷狗和网易云，刷新到最后一个
        酷我后，再刷新则又重新开始从酷狗取。"

        实现：来源平台记在头像缓存的旁注里（`artist_cover.source_of`），轮换顺序
        `_ARTIST_COVER_CYCLE` = 酷狗 → 网易云 → 腾讯 → 酷我 → 转回酷狗；**只换头像这一层**，
        不会下降去取热歌封面或画字母（都失败就保留原图）。还没头像的歌手走原来的完整候选链。
        """
        if item is None:
            return
        name = item.text()
        has_cover = bool(self._artist_pix.get(name))
        try:
            has_cover = has_cover or bool(_artist_cover.read(_artist_cover.name_key(name)))
        except Exception:  # noqa: BLE001
            pass
        self._artist_pending.discard(name)
        item.setData(Qt.UserRole + 2, True)
        if not has_cover:
            # 还没有头像 → 走完整候选链（列表头像 → 换源 → 热歌封面 → 字母）
            item.setData(Qt.UserRole + 2, False)
            self._load_visible_covers()
            return
        current = ""
        try:
            current = _artist_cover.source_of(_artist_cover.name_key(name))
        except Exception:  # noqa: BLE001
            current = ""
        if not current:
            # 老缓存没有来源旁注 → 用歌手库记的平台兜底（否则会去试它自己那一家的原图）
            current = self._artist_row_platform.get(name, "")
        self._artist_rotating.add(name)
        skip = _PLATFORM_LABEL.get(current, "原平台")
        self.lbl_artist_status.setText(f"正在刷新「{name}」的头像（跳过{skip}）…")
        self._artist_pool.start(_ArtistCoverRotateTask(
            name, current, self._artist_rotate_signals))

    # ---------------- 歌手网格 ↔ 该歌手热歌（第三轮 2026-11-07，不跳选项卡）----------------

    def _artist_snapshot(self):
        if self._artist_view == "songs":
            return {"view": "songs", "name": self._artist_song_name,
                    "platform": self._artist_song_platform,
                    "songs": list(self._artist_song_rows)}
        return {"view": "grid"}

    def _artist_push_state(self):
        self._artist_nav.append(self._artist_snapshot())
        while len(self._artist_nav) > _NAV_STACK_MAX:
            del self._artist_nav[0]

    def _artist_show_grid(self):
        self._artist_view = "grid"
        self.artist_stack.setCurrentIndex(0)
        self._artist_letters_wrap.setVisible(True)
        self._sync_artist_back_btn()
        self._filter_artists(self.edit_artist.text())

    def _artist_show_songs(self, name, songs=None, platform="", loading=False):
        self._artist_view = "songs"
        self._artist_song_name = name
        self._artist_song_platform = platform
        self._artist_song_rows = list(songs or [])
        self.artist_stack.setCurrentIndex(1)
        self._artist_letters_wrap.setVisible(False)
        self.artist_song_list.clear()
        self._set_artist_song_cover(name)          # §2026-11-08：名称左侧的歌手封面
        label = _PLATFORM_LABEL.get(platform, "")
        if loading:
            self.lbl_artist_song_title.setText(f"{name} · 正在获取热歌…")
            self.lbl_artist_song_sub.setText(
                "正在按 网易云 → 腾讯 → 酷狗 的顺序取该歌手的热歌…")
            self.lbl_artist_status.setText(
                "正在按 网易云 → 腾讯 → 酷狗 的顺序取该歌手的热歌…")
        else:
            self.lbl_artist_song_title.setText(
                name + (f" · {label}热歌" if label else " · 热歌"))
            self.lbl_artist_song_sub.setText(
                f"{label or '未知平台'}  ·  {len(self._artist_song_rows)} 首")
            self.lbl_artist_status.setText(
                f"共 {len(self._artist_song_rows)} 首 · 来源 {label or '未知'}")
            self._populate_song_list(self.artist_song_list, self._artist_song_rows)
        self._sync_artist_back_btn()
        self._sync_artist_fav_btn()

    def _on_artist_back(self):
        """「后退」：回到上一步视图（最多 30 步，见 `_NAV_STACK_MAX`）。"""
        if not self._artist_nav:
            return
        snap = self._artist_nav.pop()
        if snap.get("view") == "songs":
            self._artist_show_songs(snap.get("name") or "", snap.get("songs") or [],
                                    snap.get("platform") or "")
        else:
            self._artist_show_grid()

    def _sync_artist_back_btn(self):
        btn = getattr(self, "btn_artist_back", None)
        if btn is None:
            return
        can = bool(getattr(self, "_artist_nav", []))
        icon = self._icon("arrow_back_up", main=True)
        btn.setEnabled(can)
        btn.setIcon(icon if can else self._grayed_icon(icon))
        # §2026-11-08 第七轮：信息行里的「返回」与搜索框右侧的后退按钮同义
        btn2 = getattr(self, "btn_artist_back2", None)
        if btn2 is not None:
            btn2.setEnabled(can)

    def _sync_artist_fav_btn(self):
        """信息行「收藏」按钮的文案：已收藏时显示「已收藏」（再点整份覆盖更新）。"""
        btn = getattr(self, "btn_artist_fav", None)
        if btn is None:
            return
        name = str(getattr(self, "_artist_song_name", "") or "")
        saved = bool(name) and _plsave.has("artist", name)
        btn.setText("已收藏" if saved else "收藏")
        btn.setToolTip("已在「我的列表」中，点击更新" if saved
                       else "把该歌手的热歌收藏到「我的列表」")

    def _on_artist_play_all(self, *_a):
        """「播放」：清空当前列表 → 整单加入 → 从第一首开始播。"""
        name = str(getattr(self, "_artist_song_name", "") or "歌手热歌")
        if self.artist_song_list.count() <= 0:
            self.lbl_artist_status.setText("还没有取到热歌，稍等一下")
            return
        self._play_all_list(self.artist_song_list, name)

    def _on_artist_fav(self, *_a):
        """「收藏」：把该歌手热歌整份存进「我的列表」，列表名 = 歌手名。"""
        name = str(getattr(self, "_artist_song_name", "") or "")
        if not name:
            return
        songs = []
        for i in range(self.artist_song_list.count()):
            s = (self.artist_song_list.item(i).data(Qt.UserRole) or {})
            if s:
                songs.append(s)
        if not songs:
            self.lbl_artist_status.setText("还没有取到热歌，先别收藏")
            return
        cover = ""
        for r in self._artist_rows:
            if str(r.get("name") or "") == name:
                cover = str(r.get("cover") or "")
                break
        ok = _plsave.save("artist", name, name, songs, cover=cover, author="歌手")
        if not ok:
            self.lbl_artist_status.setText("收藏失败（可能是列表数量到上限了）")
            return
        self._sync_artist_fav_btn()
        self._refresh_mylist_nav()
        self.lbl_artist_status.setText(
            f"已收藏「{name}」到「我的列表」（{len(songs)} 首）")

    def _on_artist_activated(self, item):
        """双击歌手：就地切到"该歌手热歌"列表（不跳选项卡，用户 2026-11-07）。"""
        if item is None:
            return
        name = item.text().strip()
        if not name:
            return
        self._artist_push_state()
        self._artist_show_songs(name, None, "", loading=True)
        self._start_artist_songs(name)

    def _start_artist_songs(self, name):
        old = self._artist_song_thread
        if old is not None and old.isRunning():
            old.requestInterruption()
        self._artist_song_token += 1
        th = _ArtistSongsThread(name, self._artist_song_token, self)
        th.done.connect(self._on_artist_songs_done)
        self._artist_song_thread = th
        th.start()

    def _on_artist_songs_done(self, token, name, result):
        if token != self._artist_song_token:
            return
        if self._artist_view != "songs" or name != self._artist_song_name:
            return
        if not result:
            # 三家都没取到 → 用户指定的兜底：切到在线搜索按名字搜
            if self._artist_nav:
                self._artist_nav.pop()
            self._artist_show_grid()
            self._sync_artist_back_btn()
            self.lbl_artist_status.setText(f"没取到「{name}」的热歌，已按名字搜索…")
            self.search_with_keyword(name)
            return
        self._artist_show_songs(name, result.get("songs") or [],
                                result.get("platform") or "")

    def _auto_refresh_artists(self):
        """启动后自动检查一次名字库是否过期（过期才刷，1 小时内不重复）。"""
        try:
            if not self._artist_refreshing and _artist_cache.is_stale():
                self._start_artist_refresh(False)
        except Exception:  # noqa: BLE001
            pass

    def _start_artist_cover_sync(self):
        """软件启动后后台补齐缺失缩略图（只补直链，失败的留给进页任务走完整候选链）。"""
        if not _artist_cache.artists():
            return
        th = self._artist_sync
        if th is not None and th.isRunning():
            return
        self._artist_sync = _ArtistCoverSyncThread(self)
        self._artist_sync.start()

    @staticmethod
    def _avatar_pix(pm, size=None, radius=None):
        """把任意比例的头像裁成**圆角方形**（居中、等比铺满、四角切圆角）。

        用户（2026-11-07）："不一定要圆形头像，方的也不错"。方形比圆形更"贴网格"：
        同样边长下人脸信息量多约 27%，小尺寸更清楚；圆角只为了不割手。
        用户随后又要求"歌手图标尺寸增大 20%" → 边长见 `_ARTIST_ICON`（86px）。

        ⚠ 2026-11-08 用户："是否截取图片的中间部分？如果是，截图的范围有点小，
        很多头像只能看到半个头。" —— 原来是先缩到 `size * 2`（172px）再画进 `size`
        的画布，居中偏移变成负数，等于**只取原图正中间 50% 的区域放大铺满**（2 倍
        变焦），人脸自然被裁掉半个。现在直接缩到 `size` 后居中裁切：短边完整入画，
        长边才切掉两侧/上下多出来的部分。
        """
        radius = _ARTIST_RADIUS if radius is None else radius
        size = int(size or _ARTIST_ICON)
        src = pm.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                        Qt.SmoothTransformation)
        canvas = QPixmap(size, size)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(0, 0, size, size, radius, radius)
        p.setClipPath(path)
        p.drawPixmap((size - src.width()) // 2, (size - src.height()) // 2, src)
        p.end()
        return canvas

    def _letter_pix(self, ch):
        """字母兜底头像：主色淡**圆角方块** + 首字母（与在线头像同形状/同尺寸）。"""
        ch = ch or "#"
        pix = self._artist_letter_pix.get(ch)
        if pix is not None:
            return pix
        c = self._theme_colors()
        size = _ARTIST_ICON
        canvas = QPixmap(size, size)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.Antialiasing, True)
        fill = QColor(c["accent"])
        fill.setAlpha(55)
        p.setBrush(fill)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(0, 0, size - 1, size - 1, _ARTIST_RADIUS, _ARTIST_RADIUS)
        p.setPen(QColor(c["accent"]))
        f = p.font()
        f.setPixelSize(int(size * 0.42))
        f.setBold(True)
        p.setFont(f)
        p.drawText(canvas.rect(), Qt.AlignCenter, ch)
        p.end()
        self._artist_letter_pix[ch] = canvas
        return canvas

    def _search_current_artist(self):
        kw = (self.edit_artist.text() or "").strip()
        if kw:
            self.search_with_keyword(kw)

    def _start_artist_refresh(self, force=False):
        """后台更新歌手库（用户 2026-11-07：不再有「刷新歌手库」按钮，只在进页时自动判断）。"""
        if self._artist_refreshing:
            return
        self._artist_refreshing = True
        self.lbl_artist_status.setText("正在更新歌手库（A-Z × 网易/腾讯）…")
        th = _ArtistRefreshThread(force, self)
        th.done.connect(self._on_artist_refresh_done)
        self._artist_thread = th
        th.start()

    def _on_artist_refresh_done(self, result):
        self._artist_refreshing = False
        changed, ok, errs = (result or (0, 0, []))
        if ok:
            self._rebuild_artist_grid()
            # 新进来的歌手还没头像 → 再排一次后台补齐
            self._start_artist_cover_sync()
        else:
            self._update_artist_status(errs=errs)

    def _apply_artist_theme(self):
        if not hasattr(self, "artist_grid"):
            return
        c = self._theme_colors()
        self._artist_letter_pix.clear()
        ac = c["accent"].name()
        self.edit_artist.setStyleSheet(
            f"QLineEdit{{background:{c['panel'].name()};color:{c['fg'].name()};"
            f"border:1px solid {c['tab_border']};border-radius:6px;"
            f"padding:4px 8px;font-size:12px;}}"
            f"QLineEdit:focus{{border-color:{ac};}}")
        self.lbl_artist_status.setStyleSheet(
            f"color:{c['sub'].name()};font-size:11px;")
        self.lbl_artist_empty.setStyleSheet(
            f"color:{c['sub'].name()};font-size:12px;")
        self.artist_grid.setStyleSheet(
            f"QListWidget#artistGrid{{background:transparent;border:none;outline:none;}}"
            f"QListWidget#artistGrid::item{{color:{c['fg'].name()};"
            f"border-radius:8px;padding:0px;}}"
            f"QListWidget#artistGrid::item:hover{{background:{c['tab_hover']};}}"
            f"QListWidget#artistGrid::item:selected{{background:{c['row_sel'].name()};"
            f"color:{c['fg'].name()};}}")
        for b in self._artist_letter_btns.values():
            b.setStyleSheet(
                f"QPushButton{{background:transparent;color:{c['sub'].name()};"
                f"border:none;font-size:10px;padding:0px;}}"
                f"QPushButton:hover{{color:{ac};}}"
                f"QPushButton:pressed{{color:{ac};}}"
                f"QPushButton:checked{{color:{ac};font-weight:bold;}}")
        # 歌手热歌页（第三轮）：信息行（80×80 封面 + 标题/副标题 + 播放/收藏/返回）+ 列表本体。
        # 列表行样式与搜索结果一致，靠全局 QSS。
        self.lbl_artist_song_title.setStyleSheet(
            f"color:{c['fg'].name()};font-size:15px;font-weight:600;padding:2px 0px;")
        self.lbl_artist_song_sub.setStyleSheet(
            f"color:{c['sub'].name()};font-size:11px;")
        self.lbl_artist_cover.setStyleSheet(
            f"QLabel#artistSongCover{{background:{c['tab_hover']};"
            f"border-radius:{_ARTIST_RADIUS}px;}}")
        for b in (self.btn_artist_play_all, self.btn_artist_fav, self.btn_artist_back2):
            b.setStyleSheet(
                f"QPushButton#plInfoBtn {{ background:transparent;"
                f" color:{c['fg'].name()}; border:none; border-radius:0;"
                f" padding:0 14px; font-size:14px; }}"
                f"QPushButton#plInfoBtn:hover {{ background:transparent;"
                f" color:{ac}; }}"
                f"QPushButton#plInfoBtn:disabled {{ color:{c['sub'].name()}; }}")
        self.artist_song_list.setStyleSheet(
            "QListWidget#artistSongs{background:transparent;border:none;outline:none;}")
        self._sync_artist_back_btn()

    def _rebuild_artist_icons(self):
        """主题切换后重装网格图标：字母兜底图按新配色重建，头像走磁盘缓存重取。"""
        self._artist_pix.clear()
        self._artist_pending.clear()
        for i in range(self.artist_grid.count()):
            self.artist_grid.item(i).setData(Qt.UserRole + 2, False)
        QTimer.singleShot(0, self._load_visible_covers)
