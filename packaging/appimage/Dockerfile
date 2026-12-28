# The oldest Ubuntu with the GTK and libadwaita that Diskalog needs.
FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3 python3-gi python3-gi-cairo python3-pil python3-mutagen \
    gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gst-plugins-base-1.0 gir1.2-poppler-0.18 \
    gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
    gstreamer1.0-plugins-ugly gstreamer1.0-libav libarchive13t64 librsvg2-common \
    gvfs dconf-gsettings-backend adwaita-icon-theme shared-mime-info \
    patchelf file make curl ca-certificates libglib2.0-bin libglib2.0-dev-bin \
    desktop-file-utils \
 && curl -fsSL -o /usr/local/bin/appimagetool \
    https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage \
 && chmod +x /usr/local/bin/appimagetool
