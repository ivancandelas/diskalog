#!/bin/sh
# Build dist/Diskalog-VERSION-x86_64.flatpak.
# Everything is Python, so nothing is compiled and the SDK is not needed: only
# flatpak and the runtime (flatpak install flathub org.gnome.Platform//49).
set -eu
cd "$(dirname "$0")/../.."
id=io.github.ivancandelas.Diskalog
runtime=49
python=3.13          # the one in that runtime
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' diskalog/__init__.py)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p dist

pypi=https://files.pythonhosted.org/packages
wheel() {   # path sha256
	file="$work/$(basename "$1")"
	curl -fsSL --retry 3 -o "$file" "$pypi/$1"
	echo "$2  $file" | sha256sum -c --quiet
	python3 -m zipfile -e "$file" "$site"
}

flatpak build-init "$work/app" $id org.gnome.Platform org.gnome.Platform $runtime
make -s install DESTDIR="$work/app/files" PREFIX=
site="$work/app/files/lib/python$python/site-packages"
mkdir -p "$site"
mv "$work/app/files/share/diskalog-app/diskalog" "$site/"
rmdir "$work/app/files/share/diskalog-app"
printf '#!/bin/sh\nexec python3 -m diskalog "$@"\n' > "$work/app/files/bin/diskalog"
wheel ef/fe/f5cdaa2d1c4086e757430f368c271a58ee29cfe7378e7ae7b9d964015c25/pillow-13.0.0-cp313-cp313-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl \
	5f56499c1a74d2b862beb0c33b8016f99d095858455df9d21583bbbc1c15b582
wheel 47/d8/a29e4e3991765e7ce4ed1f7e4074fe1ba9da03e0048639734de60f9cadb9/mutagen-1.48.1-py3-none-any.whl \
	4f077fe87d3fc7fba259aa63d8c026b18382ca6a42ef37c61e16f1b1b5b82fe7
wheel b9/53/cd274fdf1992f05bfd748f9b59748857367bb7782f4105ad18d867464b0d/pypdfium2-5.16.1-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl \
	d0267f03985910f8e43e7b59047a8e89a26c64d842c7f30e3328f560edcb2f98

# host: disks can be anywhere, and catalogs are saved wherever the user chooses.
flatpak build-finish "$work/app" --command=diskalog \
	--share=ipc --socket=wayland --socket=fallback-x11 --device=dri \
	--filesystem=host --filesystem=xdg-run/gvfs --talk-name='org.gtk.vfs.*'
flatpak build-export "$work/repo" "$work/app" stable
flatpak build-bundle "$work/repo" "dist/Diskalog-$version-x86_64.flatpak" $id stable \
	--runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo
ls -lh "dist/Diskalog-$version-x86_64.flatpak"
