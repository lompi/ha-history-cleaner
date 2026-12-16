export PATH := $(CURDIR)/.tools:$(CURDIR)/.venv/bin:$(CURDIR)/node_modules/.bin:$(PATH)
VERSION ?= $(shell python3 -c 'import json;print(json.load(open("custom_components/history_cleaner/manifest.json"))["version"])')
ZIP = dist/history-cleaner-$(VERSION).zip
.PHONY: check setup package test-ui test-core test-pr test-merge test-release clean-test release hassfest clean-tree
check: package
	ruff check .
	ruff format --check .
	eslint custom_components
	prettier --check custom_components/history_cleaner/ui/*.js custom_components/history_cleaner/ui/*.css eslint.config.mjs
	actionlint .github/workflows/*.yml
	bash tests/test-influx-terminal.sh
	python3 -m unittest -q
	gitleaks dir . --redact --no-banner
	gitleaks git --redact --no-banner --log-opts="$${GIT_RANGE:---all}"
setup:
	bash tools/setup.sh
package:
	python3 tools/terminal.py --check
	python3 tools/release.py $(VERSION)
test-ui: package
	python3 tests/check_browser.py $(ZIP)
test-core: package
	timeout --kill-after=45 360 bash tools/lab.sh
test-pr: check
	MODE=smoke HA=2026.11.0 DB=sqlite INFLUX=off timeout --kill-after=45 360 bash tools/lab.sh
test-merge: test-ui
	python3 tools/matrix.py merge
test-release: check test-ui hassfest
	python3 tools/matrix.py release
	python3 tools/locale_test.py
	python3 tools/release.py $(VERSION) --verify
clean-test:
	bash tools/lab.sh clean
clean-tree:
	test -z "$$(git status --porcelain)"
	git rev-parse --verify HEAD
release: clean-tree test-release
	python3 tools/release.py $(VERSION) --verify --notes
hassfest:
	tar cf - custom_components hacs.json | docker run --rm -i --entrypoint sh ghcr.io/home-assistant/hassfest@sha256:21979164a54e845adcc8e9683fa8c58c88e5ded5ea2d9ae47c64e92c8fa041f5 -c 'tar xf - && /usr/src/homeassistant/script/hassfest/docker/entrypoint.sh'
