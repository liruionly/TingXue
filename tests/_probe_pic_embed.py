# -*- coding: utf-8 -*-
r"""验证 §2026-09-21 封面链路：平台原生封面 + 同名 .jpg + 嵌入音频标签。

用法： "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" tests\_probe_pic_embed.py
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # §8.197：由脚本自身位置推导（仓库搬盘/搬目录都不用改）
for p in (ROOT, os.path.join(ROOT, "core"), os.path.join(ROOT, "ui")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.chdir(ROOT)

from core import lx_bridge as lb          # noqa: E402
from core import pic_embed as pe          # noqa: E402

PASS, FAIL = [], []


def ck(cond, msg, extra=""):
    (PASS if cond else FAIL).append(msg if cond else f"{msg}  {extra}".rstrip())
    print(("  PASS  " if cond else "  FAIL  ") + msg
          + ("" if cond or not extra else f"  [{extra}]"), flush=True)


print("=" * 88)
print("封面链路：平台原生 + jpg + 嵌入")
print("=" * 88)
ck(pe.available(), "E0. mutagen 可用（可嵌入音频标签）")

# ---- 1) 腾讯：搜索结果应带 cover（albummid 拼出）----
print("\n[1] 腾讯：搜索结果自带 cover", flush=True)
tx_cover = ""
songs = None
try:
    data = lb._http_get("/search", {"platform": "tx", "q": "笑纳", "limit": 3}, timeout=15)
    songs = data.get("songs") if isinstance(data, dict) else None
except Exception as e:  # noqa: BLE001
    print("      [搜索异常]", str(e)[:90], flush=True)
if songs:
    tx_cover = songs[0].get("cover") or ""
    ck(tx_cover.startswith("https://y.gtimg.cn/"),
       f"T1. 腾讯搜索结果带 cover：{tx_cover[:70]}")
else:
    print("      [note] 腾讯搜索空返回（服务时段性）", flush=True)

# ---- 2) 取封面 URL：带 cover 直用；不带 cover 走平台原生 ----
print("\n[2] fetch_pic（平台原生优先）", flush=True)
p_tx = lb.fetch_pic(platform="tx", id="003qfpF43lRtew",
                    album_id="003qfpF43lRtew", cover=tx_cover or None)
ck(p_tx.get("url", "").startswith("http"),
   f"P1. 腾讯封面：{p_tx.get('url', '')[:70]}（via {p_tx.get('viaSource')}）")

p_wy = lb.fetch_pic(platform="wy", id="2137661995", name="笑纳")
wy_url = p_wy.get("url", "")
ck(wy_url.startswith("http") and "music.126.net" in wy_url,
   f"P2. 网易封面（详情接口）：{wy_url[:70]}（via {p_wy.get('viaSource')}）")

# ---- 3) 取字节 → 直接嵌入音频（**不落盘 .jpg**）----
print("\n[3] 嵌入音频（不落盘 jpg）", flush=True)
tmp = tempfile.mkdtemp(prefix="mp_pie_")
src_mp3 = os.path.join(ROOT, "download", "music", "笑纳 - 花僮.mp3")
audio = os.path.join(tmp, "测试歌 - 测试歌手.mp3")
if os.path.isfile(src_mp3):
    shutil.copyfile(src_mp3, audio)
else:
    with open(audio, "wb") as f:
        f.write(b"\0" * 4096)
    print("      [note] 无样本 mp3，用空文件（只验证嵌入不报错）", flush=True)

data = lb.fetch_pic_bytes(wy_url or p_tx.get("url", ""))
ck(bool(data) and len(data) > 500, f"F1. 封面字节取回 {len(data) if data else 0} 字节")

before = os.path.getsize(audio)
ok_embed = pe.embed_cover_bytes(audio, data)
after = os.path.getsize(audio)
print(f"      音频大小：{before} → {after}（嵌入{'改变' if before != after else '未改变'}）",
      flush=True)
ck(ok_embed, "F2. embed_cover_bytes 返回成功")

# 用 mutagen 独立复核：APIC 真的进去了
try:
    from mutagen.id3 import ID3
    tags = ID3(audio)
    apics = tags.getall("APIC")
    ck(len(apics) > 0 and len(apics[0].data) > 500,
       f"F3. mutagen 复核：文件内 APIC 封面 {len(apics)} 个、"
       f"{len(apics[0].data) if apics else 0} 字节、mime={apics[0].mime if apics else '?'}")
except Exception as e:  # noqa: BLE001
    ck(False, "F3. mutagen 复核失败", str(e)[:80])

# 关键：目录里不该多出同名 jpg/png
extra_imgs = [n for n in os.listdir(tmp)
              if os.path.splitext(n)[1].lower() in (".jpg", ".jpeg", ".png")]
ck(not extra_imgs, "F4. **没有落盘同名 .jpg**（用户：'jpg 不用留'）", str(extra_imgs))

# ---- 4) FLAC 嵌入 ----
src_flac = os.path.join(ROOT, "download", "music", "护花使者 - 李克勤.flac")
if os.path.isfile(src_flac) and data:
    flac = os.path.join(tmp, "测试.flac")
    shutil.copyfile(src_flac, flac)
    ok_f = pe.embed_cover_bytes(flac, data)
    try:
        from mutagen.flac import FLAC
        f = FLAC(flac)
        ck(ok_f and len(f.pictures) > 0,
           f"F5. FLAC 嵌入：pictures={len(f.pictures)}、"
           f"{len(f.pictures[0].data) if f.pictures else 0} 字节")
    except Exception as e:  # noqa: BLE001
        ck(False, "F5. FLAC 复核失败", str(e)[:80])
else:
    print("      [skip] 无 FLAC 样本", flush=True)

print()
print("=" * 88)
print(f"结果：PASS {len(PASS)} / 共 {len(PASS) + len(FAIL)}")
for f_ in FAIL:
    print("  ✗ " + f_)
print("=" * 88)
sys.stdout.flush()
os._exit(0 if not FAIL else 1)
