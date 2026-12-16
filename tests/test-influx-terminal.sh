#!/usr/bin/env bash
# Test generated paste blocks with simulated Docker and Supervisor only.
set -eu
cd "$(dirname "$0")/.."
export lab
lab=$(mktemp -d)
trap 'rm -rf "$lab"' EXIT
export HOME="$lab"
export PATH="$lab:$PATH"
cat >"$lab/ha" <<'HA'
#!/bin/bash
[[ $1 == apps ]] || exit 1
echo "$2" >> "$lab/events"
case $2 in
 stop) echo 'old addon_a0d7b954_influxdb exited' > "$lab/rows" ;;
 start) echo 'new app_a0d7b954_influxdb running' > "$lab/rows" ;;
esac
HA
cat >"$lab/docker" <<'DOCKER'
#!/bin/bash
case $1 in
 info) exit 0 ;;
 ps) if [[ $* == *'.ID'* ]]; then cat "$lab/rows"; else cut -d' ' -f2- "$lab/rows"; fi ;;
 inspect)
    case "$*" in
      *history-cleaner-buildtsi*) exit 1 ;;
      *ExitCode*) echo exited:0 ;;
      *State.Status*) echo running ;;
      *Mounts*) echo /test/data ;;
      *Image*) echo fake ;;
    esac ;;
 exec)
    case "$*" in
      *ping*) [[ $2 == new ]] || exit 1; echo ping >> "$lab/events" ;;
      *'command -v'*) echo /bin/influx_inspect ;;
      *) echo 0:0 ;;
    esac ;;
 run)
    if [[ $* == *buildtsi* ]]; then if [[ ${FAIL_BUILD:-} == yes ]]; then exit 7; fi; echo converted >> "$lab/events"
    elif grep -q converted "$lab/events"; then echo '3 0 9999999'
    else echo '3 1 9999999'; fi ;;
 *) exit 2 ;;
esac
DOCKER
chmod +x "$lab/ha" "$lab/docker"
out=custom_components/history_cleaner/ui
: >"$lab/events"
for prefix in app addon; do
    echo "old ${prefix}_a0d7b954_influxdb running" > "$lab/rows"
    bash "$out/influxdb-diagnostyka-pl.txt" | grep -q 'Tylko diagnostyka'
done
for rows in 'x app_other_influxdb running' 'x app_a0d7b954_influxdb exited' $'old addon_a0d7b954_influxdb running\nnew app_a0d7b954_influxdb running'; do
    echo "$rows" > "$lab/rows"
    if bash "$out/influxdb-diagnostyka-pl.txt" >"$lab/output" 2>&1; then exit 1; fi
    grep -q 'STOP:' "$lab/output"
done
test ! -s "$lab/events"
echo 'old addon_a0d7b954_influxdb running' > "$lab/rows"
for script in "$out"/influxdb-naprawa*.txt; do
    if printf '\nNAPRAW wrong\n' | bash "$script" >"$lab/cancel" 2>&1; then exit 1; fi
    grep -Eq 'UWAGA|WARNING' "$lab/cancel"
    test ! -s "$lab/events"
done
printf '\nNAPRAW homeassistant\n' | bash "$out/influxdb-naprawa-pl.txt" > "$lab/output"
[[ $(cat "$lab/events") == $'stop\nconverted\nstart\nping' ]]
report=$(sed -n 's/^Raport naprawy: //p' "$lab/output")
grep -q 'Po konwersji: fragmenty=3 bez_TSI=0' "$report"
grep -q 'etap=done kod=0' "$report"
echo PASS
echo 'old app_a0d7b954_influxdb running' > "$lab/rows"
: > "$lab/events"
if printf '\nNAPRAW homeassistant\n' | FAIL_BUILD=yes bash "$out/influxdb-naprawa.txt" > "$lab/fail" 2>&1; then exit 1; fi
[[ $(cat "$lab/events") == stop ]]
grep -q "Do not start InfluxDB during buildtsi" "$lab/fail"
echo "PASS repair failure remains offline"
