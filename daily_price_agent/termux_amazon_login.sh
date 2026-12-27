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

if command -v pm >/dev/null 2>&1; then
  if ! pm list packages 2>/dev/null | grep -q '^package:com.termux.x11$'; then
    echo "The Termux:X11 app is not installed." >&2
    echo "Download termux-x11-default-release.apk from:" >&2
    echo "  https://github.com/termux/termux-x11/releases/tag/nightly" >&2
    echo "Install it, then run this script again." >&2
    exit 1
  fi
fi

export DISPLAY="${DISPLAY:-:0}"

if ! pgrep -f 'termux-x11' >/dev/null 2>&1; then
  echo "Starting Termux:X11 display $DISPLAY ..."
  termux-x11 "$DISPLAY" >/dev/null 2>&1 &
  sleep 2
fi

# Bring the Termux:X11 window to the front (ignore if the helper is unavailable).
am start --user 0 -n com.termux.x11/com.termux.x11.MainActivity >/dev/null 2>&1 || true
sleep 1

if ! pgrep -f 'termux-x11' >/dev/null 2>&1; then
  echo "Termux:X11 did not start." >&2
  echo "If the screen stays black, try starting it manually with -legacy-drawing:" >&2
  echo "  termux-x11 $DISPLAY -legacy-drawing >/dev/null 2>&1 &" >&2
  echo "  export DISPLAY=$DISPLAY" >&2
  echo "  cd $(dirname "$0") && python amazon_login.py" >&2
  exit 1
fi

cd "$(dirname "$0")"
echo "Opening Chromium. Sign in to Amazon.in in the window, then close it."
exec python amazon_login.py "$@"
