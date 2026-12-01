# -*- coding: utf-8 -*-
"""主界面背景（2026-11-10 用户）。

口径：
  · 背景图铺满**整个主壳**（标题栏 / 侧栏 / 内容区 / 播放条），不再只覆盖主页；
  · 图片每天从四个平台轮流取：优先用各平台「热门歌单」的封面（自带图、不用额外补）；
  · 主页右上角「刷新背景」→ `refresh()` 换下一张；
  · 设置 → 外观设置里的「背景色」（白天/黑夜两套）是兜底：图片关闭或取不到时铺纯色；
  · 离屏探针不联网（不拉起音源桥）。
"""
import datetime
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtNetwork import (
    QNetworkAccessManager, QNetworkReply, QNetworkRequest,
)

try:
    import lx_bridge as _lx
    import theme as _theme
except ImportError:  # pragma: no cover
    from core import lx_bridge as _lx
    from core import theme as _theme

from utils import blur_pixmap

_PLATFORMS = ("kg", "tx", "kw", "wy")
_POOL_LIMIT = 12          # 每个平台取多少张歌单封面
# 2026-11-11（用户）：缩得太小太糊、太大又有台阶感 —— 取 160px 保留轮廓，
# 放大后再补一次真高斯模糊把台阶抹平（见 `_blur_for`）。
_BLUR_SIDE = 160
_BLUR_RADIUS = 10        # 放大后的模糊半径（px）


class Wallpaper(QObject):
    """四平台歌单封面 → 强模糊底，缓存成主壳尺寸的 QPixmap。"""

    changed = Signal()
    _pool_ready = Signal(list)
    _img_ready = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.enabled = bool(_theme.wallpaper_on())
        self.dark = True
        self._net = QNetworkAccessManager(self)
        self._pool = []                 # [(platform, cover_url), …]
        self._pool_loading = False
        self._shift = 0                 # 刷新次数（换下一张）
        self._source = ""               # 当前背景图 URL
        self._raw = None                # 平台图（QPixmap）
        self._cover = None              # 当前歌曲封面（优先于平台图）
        self._blur = None               # 模糊底缓存
        self._blur_key = (0, 0)
        self._img_loading = set()
        self._pool_ready.connect(self._on_pool)
        self._img_ready.connect(self._on_image)

    # ---------------------------------------------------------------- 外部
    def start(self):
        if self.enabled:
            self._ensure_pool()

    def set_theme(self, dark):
        self.dark = bool(dark)
        self._blur = None
        self._blur_key = (0, 0)

    def set_cover(self, pm):
        """当前歌曲封面（`None` = 没封面，退回平台图）。

        有歌时整窗背景跟着封面走（与歌曲播放模式同一口径）；
        下次点「刷新背景」会临时退回平台图，换歌后重新跟随封面。
        """
        valid = pm is not None and not pm.isNull()
        new = QPixmap(pm) if valid else None
        if (new is None and self._cover is None):
            return
        self._cover = new
        self._blur = None
        self._blur_key = (0, 0)
        self.changed.emit()

    def uses_cover(self) -> bool:
        return self._cover is not None and not self._cover.isNull()

    def set_enabled(self, on):
        on = bool(on)
        if on == self.enabled:
            return
        self.enabled = on
        if on:
            if self._cover is not None:
                self._blur = None
                self._blur_key = (0, 0)
            elif self._pool:
                self._pick_and_load()
            else:
                self._ensure_pool()
        else:
            self._blur = None
            self._blur_key = (0, 0)
        self.changed.emit()

    def refresh(self):
        """换下一张背景（主页右上角按钮）。

        播放中优先跟随歌曲封面；点这个按钮会临时退回平台图，
        下一首（`set_cover`）再自动切回封面。
        """
        if not self.enabled:
            return
        self._cover = None
        self._blur = None
        self._blur_key = (0, 0)
        self._shift += 1
        if self._pool:
            self._pick_and_load()
        else:
            self._ensure_pool()
        self.changed.emit()

    # ---------------------------------------------------------------- 取图
    def _ensure_pool(self):
        if self._pool_loading or self._pool:
            return
        # 离屏探针不联网
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        self._pool_loading = True

        def work():
            pool = []
            try:
                with ThreadPoolExecutor(max_workers=len(_PLATFORMS)) as ex:
                    futs = [ex.submit(_lx.playlists, p, limit=_POOL_LIMIT)
                            for p in _PLATFORMS]
                    for p, f in zip(_PLATFORMS, futs):
                        try:
                            lst = list((f.result() or {}).get("list") or [])
                        except Exception:  # noqa: BLE001
                            lst = []
                        for it in lst:
                            u = str((it or {}).get("cover") or "")
                            if u.startswith("http"):
                                pool.append((p, u))
            except Exception:  # noqa: BLE001
                pool = []
            self._pool_ready.emit(pool)

        threading.Thread(target=work, daemon=True).start()

    def _on_pool(self, pool):
        self._pool_loading = False
        self._pool = list(pool or [])
        if self._pool and self.enabled:
            self._pick_and_load()

    def _pick_and_load(self):
        if not self._pool:
            return
        ordinal = datetime.date.today().toordinal()
        plat = _PLATFORMS[(ordinal + self._shift) % len(_PLATFORMS)]
        cands = [u for p, u in self._pool if p == plat]
        if not cands:
            cands = [u for _p, u in self._pool]
        if not cands:
            return
        url = cands[(ordinal // len(_PLATFORMS) + self._shift) % len(cands)]
        if url == self._source and self._raw is not None:
            return
        self._source = url
        self._raw = None
        self._blur = None
        self._blur_key = (0, 0)
        if url in self._img_loading:
            return
        self._img_loading.add(url)
        try:
            req = QNetworkRequest(QUrl(url))
            req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                             QNetworkRequest.NoLessSafeRedirectPolicy)
            rep = self._net.get(req)
        except Exception:  # noqa: BLE001
            self._img_loading.discard(url)
            return

        def done():
            try:
                data = bytes(rep.readAll())
                if (rep.error() == QNetworkReply.NetworkError.NoError) and data:
                    self._img_ready.emit(url, data)
            finally:
                self._img_loading.discard(url)
                rep.deleteLater()

        rep.finished.connect(done)

    def _on_image(self, url, data):
        if url != self._source:
            return
        pm = QPixmap()
        if not pm.loadFromData(bytes(data)):
            return
        self._raw = pm
        self._blur = None
        self._blur_key = (0, 0)
        self.changed.emit()

    # ---------------------------------------------------------------- 绘制
    def paint(self, painter, rect, dark=None):
        """把背景画到 `rect`：兜底色 → 模糊图 → 可读性遮罩。"""
        dark = self.dark if dark is None else bool(dark)
        # 用主题令牌的 `bg`（含强调色染色），保证和主壳/边框属于同一套配色；
        # 不能用 `theme.bg_color()` —— 那是未染色的原始兜底色。
        base = _theme.theme_colors(dark)["bg"]
        if not self.enabled:
            # §8.303（用户）：关背景图时整窗统一用**面板**那一档（与列表/侧栏/播放条
            # 同色）。这里原来铺的是 `bg`（深一档），"主页右栏""列表与播放条之间那条缝"
            # 都没自己画底色，就露出了这一档深色。
            painter.fillRect(rect, _theme.theme_colors(dark)["panel"])
            return
        painter.fillRect(rect, base)
        pm = self._blur_for(rect.width(), rect.height())
        if pm is None or pm.isNull():
            return
        painter.drawPixmap(rect.topLeft(), pm)
        # 整体压一层底色：保证标题/列表文字在花图上仍然可读（白天更重）
        scrim = QColor(base)
        scrim.setAlpha(142 if dark else 178)
        painter.fillRect(rect, scrim)

    def _src_pm(self):
        """当前应作为背景的图：歌曲封面优先，其次平台图。"""
        if self._cover is not None and not self._cover.isNull():
            return self._cover
        return self._raw

    def _blur_for(self, w, h):
        w, h = max(1, int(w)), max(1, int(h))
        src = self._src_pm()
        if src is None or src.isNull():
            return None
        if self._blur is not None and self._blur_key == (w, h):
            return self._blur
        # ① 缩到 _BLUR_SIDE px 再放大：只留大色块（耗时几毫秒）
        small = src.scaled(_BLUR_SIDE, _BLUR_SIDE, Qt.KeepAspectRatioByExpanding,
                           Qt.SmoothTransformation)
        big = small.scaled(w, h, Qt.KeepAspectRatioByExpanding,
                           Qt.SmoothTransformation)
        x = max(0, (big.width() - w) // 2)
        y = max(0, (big.height() - h) // 2)
        # ② 再补一次真模糊：抹掉 160px 放大后的台阶感（只在换图/改尺寸时算一次）
        self._blur = blur_pixmap(
            big.copy(x, y, min(w, big.width()), min(h, big.height())),
            _BLUR_RADIUS)
        self._blur_key = (w, h)
        return self._blur
