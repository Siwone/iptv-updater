#!/bin/sh
# IPTV 筛选与推送入口；路径与网络参数全部相对化，实际值由部署环境提供
ROOT="$(cd "$(dirname "$0")" && pwd)"
# 源测活必须直连，清除可能存在的代理环境变量干扰
unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
export IPTV_M3U_DIR="${IPTV_M3U_DIR:-$ROOT/config/m3u}"
export IPTV_LOGO_BASE="${IPTV_LOGO_BASE:-http://127.0.0.1:8097/logos}"
export EMBY_DB="${EMBY_DB:-$ROOT/config/data/authentication.db}"
export EMBY_HOST="${EMBY_HOST:-127.0.0.1}"
export EMBY_PORT="${EMBY_PORT:-8096}"
export IPTV_GITHUB_TOKEN_FILE="${IPTV_GITHUB_TOKEN_FILE:-$ROOT/.github_token}"
MODE=${1:-light}
NEED_PUSH=0
case "$MODE" in
  watchdog)
    # 30 分钟快速探活；发现断源立即触发 light 深度换源
    python3 "$ROOT/iptv_watchdog.py"
    if [ $? -ne 0 ]; then
      NEED_PUSH=1
      python3 "$ROOT/iptv_filter.py" --mode light
    fi
    ;;
  light|full)
    python3 "$ROOT/iptv_filter.py" --mode "$MODE"
    NEED_PUSH=1
    ;;
  *)
    echo "未知模式: $MODE" >&2
    exit 2
    ;;
esac
sh "$ROOT/start-m3u-http.sh"
# 每周一 full 必推；开启 IPTV_PUSH_ON_CHANGE=1 时，断源修复产生的变更也立即推送
if [ "$NEED_PUSH" = "1" ]; then
    if [ "$MODE" = "full" ] && [ "$(date +%u)" = "1" ]; then
        python3 "$ROOT/iptv_push.py"
    elif [ "$IPTV_PUSH_ON_CHANGE" = "1" ]; then
        python3 "$ROOT/iptv_push.py"
    fi
fi
