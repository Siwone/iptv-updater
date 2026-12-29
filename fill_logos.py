#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补齐 m3u 引用但缺失的台标：低并发 + 双源互补 + 文件名变体"""
import os, re, time, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE = os.path.dirname(os.path.abspath(__file__))
LOGO_DIR = os.path.join(BASE, "logos")
M3U = os.path.join(BASE, "iptv-auto.m3u")

SOURCES = [
    ("https://tb.zbds.top/logo/{}.png", "tb"),
    ("https://livecdn.zbds.org/logo/{}.png", "livecdn"),
]


def candidates(fn):
    """生成候选台标名"""
    stem = fn[:-4]  # 去 .png
    cands = [stem]
    # CCTV-1 -> CCTV1, CCTV-5+ -> CCTV5+
    if stem.startswith("CCTV-"):
        cands.append(stem.replace("CCTV-", "CCTV"))
    # 特殊映射
    cands += {
        "TVBS-Asia": ["TVBS亚洲"],
        "东森美洲卫视": ["東森美洲"],
    }.get(stem, [])
    # 去空格/特殊符号
    cands.append(re.sub(r'[^\w\u4e00-\u9fff-]', '', stem))
    # 去重保序
    seen, out = set(), []
    for c in cands:
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def fetch_one(fn):
    path = os.path.join(LOGO_DIR, fn)
    if os.path.exists(path) and os.path.getsize(path) > 3000:
        return fn, "已有", 0
    for name in candidates(fn):
        for tpl, tag in SOURCES:
            url = tpl.format(urllib.parse.quote(name))
            for attempt in range(2):
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        data = r.read()
                    if len(data) > 3000 and data[:8] == bytes.fromhex("89504e470d0a1a0a"):
                        with open(path, "wb") as f:
                            f.write(data)
                        return fn, f"{tag}/{name} ({len(data)//1024}KB)", 0
                except Exception:
                    if attempt == 0:
                        time.sleep(1)
    return fn, "失败", 0


def main():
    os.makedirs(LOGO_DIR, exist_ok=True)
    m3u = open(M3U, encoding="utf-8").read()
    urls = set(re.findall(r'tvg-logo="([^"]+)"', m3u))
    needed = sorted({urllib.parse.unquote(u.split("/")[-1]) for u in urls})
    missing = [fn for fn in needed if not (os.path.exists(os.path.join(LOGO_DIR, fn))
               and os.path.getsize(os.path.join(LOGO_DIR, fn)) > 3000)]
    print(f"需补 {len(missing)}/{len(needed)} 个台标", flush=True)

    ok, fail = 0, []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(fetch_one, fn): fn for fn in missing}
        for fut in as_completed(futs):
            fn, info, _ = fut.result()
            if info == "失败":
                fail.append(fn)
                print(f"  ✗ {fn}", flush=True)
            else:
                ok += 1
                print(f"  ✓ {fn} <- {info}", flush=True)
            time.sleep(0.2)  # 轻微限速，避免触发源站封锁
    print(f"\n补齐完成：{ok}/{len(missing)}，仍缺 {len(fail)}", flush=True)
    if fail:
        print("仍缺：" + " / ".join(fail), flush=True)


if __name__ == "__main__":
    main()
