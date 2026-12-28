PREFIX ?= $(HOME)/.local
ID = io.github.ivancandelas.Diskalog
SHARE = $(DESTDIR)$(PREFIX)/share
APP = $(SHARE)/diskalog-app

.PHONY: run check check-core check-ui translations install uninstall flatpak appimage release

run:
	python3 -m diskalog

check: check-core check-ui

check-core:
	python3 -m unittest tests.test_core

check-ui:
	tests/run_ui.sh

translations:
	xgettext -L Python -k_ -kngettext:1,2 --from-code=UTF-8 --package-name=Diskalog \
		-o po/diskalog.pot diskalog/*.py diskalog/ui/*.py
	for po in po/*.po; do \
		lang=$$(basename $$po .po); dir=diskalog/locale/$$lang/LC_MESSAGES; mkdir -p $$dir; \
		msgmerge -q -U --backup=none $$po po/diskalog.pot && \
		msgfmt -c -o $$dir/diskalog.mo $$po || exit 1; \
	done

install:
	rm -rf "$(APP)/diskalog"
	install -d "$(APP)" "$(DESTDIR)$(PREFIX)/bin" "$(SHARE)/applications" "$(SHARE)/mime/packages" \
		"$(SHARE)/icons/hicolor/scalable/apps"
	cp -r diskalog "$(APP)/"
	find "$(APP)" -name __pycache__ -prune -exec rm -rf {} +
	printf '#!/bin/sh\nPYTHONPATH="%s" exec python3 -m diskalog "$$@"\n' \
		"$(PREFIX)/share/diskalog-app" > "$(DESTDIR)$(PREFIX)/bin/diskalog"
	chmod 755 "$(DESTDIR)$(PREFIX)/bin/diskalog"
	install -m 644 data/$(ID).desktop "$(SHARE)/applications/"
	install -m 644 data/$(ID).xml "$(SHARE)/mime/packages/"
	install -d "$(SHARE)/metainfo"
	install -m 644 data/$(ID).metainfo.xml "$(SHARE)/metainfo/"
	install -m 644 diskalog/icons/hicolor/scalable/apps/$(ID).svg "$(SHARE)/icons/hicolor/scalable/apps/"
	-test -n "$(DESTDIR)" || update-desktop-database -q "$(SHARE)/applications"
	-test -n "$(DESTDIR)" || update-mime-database "$(SHARE)/mime"

uninstall:
	rm -rf "$(APP)"
	rm -f "$(DESTDIR)$(PREFIX)/bin/diskalog" "$(SHARE)/applications/$(ID).desktop" \
		"$(SHARE)/mime/packages/$(ID).xml" "$(SHARE)/metainfo/$(ID).metainfo.xml" "$(SHARE)/icons/hicolor/scalable/apps/$(ID).svg"

flatpak:
	packaging/flatpak/build.sh

appimage:
	packaging/appimage/build.sh

release:
	packaging/release.sh "$(VERSION)"
