<!-- if tokens -->
# Ihr Konto mit einem CLI-Client nutzen {#use-your-account-from-a-cli-client}

Mit einem **persönlichen API-Token** kann ein Kommandozeilen- oder IDE-Client (OpenCode, Aider, Codex, Continue,
Zed...) die für Ihr Konto freigegebenen Modelle über die OpenAI-kompatible API des Servers nutzen.

1. Öffnen Sie [Mein Konto](/_auth/account), Abschnitt **Persönliche API-Tokens**.
2. Geben Sie dem Token eine Bezeichnung (zum Beispiel `laptop opencode`) und eine Gültigkeitsdauer (die kürzeste
   sinnvolle), bestätigen Sie mit Ihrem Passwort und erstellen Sie es.
3. **Kopieren Sie das Token jetzt**: Es wird nur einmal angezeigt. Die Seite zeigt außerdem den API-Endpunkt
   (`https://<server>:8443/v1`) und eine sofort einsetzbare Konfiguration:

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

Das Token handelt **in Ihrem Namen**: Halten Sie es geheim und committen Sie es niemals. **Widerrufen** Sie es, wenn Sie es nicht mehr
verwenden oder wenn es offengelegt worden sein könnte ("Alle meine Tokens widerrufen" mit einem Klick). Tokens laufen
von selbst ab und funktionieren sofort nicht mehr, wenn Ihr Konto deaktiviert wird.

Verwendet der Server eine private Zertifizierungsstelle, bitten Sie Ihren Administrator um deren
Stammzertifikat und fügen Sie es dem Zertifikatsspeicher Ihres Systems hinzu (oder übergeben Sie `--ca-file`).
<!-- endif -->
