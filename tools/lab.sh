#!/usr/bin/env bash
set -euo pipefail
export HC_DB=${DB:-sqlite} HC_INFLUX=${INFLUX:-off}
version=${HA:-2026.11.0}
case "$version" in
  stable|beta)
    image="ghcr.io/home-assistant/home-assistant:$version"
    docker pull "$image"
    CORE_IMAGE=$(docker image inspect "$image" --format "{{index .RepoDigests 0}}")
    echo "$CORE_IMAGE";;
  *)
CORE_IMAGE=$(python3 -c 'import json,sys; print(json.load(open("tests/matrix.json"))["images"][sys.argv[1]])' "$version")
;;
esac
export CORE_IMAGE
export HC_PASS=$(openssl rand -hex 18)
if [[ ${1:-} == clean ]]; then : "${RUN_ID:?supply RUN_ID from test log}"; fi
tmp=""
id=${RUN_ID:-$(openssl rand -hex 8)}
[[ $id =~ ^[0-9a-f]{16}$ ]] || exit 2
dc=(docker compose -f compose.yaml -p "hctest-$id")
clean(){ if [[ -n $tmp ]]; then rm -f "$tmp/old.zip"; rmdir "$tmp"; fi; "${dc[@]}" down -v --remove-orphans; }
if [[ ${1:-} == clean ]]; then clean; exit; fi
echo "Test $id: HA=$version DB=$HC_DB INFLUX=$HC_INFLUX MODE=${MODE:-full}"
trap clean EXIT
trap 'exit 130' INT TERM
services=()
case $HC_DB in mariadb) services+=(maria);; sqlite) ;; *) exit 2;; esac
case $HC_INFLUX in v1) services+=(influx);; off) ;; *) exit 2;; esac
if ((${#services[@]})); then "${dc[@]}" up -d --wait --wait-timeout 120 "${services[@]}"; fi
pack=("dist/history-cleaner-$(python3 -c 'import json;print(json.load(open("custom_components/history_cleaner/manifest.json"))["version"])').zip")
[[ ${#pack[@]} == 1 && -f ${pack[0]} ]]
files=(tests/*.py "${pack[0]}")
cmd='python tests/core10.py dist/*.zip --no-browser'
case ${MODE:-full} in
  smoke) cmd+=' --smoke';;
  locale) cmd+=" --smoke --locale";;
  negative) cmd+=' --negative';;
  upgrade)
    if [[ -n ${OLD_ZIP:-} ]]; then
      tmp=$(mktemp -d)
      cp "$OLD_ZIP" "$tmp/old.zip"
      files+=(-C "$tmp" old.zip)
      cmd='python tests/upgrade10.py old.zip dist/*.zip'
    else
      cmd='python tests/upgrade10.py dist/*.zip dist/*.zip'
    fi;;
  full) ;;
  *) exit 2;;
esac
tar cf - "${files[@]}" | "${dc[@]}" run --rm --no-deps -T core "tar xf - && $cmd"
