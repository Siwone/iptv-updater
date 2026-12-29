# IPTV 自动更新脚本 v17

Emby LiveTV m3u 自动更新：测活 → 换源 → 写 m3u → bump DataVersion 刷新 Emby。

## 特性

- 央视 CCTV-1~15：逐台主源清单（首选失效自动按序测备用）
- 卫视/凤凰/其他：精选源清单，运行时自测，失效保底旧源
- 台标本地化（tb.zbds.top），缺失自动补
- 所有路径支持环境变量覆盖，部署到任意机器不用改代码

## 部署步骤

### 1. 放脚本

```bash
# 假设 Emby 数据目录为 /volume1/docker/emby-happy/config
mkdir -p /volume1/docker/emby-happy/config/m3u
# 把 iptv_updater_v17.py 放到任意目录，比如 /volume1/docker/emby-happy/
```

### 2. 配置环境变量（写进 run-iptv.sh 或 systemd Environment）

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `IPTV_M3U_DIR` | m3u/台标/日志目录 | `/volume1/docker/emby-happy/config/m3u` |
| `EMBY_HOST` | Emby 地址 | `182.37.177.142`（失联老 NAS，新机请改） |
| `EMBY_PORT` | Emby 端口 | `8096` |
| `EMBY_API_KEY` | Emby API key（留空则从 authentication.db 自动读） | 空 |
| `EMBY_DB` | authentication.db 路径 | `/volume1/docker/emby-happy/config/data/authentication.db` |
| `M3U_HTTP_PORT` | 台标 HTTP 服务端口 | `8097` |
| `M3U_HTTP_IP` | m3u 里台标 URL 的 IP（Emby 容器访问宿主用这个） | `172.17.0.1` |

新机部署示例（fnOS，Emby 在 Docker，宿主机 IP 172.20.0.88）：

```bash
export IPTV_M3U_DIR=/volume1/docker/emby-happy/config/m3u
export EMBY_HOST=172.20.0.88
export EMBY_PORT=8096
export M3U_HTTP_IP=172.20.0.88   # 或 docker 网关，按 Emby 容器实际网络改
```

### 3. 首次运行验证

```bash
python3 iptv_updater_v17.py
# 看 $IPTV_M3U_DIR/iptv-updater.log：央视存活数、卫视存活数、m3u 频道数
```

### 4. cron 每 30 分钟

```cron
*/30 * * * * /usr/bin/python3 /path/to/iptv_updater_v17.py >> /path/to/iptv-updater.log 2>&1
```

### 5. Emby 侧

- LiveTV 调谐器指向 `http://<M3U_HTTP_IP>:8097/iptv-auto.m3u`
- 台标 HTTP 服务由脚本自动拉起（m3u-http-server.py，端口 8097）

## 注意

- 带时效签名（wsTime/wsSecret）的源一律不用，维护成本高
- 部分源从特定网络不可达是常态，脚本每轮自测，失效自动保底
- ffprobe 探测（可选加固）：如后续要加编码校验，注意 `/volume1/@appstore/EmbyServer/bin/ffprobe` 需 `export LD_LIBRARY_PATH=/volume1/@appstore/EmbyServer/lib`
