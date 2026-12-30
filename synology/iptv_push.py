#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每周把群晖本地筛选后的 IPTV 产物推送到 GitHub（纯 REST API，无需安装 git）。

推送内容：
  - iptv-auto.m3u：把台标 base 从局域网 8097 替换为 GitHub raw 公开地址
  - logos/*.png：仅上传新增或内容变化的文件（按 Git blob SHA 去重）

凭证读取顺序：环境变量 GITHUB_TOKEN → 脚本同目录 .github_token
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

REPO = os.environ.get("IPTV_GITHUB_REPO", "Siwone/iptv-updater")
BRANCH = os.environ.get("IPTV_GITHUB_BRANCH", "main")
API = "https://api.github.com"
ROOT = os.path.dirname(os.path.abspath(__file__))
M3U_DIR = os.environ.get("IPTV_M3U_DIR", os.path.join(ROOT, "config", "m3u"))
LOCAL_M3U = os.path.join(M3U_DIR, "iptv-auto.m3u")
LOCAL_LOGOS = os.path.join(M3U_DIR, "logos")
TOKEN_FILE = os.environ.get("IPTV_GITHUB_TOKEN_FILE", os.path.join(ROOT, ".github_token"))
PUSH_LOG = os.path.join(M3U_DIR, "iptv-push.log")
PUBLIC_LOGO_BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/logos"
LOCAL_LOGO_BASE = os.environ.get("IPTV_LOGO_BASE", "http://127.0.0.1:8097/logos")


# 同步发布的运行代码（不含任何凭证/配置），映射到仓库 synology/ 目录
CODE_FILES = [
    "iptv_filter.py", "iptv_watchdog.py", "iptv_push.py", "run-iptv.sh",
    "start-m3u-http.sh", "m3u-server.py", "iptv_updater_lan.py",
]
CODE_REPO_DIR = "synology"


def log(msg):
    line = f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        os.makedirs(M3U_DIR, exist_ok=True)
        with open(PUSH_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def git_blob_sha(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def api(method, path, body=None, token=None, retries=3):
    url = API + path
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "synology-iptv-updater/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=25) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:300]
            last = f"HTTP {e.code}: {detail}"
            if e.code in (401, 403, 404, 422):
                break
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        if attempt + 1 < retries:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"GitHub API {method} {path} 失败: {last}")


def load_token():
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        return tok
    if os.path.exists(TOKEN_FILE):
        return open(TOKEN_FILE, encoding="utf-8").read().strip()
    return ""


def public_m3u_text():
    text = open(LOCAL_M3U, encoding="utf-8").read()
    out = text.replace(LOCAL_LOGO_BASE + "/", PUBLIC_LOGO_BASE + "/")
    cnt = len(re.findall(r"^#EXTINF", out, re.M))
    return out, cnt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只比对差异，不上传、不提交")
    args = ap.parse_args()

    text, channel_cnt = public_m3u_text()
    token = "" if args.dry_run else load_token()
    if not args.dry_run and not token:
        log("缺少 GitHub Token，跳过 push（请设置 GITHUB_TOKEN 或写入 " + TOKEN_FILE + "）")
        return 2

    ref = api("GET", f"/repos/{REPO}/git/ref/heads/{BRANCH}", token=token)
    base_sha = ref["object"]["sha"]
    tree = api("GET", f"/repos/{REPO}/git/trees/{base_sha}?recursive=1", token=token)
    remote = {x["path"]: x.get("sha") for x in tree.get("tree", []) if x.get("type") == "blob"}

    changed = []
    m3u_sha = git_blob_sha(text.encode("utf-8"))
    if remote.get("iptv-auto.m3u") != m3u_sha:
        changed.append(("iptv-auto.m3u", text.encode("utf-8"), m3u_sha))

    local_files = sorted(f for f in os.listdir(LOCAL_LOGOS) if f.lower().endswith(".png")) \
        if os.path.isdir(LOCAL_LOGOS) else []
    for fn in local_files:
        data = open(os.path.join(LOCAL_LOGOS, fn), "rb").read()
        sha = git_blob_sha(data)
        path = "logos/" + fn
        if remote.get(path) != sha:
            changed.append((path, data, sha))

    for fn in CODE_FILES:
        local = os.path.join(ROOT, fn)
        if os.path.isfile(local):
            data = open(local, "rb").read()
            sha = git_blob_sha(data)
            path = CODE_REPO_DIR + "/" + fn
            if remote.get(path) != sha:
                changed.append((path, data, sha))

    log(f"频道 {channel_cnt} | 本地台标 {len(local_files)} | 待更新文件 {len(changed)}")
    if not changed:
        log("与 GitHub 一致，无需 push")
        return 0

    for path, _, _ in changed[:20]:
        log("  待提交: " + path)
    if len(changed) > 20:
        log(f"  ... 另有 {len(changed) - 20} 个文件")
    if args.dry_run:
        log("dry-run 结束，未做任何修改")
        return 0

    entries = []
    for path, data, sha in changed:
        blob = api("POST", f"/repos/{REPO}/git/blobs",
                   {"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"},
                   token=token)
        assert blob["sha"] == sha, "blob sha 校验失败: " + path
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": sha})

    new_tree = api("POST", f"/repos/{REPO}/git/trees",
                   {"base_tree": base_sha, "tree": entries}, token=token)
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    msg = f"每周更新 IPTV 源与台标 ({today}, {channel_cnt} 频道, {len(changed)} 文件)"
    commit = api("POST", f"/repos/{REPO}/git/commits",
                 {"message": msg, "tree": new_tree["sha"], "parents": [base_sha]},
                 token=token)
    api("PATCH", f"/repos/{REPO}/git/refs/heads/{BRANCH}",
        {"sha": commit["sha"], "force": False}, token=token)
    log(f"push 成功: {commit['sha'][:7]} | {msg}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("推送失败: " + str(e))
        sys.exit(1)
