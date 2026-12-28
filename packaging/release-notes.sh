#!/bin/sh
# Release notes of a tag, in Markdown: its message, the commits since the previous
# tag and how to install the packages. Usage: release-notes.sh v1.2.3
set -eu
tag=$1
version=${tag#v}
url=https://github.com/ivancandelas/diskalog
previous=$(git describe --tags --abbrev=0 --match 'v*' "$tag^" 2>/dev/null || true)

if [ "$(git cat-file -t "$tag")" = tag ]; then
	git for-each-ref --format='%(contents:body)' "refs/tags/$tag"
fi
if [ "$previous" ]; then
	echo "## Changes"
	echo
	git log --no-merges --reverse --format='- %s (%h)' "$previous..$tag" |
		grep -v '^- Version [0-9]' || true
	echo
	echo "[All the changes since $previous]($url/compare/$previous...$tag)"
	echo
fi
cat <<EOF
## Install

- **AppImage**: download \`Diskalog-$version-x86_64.AppImage\`, make it executable and run it. It
  needs a distribution from 2024 or later (glibc 2.39).
- **Flatpak**: \`flatpak install --user Diskalog-$version-x86_64.flatpak\`

\`SHA256SUMS\` has the checksums of both.
EOF
