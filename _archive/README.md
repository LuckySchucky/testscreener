# Archiv – veraltete Workflow-Kopien

Diese drei Dateien lagen früher im Repo-Root:

- `update.yml` (alte Fassung von Update Screener Data)
- `news.yml` (alte Fassung von Kanal-News einlesen)
- `check.yml` (alte Fassung von Code Check)

Sie werden von GitHub Actions **nicht** ausgeführt – ausgeführt werden nur
`.github/workflows/update.yml`, `.github/workflows/news.yml` und
`.github/workflows/check.yml`.

Grund der Archivierung (Phase 2, P0): Die Root-Kopien waren inhaltlich
älter als die echten Workflows (andere Schedules, fehlende
Validierungs-/Kanal-News-/Telegram-Schritte, andere Commit-Dateilisten).
Beim manuellen Upload bestand die Gefahr, die neuen Workflows
versehentlich mit diesen alten Kopien zu überschreiben.

Nachweis, dass nichts darauf verweist: Im Code (`.py`, `.js`, `.html`,
`.md`, `.github/workflows/*.yml`) wird nur auf die Pfade unter
`.github/workflows/` verwiesen, nirgends auf die Root-Dateien (geprüft per
Textsuche vor dem Verschieben).

Diese Dateien nicht wieder in den Root oder nach `.github/workflows/`
hochladen. Maßgeblich ist allein `.github/workflows/`.
