<!-- if mfa -->
# Autenticazione a due fattori {#two-factor-authentication}

Un secondo fattore protegge il Suo account anche se la password viene divulgata: dopo la password,
l'accesso richiede un codice di 6 cifre generato da un'app di autenticazione (qualsiasi app TOTP: Aegis, FreeOTP,
Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden...).

## Configurazione {#set-it-up}

1. Apra [Il mio account](/_auth/account) e scelga **Attiva l'autenticazione a due fattori** (quando
   l'amministratore la rende obbligatoria, la chat La porta su questa pagina subito dopo l'accesso).
2. Scansioni il codice QR con l'app oppure digiti il codice segreto mostrato sotto.
3. Inserisca il codice di 6 cifre mostrato dall'app per confermare.
4. **Salvi i codici di recupero**, mostrati una sola volta: ciascuno sostituisce un codice una sola volta, se il
   telefono viene perso o si guasta. Li conservi in un gestore di password o su carta, non sul telefono.

## Codici di recupero e telefono smarrito {#recovery-codes-and-a-lost-phone}

Quando viene richiesto il codice, può digitare un codice di recupero al posto del codice di 6 cifre. Da
[Il mio account](/_auth/account) può generare nuovi codici di recupero (quelli precedenti smettono di
funzionare). Senza il telefono e senza codici di recupero, chieda all'amministratore di reimpostare
il Suo secondo fattore.

## Disattivazione {#turn-it-off}

Quando per Lei è facoltativa, [Il mio account](/_auth/account) consente di disattivarla (sono richiesti la password e un
codice attuale). Quando l'amministratore o il Suo gruppo la rendono obbligatoria, non può essere
disattivata.
<!-- endif -->
