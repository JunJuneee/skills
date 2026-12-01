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
    # 파일을 지우면 환경변수 BURN_FAMILY가 다시 살아나므로, off를 파일에 적어 둔다.
    mkdir -p "$(dirname "$ENV_FILE")"
    tmp="$(mktemp "$ENV_FILE.XXXXXX")"; echo "BURN_FAMILY=off" > "$tmp"; mv "$tmp" "$ENV_FILE"
    cat "$ENV_FILE"; exit 0 ;;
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

# 저장하기 전에 resolve.py와 같은 규칙으로 검사한다. 틀리면 기존 설정을 그대로 둔다.
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import resolve; resolve.parse_burn(sys.argv[2], sys.argv[3] or None, sys.argv[4] or None)' \
  "$(cd "$(dirname "$0")" && pwd)" "$family" "$tier" "$until" || { echo "설정이 올바르지 않아 저장하지 않음" >&2; exit 2; }
mkdir -p "$(dirname "$ENV_FILE")"
tmp="$(mktemp "$ENV_FILE.XXXXXX")"
{ echo "BURN_FAMILY=$family"; [ -n "$tier" ] && echo "BURN_TIER=$tier"; [ -n "$until" ] && echo "BURN_UNTIL=$until"; } > "$tmp"
mv "$tmp" "$ENV_FILE"
cat "$ENV_FILE"
