# Contributing

Issues in Polish and English are welcome. Use fictional entity IDs. For sensitive problems use [private disclosure](SECURITY.md). Keep PRs focused and add a regression test for behavior changes. Review source boundaries and recovery before suggesting any destructive operation.

## Development

Use an isolated Linux x86-64 host with Python 3.14 and venv or uv, Node 26, npm, Chrome stable with sandbox support, GNU Make, Docker Compose v2, curl, OpenSSL and Bash. Only run code you trust. Tests use disposable internal networks and generated credentials. Never supply a production database or mount your HA config.

| Command | Scope |
| --- | --- |
| `make setup` | Install pinned development tools and dependencies locally |
| `make check` | Python, JS, workflow lint, translation validation, unit tests, simulated terminal, ZIP and secret scan |
| `make test-pr` | Check and smoke test on minimum Core |
| `make test-ui` | Offline Playwright fixtures at 390 and 1280 pixels |
| `make test-core HA=2026.11.0 DB=sqlite INFLUX=off` | One isolated environment. Alternatives include mariadb and v1 |
| `make test-merge` | Panel, minimum and latest supported Core, restart and restore |
| `make hassfest` | Validate local files with the pinned validator image |
| `make test-release` | All supported combinations, negative case, restart, restoration and synthetic language |
| `make release VERSION=1.0.0-beta.1` | Clean checkout only. Produce local ZIP, SHA-256 and release notes. No push or tag |
| `make clean-test RUN_ID=0123456789abcdef` | Replace the example with the ID printed by an interrupted test |

Database images are pinned in compose.yaml and Core images in tests/matrix.json. Check the browser version with `google-chrome --version`. Keep Docker storage available for multiple Core releases. The restart test generates its own data. To exercise a previous trusted release use `make test-core MODE=upgrade OLD_ZIP=/absolute/path/to/previous.zip HA=2026.12.2`. Do not upload private packages. The terminal suite uses executable doubles. A successful test cannot certify real HA OS maintenance.

## Translate the README

You can translate the documentation independently of the integration. Use [README.md](README.md) as the English source. Save your translation in the repository root as `README.<language>.md`, using a lowercase language tag such as `README.de.md` or `README.pt-br.md`.

Update the language row below the title in every README. Use each language’s own name and uppercase code, for example `[🇩🇪 Deutsch (DE)](README.de.md)`. Keep the same order across files and show the current language in bold without a link. Flags are optional. Check links and translated heading anchors in the GitHub preview. Preserve all safety warnings and version requirements.

## Translate the integration

From the repository root, copy these English dictionaries for German, for example.

```sh
base=custom_components/history_cleaner
cp "$base/translations/en.json" "$base/translations/de.json"
cp "$base/ui/translations/en.json" "$base/ui/translations/de.json"
cp tools/terminal/en.json tools/terminal/de.json
```

Translate values only. Keep keys, placeholders, shell variables, escapes and the literal confirmation keyword `NAPRAW`. Use lowercase filenames. The panel loads English, then the base language, then regional overrides. Home Assistant controls its own wizard language and the shared sidebar uses the server language. Run `python3 tools/terminal.py` to generate the terminal resources. Run `make check` and `make test-ui`. Install the test ZIP in a lab, switch your HA profile language and check setup, dates, selection preview, warnings and narrow screens. Submit only the language files and their generated TXT resources. No code registration is needed.

## Review and release

Every PR targets main. The quick job runs first. A maintainer checks changes to workflows, dependencies and tests before approving the protected pre-merge environment. New commits require fresh checks. Do not merge until history-cleaner-ci succeeds. HACS Action reads public metadata and requires a published repository. See [the maintainer checklist](docs/maintainers.md).
