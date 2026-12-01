# -*- coding: utf-8 -*-
"""在线音乐各页面的**构建函数**（2.0 M1 抽离）。

本模块的八个 `build_*` 是从 `ui_online_music.OnlineMusicDialog` 的
`_build_*_page` **原样搬出来**的（只把 `self` 改成了 `dlg`）：
控件仍然挂到对话框对象上（探针与旧代码的引用路径完全不变），交互逻辑暂留对话框，
M2 再按页把逻辑也搬进独立的 Page 类。

共享的常量、小部件类、PySide6 导入等名字由 `inject_from()` 在
`ui_online_music` 模块加载完成时注入（见该文件末尾的那一行），
所以函数体里的名字与搬出前**完全相同**，不需要逐条加前缀。

约束：本模块顶层**不能** import `ui_online_music`（会循环依赖）；
只允许在 `inject_from()` 里被动接收。
"""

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


def build_search_page(dlg):
    """「搜索」页：平台/关键词/搜索按钮 + 结果列表 + 翻页 + 下载。

    §2026-09-23：从 `_build_ui` 里原样搬出来（属性名一个没改），只是由"直接挂在
    content 上"变成"装进 `QStackedWidget` 的一页" —— 这是标题栏选项卡能切页的前提。
    """
    page = QWidget()
    box = QVBoxLayout(page)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(8)

    top = QHBoxLayout()
    top.setSpacing(6)
    dlg.combo_platform = QComboBox()
    # objectName：只给"平台下拉"用（§2026-09-23 用户第 5 条的箭头微调只该作用在它身上）
    dlg.combo_platform.setObjectName("platformCombo")
    # §2026-11-09（用户）：搜索页这个下拉要"无边框 + 箭头加大 + 收窄"。
    # 用动态属性把规则限定在本控件上（歌单页左栏那个同名下拉保持原样）。
    dlg.combo_platform.setProperty("bareCombo", True)
    for key, label in _PLATFORM_NAMES.items():
        dlg.combo_platform.addItem(label, key)
    # §2026-09-23（用户）：聚合搜索是下拉里的**最后一项**（与洛雪 `sources.push('all')` 一致）。
    # 这里先摆上，等音源列表回来 `_update_platform_combo()` 会按实际可用平台重排。
    dlg.combo_platform.addItem(_AGG_LABEL, _AGG_KEY)
    dlg.combo_platform.setFixedWidth(105)
    # 需求5：切换播放源时若搜索框有内容立即重新搜索
    dlg.combo_platform.currentIndexChanged.connect(dlg._on_platform_changed)
    # 下拉初值 = 第一项，而 `__init__` 里 `_last_platform` / `_search_source` 写的是 "kw"
    # —— 平台顺序一改（用户第 2 轮把酷狗排到第一）这两个就对不上了（界面显示"酷狗音乐"、
    # 实际按酷我去兜底取址）。`addItem` 阶段信号还没接上，不会自动同步，这里显式对齐。
    _first = dlg.combo_platform.currentData()
    if _first and _first != _AGG_KEY:
        dlg._last_platform = str(_first)
        dlg._search_source = str(_first)
    dlg.edit_kw = ChineseLineEdit()
    dlg.edit_kw.setObjectName("searchEdit")
    # §8.197（用户第 3 条）：提示文案说明"搜歌曲"。§2026-11-07 第四轮起本页只搜歌曲
    # （搜歌单搬到「歌单」页自己的搜索行），所以文案固定，不再随模式变。
    dlg.edit_kw.returnPressed.connect(dlg._on_search)
    # 输入框尺寸一变就要重摆"浮在它里面的搜索按钮"（见 `_layout_search_btn`）。
    # 装的是本窗自己的 eventFilter（基类那套只在窗口边缘/拖动区才 return True，
    # 点输入框内部照常走正常事件流）。
    dlg.edit_kw.installEventFilter(dlg)
    # 2026-11-23（用户）：搜索历史已删除，搜索框的鼠标点击不再弹任何下拉 ——
    # 原来的弹层会抢走双击的第二下，选词/全选时一闪就没了。
    # 现在只剩"打字 → 在线关联联想"这一路（QCompleter 弹层，平台建议词）。
    # `UnsortedModel` 保证按平台返回的顺序显示，不被它内部重排。
    dlg._kw_model = QStringListModel(dlg)
    dlg._kw_completer = QCompleter(dlg._kw_model, dlg)
    dlg._kw_completer.setCaseSensitivity(Qt.CaseInsensitive)
    dlg._kw_completer.setFilterMode(Qt.MatchStartsWith)
    dlg._kw_completer.setModelSorting(QCompleter.UnsortedModel)
    dlg._kw_completer.setCompletionMode(QCompleter.PopupCompletion)
    dlg._kw_completer.setMaxVisibleItems(config.ONLINE_SEARCH_TIP_SHOW)
    dlg._kw_completer.activated.connect(dlg._on_kw_suggestion_picked)
    try:
        popup = dlg._kw_completer.popup()
        popup.setObjectName("kwPopup")
        # §8.197（用户第 4 条）：下拉是 `Qt::Popup` 顶级控件，**回车会被它吃掉**
        # （等于"搜高亮的联想词"）。为保住"回车 = 搜我输入框里的词"这条既有习惯，
        # 也给它装本窗的过滤器，在 `eventFilter` 里拦下回车。Qt 自己在 popup 上装的
        # 内部过滤器比这里**先装**，而 Qt 的后装过滤器先执行 → 我们这一层先拿到事件。
        popup.installEventFilter(dlg)
        # §8.290（用户）：下拉是 `Qt::Popup` 顶级控件，弹出期间鼠标事件被它抓走 ——
        # 指针即使停在搜索框上，也沿用下拉自己的默认箭头，看起来就像"输入框不再是
        # 文本光标"。把下拉（含 viewport）统一成 I 形光标即可（选择项时也不跳回箭头）。
        popup.setCursor(Qt.IBeamCursor)
        popup.viewport().setCursor(Qt.IBeamCursor)
    except Exception:  # noqa: BLE001
        pass
    # §8.198：popup 刚造出来时**立刻**按当前主题刷一次（`_apply_theme` 有可能在本页
    # 建好之前就跑过一轮，那时 `_kw_completer` 还不存在，会安静跳过）。
    dlg._style_kw_popup()
    dlg.edit_kw.setCompleter(dlg._kw_completer)
    # §8.200（用户）：**输入文本 → 关联下拉**。用 `textEdited`（只有用户真敲键才发，
    # 程序 `setText` 不发），并推迟一轮 —— `textEdited` 是在按键处理**途中**发的，
    # 那时前缀还没算好，当场筛会筛出上一帧的结果。
    dlg.edit_kw.textEdited.connect(dlg._on_kw_text_edited)
    # §2026-11-09（用户）：搜索按钮移到**搜索框内部右端**（原来在框外，「伴奏」也一并删除）。
    # 父控件设成输入框本身，位置由 `_layout_search_btn()` 在每次 resize 时算。
    btn_search = QPushButton()
    btn_search.setObjectName("bareBtn")
    btn_search.setFixedSize(22, 22)
    btn_search.setIconSize(QSize(14, 14))
    btn_search.setIcon(dlg._icon("bx_search", main=True))
    btn_search.setToolTip("搜索")
    btn_search.setCursor(Qt.PointingHandCursor)
    btn_search.setParent(dlg.edit_kw)
    # §8.193（用户 2026-10-03）：**必须用 lambda 把 `clicked` 带的那个 bool 丢掉**。
    # `QPushButton.clicked` 发的是 `clicked(checked: bool)`，PySide6 会按槽能接受的参数
    # 个数把它传进来 —— 而 `_on_search(page=None)` 恰好收 1 个可选参数，于是"点搜索"
    # 实际调的是 `_on_search(False)`。歌曲模式下 `int(page or 1)` 把 False 兜成 1，
    # 所以一直没暴露；歌单模式里判据是 `page is not None`（False 不是 None）→ 走进
    # "取第 N 页"那条，而 `_pl_search` 这时还是空的，`_pl_search_go()` 第一句就 return
    # —— 表现正是用户报的"切到歌单模式后点搜索按钮无效（回车能用）"。
    btn_search.clicked.connect(lambda: dlg._on_search())
    dlg.btn_search = btn_search
    # §2026-09-23（第 6 轮，用户第 1 条）：「返回」**永不再隐藏**，位置在搜索框右侧。
    # 作用：退回**上一次搜索结果**（走内存里的历史栈，不联网）。
    # 没有可返回的记录时**变灰禁用**（`_sync_back_btn`）。
    # §2026-11-09（用户）：去掉边框（`bareBtn`）。
    dlg.btn_back = QPushButton()
    dlg.btn_back.setObjectName("bareBtn")
    dlg.btn_back.setFixedSize(26, 26)
    dlg.btn_back.setIconSize(QSize(16, 16))
    dlg.btn_back.setCursor(Qt.PointingHandCursor)
    dlg.btn_back.clicked.connect(dlg._on_search_back)
    top.addWidget(dlg.combo_platform)
    top.addWidget(dlg.edit_kw, 1)
    top.addWidget(dlg.btn_back)
    box.addLayout(top)

    # 结果列表
    dlg.list = QListWidget()
    # §2026-09-23：本列表的每行是**自定义控件**（曲名 + 收藏/下载按钮），所以
    # objectName 单列一条 QSS 把 `::item` 的内边距清零 —— 通用那条 `padding:5px 8px`
    # 会把行控件挤成 496×18（实测），22px 的按钮根本放不下（会被裁掉上下边）。
    # 内边距改由行控件自己的布局给（见 `_make_row_widget`）。
    dlg.list.setObjectName("resultList")
    dlg.list.setAlternatingRowColors(False)
    dlg.list.itemDoubleClicked.connect(dlg._on_play)
    dlg.list.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.list.customContextMenuRequested.connect(dlg._on_context_menu)
    box.addWidget(dlg.list, 1)

    # 翻页行：第一页 [上一页] [n][n+1][n+2][n+3][n+4] 下一页  第X页
    # §8.193（用户 2026-10-03）：整行包进一个容器控件 —— 钻进某个歌单后要把这行
    # **整行屏蔽**（那边列表里是"这个歌单的歌"，没有分页概念；页码留着的话点一下会跳回
    # "歌单搜索结果的第 N 页"，等于把人从歌单里踢出去）。
    # 裸的 `QHBoxLayout` 没有 `setVisible()`，所以必须有个 `QWidget` 当外壳。
    dlg.pager_row = QWidget()
    pager = QHBoxLayout(dlg.pager_row)
    pager.setContentsMargins(0, 0, 0, 0)
    pager.setSpacing(4)
    dlg.btn_first_page = dlg._make_page_btn("第一页", lambda: dlg._jump_page(1))
    pager.addWidget(dlg.btn_first_page)
    dlg.btn_prev_page = dlg._make_page_btn("上一页", dlg._on_prev_page)
    pager.addWidget(dlg.btn_prev_page)
    dlg._page_btns = []
    for _ in range(_PAGER_WINDOW):
        b = QPushButton("1")
        b.setObjectName("pageBtn")
        b.setCheckable(True)
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedHeight(26)
        b.clicked.connect(dlg._on_page_btn_clicked)
        dlg._page_btns.append(b)
        pager.addWidget(b)
    dlg.btn_next_page = dlg._make_page_btn("下一页", dlg._on_next_page)
    pager.addWidget(dlg.btn_next_page)
    pager.addStretch(1)
    # §2026-09-23（第 6 轮，用户第 3 条）：**去掉右下角的「下载」按钮**。
    # 该按钮原先是 §2026-09-20 从"播放控件行"搬过来的（那行整条删掉后它一直寄居在这里），
    # 现在已无用 —— 下载走每行最右那个行内按钮，或右键菜单「下载到...」，两处都在。
    box.addWidget(dlg.pager_row)
    return page



def build_fav_page(dlg):
    """「收藏」页：在线收藏列表 + 播放/取消收藏/清空。

    §2026-09-23（用户第 4 条）：这个列表存的是**在线歌曲身份**（平台+歌曲 id），
    不是直链 —— 直链会过期，存了也没用（详见 `core/online_favorites.py`）。点击播放
    会重新解析地址（成功过的那条会进 URL 缓存，所以通常是秒开）。

    为什么必须单独一页、不复用搜索结果列表：这个列表的续播语义和搜索结果**不同** ——
    用户明确要求"主窗口的循环模式对此列表生效"（搜索结果仍是"播完即停"）。
    """
    page = QWidget()
    box = QVBoxLayout(page)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(8)

    dlg.lbl_fav_empty = QLabel("还没有收藏。切到「搜索」页，点歌曲右侧的心形按钮即可收藏。")
    dlg.lbl_fav_empty.setWordWrap(True)
    dlg.lbl_fav_empty.setStyleSheet(
        f"color:{dlg._theme_colors()['sub'].name()}; font-size:12px;")
    box.addWidget(dlg.lbl_fav_empty)

    # §8.199（用户："收藏列表项应能拖拽顺序"）：用会自己算落点的列表控件，
    # 落回 `_on_fav_rows_dropped` → `online_favorites.move()` 重排并落盘。
    dlg.fav_list = ReorderListWidget()
    dlg.fav_list.setObjectName("favList")
    dlg.fav_list.setAlternatingRowColors(False)
    dlg.fav_list.itemDoubleClicked.connect(dlg._on_fav_play)
    dlg.fav_list.rows_dropped.connect(dlg._on_fav_rows_dropped)
    dlg.fav_list.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.fav_list.customContextMenuRequested.connect(dlg._on_context_menu)
    box.addWidget(dlg.fav_list, 1)

    # 2026-11-10（用户）：「取消收藏」放回「清空收藏」左侧，两个都在底部右侧；
    # 「清空收藏」保持原位置（放上方容易误操作）。整单播放已移到列表上方。
    bottom = QHBoxLayout()
    bottom.setSpacing(6)
    bottom.addStretch(1)
    dlg.btn_fav_remove = QPushButton("取消收藏")
    dlg.btn_fav_remove.clicked.connect(dlg._on_fav_remove_btn)
    dlg.btn_fav_clear = QPushButton("清空收藏")
    dlg.btn_fav_clear.clicked.connect(dlg._on_fav_clear_btn)
    for b in (dlg.btn_fav_remove, dlg.btn_fav_clear):
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedHeight(26)
        b.setObjectName("pageBtn")
    bottom.addWidget(dlg.btn_fav_remove)
    bottom.addWidget(dlg.btn_fav_clear)
    box.addLayout(bottom)
    return page



def build_history_page(dlg):
    """「历史」页（§8.189，用户 2026-09-29）：**播成功过的在线歌**，最新在前，最多 100 首。

    ```
    +-------------------------------------------------------+
    | 曲名 - 歌手                        时长  ♡  ≡  ⤓      |
    | ...（与搜索/收藏**同一套行控件**：收藏 / 加入列表 / 下载）|
    |                                    [播放]   [清空历史]  |
    +-------------------------------------------------------+
    ```

    与「收藏」页的区别：**不参与续播** —— 双击就是播这一首、播完即停（同搜索结果）。
    因为历史会"边播边重排"（重播置顶），若同时续播，"下一首"会随着重排在列表里乱走
    （用户在两种口径里选了"重播置顶 + 播完即停"）。
    """
    page = QWidget()
    box = QVBoxLayout(page)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(8)

    dlg.lbl_hist_empty = QLabel(
        "还没有播放记录。在线歌曲**起播成功**后会出现在这里（最新在前，最多保留 100 首）。")
    dlg.lbl_hist_empty.setWordWrap(True)
    dlg.lbl_hist_empty.setStyleSheet(
        f"color:{dlg._theme_colors()['sub'].name()}; font-size:12px;")
    box.addWidget(dlg.lbl_hist_empty)

    dlg.history_list = QListWidget()
    dlg.history_list.setObjectName("historyList")
    dlg.history_list.setAlternatingRowColors(False)
    dlg.history_list.itemDoubleClicked.connect(dlg._on_history_play)
    dlg.history_list.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.history_list.customContextMenuRequested.connect(dlg._on_context_menu)
    box.addWidget(dlg.history_list, 1)

    row = QHBoxLayout()
    row.setSpacing(6)
    # 2026-11-10（用户）：底部「播放」移除 —— 整单播放入口统一到页面右上角
    dlg.btn_hist_clear = QPushButton("清空历史")
    dlg.btn_hist_clear.clicked.connect(dlg._on_history_clear_btn)
    for b in (dlg.btn_hist_clear,):
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedHeight(26)
        b.setObjectName("pageBtn")      # §8.272：无边框按钮（与翻页按钮同款）
    row.addStretch(1)
    row.addWidget(dlg.btn_hist_clear)
    box.addLayout(row)
    return page

# ------------------------------------------------------------ 我的列表（§2026-11-07）



def build_mylist_page(dlg):
    """「我的列表」页：左栏选列表 + 右栏看歌（收藏 / 历史 / 歌单收藏 三合一）。

    用户原话：
    > 收藏和历史合并 合并后叫"我的列表"，该选项卡放置于"歌单"选项卡左侧，布局类似于
    > 现在的排行榜列表左右结构，左边约 150px，为各列表名称项，从上到下为：我的收藏，
    > 历史试听（原试听列表），第三项开始为歌单收藏，歌单点击"收藏"则在此处新建一个
    > 列表，名称为歌单名称

    实现上左栏是 `mylist_nav`（`QListWidget`，宽 `_MYLIST_LEFT_W`=150），右栏是
    `_mylist_stack`：0=原来的「收藏」页、1=原来的「历史」页、2=歌单收藏详情。
    把两个旧页面**原样**塞进来 —— 行控件、右键菜单、续播语义都不用重写。
    """
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(6)

    # §8.273（用户）：顶部加「我的列表」标题，标题下面一条横线横跨到右边框
    dlg.lbl_mylist_title = QLabel("我的列表")
    dlg.lbl_mylist_title.setObjectName("mylistTitle")
    outer.addWidget(dlg.lbl_mylist_title)
    # 2026-11-10（用户）：整单播放按钮放到横线**上方**、缩进到与右栏歌曲左对齐；
    # 字号加大并用强调色（原来在标题行右侧太不显眼）。
    _play_row = QHBoxLayout()
    _play_row.setContentsMargins(0, 0, 0, 0)
    _play_row.addSpacing(_MYLIST_LEFT_W + 8 + 1 + 8)
    dlg.btn_mylist_play = PlayListButton("播放此列表")
    dlg.btn_mylist_play.setObjectName("listPlayBtn")
    dlg.btn_mylist_play.setFixedHeight(28)
    dlg.btn_mylist_play.setToolTip("清空当前列表，从第一首开始播放左边选中的列表")
    dlg.btn_mylist_play.clicked.connect(dlg._on_mylist_play_all)
    _play_row.addWidget(dlg.btn_mylist_play)
    _play_row.addStretch(1)
    outer.addLayout(_play_row)
    _hsep = QFrame()
    _hsep.setObjectName("hSep")
    _hsep.setFixedHeight(1)
    outer.addWidget(_hsep)

    box = QHBoxLayout()
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(8)

    left = QWidget()
    left.setFixedWidth(_MYLIST_LEFT_W)
    lv = QVBoxLayout(left)
    lv.setContentsMargins(0, 0, 0, 0)
    lv.setSpacing(6)
    dlg.mylist_nav = QListWidget()
    dlg.mylist_nav.setObjectName("mylistNav")
    dlg.mylist_nav.setAlternatingRowColors(False)
    # 用户 2026-11-08："歌单名称非常长时下方出现横向滚动滑块，取消滑块，过长就截断用「...」"
    dlg.mylist_nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    dlg.mylist_nav.setTextElideMode(Qt.ElideRight)
    dlg.mylist_nav.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.mylist_nav.customContextMenuRequested.connect(dlg._on_mylist_nav_menu)
    dlg.mylist_nav.itemClicked.connect(dlg._on_mylist_nav_clicked)
    lv.addWidget(dlg.mylist_nav, 1)
    box.addWidget(left)

    # §8.272（用户）：左右结构不再各画一圈边框，中间一条竖线分隔即可
    _vsep = QFrame()
    _vsep.setObjectName("vSep")
    _vsep.setFixedWidth(1)
    box.addWidget(_vsep)

    dlg._mylist_stack = QStackedWidget()
    dlg._fav_page = dlg._build_fav_page()
    dlg._history_page = dlg._build_history_page()
    dlg._plsave_page = dlg._build_plsave_page()
    dlg._mylist_stack.addWidget(dlg._fav_page)       # 0
    dlg._mylist_stack.addWidget(dlg._history_page)   # 1
    dlg._mylist_stack.addWidget(dlg._plsave_page)    # 2

    box.addWidget(dlg._mylist_stack, 1)
    outer.addLayout(box, 1)
    return page



def build_plsave_page(dlg):
    """「歌单收藏」详情：标题 + 歌曲列表 + 播放/移除。"""
    page = QWidget()
    box = QVBoxLayout(page)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(8)

    dlg.lbl_plsave_title = QLabel("")
    dlg.lbl_plsave_title.setObjectName("plsaveTitle")
    dlg.lbl_plsave_title.setWordWrap(True)
    box.addWidget(dlg.lbl_plsave_title)

    dlg.plsave_list = QListWidget()
    dlg.plsave_list.setObjectName("plsaveList")
    dlg.plsave_list.setAlternatingRowColors(False)
    dlg.plsave_list.itemDoubleClicked.connect(dlg._on_play)
    dlg.plsave_list.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.plsave_list.customContextMenuRequested.connect(dlg._on_context_menu)
    box.addWidget(dlg.plsave_list, 1)

    row = QHBoxLayout()
    row.setSpacing(6)
    # 2026-11-10（用户）：底部「播放」移除 —— 整单播放入口统一到页面右上角
    dlg.btn_plsave_remove = QPushButton("移除这个列表")
    dlg.btn_plsave_remove.clicked.connect(dlg._on_plsave_remove_btn)
    for b in (dlg.btn_plsave_remove,):
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedHeight(26)
    row.addStretch(1)
    row.addWidget(dlg.btn_plsave_remove)
    box.addLayout(row)
    return page



def build_artist_page(dlg):
    """「歌手」页（§8.250，用户 2026-11-07）：头像网格 + A-Z 字母索引 + 搜索。

    ```
    +-------------------------------------------------------+
    | [搜索歌手…                                  ] [刷新歌手库]|
    | A B C D E F G H I J K L M N O P Q R S T U V W X Y Z #   |
    |  ○周杰伦   ○林俊杰   ○陈奕迅   ○Adele   ○邓紫棋  …     |
    |  共 3960 位歌手 · 缓存 11-07 20:31                      |
    +-------------------------------------------------------+
    ```

    数据全部来自 `core/artist_cache.py`（只增不减的本地索引）：进页先显示缓存，
    缓存过期就后台刷一次；头像由 `core/artist_cover.py` 做磁盘缓存 +
    `QThreadPool` 懒加载（只取当前可视区的，不做全量下载）。
    """
    page = QWidget()
    box = QVBoxLayout(page)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(8)

    top = QHBoxLayout()
    top.setSpacing(6)
    dlg.edit_artist = ChineseLineEdit()
    dlg.edit_artist.setPlaceholderText("搜索歌手，回车按歌手搜歌…")
    dlg.edit_artist.setClearButtonEnabled(True)
    dlg.edit_artist.setFixedHeight(26)
    dlg.edit_artist.textChanged.connect(dlg._on_artist_search_text)
    dlg.edit_artist.returnPressed.connect(dlg._search_current_artist)
    top.addWidget(dlg.edit_artist, 1)
    # §2026-11-07 第四轮（用户："歌手列表搜索栏右侧增加搜索按钮"）：与在线音乐搜索页同款图标按钮。
    dlg.btn_artist_search = QPushButton()
    dlg.btn_artist_search.setObjectName("iconBtn")
    dlg.btn_artist_search.setFixedSize(26, 26)
    dlg.btn_artist_search.setCursor(Qt.PointingHandCursor)
    dlg.btn_artist_search.setIconSize(QSize(16, 16))
    dlg.btn_artist_search.setToolTip("按歌手名搜索歌曲")
    # `clicked(bool)` → 丢掉那个 bool，否则 `_search_current_artist(*args)` 无参更好
    dlg.btn_artist_search.clicked.connect(lambda: dlg._search_current_artist())
    top.addWidget(dlg.btn_artist_search)
    # §8.250（2026-11-07 第三轮）搜索框右侧「后退」：在"歌手网格 ↔ 某歌手热歌"之间回上一步，
    # 最多 30 步（与搜索页 `_NAV_STACK_MAX` 同一套口径）。图标是 `arrow_back_up`。
    dlg.btn_artist_back = QPushButton()
    dlg.btn_artist_back.setObjectName("iconBtn")
    dlg.btn_artist_back.setFixedSize(26, 26)
    dlg.btn_artist_back.setCursor(Qt.PointingHandCursor)
    dlg.btn_artist_back.setIconSize(QSize(16, 16))
    dlg.btn_artist_back.setToolTip("后退（上一步）")
    dlg.btn_artist_back.clicked.connect(dlg._on_artist_back)
    top.addWidget(dlg.btn_artist_back)
    box.addLayout(top)

    # §8.250（用户 2026-11-07）：去掉「刷新歌手库」按钮 —— 缓存随包预置、启动后台自更新，
    # 这里只留搜索框。字母条改成**过滤**语义（含「全部」），不再做滚动跳转。
    letters_wrap = QWidget()
    letters = QHBoxLayout(letters_wrap)
    letters.setContentsMargins(0, 0, 0, 0)
    letters.setSpacing(0)
    dlg._artist_letter_btns = {}
    for key, label, w in [("ALL", "全部", 30)] + [
            (ch, ch, 19) for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ#"]:
        b = QPushButton(label)
        b.setFixedSize(w, 20)
        b.setCursor(Qt.PointingHandCursor)
        b.setFlat(True)
        b.setCheckable(True)
        b.clicked.connect(lambda _=False, c=key: dlg._filter_artist_letter(c))
        letters.addWidget(b)
        dlg._artist_letter_btns[key] = b
    letters.addStretch(1)
    dlg._artist_letters_wrap = letters_wrap
    box.addWidget(letters_wrap)

    # 网格页与"该歌手热歌"页共用一个栈：双击歌手**不跳选项卡**，就地切列表（用户 2026-11-07）。
    dlg.artist_stack = QStackedWidget()

    grid_page = QWidget()
    gl = QVBoxLayout(grid_page)
    gl.setContentsMargins(0, 0, 0, 0)
    gl.setSpacing(6)

    dlg.artist_grid = QListWidget()
    dlg.artist_grid.setObjectName("artistGrid")
    dlg.artist_grid.setViewMode(QListView.IconMode)
    dlg.artist_grid.setResizeMode(QListView.Adjust)
    dlg.artist_grid.setMovement(QListView.Static)
    dlg.artist_grid.setGridSize(QSize(_ARTIST_CELL_W, _ARTIST_CELL_H))
    dlg.artist_grid.setIconSize(QSize(_ARTIST_ICON, _ARTIST_ICON))
    dlg.artist_grid.setWordWrap(True)
    dlg.artist_grid.setSpacing(6)
    # ⚠ 不要开 `setUniformItemSizes(True)`：它会**缓存第一个 item 的 sizeHint**
    # （建项时还没装头像 → 只有文字那么大，58×21），之后 `setIcon()` 装上的头像
    # 仍按 21px 高裁剪 —— 表现就是"每个歌手只露出小半截头像、名字看不见"。
    # 显式给 item 设 sizeHint（见 `_rebuild_artist_grid`）后由 delegate 直接采用，
    # 与"头像何时到位"彻底解耦。
    dlg.artist_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    dlg.artist_grid.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.artist_grid.customContextMenuRequested.connect(dlg._on_artist_menu)
    dlg.artist_grid.itemDoubleClicked.connect(dlg._on_artist_activated)
    dlg.artist_grid.verticalScrollBar().valueChanged.connect(
        lambda _=0: dlg._load_visible_covers())
    gl.addWidget(dlg.artist_grid, 1)

    dlg.lbl_artist_empty = QLabel("还没有歌手数据，正在后台获取，请稍候…")
    dlg.lbl_artist_empty.setWordWrap(True)
    dlg.lbl_artist_empty.setVisible(False)
    gl.addWidget(dlg.lbl_artist_empty)
    dlg.artist_stack.addWidget(grid_page)

    # ---- 歌手热歌页（双击歌手后就在这一页，不跳「在线音乐」选项卡）----
    song_page = QWidget()
    sl = QVBoxLayout(song_page)
    sl.setContentsMargins(0, 0, 0, 0)
    sl.setSpacing(6)
    # §2026-11-08 第七轮（用户："歌手点进去后跟歌单一样，在右上增加「播放」「收藏」
    # 「返回」，另外封面尺寸有些小了，改到 80*80"）：信息行照搬歌单详情页 —— 行高 100，
    # 左侧 80×80 封面，中间歌手名 + 副标题，右侧三个按钮。
    info = QWidget()
    info.setObjectName("artistInfoRow")
    info.setFixedHeight(100)
    ib = QHBoxLayout(info)
    ib.setContentsMargins(0, 0, 0, 0)
    ib.setSpacing(10)
    dlg.lbl_artist_cover = QLabel()
    dlg.lbl_artist_cover.setObjectName("artistSongCover")
    dlg.lbl_artist_cover.setFixedSize(80, 80)
    dlg.lbl_artist_cover.setAlignment(Qt.AlignCenter)
    ib.addWidget(dlg.lbl_artist_cover, 0, Qt.AlignVCenter)
    tv = QVBoxLayout()
    tv.setContentsMargins(0, 0, 0, 0)
    tv.setSpacing(2)
    dlg.lbl_artist_song_title = QLabel("")
    dlg.lbl_artist_song_title.setObjectName("artistSongTitle")
    dlg.lbl_artist_song_title.setWordWrap(False)
    tv.addWidget(dlg.lbl_artist_song_title)
    dlg.lbl_artist_song_sub = QLabel("")
    dlg.lbl_artist_song_sub.setObjectName("artistSongSub")
    dlg.lbl_artist_song_sub.setWordWrap(False)
    tv.addWidget(dlg.lbl_artist_song_sub)
    tv.addStretch(1)
    ib.addLayout(tv, 1)

    dlg.btn_artist_play_all = QPushButton("播放")
    dlg.btn_artist_play_all.setObjectName("plInfoBtn")
    dlg.btn_artist_play_all.setFixedHeight(28)
    dlg.btn_artist_play_all.setCursor(Qt.PointingHandCursor)
    dlg.btn_artist_play_all.setToolTip("从第一首开始播放该歌手的热歌")
    dlg.btn_artist_play_all.clicked.connect(dlg._on_artist_play_all)
    ib.addWidget(dlg.btn_artist_play_all)

    dlg.btn_artist_fav = QPushButton("收藏")
    dlg.btn_artist_fav.setObjectName("plInfoBtn")
    dlg.btn_artist_fav.setFixedHeight(28)
    dlg.btn_artist_fav.setCursor(Qt.PointingHandCursor)
    dlg.btn_artist_fav.setToolTip("把该歌手的热歌收藏到「我的列表」")
    dlg.btn_artist_fav.clicked.connect(dlg._on_artist_fav)
    ib.addWidget(dlg.btn_artist_fav)

    dlg.btn_artist_back2 = QPushButton("返回")
    dlg.btn_artist_back2.setObjectName("plInfoBtn")
    dlg.btn_artist_back2.setFixedHeight(28)
    dlg.btn_artist_back2.setCursor(Qt.PointingHandCursor)
    dlg.btn_artist_back2.setToolTip("返回上一层的歌手网格")
    dlg.btn_artist_back2.clicked.connect(dlg._on_artist_back)
    ib.addWidget(dlg.btn_artist_back2)

    sl.addWidget(info)
    dlg.artist_song_list = QListWidget()
    dlg.artist_song_list.setObjectName("artistSongs")
    dlg.artist_song_list.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.artist_song_list.customContextMenuRequested.connect(dlg._on_context_menu)
    dlg.artist_song_list.itemDoubleClicked.connect(dlg._on_play)
    sl.addWidget(dlg.artist_song_list, 1)
    dlg.artist_stack.addWidget(song_page)
    box.addWidget(dlg.artist_stack, 1)

    dlg.lbl_artist_status = QLabel("")
    box.addWidget(dlg.lbl_artist_status)

    # 运行期状态（不落盘）
    dlg._artist_rows = []
    dlg._artist_built = False
    dlg._artist_refreshing = False
    dlg._artist_thread = None
    dlg._artist_letter = "ALL"     # 当前字母过滤（ALL = 全部字母，按热度排）
    dlg._artist_pix = {}           # 歌手名 → 圆角方形 QPixmap
    dlg._artist_letter_pix = {}    # 首字母 → 圆角方形 QPixmap（无头像/未下载时兜底）
    dlg._artist_pending = set()    # 正在下载的歌手名
    dlg._artist_row_platform = {}  # 歌手名 → 平台（头像候选链"换源"要用）
    dlg._artist_cover_signals = _ArtistCoverSignals(dlg)
    dlg._artist_cover_signals.done.connect(dlg._on_artist_cover)
    # §8.250 第三轮：「换平台刷新头像」单独一路信号（不能与懒加载共用，见类注释）
    dlg._artist_rotate_signals = _ArtistRotateSignals(dlg)
    dlg._artist_rotate_signals.rotated.connect(dlg._on_artist_rotated)
    dlg._artist_pool = QThreadPool(dlg)
    dlg._artist_pool.setMaxThreadCount(4)
    dlg._artist_sync = None        # 启动后的"后台补头像"线程
    # 第三轮（2026-11-07）：网格 / 歌手热歌 两个视图 + 后退栈（最多 `_NAV_STACK_MAX` 步）
    dlg._artist_view = "grid"
    dlg._artist_nav = []
    dlg._artist_song_name = ""
    dlg._artist_song_platform = ""
    dlg._artist_song_rows = []
    dlg._artist_song_thread = None
    dlg._artist_song_token = 0
    dlg._artist_rotating = set()   # 正在"换平台刷新头像"的歌手名

    dlg._apply_artist_theme()
    dlg._sync_artist_back_btn()
    dlg._artist_letter_btns["ALL"].setChecked(True)
    # 缓存非空就排队：软件打开后慢慢把缺的缩略图同步到本地（不挡启动、不抢交互）。
    QTimer.singleShot(2500, dlg._start_artist_cover_sync)
    # 用户口径"每次打开软件联网时更新一次"：名字库过期就在启动后自动刷一遍。
    QTimer.singleShot(6000, dlg._auto_refresh_artists)
    return page



def build_playlist_page(dlg):
    """「歌单」页（§2026-11-07 第四轮：照洛雪歌单页重做布局与交互）。

    ```
    [搜索歌单…                        ] [🔍] [↩]
    [分类▾][子分类▾] [推荐][最热][最新]        [平台▾]
    ┌────────┬────────┬────────┐
    │  封面   │  封面   │  封面   │   ← 卡片网格（封面 + 歌单名 + 作者·数量）
    └────────┴────────┴────────┘
            ‹ [1][2][3][4][5] ›
    ```

    用户口径（2026-11-07）："最上面是搜索栏，第二行最左侧是歌单分类下拉选择，
    最右侧是平台选择……仿洛雪的歌单页面交互方式……列表改用网格显示"。

    点一张卡片 → **同一页**切到"这个歌单的歌"（`pl_stack` 第 1 页），
    左上角「↩」退回网格。搜索与分类浏览共用这个网格，靠「↩」在两者之间来回。
    """
    page = QWidget()
    box = QVBoxLayout(page)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(8)

    # ---- ① 搜索行：搜索框 + 搜索按钮 + 后退按钮 ----
    top = QHBoxLayout()
    top.setSpacing(6)
    dlg.edit_pl_search = ChineseLineEdit()
    dlg.edit_pl_search.setObjectName("searchEdit")
    dlg.edit_pl_search.setPlaceholderText("搜索歌单，回车或点「搜索」")
    dlg.edit_pl_search.setFixedHeight(26)
    dlg.edit_pl_search.setClearButtonEnabled(True)
    dlg.edit_pl_search.returnPressed.connect(dlg._on_pl_search)
    top.addWidget(dlg.edit_pl_search, 1)

    dlg.btn_pl_search = QPushButton()
    dlg.btn_pl_search.setObjectName("iconBtn")
    dlg.btn_pl_search.setFixedSize(26, 26)
    dlg.btn_pl_search.setIconSize(QSize(16, 16))
    dlg.btn_pl_search.setCursor(Qt.PointingHandCursor)
    dlg.btn_pl_search.setToolTip("搜索歌单")
    dlg.btn_pl_search.clicked.connect(dlg._on_pl_search)
    top.addWidget(dlg.btn_pl_search)

    dlg.btn_pl_back = QPushButton()
    dlg.btn_pl_back.setObjectName("iconBtn")
    dlg.btn_pl_back.setFixedSize(26, 26)
    dlg.btn_pl_back.setIconSize(QSize(16, 16))
    dlg.btn_pl_back.setCursor(Qt.PointingHandCursor)
    dlg.btn_pl_back.clicked.connect(dlg._on_pl_back)
    top.addWidget(dlg.btn_pl_back)
    box.addLayout(top)

    # ---- ② 分类抽屉（左） / 排序（中） / 平台（右）----
    # §2026-11-07（用户第 2 条："歌单分类选择仿洛雪的，精简为一个下拉抽屉，点击下拉抽屉
    # 弹出分类选择项（示例如图1），选中后收起"）。原来那两个下拉（组 + 细分标签）合成一个：
    # 按钮上显示当前分类名，点开是一整块"默认 + 分组 chips"的面板（`_on_pl_cat_open`）。
    dlg._pl_filter_row = QWidget()
    filt = QHBoxLayout(dlg._pl_filter_row)
    filt.setContentsMargins(0, 0, 0, 0)
    filt.setSpacing(6)
    dlg.btn_pl_cat = QPushButton("默认")
    dlg.btn_pl_cat.setObjectName("plCatBtn")
    dlg.btn_pl_cat.setFixedHeight(26)
    dlg.btn_pl_cat.setCursor(Qt.PointingHandCursor)
    dlg.btn_pl_cat.setFocusPolicy(Qt.NoFocus)   # 同上：不要焦点虚线框
    dlg.btn_pl_cat.setToolTip("选择歌单分类")
    dlg.btn_pl_cat.clicked.connect(dlg._on_pl_cat_open)
    # §8.293（用户）：按钮文本右侧要有下拉箭头，抽屉弹出时换成 `chevron_up`。
    # Qt 的按钮图标只能排文字左侧 —— 把按钮的布局方向设成 RTL 就能翻到右边
    # （文案全是中文，不受 RTL 影响；`text-align:left` 保证文字仍靠左）。
    from utils import main_icon_path
    dlg.btn_pl_cat.setLayoutDirection(Qt.RightToLeft)
    dlg.btn_pl_cat.setIconSize(QSize(10, 10))
    dlg.btn_pl_cat.setIcon(QIcon(main_icon_path(
        "chevron_down", bool(getattr(dlg, "dark", True)))))
    _fm = dlg.btn_pl_cat.fontMetrics()
    dlg.btn_pl_cat.setMinimumWidth(
        max(_fm.horizontalAdvance(s) for s in ("热门推荐", "热门歌单")) + 52)
    filt.addWidget(dlg.btn_pl_cat)
    # 排序按钮**按平台动态生成**（取值与顺序逐条对齐洛雪的 `songList.js::sortList`）。
    dlg._pl_sort_btns = []          # [(按钮, 排序取值)]
    dlg._pl_sort_bar = QHBoxLayout()
    dlg._pl_sort_bar.setSpacing(4)
    filt.addLayout(dlg._pl_sort_bar)
    filt.addStretch(1)

    dlg.combo_pl_platform = QComboBox()
    # 与搜索页/排行榜页的平台下拉同名 → 吃同一套外观
    dlg.combo_pl_platform.setObjectName("platformCombo")
    # §8.272：与搜索页一致 —— 无边框 + 箭头加大 + 宽 105
    dlg.combo_pl_platform.setProperty("bareCombo", True)
    dlg.combo_pl_platform.setFixedWidth(105)
    for key, label in _PLATFORM_NAMES.items():
        dlg.combo_pl_platform.addItem(label, key)
    dlg.combo_pl_platform.currentIndexChanged.connect(dlg._on_pl_platform_changed)
    _first = dlg.combo_pl_platform.currentData()
    if _first:
        dlg._pl_platform = str(_first)     # 下拉初值 = 第一项，状态必须跟着（见 §8.121.2）
    filt.addWidget(dlg.combo_pl_platform)
    box.addWidget(dlg._pl_filter_row)

    # ---- ②b 分类抽屉（`Qt.Popup`：点外面/再点按钮就收，等同洛雪的浮层）----
    dlg._pl_cat_popup = QFrame(dlg, Qt.Popup)
    dlg._pl_cat_popup.setObjectName("plCatPopup")
    dlg._pl_cat_popup.setFrameShape(QFrame.NoFrame)
    _pp = QVBoxLayout(dlg._pl_cat_popup)
    _pp.setContentsMargins(10, 8, 10, 10)
    _pp.setSpacing(6)
    dlg._pl_cat_scroll = QScrollArea()
    dlg._pl_cat_scroll.setObjectName("plCatScroll")
    dlg._pl_cat_scroll.setWidgetResizable(True)
    # 宽度已按内容算好，不需要横向滚动条（出现只会说明算窄了）
    dlg._pl_cat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    dlg._pl_cat_scroll.setFrameShape(QFrame.NoFrame)
    _inner = QWidget()
    _inner.setObjectName("plCatInner")
    dlg._pl_cat_body = QVBoxLayout(_inner)
    dlg._pl_cat_body.setContentsMargins(0, 0, 0, 0)
    dlg._pl_cat_body.setSpacing(10)
    dlg._pl_cat_scroll.setWidget(_inner)
    _pp.addWidget(dlg._pl_cat_scroll)
    dlg._pl_cat_popup.hide()
    # §8.293：抽屉的显隐要驱动分类按钮的箭头方向（点外面收起也要跟着翻回去）
    dlg._pl_cat_popup.installEventFilter(dlg)

    # ---- ③ 两页：① 歌单网格 ② 某歌单的歌 ----
    dlg.pl_stack = QStackedWidget()
    # 封面下载线程池（与歌手页同一套做法：最多 4 条并发，够铺满一屏又不至于打爆网络）
    dlg._pl_cover_signals = _PlCoverSignals()
    dlg._pl_cover_signals.done.connect(dlg._on_pl_cover)
    dlg._pl_pool = QThreadPool(dlg)
    dlg._pl_pool.setMaxThreadCount(4)

    grid_page = QWidget()
    gv = QVBoxLayout(grid_page)
    gv.setContentsMargins(0, 0, 0, 0)
    gv.setSpacing(6)
    dlg.pl_grid = QListWidget()
    dlg.pl_grid.setObjectName("plGrid")
    dlg.pl_grid.setViewMode(QListView.IconMode)
    dlg.pl_grid.setResizeMode(QListView.Adjust)
    dlg.pl_grid.setMovement(QListView.Static)
    dlg.pl_grid.setWrapping(True)
    dlg.pl_grid.setUniformItemSizes(True)
    # 间距 2：卡片内部左右各留 8px（160 封面居 176 格里），再加 2px 就是 10px 的卡间距。
    # 间距取 6 时"176+6=182 × 3 = 546"会比分栏宽（约 540）多 6px → 只排得下 2 列，
    # 与用户给的洛雪截图（3 列）不符。
    dlg.pl_grid.setSpacing(2)
    dlg.pl_grid.setGridSize(QSize(_PL_CELL_W, _PL_CELL_H))
    dlg.pl_grid.setSelectionMode(QAbstractItemView.SingleSelection)
    dlg.pl_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    dlg.pl_grid.setTextElideMode(Qt.ElideRight)
    # §2026-11-07（用户第 1 条）：**单击只选中**（状态栏显示这首歌单的信息），
    # **双击才进去**。`itemActivated` 在图标模式里也会被回车/双击触发，一并接上
    # （`_on_pl_open` 自带"已在详情页就 return"的守卫，双触发不会重复取数据）。
    dlg.pl_grid.itemClicked.connect(dlg._on_pl_card_clicked)
    dlg.pl_grid.itemDoubleClicked.connect(dlg._on_pl_open)
    dlg.pl_grid.itemActivated.connect(dlg._on_pl_open)
    # §2026-11-08：窗口缩放后要重算"每页几条"（见 `_on_pl_grid_resized`）。
    # 监听 **viewport** 而不是控件本身：真正决定列数/行数的是去掉边距与滚动条后的区域。
    dlg.pl_grid.viewport().installEventFilter(dlg)
    gv.addWidget(dlg.pl_grid, 1)

    dlg.lbl_pl_empty = QLabel("")
    dlg.lbl_pl_empty.setObjectName("plEmpty")
    dlg.lbl_pl_empty.setAlignment(Qt.AlignCenter)
    dlg.lbl_pl_empty.setVisible(False)
    gv.addWidget(dlg.lbl_pl_empty)

    pager = QHBoxLayout()
    pager.setSpacing(2)
    pager.addStretch(1)
    dlg.btn_pl_prev = dlg._make_pl_page_btn("‹", dlg._on_pl_prev_page)
    pager.addWidget(dlg.btn_pl_prev)
    dlg._pl_page_btns = []
    for _ in range(_PL_PAGER_WINDOW):
        b = dlg._make_pl_page_btn("1", dlg._on_pl_page_btn)
        b.setCheckable(True)
        dlg._pl_page_btns.append(b)
        pager.addWidget(b)
    dlg.btn_pl_next = dlg._make_pl_page_btn("›", dlg._on_pl_next_page)
    pager.addWidget(dlg.btn_pl_next)
    pager.addStretch(1)
    gv.addLayout(pager)
    dlg.pl_stack.addWidget(grid_page)

    songs_page = QWidget()
    sv = QVBoxLayout(songs_page)
    sv.setContentsMargins(0, 0, 0, 0)
    sv.setSpacing(6)

    # §2026-11-07（用户第 3 条）：歌单信息行 —— 行高 100，从左到右：
    # 封面（80×80 圆角）→ 歌单信息文本（名称 + 作者/简介）→「播放」「收藏」「返回」。
    # 进入歌单后上一行的分类/排序/平台选择行整行隐藏（`_pl_show_detail`）。
    info = QWidget()
    info.setObjectName("plInfoRow")
    info.setFixedHeight(100)
    ib = QHBoxLayout(info)
    ib.setContentsMargins(0, 0, 0, 0)
    ib.setSpacing(10)

    dlg.lbl_pl_cover = QLabel()
    dlg.lbl_pl_cover.setObjectName("plDetailCover")
    dlg.lbl_pl_cover.setFixedSize(_PL_DETAIL_COVER_W, _PL_DETAIL_COVER_H)
    dlg.lbl_pl_cover.setAlignment(Qt.AlignCenter)
    ib.addWidget(dlg.lbl_pl_cover, 0, Qt.AlignVCenter)

    tv = QVBoxLayout()
    tv.setContentsMargins(0, 0, 0, 0)
    tv.setSpacing(2)
    dlg.lbl_pl_detail = QLabel("")
    dlg.lbl_pl_detail.setObjectName("plDetailTitle")
    dlg.lbl_pl_detail.setWordWrap(False)
    tv.addWidget(dlg.lbl_pl_detail)
    dlg.lbl_pl_sub = QLabel("")
    dlg.lbl_pl_sub.setObjectName("plDetailSub")
    dlg.lbl_pl_sub.setWordWrap(False)
    tv.addWidget(dlg.lbl_pl_sub)
    tv.addStretch(1)
    ib.addLayout(tv, 1)

    dlg.btn_pl_play_all = QPushButton("播放")
    dlg.btn_pl_play_all.setObjectName("plInfoBtn")
    dlg.btn_pl_play_all.setFixedHeight(28)
    dlg.btn_pl_play_all.setCursor(Qt.PointingHandCursor)
    dlg.btn_pl_play_all.setToolTip("从第一首开始播放整个歌单")
    dlg.btn_pl_play_all.clicked.connect(dlg._on_pl_play_all)
    ib.addWidget(dlg.btn_pl_play_all)

    dlg.btn_pl_fav = QPushButton("收藏")
    dlg.btn_pl_fav.setObjectName("plInfoBtn")
    dlg.btn_pl_fav.setFixedHeight(28)
    dlg.btn_pl_fav.setCursor(Qt.PointingHandCursor)
    dlg.btn_pl_fav.setToolTip("收藏到「我的列表」")
    dlg.btn_pl_fav.clicked.connect(dlg._on_pl_fav)
    ib.addWidget(dlg.btn_pl_fav)

    dlg.btn_pl_back2 = QPushButton("返回")
    dlg.btn_pl_back2.setObjectName("plInfoBtn")
    dlg.btn_pl_back2.setFixedHeight(28)
    dlg.btn_pl_back2.setCursor(Qt.PointingHandCursor)
    dlg.btn_pl_back2.setToolTip("返回上一层的歌单列表")
    dlg.btn_pl_back2.clicked.connect(dlg._on_pl_back)
    ib.addWidget(dlg.btn_pl_back2)

    sv.addWidget(info)
    dlg.pl_song_list = QListWidget()
    dlg.pl_song_list.setObjectName("plSongs")
    dlg.pl_song_list.setAlternatingRowColors(False)
    dlg.pl_song_list.itemDoubleClicked.connect(dlg._on_play)
    dlg.pl_song_list.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.pl_song_list.customContextMenuRequested.connect(dlg._on_context_menu)
    sv.addWidget(dlg.pl_song_list, 1)
    dlg.pl_stack.addWidget(songs_page)

    box.addWidget(dlg.pl_stack, 1)
    dlg._apply_pl_theme()
    dlg._sync_pl_back_btn()
    return page



def build_chart_page(dlg):
    """「排行榜」页：**榜单封面网格 + 点进去看歌**（2026-11-11 用户改版）。

    用户："排行榜改版，改成网格图标款（和歌单页类似）"。
    原来那套「左窄栏选榜 + 右歌曲列表」拆成两层：
      · 第一层 = 平台下拉 + 榜单卡片网格（封面格是主题渐变 + ♫ 图标，和歌单页同一套
        IconMode 排布，长名字省略、悬浮看全名）；
      · 第二层 = 某张榜的歌：顶部「返回 / 榜名 / 播放此列表」，下面复用原来的
        `_make_row_widget` 歌曲行（双击播放、右键菜单、收藏/下载全部走既有链路）。
    仍然保留 `chart_board_list` / `chart_list` 两个控件名，旧逻辑与探针的引用路径不变。
    """
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)

    dlg.chart_stack = QStackedWidget()
    outer.addWidget(dlg.chart_stack, 1)

    # ---- ① 榜单网格页 ----
    grid_page = QWidget()
    gv = QVBoxLayout(grid_page)
    gv.setContentsMargins(0, 0, 0, 0)
    gv.setSpacing(6)

    combo_row = QHBoxLayout()
    combo_row.setContentsMargins(0, 0, 0, 0)
    combo_row.setSpacing(0)

    dlg.combo_chart_platform = QComboBox()
    # 与搜索页的平台下拉**同名** → 直接吃 `QComboBox#platformCombo` 那套箭头/高度微调，
    # 不用再抄一遍 QSS（两处外观必须一致，用户对这两个下拉的观感是连着的）。
    dlg.combo_chart_platform.setObjectName("platformCombo")
    # §8.272：与搜索页一致 —— 无边框 + 箭头加大 + 宽 105
    dlg.combo_chart_platform.setProperty("bareCombo", True)
    dlg.combo_chart_platform.setFixedWidth(105)
    # 只放真实平台、**不含聚合**（排行榜没有"聚合"这种概念）。
    for key, label in _PLATFORM_NAMES.items():
        dlg.combo_chart_platform.addItem(label, key)
    dlg.combo_chart_platform.currentIndexChanged.connect(dlg._on_chart_platform_changed)
    # 下拉初值 = 第一项，而 `__init__` 里 `_chart_source` 写的是"kw" —— 平台顺序一改
    # 这两个就对不上了；`addItem` 阶段信号还没接上，所以这里显式对齐一次。
    _first = dlg.combo_chart_platform.currentData()
    if _first:
        dlg._chart_source = str(_first)
    combo_row.addWidget(dlg.combo_chart_platform)
    combo_row.addStretch(1)
    gv.addLayout(combo_row)

    dlg.chart_board_list = QListWidget()
    dlg.chart_board_list.setObjectName("chartGrid")
    dlg.chart_board_list.setViewMode(QListView.IconMode)
    dlg.chart_board_list.setResizeMode(QListView.Adjust)
    dlg.chart_board_list.setMovement(QListView.Static)
    dlg.chart_board_list.setWrapping(True)
    dlg.chart_board_list.setUniformItemSizes(True)
    dlg.chart_board_list.setSpacing(2)
    dlg.chart_board_list.setGridSize(QSize(_PL_CELL_W, _PL_CELL_H))
    dlg.chart_board_list.setSelectionMode(QAbstractItemView.SingleSelection)
    dlg.chart_board_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    dlg.chart_board_list.setTextElideMode(Qt.ElideRight)
    # 2026-11-11（用户）：与歌单页一致 —— 单击选中并在状态栏显示榜单信息，
    # 双击（或回车）才进入歌曲页。
    dlg.chart_board_list.itemClicked.connect(dlg._on_chart_card_clicked)
    dlg.chart_board_list.itemDoubleClicked.connect(dlg._on_chart_card_activated)
    dlg.chart_board_list.itemActivated.connect(dlg._on_chart_card_activated)
    # 2026-11-10（用户）：榜单右键「播放此列表」
    dlg.chart_board_list.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.chart_board_list.customContextMenuRequested.connect(dlg._on_chart_board_menu)
    gv.addWidget(dlg.chart_board_list, 1)
    dlg.chart_stack.addWidget(grid_page)

    # ---- ② 某张榜的歌 ----
    songs_page = QWidget()
    sv = QVBoxLayout(songs_page)
    sv.setContentsMargins(0, 0, 0, 0)
    sv.setSpacing(6)

    head = QHBoxLayout()
    head.setContentsMargins(0, 0, 0, 0)
    head.setSpacing(8)
    dlg.lbl_chart_detail = QLabel("")
    dlg.lbl_chart_detail.setObjectName("chartDetailTitle")
    head.addWidget(dlg.lbl_chart_detail)
    head.addStretch(1)

    dlg.btn_chart_play = PlayListButton("播放此列表")
    dlg.btn_chart_play.setObjectName("listPlayBtn")
    dlg.btn_chart_play.setCursor(Qt.PointingHandCursor)
    dlg.btn_chart_play.setFixedHeight(28)
    dlg.btn_chart_play.setToolTip("清空当前列表，从第一首开始播放当前榜单的全部歌曲")
    dlg.btn_chart_play.clicked.connect(dlg._on_chart_play_all)
    head.addWidget(dlg.btn_chart_play)

    # 2026-11-11（用户）：返回按钮放到「播放此列表」右侧
    dlg.btn_chart_back = QPushButton("返回")
    dlg.btn_chart_back.setObjectName("chartBackBtn")
    dlg.btn_chart_back.setFixedHeight(28)
    dlg.btn_chart_back.setCursor(Qt.PointingHandCursor)
    dlg.btn_chart_back.setToolTip("返回榜单网格")
    dlg.btn_chart_back.clicked.connect(dlg._on_chart_back)
    head.addWidget(dlg.btn_chart_back)
    sv.addLayout(head)

    _hsep = QFrame()
    _hsep.setObjectName("hSep")
    _hsep.setFixedHeight(1)
    sv.addWidget(_hsep)

    dlg.chart_list = QListWidget()
    dlg.chart_list.setObjectName("chartList")
    dlg.chart_list.setAlternatingRowColors(False)
    dlg.chart_list.itemDoubleClicked.connect(dlg._on_play)
    dlg.chart_list.setContextMenuPolicy(Qt.CustomContextMenu)
    dlg.chart_list.customContextMenuRequested.connect(dlg._on_context_menu)
    sv.addWidget(dlg.chart_list, 1)
    dlg.chart_stack.addWidget(songs_page)

    dlg.chart_stack.setCurrentIndex(0)
    dlg._apply_chart_theme()
    return page

# ------------------------------------------- §2026-09-23「榜单」页（数据加载）
