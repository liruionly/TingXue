# -*- coding: utf-8 -*-
"""主题令牌（2.0 M0）。

1.x 里每个窗口各自写一份 `_theme_colors()`：颜色字面量散落在
`ui_online_music.py` / `ui_player_window.py` / `ui_playlist_window.py`
等处，改一次配色要改好几处，也不支持用户自定义强调色。

2.0 的做法：**颜色值只在这里定义一份**，各窗口的 `_theme_colors()` 先转发到
`theme_colors()`（兼容层），再逐页替换成令牌名。M0 只做"不改外观"的等价搬运：

    theme_colors(dark=True)  与 1.x `ui_online_music._theme_colors()` 返回的键和值**逐项相同**

键表（1.x 已用到的全部）：

    bg / panel / fg / sub / accent / row_sel / scroll / scroll_hover /
    tab_hover / tab_border / tab_fg

2.0 新增（暂未使用，供主壳/播放条取用）：

    surface / surface2 / border / selection / danger / success

预设与自定义：
    `PRESETS` 是内置的 5 套强调色（暗色取更亮的一档、亮色取更深的一档，
    保证各自背景上的对比度）；`accent_of(preset, dark)` 取预设色；
    `theme_colors(dark, accent="#RRGGBB")` 的 `accent` 参数用于"自定义强调色"。
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage

# 内置主题预设：id -> 显示名 + 明暗两档强调色
PRESETS = {
    "blue":   {"name": "默认蓝", "dark": "#4FC3F7", "light": "#1565C0"},
    "green":  {"name": "墨绿",   "dark": "#4DB6AC", "light": "#00695C"},
    "orange": {"name": "暖橙",   "dark": "#FFB74D", "light": "#E65100"},
    "violet": {"name": "紫罗兰", "dark": "#B39DDB", "light": "#5E35B1"},
    "gray":   {"name": "中性灰", "dark": "#B0BEC5", "light": "#455A64"},
}
DEFAULT_PRESET = "blue"

# 运行时主题（M5）：由组合根在启动/设置变更时写入，各窗口的 `theme_colors()`
# 不直接读配置文件（那是磁盘 IO，且会被 5Hz 的播放条刷新反复调用）。
# 默认值 = 1.x 的写死蓝，保证 M0 的逐值回归不受影响。
# `wallpaper`：主壳是否正在铺背景图（True 时各页面用半透明面板，让图透出来）；
# `bg_light` / `bg_dark`：设置里的两套背景色，作为图片关闭/取不到时的兜底。
_RUNTIME = {"preset": DEFAULT_PRESET, "accent": "", "tint": "",
            "wallpaper": False, "bg_light": "", "bg_dark": ""}


def set_runtime_theme(preset=None, accent=None, tint=None):
    """写入当前生效的主题（`None` = 该项不变）。返回快照，供日志/探针使用。

    `tint`（§8.265）：封面取色时把**封面主色**写进来，只给"中性面"
    （背景/面板/卡片/边框/选中行/滚动条）染色，**不改强调色** ——
    这样勾了"封面取色"时所有窗口底色跟着封面走，而按钮/高亮仍是用户选的主题色。
    空串 = 关闭封面取色，恢复按强调色染色。
    """
    if preset is not None:
        _RUNTIME["preset"] = str(preset or DEFAULT_PRESET)
    if accent is not None:
        _RUNTIME["accent"] = str(accent or "")
    if tint is not None:
        _RUNTIME["tint"] = str(tint or "")
    return dict(_RUNTIME)


def runtime_theme():
    """当前运行时主题快照 `{"preset": str, "accent": str, "tint": str}`。"""
    return dict(_RUNTIME)


def set_runtime_wallpaper(enabled=None, bg_light=None, bg_dark=None):
    """写入"主界面背景"运行时状态（`None` = 该项不变）。

    `enabled` 只表示**主壳是否真的在铺背景图**（壳模式 + 设置里开了图片）；
    各页面的半透明面板据此开关。背景色是图片关闭/取不到时的兜底。
    """
    if enabled is not None:
        _RUNTIME["wallpaper"] = bool(enabled)
    if bg_light is not None:
        _RUNTIME["bg_light"] = str(bg_light or "")
    if bg_dark is not None:
        _RUNTIME["bg_dark"] = str(bg_dark or "")
    return dict(_RUNTIME)


def wallpaper_on() -> bool:
    """主壳此刻是否在铺背景图（决定页面用半透明还是实心底）。"""
    return bool(_RUNTIME.get("wallpaper"))


def bg_color(dark=True) -> QColor:
    """白天/黑夜两套兜底背景色（用户可在「设置 → 外观设置」里改）。"""
    custom = _valid_hex(_RUNTIME.get("bg_dark" if dark else "bg_light"))
    if custom:
        return QColor(custom)
    return QColor(0x20, 0x20, 0x22) if dark else QColor(0xFC, 0xFC, 0xFE)


def surface_css(dark=True, key="panel", alpha=None) -> str:
    """取一个"表面色"的 QSS 值：铺背景图时带 alpha，否则就是实色。

    `key` 是 `theme_colors()` 的键（常用 `panel` / `bg` / `surface2`）。
    `alpha` 只在铺背景图时生效；缺省 0.72（列表/侧栏常用的半透明档）。
    """
    c = theme_colors(bool(dark))
    col = c.get(key) or c["panel"]
    if not wallpaper_on():
        # 2026-11-17（用户）：白天模式页面/列表底色略浓一点（原来的纯白 #FFFFFF
        # 大面积铺开偏刺眼）；只调 `panel`，输入框/卡片仍取纯白，层次不受影响。
        if not dark and key == "panel":
            return "#F4F4F8"
        return col.name()
    a = 0.72 if alpha is None else max(0.0, min(1.0, float(alpha)))
    return f"rgba({col.red()},{col.green()},{col.blue()},{a:.3f})"


def list_panel_css(dark=True, key="panel") -> str:
    """列表容器的底色：铺背景图时**直接透明**（与主底色一致），否则用实色面板。

    §8.288（用户）：铺背景图时「我的列表」「本地与下载」的列表容器还压着一层半透明
    面板色，和周围主底色（背景图）能看出一圈方框。列表本来就是整页里的一块内容，
    不该有单独的底色 —— 铺图时让它完全透出背景，未铺图时仍用面板色保持层次。
    """
    if wallpaper_on():
        return "transparent"
    # 与页面底色同源（白天模式会返回略浓的 #F4F4F8），避免列表比页面更白一块
    return surface_css(dark, key)


def runtime_tint(dark=True):
    """封面取色染色的基准色（`QColor`）。没开/无效时回退强调色。"""
    custom = _valid_hex(_RUNTIME.get("tint"))
    return QColor(custom) if custom else QColor(runtime_accent(bool(dark)))


def runtime_accent(dark=True):
    """当前生效的强调色：自定义合法色优先，否则取预设的明/暗档。"""
    custom = _valid_hex(_RUNTIME.get("accent"))
    if custom:
        return custom
    return accent_of(_RUNTIME.get("preset") or DEFAULT_PRESET, bool(dark))


def accent_of(preset=DEFAULT_PRESET, dark=True):
    """取预设强调色（`preset` 不存在时退回默认蓝）。"""
    p = PRESETS.get(str(preset or "")) or PRESETS[DEFAULT_PRESET]
    return p["dark"] if dark else p["light"]


def _valid_hex(s):
    """`#RRGGBB` / `#AARRGGBB` 之类的基础校验；不合法返回空串。"""
    t = str(s or "").strip()
    if not t.startswith("#"):
        return ""
    body = t[1:]
    if len(body) not in (6, 8):
        return ""
    try:
        int(body, 16)
    except ValueError:
        return ""
    return t


def theme_colors(dark=True, accent=None):
    """返回当前主题的颜色令牌（QColor / 字符串混用，与 1.x 完全一致）。

    `accent` 传入合法的 `#RRGGBB` 时用它当强调色（自定义主题）；
    否则用**运行时强调色**（预设/自定义，默认蓝 = 1.x 的写死值）。

    §8.262（用户 2026-11-08："既然要变，整个 UI 都随着变化"）：
    非默认强调色会把**中性面（背景/面板/卡片/边框/选中行/滚动条）**按强调色
    轻微染色。默认蓝保持 1.x 的原始中性色，避免 M0 基线与既有截图全变。
    """
    dark = bool(dark)
    acc = _valid_hex(accent)
    if acc:
        accent_color = QColor(acc)
    else:
        accent_color = QColor(runtime_accent(dark))
    # §8.265：中性面染色基准 = 封面取色（若开）否则强调色。
    tint_color = runtime_tint(dark) if not acc else accent_color
    # 默认蓝 = 原始中性面（M0 的逐值回归）；其它预设/自定义色/封面色才整体染色。
    _tinted = tint_color.name().lower() not in ("#4fc3f7", "#1565c0")

    bg = bg_color(dark)
    _bg_custom = bool(_valid_hex(_RUNTIME.get("bg_dark" if dark else "bg_light")))
    panel = QColor(0x2A, 0x2A, 0x2E) if dark else QColor(0xFF, 0xFF, 0xFF)
    row_sel = QColor(0x3A, 0x4A, 0x5E) if dark else QColor(0xDC, 0xEF, 0xFA)
    scroll = QColor(0x55, 0x55, 0x55) if dark else QColor(0xC0, 0xC0, 0xC0)
    scroll_hover = QColor(0x77, 0x77, 0x77) if dark else QColor(0xA0, 0xA0, 0xA0)
    tab_border = "#3c3c3c" if dark else "#dcdcdc"
    tab_hover = "rgba(255,255,255,0.10)" if dark else "rgba(0,0,0,0.06)"
    surface = QColor(0x26, 0x26, 0x2A) if dark else QColor(0xF7, 0xF7, 0xFA)
    surface2 = QColor(0x2F, 0x2F, 0x34) if dark else QColor(0xEF, 0xEF, 0xF4)
    border = QColor(0x3A, 0x3A, 0x40) if dark else QColor(0xDC, 0xDC, 0xE2)
    if _tinted:
        # 封面取色（tint 非空且没有显式传 accent）用较明显的一档权重
        _cover = bool(_valid_hex(_RUNTIME.get("tint"))) and not acc
        w = _WEIGHTS[("cover" if _cover else "accent", dark)]
        if not _bg_custom:
            # 用户自定义了背景色时不再染色 —— 那个色是他自己选的
            bg = _mix(bg, tint_color, w["bg"])
        panel = _mix(panel, tint_color, w["panel"])
        surface = _mix(surface, tint_color, w["surface"])
        surface2 = _mix(surface2, tint_color, w["surface2"])
        border = _mix(border, tint_color, w["border"])
        row_sel = _mix(row_sel, tint_color, w["row_sel"])
        scroll = _mix(scroll, tint_color, w["scroll"])
        scroll_hover = _mix(scroll_hover, tint_color, w["scroll"])
        tab_border = _mix(QColor(0x3C, 0x3C, 0x3C) if dark else QColor(0xDC, 0xDC, 0xDC),
                          tint_color, w["tab"]).name()
        tab_hover = (f"rgba({tint_color.red()},{tint_color.green()},"
                     f"{tint_color.blue()},{w['hover']})")
    return {
        "bg": bg,
        "panel": panel,
        "fg": QColor(0xE8, 0xE8, 0xE8) if dark else QColor(0x22, 0x22, 0x22),
        # 2026-11-21（用户）：次要文字再拉开一档 —— 黑夜更亮、白天更暗
        "sub": QColor(0xB8, 0xB8, 0xC2) if dark else QColor(0x6A, 0x6A, 0x72),
        "accent": accent_color,
        "row_sel": row_sel,
        # 列表滚动条滑块（§2026-09-23 用户加的；放令牌里避免 QSS 里引用未定义变量）
        "scroll": scroll,
        "scroll_hover": scroll_hover,
        # 标题栏选项卡（口径与 ui_playlist_window._apply_theme 完全一致，探针会逐值比）
        "tab_hover": tab_hover,
        "tab_border": tab_border,
        "tab_fg": "#e0e0e0" if dark else "#333333",
        # ---- 2.0 新令牌（1.x 未使用；主壳/播放条/卡片后续取用）----
        "surface": surface,
        "surface2": surface2,
        "border": border,
        "selection": row_sel,
        "danger": QColor(0xE5, 0x73, 0x73) if dark else QColor(0xC6, 0x28, 0x28),
        "success": QColor(0x81, 0xC7, 0x84) if dark else QColor(0x2E, 0x7D, 0x32),
    }


# §8.266：中性面染色权重，分两档 ——
#   `accent`：§8.262 起的自定义强调色染色（克制值，不改）；
#   `cover` ：封面取色。用户实测"取到的色不明显"，整体上调一档，
#             但幅度仍压在半透明级别（暗色 bg 15%、亮色 bg 7%），过了会发花。
_WEIGHTS = {
    ("accent", True): {"bg": 0.10, "panel": 0.13, "surface": 0.13, "surface2": 0.15,
                       "border": 0.30, "row_sel": 0.30, "scroll": 0.20,
                       "tab": 0.22, "hover": 0.13},
    ("accent", False): {"bg": 0.05, "panel": 0.06, "surface": 0.07, "surface2": 0.10,
                        "border": 0.22, "row_sel": 0.28, "scroll": 0.15,
                        "tab": 0.18, "hover": 0.08},
    ("cover", True): {"bg": 0.15, "panel": 0.18, "surface": 0.18, "surface2": 0.20,
                      "border": 0.32, "row_sel": 0.32, "scroll": 0.24,
                      "tab": 0.26, "hover": 0.16},
    ("cover", False): {"bg": 0.07, "panel": 0.08, "surface": 0.09, "surface2": 0.12,
                       "border": 0.24, "row_sel": 0.28, "scroll": 0.18,
                       "tab": 0.22, "hover": 0.10},
}


def _mix(base, accent, weight):
    """把 `base` 按 `weight`（0~1）向 `accent` 混合（保留 base 的 alpha）。"""
    try:
        w = max(0.0, min(1.0, float(weight)))
        a = QColor(accent)
        r = int(round(base.red() * (1.0 - w) + a.red() * w))
        g = int(round(base.green() * (1.0 - w) + a.green() * w))
        b = int(round(base.blue() * (1.0 - w) + a.blue() * w))
        return QColor(r, g, b, base.alpha())
    except Exception:  # noqa: BLE001
        return QColor(base)


def _normalize_tint(color, dark=True):
    """把主色拉到"染得出来"的区间（§8.266）。

    只取色相，饱和度/明度按主题重新定档：暗色底很暗，若直接混一个同样暗的
    深色，肉眼等于没变化；亮色底很浅，混一个高明度的浅色同样看不出。
    档位刻意保守（暗色 V≤0.72、亮色 V≤0.62），避免染成一块荧光板。
    """
    c = QColor(color)
    h, s, v, _a = c.getHsvF()
    if h < 0:
        return QColor(runtime_accent(dark))
    if dark:
        s = min(0.80, max(0.45, s))
        v = min(0.72, max(0.55, v))
    else:
        s = min(0.70, max(0.35, s))
        v = min(0.62, max(0.45, v))
    return QColor.fromHsvF(float(h), float(s), float(v))


def cover_color(image, dark=True):
    """从封面图提取"主色"（M5 封面取色；§8.266 改为主色提取）。

    旧做法是全图 16×16 求平均 —— 多色封面一平均就成了脏灰，白边/黑边还会把
    结果冲淡，用户看到的就是"取不准"。现在：

      ① 缩到 48×48（采样够用，一次几毫秒）；
      ② 丢掉近黑、近白、低饱和像素（黑边、白边、灰字不参与）；
      ③ 按色相 15° 分桶，桶得分 = Σ(饱和度 × 明度)；
      ④ 占比 < 6% 的桶不参评（小 logo 不该盖过大色块），取最高分那桶；
      ⑤ 桶内按同权重求 RGB 平均，再经 `_normalize_tint()` 归一。

    全部像素都被过滤掉（黑白封面）或没有有效色相时，回退当前强调色 ——
    黑白封面不该把界面染成一块灰板。
    """
    try:
        if image is None or image.isNull():
            return QColor(runtime_accent(dark))
        small = image.scaled(48, 48, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        buckets = {}                      # 色相桶 -> [r*w, g*w, b*w, Σw, 像素数]
        for y in range(small.height()):
            for x in range(small.width()):
                p = small.pixelColor(x, y)
                if p.alpha() < 32:
                    continue
                h, s, v, _a = p.getHsvF()
                if h < 0 or s < 0.12 or v < 0.12 or v > 0.96:
                    continue
                rec = buckets.get(int(h * 24.0) % 24)
                if rec is None:
                    rec = buckets[int(h * 24.0) % 24] = [0.0, 0.0, 0.0, 0.0, 0]
                w = s * v
                rec[0] += p.red() * w
                rec[1] += p.green() * w
                rec[2] += p.blue() * w
                rec[3] += w
                rec[4] += 1
        if not buckets:
            return QColor(runtime_accent(dark))
        total = float(sum(r[4] for r in buckets.values()))
        best = None
        best_score = 0.0
        for rec in buckets.values():
            if rec[4] / total < 0.06:
                continue
            if rec[3] > best_score:
                best_score, best = rec[3], rec
        if best is None or best[3] <= 0:
            return QColor(runtime_accent(dark))
        c = QColor(int(round(best[0] / best[3])),
                   int(round(best[1] / best[3])),
                   int(round(best[2] / best[3])))
        return _normalize_tint(c, dark)
    except Exception:  # noqa: BLE001
        return QColor(runtime_accent(dark))


def tint_pair(color, dark=True):
    """封面取色的低饱和渐变两端色（播放条氛围）。

    以主色的**色相**为基准，把饱和度压到 0.2~0.38，明度按主题取一档：
    暗色 0.16→0.22，亮色 0.96→0.90。这样无论封面多艳，都不会盖过曲名/控件。
    """
    c = QColor(color) if not isinstance(color, QColor) else QColor(color)
    if not c.isValid():
        c = QColor(runtime_accent(dark))
    h, s, _l, _a = c.getHslF()
    if h < 0:
        h = 0.0                       # 白/灰/黑没有色相
        s = 0.0
    if dark:
        s = min(0.38, max(0.20, s or 0.28))
        l1, l2 = 0.16, 0.22
    else:
        s = min(0.26, max(0.12, (s or 0.18) * 0.7))
        l1, l2 = 0.96, 0.90
    return (QColor.fromHslF(float(h), float(s), l1),
            QColor.fromHslF(float(h), float(s), l2))


# §8.262：本项目同时存在 `import theme`（界面模块）与 `from core import theme`
# （组合根/测试）两种写法。若两者被当成不同模块加载，`_RUNTIME` 会有两份 ——
# 设置页改了强调色，界面读到的仍是默认蓝（用户看到的"上半部分不跟着变"）。
# 这里把第一次加载的模块注册成两个名字，后续两种写法拿到同一个对象。
import sys as _sys
_sys.modules.setdefault("theme", _sys.modules[__name__])
_sys.modules.setdefault("core.theme", _sys.modules[__name__])
