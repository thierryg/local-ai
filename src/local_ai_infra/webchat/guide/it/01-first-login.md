# Primo accesso {#first-login}

Il Suo account viene creato dall'amministratore. Riceverà:

- un **link di invito** (`/_auth/link/...`): lo apra, scelga la password e poi acceda. Il
  link funziona una sola volta e scade (48 ore per impostazione predefinita); ne chieda uno nuovo se è scaduto;
- oppure una **password temporanea**: acceda con questa, poi scelga subito la Sua password (la
  chat la richiede prima di qualsiasi altra cosa).

Acceda con il Suo **nome utente o il Suo indirizzo e-mail** e la Sua password. Dopo cinque tentativi
errati l'accesso viene bloccato per un certo tempo (l'attesa raddoppia ogni volta); questo protegge il Suo
account dai tentativi di indovinare la password.
<!-- if mfa -->

Se il Suo account richiede un secondo fattore, dopo la password viene chiesto un codice di 6 cifre
(vedere [Autenticazione a due fattori](#two-factor-authentication)).
<!-- endif -->

La sessione termina dopo un periodo di inattività e, in ogni caso, dopo alcune ore: acceda
di nuovo. Usi **Esci** (in alto a destra, o nel pannello delle notifiche sugli schermi piccoli) su un computer condiviso.
<!-- if sso -->

## Accedere con SSO {#sign-in-with-sso}

La Sua organizzazione può anche consentirLe di accedere con il proprio provider di identità (single sign-on).
La pagina di accesso mostra allora un pulsante **Accedi con ...** con il nome della Sua organizzazione:

1. Scelga **Accedi con ...**. Il browser apre la pagina di accesso della Sua organizzazione.
2. Acceda lì come di consueto (con il relativo secondo fattore, se richiesto).
3. Torna alla chat con l'accesso effettuato. Al primo accesso il Suo account viene creato a partire
   dalle informazioni del provider di identità (nome, e-mail, gruppi).

Con il single sign-on:

- **non ha una password della chat**: cambi o reimposti la password presso la Sua organizzazione
  (le pagine della password della chat non La riguardano);
- il Suo nome e la Sua e-mail provengono dal provider di identità e vengono aggiornati a ogni accesso;
- quando sceglie **Esci**, la chat può anche terminare la Sua sessione presso il provider di identità;
- per creare un token API personale o disattivare il secondo fattore Le viene chiesto di accedere di nuovo
  con il single sign-on se l'ultimo accesso risale a più di qualche minuto prima.

Se la chat indica che esiste già un account con il Suo indirizzo e-mail, in precedenza aveva un account locale
della chat: chieda all'amministratore di collegarlo alla Sua identità single sign-on (le Sue
conversazioni e i Suoi token vengono mantenuti). Se l'accesso Le viene negato, il Suo account potrebbe non appartenere a un gruppo
autorizzato a usare la chat: si rivolga all'amministratore.
<!-- endif -->
