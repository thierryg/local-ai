<!-- if tokens -->
# CLI-clients installeren en verbinden {#install-and-connect-cli-clients}

Met de tool `local-ai` installeert u met een paar opdrachten AI-clients voor de opdrachtregel (OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue; Claude Code experimenteel) op uw eigen computer.
U hebt geen beheerdersrechten nodig: alles komt in uw thuismap terecht.

**1. Maak een persoonlijk API-token aan** op [Mijn account](/_auth/account): één token per computer,
met een korte geldigheidsduur. Kopieer het: het wordt maar één keer getoond.

**2. Installeer de tool** (Linux of macOS; gebruik op Windows WSL2). Als de tool niet gepubliceerd is,
vertelt uw beheerder u welke pakketbron u moet gebruiken.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. Meld u aan** vanuit een terminal en plak het token wanneer daarom wordt gevraagd (de invoer is verborgen). De tool
toont daarna de modellen die uw account mag gebruiken.

```sh
local-ai clients login --server https://<server>
```

Als de server een eigen certificeringsinstantie gebruikt, voeg dan `--fetch-ca` toe: de tool toont de
SHA-256-vingerafdruk van de instantie. Typ alleen `yes` als die overeenkomt met de vingerafdruk die uw beheerder
u heeft gegeven (of met die op Mijn account, als uw browser deze site al vertrouwt).

**4. Installeer de clients** alleen voor uw eigen gebruiker, met de officiële methode van elke leverancier. Ontbrekende
tools (Node.js, uv, curl...) worden vermeld met hun officiële downloadpagina. Installatiescripts van leveranciers
worden pas uitgevoerd nadat u hebt bevestigd.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. Configureer** een client met een model dat voor u is toegestaan en **test** hem daarna.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. Start** hem via zijn wrapper, die uw token bij het opstarten inleest: `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local`...

Stap 3 tot en met 5 in één begeleide opdracht: `local-ai clients setup --server https://<server>`.

**Goede gewoonten.** Plak het token nooit in een chat, een ticket of een repository, en typ het nooit
op een opdrachtregel. Maak een nieuw token aan wanneer het verloopt en voer `local-ai clients login`
opnieuw uit. Bent u een computer kwijt, **trek** dan het token ervan **in** op Mijn account: `local-ai clients logout`
verwijdert alleen de lokale kopie.

**Veelvoorkomende fouten.** *401*: het token is verlopen of ingetrokken (maak een nieuw aan). *403*: het
model is niet toegestaan voor uw account, of het account is uitgeschakeld. *429*: te veel verzoeken,
wacht even. *Certificaatfout (TLS)*: voer `local-ai clients login --fetch-ca` uit.

Uw beheerder beschikt over de volledige handleiding (`docs/users/cli-quickstart.md` in de documentatie
van local-ai): alle clients, probleemoplossing, scripts en CI.
<!-- endif -->
