<!-- if tokens -->
# Installare e collegare i client a riga di comando {#install-and-connect-cli-clients}

Lo strumento `local-ai` installa client di IA a riga di comando (OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue; Claude Code in via sperimentale) sul Suo computer
con pochi comandi. Non richiede diritti di amministratore: tutto viene installato nella Sua directory
home.

**1. Crei un token API personale** in [Il mio account](/_auth/account): un token per computer,
con una validità breve. Lo copi: viene mostrato una sola volta.

**2. Installi lo strumento** (Linux o macOS; su Windows usi WSL2). Se lo strumento non è pubblicato,
l'amministratore Le indicherà quale sorgente di pacchetti usare.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. Acceda** da un terminale e incolli il token quando richiesto (il testo digitato non viene mostrato). Lo strumento
elenca quindi i modelli che il Suo account può usare.

```sh
local-ai clients login --server https://<server>
```

Se il server usa un'autorità di certificazione privata, aggiunga `--fetch-ca`: lo strumento mostra
l'impronta SHA-256 dell'autorità. Digiti `yes` solo se corrisponde a quella fornita dall'amministratore
(o a quella indicata in Il mio account, quando il Suo browser considera già attendibile questo sito).

**4. Installi i client** solo per il Suo utente, con il metodo ufficiale di ciascun fornitore. Gli strumenti
mancanti (Node.js, uv, curl...) vengono elencati con la relativa pagina di download ufficiale. Gli script di
installazione dei fornitori vengono eseguiti solo dopo la Sua conferma.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. Configuri** un client con un modello a Lei consentito, poi lo **verifichi**.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. Lo avvii** tramite il relativo script di avvio, che legge il Suo token all'avvio: `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local`...

I passaggi da 3 a 5 in un unico comando guidato: `local-ai clients setup --server https://<server>`.

**Buone pratiche.** Non incolli mai il token in una chat, in un ticket o in un repository, e non lo digiti mai
su una riga di comando. Quando scade, ne crei uno nuovo ed esegua di nuovo `local-ai clients login`.
Se perde un computer, **revochi** il relativo token in Il mio account: `local-ai clients logout`
elimina solo la copia locale.

**Errori comuni.** *401*: il token è scaduto o è stato revocato (ne crei uno nuovo). *403*: il
modello non è consentito per il Suo account, oppure l'account è disattivato. *429*: troppe richieste,
attenda un momento. *Errore di certificato (TLS)*: esegua `local-ai clients login --fetch-ca`.

L'amministratore dispone della guida completa (`docs/users/cli-quickstart.md` nella documentazione
di local-ai): tutti i client, risoluzione dei problemi, script e CI.
<!-- endif -->
