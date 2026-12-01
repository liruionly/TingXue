# -*- coding: utf-8 -*-
r"""§2026-11-09 搜索联想（"关联搜索"）：直连各平台官方的建议词接口。

## 为什么要补
之前搜索框的下拉只是**本地搜索历史**（`QCompleter` + `MatchStartsWith`）：
输入"爱情"只能看到自己以前搜过的、且以"爱情"开头的词。洛雪的下拉则是
**联网取平台的热门联想词**，所以输入两个字就能带出完整歌名/歌手组合。

## 各平台接口（均实测可用，不需要签名/加密）

| 平台 | 接口 | 取值 |
|---|---|---|
| 酷狗 | `searchtip.kugou.com/getSearchTip?MusicTipCount=10&keyword=…` | `data[0].RecordDatas[].HintInfo` |
| 酷我 | `tips.kuwo.cn/t.s?corp=kuwo&newver=3&…&w=…` | `WORDITEMS[].RELWORD` |
| 腾讯 | `c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg?…&key=…` | `data.song.itemlist[]`，拼 `name - singer` |
| 网易云 | `music.163.com/api/search/suggest/web?s=…` | `result.songs[]`，拼 `name - 歌手` |

洛雪源码里 wy/kg/tx 的 tipSearch 在 index.js 中被注释掉了（端点会失效），
只有酷我在用；这里四家都留了**失败即返回空**的兜底，不会影响任何主流程。

## 约束
* **不抛错**：网络/解析异常一律吞掉返回 `[]`。
* **短超时**：联想是"边打字边弹"的路径，宁可这次不弹也不能拖住输入。
* **去重**：同一平台内按首次出现顺序去重，最多 `limit` 条。
"""
import json
import re
import urllib.parse
import urllib.request

TIMEOUT_S = 3.5
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_REFERER = {
    "kg": "https://www.kugou.com/",
    "kw": "http://www.kuwo.cn/",
    "tx": "https://y.qq.com/portal/player.html",
    "wy": "https://music.163.com/",
}
_TAG_RE = re.compile(r"</?em>", re.I)


def _get_json(url, platform):
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": _UA,
            "Referer": _REFERER.get(platform, ""),
            "Accept": "application/json,text/plain,*/*",
        })
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            raw = r.read()
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None


def _clean(s) -> str:
    """去掉接口返回里的 `<em>` 高亮标签与多余空白。"""
    return re.sub(r"\s+", " ", _TAG_RE.sub("", str(s or ""))).strip()


def _kg(keyword, limit):
    url = ("https://searchtip.kugou.com/getSearchTip?MusicTipCount=%d&keyword=%s"
           % (max(limit, 10), urllib.parse.quote(keyword)))
    j = _get_json(url, "kg") or {}
    out = []
    for block in (j.get("data") or []):
        for it in (block.get("RecordDatas") or []):
            out.append(it.get("HintInfo"))
    return out


def _kw(keyword, limit):
    url = ("https://tips.kuwo.cn/t.s?corp=kuwo&newver=3&p2p=1&notrace=0&c=mbox"
           "&w=%s&encoding=utf8&rformat=json" % urllib.parse.quote(keyword))
    j = _get_json(url, "kw") or {}
    return [it.get("RELWORD") for it in (j.get("WORDITEMS") or [])]


def _tx(keyword, limit):
    url = ("https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg?is_xml=0&format=json"
           "&key=%s&loginUin=0&hostUin=0&inCharset=utf8&outCharset=utf-8"
           "&notice=0&platform=yqq&needNewCode=0" % urllib.parse.quote(keyword))
    j = _get_json(url, "tx") or {}
    songs = ((j.get("data") or {}).get("song") or {}).get("itemlist") or []
    out = []
    for it in songs:
        name, singer = _clean(it.get("name")), _clean(it.get("singer"))
        out.append(f"{name} - {singer}" if singer else name)
    return out


def _wy(keyword, limit):
    url = ("https://music.163.com/api/search/suggest/web?s=%s"
           % urllib.parse.quote(keyword))
    j = _get_json(url, "wy") or {}
    out = []
    for it in (((j.get("result") or {}).get("songs")) or []):
        name = _clean(it.get("name"))
        artists = "/".join([_clean(a.get("name")) for a in (it.get("artists") or [])
                            if a and a.get("name")])
        out.append(f"{name} - {artists}" if artists else name)
    return out


_FETCHERS = {"kg": _kg, "kw": _kw, "tx": _tx, "wy": _wy}


def suggest(platform, keyword, limit=8) -> list:
    """取某个平台的联想词；任何失败都返回 `[]`（调用方据此回退到搜索历史）。"""
    kw = str(keyword or "").strip()
    if not kw:
        return []
    fn = _FETCHERS.get(str(platform or "").lower())
    if fn is None:
        fn = _kg
    try:
        items = fn(kw, max(1, int(limit)))
    except Exception:  # noqa: BLE001
        return []
    out, seen = [], set()
    for x in items:
        s = _clean(x)
        if not s:
            continue
        k = s.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
        if len(out) >= limit:
            break
    return out
