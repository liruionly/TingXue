# -*- coding: utf-8 -*-
"""自定义列表数据层探针（2.0 M3）。

守这些事：
  ① 新建/重名拒绝/改名/删除/排序；
  ② 在线 + 本地混合条目、按身份键去重（Windows 路径大小写不敏感）；
  ③ 落盘 → 清内存 → 重读，内容与顺序完全一致；
  ④ 坏文件当空、绝不抛；
  ⑤ `item_from_online / item_from_local` 的字段口径。

运行：
    & "$env:LOCALAPPDATA\\Programs\\Python\\Python313\\python.exe" tests\\_probe_custom_lists.py
"""
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir(ROOT)

import config                                    # noqa: E402
from core import custom_lists as cl              # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  PASS  " if cond else "  FAIL  ") + msg, flush=True)


_tmp = tempfile.mkdtemp(prefix="mp_clists_")
config.AV_PERSIST_DIR = _tmp
cl.reset_cache()

print("=" * 78)
print("2.0 M3：自定义列表数据层")
print("=" * 78)

print("\n[A] 新建 / 改名 / 删除", flush=True)
ck(cl.lists() == [], "A1. 初始为空")
lid = cl.create("我的混合歌单")
ck(bool(lid), f"A2. 新建成功（id={lid}）")
ck(cl.create("我的混合歌单") == "", "A3. 重名拒绝")
ck(cl.create("   ") == "", "A4. 空名拒绝")
ck(cl.rename(lid, "周杰伦精选"), "A5. 改名成功")
ck(cl.get(lid)["name"] == "周杰伦精选", "A6. 名字已更新")
lid2 = cl.create("第二列表")
ck(cl.rename(lid2, "周杰伦精选") is False, "A7. 改成已存在的名字 → 拒绝")
ck(len(cl.lists()) == 2, f"A8. 两个列表（{len(cl.lists())}）")

print("\n[B] 混合条目 / 去重", flush=True)
on1 = cl.item_from_online({"id": "abc", "name": "晴天", "artist": "周杰伦",
                           "album": "叶惠美", "duration": 269000,
                           "cover": "http://x/1.jpg"}, platform="kg")
lo1 = cl.item_from_local(r"C:\Music\七里香.flac", duration=299)
ck(on1["kind"] == "online" and on1["platform"] == "kg",
   f"B1. 在线条目形状：{ {k: on1[k] for k in ('kind', 'platform', 'id')} }")
ck(lo1["kind"] == "local" and lo1["name"] == "七里香.flac",
   f"B2. 本地条目形状：{lo1['name']!r}")
added, skipped = cl.add_items(lid, [on1, lo1])
ck((added, skipped) == (2, 0), f"B3. 加入 2 条（added={added}, skipped={skipped}）")
added, skipped = cl.add_items(lid, [on1, lo1])
ck((added, skipped) == (0, 2), f"B4. 重复加入全部跳过（{added}/{skipped}）")
lo1_upper = cl.item_from_local(r"C:\MUSIC\七里香.flac")
added, skipped = cl.add_items(lid, [lo1_upper])
ck(added == 0 and skipped == 1, "B5. 本地路径大小写不同仍算同一条")
ck(cl.item_key({"kind": "local", "path": r"C:\MUSIC\七里香.flac"})
   == cl.item_key(lo1), "B6. 身份键归一化（normcase）")
ck(cl.item_key({"kind": "online", "platform": "KG", "id": "abc"}) == "o:kg:abc",
   "B7. 在线键 = `o:平台:id`（平台小写）")
ck(cl.item_key({"kind": "weird"}) == "" and cl.item_key({}) == "",
   "B8. 非法条目键为空")

print("\n[C] 落盘 / 重读", flush=True)
_saved = cl.get(lid)
cl.reset_cache()                                  # 丢掉内存副本，强制重读文件
_re = cl.get(lid)
ck(_re == _saved, "C1. 清内存后重读，内容完全一致")
ck([i["kind"] for i in _re["items"]] == ["online", "local"],
   f"C2. 顺序保持（{[i['kind'] for i in _re['items']]}）")
_p = os.path.join(_tmp, "custom_lists.json")
ck(os.path.isfile(_p), f"C3. 文件已落盘（{os.path.basename(_p)}）")

print("\n[D] 增删 / 排序", flush=True)
on2 = cl.item_from_online({"id": "def", "name": "夜曲"}, platform="wy")
on3 = cl.item_from_online({"id": "ghi", "name": "稻香"}, platform="tx")
cl.add_items(lid, [on2, on3])
ck(len(cl.get(lid)["items"]) == 4, "D1. 加两条 → 共 4 条")
ck(cl.move_item(lid, 3, 0) is True, "D2. 第 3 条移到最前")
ck(cl.get(lid)["items"][0]["name"] == "稻香",
   f"D3. 顺序已变：{[i['name'] for i in cl.get(lid)['items']]}")
ck(cl.remove_at(lid, [0, 2]) == 2, "D4. 批量删 2 条")
ck(len(cl.get(lid)["items"]) == 2, "D5. 剩 2 条")
ck(cl.move_list(0, 1) is True, "D6. 列表顺序下移")
ck(cl.lists()[1]["id"] == lid, "D7. 列表顺序已变")

print("\n[D2] 批量拖拽排序", flush=True)
lid4 = cl.create("拖拽列表")
cl.add_items(lid4, [cl.item_from_online({"id": n, "name": n}, "kg")
                    for n in ("a", "b", "c")])
ck(cl.move_items(lid4, [0], 2) is True, "D8. 单条下移")
ck([i["name"] for i in cl.get(lid4)["items"]] == ["b", "c", "a"],
   f"D9. 顺序 = b,c,a（{[i['name'] for i in cl.get(lid4)['items']]}）")
ck(cl.move_items(lid4, [0, 2], 0) is True, "D10. 多条一起拖到最前")
ck([i["name"] for i in cl.get(lid4)["items"]] == ["b", "a", "c"],
   f"D11. 顺序 = b,a,c（{[i['name'] for i in cl.get(lid4)['items']]}）")
ck(cl.move_items(lid4, [1], 1) is False, "D12. 原地放回 → 不写盘")

print("\n[E] 异常", flush=True)
ck(cl.delete(lid2) is True and cl.get(lid2) is None, "E1. 删除列表")
with open(_p, "w", encoding="utf-8") as f:
    f.write("{ 这不是 JSON")
cl.reset_cache()
# AUD-007：保存时轮转 .bak —— 主文件损坏应优先从备份恢复，而不是直接清空
ck(len(cl.lists()) > 0, "E2a. 主文件损坏时从 .bak 恢复")
with open(_p + ".bak", "w", encoding="utf-8") as f:
    f.write("{ 这也不是 JSON")
cl.reset_cache()
ck(cl.lists() == [], "E2b. 主备都坏 → 空，不抛异常")
lid3 = cl.create("坏文件之后")
ck(bool(lid3), "E3. 坏文件后仍能新建（自愈）")
json.loads(open(_p, encoding="utf-8").read())
ck(True, "E4. 写出的仍是合法 JSON")

print("\n" + "=" * 78)
print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
if FAIL:
    for _m in FAIL:
        print("  ✗ " + _m)
print("=" * 78)
shutil.rmtree(_tmp, ignore_errors=True)
sys.exit(1 if FAIL else 0)
