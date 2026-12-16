<!-- if tokens -->
# Uw account gebruiken vanuit een CLI-client {#use-your-account-from-a-cli-client}

Met een **persoonlijk API-token** kan een opdrachtregel- of IDE-client (OpenCode, Aider, Codex, Continue,
Zed...) de modellen gebruiken die voor uw account zijn toegestaan, via de OpenAI-compatibele API van de server.

1. Open [Mijn account](/_auth/account), sectie **Persoonlijke API-tokens**.
2. Geef het token een label (bijvoorbeeld `laptop opencode`) en een geldigheidsduur (de kortste
   die nog bruikbaar is), bevestig met uw wachtwoord en maak het aan.
3. **Kopieer het token nu**: het wordt maar één keer getoond. De pagina toont ook het API-endpoint
   (`https://<server>:8443/v1`) en een kant-en-klare configuratie:

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

Het token handelt **namens u**: houd het geheim en commit het nooit. **Trek het in** wanneer u het niet meer
gebruikt of als het mogelijk is uitgelekt ("Al mijn tokens intrekken" met één klik). Tokens verlopen
vanzelf en werken direct niet meer wanneer uw account wordt uitgeschakeld.

Als de server een eigen certificeringsinstantie gebruikt, vraag uw beheerder dan om het
rootcertificaat en voeg het toe aan het vertrouwde certificaatarchief van uw systeem (of gebruik `--ca-file`).
<!-- endif -->
