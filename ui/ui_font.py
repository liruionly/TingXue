# -*- coding: utf-8 -*-
"""全局外观字体：统一设置字体族 / 字号，并让各窗口 QSS 里的硬编码字号跟着缩放。

§8.202（用户）："设置增加选项卡『外观设置』……外观设置内增加字体设置，可设置字体、
字号（自适应行距）。"

## 为什么不能只调 `QApplication.setFont()`

项目 15 个 UI 文件里有 111 处 `font-size:Npx` 写死在窗口级 QSS 里。窗口级 QSS 的优先级
高于应用级字体 —— 只设 `app.setFont()` 的话，这些控件**一点都不会变**。

所以这里做两件事：
  1. 字体族 + 基准字号 → `QApplication.setFont()`（给**没有**写 QSS 字号的控件，以及
     `QToolTip`、下拉弹层这类跟随应用字体的控件）；
  2. **包装 `QWidget.setStyleSheet`**：每次有控件设样式表，先把原始串存进控件属性
     `_ui_font_raw`，再按 `字号 / 12` 的比值缩放其中的 `font-size:Npx`（以及列表
     `::item { height:Npx }` —— 行高跟着字走，这就是"自适应行距"），最后交给原方法。

存原始串是关键：主题切换时各窗口会**重新**调 `setStyleSheet`（又是一份 12px 的原始 QSS），
重设时从原始串算起，不会一层层放大（否则切几次主题字号就飞了）。改字号时也遍历
`app.allWidgets()` 用原始串重算一遍即可立刻生效，不用重启。

12px 是各窗口 QSS 里"标准正文"的原始字号基线，缩放比 = 当前字号 / 12。
§8.259（用户 2026-11-08）：默认字号改为 **14px**，所以默认视觉整体放大约 17%；
QSS 原始串仍按 12px 写，换主题重新 setStyleSheet 时从原始串重算，不会叠乘。
"""
import re

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QWidget

import config

BASELINE_PX = 12.0
_RAW_PROP = "_ui_font_raw"
_RATIO_PROP = "_ui_font_ratio"

# 当前缩放比（1.0 = 原始 QSS 原样使用）
_ratio = 1.0
_installed = False
_orig_widget_set = None
_orig_app_set = None
_default_family = ""
_default_font = None        # 装补丁前的应用字体（用于取字体族）
# §8.268：上一次真正套用的（字体族, 字号）。设置页初始化/重复回调会拿同样的值
# 再调一次 `apply()` —— 那会让全树重新排一遍，没有任何视觉变化，直接跳过。
_LAST = {"family": None, "size": None}

_RE_FONT = re.compile(r"(font-size\s*:\s*)([0-9]*\.?[0-9]+)(px)", re.IGNORECASE)
# 列表行高：只动 `::item` 块里的 height（其它 height 多用于分隔线等 1px 细线，不能缩放）
_RE_ITEM_BLOCK = re.compile(r"([^{}]*::item[^{}]*)\{([^}]*)\}", re.IGNORECASE)
_RE_ITEM_HEIGHT = re.compile(r"((?:min-|max-)?height\s*:\s*)([0-9]*\.?[0-9]+)(px)",
                             re.IGNORECASE)


def _px(v: float, ratio: float) -> str:
    """缩放一个像素值（至少 1px，取整）。"""
    return str(max(1, int(round(float(v) * ratio))))


def _scale_one(m):
    return m.group(1) + _px(m.group(2), _ratio) + m.group(3)


def _scale_item_height(m):
    head, body = m.group(1), m.group(2)
    body = _RE_ITEM_HEIGHT.sub(lambda mm: mm.group(1) + _px(mm.group(2), _ratio) + mm.group(3),
                               body)
    return head + "{" + body + "}"


def scale_qss(qss: str, ratio: float = None) -> str:
    """按缩放比处理一份 QSS（比值 1.0 时**原样返回**，保证默认无回归）。"""
    r = _ratio if ratio is None else float(ratio)
    if not qss or abs(r - 1.0) < 1e-6:
        return qss
    old = _ratio
    try:
        globals()["_ratio"] = r
        out = _RE_FONT.sub(_scale_one, qss)
        out = _RE_ITEM_BLOCK.sub(_scale_item_height, out)
        return out
    finally:
        globals()["_ratio"] = old


def install(app) -> None:
    """装一次（重复调用无害）：接管 `setStyleSheet`，把原始串存下来。"""
    global _installed, _orig_widget_set, _orig_app_set, _default_family, _default_font
    if _installed:
        return
    _default_family = app.font().family()
    _default_font = QFont(app.font())

    _orig_widget_set = QWidget.setStyleSheet
    _orig_app_set = QApplication.setStyleSheet

    def _widget_set(self, qss):
        raw = "" if qss is None else str(qss)
        try:
            # §8.267：同一控件、同一原始串、同一缩放比 → 什么都没变，直接跳过。
            # 字体族切换时应用级 QSS 内容不变，这一条能省掉全进程重抛光（实测 ≈2.2s）；
            # 主题切换时各窗口的串会变，照常重设。
            if (self.property(_RAW_PROP) == raw
                    and self.property(_RATIO_PROP) == _ratio):
                return
            self.setProperty(_RAW_PROP, raw)
            self.setProperty(_RATIO_PROP, _ratio)
            _orig_widget_set(self, scale_qss(raw))
        except Exception:  # noqa: BLE001  兜底：包装出问题也不能让设样式失败
            _orig_widget_set(self, qss)

    def _app_set(self, qss):
        raw = "" if qss is None else str(qss)
        try:
            if (self.property(_RAW_PROP) == raw
                    and self.property(_RATIO_PROP) == _ratio):
                return
            self.setProperty(_RAW_PROP, raw)
            self.setProperty(_RATIO_PROP, _ratio)
            _orig_app_set(self, scale_qss(raw))
        except Exception:  # noqa: BLE001
            _orig_app_set(self, qss)

    QWidget.setStyleSheet = _widget_set
    QApplication.setStyleSheet = _app_set
    _installed = True


def apply(app, family=None, size=None) -> None:
    """套用字体族与字号：设应用字体 + 用原始串重设所有带样式表的控件。

    `family` 空串 = 系统默认字体；`size` 单位 px（与项目 QSS 一致），范围见 config。
    """
    global _ratio
    if not _installed:
        install(app)
    if family is None:
        family = config.ui_font_family()
    if size is None:
        size = config.ui_font_size()
    try:
        size = max(config.UI_FONT_SIZE_MIN, min(config.UI_FONT_SIZE_MAX, int(size)))
    except Exception:  # noqa: BLE001
        size = config.UI_FONT_SIZE_DEFAULT

    _ratio = float(size) / BASELINE_PX

    _fam_now = str(family or "").strip()
    if _LAST["family"] == _fam_now and _LAST["size"] == int(size):
        return
    _LAST["family"] = _fam_now
    _LAST["size"] = int(size)

    # 1) 应用字体：字体族 + 像素字号（px 与项目 QSS 同口径，避免 pt/px 混算）
    # §8.259：默认字号 14 也必须真的下发给应用字体；旧版"默认就还原系统字体"
    # 会让没写 QSS 的控件仍停在 ~12px，与用户要求不一致。
    try:
        fam = str(family or "").strip()
        f = QFont(_default_font or app.font())
        f.setFamily(fam or _default_family or f.family())
        f.setPixelSize(int(size))
        app.setFont(f)
        try:
            app.setFont(f, "QToolTip")      # 悬浮提示跟随（它不吃 QWidget 的字体）
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass

    # 2) 所有带原始 QSS 的控件按新比值重算（含应用级样式表）
    #    §8.267：走包装后的 `setStyleSheet`，内容与缩放比都没变时它自己会跳过 ——
    #    只换字体族（不动字号）时不必把上千个控件重新抛光一遍。
    try:
        ap_raw = app.property(_RAW_PROP)
        if ap_raw:
            app.setStyleSheet(str(ap_raw))
    except Exception:  # noqa: BLE001
        pass
    try:
        for w in app.allWidgets():
            raw = w.property(_RAW_PROP)
            if raw:
                w.setStyleSheet(str(raw))
    except Exception:  # noqa: BLE001
        pass
