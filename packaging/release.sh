#!/bin/sh
# Prepare a release: set the version, commit it and create the tag. Pushing the tag
# makes GitHub build the packages and publish them. Usage: release.sh 1.2.3
set -eu
cd "$(dirname "$0")/.."
version=${1:-}
echo "$version" | grep -qE '^[0-9]+\.[0-9]+\.[0-9]+$' || { echo "Usage: make release VERSION=1.2.3"; exit 1; }
test -z "$(git status --porcelain)" || { echo "There are changes without commit."; exit 1; }
test -z "$(git tag -l "v$version")" || { echo "v$version already exists."; exit 1; }

metainfo=data/io.github.ivancandelas.Diskalog.metainfo.xml
sed -i "s/^__version__ = .*/__version__ = \"$version\"/" diskalog/__init__.py
grep -q "<release version=\"$version\"" $metainfo ||
	sed -i "s|^  <releases>|&\n    <release version=\"$version\" date=\"$(date +%F)\"/>|" $metainfo
git diff --quiet || git commit -q -a -m "Version $version"

echo "Write what is new below the first line; it opens the release notes."
if [ "${NOTES:-}" ]; then
	git tag -a "v$version" -F "$NOTES"
else
	git tag -a "v$version" -e -m "Diskalog $version"
fi
echo "To publish it: git push origin main v$version"
