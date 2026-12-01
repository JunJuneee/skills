#!/usr/bin/env bash
# 토큰을 태울 계열을 정한다. resolve.py가 ~/.traycer/burn.env를 읽어 그 계열을 구현의 첫 후보로 쓴다.
#   burn.sh claude|codex [--heavy] [--hours N | --until ISO]   켜기
#   burn.sh off                                               끄기
#   burn.sh status                                            지금 값
set -euo pipefail
ENV_FILE="$HOME/.traycer/burn.env"

case "${1:-status}" in
  status)
    if [ -f "$ENV_FILE" ]; then cat "$ENV_FILE"; else echo "BURN_FAMILY=off"; fi
    exit 0 ;;
  off)
    rm -f "$ENV_FILE"; echo "BURN_FAMILY=off"; exit 0 ;;
  claude|codex) family="$1"; shift ;;
  *) echo "usage: burn.sh claude|codex [--heavy] [--hours N | --until ISO] | off | status" >&2; exit 2 ;;
esac

tier=""; until=""
while [ $# -gt 0 ]; do
  case "$1" in
    --heavy) tier="heavy"; shift ;;
    --hours) until="$(python3 -c 'import datetime,sys;print((datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))+datetime.timedelta(hours=float(sys.argv[1]))).isoformat(timespec="minutes"))' "$2")"; shift 2 ;;
    --until) until="$2"; shift 2 ;;
    *) echo "모르는 인자: $1" >&2; exit 2 ;;
  esac
done

mkdir -p "$(dirname "$ENV_FILE")"
tmp="$(mktemp "$ENV_FILE.XXXXXX")"
{ echo "BURN_FAMILY=$family"; [ -n "$tier" ] && echo "BURN_TIER=$tier"; [ -n "$until" ] && echo "BURN_UNTIL=$until"; } > "$tmp"
mv "$tmp" "$ENV_FILE"
cat "$ENV_FILE"
