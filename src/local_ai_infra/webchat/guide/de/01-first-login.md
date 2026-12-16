# Erste Anmeldung {#first-login}

Ihr Administrator legt Ihr Konto an. Sie erhalten entweder:

- einen **Einladungslink** (`/_auth/link/...`): Öffnen Sie ihn, wählen Sie Ihr Passwort und melden Sie sich dann an. Der
  Link funktioniert einmal und läuft ab (standardmäßig nach 48 Stunden); fordern Sie einen neuen an, wenn er abgelaufen ist;
- oder ein **temporäres Passwort**: Melden Sie sich damit an und wählen Sie sofort Ihr eigenes Passwort (der
  Chat verlangt dies vor allem anderen).

Melden Sie sich mit Ihrem **Benutzernamen oder Ihrer E-Mail-Adresse** und Ihrem Passwort an. Nach fünf falschen
Versuchen wird die Anmeldung für eine Weile gesperrt (die Wartezeit verdoppelt sich jedes Mal); das schützt Ihr
Konto vor dem Erraten von Passwörtern.
<!-- if mfa -->

Wenn Ihr Konto einen zweiten Faktor erfordert, fragt die Anmeldung nach dem Passwort einen 6-stelligen Code ab
(siehe [Zwei-Faktor-Authentifizierung](#two-factor-authentication)).
<!-- endif -->

Ihre Sitzung endet nach einer Zeit der Inaktivität und in jedem Fall nach einigen Stunden: Melden Sie sich dann
erneut an. Verwenden Sie **Abmelden** (oben rechts, auf kleinen Bildschirmen im Benachrichtigungsbereich) an einem gemeinsam genutzten Computer.
<!-- if sso -->

## Mit SSO anmelden {#sign-in-with-sso}

Ihre Organisation kann Ihnen auch die Anmeldung über ihren eigenen Identitätsanbieter ermöglichen (Single Sign-on).
Die Anmeldeseite zeigt dann eine Schaltfläche **Anmelden mit ...** mit dem Namen Ihrer Organisation:

1. Wählen Sie **Anmelden mit ...**. Ihr Browser wechselt zur Anmeldeseite Ihrer Organisation.
2. Melden Sie sich dort wie gewohnt an (mit deren zweitem Faktor, falls verlangt).
3. Sie kehren angemeldet zum Chat zurück. Bei Ihrer ersten Anmeldung wird Ihr Konto aus den
   Angaben des Identitätsanbieters angelegt (Name, E-Mail-Adresse, Gruppen).

Mit Single Sign-on gilt:

- Sie haben **kein Chat-Passwort**: Ändern Sie Ihr Passwort oder setzen Sie es zurück bei Ihrer Organisation
  (die Passwortseiten des Chats gelten nicht für Sie);
- Ihr Name und Ihre E-Mail-Adresse stammen vom Identitätsanbieter und werden bei jeder Anmeldung aktualisiert;
- wenn Sie sich **abmelden**, kann der Chat auch Ihre Sitzung beim Identitätsanbieter beenden;
- beim Erstellen eines persönlichen API-Tokens oder beim Deaktivieren des zweiten Faktors müssen Sie sich erneut
  per Single Sign-on anmelden, wenn Ihre letzte Anmeldung mehr als einige Minuten zurückliegt.

Meldet der Chat, dass bereits ein Konto mit Ihrer E-Mail-Adresse existiert, hatten Sie bisher ein lokales
Chat-Konto: Bitten Sie Ihren Administrator, es mit Ihrer Single-Sign-on-Identität zu verknüpfen (Ihre
Unterhaltungen und Tokens bleiben erhalten). Wird Ihnen der Zugang verweigert, gehört Ihr Konto möglicherweise keiner Gruppe an,
die den Chat nutzen darf: Wenden Sie sich an Ihren Administrator.
<!-- endif -->
