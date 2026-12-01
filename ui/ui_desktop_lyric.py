# -*- coding: utf-8 -*-
r"""桌面歌词窗（§2026-09-24 用户第 2 轮）。

用户要求（本轮原话）：
    「窗口两行即可，不过，这透明悬浮窗口不是应该可以自由调整大小的吗？锁定歌词可以在
      "词"按钮上增加右键开关（与洛雪逻辑一样），另外设置中增加"桌面歌词"选项卡，可设置
      歌词字号、颜色、锁定、显示位置等信息。字号初始默认先设置为48，看到实际效果再调整。
      我觉得洛雪的逻辑挺好（他的音频可视化（实验）暂时不需要），绝大部分可以复刻他的逻辑」

复刻洛雪的那几件事（对照 `lx-music-desktop/src/{main/modules/winLyric, renderer-lyric}`）：
  · **窗口**：无边框 + 透明 + 置顶 + 不进任务栏（`Qt.Tool`）+ 可自由缩放。
    缩放**走 Windows 原生**（`QWindow.startSystemResize`）—— 洛雪在 Windows 上同样是
    `resizable: isWin` 交给系统（`App.vue` 里 `isShowResize = window.os != 'windows'`），
    而本项目基类那套"矩形框预览覆盖层"用在本窗上会把黄色预览框**卡在屏幕上**（§8.131）；
  · **拖动**：按在**歌词字上**=手动滚动（3 秒后恢复自动，同洛雪 `isStopScroll` + 3s 定时）；
    按在**空白处**=搬窗口（洛雪 `setWindowBounds`，这里用 `startSystemMove`）；
  · **版面**：一行高 = 文字行盒 × 换行行数 + 上下各一份行距（洛雪 `.line-content`
    `line-height:1.2` + `margin: var(--line-gap) 0`）；超宽**换行**不截断
    （洛雪默认 `ellipsis:false` + `overflow-wrap:break-word`）；`dl_align` 决定当前行
    贴顶/居中/贴底（洛雪 `scrollAlign` 的 top/center）；
  · **配色**：当前行=`color_played`，其它行=`color_unplayed`（洛雪 line-mode 的 `.active`）；
  · **描边**：同文案按 8 个方向各偏移若干像素先画一遍（等价洛雪 CSS 的多方向 `text-shadow`）；
  · **锁定**：整窗鼠标穿透（`WS_EX_TRANSPARENT`，结论见 `ui_win_overlay`）+ 藏起工具条；
  · **暂停隐藏 / 不透明度 / 字号 / 行距 / 颜色 / 位置记忆**：都是洛雪 `desktopLyric.*` 的同名项；
  · **竖排（§8.142，用户第 3 轮）**：按古书习惯**从右到左**排"列"，一个字一个字往下堆
    （字保持正立）。洛雪**有**这一项（`desktopLyric.direction` = horizontal/vertical，
    见 `renderer-lyric/components/layout/LyricVertical/`，那边是 CSS `writing-mode: vertical-rl`）——
    我们把它那套**数值规则**逐条抄过来（列宽 = 字号×1.2、字距 = 字号+5px、列距 = gap×1.06、
    滚动轴走 X、拖拽跟 x），只是 Qt 没有书写模式，用逐字自绘等价实现（对照见 §8.142.4）；
  · **错位显示（§8.142）**：逐句**跨轴**交替 —— 横排居左/居右、竖排居上/居下。
    这一项洛雪**没有**（它只有一句静态的 `desktopLyric.style.align`），是本项目自己加的。

不做的（用户明确说暂时不要）：音频可视化、全屏隐藏（听雪主窗没有全屏模式）。
"""
import math
import time
from functools import lru_cache

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap, QRegion, QTextLayout, QTextOption,
)
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget,
)

try:
    import lyrics as _lyrics
except ImportError:  # pragma: no cover
    from core import lyrics as _lyrics
import config                                   # §8.147：九宫格/尺寸默认值（不再本地抄一份）
try:
    import ui.ui_win_overlay as _native
except ImportError:  # pragma: no cover
    import ui_win_overlay as _native
try:
    import ui.ui_frameless_dialog as _fr
except ImportError:  # pragma: no cover
    import ui_frameless_dialog as _fr

# ---- 版面常量（**逐条对照洛雪** `renderer-lyric/assets/styles/layout.less`）----
_MIN_W, _MIN_H = 140, 44              # 洛雪 minWidth/minHeight = 38；这里给"一行 + 工具条"留够
_PAD_X, _PAD_Y = 14, 8                # 文字四周留白
_LINE_H_RATIO = 1.2                   # 文字行盒 = 字号 × 该值（洛雪 `.line-content{line-height:1.2}`）
_LINE_GAP_DEFAULT = 15                # 行距 px（洛雪 `desktopLyric.style.lineGap` 默认 15）
_LINE_PAD_RATIO = 0.14                # 行内左右留白 = 字号 × 该值（洛雪 `.font-lrc{padding:0 .14em}`
                                      #  —— 给描边留出位置，不然大字号的描边会被裁掉）
_BAR_H = 44                           # 顶部悬浮工具条高度（§8.133 用户："按钮都看不清"→ +70%）
_BAR_BTN_H = _BAR_H - 6               # 条内按钮高
_BAR_BTN_MIN_W = 34                   # 条内按钮最小宽
# §8.158（用户 2026-09-25）：竖排时工具条**整条竖过来**（贴在右边缘、占满整列）。
#   为什么要竖：条里 10 个元素横向要 ≈ 510px（关/锁/置顶/提前/偏移/延迟/A-/A+/亮-/亮+ 各带内边距），
#   而竖排时窗口长宽对调、宽度只剩 ≈ 256px → 布局被压到 244px，按钮就挤成一团（用户实报）。
#   竖过来之后宽度方向只要装得下一个按钮，高度方向有整窗那么长，10 个按钮绰绰有余。
_BAR_W_V = 48                         # 竖排时工具条的宽度
_BAR_BTN_H_V = 32                     # 竖排时按钮的高度
_EDGE_MARGIN = 6                      # 边缘缩放热区宽度（洛雪 `.resize` 宽 6px）
# §8.158：量"一个汉字多宽"用的**样字**。★ 不能只量一个字：回退字体里不同汉字的 advance
# 可以不一样（实测本机离屏字体「汉」=36 而「一」=38.25，差 6% —— 16 个字就是 100px，
# 足以让"刚好够宽"的框把整行挤到换行、进而裁掉上下两行）。取一组的最大值才兜得住。
_CJK_SAMPLE = "汉字国一龘囊警"
_OFFSET_STEP_MS = config.DL_OFFSET_STEP_MS   # 「提前/延迟」按钮一次走多少毫秒（§8.149 移到 config）
_OFFSET_LBL_W = 54                    # 两个「提前/延迟0.5s」中间那个偏移量标签的最小宽
                                      # （§8.149：固定宽度，否则数字一变按钮就左右跳）
_FONT_FAMILY_DEFAULT = "微软雅黑"      # 歌词字体默认值（设置页可换）

# ---- 行为常量 ----
_ANIM_MS = 16                         # 滚动动画节拍
_SCROLL_MS = 260                      # 一次滚动补间时长（洛雪 scrollTo 300ms）
_MANUAL_MS = 3000                     # 手动滚动后多久恢复自动（洛雪 3000）
_SAVE_DEBOUNCE_MS = 500               # 位置/尺寸落盘防抖（洛雪同名 500）
_TOPMOST_BEAT_MS = 1500               # 置顶"心跳"（洛雪 500ms；这里放宽，代价更低）
_DIM_ALPHA = 0.05                     # 暂停隐藏时的整体透明度（洛雪 `#container.hide{opacity:.05}`）
_PAUSE_HIDE_DELAY_MS = 200            # 暂停后**等这么久**才开始淡出（洛雪 `usePauseHide.ts` 的 200ms）
                                      # —— 免得切歌/短暂停顿的间隙闪一下
# §8.147：原来这里有个 `_DEFAULT_MARGIN = 40`（首次出现时贴主屏右下角的边距）。
# 现在首次落点改由**九宫格**决定（默认下排中间 = 屏幕中间下部居中），它就没用了，删掉。

# 描边：颜色照洛雪的 `--color-lyric-shadow: rgba(0,0,0,.14)`。
# 8 个方向各画一遍 → 字形边缘处 8 份半透明叠加，观感与洛雪 32 项 text-shadow 的实边相当。
_OUTLINE_DIRS = ((-1, 0), (1, 0), (0, -1), (0, 1),
                 (-1, -1), (1, -1), (-1, 1), (1, 1))
_SHADOW_ALPHA = 0.14
# §8.141：描边**粗细**由用户定（`dl_outline_width`，单位 px，0 = 不描边），见 `config.py`。
# 旧版这里是"字号 × 0.04"的比例（洛雪 `text-shadow` 的 0.04em）—— 字号一调大描边跟着变粗，
# 用户反馈"太粗了、应该可以设置"；改成固定像素后与字号解耦，默认 1px（＝旧版默认观感）。

# ---- §8.142 竖排：**逐条对照洛雪** `renderer-lyric/components/layout/LyricVertical/` ----
# 洛雪那套是 `writing-mode: vertical-rl`，排版规则散在 CSS 里；Qt 没有竖排书写模式，只能自绘，
# 所以要把这几条**数值规则**抄准（只抄规则，不抄实现 —— 洛雪靠 CSS，我们靠 QPainter）。
#
#   · 列宽（block 方向）= `line-height: 1.2` → `字号 × _LINE_H_RATIO`
#     （竖排里 `line-height` 量的就是**列宽**，不是行高）
#   · 字距 = `letter-spacing: 5px`（`.line-mode`；font-mode 靠逐字 span 的
#     `padding:.14em` + `margin:-.08em` 净加 ≈0.12em，量级一致）→ 统一取 **+5px**
#   · 列距 = `margin: 0 var(--line-gap)`，而 `--line-gap = ceil(lineGap × 1.06)`
#     （横排是原值、不放大）→ 竖排**列距比横排行距大 6%**
_V_LETTER_GAP = 5.0                   # 竖排字距（洛雪 `letter-spacing: 5px`）
_V_GAP_RATIO = 1.06                   # 竖排列距相对 line_gap 的放大（洛雪竖排专有）

# §8.144（用户）：手动拖拽歌词时，窗口正中画一条**指示虚线**，线上一处放一个半透明播放按钮；
# 点它就跳到"指示线指着的那一句"开头。
#   · 横排 → 上下居中的**横线**，按钮在**横线最右侧**；
#   · 竖排 → 左右居中的**竖线**，按钮在**竖线下端**。
# 2026-11-23（用户）：样式与播放页统一 —— 线的最左端显示该句**起始时间**，
# 图标换成 `play_circle`（黑白随当前句文字色自动挑），不再用旧的实心三角 `play`。
_PLAY_BTN_SIZE = 22                   # 按钮尺寸（用户：10px 太小 → 22px）
_PLAY_BTN_ALPHA = 0.70                # 按钮透明度（用户指定 70%）

# §8.149：进度数学（逐字 / 估算 / 封顶）已搬到 `core/lyrics.py` —— **主窗那条单行字幕也要用**，
# 两个窗口必须共用同一份实现（否则同一个字在两边会填到不同位置）。下面这几个名字保留为
# 别名，只为兼容旧引用（探针里写着 `dl._EST_SPAN_RATIO` 这类名字），值全部来自 lyrics.py。
_KARAOKE_TICK = 2                     # 每 2 个 16ms 节拍重画一次当前行（≈30fps，够顺滑且省电）
_EST_LINE_MS = _lyrics.EST_LINE_MS    # 没有下一句时，最后一句按这个跨度估（只影响收尾速度）
# §8.146（用户报的"过门那句填成蜗牛"）：句与句之间夹着**过门**时（源码里就是一行"只有时间戳、
# 没有文字"，如 `[01:06.654]`），下一句的时间戳可能远在 20 多秒之后。我们"没有逐字数据时按
# 本句→下一句估进度"的做法会拿那个远点当结束点 → 这一句慢慢填 20 多秒。
# 洛雪没这问题是因为它**无逐字数据时根本没有渐进填充**（整行瞬间变色，见 §8.146 的对照），
# 所以这里得自己给"估算跨度"封顶。上限按**字数**折算（用户提的算法）：
#     上限 = 全曲"每字时长中位数" × 本句字数 × _EST_SPAN_RATIO
# 中位数而不是"前一句"：前一句自己的跨度可能也被过门撑大，拿它再推下一句会递归失真。
_EST_SPAN_RATIO = _lyrics.EST_SPAN_RATIO      # 系数（用户建议 1.1，"看着也差不多"）
_EST_PC_MIN = _lyrics.EST_PC_MIN              # 每字时长中位数的下限（毫秒）—— 防极端歌单
_EST_PC_MAX = _lyrics.EST_PC_MAX              # 上限
_EST_SPAN_MIN = _lyrics.EST_SPAN_MIN          # 封顶值自身的兜底下限（短句别被压太狠）

# §8.150（用户："描边很卡，特别大字体时"）：**两处缓存**，缺一不可。
#   ① 排版缓存（`_lay_cache`）：描边要往 8 个方向各画一遍，而 `drawText()` 每次都**重新断行 +
#      重新造型**（8 个方向只是平移，排版结果完全一样）→ 一份排版被重算 9 遍（逐字填充 ×2）。
#      改成"排一次，之后 `QTextLayout.draw()` 复用"。
#   ② 行位图缓存（`_pm_cache`）：即便复用排版，8 个方向仍是**把同一份字形填充 9 次** ——
#      大字号下这就是纯填充率瓶颈（用户说"特别大字体时"）。所以整行（含描边）**渲染成一张
#      位图**，之后每帧只是 blit（1 次，逐字填充 2 次）。
# 实测（离屏、700×420、字号 140、描边 3px、含逐字）：只做①约快 15%，①+②约快 **4 倍**。
_LAY_CACHE_MAX = 512                  # 排版缓存条数（横排一行一条；竖排一个字格一条，字表很小）
_PM_CACHE_BYTES = 64 * 1024 * 1024    # 行位图缓存总上限（按字节淘汰最久没用的）
_PM_ONE_MAX_BYTES = 16 * 1024 * 1024  # 单张位图超过它就**不进缓存**（调用方退回直接绘制）

# §8.142（用户："增加'错位显示'开关"）：横排时**一行文字**在行盒里的水平对齐 —— 开关打开后
# 偶数句居左、奇数句居右（"本行为窗口居左，那么下一行为居右"）。竖排时同一个值表达"错位轴"
# 上的对位（见 `_cross_align`）。字格内部（竖排的单字）固定用 `center`。
_HALIGN_FLAGS = {"start": Qt.AlignLeft, "center": Qt.AlignHCenter, "end": Qt.AlignRight}


def _halign_flag(halign="center"):
    """横排/字格的水平对齐标志（`halign` ∈ start/center/end）→ `Qt.AlignmentFlag`。

    §8.150 起绘制的"断行 + 每行水平对位"全由 `_line_layout()` 里的 `QTextOption` 表达，
    不再有 `drawText(rect, flags, text)` 那套整块对齐标志（`_TEXT_FLAGS` / `_text_flags` 已删）。
    """
    return _HALIGN_FLAGS.get(halign, Qt.AlignHCenter)


@lru_cache(maxsize=8)
def _play_icon_pixmap(size, dark=False):
    """图标库里的 `play_circle`（黑白两枚）→ 缩到 `size` 的 `QPixmap`；取不到返回 None。

    2026-11-23（用户）：与播放页统一用 play_circle，不再是旧的实心三角 `play`。
    `dark=True` 取白色那枚（当前句文字偏亮 → 背景多半偏暗）。
    """
    try:
        from utils import main_icon_path          # 与播放页同一套图标路径规则
    except Exception:  # noqa: BLE001
        return None
    try:
        pm = QPixmap(main_icon_path("play_circle", bool(dark)))
        if pm.isNull():
            return None
        return pm.scaled(int(size), int(size), Qt.KeepAspectRatio, Qt.SmoothTransformation)
    except Exception:  # noqa: BLE001
        return None


class _LyricCanvas(QWidget):
    """歌词画布：**只画可视的那几行**，当前行按 `align` 摆位，切换行时平滑滚动。

    为什么自绘而不是用 QListWidget/QScrollArea：桌面歌词要"整行换色 + 描边 + 逐像素
    透明"，自绘一次 `paintEvent` 就够，也省掉滚动区那一堆状态（洛雪那边是靠 DOM + CSS）。

    版面模型 = 洛雪 `LyricHorizontal`：
      · 一行高 = **文字行盒 × 换行行数 + 上下各一份行距**（洛雪 `.line-content{line-height:1.2;
        margin: var(--line-gap) 0}`）；行距**与字号各自独立**，不像第一版折进一个比例里；
      · 超宽**换行**（洛雪默认 `ellipsis:false`），**不截断** —— 换行数按真实字体量出来，
        所以每行高度是**变长**的（`_heights` / `_tops` 前缀和，等价洛雪的 `line_heights` +
        `offsetTop`）。
    """

    line_scrolled = Signal()          # 仅供测试/调试观察
    # §8.144（用户）：点了指示线旁的小播放按钮 → 请求把播放进度跳到"指示线指着的那一句"开头
    seek_requested = Signal(int)      # 毫秒

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self._lines = []              # [(ms, text)]
        self._line = -1               # 当前行下标（-1 = 还没唱到/无歌词）
        self._scroll = 0.0            # 当前滚动偏移（内容坐标）
        self._scroll_from = 0.0
        self._scroll_to = 0.0
        self._anim_t0 = 0.0
        self._anim_on = False
        self._manual_until = 0.0      # 手动滚动状态截止时刻（time.monotonic）
        self._line_rects = []         # 上一帧每行的矩形（判断"点在字上"用）
        self._rect_by_idx = {}        # §8.140 上一帧"全局行号 → 行盒"（逐字局部重画用它；见 §8.140.5）
        self.indicator = False        # §8.144：手动拖拽时显示"居中指示虚线 + 播放按钮"
        self._btn_rect = QRect()      # §8.144 播放按钮的**可点区域**（每帧绘制时算好）
        self._drag_scroll = None      # (按下时的 y, 按下时的滚动偏移)；None = 没在手动拖
        self._press = ""              # "" / "resize"（系统原生缩放已接管）

        # ---- 版面缓存（歌词 / 字号 / 行距 / 宽度 任一变化都要重算）----
        self._heights = []            # 每行（含换行）的高度
        self._tops = []               # 每行顶部的内容坐标（前缀和）
        self._content_h = 0.0
        self._dirty = True

        # 样式（由窗口 apply_style 灌进来）
        self.font_size = 36           # 用户定稿（§8.133："默认大小设置为 36，这个尺寸很合适"）
        self.font_family = _FONT_FAMILY_DEFAULT
        self.font_bold = True         # §8.138：可勾选（默认开＝沿用旧行为/洛雪默认）
        self.font_italic = False      # §8.138：可勾选（默认关）
        self.line_gap = _LINE_GAP_DEFAULT
        # §8.157（用户第 1 条）：默认已唱色由绿改成**天蓝**。这里直接读 config 的常量，
        # 免得和 `config.DL_COLOR_PLAYED_DEFAULT` 各写一份（窗口构造后 `apply_style()` 会
        # 用配置里的值覆盖，这里只是"还没灌样式之前"的初值）。
        self.color_played = QColor(config.DL_COLOR_PLAYED_DEFAULT)
        self.color_unplayed = QColor("#ffffff")
        self.outline = True
        self.outline_color = QColor("#000000")   # §8.140：描边色可配（原来写死黑）
        self.outline_width = 1        # §8.141：描边粗细 px（0 = 不描边）；原来按"字号×0.04"变粗
        self.karaoke = True           # §8.140：当前句逐字填充（卡拉OK）
        self.opacity = 95             # **整体**不透明度（乘在下面两个之上）
        self.opacity_played = 70      # 正在播放那一句的不透明度（用户定稿）
        self.opacity_unplayed = 40    # 其余句的不透明度（用户定稿）
        self.align = "center"
        # §8.142（用户）：竖排（按古书习惯**从右到左**排"列"）+ 错位显示（逐句左右/上下交替）
        self.vertical = False
        self.stagger = False
        self._cws = []                # 竖排：每行列宽（该行最宽的字），与 `_heights` 同源
        self.pause_hide = True
        self.offset_ms = 0            # 歌词偏移（正 = 提前显示）
        self._last_pos = 0            # 最近一次的播放位置（改偏移时要按它重算当前行）
        self._kf_tick = 0             # §8.140：逐字填充的降频计数（每 2 拍重画一次）
        self._lay_cache = {}          # §8.150：排版缓存 {键 → (rows, QTextLayout)}，LRU（_LAY_CACHE_MAX）
        self._pm_cache = {}           # §8.150：行位图缓存 {键 → (QPixmap, x, y)}，按字节 LRU
        self._pm_bytes = 0            # 位图缓存当前占用的字节数（估：宽×高×4）
        self._char_map = {}           # §8.141：`(毫秒, 整句文本)` → 真逐字时间戳
        self._pc = None               # §8.146：全曲"每字时长"中位数（估算跨度的封顶基准，懒算）

        self._playing = False
        self._dim = 1.0               # 暂停隐藏的透明系数（动画过渡）
        self._pause_hidden = False    # 200ms 延迟已过、真该淡出了（洛雪 usePauseHide 的 isHide）

        self._anim = QTimer(self)
        self._anim.setInterval(_ANIM_MS)
        self._anim.timeout.connect(self._tick)
        # 暂停 → 200ms 后才淡出（洛雪 `usePauseHide.ts` 的 `setTimeout(..., 200)`）
        self._pause_timer = QTimer(self)
        self._pause_timer.setSingleShot(True)
        self._pause_timer.setInterval(_PAUSE_HIDE_DELAY_MS)
        self._pause_timer.timeout.connect(self._on_pause_delay)
        # 手动浏览 → 3 秒后**自己补滚**回当前行（洛雪 `startLyricScrollTimeout`）
        self._manual_timer = QTimer(self)
        self._manual_timer.setSingleShot(True)
        self._manual_timer.setInterval(_MANUAL_MS)
        self._manual_timer.timeout.connect(self._on_manual_timeout)

    # ---------------------------------------------------------------- 数据
    def set_lines(self, lines):
        """整批换歌词（换曲）。`lines` = [(毫秒, 文本)]。"""
        self._lines = list(lines or [])
        self._line = -1
        self._char_map = {}                 # §8.141：换歌词 → 旧的逐字表必须丢（防张冠李戴）
        self._pc = None                     # §8.146：换曲 → 重算"每字时长"基准
        self.indicator = False              # §8.144：换曲时把指示线/播放按钮收掉
        self._btn_rect = QRect()
        self._scroll = self._scroll_from = self._scroll_to = 0.0
        self._manual_until = 0.0
        self._manual_timer.stop()
        self._anim_on = False
        self.mark_dirty()
        self._start_scroll(animate=False)   # 换曲：直接把视口摆到第一句，别从上一首的偏移滑过去
        self.update()

    def mark_dirty(self):
        """版面参数（字号/行距/宽度/歌词）变了 → 下次绘制前重算行高。"""
        self._dirty = True

    def set_char_times(self, chars):
        """§8.141：灌入**真·逐字**时间戳。

        `chars` = `[(毫秒, 整句文本, [(起始ms, 时长ms, 该段文字), …]), …]`
        （`lyrics.parse_lxlyric` 的形状，来自 .lrc 末尾的 `[wx:]` 行）。

        按 `(毫秒, 文本)` 建索引：同一时间戳上可能既有主歌词又有翻译，只有**文本也对得上**
        才用 —— 否则宁可退回估算，也不能把别的句子的时间轴套到当前句上。
        """
        m = {}
        for row in (chars or []):
            try:
                ms, text, segs = row
            except Exception:  # noqa: BLE001
                continue
            if segs:
                m[(int(ms), str(text))] = [(int(s), int(d), str(seg))
                                           for s, d, seg in segs]
        self._char_map = m
        self.update()

    def set_position(self, pos_ms):
        """按播放位置推进当前行（只有真的换行才动作 —— 与主窗 `LyricLabel` 同一做法）。

        ⚠ 用户正在**手动浏览**（滚轮/拖字）时**只改行号、不动视口** ——
        洛雪 `useLyric.js::handleScrollLrc` 在 `isStopScroll` 期间直接 return，
        等 3 秒手动态结束后由 `startLyricScrollTimeout` 的定时器补滚。
        第一版缺这一条：用户翻看歌词时一换行就被弹回当前句。
        """
        if not self._lines:
            return
        self._last_pos = int(pos_ms or 0)
        # §8.140：逐字填充**每次**位置回调都要知道进度（原来只有换行才往下走），
        # 所以这里先把位置存下来，再把节拍开起来（节拍里只重画当前行那一块）。
        if self.karaoke and self._playing and not self._anim.isActive():
            self._anim.start()
        idx = _lyrics.index_at(self._lines, self._last_pos + self.offset_ms)
        if idx == self._line:
            return
        self._line = idx
        self.line_scrolled.emit()
        if self._is_manual():
            self.update()          # 只有颜色跟着变（当前句变了），视口保持用户翻到的位置
            return
        self._start_scroll()
        self.update()

    def set_offset(self, ms):
        """歌词偏移（毫秒）：**正数 = 提前显示**（对应工具条上的「提前0.5s」）。

        改偏移必须**立刻按最近一次的位置重算当前行** —— 否则要等下一次
        `position_changed`（最多 200ms）才看到效果，用户会以为按钮没反应。
        """
        ms = int(ms or 0)
        if ms == self.offset_ms:
            return
        self.offset_ms = ms
        if self._lines:
            idx = _lyrics.index_at(self._lines, self._last_pos + self.offset_ms)
            if idx != self._line:
                self._line = idx
                self.line_scrolled.emit()
            self._start_scroll(animate=False)   # 偏移是"校准"，不要滑过去
        self.update()

    def set_playing(self, playing):
        playing = bool(playing)
        if playing == self._playing:
            return
        self._playing = playing
        if playing:
            # 恢复播放：**立刻**淡入，并撤销还没到点的延迟（洛雪 `isPlay` 为真时同步置 false）
            self._pause_hidden = False
            self._pause_timer.stop()
            # 2026-11-23（用户）：暂停时的歌词预览（含冻结的"一直悬停"）在恢复播放后收掉，
            # 并滚动回当前句 —— 与"恢复正常播放时也不显示"一致。
            if self.indicator or math.isinf(self._manual_until):
                self._manual_timer.stop()
                self._manual_until = 0.0
                if self.indicator:
                    self.indicator = False
                    self._btn_rect = QRect()
                self._start_scroll()
                self.update()
            if self.karaoke and not self._anim.isActive():
                self._anim.start()        # §8.140：恢复播放 → 逐字填充接着走
        self._sync_dim()

    def stop_ticks(self):
        """关闭/禁用桌面歌词时收掉所有节拍，避免隐藏窗口继续 16ms 唤醒（AUD-142）。"""
        self._playing = False
        self._anim.stop()
        self._pause_timer.stop()
        self._manual_timer.stop()

    def _want_dim(self):
        """当前**目标**透明度：暂停且"200ms 已过"才淡出（洛雪 `pauseHide` + `usePauseHide`）。"""
        if self.pause_hide and not self._playing and self._pause_hidden:
            return _DIM_ALPHA
        return 1.0

    def _sync_dim(self):
        """重算"该不该淡出"，并把 16ms 节拍开起来（渐变本身由 `_tick` 跑）。

        §8.132（照洛雪 `usePauseHide.ts`）：暂停后**不立刻**淡出 —— 先起一个 200ms 的单次
        定时器，到点才把 `_pause_hidden` 置真、开始渐变。这样切歌/短暂停顿的间隙不会闪。
        恢复播放、关掉开关都立刻取消延迟。
        """
        if self.pause_hide and not self._playing:
            if not self._pause_hidden:
                if not self._pause_timer.isActive():
                    self._pause_timer.start()
                return                      # 延迟还没到：保持现状，先别淡
        else:
            self._pause_hidden = False
            self._pause_timer.stop()
        want = self._want_dim()
        if abs(want - self._dim) <= 0.01:
            self._dim = want
            self.update()
        elif not self._anim.isActive():
            self._anim.start()

    def _on_pause_delay(self):
        """200ms 延迟到点：真该淡出了（这期间若已恢复播放，就什么都不做）。"""
        if self.pause_hide and not self._playing:
            self._pause_hidden = True
        self._sync_dim()

    def line_index(self):
        return self._line

    def line_count(self):
        return len(self._lines)

    def scroll_offset(self):
        return self._scroll

    # ---------------------------------------------------------------- 版面计算
    def _font(self):
        """歌词字体。

        ⚠ **每次绘制都必须 `p.setFont(self._font())`** —— 第一版就是漏了这一步，
        于是文字用"控件默认字体"（约 9pt）画出来，而换行/行高/滚动全都按歌词字号算：
        表现正是用户报的"字体设置不生效、行距彻底乱了、文字花了、只显示 3 个汉字"。
        """
        f = QFont(self.font_family or _FONT_FAMILY_DEFAULT)
        f.setPixelSize(max(1, int(self.font_size)))
        # §8.138（用户）：粗体/倾斜都做成可勾选 —— 原来 `setBold(True)` 是写死的
        f.setBold(bool(self.font_bold))
        f.setItalic(bool(self.font_italic))
        return f

    def _row_h(self):
        """**一行文字**的行盒高：洛雪 CSS 是 `line-height:1.2`（字号 × 1.2）；
        自绘还得保证 Qt 的 `lineSpacing()` 装得下，取两者较大值（否则换行文字会被裁）。"""
        base = self.font_size * _LINE_H_RATIO
        try:
            ls = float(QFontMetrics(self._font()).lineSpacing())
        except Exception:  # noqa: BLE001
            ls = 0.0
        return max(1.0, base, ls)

    def _line_h(self):
        """**不换行**时一行的总高 = 文字行盒 + 上下各一份行距（换行的行更高，见 `_heights`）。"""
        return self._row_h() + 2.0 * self.line_gap

    def _ok_w(self):
        """文字可用宽度：去掉左右留白 + 给描边让位（洛雪 `.font-lrc{padding:0 .14em}`）。"""
        pad = max(2, int(round(self.font_size * _LINE_PAD_RATIO))) + 2 * _PAD_X
        return max(8, self.width() - pad)

    def _view_h(self):
        return max(1.0, self.height() - 2 * _PAD_Y)

    # ---- §8.142 竖排：`_ok_h` / `_view_w` 是 `_ok_w` / `_view_h` 的"转置" ----
    def _ok_h(self):
        """竖排时文字可用的**高度**（＝横排 `_ok_w` 的转置）：去掉上下留白 + 给描边让位。"""
        pad = max(2, int(round(self.font_size * _LINE_PAD_RATIO))) + 2 * _PAD_Y
        return max(8, self.height() - pad)

    def _view_w(self):
        """竖排时的滚动视口宽（＝横排 `_view_h` 的转置）。"""
        return max(1.0, self.width() - 2 * _PAD_X)

    def auto_size(self, chars=None, lines=None):
        """§8.158（用户 2026-09-25）：自动尺寸该多大 —— **`lines` 行字 × `chars` 个字**。

        用户澄清："我说的是 3 行字，不管这句歌词有多长，哪怕 16 个字的尺寸超出屏幕宽度或长度，
        仍然显示的是 3 行字，而不是 3 句歌词。" —— 所以这是一个**固定字格框**：
        短轴 = 3 行/列、长轴 = 16 个字，**不**去迁就某句歌词的实际长度（长了就换行/换列，框不动）。

        ⚠ **两根轴必须各自换算，不能拿横排的 `(宽, 高)` 直接互换** —— 那两个像素数编码的是
        **不同的物理量**：横排"一行的高"是 `_line_h()`（≈2.2 个字宽），竖排"一列的宽"是
        `_cell_w()`（≈1.2 个字宽）、竖排"一个字的前进量"是 `_vcell_h()`。
        直接互换的后果用户已经截图给我了：**竖排想要 3 列、实际出来 6 列**（宽胖 2.2 倍）。

        §8.158 补（用户："上下/左右都被截断了一点点"）—— 两处都是实测钉出来的：
          1. **两根轴都要给描边留位置**。绘制用的是 `_ok_w()/_ok_h()`，它们会减掉
             `max(2, 字号×_LINE_PAD_RATIO)` 给描边让位；而第一版只在**横排的宽**上加了回去，
             于是"能用区域"正好等于 3 行/3 列、**一点余量都没有** → 8 向描边往外扩出的那几像素
             就被切掉了（用户看到的"一点点"就是描边宽度）。现在四边都补 `+ 2*ink`。
          2. **前进宽要取一组样字的**最大值**（见 `_CJK_SAMPLE`），还要每字 +1px 取整余量：
             回退字体里不同汉字的 advance 不一样，拿单个字当尺度会让 16 个字正好压在换行边界上，
             一换行就变 4 行 → 3 行的框必然裁掉上下两行。
        """
        try:
            n_c = int(chars if chars is not None else config.DL_AUTO_CHARS)
            n_l = int(lines if lines is not None else config.DL_AUTO_LINES)
        except Exception:  # noqa: BLE001
            n_c, n_l = 16, 3
        try:
            fm = QFontMetrics(self._font())
        except Exception:  # noqa: BLE001
            fm = None
        # 描边要让出的量（与 `_ok_w()/_ok_h()` 里减掉的是同一个式子）
        ink = float(max(2, int(round(self.font_size * _LINE_PAD_RATIO))))
        # 一个汉字的前进宽：**一组样字取最大**（不能只量一个字，见 `_CJK_SAMPLE`）
        adv = float(self.font_size)
        if fm is not None:
            try:
                adv = max(adv, max(float(fm.horizontalAdvance(ch)) for ch in _CJK_SAMPLE))
            except Exception:  # noqa: BLE001
                pass
        if self.vertical:
            # 竖排：**宽** = n 列块、**高** = n 个字步进（长轴换到了高上）。
            # ⚠ 一列块的宽**不是**列宽 —— 按 `_recompute()` 的竖排规则是
            # `列宽 + 2×列距`（列距 = `line_gap × 1.06`，洛雪竖排专有）。
            # 第一版只按列宽算，实测一列要 75px 而我只给了 43px → 3 列装不下、左右被裁
            # （用户："左右都被截断了一点点"）。
            colw = (self._cell_w(fm, _CJK_SAMPLE) if fm is not None
                    else self.font_size * _LINE_H_RATIO)
            try:
                pitch = colw + 2.0 * self._gap_v()
            except Exception:  # noqa: BLE001
                pitch = colw + 2.0 * self.line_gap
            w_axis = int(round(pitch * n_l)) + n_l
            h_axis = int(round(self._vcell_h() * n_c))
        else:
            # 横排：**宽** = n 个字（前进宽，每字 +1px 取整余量）、**高** = n 行（行高）
            w_axis = int(round(adv * n_c)) + n_c
            h_axis = int(round(self._line_h() * n_l))
        return (w_axis + 2 * _PAD_X + 2 * int(ink),
                h_axis + 2 * _PAD_Y + 2 * int(ink))

    def _cell_w(self, fm, txt):
        """竖排：一个字格的**宽**（＝列宽，block 方向）。

        洛雪竖排的列宽由 `line-height: 1.2` 决定（竖排里 `line-height` 量的就是列宽），
        所以基值是 `字号 × 1.2`；某个字比它还宽（西文/数字）时以字为准，免得被挤到换行。
        取不到字体度量（离屏平台字体库可能是空的）时只用基值。
        """
        w = 0
        for ch in (txt or ""):
            try:
                w = max(w, int(fm.horizontalAdvance(ch)))
            except Exception:  # noqa: BLE001
                pass
        return max(1.0, self.font_size * _LINE_H_RATIO, float(w))

    def _vcell_h(self):
        """竖排：一个字的**竖直步进**（＝字宽/前进量 + 字距，inline 方向）。

        洛雪竖排是 `letter-spacing: 5px`（`.line-mode`）；逐字模式（font-mode）靠逐字 span 的
        `padding:.14em` + `margin:-.08em` 净加 ≈0.12em，量级一样 —— 这里统一取"字号 + 5px"。
        ⚠ 别拿 `_row_h()` 当这个值：那是**横排的行盒高**，在竖排里对应的是**列宽**（见 `_cell_w`），
        两条轴不能混（第一版就是混了，字距偏大、列偏窄）。
        """
        return max(1.0, float(self.font_size) + _V_LETTER_GAP)

    def _gap_v(self):
        """竖排的"行距"其实是**列距**。洛雪竖排把 gap 放大 1.06（`--line-gap = ceil(gap*1.06)`），
        横排不放大 —— 所以竖排比横排略松一点。"""
        return int(math.ceil(float(self.line_gap) * _V_GAP_RATIO))

    def _chars_per_col(self):
        """竖排：一列能放几个字（按可用高 / 字步进）。"""
        return max(1, int(self._ok_h() // max(1.0, self._vcell_h())))

    def _cross_align(self, i):
        """**跨轴**对齐（错位显示，§8.142）。返回 start / center / end。

        横排的跨轴 = 水平 → start=居左、end=居右；
        竖排的跨轴 = 垂直 → start=居上、end=居下。
        「本行为窗口居左（上），那么下一行为居右（下）」＝ 按**行号奇偶**交替。
        开关关着 → 一律居中（＝既有观感，一动不动）。
        """
        if not self.stagger:
            return "center"
        return "start" if int(i) % 2 == 0 else "end"

    def _rows_for(self, fm, txt):
        """这段文字在可用宽度里要占**几行**（洛雪靠 DOM 量 `clientHeight`，这里按字体量）。"""
        if not txt:
            return 1
        avail = self._ok_w()
        w = fm.horizontalAdvance(txt)
        if w <= avail:
            return 1
        # 两条判据取大，保证不退化成"行盒比文字矮"（中西混排时纯按宽度估会偏小）：
        #   ① 总宽 / 可用宽（CJK 等宽，与 Qt 的贪心换行一致）
        #   ② 换行后的包围盒高 / 行距
        by_w = int(math.ceil(w / float(avail)))
        hint = fm.boundingRect(QRect(0, 0, avail, 1 << 20), Qt.TextWordWrap, txt)
        ls = max(1.0, float(fm.lineSpacing()))
        by_h = int(round((hint.height() + ls * 0.2) / ls))
        return max(1, by_w, by_h)

    def _recompute(self):
        """重算 `_heights` / `_tops`（等价洛雪的 `line_heights` + 逐行 `offsetTop`）。

        名字沿用"高/顶"，但语义其实是**滚动轴上的长度与起点**：
          · 横排：滚动轴 = 竖直 → `_heights[i]` 是行高、`_tops[i]` 是行顶（**往下排**）；
          · 竖排：滚动轴 = 水平 → `_heights[i]` 是**列块宽**、`_tops[i]` 是列块起点（**往左排**）。
        """
        fm = QFontMetrics(self._font())
        if self.vertical:
            cpc = self._chars_per_col()
            gap = self._gap_v()                    # 竖排：gap 放大 1.06（洛雪竖排专有）
            widths, lefts, cws, acc = [], [], [], 0.0
            for _ms, txt in self._lines:
                txt = txt or ""
                cw = self._cell_w(fm, txt)
                cols = max(1, (max(1, len(txt)) + cpc - 1) // cpc)   # 一列装不下 → 往左再起一列
                w = cols * cw + 2.0 * gap
                widths.append(w)
                lefts.append(acc)
                cws.append(cw)
                acc += w
            self._heights = widths
            self._tops = lefts
            self._cws = cws
            self._content_h = acc
            self._dirty = False
            return
        row = self._row_h()
        heights, tops, acc = [], [], 0.0
        for _ms, txt in self._lines:
            h = self._rows_for(fm, txt or "") * row + 2.0 * self.line_gap
            heights.append(h)
            tops.append(acc)
            acc += h
        self._heights = heights
        self._tops = tops
        self._cws = []
        self._content_h = acc
        self._dirty = False

    def _ensure(self):
        if self._dirty:
            self._recompute()

    def _line_top(self, idx):
        self._ensure()
        if not self._tops:
            return 0.0
        return self._tops[max(0, min(int(idx), len(self._tops) - 1))]

    def _line_box_h(self, idx):
        self._ensure()
        if not self._heights:
            return self._line_h()
        return self._heights[max(0, min(int(idx), len(self._heights) - 1))]

    def _target_scroll(self):
        """当前行应当滚到的偏移（内容坐标）：由 `align` 决定它摆在哪。

        竖排是**转置**：`align` 三档落到**水平**轴上 ——
        `top` → 当前列块贴**右**（古书第一列的位置）、`center` → 居中、`bottom` → 贴左。
        """
        idx = self._line if self._line >= 0 else 0
        top = self._line_top(idx)
        h = self._line_box_h(idx)
        view = self._view_w() if self.vertical else self._view_h()
        if self.align == "center":
            return top + h / 2.0 - view / 2.0
        if self.align == "bottom":
            return top + h - view
        return top                        # top：当前行贴顶（竖排＝贴右），往下（往左）排后续行

    def _start_scroll(self, animate=True):
        self._scroll_from = self._scroll
        self._scroll_to = self._target_scroll()
        if animate and abs(self._scroll_to - self._scroll_from) > 0.5:
            self._anim_t0 = time.monotonic()
            self._anim_on = True
            if not self._anim.isActive():
                self._anim.start()
        else:
            self._scroll = self._scroll_to
            self._anim_on = False
            self.update()

    def _tick(self):
        """16ms 节拍：滚动补间 + 暂停淡出 + **逐字填充**。都停下来了就把定时器关掉（省电）。"""
        now = time.monotonic()
        busy = False
        if self._anim_on:
            k = (now - self._anim_t0) * 1000.0 / _SCROLL_MS
            if k >= 1.0:
                self._scroll = self._scroll_to
                self._anim_on = False
            else:
                ease = 1 - (1 - k) ** 3          # easeOutCubic，与洛雪的 CSS 缓动观感接近
                self._scroll = self._scroll_from + (self._scroll_to - self._scroll_from) * ease
                busy = True
            self.update()
        # §8.140 逐字填充：播放中才跑，**只重画当前行那一块**（全窗 30fps 没必要）
        if self.karaoke and self._playing and self._line >= 0:
            self._kf_tick = (self._kf_tick + 1) % _KARAOKE_TICK
            # 只要还在逐字填充就保持节拍：曾经只在偶数拍置 busy，
            # 奇数拍会把定时器停掉，实际帧率掉到位置回调的 ~10Hz（AUD-140）。
            busy = True
            if self._kf_tick == 0:
                self._update_current_line()
        want_dim = self._want_dim()
        if abs(want_dim - self._dim) > 0.01:
            self._dim += (want_dim - self._dim) * 0.25
            busy = True
            self.update()
        else:
            self._dim = want_dim
        if not busy:
            self._anim.stop()

    # ---------------------------------------------------------------- 绘制
    def _alpha(self):
        """**整体**透明度（不含"某一行自己的档位"）：整体不透明度 × 淡出系数。"""
        return max(0.0, min(1.0, self.opacity / 100.0)) * self._dim

    def _line_alpha(self, active):
        """某一行最终的透明度 = 整体 × 该行档位（已唱/未唱）× 淡出系数（用户第 4 条）。

        ⚠ §8.150 起这个乘积是**分两处**实现的（为了行位图能跨淡出动画复用）：
        颜色里只带"该行档位"（`c_played/c_unplayed`），"整体 × 淡出"由 `p.setOpacity()` 贴图时乘。
        本函数保留为**这套语义的单一口径**（探针 I19 直接拿它断言），数值与旧实现一致。
        """
        pct = self.opacity_played if active else self.opacity_unplayed
        return self._alpha() * max(0.0, min(1.0, float(pct) / 100.0))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setRenderHint(QPainter.Antialiasing, True)
        self._line_rects = []
        self._rect_by_idx = {}          # §8.140：**按全局行号**存行盒（逐字重画要用它）
        if not self._lines:
            p.end()
            return
        alpha = self._alpha()
        if alpha <= 0.02:
            p.end()
            return
        self._ensure()
        # ★ **必须设字体**（第一版漏了这一步 → 文字用控件默认字体画，小、乱、被截断）
        p.setFont(self._font())
        # 三档不透明度是"**整体** × 该行档位（已唱 70% / 未唱 40%）"。
        # ⚠ §8.150：这里的两个颜色**只带"该行档位"**，全局那份（整体不透明度 × 淡出系数）
        #   改由 `p.setOpacity(alpha)` 在**贴图时**乘 —— 否则行位图缓存会随淡出动画每帧失效，
        #   等于白缓存（`_dim` 是连续变化的）。两者相乘的结果与旧实现**完全一致**。
        c_played = QColor(self.color_played)
        c_played.setAlphaF(max(0.0, min(1.0, float(self.opacity_played) / 100.0)))
        c_unplayed = QColor(self.color_unplayed)
        c_unplayed.setAlphaF(max(0.0, min(1.0, float(self.opacity_unplayed) / 100.0)))
        shadow = QColor(self.outline_color)                        # §8.140：描边色可配
        shadow.setAlphaF(_SHADOW_ALPHA)
        ow = max(0, int(self.outline_width))   # §8.141：固定像素、**不再随字号变粗**（0 = 不描边）
        kf = self._karaoke_frac() if (self.karaoke and self._playing) else None
        p.setOpacity(alpha)                    # §8.150：全局那份在贴图时一次性乘（见上）

        # 只画可视区间：`_tops` 是递增的，越过窗口一端就能提前收工
        if self.vertical:
            # §8.142 竖排：滚动轴 = 水平，**从右往左**排（古书习惯）
            W = self.width()
            avail_h = max(1, self.height() - 2 * _PAD_Y)
            for i, (_ms, txt) in enumerate(self._lines):
                x_right = W - _PAD_X - (self._tops[i] - self._scroll)
                w = self._heights[i]
                x_left = x_right - w
                if x_left > W:
                    continue                 # 整块还在窗口右侧外
                if x_right < 0:
                    break                    # 整块已滚出左边 → 后面的更靠左
                box = QRect(int(round(x_left)), _PAD_Y, int(round(w)), avail_h)
                cross = self._cross_align(i)
                # AUD-141：命中区用**实际字格范围**（`_line_ink` 与绘制同源），
                # 不再是整列通高 —— 列间距/上下空白留给拖动窗口。
                _ink, _geo = self._line_ink(txt, box, "center", cross)
                _hit = QRect(box if _ink is None else _ink)
                self._line_rects.append((_hit.adjusted(-1, -1, 1, 1), txt))
                self._rect_by_idx[i] = box
                if i == self._line and kf is not None:
                    self._draw_line_karaoke_v(p, txt, box, c_played, c_unplayed,
                                              shadow, ow, cross, kf)
                    continue
                color = c_played if i == self._line else c_unplayed
                self._draw_line_v(p, txt, box, color, shadow, ow, cross)
        else:
            ox = _PAD_X
            ow_avail = max(1, self.width() - 2 * _PAD_X)
            for i, (_ms, txt) in enumerate(self._lines):
                y = _PAD_Y + self._tops[i] - self._scroll
                h = self._heights[i]
                if y + h < 0:
                    continue
                if y > self.height():
                    break
                box = QRect(ox, int(round(y)), ow_avail, int(round(h)))
                halign = self._cross_align(i)          # §8.142：错位时左右交替
                # AUD-141：命中区用**本行墨迹范围**（`_line_ink` 与绘制同源），
                # 行内左右空白不再算"按在字上"，可正常拖动窗口。
                _ink, _geo = self._line_ink(txt, box, halign, "center")
                _hit = (_ink.toAlignedRect() if _ink is not None else box)
                self._line_rects.append((_hit.adjusted(-1, -1, 1, 1), txt))
                self._rect_by_idx[i] = box
                if i == self._line and kf is not None:
                    # §8.140：当前句走"逐字填充"（未播色打底 + 已播部分盖上已播色）
                    self._draw_line_karaoke(p, txt, box, c_played, c_unplayed,
                                            shadow, ow, kf, halign)
                    continue
                color = c_played if i == self._line else c_unplayed
                self._draw_line(p, txt, box, color, shadow, ow, halign=halign)
        p.setOpacity(1.0)                          # §8.150：下面那条指示线/播放按钮不吃"整体透明度"
        if self.indicator:                         # §8.144：指示虚线 + 播放按钮画在歌词**之上**
            self._draw_indicator(p)
        p.end()
        # §8.140 **自愈**：当前句还没唱完就必须有节拍在跑。别处漏了 `start`（或定时器被
        # 别人停掉）也不会出现"整句一直不填色"—— 这一条正是用户报"已唱颜色不显示了"的
        # 那类故障的兜底。
        if kf is not None and kf < 0.999 and not self._anim.isActive():
            self._anim.start()

    # ---------------------------------------------------------------- §8.150 行位图
    def _pm_get(self, key):
        v = self._pm_cache.get(key)
        if v is not None:
            self._pm_cache.pop(key)
            self._pm_cache[key] = v            # LRU：移到末尾
        return v

    def _pm_put(self, key, val, nbytes):
        self._pm_cache[key] = val
        self._pm_bytes += int(nbytes)
        while self._pm_bytes > _PM_CACHE_BYTES and len(self._pm_cache) > 1:
            k0, v0 = next(iter(self._pm_cache.items()))
            if k0 == key:
                break
            self._pm_cache.pop(k0)
            self._pm_bytes -= v0[0].width() * v0[0].height() * 4

    def _line_ink(self, text, box, halign, cross):
        """这一行**墨迹**在控件坐标里的范围，连"怎么画"一起返回（`(rect, 画法)`）。

        位图只包住墨迹（大字号下省内存、也少填几个无用像素）。`画法` 是给 `_paint_line()` 的：
        横排 = `(inner, rows, layout)`、竖排 = 字格表 —— "算墨迹"与"真去画"用**同一份**几何
        （同源的教训见 §8.140.5）。
        """
        if self.vertical:
            cells = self._vcells(text, box, cross)
            if not cells:
                return None, None
            r = QRect(cells[0][2])
            for _k, _chx, cell in cells:
                r = r.united(cell)
            return r, cells
        gap = int(round(self.line_gap))
        inner = box.adjusted(0, gap, 0, -gap)
        if inner.height() < 1:
            inner = box
        rows, lay = self._line_layout(text, inner, halign)
        if not rows:
            return None, None
        r = QRectF(inner.left() + rows[0][0], inner.top() + rows[0][1], rows[0][2], rows[0][3])
        for dx, dy, w, h, _n in rows[1:]:
            r = r.united(QRectF(inner.left() + dx, inner.top() + dy, w, h))
        return r, (inner, rows, lay)

    def _paint_line(self, p, color, shadow, ow, ink):
        """把整行（含 8 向描边）画到 `p` 上 —— **控件坐标**，`p` 可以是控件也可以是位图。§8.150

        `ink` 由 `_line_ink()` 算好并传进来（横排 = `(inner, rows, layout)`；竖排 = 字格表），
        保证"画的位置"与"算墨迹用的位置"是同一份。

        ⚠ **文字一律按不透明画**：`color` 里那份"该行档位"（未唱 40% / 已唱 70%）**不**在这里乘，
        而是在 `_draw_line()` 里**贴图时**乘（`p.setOpacity`）—— 这就是 §8.151 的正解：
        8 个方向的描边**把整个字身填满**，若文字只按 40% 画，描边色就会从字身里透出来，
        未唱句看着像"整句都变成了描边色"。洛雪是 CSS 模型（`opacity` 作用在**元素整体**上：
        先把"文字 + 描边"合成一层，再整层乘透明度），这里与它对齐。
        """
        solid = QColor(color)
        solid.setAlphaF(1.0)
        if self.vertical:
            cells = ink
            laid = []
            for _k, chx, cell in cells or ():
                # ⚠ 竖排的每个字格内容就是**一个字**：排版按 (字, 字格尺寸) 缓存，字表很小。
                rows, lay = self._line_layout(chx, cell, "center")
                if rows:
                    laid.append((cell, lay))
            if not laid:
                return
            if self.outline and ow > 0:
                p.setPen(QPen(shadow))
                for ux, uy in _OUTLINE_DIRS:
                    for cell, lay in laid:
                        lay.draw(p, QPointF(cell.left() + ux * ow, cell.top() + uy * ow))
            p.setPen(QPen(solid))
            for cell, lay in laid:
                lay.draw(p, QPointF(cell.left(), cell.top()))
            return
        inner, rows, lay = ink
        if self.outline and ow > 0:               # §8.141：粗细为 0 就等于不描边
            p.setPen(QPen(shadow))
            for ux, uy in _OUTLINE_DIRS:
                lay.draw(p, QPointF(inner.left() + ux * ow, inner.top() + uy * ow))
        p.setPen(QPen(solid))
        lay.draw(p, QPointF(inner.left(), inner.top()))

    def _line_pixmap(self, text, box, color, shadow, ow, halign="center", cross="center"):
        """整行（含描边）→ 一张**位图**并缓存；返回 `(pm, x, y)`。

        ⚠ `(x, y)` 是**相对 `box` 左上角**的偏移（不是控件坐标）—— 缓存键里没有行盒位置
        （歌词滚动时行盒一直在动），所以位图必须存相对坐标，绘制侧再按当前行盒还原落点。

        §8.150（用户："描边很卡，特别大字体时"）：描边是 8 个方向各画一遍 —— 复用排版之后，
        每帧仍是**把同一份字形填充 9 次**，大字号下就是纯填充率瓶颈。渲染成位图后，
        每帧只剩 1 次 blit（逐字填充 2 次：未唱一张、已唱一张）。
        """
        if not text or box.width() < 1 or box.height() < 1:
            return None
        dpr = float(self.devicePixelRatioF() or 1.0)
        # ⚠ 键里用 `color.rgb()`（**只要 RGB**）：§8.151 起位图里的文字是按**不透明**画的，
        #   "该行档位"不进位图、改在贴图时乘 —— 所以它自然也不该进缓存键。
        key = (text, box.width(), box.height(), halign, cross, bool(self.vertical),
               int(self.font_size), self.font_family, bool(self.font_bold),
               bool(self.font_italic), int(round(self.line_gap)), bool(self.outline),
               int(ow), self.outline_color.rgb(), color.rgb(), shadow.alpha(),
               round(dpr, 3))
        got = self._pm_get(key)
        if got is not None:
            return got
        ink, geo = self._line_ink(text, box, halign, cross)
        if ink is None:
            return None
        # 位图矩形 = **相对行盒左上角**取整后外扩（描边是往行盒外画的，另给余量兜住斜体出界）。
        # ⚠ 这里两个坑都踩过（都是 A/B 逐像素比 + 探针抓出来的）：
        #   ① 坐标必须是**相对**行盒的：歌词一滚行盒就换位置，位图里存绝对坐标就会命中
        #      "上一帧位置"的旧位图（§8.140.5 那类"已唱颜色不见了"的复现）；
        #   ② 必须是**整数**：左/上带小数（123.5）时贴图落点一取整，整行就平移半个像素。
        pad = int(ow) + max(4, int(self.font_size // 6))
        x0 = int(math.floor(ink.left() - box.left())) - pad
        y0 = int(math.floor(ink.top() - box.top())) - pad
        w = max(1, int(math.ceil(ink.right() - box.left())) - x0 + pad)
        h = max(1, int(math.ceil(ink.bottom() - box.top())) - y0 + pad)
        nb = int(round(w * dpr)) * int(round(h * dpr)) * 4
        if nb > _PM_ONE_MAX_BYTES:                # 太大就别缓存了（调用方退回直接绘制）
            return None
        pm = QPixmap(int(round(w * dpr)), int(round(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        pp = QPainter(pm)
        pp.setRenderHint(QPainter.TextAntialiasing, True)
        pp.setRenderHint(QPainter.Antialiasing, True)
        pp.setFont(self._font())
        # 位图 (0,0) ↔ 控件坐标 `box.topLeft() + (x0, y0)`。
        # ⚠ 位图带 dpr 时 QPainter **已经按逻辑坐标**作了（实测：dpr=2 时画 (5,5,10,10)
        #   落在设备 10~29）→ 这里只管平移。
        pp.translate(-(box.left() + x0), -(box.top() + y0))
        self._paint_line(pp, color, shadow, ow, geo)
        pp.end()
        out = (pm, x0, y0)
        self._pm_put(key, out, nb)
        return out

    def _draw_line(self, p, text, box, color, shadow, ow, clip=None, halign="center", cross="center"):
        """画一行（**横排**）：**文字区 = 行盒去掉上下行距**，换行 + 居中由排版一次搞定。

        换行是**换行**不是省略号 —— 洛雪默认 `ellipsis:false`（用户报的"只能显示 3 个汉字"
        是漏设字体造成的误判：按大字号算宽度、用默认字体画）。

        `clip`（§8.140）：只把落在该区域里的笔画画出来 —— 逐字填充就是靠它"盖一半"。
        `halign`（§8.142）：错位显示 —— start/center/end 决定这行在行盒里贴左/居中/贴右。

        §8.150：先试**行位图**（一次渲染、之后每帧只 blit）；位图超出缓存上限时退回直接绘制。

        §8.151：`color` 里那份"该行档位"（`color.alphaF()`）在这一步乘上去（`p.setOpacity`），
        与位图里"不透明的文字 + 描边"合成 ⇒ 等价于 CSS 的"元素整体 opacity"，
        未唱句不会再被描边色染黑。
        """
        if not text:
            return
        row_a = max(0.0, min(1.0, float(color.alphaF())))
        got = self._line_pixmap(text, box, color, shadow, ow, halign=halign, cross=cross)
        p.save()
        if clip is not None:
            p.setClipRegion(clip)
        if row_a < 0.999:
            p.setOpacity(p.opacity() * row_a)      # 该行档位；`p.restore()` 会还原
        if got is not None:
            pm, rx, ry = got
            # 位图里的坐标是**相对行盒**的（见 `_line_pixmap`）→ 每帧按当前行盒还原落点
            p.drawPixmap(QPointF(box.left() + rx, box.top() + ry), pm)
        else:                                      # 兜底：直画（慢一点，但不能不画）
            ink, geo = self._line_ink(text, box, halign, cross)
            if ink is not None:
                self._paint_line(p, color, shadow, ow, geo)
        p.restore()

    # ---------------------------------------------------------------- §8.142 竖排
    def _vcells(self, text, box, cross="center"):
        """竖排：把每个字算成它在控件坐标里的**字格矩形** → `[(字序, 字, QRect), …]`。

        `_draw_line_v()` 与逐字区域**共用这一套几何**（同源），免得"画的"和"盖的"错位 ——
        这正是 §8.140.5 那个"逐字区域画到上一帧位置"的教训。

        排法：一句歌词 = 一列或几列（一列装 `_chars_per_col()` 个字），**从右往左**排；
        列内自上而下；整块在窗口里的**竖直**位置由 `cross`（错位显示）决定。
        """
        if not text:
            return []
        gap = self._gap_v()                            # 竖排：行距落在**左右**（＝横排的上下）
        inner = box.adjusted(gap, 0, -gap, 0)
        if inner.width() < 1:
            inner = box
        cw = self._cell_w(QFontMetrics(self._font()), text)
        cell_h = self._vcell_h()
        cpc = self._chars_per_col()
        n = len(text)
        block_h = min(n, cpc) * cell_h
        if cross == "start":
            y0 = float(inner.top())                    # 居上
        elif cross == "end":
            y0 = inner.top() + max(0.0, inner.height() - block_h)    # 居下
        else:
            y0 = inner.top() + (inner.height() - block_h) / 2.0
        out = []
        for k in range(n):
            col = k // cpc                             # 第几列（0 = 最右那一列）
            x_left = inner.left() + inner.width() - (col + 1) * cw
            y = y0 + (k % cpc) * cell_h
            out.append((k, text[k], QRect(int(round(x_left)), int(round(y)),
                                          int(round(cw)), int(round(cell_h)))))
        return out

    def _draw_line_v(self, p, text, box, color, shadow, ow, cross="center", clip=None):
        """竖排画一行：**逐字**摆进自己的字格，字保持正立（不旋转 —— 中文竖排的规矩）。

        §8.150：与横排同一条路 —— 整块（所有字格 + 8 向描边）渲染成**一张位图**缓存起来，
        每帧只是 blit。原来"每个字 × 每个描边方向"都各自 `drawText()`（一列 20 个字就是
        20×9 = 180 次重排 + 180 次字形填充），那才是"特别大字体时"卡住的原因。
        `halign` 固定 `center`（单个字摆在字格里居中），错位轴由 `cross` 决定。
        """
        self._draw_line(p, text, box, color, shadow, ow, clip=clip,
                        halign="center", cross=cross)

    # ---------------------------------------------------------------- §8.140 逐字填充
    def _update_current_line(self):
        """只重画当前行那一块（逐字填充 30fps 下没必要整窗重画）。

        ⚠ **必须按全局行号取行盒**：`_line_rects` 装的是**可见**那几行（索引是"可见序号"），
        用 `self._line` 去索引它，一旦歌词滚起来取到的就是**别人的行盒**（甚至越界），
        于是"逐字重画"永远画不到当前行 —— 表现就是**当前句一直是未播色**（用户报的
        "已唱颜色不显示了"）。所以另存一份 `_rect_by_idx`。
        """
        try:
            box = self._rect_by_idx.get(self._line)
            if box is not None:
                self.update(box)
                return
        except Exception:  # noqa: BLE001
            pass
        self.update()

    def _chars_frac(self, i, pos):
        """§8.141/§8.149：**真逐字**时间戳算当前句进度 0~1（没有则 None）。

        实现在 `core/lyrics.py::chars_frac()` —— **两个窗口共用**（主界面歌词区也用这套，
        否则同一个字在两边填到不同位置）。返回的是"已唱了多少个字 / 总字数"，与
        `_karaoke_region()` 按字符数切的算法口径一致，填充边界才落在**字**上。
        """
        try:
            txt = str(self._lines[i][1])
            segs = self._char_map.get((int(self._lines[i][0]), txt))
        except Exception:  # noqa: BLE001
            return None
        # §8.186：行首"角色标记"（男：/女：/合：…）不计时 → 传给共用数学当 skip。
        # §2026-11-09：逐字时间戳是**行内偏移**，`pos` 是绝对位置 → 减去本句起点。
        return _lyrics.chars_frac(segs, pos - int(self._lines[i][0]),
                                  _lyrics.role_prefix_len(txt))

    def _per_char_ms(self):
        """§8.146/§8.149：全曲"每字大概唱多久"中位数（毫秒）—— 实现在 `core/lyrics.py` 共用。

        这里只负责 [`self._pc`] 这个缓存（换曲时在 `set_lines()` 里置 `None` 重算）。
        """
        if self._pc is None:
            self._pc = _lyrics.per_char_ms(self._lines)
        return self._pc

    def _est_span(self, i):
        """§8.146/§8.149：估算第 `i` 句跨度（毫秒，**封顶**版）—— 实现在 `core/lyrics.py` 共用。"""
        return _lyrics.est_span(self._lines, i, self._per_char_ms())

    def _karaoke_frac(self):
        """§8.141/§8.149：当前句"唱到哪儿了" 0~1 —— 实现在 `core/lyrics.py` 共用。

        优先真逐字时间戳（`.lrc` 末尾 `[wx:]` 行进来的，见 `set_char_times`）；没有就按
        "本句起点 → 下一句起点（跨度封顶）"估算。逐字时间戳在洛雪那边叫 `lxlyric`，只在部分
        源（如酷狗）才有。
        """
        return _lyrics.karaoke_frac(self._lines, self._char_map, self._line,
                                    self._last_pos + self.offset_ms, self._per_char_ms())

    # ---------------------------------------------------------------- §8.150 排版缓存
    def _lay_get(self, key):
        """取缓存并把命中的键**移到末尾**（LRU：字典插入序当访问序用）。"""
        v = self._lay_cache.get(key)
        if v is not None:
            self._lay_cache.pop(key)
            self._lay_cache[key] = v
        return v

    def _lay_put(self, key, val):
        self._lay_cache[key] = val
        while len(self._lay_cache) > _LAY_CACHE_MAX:
            self._lay_cache.pop(next(iter(self._lay_cache)))    # 淘汰最久没用的那条

    def _layout_rows(self, text, inner, halign="center"):
        """用 `QTextLayout` 拿到与 `drawText(inner, 整块对齐标志, text)` **一致的逐行布局**。

        返回 `[(x0, y0, 行宽, 行高, 该行字符数)]`，坐标是**相对 `inner` 左上角**的偏移。
        为什么要自己算：逐字填充要"盖到第几行的第几个字"，就必须知道每一行从哪开始、有多宽
        （换行的行还要各自居中）。结果按 (文字, 可用宽, 字体, **对齐**) 缓存 —— 每帧重排没必要。

        §8.150 起本函数只是 `_line_layout()` 取 `rows` 那一半（绘制要连 `QTextLayout` 一起拿）。

        ⚠ **缓存必须与行盒位置无关**：这里存**相对**偏移，键里只放"宽高 + 字体 + 文字"
        （这些决定换行结果），**不放** `inner.top()/left()`。第一版存的是**绝对坐标**、
        键里又没有位置 —— 歌词一滚，同一尺寸的行盒命中旧缓存，逐字区域就画在**上一帧的
        纵向位置**上，正好压到下面那句字底下被盖掉 → 用户报的"已唱颜色不显示了"。

        ⚠ **`x0` 必须跟着 `halign` 走**（§8.142 补）：绘制按 `halign` 把整行贴左/居中/贴右，
        这里就得算出**同一个**起点。第一版一律按"居中"算 → 开了「错位显示」之后，贴左/贴右
        那两行的已播色被按"居中"定位、画到**窗口中间**（那儿根本没字）→ 用户报的
        "窗口拉宽后，两侧的歌词不能被染色"。所以 `halign` 既进算法、也**进缓存键**
        （否则同一句先按居中算过，再按贴左算就会命中旧缓存）。
        """
        return self._line_layout(text, inner, halign)[0]

    def _line_layout(self, text, inner, halign="center"):
        """排版一次，返回 `(rows, layout)` —— `layout` 就是**可以反复画**的那份（§8.150）。

        用户原话："描边很卡，特别大字体时"。根因：描边要往 8 个方向各画一遍，而原来的
        `drawText()` 每次都**重新断行 + 重新造型** —— 一份排版被重算 9 遍（逐字填充 ×2），
        大字号下直接吃满一帧。这里把排版结果**连 `QTextLayout` 一起缓存**，绘制改成
        `layout.draw()`：字形位置是排好就定下的，重复画只是"把同一份字形再铺一遍"。

        ⚠ **每行的位置只写 y**（`ln.setPosition(0.0, cy + y)`）：实测 `QTextLayout.draw(p, pos)`
        的 `pos` 是**排版原点**（行自己的位置会被**加上**），而**水平对齐是 `QTextLine.draw()`
        在画的时候自己加的** —— 把 `dx` 也写进行位置就会横向加两次（glyph 直接跑出窗口）。
        于是绘制侧只需 `lay.draw(p, 原点)`：x 由对齐决定、y 由行位置决定，一行都不用自己算。

        `rows` 的口径与之前**逐字不差**（`_karaoke_region()` 与探针都依赖它）。
        """
        f = self._font()
        key = (text, int(inner.width()), int(inner.height()), self.font_size,
               self.font_family, bool(self.font_bold), bool(self.font_italic), halign)
        got = self._lay_get(key)
        if got is not None:
            return got
        lay = QTextLayout(text, f)
        opt = QTextOption(_halign_flag(halign))
        opt.setWrapMode(QTextOption.WordWrap)      # 与 Qt.TextWordWrap 同款贪心换行
        lay.setTextOption(opt)
        lay.beginLayout()
        y = 0.0
        tops = []                                  # [(行顶, 行高), …]（行顶不含垂直居中）
        while True:
            ln = lay.createLine()
            if not ln.isValid():
                break
            ln.setLineWidth(inner.width())
            tops.append((y, ln.height()))
            # ★ 行距 = `行高 + leading`（＝ `QFontMetrics.lineSpacing()`）。**实测 `drawText()` 就是
            #   这么排的**：只用 `行高` 的话，第 2 行起每行会往上少一个 leading（离屏合成字体下
            #   140 号字 leading=20 → 三行就差 40px，A/B 逐像素比出来的 2.6% 差异就是它）。
            y += ln.height() + ln.leading()
        lay.endLayout()
        if not tops:
            out = ([], lay)
            self._lay_put(key, out)
            return out
        # 块高**不算最后一行的 leading**（片头/片尾的 leading 不进居中计算，与 drawText 一致）
        block_h = tops[-1][0] + tops[-1][1]
        cy = (inner.height() - block_h) / 2.0      # AlignVCenter：整块在行盒内垂直居中
        rows = []
        for i, (ty, th) in enumerate(tops):
            ln = lay.lineAt(i)
            lw = ln.naturalTextWidth()
            if halign == "start":
                dx = 0.0                                   # 贴左
            elif halign == "end":
                dx = inner.width() - lw                    # 贴右
            else:
                dx = (inner.width() - lw) / 2.0            # 居中（默认）
            # ★ x **固定 0**：`QTextLine.draw()` 自己会把 `QTextOption` 里的对齐偏移加上
            #   （实测：对齐 HCenter、行位置 x=282、draw 在 14 → 墨迹落在 14+282+256，
            #    那个 256 就是对齐算的居中量）。所以这里**只摆 y**，x 交给对齐 —— 否则
            #   横向会被加两次（第一次就是"描边很卡"改完那版 glyph 跑到窗口外的原因）。
            ln.setPosition(QPointF(0.0, cy + ty))
            rows.append((dx, cy + ty, lw, th, max(1, ln.textLength())))
        out = (rows, lay)
        self._lay_put(key, out)
        return out

    def _karaoke_region(self, text, box, frac, halign="center"):
        """"已唱"那部分的区域（按字符数分配每行的时长，行内按宽度线性推进）。

        `halign` 透传给 `_layout_rows` —— 贴左/贴右的行必须按同样的起点算，见那里的说明。
        """
        if frac <= 0.0:
            return QRegion()
        gap = int(round(self.line_gap))
        inner = box.adjusted(0, gap, 0, -gap)
        if inner.height() < 1:
            inner = box
        rows = self._layout_rows(text, inner, halign)
        if not rows:
            return QRegion()
        # `_layout_rows` 返回的是**相对 inner 左上角**的偏移 → 这里再还原成控件坐标
        x_off = inner.left()
        y_off = inner.top()
        total = float(sum(r[4] for r in rows)) or 1.0
        reg = QRegion()
        done = 0.0
        for dx, dy, w, h, n in rows:
            share = n / total
            if frac >= done + share:                 # 这一行整行已唱完
                cut = w
            elif frac <= done:                       # 还没轮到这一行
                cut = 0.0
            else:                                    # 正在唱这一行 → 按宽度切
                cut = w * (frac - done) / share
            done += share
            if cut > 0.5:
                reg = reg.united(QRect(int(math.floor(x_off + dx)), int(math.floor(y_off + dy)),
                                       max(1, int(round(cut))), max(1, int(math.ceil(h)))))
        return reg

    def _draw_line_karaoke(self, p, text, box, c_played, c_unplayed, shadow, ow, frac,
                           halign="center"):
        """当前句（**横排**）：整行先用**未播**色画一遍，再把**已唱**部分盖**已播**色。

        §8.140 兜底：万一逐字区域算不出来（字体异常 / 换行布局拿到 0 宽），
        **退回"整行已播色"** —— 宁可不逐字，也不能让"当前句"连已播色都没有
        （用户报过"已唱颜色不显示了"，这条保证它永不消失）。
        """
        reg = self._karaoke_region(text, box, frac, halign)
        if reg.isEmpty() and frac > 0.01:
            self._draw_line(p, text, box, c_played, shadow, ow, halign=halign)
            return
        self._draw_line(p, text, box, c_unplayed, shadow, ow, halign=halign)
        if not reg.isEmpty():
            self._draw_line(p, text, box, c_played, shadow, ow, clip=reg, halign=halign)

    # ---------------------------------------------------------------- §8.142 竖排逐字
    def _karaoke_region_v(self, text, box, cross, frac):
        """竖排的"已播"区域：唱满的字**整格**填、正在唱的那个字按**高度**切。

        与横排**同一口径**（按**字数**推进）：`frac × 总字数` 就是"唱到第几个字"。
        横排在**宽度**方向切、竖排在**高度**方向切 —— 因为字是顺着滚动轴排下去的。
        """
        if frac <= 0.0:
            return QRegion()
        cells = self._vcells(text, box, cross)
        if not cells:
            return QRegion()
        n = float(len(cells))
        reg = QRegion()
        for k, _chx, r in cells:
            f = min(1.0, frac * n - k)
            if f <= 0.0:
                continue
            if f >= 1.0:
                reg = reg.united(r)
            else:
                reg = reg.united(QRect(r.left(), r.top(), r.width(),
                                       max(1, int(round(r.height() * f)))))
        return reg

    def _draw_line_karaoke_v(self, p, text, box, c_played, c_unplayed, shadow, ow,
                             cross, frac):
        """竖排当前句：同横排做法（未播色打底 + 已播色盖上），兜底也一样。"""
        reg = self._karaoke_region_v(text, box, cross, frac)
        if reg.isEmpty() and frac > 0.01:
            self._draw_line_v(p, text, box, c_played, shadow, ow, cross)
            return
        self._draw_line_v(p, text, box, c_unplayed, shadow, ow, cross)
        if not reg.isEmpty():
            self._draw_line_v(p, text, box, c_played, shadow, ow, cross, clip=reg)

    # ---------------------------------------------------------------- §8.144 指示线 + 播放按钮
    def _line_at_center(self):
        """**指示线指着的那一句** = 离窗口中心最近的那个行盒（没有就 -1）。

        "最近"用**行盒中心到窗口中心**的距离判 —— 与 `align` 无关：不管当前句摆在哪，
        用户把哪一句拖到中间，指示线量的就是那一句（用户："拖到哪句就点哪句"）。
        """
        self._ensure()
        if not self._lines:
            return -1
        if self.vertical:
            view_c = self.width() / 2.0
            centers = [self.width() - _PAD_X - (self._tops[i] - self._scroll)
                       - self._heights[i] / 2.0 for i in range(len(self._lines))]
        else:
            view_c = self.height() / 2.0
            centers = [_PAD_Y + self._tops[i] - self._scroll + self._heights[i] / 2.0
                       for i in range(len(self._lines))]
        return min(range(len(centers)), key=lambda i: abs(centers[i] - view_c))

    def _marker_icon_dark(self):
        """按当前句文字色挑图标黑白：亮字 → 白图标（背景多半暗），暗字 → 黑图标。"""
        c = QColor(self.color_played)
        lum = 0.299 * c.redF() + 0.587 * c.greenF() + 0.114 * c.blueF()
        return lum > 0.5

    def _draw_indicator(self, p):
        """指示虚线 + 该句起始时间 + 悬浮播放按钮（2026-11-23 与播放页样式统一）。

        横排 → 上下居中的横线：时间在窗口最左侧、按钮在线的最右侧；
        竖排 → 左右居中的竖线：时间在线的上端右侧、按钮在线的最下端。
        虚线穿过文字也不用怕：桌面歌词的指示线本来就落在当前句正中（用户拖到哪句量哪句）。
        """
        w, h = self.width(), self.height()
        cx, cy = w // 2, h // 2
        s = _PLAY_BTN_SIZE
        # ---- 该句起始时间（取"拖到中间的那一句"）
        tstr = ""
        try:
            from utils import format_ms
            idx = self._line_at_center()
            if 0 <= idx < len(self._lines):
                tstr = format_ms(int(self._lines[idx][0] or 0))
        except Exception:  # noqa: BLE001
            tstr = ""
        # ---- 时间字体与颜色（与播放页同一口径：小号加粗、用当前句颜色）
        f = QFont(self._font())
        px = f.pixelSize()
        if px <= 0:
            try:
                px = max(12, int(round(f.pointSizeF() * 1.33)))
            except Exception:  # noqa: BLE001
                px = 16
        tpx = max(11, min(20, int(round(px * 0.30))))
        f.setPixelSize(tpx)
        f.setBold(True)
        fm = QFontMetrics(f)
        tw = float(fm.horizontalAdvance(tstr)) if tstr else 0.0
        tcol = QColor(self.color_played)
        tcol.setAlpha(255)
        dash = QColor(255, 255, 255, 150)     # 半透明白：配深色底/深色壁纸都看得见
        pen = QPen(dash)
        pen.setWidth(1)
        pen.setStyle(Qt.DashLine)
        if self.vertical:
            bx, by = cx, h - s / 2.0 - 2                     # 竖线下端
            y0 = (tpx + 10) if tstr else 0
            p.setPen(pen)
            p.drawLine(QPointF(cx, y0), QPointF(cx, by - s / 2.0 - 10))
            if tstr:
                p.save()
                p.setFont(f)
                p.setPen(tcol)
                p.drawText(QRectF(cx + 8, 2, tw + 8, tpx + 8),
                           Qt.AlignLeft | Qt.AlignVCenter, tstr)
                p.restore()
        else:
            bx, by = w - s / 2.0 - 2, cy                     # 横线最右侧
            x0 = (tw + 12) if tstr else 2
            p.setPen(pen)
            p.drawLine(QPointF(x0, cy), QPointF(bx - s / 2.0 - 10, cy))
            if tstr:
                p.save()
                p.setFont(f)
                p.setPen(tcol)
                p.drawText(QRectF(2, cy - (tpx + 8) / 2.0, tw + 8, tpx + 8),
                           Qt.AlignLeft | Qt.AlignVCenter, tstr)
                p.restore()
        self._draw_play_btn(p, bx, by)

    def _draw_play_btn(self, p, bx, by):
        """画 `play_circle` 图标（黑白随当前句文字色），透明度 `_PLAY_BTN_ALPHA`。

        `bx, by` = 图标**中心**。可点区域就是图标本身那一块（22px）。
        图标取不到时**不画也不可点**（`_btn_rect` 清空），免得留一个点不中的空靶。
        """
        s = _PLAY_BTN_SIZE
        pm = _play_icon_pixmap(s, self._marker_icon_dark())
        if pm is None or pm.isNull():
            self._btn_rect = QRect()
            return
        x = int(round(bx - s / 2.0))
        y = int(round(by - s / 2.0))
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.setOpacity(_PLAY_BTN_ALPHA)               # 用户指定 70%
        p.drawPixmap(x, y, pm)
        p.restore()
        self._btn_rect = QRect(x, y, s, s)

    def _on_indicator_click(self):
        """点了那个播放按钮 → 请求跳到"指示线指着的那一句"的**开头**。返回是否真的处理了。"""
        idx = self._line_at_center()
        if idx < 0 or idx >= len(self._lines):
            return False
        # 反解 offset：歌词的显示判定是 `index_at(lines, pos + offset)`，所以要让**这一句**
        # 刚好开始显示，时间得落在 `该句起点 − offset`（把用户设的偏移倒回去）。
        ms = int(self._lines[idx][0]) - int(self.offset_ms)
        self._manual_until = 0.0                    # 点完就不再算"手动浏览"了
        self._manual_timer.stop()
        self.indicator = False
        self._btn_rect = QRect()
        self.update()
        # 视口**不用动**：用户已经把这句拖到中间了，它马上就会变成"当前句"（seek 回来时换色）
        self.seek_requested.emit(max(0, ms))
        return True

    # ---------------------------------------------------------------- 鼠标
    def _is_manual(self):
        return time.monotonic() < self._manual_until

    def _hold_manual(self):
        """进入/顺延"手动浏览"态：3 秒后**自己**补滚回当前行。

        洛雪 `useLyric.js`：`startLyricScrollTimeout()` → 3000ms 后
        `isStopScroll = false`，若在播放则 `handleScrollLrc()` 补一次。
        ⚠ 第一版只记了 `_manual_until` 时间戳，**没有任何地方**在到期后补滚 ——
        所以"3 秒后自动回到当前句"实际上只有在恰好又换了一行时才碰巧成立。
        """
        self._manual_until = time.monotonic() + _MANUAL_MS / 1000.0
        self._manual_timer.start(_MANUAL_MS)          # 重复手动 → 顺延
        if not self.indicator:                        # §8.144：进入手动浏览 → 亮出指示线/播放按钮
            self.indicator = True
            self.update()

    def _on_manual_timeout(self):
        # 2026-11-23（用户）：暂停状态拖拽后"不跳转、一直悬停" —— 指示线/时间/播放按钮
        # 也一直保留，并把手动浏览冻结到恢复播放为止（收尾在 `set_playing`）。
        if not self._playing:
            self._manual_until = float("inf")
            if not self.indicator:
                self.indicator = True
                self.update()
            return
        self._manual_until = 0.0
        # §8.144（用户）：指示线/播放按钮"延迟到歌词**回位前**消失" —— 就是这里（补滚刚开始）。
        if self.indicator:
            self.indicator = False
            self._btn_rect = QRect()
            self.update()
        if not self._playing:
            return                    # 洛雪：暂停时不补滚（留给下次播放时的换行）
        self._start_scroll()

    def _cancel_scroll(self):
        """取消正在跑的滚动补间（洛雪在手动拖/滚轮时会 `cancelScrollFn()`）。

        不取消的话，一次换行的补间会**盖掉**用户拖出来的偏移（`_tick` 每 16ms 重算 `_scroll`）。
        """
        self._anim_on = False
        self._scroll_from = self._scroll_to = self._scroll

    def _edge_at(self, pos):
        """命中哪条边/角 → `(Qt.Edges|None, 光标形状)`。

        洛雪 Windows 下把缩放交给系统（窗口 `resizable:true` + `frame:false`），Qt 的等价物
        就是 `QWindow.startSystemResize(edges)`（见 §8.131）。热区宽度照洛雪 `.resize` 的 6px。
        """
        r = self.rect()
        m = _EDGE_MARGIN
        x, y, w, h = pos.x(), pos.y(), r.width(), r.height()
        if not (0 <= x < w and 0 <= y < h):
            return None, None
        left, right = x < m, x >= w - m
        top, bottom = y < m, y >= h - m
        if top and left:
            return (Qt.TopEdge | Qt.LeftEdge), Qt.SizeFDiagCursor
        if top and right:
            return (Qt.TopEdge | Qt.RightEdge), Qt.SizeBDiagCursor
        if bottom and left:
            return (Qt.BottomEdge | Qt.LeftEdge), Qt.SizeBDiagCursor
        if bottom and right:
            return (Qt.BottomEdge | Qt.RightEdge), Qt.SizeFDiagCursor
        if left:
            return Qt.LeftEdge, Qt.SizeHorCursor
        if right:
            return Qt.RightEdge, Qt.SizeHorCursor
        if top:
            return Qt.TopEdge, Qt.SizeVerCursor
        if bottom:
            return Qt.BottomEdge, Qt.SizeVerCursor
        return None, None

    def _start_native_resize(self, edges) -> bool:
        wh = self.window().windowHandle() if self.window() is not None else None
        if wh is None or self.window().is_locked():
            return False
        try:
            return bool(wh.startSystemResize(edges))
        except Exception:  # noqa: BLE001
            return False

    def mousePressEvent(self, event):
        """边缘/角=**系统原生缩放**；按在**字上**=手动滚动（洛雪逻辑）；按在**空白处**=搬窗口。"""
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position().toPoint()
        # §8.144：指示线旁的小播放按钮优先（它就贴在正中，别被下面的拖拽逻辑抢走）
        if self.indicator and self._btn_rect.contains(pos) and self._on_indicator_click():
            event.accept()
            return
        edges, _cur = self._edge_at(pos)
        if edges is not None and self._start_native_resize(edges):
            self._press = "resize"
            event.accept()
            return
        on_text = any(r.contains(pos) for r, _t in self._line_rects)
        if on_text:
            # §8.142：竖排的滚动轴是**水平** → 手动拖拽得跟着 x 走，否则拖不动
            # （洛雪竖排 `scrollLeft = 起点 + 按下x − x`，横排才是 y）。
            self._drag_scroll = ((pos.x(), self._scroll) if self.vertical
                                 else (pos.y(), self._scroll))
            self._cancel_scroll()          # 别让在跑的补间盖掉用户的手动拖拽
            self._hold_manual()
            self.setCursor(Qt.ClosedHandCursor)
        else:
            self._drag_scroll = None
            wh = self.window().windowHandle()
            if wh is not None:
                try:
                    wh.startSystemMove()          # 交给系统搬窗（与洛雪 setWindowBounds 等效）
                except Exception:  # noqa: BLE001
                    pass
        event.accept()

    def mouseMoveEvent(self, event):
        st = getattr(self, "_drag_scroll", None)
        if st is not None:
            a0, s0 = st
            p = event.position().toPoint()
            # 内容跟着光标走：横排拖上＝往后翻，竖排拖右＝往前翻（与洛雪两种方向一致）
            self._scroll = (s0 + (p.x() - a0)) if self.vertical else (s0 + (a0 - p.y()))
            self._cancel_scroll()
            self._hold_manual()
            self.update()
            event.accept()
            return
        if self._press == "resize":
            event.accept()               # 系统已接管缩放，别再动光标/滚动
            return
        if not (event.buttons() & Qt.LeftButton):
            # 悬停：边缘给缩放光标（基类那套已在本窗屏蔽，见 `_hit_edge`）
            _edges, cur = self._edge_at(event.position().toPoint())
            if cur is None:
                self.unsetCursor()
            else:
                self.setCursor(cur)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._press = ""
        if getattr(self, "_drag_scroll", None) is not None:
            self._drag_scroll = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        """滚轮 = 手动滚动（洛雪同款），3 秒后自动回到当前行。"""
        delta = event.angleDelta().y()
        if delta:
            self._scroll -= delta / 2.0
            self._cancel_scroll()
            self._hold_manual()
            self.update()
            event.accept()
            return
        super().wheelEvent(event)


class _ControlBar(QWidget):
    """顶部悬浮工具条（洛雪 `.control-bar`）：平时看不到，鼠标移进来才浮现。

    §8.133（用户第 1 条 + 补充）：条**占满整窗一行**、高度 +70%（26 → 44）——
    用户原话："不比那么小""按钮都看不清""标题栏可占据整行，现在拖拽歌词窗口的位置太少了"。
    整条都能拖窗（它已在窗口的 `drag_widgets` 里），所以加宽就等于加拖拽区。

    按钮：关 / 锁 / 置顶 / 提前0.5s / 延迟0.5s / 字号± / 亮度±，最右端显示当前歌词偏移。
    全部只发信号，**不自己写配置**（谁接谁负责落盘 —— 与项目其它窗口一致）。
    """

    close_clicked = Signal()
    lock_clicked = Signal()
    topmost_clicked = Signal(bool)
    offset_clicked = Signal(int)          # ±毫秒
    offset_reset = Signal()
    style_clicked = Signal(str, int)      # ("font"|"opacity", ±1)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dlBar")
        self.setFixedHeight(_BAR_H)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.SizeAllCursor)
        lay = QHBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(6, 0, 8, 0)
        lay.setSpacing(3)
        self._btns = []
        self._texts = []                  # §8.158：与 `_btns` 一一对应的 (横排文案, 竖排文案)
        self._vertical = False
        _s = _OFFSET_STEP_MS / 1000.0
        # §8.149（用户）：偏移量标签插在**「提前0.5s」和「延迟0.5s」之间** —— 谁在动就显示谁，
        # 提前 = `-1.5s`（时间轴上是负的）、延迟 = `+1.5s`、没调过 = `0`。
        self.lbl_offset = QLabel("0")
        self.lbl_offset.setObjectName("dlBarOff")
        self.lbl_offset.setCursor(Qt.ArrowCursor)
        self.lbl_offset.setAlignment(Qt.AlignCenter)
        self.lbl_offset.setFixedHeight(_BAR_BTN_H)
        self.lbl_offset.setMinimumWidth(_OFFSET_LBL_W)
        # 一律用**文字**按钮：本项目 UI 全是中文文案，emoji 在不同 Win 版本上还可能渲染成方框。
        # kind: "" 普通 / "check" 可勾选 / "offset" 可点也可右键归零 / "gap" 此处插入偏移量标签
        # §8.158：元组第 2 项是**竖排时的文案** —— 竖条宽只有 `_BAR_W_V`(48px)，「提前0.5s」
        # 五个字（≈83px）根本装不下（用户："提前…截断也可以"），所以竖排缩成「提前」/「延迟」；
        # 具体几秒交给 tooltip + 中间那个偏移量标签（它本来就显示 -1.5s / +1.5s / 0）。
        for text, vtext, tip, slot, kind in (
                ("关", "关", "关闭桌面歌词", lambda: self.close_clicked.emit(), ""),
                ("锁", "锁", "锁定（鼠标穿透，点得到下面的窗口）\n"
                             "解锁：播放器窗曲名右侧「词」按钮右键，或设置里取消「锁定」",
                 lambda: self.lock_clicked.emit(), ""),
                ("置顶", "置顶", "总在最前（会压住其它窗口）", None, "check"),
                ("提前0.5s", "提前", f"歌词**提前** {_s:g} 秒显示（右键归零）",
                 lambda: self.offset_clicked.emit(+_OFFSET_STEP_MS), "offset"),
                ("", "", "", None, "gap"),
                ("延迟0.5s", "延迟", f"歌词**延迟** {_s:g} 秒显示（右键归零）",
                 lambda: self.offset_clicked.emit(-_OFFSET_STEP_MS), "offset"),
                ("A-", "A-", "字号减小", lambda: self.style_clicked.emit("font", -1), ""),
                ("A+", "A+", "字号增大", lambda: self.style_clicked.emit("font", 1), ""),
                ("亮-", "亮-", "整体更透明", lambda: self.style_clicked.emit("opacity", -1), ""),
                ("亮+", "亮+", "整体更不透明", lambda: self.style_clicked.emit("opacity", 1), ""),
        ):
            if kind == "gap":                 # 占位符：把偏移量标签放到这里（两个按钮之间）
                lay.addWidget(self.lbl_offset)
                continue
            b = QPushButton(text)
            b.setObjectName("dlBarBtn")
            b.setFixedHeight(_BAR_BTN_H)
            b.setMinimumWidth(_BAR_BTN_MIN_W)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(tip)
            if kind == "check":
                b.setCheckable(True)
                b.toggled.connect(self.topmost_clicked.emit)
                self.btn_topmost = b
            elif kind == "offset":
                b.clicked.connect(slot)
                b.setContextMenuPolicy(Qt.CustomContextMenu)
                b.customContextMenuRequested.connect(lambda *_a: self.offset_reset.emit())
            elif slot is not None:
                b.clicked.connect(slot)
            lay.addWidget(b)
            self._btns.append(b)
            self._texts.append((text, vtext))
        lay.addStretch(1)
        self._resize_axis()
        self._sync_qss()
        self.set_offset(0)

    # ---------------------------------------------------------------- §8.158 横/竖两种形态
    def _resize_axis(self):
        """§8.158：按横/竖给**整条**与**每个子控件**重设尺寸约束。

        ⚠ 必须**两个方向都显式归位**：`setFixedHeight()` 是把 min/max **一起**钉死的，
        直接再补一个 `setFixedWidth()` 的话，横排那次留下的"高度 Fixed"还在，
        竖排就上下抻不开（按钮会挤在条的中间一坨）。所以先全清、再按方向设。
        """
        v = bool(self._vertical)
        for w in [self, self.lbl_offset] + list(self._btns):
            w.setMinimumWidth(0)
            w.setMaximumWidth(16777215)
            w.setMinimumHeight(0)
            w.setMaximumHeight(16777215)
        if v:
            # 竖排：四周对称留 4px —— 条宽 48 = 4 + 按钮 40 + 4（**必须**刚好放得下，
            # 否则按钮会被挤出条的矩形，`_probe_desktop_lyric` 的 V3 会红）
            self._lay.setContentsMargins(4, 4, 4, 4)
            self.setFixedWidth(_BAR_W_V)
            for w in [self.lbl_offset] + list(self._btns):
                w.setFixedWidth(max(1, _BAR_W_V - 8))
                w.setFixedHeight(_BAR_BTN_H_V)
        else:
            self._lay.setContentsMargins(6, 0, 8, 0)
            self.setFixedHeight(_BAR_H)
            self.lbl_offset.setMinimumWidth(_OFFSET_LBL_W)
            self.lbl_offset.setFixedHeight(_BAR_BTN_H)
            for w in self._btns:
                w.setMinimumWidth(_BAR_BTN_MIN_W)
                w.setFixedHeight(_BAR_BTN_H)

    def set_vertical(self, on):
        """§8.158（用户）：竖排时工具条**整条竖过来**（换轴 + 换文案 + 换圆角）。

        幂等：方向没变直接返回 —— `DesktopLyricWindow._layout_children()` 每次 resize 都会调它，
        不能每次都重建布局/样式表。
        """
        on = bool(on)
        if on == self._vertical:
            return
        self._vertical = on
        self._lay.setDirection(QBoxLayout.TopToBottom if on else QBoxLayout.LeftToRight)
        for b, (h_txt, v_txt) in zip(self._btns, self._texts):
            b.setText(v_txt if on else h_txt)
        self._resize_axis()
        self._sync_qss()

    def vertical(self):
        """§8.158：工具条当前是不是竖的（抽出来便于自检，不用截图判）。"""
        return bool(self._vertical)

    def set_topmost(self, on):
        """外部同步「置顶」勾选态（**不回发** `topmost_clicked`，免得信号回环）。"""
        b = getattr(self, "btn_topmost", None)
        if b is None:
            return
        if b.isChecked() != bool(on):
            b.blockSignals(True)
            b.setChecked(bool(on))
            b.blockSignals(False)

    def set_offset(self, ms):
        """把当前偏移量显示在两个「提前/延迟0.5s」按钮**中间**。

        §8.149（用户）："提前为如：-1.5s，延迟如：+1.5s，不变为0" —— 所以显示值是**内部
        偏移的相反数**：内部 `+ms` 表示"提前"（「提前0.5s」按钮发的就是 `+步长`），而"提前"
        在时间轴上本就是**负**的时间偏移，显示 `-1.5s` 才符合直觉；反之「延迟」显示 `+1.5s`。
        """
        ms = int(ms or 0)
        self.lbl_offset.setText("0" if ms == 0 else f"{-ms / 1000.0:+.1f}s")

    def _sync_qss(self):
        """§8.158：圆角与内边距随方向走 —— 横排条贴上边（圆上角）、竖排条贴右边（圆右角）。"""
        if self._vertical:
            radius = "border-top-right-radius:8px; border-bottom-right-radius:8px;"
            pad = "0 4px"
        else:
            radius = "border-top-left-radius:8px; border-top-right-radius:8px;"
            pad = "0 9px"
        self.setStyleSheet(
            "#dlBar { background:rgba(0,0,0,0.72); " + radius + " }"
            "#dlBarBtn { border:none; background:transparent; color:#f2f2f2;"
            " font-size:13px; padding:" + pad + "; border-radius:5px; }"
            "#dlBarBtn:hover { background:rgba(255,255,255,0.22); }"
            "#dlBarBtn:checked { background:rgba(120,190,255,0.38); color:#ffffff; }"
            "#dlBarOff { color:#ffe08a; font-size:12px; font-weight:bold;"
            " background:transparent; }")


class DesktopLyricWindow(_fr.FramelessWindow):
    """桌面歌词窗本体。对外的口子都在下面"对外 API"一节。"""

    closed = Signal()                     # 用户点了工具条上的「关」
    lock_toggled = Signal(bool)           # 工具条点了「锁」
    topmost_toggled = Signal(bool)        # 工具条点了「置顶」（要落盘）
    # ⚠ §8.145：歌词偏移（「提前/延迟0.5s」）只在本次会话里有效、**不落盘**
    # （用户："这个不需要也不能持久化"）—— 所以这个信号**不是**给"存配置"用的。
    # §8.154：它是给**主窗口歌词**镜像用的（用户："提前和延迟歌词时间对主窗口歌词不生效"）：
    # 偏移只有一份（在这个窗口里），主窗歌词跟着它走，两边才对得上。
    offset_changed = Signal(int)          # 毫秒，正 = 提前；**只镜像，不落盘**
    style_changed = Signal(dict)          # 工具条改了字号/透明度（要落盘）
    geometry_changed = Signal(dict)       # 位置/尺寸变了（要落盘，已防抖）
    # §8.144（用户）：拖拽时那条指示线旁的小播放按钮被点了 → 请求把播放进度跳到那一句开头
    seek_requested = Signal(int)          # 毫秒

    def __init__(self, parent=None, style=None, locked=False):
        super().__init__(parent)
        self.setObjectName("desktopLyric")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMinimumSize(_MIN_W, _MIN_H)

        self.canvas = _LyricCanvas(self)
        self.canvas.seek_requested.connect(self.seek_requested)   # §8.144：原样转出去
        self.bar = _ControlBar(self)
        self.bar.hide()
        self.bar.close_clicked.connect(self.closed.emit)
        self.bar.lock_clicked.connect(lambda: self.lock_toggled.emit(True))
        self.bar.topmost_clicked.connect(self._on_bar_topmost)
        self.bar.offset_clicked.connect(self._on_bar_offset)
        self.bar.offset_reset.connect(lambda: self._on_bar_offset(0))
        self.bar.style_clicked.connect(self._on_bar_style)

        self._locked = False
        self._style = {}
        self._hover = False
        # §8.147：屏幕 + 九宫格定位（`place_*` 与画布的 `canvas.align` 是两回事 ——
        # 画布那个已经被定死为 center，见 `apply_style`）。
        self.screen_name = ""
        self.place_grid = int(config.DL_GRID_DEFAULT)
        self.place_align = str(config.DL_ALIGN_DEFAULT)
        self._placed_once = False       # 只有"摆过一次之后"才允许按格子重摆（保护用户拖动）
        self._beat = QTimer(self)
        self._beat.setInterval(_TOPMOST_BEAT_MS)
        self._beat.timeout.connect(self._on_beat)
        self._save = QTimer(self)
        self._save.setSingleShot(True)
        self._save.setInterval(_SAVE_DEBOUNCE_MS)
        self._save.timeout.connect(self._emit_geometry)

        # 无边框：边缘缩放（拖动中只画矩形框、松手一次到位）+ 工具条可拖动
        self.setup_frameless(resize_margin=6, drag_widgets=[self.bar])
        self.apply_style(style or {})
        self.set_locked(locked)

    # ---------------------------------------------------------------- 对外 API
    def apply_style(self, style):
        """灌入样式（字号/字体/行距/颜色/三档透明度/描边/对齐/偏移/置顶/暂停隐藏）。"""
        st = dict(style or {})
        self._style.update(st)
        c = self.canvas
        if "font_size" in st:
            c.font_size = int(st["font_size"])
            c.mark_dirty()                  # 字号变了 → 行高/换行都要重算
        if "font_family" in st:
            c.font_family = str(st["font_family"] or _FONT_FAMILY_DEFAULT)
            c.mark_dirty()                  # 字体变了 → 字宽/换行也可能变
        if "font_bold" in st:
            c.font_bold = bool(st["font_bold"])
            c.mark_dirty()                  # 字重/字形变了 → 字宽/换行也可能变
        if "font_italic" in st:
            c.font_italic = bool(st["font_italic"])
            c.mark_dirty()
        if "line_gap" in st:
            c.line_gap = int(st["line_gap"])
            c.mark_dirty()
        if "color_played" in st:
            c.color_played = QColor(st["color_played"])
        if "color_unplayed" in st:
            c.color_unplayed = QColor(st["color_unplayed"])
        if "opacity" in st:
            c.opacity = int(st["opacity"])
        if "opacity_played" in st:
            c.opacity_played = int(st["opacity_played"])
        if "opacity_unplayed" in st:
            c.opacity_unplayed = int(st["opacity_unplayed"])
        if "outline" in st:
            c.outline = bool(st["outline"])
        if "outline_color" in st:                 # §8.140：描边色可配
            c.outline_color = QColor(st["outline_color"])
        if "outline_width" in st:                 # §8.141：描边粗细（px，0 = 不描边）
            c.outline_width = max(0, int(st["outline_width"]))
        if "karaoke" in st:                       # §8.140：逐字填充开关
            c.karaoke = bool(st["karaoke"])
            if c.karaoke and c._playing and not c._anim.isActive():
                c._anim.start()
        # §8.147：`align`（窗口在九宫格格子里的对位）走下面 `place_align` 那一支。
        # §8.187（用户）：画布自己的 `align`（= "歌词**在窗口里**的位置"）不再写死 center ——
        # 改由 `lyric_align` 决定：center = 居中（原行为）；top = 横排贴**顶** / 竖排贴**右**。
        # ⚠ 与文件里其它键一致：**dict 里没带这个键就沿用上一次的值**（`apply_style` 常被
        #   只带一两项的字典调用，不能顺手把用户的"歌词位置"重置回居中）。
        _la_given = "lyric_align" in st
        _la_changed = False
        if _la_given:
            _la = str(st["lyric_align"] or config.DL_LYRIC_ALIGN_DEFAULT).lower()
            if _la not in config.DL_LYRIC_ALIGNS:
                _la = config.DL_LYRIC_ALIGN_DEFAULT
            _la_changed = (_la != getattr(c, "align", "center"))
            c.align = _la
        _old_place = (self.screen_name, self.place_grid, self.place_align, bool(c.vertical))
        if "screen" in st:
            self.screen_name = str(st.get("screen") or "")
        if "grid" in st:
            try:
                self.place_grid = max(0, min(8, int(st.get("grid"))))
            except Exception:  # noqa: BLE001
                pass
        if "align" in st:
            self.place_align = str(st.get("align") or "center")
        if "vertical" in st:                      # §8.142（用户）：竖排（古书习惯，右→左）
            c.vertical = bool(st["vertical"])
            c.mark_dirty()                        # 滚动轴从"竖直"变"水平"，整套版面要重算
        # 竖排也进比较：同一个 `align` 值在横排/竖排下**含义不同**（顶部 vs 居右），
        # 所以竖排一翻就要按新含义重摆。
        _place_changed = (self.screen_name, self.place_grid, self.place_align,
                          bool(c.vertical)) != _old_place
        if "stagger" in st:                       # §8.142（用户）：错位显示（逐句左右/上下交替）
            c.stagger = bool(st["stagger"])
        if "pause_hide" in st:
            c.pause_hide = bool(st["pause_hide"])
            c._sync_dim()               # 暂停态下会在 200ms 后淡出（洛雪 usePauseHide）
        if "offset_ms" in st:
            c.set_offset(int(st["offset_ms"]))
            self.bar.set_offset(int(st["offset_ms"]))
        if "topmost" in st:
            self._apply_topmost(bool(st["topmost"]))
            self.bar.set_topmost(bool(st["topmost"]))
        if _place_changed and self._placed_once:
            # 只有"**摆过一次之后**"又改了屏幕/格子/对位才重摆 —— 开窗那一刻的落位交给
            # `restore_geometry()`（它按存下来的 x/y 走）；这里若无条件重摆，用户拖过的
            # 位置每次开窗都会被"格子位置"顶掉。
            self.apply_placement()
        # §8.158（用户）：「自动尺寸」—— 字号/方向/行数 跟上一遍不一样（或刚打开这个开关）时，
        # 按「N 行 × 16 汉字」把窗口重算一次。放在 `_layout_children()` 之前，少一次布局。
        # ⚠ 与文件里其它键一致：**dict 里没带这个键就沿用上一次的值**（`apply_style` 常被
        #   只带一两项的字典调用；写成 `st.get(..., False)` 会把开关悄悄关掉 —— 第一版就是）。
        _fs = int(c.font_size)
        _auto = (bool(st["auto_size"]) if "auto_size" in st
                 else bool(getattr(self, "_auto_on", False)))
        _ln = (int(st["lines"]) if "lines" in st
               else int(getattr(self, "_auto_lines", self._style_lines())))
        _prev_ln = getattr(self, "_auto_lines", None)
        _lines_changed = (_prev_ln is not None and _ln != _prev_ln)
        if _auto and (_fs != getattr(self, "_auto_fs", None)
                      or bool(c.vertical) != getattr(self, "_auto_v", None)
                      or _lines_changed
                      or not getattr(self, "_auto_on", False)):
            self._apply_auto_size(_ln)
        elif _lines_changed:
            # §8.187（用户："任何时候都生效"）：自动尺寸关着时，改行数**只动"行数"那条轴**
            # （横排 = 高、竖排 = 列数→宽），另一条轴保持用户当前的值。
            self._apply_lines_size(_ln)
        self._auto_fs, self._auto_v, self._auto_on, self._auto_lines = (
            _fs, bool(c.vertical), _auto, _ln)
        if _la_given and _la_changed:
            # §8.187：位置一改，当前句要立刻挪过去（否则得等下一句才动）
            try:
                c._start_scroll(animate=True)
            except Exception:  # noqa: BLE001
                pass
        self._layout_children()
        c.update()

    def set_lyric(self, lines):
        self.canvas.set_lines(lines)

    def set_char_times(self, chars):
        """§8.141：这批歌词的**逐字时间戳**（形状见 `lyrics.parse_lxlyric`）。

        由播放器窗 `lyric_chars_changed` 单独一路送来（紧接着 `set_lyric`），
        画布据此做真·逐字填充；没有就退回"按本句时长估算"。
        """
        self.canvas.set_char_times(chars)

    def set_position(self, pos_ms):
        self.canvas.set_position(pos_ms)

    def set_playing(self, playing):
        self.canvas.set_playing(bool(playing))

    def set_locked(self, locked):
        """锁定 = 整窗鼠标穿透 + 藏起工具条 + 去掉底色（洛雪 `&.lock` 同款观感）。"""
        self._locked = bool(locked)
        if self._locked:
            self.bar.hide()
        ok = _native.set_click_through(self, self._locked)
        self.setCursor(Qt.ArrowCursor if self._locked else Qt.SizeAllCursor)
        self.update()
        return ok

    def is_locked(self):
        return bool(self._locked)

    # ---- §8.149（用户第 3 轮）：主窗歌词区右键菜单要能改桌面歌词 —— 给三个"轻推"口子。
    # 一律**复用工具条那几条内部路径**（`_on_bar_offset` / `_on_bar_style` / `_on_bar_topmost`），
    # 因为落盘/广播都在它们里面：从右键菜单改和从工具条改，行为与落盘完全一致，
    # 不会出现"菜单改了但重启后又变回去"这类两条路各写各的 bug。
    def nudge_offset(self, ms):
        """歌词偏移累加 `ms`（毫秒，正 = 提前）—— 同工具条「提前/延迟0.5s」。"""
        self._on_bar_offset(int(ms or 0))

    def nudge_style(self, kind, delta):
        """字号/亮度增减 —— `kind` = "font" / "opacity"，同工具条 A±/亮±。"""
        self._on_bar_style(str(kind), int(delta))

    def nudge_topmost(self, on):
        """置顶开关 —— 同工具条「置顶」（会 `topmost_toggled.emit` → 组合根落盘）。"""
        self._on_bar_topmost(bool(on))

    def is_topmost(self):
        """当前是否置顶（供主窗右键菜单决定显示"置顶"还是"取消置顶"）。"""
        return bool(self._style.get("topmost", config.DL_TOPMOST_DEFAULT))

    def current_geometry(self):
        g = self.geometry()
        return {"dl_x": g.x(), "dl_y": g.y(), "dl_w": g.width(), "dl_h": g.height()}

    def restore_geometry(self, style, w=None, h=None):
        """按配置摆位；没摆过（x/y 为 None）就按**九宫格**摆。

        §8.120 的教训照搬：一律用**单块屏**的 `availableGeometry()`（逻辑坐标）做夹取，
        绝不用 `virtualGeometry()`（它会把 100% 屏的物理像素混进逻辑矩形里）。
        §8.147：那块屏由 `style["screen"]` 决定（`""` = 主屏），不再写死主屏；
        "没摆过"的落点也从"主屏右下角"改成**九宫格默认格**（下排中间 = 屏幕中间下部居中），
        与「重置位置」同一个落点。
        """
        st = dict(style or {})
        try:
            w = int(w or st.get("w") or self.width())
            h = int(h or st.get("h") or self.height())
        except Exception:  # noqa: BLE001
            w, h = self.width(), self.height()
        x, y = st.get("x"), st.get("y")
        if x is None or y is None:
            self.apply_placement(w=w, h=h)
            self._placed_once = True
            return
        self.setGeometry(_clamp_rect(int(x), int(y), int(w), int(h), _screen_for(self.screen_name),
                                     mins=self._mins()))
        self._layout_children()
        self._placed_once = True

    def apply_placement(self, grid=None, align=None, w=None, h=None):
        """§8.147：按「屏幕 + 九宫格格子 + 格子内对位」摆窗口。

        用户："点击此九宫格的9个位置，歌词窗口就居中在此位置上。"

        落点算法（全程用**目标屏可用区**的逻辑坐标，最后一律夹进那块屏）：
          1. 可用区横竖各切三刀 → 9 个格子；取出目标格子的**中心**；
          2. 窗口先**居中**在这个格子里（另一条轴就固定居中）；
          3. 再按 `align` 在那条"对位轴"上贴边：
               横排 → **竖直**轴：center 居中 / top 贴格子顶 / bottom 贴格子底；
               竖排 → **水平**轴：center 居中 / top 贴格子右 / bottom 贴格子左
                      （与画布竖排既有的"top→贴右、bottom→贴左"同一套约定，见 §8.142）。
        """
        scr = _screen_for(self.screen_name)
        ag = scr.availableGeometry() if scr is not None else QRect(0, 0, 1280, 720)
        g = self.place_grid if grid is None else max(0, min(8, int(grid)))
        a = self.place_align if align is None else str(align or "center")
        try:
            w = int(w or self.width())
            h = int(h or self.height())
        except Exception:  # noqa: BLE001
            w, h = self.width(), self.height()
        cw, ch = ag.width() / 3.0, ag.height() / 3.0
        col, row = g % 3, g // 3
        x = ag.left() + (col + 0.5) * cw - w / 2.0        # 先居中在格子里
        y = ag.top() + (row + 0.5) * ch - h / 2.0
        if self.canvas.vertical:                          # 竖排：对位轴走水平
            if a == "top":                                # 贴格子右
                x = ag.left() + (col + 1) * cw - w
            elif a == "bottom":                           # 贴格子左
                x = ag.left() + col * cw
        else:                                             # 横排：对位轴走竖直
            if a == "top":
                y = ag.top() + row * ch
            elif a == "bottom":
                y = ag.top() + (row + 1) * ch - h
        # §8.147：`canvas.align`（当前句在窗内哪）**不在这里碰** —— §8.187 起它是独立的
        # `lyric_align`（"歌词在窗口里居中 / 居上·居右"），由 `apply_style()` 管；
        # 这里只管"窗口摆在九宫格格子里的哪儿"（`place_align`）。
        self.setGeometry(_clamp_rect(int(round(x)), int(round(y)), w, h, scr, mins=self._mins()))
        self._layout_children()

    def reset_position(self):
        """§8.147（用户："拆分为「重置位置」"）：回到**屏幕中间下部居中**。

        落点就是九宫格的**下排中间**（`config.DL_GRID_DEFAULT`）+ 格子内居中 ——
        和"从没摆过"时的首次落点是同一个地方，两处不会各说各话。
        """
        self.place_grid = int(config.DL_GRID_DEFAULT)
        self.place_align = str(config.DL_ALIGN_DEFAULT)
        self.apply_placement()

    def set_size(self, w, h):
        """按给定宽高缩放，**围绕窗口中心**（中心不动，免得按一下窗口就跳走）。

        §8.149：从 `reset_size()` 里抽出来，给「竖排切换时窗口长宽对调」那条逻辑复用 ——
        对调前的旧宽高算出来就是新宽高，除了"中心不动"其它什么都不用改。
        """
        mn_w, mn_h = self._mins()          # §8.158：当前方向下的最小尺寸（长边 ≥ 600）
        w = max(int(mn_w), int(w))
        h = max(int(mn_h), int(h))
        g = self.geometry()
        cx, cy = g.x() + g.width() // 2, g.y() + g.height() // 2
        self.setGeometry(_clamp_rect(cx - w // 2, cy - h // 2, w, h,
                                     _screen_for(self.screen_name), mins=(mn_w, mn_h)))
        self._layout_children()

    def reset_size(self):
        """恢复**默认尺寸**：当前字号下 `DL_W_CHARS_BASE` 个汉字宽 × 3 行高（字号 36 时就是 620×256）。

        尺寸公式在 `config.desktop_lyric_default_size()`（设置页那份也调它 —— 两处不会各算各的）。

        §8.149：竖排时**长宽对调** —— 竖排列宽随字号、行数沿横轴铺开，横排那套"宽 × 高"
        正好反着用（与「竖排勾选时窗口长宽对调」是同一条规则，两处都走 `set_size`）。
        """
        try:
            w, h = config.desktop_lyric_default_size(self.canvas.font_size)
        except Exception:  # noqa: BLE001
            w, h = int(config.DL_W_DEFAULT), int(config.DL_H_DEFAULT)
        if self.canvas.vertical:
            w, h = h, w
        self.set_size(w, h)

    def close_lyric(self):
        """真正收工（主程序在关掉开关时调）。"""
        self._beat.stop()
        self._save.stop()
        try:
            self.canvas.stop_ticks()
        except Exception:  # noqa: BLE001
            pass
        try:
            _native.set_click_through(self, False)   # 别把穿透状态留给下一个窗口
        except Exception:  # noqa: BLE001
            pass
        self.hide()

    # ---------------------------------------------------------------- 内部
    def _on_bar_style(self, kind, delta):
        st = dict(self._style)
        if kind == "font":
            # §8.148：上限跟配置常量走（120 → 240）；原来这里也写死了一个 120
            st["font_size"] = max(int(config.DL_FONT_SIZE_MIN),
                                  min(int(config.DL_FONT_SIZE_MAX),
                                      int(st.get("font_size", config.DL_FONT_SIZE_DEFAULT))
                                      + delta * 2))
        else:
            st["opacity"] = max(10, min(100, int(st.get("opacity", 95)) + delta * 6))
        self.apply_style(st)
        self.style_changed.emit({k: st[k] for k in ("font_size", "opacity") if k in st})

    def _on_bar_topmost(self, on):
        """工具条「置顶」按钮（用户第 6 条："增加置顶按钮（我没看到）"）。"""
        on = bool(on)
        self._style["topmost"] = on
        self._apply_topmost(on)
        self.topmost_toggled.emit(on)

    def _on_bar_offset(self, ms):
        """工具条「提前/延迟0.5s」：累加偏移；0 = 归零（右键）。

        ⚠ §8.145（用户）：偏移是**本次会话内的临时校准**，"这个不需要也不能持久化" ——
        所以这里**不进任何配置**（原来有个 `offset_changed` → `main` 写 `dl_offset_ms`，
        已整条删掉）。想恢复默认就右键归零，或重开窗口（开窗一律从 0 起）。

        §8.154：偏移**只有这一份**，主窗歌词要跟着它 —— 所以这里发 `offset_changed`
        （**只给主窗镜像，仍然一个字节都不落盘**，见类头的信号说明）。
        """
        ms = int(ms or 0)
        if ms:
            ms = self.canvas.offset_ms + ms
        ms = max(-10000, min(10000, ms))
        self.canvas.set_offset(ms)
        self._style["offset_ms"] = ms            # 只记在内存里（`_style` 不写盘）
        self.bar.set_offset(ms)
        try:
            self.offset_changed.emit(int(ms))    # → main → 主窗歌词（不落盘）
        except Exception:  # noqa: BLE001
            pass

    def _apply_topmost(self, on):
        """置顶：`WindowStaysOnTopHint` 在构造时已经带上，这里只做**原生重申/撤销**。

        ⚠ 不要在这里调 `setWindowFlag(Qt.WindowStaysOnTopHint, ...)` —— 对**已显示**的窗口
        改窗口标志会让 Qt 把窗口隐藏再显示一次（肉眼就是闪一下）。
        """
        _native.set_topmost(self, bool(on))
        if on:
            if not self._beat.isActive():
                self._beat.start()
        else:
            self._beat.stop()

    def _on_beat(self):
        if self.isVisible():
            _native.beat_topmost(self)

    def _hit_edge(self, pos):
        """**屏蔽基类那套"矩形框预览"缩放**（§8.131）。

        基类的缩放在拖动中只画一个覆盖层矩形（`_ResizeRectOverlay`，黄色边），松手才
        `setGeometry`。本窗是 `Qt.Tool` + 透明 + 置顶 + 可能 `WS_EX_TRANSPARENT` 的组合，
        实测那个覆盖层**会卡在屏幕上**（用户看到的黄色框、以及"窗口卡死"）。
        洛雪在 Windows 上本来就是把缩放交给系统（`resizable:isWin`、渲染层 `isShowResize`
        仅非 Windows），所以这里统一返回"没命中边缘"：基类永不进入它自己的缩放分支，
        改由画布在按下时调 `QWindow.startSystemResize()` —— 系统原生缩放，不进我们的事件
        循环，也就不可能卡。悬停光标由画布自己给（`_LyricCanvas._edge_at`）。
        """
        return _fr._HIT_NONE

    def _mins(self):
        """§8.158：**当前方向下**的最小尺寸 —— 长边 ≥ `config.DL_MIN_LONG_SIDE`（600）。

        用户："只要设置长边的最小宽度大于 600 就行了……最小尺寸设置为 800 都可以"。

        长边 = 横排时的**宽**、竖排时的**高**（竖排窗口长宽对调，见 `reset_size()`）。
        并且**不能超过目标屏可用区** —— 小屏上把下限顶成"屏幕那么大"等于窗口不可缩放，
        比"按钮挤一点"更糟；夹一下就是优雅降级。

        纯函数（只看当前方向与目标屏），所以 `_clamp_rect` 和 `setMinimumSize` 两边读到的
        永远是同一个值，不依赖调用顺序。
        """
        v = bool(getattr(self.canvas, "vertical", False))
        try:
            lo = int(config.DL_MIN_LONG_SIDE)
        except Exception:  # noqa: BLE001
            lo = 600
        try:
            scr = _screen_for(self.screen_name)
            ag = scr.availableGeometry() if scr is not None else None
        except Exception:  # noqa: BLE001
            ag = None
        if v:
            hi = ag.height() if ag is not None else 100000
            return _MIN_W, max(_MIN_H, min(lo, int(hi)))
        hi = ag.width() if ag is not None else 100000
        return max(_MIN_W, min(lo, int(hi))), _MIN_H

    def _sync_min_size(self):
        """§8.158：把 `_mins()` 落成窗口的最小尺寸（幂等；方向一变就跟着换轴）。"""
        try:
            want = self._mins()
            if (self.minimumWidth(), self.minimumHeight()) != want:
                self.setMinimumSize(int(want[0]), int(want[1]))
        except Exception:  # noqa: BLE001
            pass

    def _style_lines(self):
        """§8.187：当前该显示几行（1~3）—— 读配置，读不到就用默认。"""
        try:
            return int(config.desktop_lyric_style().get("lines", config.DL_LINES_DEFAULT))
        except Exception:  # noqa: BLE001
            return int(config.DL_LINES_DEFAULT)

    def _apply_auto_size(self, lines=None):
        """§8.158（用户）：自动尺寸 —— 取画布算出的「`lines` 行字 × `DL_AUTO_CHARS` 个字」框，
        **上限 = 目标屏可用区**（用户："最大为屏幕宽度/高度"）。

        用户："调整字体时，窗口尺寸随字体尺寸变化，以 3 行歌词，16 个汉字为准"。
        §8.187（用户）：那个"3 行"改成可配的 `lines`（1/2/3），由设置页「行数」决定。

        ⚠ 竖排**不在这里对调长宽** —— 画布 `_LyricCanvas.auto_size()` 自己按竖排的物理量
        （列宽 / 字步进）算，这里直接拿结果。原来那种"互换横排的 (宽, 高)"是错的
        （用户截图：竖排想要 3 列出来 6 列），原因见 `auto_size()` 的注释。
        """
        n = self._style_lines() if lines is None else int(lines)
        try:
            w, h = self.canvas.auto_size(lines=n)
        except Exception:  # noqa: BLE001
            return
        try:
            scr = _screen_for(self.screen_name)
            ag = scr.availableGeometry() if scr is not None else None
            if ag is not None:                      # 上限夹到屏幕（用户明确要求）
                w, h = min(int(w), ag.width()), min(int(h), ag.height())
        except Exception:  # noqa: BLE001
            pass
        self.set_size(w, h)

    def _apply_lines_size(self, lines):
        """§8.187（用户："任何时候都生效"）：**只**按"行数"调窗口那**一条轴**。

        横排 → 调**高**（留用户手拖的宽）；竖排 → 调**宽**（"行数"在竖排里就是列数，留用户手拖的高）。
        与 `_apply_auto_size()` 的区别：自动尺寸是"行数 × 16 汉字"两根轴一起定；这里只动行数那根轴，
        免得用户手拖出来的另一根被这一下抹掉。
        """
        try:
            n = max(int(config.DL_LINES_MIN), min(int(config.DL_LINES_MAX), int(lines)))
        except Exception:  # noqa: BLE001
            return
        try:
            w0, h0 = self.width(), self.height()
            aw, ah = self.canvas.auto_size(lines=n)
        except Exception:  # noqa: BLE001
            return
        if bool(self.canvas.vertical):
            tw, th = int(aw), int(h0)          # 竖排：行数 = 列数 → 动宽
        else:
            tw, th = int(w0), int(ah)          # 横排：行数 = 高
        try:
            scr = _screen_for(self.screen_name)
            ag = scr.availableGeometry() if scr is not None else None
            if ag is not None:
                tw, th = min(tw, ag.width()), min(th, ag.height())
        except Exception:  # noqa: BLE001
            pass
        self.set_size(tw, th)

    def _layout_children(self):
        """画布铺满；工具条**几乎占满整行**（§8.133 用户："标题栏可占据整行，现在拖拽歌词窗口的
        位置太少了"——条本身是可拖动区，越宽越好拖）。

        §8.143（用户："不能从歌词窗口的上边调整大小"）：工具条四周**让出 `_EDGE_MARGIN`**。

        原来它铺在 `(0, 0, 宽, 44)`、又被 `raise_()` 顶在最上层 → 把窗口的**整个上边缘**
        （连同左上/右上角、以及上段的左右边缘）全盖住了。而本窗的边缘缩放是**靠画布**接到
        按下事件后调 `QWindow.startSystemResize()` —— 基类那套"矩形框预览"缩放早在 §8.131
        就被 `_hit_edge()` 屏蔽成 `_HIT_NONE` 了。画布收不到那些按下，事件就落到基类的
        "工具条 = 可拖拽区"分支上，变成**拖窗**，于是**上边永远缩不动**（用户报的就是这个）。

        让出 6px 之后，那圈边框仍归画布：**四条边、四个角**都能缩；工具条只是宽度少了
        2×6px（620 → 608，肉眼看不出来）、高度仍是 `_BAR_H`，按钮位置不变。

        §8.158：竖排时整条**贴右边缘、占满整列**（同一条理由 —— 条是拖拽区，竖排就该占满纵轴），
        横排不变。两处都顺手把"最小尺寸"按当前方向对齐（`_sync_min_size`）。
        """
        self.canvas.setGeometry(self.rect())
        self._sync_min_size()
        self.bar.set_vertical(bool(self.canvas.vertical))       # §8.158：竖排时工具条整条竖过来
        m = _EDGE_MARGIN
        if self.canvas.vertical:
            self.bar.setGeometry(max(m, self.width() - m - _BAR_W_V), m,
                                 _BAR_W_V, max(1, self.height() - 2 * m))
        else:
            self.bar.setGeometry(m, m, max(1, self.width() - 2 * m), _BAR_H)
        self.bar.raise_()

    def paintEvent(self, event):
        """未锁定时给一层**很淡**的深色圆角底 —— 既是"这块能拖"的提示，也让白字在
        任何壁纸上都读得清；锁定后完全透明（洛雪 `&.lock #main{background:transparent}`）。"""
        if self._locked:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 52))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 8, 8)
        p.end()

    def enterEvent(self, event):
        self._hover = True
        self._sync_bar()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self._sync_bar()
        super().leaveEvent(event)

    def _sync_bar(self):
        show = self._hover and not self._locked
        if show != self.bar.isVisible():
            self.bar.setVisible(show)
        if show:
            self.bar.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.canvas.mark_dirty()          # 尺寸变了 → 换行/换列的行数、行高都要重算（竖排看高度）
        self._layout_children()
        self._save.start()
        self.canvas._start_scroll(animate=False)

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.isVisible():
            self._save.start()

    def _emit_geometry(self):
        try:
            self.geometry_changed.emit(self.current_geometry())
        except Exception:  # noqa: BLE001
            pass

    def showEvent(self, event):
        super().showEvent(event)
        self._layout_children()
        # 穿透必须**在窗口有 HWND 之后**再设一次（构建期 winId 可能还是 0）
        _native.set_click_through(self, self._locked)
        if self._style.get("topmost", True):
            self._apply_topmost(True)

    def closeEvent(self, event):
        """关窗 = 只隐藏、**不销毁**（开关再打开时复用同一个窗口，省一次建窗/唤醒）。

        所以 `ignore()` 掉：让对象活着，由主程序在"关闭桌面歌词"时调 `close_lyric()`。
        """
        event.ignore()
        self.close_lyric()
        self.closed.emit()


def _screen_for(name):
    """§8.147：按屏名取 `QScreen`；`""`（主屏）或找不到都回退到主屏。"""
    try:
        for s in QApplication.screens():
            if s.name() == name:
                return s
    except Exception:  # noqa: BLE001
        pass
    return QApplication.primaryScreen()


def _clamp_rect(x, y, w, h, screen=None, mins=None) -> QRect:
    """把矩形夹进**目标那块屏**的可用区（逻辑坐标）。

    §8.147：`screen` 传了就夹进它 —— "输出到哪块屏"是**显式设置**，不能被"鼠标现在在哪块屏"
    覆盖；不传就按矩形中点 `screenAt` 判（自由拖动时跟着鼠标走，老行为）。
    §8.158：`mins` 传了就拿它当尺寸下限（调用方给的是"**当前方向下**"的最小尺寸 ——
    横排看宽、竖排看高，见 `DesktopLyricWindow._mins()`）；不传退回历史下限 `_MIN_W/_MIN_H`。
    """
    scr = screen
    if scr is None:
        scr = QApplication.screenAt(QPoint(int(x) + int(w) // 2, int(y) + int(h) // 2))
    if scr is None:
        scr = QApplication.primaryScreen()
    ag = scr.availableGeometry() if scr is not None else QRect(0, 0, 1280, 720)
    min_w, min_h = (mins if mins else (_MIN_W, _MIN_H))
    w = max(int(min_w), min(int(w), ag.width()))
    h = max(int(min_h), min(int(h), ag.height()))
    x = max(ag.left(), min(int(x), ag.right() - w + 1))
    y = max(ag.top(), min(int(y), ag.bottom() - h + 1))
    return QRect(x, y, w, h)
