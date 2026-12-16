<!-- if mfa -->
# Zwei-Faktor-Authentifizierung {#two-factor-authentication}

Ein zweiter Faktor schützt Ihr Konto auch dann, wenn Ihr Passwort bekannt wird: Nach dem Passwort
fragt die Anmeldung einen 6-stelligen Code aus einer Authenticator-App ab (jede TOTP-App: Aegis, FreeOTP,
Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden...).

## Einrichten {#set-it-up}

1. Öffnen Sie [Mein Konto](/_auth/account) und wählen Sie **Zwei-Faktor-Authentifizierung aktivieren** (wenn
   Ihr Administrator sie vorschreibt, leitet der Chat Sie direkt nach der Anmeldung auf diese Seite).
2. Scannen Sie den QR-Code mit Ihrer App oder geben Sie den darunter angezeigten geheimen Schlüssel ein.
3. Geben Sie zur Bestätigung den 6-stelligen Code ein, den die App anzeigt.
4. **Speichern Sie die Wiederherstellungscodes**, die nur einmal angezeigt werden: Jeder ersetzt einmalig einen Code, wenn Ihr
   Telefon verloren geht oder defekt ist. Bewahren Sie sie in einem Passwort-Manager oder auf Papier auf, nicht auf dem Telefon.

## Wiederherstellungscodes und verlorenes Telefon {#recovery-codes-and-a-lost-phone}

Bei der Codeabfrage können Sie statt des 6-stelligen Codes einen Wiederherstellungscode eingeben. Unter
[Mein Konto](/_auth/account) können Sie neue Wiederherstellungscodes erzeugen (die alten verlieren
ihre Gültigkeit). Ohne Telefon und ohne Wiederherstellungscodes bitten Sie Ihren Administrator, Ihren
zweiten Faktor zurückzusetzen.

## Deaktivieren {#turn-it-off}

Wenn sie für Sie optional ist, können Sie sie unter [Mein Konto](/_auth/account) deaktivieren (Passwort und ein
aktueller Code erforderlich). Wenn Ihr Administrator oder Ihre Gruppe sie vorschreibt, kann sie nicht
deaktiviert werden.
<!-- endif -->
