#!/bin/sh
# Run the interface test with the AppImage of dist/ on a clean Debian, which only gets
# what the AppImage expects from any desktop: X11, Mesa, fonts. Needs docker.
set -eu
if [ "${1:-}" != inside ]; then
	cd "$(dirname "$0")/../.."
	exec docker run --rm -v "$PWD:/src:ro" debian:13 sh /src/packaging/appimage/check.sh inside
fi

apt-get -qq update
DEBIAN_FRONTEND=noninteractive apt-get -qq -y install --no-install-recommends \
	xvfb dbus fontconfig libfreetype6 libexpat1 libx11-xcb1 libgl1 libegl1 libgbm1 \
	libwayland-client0 libwayland-egl1 libwayland-cursor0 fonts-dejavu-core libasound2t64 \
	>/dev/null 2>&1
cd /tmp
/src/dist/*.AppImage --appimage-extract >/dev/null
export APPDIR=/tmp/squashfs-root
# The same launcher, but running the test instead of the program.
sed 's/-m diskalog "\$@"/"$@"/' "$APPDIR/AppRun" > "$APPDIR/check"

export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run XDG_CONFIG_HOME=/tmp/home/config
export XDG_DATA_HOME=/tmp/home/data XDG_CACHE_HOME=/tmp/home/cache
mkdir -p "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_CACHE_HOME"
mkdir -m 700 "$XDG_RUNTIME_DIR"
export GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=none GSETTINGS_BACKEND=memory
export GDK_DEBUG=no-portals ADW_DISABLE_PORTAL=1 GIO_USE_VFS=local DISPLAY=:9
Xvfb :9 -screen 0 1280x800x24 >/dev/null 2>&1 &
sleep 2
timeout 90 dbus-run-session -- sh "$APPDIR/check" /src/tests/ui_smoke.py
