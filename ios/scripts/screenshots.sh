#!/bin/bash
# Run the debug build with sample data on an iPhone and an iPad simulator and save pictures.
set -euo pipefail
cd "$(dirname "$0")/.."
APP=build/Build/Products/Debug-iphonesimulator/Infinity.app
OUT=build/shots; mkdir -p "$OUT"
pick() { xcrun simctl list devices available -j | python3 -c '
import json, sys
d = json.load(sys.stdin)["devices"]
rows = [(r, x["name"], x["udid"]) for r in sorted(d) if "iOS" in r for x in d[r] if x["name"].startswith(sys.argv[1])]
print(rows[-1][2])' "$1"; }
shoot() {   # shoot NAME DEVICE screens…
  local name="$1" id="$2"; shift 2
  xcrun simctl boot "$id" || true
  xcrun simctl bootstatus "$id" -b >/dev/null
  xcrun simctl status_bar "$id" override --time 9:41 --batteryLevel 100 --batteryState charged || true
  xcrun simctl install "$id" "$APP"
  xcrun simctl launch "$id" com.zerosanan.infinity -demo >/dev/null; sleep 12   # warm up
  for s in "$@"; do
    xcrun simctl launch --terminate-running-process "$id" com.zerosanan.infinity -demo -screen "$s" >/dev/null
    sleep 7
    xcrun simctl io "$id" screenshot "$OUT/$name-$s.png"
  done
  xcrun simctl shutdown "$id"
}
shoot iphone "$(pick 'iPhone')" login movers coin alerts signals paper ticket widget
shoot ipad "$(pick 'iPad Pro')" movers paper
