#!/bin/sh
# IPTV 筛选与每周推送入口；路径与网络参数全部相对化，实际值由部署环境提供
ROOT="$(cd "$(dirname "$0")" && pwd)"
export IPTV_M3U_DIR="${IPTV_M3U_DIR:-$ROOT/config/m3u}"
export IPTV_LOGO_BASE="${IPTV_LOGO_BASE:-http://127.0.0.1:8097/logos}"
export EMBY_DB="${EMBY_DB:-$ROOT/config/data/authentication.db}"
export EMBY_HOST="${EMBY_HOST:-127.0.0.1}"
export EMBY_PORT="${EMBY_PORT:-8096}"
export IPTV_GITHUB_TOKEN_FILE="${IPTV_GITHUB_TOKEN_FILE:-$ROOT/.github_token}"
MODE=${1:-light}
python3 "$ROOT/iptv_filter.py" --mode "$MODE"
sh "$ROOT/start-m3u-http.sh"
# 每周一全量筛选完成后推送到 GitHub
if [ "$MODE" = "full" ] && [ "$(date +%u)" = "1" ]; then
    python3 "$ROOT/iptv_push.py"
fi
