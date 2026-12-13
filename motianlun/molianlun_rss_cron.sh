#!/bin/bash
#
# 摩天轮 RSS 定时更新脚本
# 用法：cron 调这个脚本，或手动跑
#   bash tools/molianlun_rss_cron.sh /var/www/rss/molianlun-shenzhen.xml
#
# cron 示例（每天 8:00 刷新，输出到 web server 的静态目录）：
#   0 8 * * * cd /home/kali/t2/workspace/AirMonitor && bash tools/molianlun_rss_cron.sh /home/kali/t2/workspace/AirMonitor/web_server/static/rss/molianlun-shenzhen.xml >> /tmp/molianlun-cron.log 2>&1

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
RSS_SCRIPT="$SCRIPT_DIR/molianlun_rss.py"
OUT_PATH="${1:-/tmp/molianlun-shenzhen.xml}"
LOG_TAG="molianlun_rss"

echo "[$(date '+%Y-%m-%d %H:%M:%S')] === $LOG_TAG START ==="

# 确保输出目录存在
mkdir -p "$(dirname "$OUT_PATH")"

# 执行爬虫
python3 "$RSS_SCRIPT" \
  --out "$OUT_PATH" \
  --city 4403 \
  --city-name "深圳" \
  --weeks 4 \
  --low-price 200

RC=$?

if [ $RC -eq 0 ] && [ -s "$OUT_PATH" ]; then
    SIZE=$(wc -c < "$OUT_PATH")
    ITEMS=$(grep -c "<item>" "$OUT_PATH" || echo 0)
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] === $LOG_TAG OK: ${ITEMS} items, ${SIZE} bytes -> $OUT_PATH ==="
else
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] === $LOG_TAG FAIL rc=$RC ==="
    exit 1
fi
