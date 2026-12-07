# Migration v2 → v3

v3 ist ein **uv-only Release** mit Säuberung von Junior-Code-Mustern und kritischen Security-Fixes. Das `project.json`-Format ist unverändert — bestehende ViUR-Projekte laufen ohne Anpassung mit v3.

## TL;DR

| Was | Aktion |
|---|---|
| `project.json` | nichts zu tun, gleiches Format; die CLI trägt beim ersten Lauf `cli-version` ein und stellt veraltete Build-Kommandos um |
| Pipfile / pipenv | einmalig auf uv migrieren (siehe unten) |
| `viur package install <X>` | weiter funktional, aber **deprecated, Entfernung in v4.0** — auf `viur <X> install` umstellen |
| Sonstige Befehle (`viur run/build/cloud/env/check`) | unverändert |

## Voraussetzung — uv installieren

Folge der offiziellen Anleitung: <https://docs.astral.sh/uv/getting-started/installation/>.

Mindestversion: `0.9.15` (wird vom CLI beim Start geprüft, wenn deine Version niedriger ist erscheint eine Warnung).

## Pipenv → uv für bestehende Projekte

Wenn dein Projekt noch `Pipfile` / `Pipfile.lock` benutzt, übernimmt das offizielle [`migrate-to-uv`](https://github.com/mkniewallner/migrate-to-uv) die komplette Konvertierung — keine manuelle Übersetzung von Sektionen nötig.

```bash
# 1. Im Projekt-Root: Pipfile + Pipfile.lock automatisch in
#    pyproject.toml + uv.lock konvertieren (alte Files werden entfernt)
uvx migrate-to-uv

# 2. Venv anlegen + dependencies (inkl. dev-Group) installieren
uv sync --dev
```

`viur-cli` selbst wird anschließend als Dev-Dependency installiert:

```bash
uv add --dev viur-cli
```

## Befehlsumstellung

Die alten `viur package install <kind>` / `viur package update <kind>` Aufrufe bleiben in v3 funktional, drucken aber eine Deprecation-Warnung auf stderr. **In v4.0 werden sie entfernt.**

| Alt | Neu |
|---|---|
| `viur package install admin` | `viur admin install` |
| `viur package install admin 4.0.8` | `viur admin install 4.0.8` |
| `viur package update admin` | `viur admin update` |
| `viur package install vi` | `viur vi install` |
| `viur package install scriptor` | `viur scriptor install` |
| `viur package install all` | `viur admin install && viur scriptor install` |

In Skripten / `mise.toml`-Tasks / CI-Pipelines die alten Aufrufe finden und ersetzen reicht.

Build-Kommandos in der `project.json` stellt die CLI beim Laden selbst um: `viur package install admin|vi|scriptor ...` wird zu `viur <komponente> install ...`, auch innerhalb eines längeren Shell-Kommandos. `viur package install all` wird zu `viur admin install && viur scriptor install`. Bei `all` ausgenommen sind Einträge mit einer expliziten Version außer `latest` und solche, in denen der Aufruf Teil eines längeren Shell-Kommandos ist: die bleiben stehen und müssen von Hand umgestellt werden. `viur package update ...` wird nicht umgestellt.

## Security-Hinweise (was sich intern geändert hat)

v3 hat die `os.system`- und `shell=True`-Aufrufe der Cloud-Befehle (Deploy, Copy, Backup) durch argv-Listen ersetzt. `viur run`, die Build-Schritte und eigene `audit`-Kommandos laufen weiter über eine Shell. **Für End-User unsichtbar**, aber relevant für CI-Sicherheit:

- Bucket-Namen / Projekt-IDs / Profile-Namen die in deinem `project.json` oder via `click.prompt` reinkommen werden in den `viur cloud ...`-Befehlen nicht mehr durch eine Shell interpretiert. Deploy-Pfade sind robust gegen Sonderzeichen.
- `viur run` benutzt für die gcloud-Auth-Abfrage jetzt die `requests`-Library statt einer Shell-`curl`-Pipe.
- `viur check` wechselte von `pipenv check` (v2) auf das von der PyPA gepflegte `pip-audit` (mit OSV-Datenbank).

Wenn du in CI bisher `--skip_checks` gesetzt hattest: das kannst du jetzt entfernen, der Check funktioniert. Er besteht aber nur, was er auch prüfen kann: `uvx` muss vorhanden sein, für npm-/pnpm-Builds auch `npm` bzw. `pnpm` (pnpm ab 11.28.13 bzw. 12.22.0), und `<distribution_folder>/requirements.txt` muss gepinnt und vollständig gehasht sein (das schreibt `viur update requirements`). Besteht der Check nicht, fragt `viur cloud deploy app` nach, ob es weitergehen soll. `viur check` selbst endet immer mit Exit-Code 0, das Ergebnis steht nur in der Ausgabe.

## Warum ein Major-Release

- **uv only** — Pipfile-Support ist weg. Wer noch nicht migriert ist muss das tun.
- **Veraltete Cloud-Function-Deploy-Syntax** wurde stillschweigend gefixt. Wenn dein `project.json` Cloud-Functions definiert: nochmal mit `viur cloud deploy cloudfunction` testen, das gcloud-Argument-Format wurde leicht angepasst (z.B. `--region=...` statt `--region='...'`).
- **Entry-Point in `pyproject.toml`** ist intern auf `viur_cli.cli:main` gewechselt. Wer den Entry-Point nicht selbst patcht: nichts zu tun.

## Wenn du auf v2 bleiben willst

```bash
uv add --dev "viur-cli<3"
```

v2.x bleibt auf PyPI installierbar. Aktive Wartung gibt es nicht mehr (nur kritische Security-Patches nach Maintainer-Ermessen).

## Hilfe

Wenn ein Befehl nach der Umstellung anders reagiert als erwartet — vergleich den `--help`-Output zwischen v2 und v3:

```bash
uvx --from "viur-cli<3" viur <befehl> --help   # v2-Verhalten
uvx --from viur-cli viur <befehl> --help       # v3-Verhalten
```

Bug-Reports und Migrations-Probleme: <https://github.com/viur-framework/viur-cli/issues>.
