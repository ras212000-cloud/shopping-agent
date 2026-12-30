#!/data/data/com.termux/files/usr/bin/bash
# Open Amazon.in in a visible Chromium window through Termux:X11 so you can
# sign in once (incl. OTP). The cookies stay in the agent's local browser
# profile and give live Amazon Fresh prices on later runs.
#
# One-time requirement:
#   Install the Termux:X11 app APK from
#   https://github.com/termux/termux-x11/releases/tag/nightly
#   (file: termux-x11-default-release.apk). The companion Termux package
#   `termux-x11-nightly` is installed by termux_setup.sh.
set -euo pipefail

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
export PATH="$PREFIX/bin:/system/bin:/system/xbin:$PATH"

if [ ! -d "$PREFIX" ] || { [ -z "${TERMUX_VERSION:-}" ] && [ ! -d /data/data/com.termux/files/usr ]; }; then
  echo "This script must be run inside Termux on Android." >&2
  exit 1
fi

if ! command -v termux-x11 >/dev/null 2>&1; then
  echo "termux-x11-nightly is not installed. Run the setup script first:" >&2
  echo "  bash ~/termux_setup.sh" >&2
  exit 1
fi

X11_PKG="com.termux.x11"
if command -v pm >/dev/null 2>&1; then
  PKGS="$(pm list packages 2>/dev/null || true)"
  if [ -n "$PKGS" ]; then
    if printf '%s\n' "$PKGS" | grep -q '^package:com\.termux\.x11$'; then
      X11_PKG="com.termux.x11"
    else
      ALT_PKG="$(printf '%s\n' "$PKGS" | grep -i 'termux.*x11\|x11.*termux' | head -n 1 | sed 's/^package://' || true)"
      if [ -n "$ALT_PKG" ]; then
        X11_PKG="$ALT_PKG"
      fi
      # Android package visibility often hides other apps from `pm list
      # packages`, so never abort here. Try launching com.termux.x11 below
      # and let the user open the app manually if needed.
    fi
  fi
fi

export DISPLAY="${DISPLAY:-:0}"
X11_LOG="$PREFIX/tmp/termux-x11.log"
x11_running() { pgrep -f '(^|/)termux-x11( |$)' >/dev/null 2>&1; }

if ! x11_running; then
  echo "Starting Termux:X11 display $DISPLAY ..."
  nohup termux-x11 "$DISPLAY" > "$X11_LOG" 2>&1 &
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 1
    x11_running && break
  done
fi

if ! x11_running; then
  # Some devices/Android versions need the legacy drawing path.
  echo "Retrying Termux:X11 with -legacy-drawing ..."
  nohup termux-x11 "$DISPLAY" -legacy-drawing >> "$X11_LOG" 2>&1 &
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 1
    x11_running && break
  done
fi

if ! x11_running; then
  echo "Termux:X11 did not start. Last lines of $X11_LOG:" >&2
  tail -n 20 "$X11_LOG" >&2 || true
  echo "Try manually:" >&2
  echo "  termux-x11 $DISPLAY" >&2
  echo "  export DISPLAY=$DISPLAY" >&2
  echo "  cd $(dirname "$0") && python amazon_login.py" >&2
  exit 1
fi

# Bring the Termux:X11 app to the front (ignore if blocked by the ROM; then
# open the Termux:X11 app manually from recents).
launch_x11() {
  am start -n "$X11_PKG/com.termux.x11.MainActivity" >/dev/null 2>&1 && return 0
  am start --user 0 -n "$X11_PKG/com.termux.x11.MainActivity" >/dev/null 2>&1 && return 0
  am start -n "$X11_PKG/.MainActivity" >/dev/null 2>&1 && return 0
  monkey -p "$X11_PKG" -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1 && return 0
  return 1
}
if ! launch_x11; then
  echo "Open the Termux:X11 app manually from Home/recents; the Chromium window will appear there." >&2
fi
sleep 1

cd "$(dirname "$0")"
echo "Opening Chromium. Sign in to Amazon.in in the Termux:X11 window, then close it."
exec python amazon_login.py "$@"
