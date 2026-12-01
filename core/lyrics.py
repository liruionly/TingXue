# -*- coding: utf-8 -*-
r"""歌词：LRC 解析 + 找词（供信息区显示）。

为什么单独一个模块：解析要能被单元测试直接覆盖，而"去哪儿找歌词"有好几条路径
（本地同名 .lrc / 在线缓存反查），把它们从 UI 里拆出来才好测。

支持的 LRC 形态（都是实机音源产出过的）：
    [00:12.34]歌词              ← 标准
    [00:12.340]歌词             ← 毫秒三位
    [00:12]歌词                 ← 无小数
    [00:12:34]歌词              ← 冒号分隔百分秒（部分老歌词）
    [01:02:03.45]歌词           ← 洛雪原始酷狗形态（`[00:MM:SS.xx]`）
    [00:12.34][00:15.00]同一句   ← 一句多时间戳（副歌复用）
    [ar:歌手] / [ti:标题]        ← 元信息，忽略
    纯文本（无时间戳）            ← 整体忽略（对逐行显示没用）

编码：优先 UTF-8（含 BOM）→ GB18030。洛雪默认写 UTF-8 带 BOM，但用户手工放的
歌词可能是 GBK，两种都要能读。
"""
import base64
import bisect
import os
import re

# 只抓「一对方括号里全是数字与 : . 分隔符」的部分，具体含义交给 `_to_ms` 判位数。
# 这样 mm:ss / mm:ss.xx / mm:ss:xx / hh:mm:ss.xx 四种形态一个正则全覆盖。
_TIME_RE = re.compile(r"\[(\d{1,3}(?:[:.]\d{1,3}){1,3})\]")
_SPLIT_RE = re.compile(r"[:.]")

# §8.141：洛雪**逐字歌词**（增强 LRC）的落盘载体。
# 形态：`[mm:ss.mmm]<起始ms,时长ms,0>字<起始ms,时长ms,0>字…`（洛雪 `lyricUtils/kg.js`）。
# 它自带时间标签，直接混进 .lrc 会被**任何** LRC 解析器（含本项目 `parse_lrc`）当成正经
# 歌词行，解析出 `<0,100,0>字` 这种垃圾。所以落盘时 base64 成**一行** `[wx:<b64>]`
# （不带时间标签 → 标准播放器当元信息忽略），读回时再解回来。
_WX_LINE_RE = re.compile(r"^\[wx:([A-Za-z0-9+/=]*)\]$")
_LX_GROUP_RE = re.compile(r"<(\d+),(\d+)(?:,-?\d+)?>([^<]*)")
_LX_TAG_RE = re.compile(r"<\d+,\d+(?:,-?\d+)?>")     # 只匹配标签本身（不吞后面的歌词）
# 标准增强 LRC 的行内逐字时间戳：`<00:12.345>字`（腾讯等源直接给这种格式）。
# 与洛雪 `[wx:]` 里的 `<起始ms,时长ms,0>` 是两套：一个是**绝对时间**，一个是**行内偏移**。
_WORD_ABS_RE = re.compile(r"<(\d{1,3}(?:[:.]\d{1,3}){1,3})>")

MAX_LYRIC_BYTES = 4 * 1024 * 1024      # 防止误选到一个巨大文件把界面卡住


def encode_lxlyric(raw) -> str:
    """洛雪逐字歌词（增强 LRC）→ 一行 `[wx:<base64>]`；空则返回空串。"""
    raw = (raw or "").strip()
    if not raw:
        return ""
    b64 = base64.b64encode(raw.encode("utf-8")).decode("ascii")
    return f"[wx:{b64}]"


def decode_lxlyric(text) -> str:
    """从 .lrc 文本里取回逐字歌词**原文**（没有 `[wx:]` 行就返回空串）。"""
    for raw in (text or "").splitlines():
        m = _WX_LINE_RE.match(raw.strip())
        if m:
            try:
                return base64.b64decode(m.group(1)).decode("utf-8")
            except Exception:  # noqa: BLE001
                return ""
    return ""


def _strip_word_stamps(text) -> str:
    """去掉行内逐字时间戳：`<mm:ss.xxx>` 与 `<起始,时长>` 两种都认。

    只认时间样子的标签，不碰歌词里的 `<3` 之类；`<0,100>` 这种相对标签
    理论上只该出现在 `[wx:]` 载体里，但源里直接混进来时也一并剥掉。
    """
    text = _WORD_ABS_RE.sub("", text or "")
    text = _LX_TAG_RE.sub("", text)
    return text.strip()


def _parse_abs_segs(content, line_ms):
    """标准增强 LRC（`<mm:ss.xxx>字`）→ 相对本句的 `(起始ms, 时长ms, 文本)`。

    这种格式的第一个字常常**不写**行内标签（直接用行首 `[mm:ss]`），所以先把第一个
    标签前的内容当作起始 0ms 的片段；最后一段没有下一个标签，用前面的中位时长兜底。
    """
    marks = list(_WORD_ABS_RE.finditer(content or ""))
    if not marks:
        return [], ""
    raw = []
    lead = (content or "")[:marks[0].start()]
    if lead:
        raw.append([0, 0, lead])
    for i, m in enumerate(marks):
        start_abs = _to_ms(m.group(1))
        if start_abs < 0:
            continue
        end = marks[i + 1].start() if i + 1 < len(marks) else len(content)
        text = content[m.end():end]
        if not text:
            continue
        raw.append([max(0, start_abs - line_ms), 0, text])
    if not raw:
        return [], ""
    # 去掉首尾空白片段，保证 full 与 `parse_lrc` 里的 content **完全一致**
    while raw and not raw[0][2].strip():
        raw.pop(0)
    if raw:
        raw[0][2] = raw[0][2].lstrip()
    while raw and not raw[-1][2].strip():
        raw.pop()
    if not raw:
        return [], ""
    raw[-1][2] = raw[-1][2].rstrip()
    gaps = []
    for i in range(len(raw) - 1):
        d = raw[i + 1][0] - raw[i][0]
        if d > 0:
            gaps.append(d)
        raw[i][1] = d if d > 0 else 300
    gaps.sort()
    tail = gaps[len(gaps) // 2] if gaps else 300
    raw[-1][1] = max(1, min(2000, tail))
    full = "".join(item[2] for item in raw)
    return [(int(s), max(1, int(d)), t) for s, d, t in raw], full


def parse_lxlyric(raw) -> list:
    """逐字歌词 → `[(毫秒, 整句文本, [(起始ms, 时长ms, 该段文字), …]), …]`。

    同时支持两种源：
      · 洛雪 `[wx:]` 载体：`<起始ms,时长ms,0>字`（相对本句起点，酷狗 KRC / 腾讯 QRC）；
      · 标准增强 LRC：`<mm:ss.xxx>字`（绝对时间，腾讯等源直接给）。
    分两处返回"整句文本"是为了**对齐**：调用方按 `(毫秒, 文本)` 才能确认这段逐字数据
    确实属于当前这句（同一时间戳可能既有主歌词又有翻译）。

    ⚠ 返回的"起始ms"统一是**相对本句起点**的行内偏移，`chars_frac` 按这条口径算。
    """
    out = []
    for rawline in (raw or "").splitlines():
        line = rawline.strip()
        if not line:
            continue
        stamps = list(_TIME_RE.finditer(line))
        if stamps:
            ms = _to_ms(stamps[-1].group(1))
            content = line[stamps[-1].end():]
        else:
            # 兼容"只有行内 <mm:ss.xxx>、没有方括号行时间"的增强 LRC
            first = _WORD_ABS_RE.search(line)
            if not first:
                continue
            ms = _to_ms(first.group(1))
            content = line
        if ms < 0:
            continue
        rel = [(int(s), int(d), seg)
               for s, d, seg in _LX_GROUP_RE.findall(content)]
        if rel:
            segs = rel
            full = "".join(seg for _s, _d, seg in segs).strip()
        else:
            segs, full = _parse_abs_segs(content, ms)
        if not segs or not full:
            continue
        out.append((ms, full, segs))
    out.sort(key=lambda kv: kv[0])
    return out


def has_word_lyric(text) -> bool:
    """文本里是否有**真逐字**时间数据（供候选列表打标签）。

    两种都算：`[wx:]` 载体（酷狗 KRC 等）与行内 `<mm:ss.xxx>`（标准增强 LRC）。
    """
    text = text or ""
    raw = decode_lxlyric(text)
    if raw:
        try:
            if parse_lxlyric(raw):
                return True
        except Exception:  # noqa: BLE001
            pass
    return bool(_WORD_ABS_RE.search(text))


def _frac_ms(frac: str) -> int:
    """小数部分 → 毫秒。按**位数**判倍率：'3'→300ms、'34'→340ms、'345'→345ms。"""
    if not frac:
        return 0
    try:
        n = int(frac)
    except Exception:  # noqa: BLE001
        return 0
    return {1: n * 100, 2: n * 10, 3: n}.get(len(frac), n)


def _to_ms(inner: str) -> int:
    """时间标签内部文本 → 毫秒。

    按段数判形态（这是各家 LRC 的实际约定）：
        2 段  mm:ss              → 3 段  mm:ss.小数
        4 段  hh:mm:ss.小数
    """
    parts = _SPLIT_RE.split(inner)
    try:
        nums = [int(p) for p in parts]
    except Exception:  # noqa: BLE001
        return -1
    if len(nums) == 2:
        mm, ss = nums
        return mm * 60000 + ss * 1000
    if len(nums) == 3:
        mm, ss = nums[0], nums[1]
        return mm * 60000 + ss * 1000 + _frac_ms(parts[2])
    if len(nums) >= 4:
        hh, mm, ss = nums[0], nums[1], nums[2]
        return hh * 3600000 + mm * 60000 + ss * 1000 + _frac_ms(parts[3])
    return -1


def parse_lrc(text) -> list:
    """LRC 文本 → [ (毫秒, 歌词) ]，按时间升序；无时间戳/空行直接丢弃。

    同一行有多个时间标签时，每个标签都产出一条（内容相同）；
    相邻的完全重复项（同时间同内容）会合并，避免界面在同一时刻来回跳。
    """
    out = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        stamps = list(_TIME_RE.finditer(line))
        if not stamps:
            continue
        # 内容 = 最后一个时间标签之后的部分（前面的标签只是时间）。
        # 腾讯等源会给"每字前面一个 <mm:ss.xxx>"的增强 LRC —— 显示时必须去掉，
        # 否则主界面/桌面歌词会把整串时间标签当歌词画出来（2026-11-30 用户截图）。
        content = _strip_word_stamps(line[stamps[-1].end():])
        if not content:
            continue
        for m in stamps:
            ms = _to_ms(m.group(1))
            if ms >= 0:
                out.append((ms, content))
    out.sort(key=lambda kv: kv[0])
    # 合并"同时间 + 同内容"的重复项
    dedup = []
    for ms, txt in out:
        if dedup and dedup[-1][0] == ms and dedup[-1][1] == txt:
            continue
        dedup.append((ms, txt))
    return dedup


def parse_lrc_ex(text) -> tuple:
    """`parse_lrc` + **逐字时间戳**：→ `(lines, chars)`。

    `lines` 与 `parse_lrc(text)` **完全一致**（`[wx:]` 那行不含时间标签，`parse_lrc` 本来就
    会跳过它，所以不需要预处理）；`chars` 见 `parse_lxlyric`（没有逐字数据时是空列表）。
    单独开一个函数而不是改 `parse_lrc` 的返回，是为了不动既有那一堆调用方。
    2026-11-30：主歌词里直接带 `<mm:ss.xxx>` 的增强 LRC（腾讯等源）也能取出逐字，
    不再只认 `[wx:]` 载体；前者作为兜底，后者（酷狗 KRC）优先。
    """
    chars = parse_lxlyric(decode_lxlyric(text))
    if not chars:
        chars = parse_lxlyric(text)
    return parse_lrc(text), chars


def read_text(path) -> str:
    """读歌词文件文本；UTF-8（含 BOM）优先，失败退 GB18030。读不到返回空串。"""
    if not path or not os.path.isfile(path):
        return ""
    try:
        if os.path.getsize(path) > MAX_LYRIC_BYTES:
            return ""
    except Exception:  # noqa: BLE001
        return ""
    for enc in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except (UnicodeDecodeError, UnicodeError):
            continue
        except Exception:  # noqa: BLE001
            return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:  # noqa: BLE001
        return ""


def lrc_path_for(audio_path) -> str:
    """与音频同名的 .lrc 路径（改扩展名，与洛雪/下载链路同一规则）"""
    base = os.path.splitext(audio_path or "")[0]
    return base + ".lrc" if base else ""


# ================== §8.149 "当前句唱到几成"（逐字 / 估算）—— 两个窗口共用 ==================
# 主窗那条单行字幕（`LyricLabel`）和桌面歌词窗（`_LyricCanvas`）都要算这个 0~1 的进度，
# 而且**口径必须一致**（否则同一个字在两边填到不同位置）。所以数学放这儿，两边只管画。
EST_LINE_MS = 4000                    # 没有下一句时，最后一句按这个跨度估（只影响收尾速度）
# 过门（有时间戳没文字的占位行）会把"下一句"推到 20 多秒之后，直接用那个远点当结束点会
# 让本句以蜗牛速度填（§8.146 用户报的 bug）。所以给估算跨度**封顶**（算法是用户提的）：
#     上限 = 全曲"每字时长中位数" × 本句字数 × EST_SPAN_RATIO
EST_SPAN_RATIO = 1.1                  # 封顶系数（用户建议 1.1）
EST_PC_MIN = 150.0                    # 每字时长中位数的下限（毫秒）—— 防极端歌单
EST_PC_MAX = 1200.0                   # 上限
EST_SPAN_MIN = 2000.0                 # 封顶值自身的兜底下限（短句别被压太狠）


# §8.186 行首"角色标记"：男：/女：/合：/合唱： 等不是歌词内容，而是**演唱角色提示**
# （谁在唱这一句）。它们不该占卡拉OK的时间 —— 只按真正的歌词字数计时，标记本身"开场即算已唱"。
# 于是整行的进度 `frac` 一开始就等于 `前缀字数 / 整行字数`（绘制侧按整行字符切宽度，天然对得上，
# 两个窗口共用同一个 frac，也就不用各改一套绘制）。
_ROLE_WORD = r"合唱|齐唱|对唱|男声|女声|男|女|合"
_ROLE_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"\s*[（(【\[]\s*(?:" + _ROLE_WORD + r")\s*[）)】\]]"       # （男） (合) 【女】 [男]
    r"|"
    r"\s*(?:" + _ROLE_WORD + r")\s*[:：]"                       # 男： 女: 合唱：
    r")\s*"
)


def role_prefix_len(text) -> int:
    """行首"角色标记"的字符数（没有则 0）。这些字符**不计入**卡拉OK计时（§8.186）。

    只在**行首**认，且标记后面必须紧跟冒号或收尾括号 —— "合上眼睛"里的"合"、
    "男儿当自强"里的"男"后面不是冒号/括号，都不会被误判。覆盖全/半角冒号与
    中英文/方头括号。标记与紧跟其后的空白一起算进前缀（这段时间也不计时）。
    """
    m = _ROLE_PREFIX_RE.match(text or "")
    return len(m.group(0)) if m else 0


def chars_frac(segs, pos_ms, skip=0):
    """**真逐字**：按"已唱了多少个字 / 总字数"算进度 0~1；没有逐字段返回 None。

    返回的是"字数进度"而不是"时间进度" —— 因为上色是按**字符**切的，两者口径一致，
    填充边界才会落在**字**上（真卡拉 OK）；按时间算会漂到半个字中间。

    `segs` = `[(起始ms, 时长ms, 该段文字), …]`（来自 `.lrc` 末尾的 `[wx:]`，见 `parse_lxlyric`）。
    `pos_ms` = **相对本句起点**的毫秒（逐字时间戳就是这么存的：酷狗 KRC / 腾讯 QRC 给的都是
    行内偏移）。`skip` = 行首"角色前缀"的字符数（§8.186，`role_prefix_len`）—— 这 `skip` 个字
    **不计时**，从本句一开始就算"已唱"，时间全留给后面的歌词。
    """
    if not segs:
        return None
    try:
        lens = [max(1, len(seg)) for _s, _d, seg in segs]
        total = float(sum(lens)) or 1.0
        left = max(0, int(skip))                # 还要从最前面跳过多少字符（角色前缀）
        done = float(min(left, int(total)))     # 前缀：开场即算已唱
        for (s, d, seg), n in zip(segs, lens):
            if left > 0:                        # 本段（的一部分）属于角色前缀 → 不参与计时
                take = min(left, n)
                left -= take
                n -= take
                if n <= 0:
                    continue
            n = float(n)
            if pos_ms < s:                                    # 还没唱到这一段
                return done / total
            if d <= 0 or pos_ms >= s + d:                      # 整段已唱完
                done += n
                continue
            return min(1.0, (done + n * (pos_ms - s) / float(d)) / total)   # 正在唱这一段
        return 1.0
    except Exception:  # noqa: BLE001
        return None


def per_char_ms(lines) -> float:
    """全曲"每个字大概唱多久"（毫秒，**中位数**）—— 估算跨度的封顶基准。

    · 取**所有句子**的 `跨度 / 字数` 的中位数：中位数对个别异常跨度不敏感 —— 夹了过门的
      那几句跨度被撑到 20 多秒，但只是少数，拉不动中位数；换成"前一句"会**递归失真**
      （前一句自己可能正是被撑大的那句）。
    · 两端夹一下（`EST_PC_MIN/MAX`），防止整首都很极端的歌算出离谱值。
    """
    try:
        n = len(lines or [])
    except Exception:  # noqa: BLE001
        return 0.0
    vals = []
    for i in range(n):
        k = len(lines[i][1] or "")
        if k <= 0:
            continue
        t0 = lines[i][0]
        t1 = lines[i + 1][0] if i + 1 < n else t0 + EST_LINE_MS
        if t1 > t0:
            vals.append((t1 - t0) / float(k))
    if not vals:
        return 0.0
    vals.sort()
    return max(EST_PC_MIN, min(EST_PC_MAX, vals[len(vals) // 2]))


def est_span(lines, i, pc=None) -> float:
    """估算第 `i` 句"唱到什么时候"（跨度，毫秒）—— **封顶**版。

    没夹过门时就是"下一句起点 − 本句起点"；夹了过门时下一句离得很远，就封顶到
    `每字时长中位数 × 本句字数 × EST_SPAN_RATIO` —— 于是那一句几秒内填满、剩下的时间
    保持全绿，而不是以蜗牛速度爬 20 多秒。算不出基准（`pc <= 0`）时**不封顶**。
    """
    t0 = lines[i][0]
    t1 = lines[i + 1][0] if i + 1 < len(lines) else t0 + EST_LINE_MS
    raw = float(max(1, t1 - t0))
    if pc is None:
        pc = per_char_ms(lines)
    if pc <= 0:                        # 算不出基准 → 退回老行为（宁可不动）
        return raw
    k = max(1, len(lines[i][1] or ""))
    return min(raw, max(EST_SPAN_MIN, pc * k * EST_SPAN_RATIO))


def karaoke_frac(lines, char_map, i, pos_ms, pc=None):
    """当前句进度 0~1：**优先真逐字**，没有就按"本句起点 → 下一句起点（封顶）"估算。

    `char_map` = `{(毫秒, 整句文本): [(起始ms, 时长ms, 该段文字), …]}`（没有就传空 dict）。
    `pc` = `per_char_ms(lines)`；传 None 就现算（调用方想缓存可以自己传）。

    §8.186：行首"角色标记"（男：/女：/合：…）**不计时** —— 进度从 `前缀字数 / 整行字数`
    起步（那一小段开场即算已唱），剩下的时间才按比例分给真正的歌词。
    """
    if i < 0 or i >= len(lines):
        return None
    t0 = lines[i][0]
    text = str(lines[i][1])
    skip = role_prefix_len(text)
    try:
        segs = (char_map or {}).get((int(t0), text))
    except Exception:  # noqa: BLE001
        segs = None
    real = chars_frac(segs, pos_ms - t0, skip)
    if real is not None:
        return real
    span = max(1.0, est_span(lines, i, pc))
    total = float(max(1, len(text)))
    lead = min(float(skip), total) / total                 # 前缀占比：本句一开始就已唱
    ratio = max(0.0, min(1.0, (pos_ms - t0) / span))       # 时间进度：只作用在歌词那一段
    return max(0.0, min(1.0, lead + ratio * (1.0 - lead)))


def load_file(path) -> list:
    """直接读一个 .lrc 文件并解析"""
    return parse_lrc(read_text(path))


def load_file_ex(path) -> tuple:
    """读一个 .lrc 文件 → `(lines, chars)`（含逐字时间戳，见 `parse_lrc_ex`）"""
    return parse_lrc_ex(read_text(path))


def load_for(audio_path) -> list:
    """按"与音频同名"找歌词并解析（本地文件、以及在线播放走的本地缓存文件都适用）"""
    if not audio_path:
        return []
    return load_file(lrc_path_for(audio_path))


def load_for_ex(audio_path) -> tuple:
    """`load_for` 的逐字版 → `(lines, chars)`"""
    if not audio_path:
        return [], []
    return load_file_ex(lrc_path_for(audio_path))


def _online_lyric_path(title) -> str:
    """在线流（远端直链）场景：按**曲名**在音频缓存里反查同名歌词的路径（没有 → 空串）。

    双路导入的讲究见 `load_for_online_title` 的注释 —— 这里原样保留，别改成单路导入。
    """
    if not title:
        return ""
    try:
        import lx_audio_cache as ac          # 应用内：core/ 在 sys.path
    except ImportError:                       # pragma: no cover
        from core import lx_audio_cache as ac
    try:
        return ac.lyric_for_title(title) or ""
    except Exception:  # noqa: BLE001
        return ""


def load_for_online_title(title) -> list:
    """在线流（远端直链）场景：按**曲名**在音频缓存里反查同名歌词。

    为什么需要它：在线播放第一次放的是远端直链，本地还没有对应文件，拿不到
    "同名 .lrc" 的路径；所以缓存里额外记了"曲名 → 歌词文件"（见 `lx_audio_cache`）。

    §项 P（2026-09-21）起，这份映射**在歌词一落盘时就登记**，不再等整首音频缓存完 ——
    用户反馈"在线音乐没有歌词"：原先歌词要排在几 MB 的音频下载之后（失败就永远没有），
    而歌词只有几 KB。现在起播即并行取回，配合 `OnlineMusicDialog.lyric_cached`
    通知界面刷新，播放中就能看到字幕。
    """
    lp = _online_lyric_path(title)
    return load_file(lp) if lp else []


def load_for_online_title_ex(title) -> tuple:
    """`load_for_online_title` 的逐字版 → `(lines, chars)`"""
    lp = _online_lyric_path(title)
    return load_file_ex(lp) if lp else ([], [])


def index_at(lines, pos_ms) -> int:
    """二分找出"当前应该显示第几行"：最后一个时间戳 ≤ pos_ms 的行；无则 -1。"""
    if not lines:
        return -1
    times = [ms for ms, _ in lines]
    i = bisect.bisect_right(times, int(pos_ms or 0)) - 1
    return i if i >= 0 else -1
