# IPTV 自动更新脚本 v17

Emby LiveTV m3u 自动更新：测活 → 换源 → 写 m3u → push 到 GitHub → 群晖 Emby 从 GitHub raw 读取。

## 架构

```
NAS（fnOS）跑脚本
  ├── 测活央视/卫视源
  ├── 下载台标到 logos/
  ├── 生成 iptv-auto.m3u（台标 URL 指向 GitHub raw）
  └── git push → GitHub 仓库
        └── 群晖 Emby 从 raw.githubusercontent.com 读取 m3u + 台标
```

不再需要 NAS 开 HTTP 服务，m3u 和台标全在 GitHub 上。

## 部署步骤

### 1. clone 仓库到 NAS

```bash
git clone https://github.com/Siwone/iptv-updater.git
cd iptv-updater
```

### 2. 配置环境变量（写进 run-iptv.sh 或 systemd Environment）

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `IPTV_M3U_DIR` | m3u/台标/日志目录 | 脚本所在目录/m3u |
| `EMBY_HOST` | Emby 地址（远端群晖，留空则跳过 bump） | 空 |
| `EMBY_PORT` | Emby 端口 | `8096` |
| `EMBY_API_KEY` | Emby API key（留空则从 authentication.db 自动读） | 空 |
| `EMBY_DB` | authentication.db 路径 | 脚本所在目录/config/data/authentication.db |

脚本必须在 git 仓库目录里运行（`push_to_github` 依赖 git 仓库）。

### 3. 首次运行验证

```bash
python3 iptv_updater_v17.py
# 看日志：央视存活数、卫视存活数、m3u 频道数
# git push 成功后 GitHub 上有 iptv-auto.m3u + logos/
```

### 4. cron 每 30 分钟

```cron
*/30 * * * * cd /path/to/iptv-updater && /usr/bin/python3 iptv_updater_v17.py >> iptv-updater.log 2>&1
```

### 5. 群晖 Emby 侧

- LiveTV 调谐器 → m3u Playlist → URL 填：

```
https://raw.githubusercontent.com/Siwone/iptv-updater/main/iptv-auto.m3u
```

- 台标自动从同仓库 `logos/` 目录加载（raw URL）

## 注意

- 带时效签名（wsTime/wsSecret）的源一律不用
- 部分源从特定网络不可达是常态，脚本每轮自测，失效自动保底
- git push 需要 GitHub 凭据（GCM / token / SSH key 均可）
- ffprobe 探测（可选加固）：注意 EmbyServer 的 ffprobe 需 `export LD_LIBRARY_PATH=/volume1/@appstore/EmbyServer/lib`
