PREFIX ?= /usr/local
SYSCONFDIR ?= /etc
UNITDIR ?= $(SYSCONFDIR)/systemd/system
SBIN = $(wildcard sbin/dibs-*)
PYTHON ?= python3

.PHONY: install test lint

install:
	install -d $(DESTDIR)$(PREFIX)/bin $(DESTDIR)$(PREFIX)/sbin $(DESTDIR)$(PREFIX)/share/dibs $(DESTDIR)$(SYSCONFDIR)/dibs $(DESTDIR)$(UNITDIR)
	install -m 755 bin/dibs $(DESTDIR)$(PREFIX)/bin/dibs
	install -m 755 $(SBIN) $(DESTDIR)$(PREFIX)/sbin/
	install -m 644 web/index.html sql/schema.sql slurm/job_submit.lua $(DESTDIR)$(PREFIX)/share/dibs/
	cp -r examples $(DESTDIR)$(PREFIX)/share/dibs/
	install -m 644 systemd/* $(DESTDIR)$(UNITDIR)/

test:
	$(PYTHON) -m pytest -q test/*.py

lint:
	ruff check .
	ruff format --check .
	bash -n sbin/dibs-maint
	sh -n sbin/dibs-beat-recv
