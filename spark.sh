#!/bin/sh
# Spark from this checkout (Electron, no packaged build): for a call with the lesson in it.
#
#   ./spark.sh
#
# Quit the Spark app first: the two share their settings, the relay and its key among them, and only one may run.
# The first time, macOS asks whether "Electron" may use "Spark Safe Storage" in the Keychain (the calls' key):
# Always Allow. The window's UI is built here when ui/ has changed; while the NodeGX viewer in OpenNoodl is a
# development build, that build is allowed here (it stays on this Mac: --allow-development-engine).
cd "$(dirname "$0")/shell" || exit 1
if pgrep -f "/Applications/Spark.app/Contents/MacOS/" >/dev/null; then
  echo "The Spark app is open: quit it (Spark > Quit Spark), then run this again." >&2
  exit 1
fi
[ -d node_modules ] || npm ci || exit 1
if [ ! -f ui-dist/index.html ] || [ -n "$(find ../ui -type f -newer ui-dist/index.html | head -1)" ]; then
  npm run ui -- --allow-development-engine || exit 1
fi
exec npm start
