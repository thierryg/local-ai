<!-- if tokens -->
# CLI-Clients installieren und verbinden {#install-and-connect-cli-clients}

Das Tool `local-ai` richtet KI-Clients für die Kommandozeile (OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue; Claude Code experimentell) mit wenigen Befehlen auf Ihrem eigenen Computer ein.
Es benötigt keine Administratorrechte: Alles wird in Ihrem Home-Verzeichnis
abgelegt.

**1. Erstellen Sie ein persönliches API-Token** unter [Mein Konto](/_auth/account): ein Token pro Computer,
mit kurzer Gültigkeitsdauer. Kopieren Sie es: Es wird nur einmal angezeigt.

**2. Installieren Sie das Tool** (Linux oder macOS; unter Windows verwenden Sie WSL2). Ist das Tool nicht veröffentlicht,
teilt Ihnen Ihr Administrator mit, welche Paketquelle Sie verwenden sollen.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. Melden Sie sich** in einem Terminal an und fügen Sie das Token ein, wenn Sie dazu aufgefordert werden (die Eingabe ist verborgen). Das Tool
listet anschließend die Modelle auf, die Ihr Konto nutzen darf.

```sh
local-ai clients login --server https://<server>
```

Verwendet der Server eine private Zertifizierungsstelle, ergänzen Sie `--fetch-ca`: Das Tool zeigt den
SHA-256-Fingerabdruck der Zertifizierungsstelle an. Geben Sie `yes` nur ein, wenn er mit dem übereinstimmt, den Ihr Administrator
Ihnen genannt hat (oder mit dem unter Mein Konto, wenn Ihr Browser dieser Website bereits vertraut).

**4. Installieren Sie die Clients** nur für Ihren Benutzer, jeweils mit der offiziellen Methode des Herstellers. Fehlende
Tools (Node.js, uv, curl...) werden mit ihrer offiziellen Download-Seite aufgeführt. Installationsskripte der Hersteller
werden erst nach Ihrer Bestätigung ausgeführt.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. Konfigurieren** Sie einen Client mit einem für Sie freigegebenen Modell und **testen** Sie ihn anschließend.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. Starten** Sie ihn über seinen Wrapper, der Ihr Token beim Start einliest: `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local`...

Die Schritte 3 bis 5 in einem geführten Befehl: `local-ai clients setup --server https://<server>`.

**Bewährte Vorgehensweise.** Fügen Sie das Token niemals in einen Chat, ein Ticket oder ein Repository ein, und geben Sie es niemals
auf einer Kommandozeile ein. Wenn es abläuft, erstellen Sie ein neues und führen Sie `local-ai clients login`
erneut aus. Geht ein Computer verloren, **widerrufen** Sie dessen Token unter Mein Konto: `local-ai clients logout`
löscht nur die lokale Kopie.

**Häufige Fehler.** *401*: Das Token ist abgelaufen oder wurde widerrufen (erstellen Sie ein neues). *403*: Das
Modell ist für Ihr Konto nicht freigegeben, oder das Konto ist deaktiviert. *429*: zu viele Anfragen,
warten Sie einen Moment. *Zertifikatsfehler (TLS)*: Führen Sie `local-ai clients login --fetch-ca` aus.

Ihr Administrator verfügt über die vollständige Anleitung (`docs/users/cli-quickstart.md` in der Dokumentation
von local-ai): alle Clients, Fehlerbehebung, Skripte und CI.
<!-- endif -->
