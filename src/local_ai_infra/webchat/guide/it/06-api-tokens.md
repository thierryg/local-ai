<!-- if tokens -->
# Usare il proprio account da un client a riga di comando {#use-your-account-from-a-cli-client}

Un **token API personale** consente a un client a riga di comando o a un IDE (OpenCode, Aider, Codex, Continue,
Zed...) di usare i modelli autorizzati per il Suo account, tramite l'API compatibile con OpenAI del server.

1. Apra [Il mio account](/_auth/account), sezione **Token API personali**.
2. Assegni al token un'etichetta (ad esempio `laptop opencode`) e una validità (la più breve
   utile), confermi con la password e lo crei.
3. **Copi subito il token**: viene mostrato una sola volta. La pagina mostra anche l'endpoint dell'API
   (`https://<server>:8443/v1`) e una configurazione pronta all'uso:

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

Il token agisce **a Suo nome**: lo tenga segreto e non lo inserisca mai in un commit. Lo **revochi** quando smette di
usarlo o se potrebbe essere stato divulgato ("Revoca tutti i miei token" con un clic). I token scadono
automaticamente e smettono subito di funzionare quando il Suo account viene disattivato.

Se il server usa un'autorità di certificazione privata, chieda all'amministratore il relativo certificato
radice e lo aggiunga all'archivio dei certificati attendibili del sistema (oppure usi `--ca-file`).
<!-- endif -->
