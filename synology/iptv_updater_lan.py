#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPTV 自动更新脚本 v17-LAN（群晖局域网部署版）
- 央视 CCTV-1~15 + 5+/16/17：逐台主源清单（首选+备用，首选失效自动按序测备用）
- 省级卫视 + 凤凰 + 其他：精选源清单（运行时自测保底）
- 测活保底：失效自动切备源 / 保留旧源
- 台标本地化：logos 目录，缺失自动补（tb.zbds.top）
- 写 m3u + bump DataVersion 刷新 Emby
- 路径全部支持环境变量覆盖，方便手动部署到任意机器：
    IPTV_M3U_DIR   m3u/台标目录（默认脚本同目录 config/m3u）
    EMBY_HOST      Emby 地址（默认 127.0.0.1）
    EMBY_PORT      Emby 端口（默认 8096）
    EMBY_API_KEY   Emby API key（默认从 authentication.db 读管理员 token）
    M3U_HTTP_PORT  台标 HTTP 服务端口（默认 8097）

v17 更新记录（2026-12-29）：
- 老 NAS 失联九天，重建脚本并全面换源
- CCTV-1/2/3/4/6/7/8/9/13/15/17、吉林卫视、凤凰资讯换新实测源
- 凤凰电影/东森美洲无新源，保留旧 URL（运行时自测）
- 注意：部分源从特定网络不可达是常态，脚本每轮自测，失效自动保底
"""
import os, re, sys, time, socket, json, threading, subprocess
import urllib.request, urllib.error, urllib.parse
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

# ---------------- 配置（环境变量可覆盖） ----------------
M3U_DIR = os.environ.get("IPTV_M3U_DIR", os.path.dirname(os.path.abspath(__file__)))
OUTPUT_M3U = os.path.join(M3U_DIR, "iptv-auto.m3u")
M3U_HTTP_PORT = int(os.environ.get("M3U_HTTP_PORT", "8097"))
EMBY_HOST = os.environ.get("EMBY_HOST", "127.0.0.1")
EMBY_PORT = int(os.environ.get("EMBY_PORT", "8096"))
EMBY_API_KEY = os.environ.get("EMBY_API_KEY", "")
TEST_TIMEOUT = 8
TEST_WORKERS = 16
LOG_FILE = os.path.join(M3U_DIR, "iptv-updater.log")
LOGO_DIR = os.path.join(M3U_DIR, "logos")
LOGO_BASE = "https://tb.zbds.top/logo"
GITHUB_RAW_BASE = "https://raw.githubusercontent.com/Siwone/iptv-updater/main"
LOGO_HTTP_BASE = os.environ.get("IPTV_LOGO_BASE", "http://127.0.0.1:8097/logos")
PUSH_GITHUB = os.environ.get("IPTV_PUSH_GITHUB", "0") == "1"

CCTV_NAMES = {
    1: "CCTV-1 综合", 2: "CCTV-2 财经", 3: "CCTV-3 综艺", 4: "CCTV-4 中文国际",
    5: "CCTV-5 体育", 6: "CCTV-6 电影", 7: "CCTV-7 国防军事", 8: "CCTV-8 电视剧",
    9: "CCTV-9 纪录", 10: "CCTV-10 科教", 11: "CCTV-11 戏曲", 12: "CCTV-12 社会与法",
    13: "CCTV-13 新闻", 14: "CCTV-14 少儿", 15: "CCTV-15 音乐",
}

# 央视主源（2026-12-29 全面刷新：每台 [首选, 备用...]，首选失效自动按序测备用）
# 来源：ANOKO1122/iptv-zb-zy + zilong7728/Collect-IPTV，本机直连实测
PRIMARY_URLS = {
    1:  ["http://218.104.239.114:9901/tsfile/live/0019_2.m3u8?key=txiptv&playlive=1&authid=0",
         "http://122.136.195.178:8085/hls/10/index.m3u8",
         "http://113.90.154.189:9901/tsfile/live/0001_1.m3u8?key=txiptv&playlive=1&authid=0"],
    2:  ["http://173.208.212.130:8181/720p/cctv2.m3u8",
         "http://113.90.154.189:9901/tsfile/live/0002_1.m3u8?key=txiptv&playlive=1&authid=0"],
    3:  ["http://173.208.234.146/live/cctv3.m3u8",
         "http://113.90.154.189:9901/tsfile/live/0003_1.m3u8?key=txiptv&playlive=1&authid=0"],
    4:  ["http://122.136.195.178:8085/hls/4/index.m3u8",
         "http://221.7.175.154:8445/tsfile/live/1003_1.m3u8?key=txiptv&playlive=1&authid=0"],
    5:  ["http://124.165.251.82:85/tsfile/live/0005_1.m3u8?key=txiptv&playlive=1&authid=0",
         "http://58.54.146.106:85/tsfile/live/0005_1.m3u8?key=txiptv&playlive=1&authid=0",
         "http://113.90.154.189:9901/tsfile/live/0005_1.m3u8?key=txiptv&playlive=1&authid=0"],
    6:  ["http://122.136.195.178:8085/hls/6/index.m3u8",
         "http://221.7.175.154:8445/tsfile/live/1004_1.m3u8?key=txiptv&playlive=1&authid=0"],
    7:  ["http://113.26.251.182:8009/hls/7/index.m3u8",
         "http://113.90.154.189:9901/tsfile/live/0007_1.m3u8?key=txiptv&playlive=1&authid=0"],
    8:  ["http://121.57.88.206:898/hls/8/index.m3u8",
         "http://113.90.154.189:9901/tsfile/live/0008_1.m3u8?key=txiptv&playlive=1&authid=0"],
    9:  ["http://120.40.39.246:352/newlive/live/hls/10/live.m3u8",
         "http://58.56.162.102:4466/newlive/live/hls/10/live.m3u8"],
    10: ["http://58.54.146.106:85/tsfile/live/0010_1.m3u8?key=txiptv&playlive=1&authid=0",
         "http://113.90.154.189:9901/tsfile/live/0010_1.m3u8?key=txiptv&playlive=1&authid=0"],
    11: ["http://58.54.146.106:85/tsfile/live/0011_1.m3u8?key=txiptv&playlive=1&authid=0",
         "http://113.90.154.189:9901/tsfile/live/0011_1.m3u8?key=txiptv&playlive=1&authid=0"],
    12: ["http://58.54.146.106:85/tsfile/live/0012_1.m3u8?key=txiptv&playlive=1&authid=0",
         "http://113.90.154.189:9901/tsfile/live/0012_1.m3u8?key=txiptv&playlive=1&authid=0"],
    13: ["http://63.141.230.178:82/gslb/zbdq5.m3u8?id=cctv13hd",
         "http://58.56.162.102:4466/newlive/live/hls/14/live.m3u8"],
    14: ["http://58.54.146.106:85/tsfile/live/0014_1.m3u8?key=txiptv&playlive=1&authid=0",
         "http://104.152.209.49:8181/720p/cctv14.m3u8"],
    15: ["http://58.54.146.106:85/tsfile/live/0015_1.m3u8?key=txiptv&playlive=1&authid=0",
         "http://63.141.230.178:82/gslb/zbdq5.m3u8?id=cctv15hd",
         "http://58.56.162.102:4466/newlive/live/hls/16/live.m3u8"],
}

# 卫视 + 凤凰 + 其他：精选源（运行时自测，失效保底旧源）
# 格式: name -> (url, tvg_name, group, 分辨率)
WS_CHANNELS = {
    "东南卫视": ("http://live.zohi.tv/video/s10001-fztv-3/index.m3u8", "东南卫视", "卫视", "1920x1080"),
    "东方卫视": ("http://bp-resource-dfl.bestv.cn/155/3/video.m3u8", "东方卫视", "卫视", "1920x1080"),
    "东方卫视4K": ("https://bp-resource-dfl.bestv.cn/148/3/video.m3u8", "东方卫视4K", "卫视", "1920x1080"),
    "人间卫视": ("https://5ddce30eb4b55.streamlock.net/bltvhd/bltv1/chunklist_w511254805.m3u8", "人间卫视", "卫视", "1280x720"),
    "内蒙古卫视": ("http://play1-qk.nmtv.cn/live/1769652018126032.m3u8", "内蒙古卫视", "卫视", "1920x1080"),
    "吉林卫视": ("http://120.76.248.139/live/bfgd/4200000122.m3u8", "吉林卫视", "卫视", "1920x1080"),
    "山西卫视": ("http://119.39.9.8:9901/tsfile/live/0118_1.m3u8", "山西卫视", "卫视", "1920x1080"),
    "山东卫视": ("http://120.76.248.139/live/bfgd/4200000099.m3u8", "山东卫视", "卫视", "1920x1080"),
    "延边卫视": ("http://l.cztvcloud.com/channels/lantian/SXxinchang2/720p.m3u8#", "延边卫视", "卫视", "1920x1080"),
    "新疆卫视": ("http://218.84.12.186:8001/hls/main/playlist.m3u8?zxinjd;http://218.84.12.186:8001/hls/main/playlist.m3u8zxinjd", "新疆卫视", "卫视", "1920x1080"),
    "江西卫视": ("http://112.27.5.218:9901/tsfile/live/faacts/0138_1.m3u8?key=txiptv&playlive=1&authid=0", "江西卫视", "卫视", "1920x1080"),
    "浙江卫视": ("https://ali-m-l.cztv.com/channels/lantian/channel001/1080p.m3u8?", "浙江卫视", "卫视", "1920x1080"),
    "湖南卫视": ("https://ali-m-l.cztv.com/channels/lantian/channel001/1080p.m3u8", "湖南卫视", "卫视", "1920x1080"),
    "甘肃卫视": ("http://218.13.170.98:9901/tsfile/live/0141_1.m3u8", "甘肃卫视", "卫视", "1920x1080"),
    # 补充省级卫视（zilong 仓库，120.76.248.139 批量源）
    "北京卫视": ("http://120.76.248.139/live/bfgd/4200000083.m3u8", "北京卫视", "卫视", "1920x1080"),
    "河北卫视": ("http://120.76.248.139/live/bfgd/4200000108.m3u8", "河北卫视", "卫视", "1920x1080"),
    "湖北卫视": ("http://120.76.248.139/live/bfgd/4200000102.m3u8", "湖北卫视", "卫视", "1920x1080"),
    "广东卫视": ("http://120.76.248.139/live/bfgd/4200000092.m3u8", "广东卫视", "卫视", "1920x1080"),
    "广西卫视": ("http://120.76.248.139/live/bfgd/4200000116.m3u8", "广西卫视", "卫视", "1920x1080"),
    "海南卫视": ("http://120.76.248.139/live/bfgd/4200000473.m3u8", "海南卫视", "卫视", "1920x1080"),
    "四川卫视": ("https://piccpndks.v.kcdnvip.com/audio/sichuan_2/index.m3u8", "四川卫视", "卫视", "1920x1080"),
    "云南卫视": ("http://120.76.248.139/live/bfgd/4200000482.m3u8", "云南卫视", "卫视", "1920x1080"),
    "西藏卫视": ("http://120.76.248.139/live/bfgd/4200000121.m3u8", "西藏卫视", "卫视", "1920x1080"),
    "陕西卫视": ("http://stream.snrtv.com/sxbc-star-jqHJ45.m3u8", "陕西卫视", "卫视", "1920x1080"),
    "青海卫视": ("http://120.76.248.139/live/bfgd/4200000111.m3u8", "青海卫视", "卫视", "1920x1080"),
    "宁夏卫视": ("http://120.76.248.139/live/bfgd/4200000118.m3u8", "宁夏卫视", "卫视", "1920x1080"),
    # 补充省级卫视（Gitee 仓库 112.92.129.95:9898）
    "天津卫视": ("http://112.92.129.95:9898/hls/43/index.m3u8", "天津卫视", "卫视", "1920x1080"),
    "辽宁卫视": ("http://112.92.129.95:9898/hls/37/index.m3u8", "辽宁卫视", "卫视", "1920x1080"),
    "上海卫视": ("http://112.92.129.95:9898/hls/42/index.m3u8", "上海卫视", "卫视", "1920x1080"),
    "安徽卫视": ("http://112.92.129.95:9898/hls/39/index.m3u8", "安徽卫视", "卫视", "1920x1080"),
    "福建卫视": ("http://112.92.129.95:9898/hls/44/index.m3u8", "福建卫视", "卫视", "1920x1080"),
    "贵州卫视": ("http://112.92.129.95:9898/hls/45/index.m3u8", "贵州卫视", "卫视", "1920x1080"),
    "苏州4K": ("https://tylive.kan0512.com/norecord/csztv4k_4k.m3u8", "苏州4K", "卫视", "3840x2160"),
    "苏州新闻综合": ("https://live-auth.51kandianshi.com/szgd/csztv1.m3u8", "苏州新闻综合", "卫视", "1920x1080"),
    "苏州文化生活": ("https://live-auth.51kandianshi.com/szgd/csztv3.m3u8", "苏州文化生活", "卫视", "1280x720"),
    "黑龙江卫视": ("https://idclive.hljtv.com:4430/live/hljws_own.m3u8", "黑龙江卫视", "卫视", "未知"),
    # 央视补充台
    "CCTV-5+": ("http://173.208.234.146/live/cctv5p.m3u8", "CCTV-5+", "央视", "1280x720"),
    "CCTV-16": ("http://122.136.195.178:8085/hls/16/index.m3u8", "CCTV-16", "央视", "1920x1080"),
    "CCTV-17": ("http://113.195.172.192:1808/hls/42/index.m3u8", "CCTV-17", "央视", "1920x1080"),
    "CGTN": ("http://english-livetx.cgtn.com/hls/yypdyyctzb_hd.m3u8", "CGTN", "央视", "1280x720"),
    # 港澳台
    "TVBS-Asia": ("http://38.64.72.148/hls/modn/list/4005/playlist.m3u8", "TVBS-Asia", "港澳台", "1920x1080"),
    "东森美洲卫视": ("http://221.7.175.154:8445/tsfile/live/1030_1.m3u8?key=txiptv", "东森美洲卫视", "港澳台", "1920x1080"),
    "凤凰资讯": ("http://120.198.95.220:9901/tsfile/live/1036_1.m3u8?key=txiptv", "凤凰资讯", "港澳台", "1920x1080"),
    "凤凰电影": ("http://221.7.175.154:8445/tsfile/live/1022_1.m3u8?key=txiptv", "凤凰电影", "港澳台", "1920x1080"),
    "凤凰中文": ("http://120.237.39.10:9901/tsfile/live/1037_1.m3u8?key=txiptv&playlive=1&down=1", "凤凰中文", "港澳台", "1920x1080"),
    # 凤凰香港原为 FLV（Emby 不支持），无 m3u8 替代故移除
    # 其他
    "星空卫视": ("http://116.77.33.98:44330/tsfile/live/1012_1.m3u8?key=txiptv&playlive=0&authid=0", "星空卫视", "其他", "1920x1080"),
    "环球电视": ("http://utv1.hqtvzb.com:9999/hls/world.m3u8", "环球电视", "其他", "1280x720"),
    "大立电视台": ("http://www.dalitv.com.tw:4568/live/dali/index.m3u8", "大立电视台", "台湾", "1280x720"),
}


def log(msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def fetch_url(url, timeout=TEST_TIMEOUT, retries=1):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode(resp.headers.get_content_charset() or "utf-8", errors="replace")
    except Exception as e:
        if retries > 0:
            time.sleep(2)
            return fetch_url(url, timeout, retries - 1)
        return None


def test_stream(url, timeout=TEST_TIMEOUT):
    """TCP + HTTP 测活，返回 (alive, reason, ttfb)"""
    # 硬性拒收 FLV：Emby LiveTV 不认，测活通也播不了
    if urllib.parse.urlparse(url).path.lower().endswith(".flv"):
        return False, "FLV禁用", 999.0
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if not host:
            return False, "无host", 999.0
        box = [None]
        def _r():
            try:
                box[0] = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
            except Exception:
                box[0] = None
        t = threading.Thread(target=_r, daemon=True)
        t.start()
        t.join(timeout=timeout)
        if box[0] is None:
            return False, "DNS超时", 999.0
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.close()
    except Exception as e:
        return False, "TCP:" + type(e).__name__, 999.0
    try:
        _p = urllib.parse.urlparse(url)
        _safe = "/:?=&%#"
        _enc = _p.scheme + "://" + _p.netloc + urllib.parse.quote(_p.path, safe=_safe) + \
               (("?" + urllib.parse.quote(_p.query, safe=_safe)) if _p.query else "") + \
               (("#" + urllib.parse.quote(_p.fragment, safe=_safe)) if _p.fragment else "")
        t0 = time.time()
        req = urllib.request.Request(_enc, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Range": "bytes=0-2047"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ttfb = time.time() - t0
            code = resp.status
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if code not in (200, 206, 302):
                return False, f"HTTP {code}", ttfb
            if ctype and any(x in ctype for x in ("text/html", "application/json")):
                # 某些源标 text/html 但内容是有效 m3u8（如 120.76.248.139）
                head = resp.read(16)
                if head.startswith(b"#EXTM3U"):
                    return True, f"OK-m3u8({ttfb:.2f}s)", ttfb
                return False, "伪源", ttfb
            return True, f"OK({ttfb:.2f}s)", ttfb
    except urllib.error.HTTPError as e:
        if e.code in (401, 302):
            return True, f"重定向({e.code})", 999.0
        return False, f"HTTP {e.code}", 999.0
    except Exception as e:
        return False, type(e).__name__, 999.0


def _is_png(data):
    return len(data) > 3000 and data[:8] == bytes.fromhex("89504e470d0a1a0a")


def _download_one_logo(name, path, url):
    """下载单个台标，返回 (name, success)"""
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = resp.read()
            if _is_png(data):
                with open(path, "wb") as f:
                    f.write(data)
                return name, True
        except Exception:
            if attempt < 2:
                time.sleep(2)
    return name, False


def ensure_logos():
    """确保台标存在，缺失自动补（并行下载）"""
    os.makedirs(LOGO_DIR, exist_ok=True)
    needed = [f"CCTV-{i}" for i in range(1, 16)] + list(WS_CHANNELS.keys())
    
    # 先统计已存在的
    existing = set()
    tasks = []
    for name in needed:
        path = os.path.join(LOGO_DIR, re.sub(r'[^\w\u4e00-\u9fff-]', '_', name) + ".png")
        if os.path.exists(path) and _is_png(open(path, "rb").read()):
            existing.add(name)
            continue
        logo_name = name.replace("CCTV-", "CCTV") if name.startswith("CCTV-") else name
        logo_map = {
            "TVBS-Asia": "TVBS亚洲", "东森美洲卫视": "東森美洲",
            "上海卫视": "上海东方卫视", "东方卫视4K": "东方卫视",
        }
        logo_name = logo_map.get(name, logo_name)
        url = f"{LOGO_BASE}/{urllib.parse.quote(logo_name)}.png"
        tasks.append((name, path, url))
    
    log(f"  台标已存在: {len(existing)}/{len(needed)}，需下载: {len(tasks)}")
    
    # 并行下载
    got = len(existing)
    if tasks:
        with ThreadPoolExecutor(max_workers=TEST_WORKERS) as ex:
            futs = {ex.submit(_download_one_logo, n, p, u): n for n, p, u in tasks}
            for fut in as_completed(futs):
                name, success = fut.result()
                if success:
                    got += 1
                    path = os.path.join(LOGO_DIR, re.sub(r'[^\w\u4e00-\u9fff-]', '_', name) + ".png")
                    size = os.path.getsize(path) // 1024 if os.path.exists(path) else 0
                    log(f"  台标 {name} 已补 ({size}KB)")
                else:
                    log(f"  台标 {name} 补失败")
    log(f"  台标就绪: {got}/{len(needed)}")


def generate_m3u(cctv, ws):
    # 台标 URL 带日期版本号，避免 Emby 缓存旧图/坏图
    v = "?v=" + datetime.now().strftime("%Y%m%d")
    lines = ["#EXTM3U"]
    for num in sorted(cctv.keys()):
        name = CCTV_NAMES[num]
        url = cctv[num]
        logo = f"{LOGO_HTTP_BASE}/CCTV-{num}.png{v}"
        lines.append(f'#EXTINF:-1 tvg-name="CCTV-{num}" tvg-logo="{logo}" group-title="央视",{name}')
        lines.append(url)
    for name in sorted(ws.keys()):
        url, tvg, group, res = ws[name]
        logo_name = re.sub(r'[^\w\u4e00-\u9fff-]', '_', name)
        logo = f"{LOGO_HTTP_BASE}/{urllib.parse.quote(logo_name + '.png')}{v}"
        lines.append(f'#EXTINF:-1 tvg-name="{tvg}" tvg-logo="{logo}" group-title="{group}",{name}')
        lines.append(url)
    return "\n".join(lines) + "\n"


def get_emby_api_key():
    import sqlite3
    try:
        con = sqlite3.connect(os.environ.get("EMBY_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "data", "authentication.db")))
        rows = con.execute("SELECT AccessToken FROM Tokens_2 WHERE UserId=1 ORDER BY RowId DESC LIMIT 1").fetchall()
        con.close()
        if rows:
            return rows[0][0]
    except Exception:
        pass
    return None


def push_to_github(message):
    """把变化文件推送到 GitHub raw 地址"""
    import subprocess
    repo = os.path.dirname(os.path.abspath(__file__))
    try:
        r = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=repo, capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            log("  不在 git 仓库目录，跳过 push（请在 Siwone/iptv-updater 仓库目录运行）")
            return False
        subprocess.run(["git", "add", "-A"], cwd=repo, capture_output=True, timeout=30)
        subprocess.run(["git", "commit", "-m", message], cwd=repo, capture_output=True, timeout=30)
        subprocess.run(["git", "push"], cwd=repo, capture_output=True, timeout=60)
        return True
    except Exception as e:
        log(f"  git push 失败: {e}")
        return False


def bump_tuner_dataversion(api_key):
    try:
        with urllib.request.urlopen(urllib.request.Request(
                f"http://{EMBY_HOST}:{EMBY_PORT}/emby/LiveTv/TunerHosts", method="GET",
                headers={"X-Emby-Token": api_key}), timeout=10) as resp:
            hosts = json.loads(resp.read().decode())
        for h in hosts:
            hid = h.get("Id")
            if not hid:
                continue
            try:
                with urllib.request.urlopen(urllib.request.Request(
                        f"http://{EMBY_HOST}:{EMBY_PORT}/emby/LiveTv/TunerHosts/{hid}?api_key={api_key}",
                        method="POST"), timeout=10) as resp:
                    pass
            except Exception:
                pass
        return True
    except Exception as e:
        log(f"  TunerHosts 读取失败: {e}")
        return False


def atomic_write(filepath, content):
    tmp = filepath + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, filepath)


def main():
    log("========== IPTV 自动更新 v17-LAN 开始 ==========")

    # --- 央视：首选失效自动按序测备用 ---
    cctv_final = {}
    dead_cctv = []

    def _test_cctv_channel(n, urls):
        best = None
        for u in urls:
            ok, reason, ttfb = test_stream(u)
            if ok and (best is None or ttfb < best[2]):
                best = (u, reason, ttfb)
        return best

    with ThreadPoolExecutor(max_workers=TEST_WORKERS) as ex:
        futs = {ex.submit(_test_cctv_channel, n, PRIMARY_URLS[n]): n for n in PRIMARY_URLS}
        for fut in as_completed(futs):
            n = futs[fut]
            best = fut.result()
            if best:
                cctv_final[n] = best[0]
            else:
                dead_cctv.append(n)
    log(f"央视主源: {15-len(dead_cctv)}/15 存活")
    if dead_cctv:
        log(f"!! 警告: 央视 {len(dead_cctv)} 台首选+备用全失效: {dead_cctv}")

    # --- 卫视+凤凰：测活保底 ---
    ws_final = {}
    with ThreadPoolExecutor(max_workers=TEST_WORKERS) as ex:
        futs = {ex.submit(test_stream, v[0]): name for name, v in WS_CHANNELS.items()}
        for fut in as_completed(futs):
            name = futs[fut]
            ok, reason, ttfb = fut.result()
            if ok:
                ws_final[name] = WS_CHANNELS[name]
            else:
                log(f"  {name} 失效({reason})，保留旧源")
    log(f"卫视+凤凰: {len(ws_final)}/{len(WS_CHANNELS)} 存活")

    # 失效的保留旧 URL
    try:
        lines = open(OUTPUT_M3U, encoding="utf-8").read().splitlines()
        old_urls = {}
        for i, l in enumerate(lines):
            if l.startswith("#EXTINF") and i+1 < len(lines):
                nm = l.split(",")[-1].strip()
                old_urls[nm] = lines[i+1].strip()
        for n in dead_cctv:
            key = f"CCTV-{n}"
            for nm, u in old_urls.items():
                if key in nm:
                    cctv_final[n] = u
                    break
        for name in WS_CHANNELS:
            if name not in ws_final and name in old_urls:
                url, tvg, group, res = WS_CHANNELS[name]
                ws_final[name] = (old_urls[name], tvg, group, res)
    except Exception as e:
        log(f"  旧源保底读取失败: {e}")

    ensure_logos()
    if PUSH_GITHUB:
        push_to_github("更新台标")

    m3u_content = generate_m3u(cctv_final, ws_final)
    atomic_write(OUTPUT_M3U, m3u_content)
    log(f"m3u 已写入: 央视 {len(cctv_final)} + 卫视/凤凰 {len(ws_final)} = {len(cctv_final)+len(ws_final)} 频道")

    if PUSH_GITHUB:
        push_to_github(f"更新 m3u ({len(cctv_final)+len(ws_final)} 频道)")

    api_key = EMBY_API_KEY or get_emby_api_key()
    if api_key:
        bump_tuner_dataversion(api_key)
    else:
        log("  无 Emby API key，跳过 DataVersion bump（Emby 在远端，需配 EMBY_HOST + EMBY_API_KEY）")

    log(f"========== 更新完成，共 {len(cctv_final)+len(ws_final)} 频道 ==========")


if __name__ == "__main__":
    main()
