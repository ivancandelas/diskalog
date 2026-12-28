#!/bin/sh
# Build dist/Diskalog-VERSION-x86_64.AppImage inside a container (needs docker).
set -eu
cd "$(dirname "$0")/../.."
docker build -q -t diskalog-appimage packaging/appimage
mkdir -p dist
docker run --rm -v "$PWD:/src:ro" -v "$PWD/dist:/dist" -e OWNER="$(id -u):$(id -g)" \
	diskalog-appimage python3 /src/packaging/appimage/bundle.py
