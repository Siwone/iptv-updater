#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPTV 源深度筛选模块（群晖局域网版）
候选源全部来自 GitHub raw，不访问任何第三方源站。

校验维度：
  1. FLV / 伪源 / HTML 拦截页拦截
  2. TS PAT/PMT 视频轨校验（拒绝纯音频黑屏）
  3. TS SDT 频道名校验（防串台）
  4. 分辨率门槛（>=720p，H.264 SPS 或 m3u8 RESOLUTION 解析）
  5. 多轮测活 + TTFB 稳定性优选
  6. 自动发现新源（GitHub 公开源池）

用法：
  python3 iptv_filter.py --mode full [--dry-run]   全量体检 + 择优替换
  python3 iptv_filter.py --mode light [--dry-run]  每日筛选替换（失效频道 + 轮换抽检）
"""
import os, re, sys, json, time, socket, argparse, threading, urllib.request, urllib.error, urllib.parse
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

M3U_DIR = os.environ.get("IPTV_M3U_DIR", "/volume1/docker/emby-happy/config/m3u")
OUTPUT_M3U = os.path.join(M3U_DIR, "iptv-auto.m3u")
REPORT_JSON = os.path.join(M3U_DIR, "iptv-health-report.json")
REPORT_TXT = os.path.join(M3U_DIR, "iptv-health-report.txt")
LOGO_HTTP_BASE = os.environ.get("IPTV_LOGO_BASE", "http://192.168.0.88:8097/logos")
EMBY_HOST = os.environ.get("EMBY_HOST", "127.0.0.1")
EMBY_PORT = int(os.environ.get("EMBY_PORT", "8096"))
EMBY_DB = os.environ.get("EMBY_DB", "/volume1/docker/emby-happy/config/data/authentication.db")

MIN_HEIGHT = int(os.environ.get("IPTV_MIN_HEIGHT", "720"))
MAX_CANDIDATES = int(os.environ.get("IPTV_MAX_CANDIDATES", "8"))
TIMEOUT = 8
WORKERS = 8

# 候选源池：全部来自 GitHub 仓库，多通道自动回退（raw / gh-proxy / jsDelivr CDN / GitHub API）
CANDIDATE_FEEDS = [
    ("own",     "Siwone",         "iptv-updater",  "main",   "iptv-auto.m3u"),
    ("zilong",  "zilong7728",     "Collect-IPTV",  "main",   "best_sorted.m3u"),
    ("anoko",   "ANOKO1122",      "iptv-zb-zy",    "main",   "output/ipv4/result.m3u"),
    ("iptvorg", "iptv-org",       "iptv",          "master", "streams/cn.m3u"),
]

VIDEO_TYPES = {0x01, 0x02, 0x10, 0x1B, 0x24, 0x6E, 0x78, 0x80, 0x81, 0x82, 0x86}
AUDIO_TYPES = {0x03, 0x04, 0x0F, 0x11, 0x12, 0x13, 0x81, 0x84, 0x87}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def fetch(url, timeout=TIMEOUT, max_bytes=None, range_hdr=None):
    p = urllib.parse.urlparse(url)
    safe = "/:?=&%#+~,;@!$'()*"
    enc = (p.scheme + "://" + p.netloc + urllib.parse.quote(p.path, safe=safe)
           + (("?" + urllib.parse.quote(p.query, safe=safe)) if p.query else "")
           + (("#" + urllib.parse.quote(p.fragment, safe=safe)) if p.fragment else ""))
    headers = {"User-Agent": UA}
    if range_hdr:
        headers["Range"] = range_hdr
    t0 = time.time()
    req = urllib.request.Request(enc, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes) if max_bytes else resp.read()
        return resp.status, (resp.headers.get("Content-Type") or "").lower(), data, time.time() - t0


def read_m3u(path):
    """返回 [(extinf_line, url, display_name, tvg_name, group, logo_url)]"""
    out = []
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except Exception:
        return out
    for i, l in enumerate(lines):
        if l.startswith("#EXTINF") and i + 1 < len(lines):
            url = lines[i + 1].strip()
            if not url or url.startswith("#"):
                continue
            def attr(k):
                m = re.search(k + r'="([^"]*)"', l)
                return m.group(1) if m else ""
            out.append((l, url, l.split(",", 1)[-1].strip(), attr("tvg-name"),
                        attr("group-title"), attr("tvg-logo")))
    return out


def norm(name):
    s = name.strip().lower()
    s = s.replace("＋", "+").replace("—", "-").replace("－", "-")
    s = re.sub(r"[\s·•._/\\()\[\]【】（）:：,，\-]", "", s)
    s = re.sub(r"(高清|标清|超清|频道|台)$", "", s)
    return s


def channel_keys(display_name, tvg_name=""):
    """为频道生成匹配键集合"""
    keys = set()
    for nm in (display_name, tvg_name):
        if not nm:
            continue
        n = norm(nm)
        if not n:
            continue
        keys.add(n)
        m = re.match(r"^cctv-?(\d{1,2})(\+?)$", n)
        if m:
            keys.add("cctv" + m.group(1) + m.group(2))
        # iptv-org 风格: "CCTV-1 综合 (1080p)" / "东方卫视 (1080p)"
        n2 = re.sub(r"\(?\d{3,4}p\)?$", "", n)
        keys.add(n2)
        if n2.endswith("hd"):
            keys.add(n2[:-2])
    return {k for k in keys if k}


def name_compatible(expected_keys, actual_name):
    """判断 SDT 频道名是否与期望频道相符"""
    if not actual_name:
        return None
    a = norm(actual_name)
    a = re.sub(r"\(?\d{3,4}p\)?$", "", a)
    if not a:
        return None
    for k in expected_keys:
        if a == k:
            return True
        # 允许 "CCTV1综合" 匹配 "cctv1"，或 "东方卫视高清" 匹配 "东方卫视"
        if k.startswith("cctv") and a.startswith(k):
            tail = a[len(k):]
            if not tail or len(tail) <= 4:
                return True
        if a.startswith(k) and len(a) - len(k) <= 2:
            return True
        if k.startswith(a) and len(k) - len(a) <= 2:
            return True
    return False


# ---------------- H.264 SPS 分辨率 ----------------
class _BR:
    def __init__(self, data):
        self.d, self.p = data, 0

    def u(self, n):
        v = 0
        for _ in range(n):
            if self.p >= len(self.d) * 8:
                raise ValueError("eof")
            v = (v << 1) | ((self.d[self.p >> 3] >> (7 - (self.p & 7))) & 1)
            self.p += 1
        return v

    def ue(self):
        z = 0
        while self.u(1) == 0:
            z += 1
            if z > 32:
                raise ValueError("bad ue")
        return (1 << z) - 1 + (self.u(z) if z else 0)


def sps_resolution(sps):
    """sps 不含起始码与 NAL header"""
    try:
        b = _BR(sps)
        prof = b.u(8)
        b.u(8); b.u(8); b.ue()
        if prof in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
            chroma = b.ue()
            if chroma == 3:
                b.u(1)
            b.ue(); b.ue(); b.u(1)
            if b.u(1):
                for i in range(8 if chroma != 3 else 12):
                    if b.ue():
                        b.ue()
        b.ue()  # log2_max_frame_num_minus4
        poc = b.ue()
        if poc == 0:
            b.ue()
        elif poc == 1:
            b.u(1); b.ue(); b.ue()
            n = b.ue()
            for _ in range(n):
                b.ue()
        b.ue()  # max_num_ref_frames
        b.u(1)  # gaps
        w = (b.ue() + 1) * 16
        h = (b.ue() + 1) * 16
        if not b.u(1):  # frame_mbs_only_flag
            h *= 2
        if 160 <= w <= 8192 and 90 <= h <= 8192:
            return f"{w}x{h}"
    except Exception:
        pass
    return ""


_CRC_TABLE = None


def _mpeg2_crc(data):
    global _CRC_TABLE
    if _CRC_TABLE is None:
        tbl = []
        for i in range(256):
            c = i << 24
            for _ in range(8):
                c = (((c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF) if (c & 0x80000000) else ((c << 1) & 0xFFFFFFFF)
            tbl.append(c)
        _CRC_TABLE = tbl
    crc = 0xFFFFFFFF
    for byte in data:
        crc = ((crc << 8) ^ _CRC_TABLE[((crc >> 24) ^ byte) & 0xFF]) & 0xFFFFFFFF
    return crc


def _sections(data, pid):
    """从 TS 数据中提取指定 PID 的 section，按 MPEG-2 CRC 校验，兼容非标准 pointer_field"""
    buf = bytearray()
    for off in range(0, len(data) - 187, 188):
        if data[off] != 0x47:
            continue
        this_pid = ((data[off + 1] & 0x1F) << 8) | data[off + 2]
        if this_pid != pid:
            continue
        afc = (data[off + 3] >> 4) & 3
        if afc in (0, 2):
            continue
        start = off + 4
        if afc in (1, 3):
            start += 1 + data[off + 4]
        if start < off + 188:
            # 保留 pointer_field 字节，直接扫描 section 起始
            buf.extend(data[start:off + 188])
    b = bytes(buf)
    i = 0
    n = len(b)
    while i + 6 < n:
        if b[i] not in (0x00, 0x02, 0x42):
            i += 1
            continue
        sec_len = ((b[i + 1] & 0x0F) << 8) | b[i + 2]
        if sec_len < 4 or sec_len > 1024:
            i += 1
            continue
        end = i + 3 + sec_len
        if end > n:
            break
        if _mpeg2_crc(b[i:end]) != 0:
            i += 1
            continue
        yield b[i], b[i + 3:end - 4]
        i = end


def parse_ts(data):
    """解析 TS 前若干包：视频轨、SDT 频道名、H.264 分辨率"""
    res = {"has_video": False, "video_types": [], "has_audio": False,
           "sdt_names": [], "resolution": ""}
    # 同步偏移
    sync = None
    for off in range(0, 188):
        if off + 376 < len(data) and data[off] == 0x47 and data[off + 188] == 0x47 and data[off + 376] == 0x47:
            sync = off
            break
    if sync is None:
        return res
    if sync:
        data = data[sync:]

    pmt_pids = []
    for tid, sec in _sections(data, 0x0000):
        if tid == 0x00 and len(sec) >= 8:
            for j in range(5, len(sec) - 3, 4):
                prog = (sec[j] << 8) | sec[j + 1]
                pid = ((sec[j + 2] & 0x1F) << 8) | sec[j + 3]
                if prog and pid != 0x1FFF:
                    pmt_pids.append(pid)
    video_pids = []
    for pid in set(pmt_pids):
        for tid, sec in _sections(data, pid):
            if tid != 0x02 or len(sec) < 9:
                continue
            pos = 9 + (((sec[7] & 0x0F) << 8) | sec[8])
            while pos + 5 <= len(sec):
                stype = sec[pos]
                epid = ((sec[pos + 1] & 0x1F) << 8) | sec[pos + 2]
                es_len = ((sec[pos + 3] & 0x0F) << 8) | sec[pos + 4]
                if stype in VIDEO_TYPES:
                    res["has_video"] = True
                    res["video_types"].append(hex(stype))
                    video_pids.append(epid)
                elif stype in AUDIO_TYPES:
                    res["has_audio"] = True
                pos += 5 + es_len

    for tid, sec in _sections(data, 0x0011):
        if tid != 0x42 or len(sec) < 11:
            continue
        pos = 8
        while pos + 5 <= len(sec):
            dloop = (((sec[pos + 3] & 0x0F) << 8) | sec[pos + 4])
            p, end = pos + 5, min(pos + 5 + dloop, len(sec))
            while p + 2 <= end:
                tag, dlen = sec[p], sec[p + 1]
                if p + 2 + dlen > end:
                    break
                if tag == 0x48 and dlen > 5:
                    plen = sec[p + 3]
                    q = p + 4 + plen
                    if q < p + 2 + dlen:
                        nlen = sec[q]
                        raw = sec[q + 1:min(q + 1 + nlen, p + 2 + dlen)]
                        for enc in ("utf-8", "gb18030"):
                            try:
                                nm = raw.decode(enc).strip()
                                if nm and nm not in res["sdt_names"]:
                                    res["sdt_names"].append(nm)
                                break
                            except Exception:
                                continue
                p += 2 + dlen
            pos = end

    if video_pids and not res["resolution"]:
        vset = set(video_pids)
        needle = b"\x00\x00\x00\x01\x67"
        for off in range(0, len(data) - 187, 188):
            if data[off] != 0x47:
                continue
            pid = ((data[off + 1] & 0x1F) << 8) | data[off + 2]
            if pid not in vset:
                continue
            afc = (data[off + 3] >> 4) & 3
            if afc in (0, 2):
                continue
            start = off + 4 + (1 + data[off + 4] if afc in (1, 3) else 0)
            payload = data[start:off + 188]
            idx = payload.find(needle)
            if idx < 0:
                idx = payload.find(b"\x00\x00\x01\x67")
                hdr = 3
            else:
                hdr = 4
            if idx >= 0 and idx + hdr + 4 < len(payload):
                r = sps_resolution(payload[idx + hdr + 1:])
                if r:
                    res["resolution"] = r
                    break
    return res


def _safe_url(url):
    url = url.strip().rstrip("#")
    p = urllib.parse.urlparse(url)
    safe = "/:?=&%#+~,;@!$'()*"
    return (p.scheme + "://" + p.netloc + urllib.parse.quote(p.path, safe=safe)
            + (("?" + urllib.parse.quote(p.query, safe=safe)) if p.query else ""))


def deep_check(url, expected_keys, src_name="", from_current=False):
    """返回深度校验结果 dict"""
    r = {"url": url, "ok": False, "reason": "", "ttfb": 999.0,
         "resolution": "", "video": False, "sdt_name": "", "sdt_match": None,
         "rounds": 0, "score": -999}
    if urllib.parse.urlparse(url).path.lower().endswith(".flv"):
        r["reason"] = "FLV禁用"
        return r
    try:
        status, ctype, data, ttfb = fetch(url, timeout=TIMEOUT, max_bytes=262144)
        r["ttfb"] = ttfb
    except urllib.error.HTTPError as e:
        r["reason"] = f"HTTP {e.code}"
        return r
    except Exception as e:
        r["reason"] = type(e).__name__
        return r
    if status not in (200, 206):
        r["reason"] = f"HTTP {status}"
        return r

    head = data[:16]
    if head.startswith(b"#EXTM3U"):
        text = data.decode("utf-8", errors="replace")
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        res_tag = ""
        variants = []
        for l in lines:
            if l.startswith("#EXT-X-STREAM-INF"):
                m = re.search(r"RESOLUTION=(\d+)x(\d+)", l)
                if m:
                    variants.append((int(m.group(1)) * int(m.group(2)), f"{m.group(1)}x{m.group(2)}"))
        seg = None
        vlist = []
        for idx, l in enumerate(lines):
            if l.startswith("#EXT-X-STREAM-INF"):
                if idx + 1 < len(lines) and not lines[idx + 1].startswith("#"):
                    m = re.search(r"RESOLUTION=(\d+)x(\d+)", l)
                    vlist.append(((int(m.group(1)) * int(m.group(2))) if m else 0,
                                  (f"{m.group(1)}x{m.group(2)}" if m else ""),
                                  urllib.parse.urljoin(url, lines[idx + 1])))
        if vlist:
            vlist.sort(reverse=True)
            _, res_tag, sub_url = vlist[0]
            r["resolution"] = res_tag
            try:
                _, _, subdata, _ = fetch(sub_url, timeout=TIMEOUT, max_bytes=65536)
                for l in subdata.decode("utf-8", errors="replace").splitlines():
                    l = l.strip()
                    if l and not l.startswith("#"):
                        seg = urllib.parse.urljoin(sub_url, l)
                        break
            except Exception:
                seg = None
        else:
            for l in lines:
                if l and not l.startswith("#"):
                    seg = urllib.parse.urljoin(url, l)
                    break
        if not seg:
            r["reason"] = "空m3u8"
            return r
        try:
            _, _, tsdata, _ = fetch(seg, timeout=TIMEOUT, max_bytes=786432, range_hdr="bytes=0-786431")
        except urllib.error.HTTPError:
            try:
                _, _, tsdata, _ = fetch(seg, timeout=TIMEOUT, max_bytes=786432)
            except Exception as e:
                r["reason"] = "分片:" + type(e).__name__
                return r
        except Exception as e:
            r["reason"] = "分片:" + type(e).__name__
            return r
    elif head[:4] == b"\x47\x40" or (len(data) > 376 and data[0] == 0x47 and data[188] == 0x47):
        tsdata = data
    elif ctype and any(x in ctype for x in ("text/html", "application/json")):
        r["reason"] = "伪源"
        return r
    else:
        tsdata = data

    ts = parse_ts(tsdata)
    r["video"] = ts["has_video"]
    if not ts["resolution"]:
        ts["resolution"] = r["resolution"]
    r["resolution"] = ts["resolution"]
    if ts["sdt_names"]:
        r["sdt_name"] = ts["sdt_names"][0]
        r["sdt_match"] = any(name_compatible(expected_keys, n) for n in ts["sdt_names"])
    if not ts["has_video"]:
        r["reason"] = "无视频轨(纯音频黑屏)"
        return r
    # 仅当 SDT 明确标注为另一个可识别频道（CCTVx / xx卫视）时判串台，避免拼音/内部代号误杀
    if r["sdt_match"] is False:
        sn = norm(r["sdt_name"])
        sn = re.sub(r"\(?\d{3,4}p\)?$", "", sn)
        clearly_other = bool(re.match(r"^cctv\d+\+?$", sn) or sn.endswith("卫视"))
        if clearly_other:
            r["reason"] = f"串台(SDT={r['sdt_name']})"
            return r
        r["sdt_match"] = None
    # 分辨率门槛（仅对已知分辨率生效）
    m = re.match(r"(\d+)x(\d+)", r["resolution"])
    h = int(m.group(2)) if m else 0
    if h and h < MIN_HEIGHT:
        r["reason"] = f"清晰度不足({r['resolution']})"
        return r

    # 多轮稳定性验证
    rounds = 1
    for _ in range(1, 3):
        try:
            t0 = time.time()
            _, _, _, _ = fetch(url, timeout=TIMEOUT, max_bytes=1024, range_hdr="bytes=0-1023")
            rounds += 1
            r["ttfb"] = min(r["ttfb"], time.time() - t0)
        except Exception:
            break
    r["rounds"] = rounds
    r["ok"] = True
    r["reason"] = "OK"

    # 候选池标注频道名与期望不符时，除非 SDT 明确印证，否则拒绝（防串台）
    if src_name and name_compatible(expected_keys, src_name) is False and r["sdt_match"] is not True:
        r["ok"] = False
        r["reason"] = f"候选名不符({src_name[:16]})"
        r["score"] = -999
        return r

    # 评分：SDT 实证优先，其次分辨率、稳定性、TTFB
    score = 100 + 25 * rounds - r["ttfb"] * 12
    if r["sdt_match"] is True:
        score += 150
    elif r["sdt_match"] is None:
        score += 10
    if h >= 1080:
        score += 45
    elif h >= 720:
        score += 25
    if from_current:
        score += 15
    r["score"] = round(score, 1)
    return r


def fetch_github_file(owner, repo, branch, path):
    """从 GitHub 读取文件，直连 raw 优先，失败自动回退官方 CDN/API"""
    import base64
    raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
    urls = [
        raw,
        "https://gh-proxy.com/" + raw,
        f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}",
    ]
    last = None
    for u in urls:
        try:
            _, _, data, _ = fetch(u, timeout=5, max_bytes=2 * 1024 * 1024)
            if data.startswith(b"#EXTM3U"):
                return data.decode("utf-8", errors="replace"), u
        except Exception as e:
            last = e
    # 最终兜底：GitHub 官方 API
    api = f"https://api.github.com/repos/{owner}/{repo}/contents/{path}?ref={branch}"
    try:
        _, _, data, _ = fetch(api, timeout=8, max_bytes=4 * 1024 * 1024)
        obj = json.loads(data.decode("utf-8"))
        return base64.b64decode(obj["content"]).decode("utf-8", errors="replace"), api
    except Exception as e:
        raise last or e


def collect_candidates():
    """从 GitHub 源池 + 当前 m3u 收集候选 URL"""
    pool = {}
    feeds = {}
    for tag, owner, repo, branch, path in CANDIDATE_FEEDS:
        try:
            text, via = fetch_github_file(owner, repo, branch, path)
            lines = text.splitlines()
            entries = []
            for i, l in enumerate(lines):
                if l.startswith("#EXTINF") and i + 1 < len(lines):
                    u = lines[i + 1].strip()
                    if not u.startswith("http"):
                        continue
                    def attr(k, s=l):
                        mm = re.search(k + r'="([^"]*)"', s)
                        return mm.group(1) if mm else ""
                    nm = l.split(",", 1)[-1].strip()
                    tv = attr("tvg-name")
                    entries.append((nm, tv, u.strip()))
                    for k in channel_keys(nm, tv):
                        pool.setdefault(k, {}).setdefault(u.strip(), (tag, nm))
            feeds[tag] = len(entries)
            log(f"  候选池 {tag}: {len(entries)} 条 (via {urllib.parse.urlparse(via).netloc})")
        except Exception as e:
            feeds[tag] = f"失败({type(e).__name__})"
            log(f"  候选池 {tag} 获取失败: {e}")
    # 当前 m3u 的 URL 也纳入
    for extinf, u, nm, tv, grp, logo in read_m3u(OUTPUT_M3U):
        pool.setdefault("__current__", {})[u] = ("current", nm)
        for k in channel_keys(nm, tv):
            pool.setdefault(k, {}).setdefault(u, ("current", nm))
    return pool, feeds


def load_emby_key():
    import sqlite3
    try:
        con = sqlite3.connect(EMBY_DB)
        row = con.execute("SELECT AccessToken FROM Tokens_2 WHERE UserId=1 ORDER BY RowId DESC LIMIT 1").fetchone()
        con.close()
        return row[0] if row else None
    except Exception:
        return None


def bump_emby():
    key = load_emby_key()
    if not key:
        return False
    try:
        req = urllib.request.Request(f"http://{EMBY_HOST}:{EMBY_PORT}/emby/LiveTv/TunerHosts",
                                     headers={"X-Emby-Token": key})
        with urllib.request.urlopen(req, timeout=10) as resp:
            hosts = json.loads(resp.read().decode())
        for h in hosts:
            try:
                # Emby 4.8：POST 完整 TunerHost 对象到集合地址才会触发重新拉取 m3u
                body = json.dumps(h).encode("utf-8")
                ureq = urllib.request.Request(
                    f"http://{EMBY_HOST}:{EMBY_PORT}/emby/LiveTv/TunerHosts?api_key={key}",
                    data=body, headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(ureq, timeout=20).close()
                log(f"  Emby 调谐器已刷新: {h.get('Url')}")
            except Exception as e:
                log(f"  Emby 调谐器刷新失败: {e}")
                return False
        return True
    except Exception as e:
        log(f"  Emby 刷新失败: {e}")
        return False


def quick_alive(url):
    try:
        _, _, _, ttfb = fetch(url, timeout=TIMEOUT, max_bytes=512, range_hdr="bytes=0-511")
        return True, ttfb
    except urllib.error.HTTPError as e:
        return e.code in (302, 401), 999.0
    except Exception:
        return False, 999.0


def atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["full", "light"], default="full")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    t_start = time.time()
    log(f"========== IPTV 源深度筛选 {args.mode} 开始 ==========")
    current = read_m3u(OUTPUT_M3U)
    log(f"当前频道数: {len(current)}")
    pool, feeds = collect_candidates()

    # 构建每个频道的候选 URL 列表
    chan_cands = {}
    for extinf, url, nm, tv, grp, logo in current:
        keys = channel_keys(nm, tv)
        cands = {}
        for k in keys:
            cands.update(pool.get(k, {}))
        cands[url] = ("current", nm)
        # 初筛：优先当前源 + 按 URL 去重，限制数量，按来源与随机分布截断
        ordered = []
        cur_tag = [t for t, n in cands.values() if t == "current"]
        for u, (tag, srcnm) in cands.items():
            if tag == "current":
                ordered.insert(0, (u, tag, srcnm))
            else:
                ordered.append((u, tag, srcnm))
        # 打散不同来源，避免全来自同一池
        by_tag = {}
        for item in ordered:
            by_tag.setdefault(item[1], []).append(item)
        mixed = []
        round_i = 0
        while len(mixed) < MAX_CANDIDATES and any(by_tag.values()):
            for tag in list(by_tag.keys()):
                if by_tag[tag] and len(mixed) < MAX_CANDIDATES:
                    mixed.append(by_tag[tag].pop(0))
            round_i += 1
            if round_i > 50:
                break
        chan_cands[nm] = (extinf, url, nm, tv, grp, logo, keys, mixed)

    # light 模式：先测当前 URL，只有失效或轮换抽检频道才做深度筛选
    to_check = []
    quick = {}
    if args.mode == "light":
        log("轻量测活：检查当前全部源...")
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futs = {ex.submit(quick_alive, info[1]): nm for nm, info in chan_cands.items()}
            for fut in as_completed(futs):
                nm = futs[fut]
                quick[nm] = fut.result()
        dead = [nm for nm, (ok, _) in quick.items() if not ok]
        # 每天轮换抽检 1/7 频道，主动发现更优源
        day_idx = datetime.now().timetuple().tm_yday % 7
        names = sorted(chan_cands.keys())
        sample = [n for i, n in enumerate(names) if i % 7 == day_idx]
        to_check = sorted(set(dead + sample))
        log(f"失效 {len(dead)} 个，轮换抽检 {len(sample)} 个，共需深度校验 {len(to_check)} 个")
    else:
        to_check = sorted(chan_cands.keys())
        log(f"全量深度校验 {len(to_check)} 个频道...")

    results = {}
    def _work(nm):
        extinf, url, dnm, tv, grp, logo, keys, mixed = chan_cands[nm]
        checks = []
        with ThreadPoolExecutor(max_workers=6) as sub:
            futs = {sub.submit(deep_check, u, keys, srcnm, tag == "current"): u
                    for u, tag, srcnm in mixed}
            for fut in as_completed(futs):
                checks.append(fut.result())
                # 当前源深度校验通过且分数最高时不必等全部，仍等待以保证完整报告
        checks.sort(key=lambda x: x["score"], reverse=True)
        return nm, checks

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(_work, nm): nm for nm in to_check}
        for fut in as_completed(futs):
            nm = futs[fut]
            try:
                _, checks = fut.result()
                results[nm] = checks
            except Exception as e:
                results[nm] = []
                log(f"  {nm} 校验异常: {e}")

    # 生成最终 m3u
    v = "?v=" + datetime.now().strftime("%Y%m%d")
    out_lines = ["#EXTM3U"]
    report = {"time": datetime.now().isoformat(timespec="seconds"), "mode": args.mode,
              "feeds": feeds, "channel_count": len(current), "checked": len(results),
              "changed": [], "failed": [], "details": {}}
    for extinf, url, nm, tv, grp, logo in current:
        keys = channel_keys(nm, tv)
        best = None
        if nm in results:
            good = [c for c in results[nm] if c["ok"]]
            if good:
                best = good[0]
        elif args.mode == "light" and quick.get(nm, (False, 999))[0]:
            best = {"url": url, "ok": True, "reason": "保留(轻量测活通过)", "score": 0,
                    "ttfb": round(quick[nm][1], 2), "resolution": "", "rounds": 0}

        chosen = best["url"] if best else url
        if chosen != url:
            report["changed"].append({"channel": nm, "from": url, "to": chosen,
                                      "reason": best["reason"], "score": best["score"]})
        if not best:
            report["failed"].append({"channel": nm, "url": url})
        report["details"][nm] = {
            "chosen": chosen,
            "chosen_reason": best["reason"] if best else "无合格候选，保留原源",
            "candidates": results.get(nm, [])[:MAX_CANDIDATES],
        }
        # 台标走本地 HTTP：优先用 tvg-name（如 CCTV-1.png），回退到频道显示名
        cands = [re.sub(r'[^\w\u4e00-\u9fff-]', '_', x) + '.png'
                 for x in (tv, nm) if x]
        if not cands:
            cands = ['logo.png']
        lg = next((c for c in cands
                   if os.path.exists(os.path.join(M3U_DIR, 'logos', c))), cands[0])
        logo_url = f"{LOGO_HTTP_BASE}/{urllib.parse.quote(lg)}{v}"
        extinf_new = re.sub(r'tvg-logo="[^"]*"', f'tvg-logo="{logo_url}"', extinf)
        out_lines.append(extinf_new)
        out_lines.append(chosen)

    # 摘要报告
    ok_cnt = len(current) - len(report["failed"])
    dead_names = {x["channel"] for x in report["failed"]}
    cctv = [c[2] for c in current if "CCTV" in c[2].upper() or "央视" in c[2]]
    ws = [c[2] for c in current if "卫视" in c[2]]
    logo_files = [x for x in os.listdir(os.path.join(M3U_DIR, "logos")) if x.endswith(".png")] \
        if os.path.isdir(os.path.join(M3U_DIR, "logos")) else []
    lines = [
        f"IPTV 源筛选报告 ({args.mode})  {report['time']}",
        f"频道总数: {len(current)} | 深度校验: {len(results)} | 合格: {ok_cnt} | 替换: {len(report['changed'])} | 无合格源: {len(report['failed'])}",
        f"央视存活: {len(cctv) - sum(n in dead_names for n in cctv)}/{len(cctv)} | "
        f"卫视存活: {len(ws) - sum(n in dead_names for n in ws)}/{len(ws)} | 本地台标: {len(logo_files)}",
        "候选源池: " + ", ".join(f"{k}={vv}" for k, vv in feeds.items()),
        "",
        "=== 替换明细 ===",
    ]
    for c in report["changed"]:
        lines.append(f"  {c['channel']}: {c['reason']} score={c['score']}\n    {c['from'][:110]}\n -> {c['to'][:110]}")
    lines += ["", "=== 无合格源（保留原源） ==="]
    for f in report["failed"]:
        lines.append(f"  {f['channel']}: {f['url'][:110]}")
    lines += ["", "=== 校验不合格原因统计 ==="]
    from collections import Counter
    reasons = Counter()
    for nm, cs in results.items():
        for c in cs:
            if not c["ok"]:
                reasons[c["reason"].split("(")[0]] += 1
    for k, cnt in reasons.most_common(12):
        lines.append(f"  {k}: {cnt}")
    lines.append(f"\n耗时: {time.time() - t_start:.1f}s")

    os.makedirs(M3U_DIR, exist_ok=True)
    atomic_write(REPORT_JSON, json.dumps(report, ensure_ascii=False, indent=1))
    atomic_write(REPORT_TXT, "\n".join(lines) + "\n")
    if not args.dry_run:
        new_text = "\n".join(out_lines) + "\n"
        old_text = open(OUTPUT_M3U, encoding="utf-8").read() if os.path.exists(OUTPUT_M3U) else ""
        if new_text != old_text:
            atomic_write(OUTPUT_M3U, new_text)
            bump_emby()
            log("m3u 已更新并通知 Emby 刷新")
        else:
            log("m3u 无变化，跳过写入与 Emby 刷新")
    else:
        log("dry-run：未写入 m3u")
    log("\n".join(lines[:4]))
    log(f"========== 完成，耗时 {time.time() - t_start:.1f}s ==========")


if __name__ == "__main__":
    main()
