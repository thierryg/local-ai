<!-- if mfa -->
# Double authentification {#two-factor-authentication}

Un second facteur protège votre compte même si votre mot de passe a fuité : après le mot de passe, la
connexion demande un code à 6 chiffres fourni par une application d'authentification (toute application TOTP : Aegis, FreeOTP,
Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden...).

## Mise en place {#set-it-up}

1. Ouvrez [Mon compte](/_auth/account) et choisissez **Activer la double authentification** (lorsque
   votre administrateur l'exige, le chat vous envoie sur cette page juste après la connexion).
2. Scannez le QR code avec votre application, ou saisissez le secret affiché en dessous.
3. Saisissez le code à 6 chiffres affiché par l'application pour confirmer.
4. **Enregistrez les codes de secours** affichés une seule fois : chacun remplace un code une seule fois, si votre
   téléphone est perdu ou en panne. Conservez-les dans un gestionnaire de mots de passe ou sur papier, pas sur le téléphone.

## Codes de secours et téléphone perdu {#recovery-codes-and-a-lost-phone}

Lorsque le code est demandé, vous pouvez saisir un code de secours à la place du code à 6 chiffres. Depuis
[Mon compte](/_auth/account), vous pouvez générer de nouveaux codes de secours (les anciens cessent alors de
fonctionner). Sans le téléphone et sans codes de secours, demandez à votre administrateur de réinitialiser
votre second facteur.

## Désactivation {#turn-it-off}

Lorsqu'elle est facultative pour vous, [Mon compte](/_auth/account) vous permet de la désactiver (mot de passe et
code actuel requis). Lorsque votre administrateur ou votre groupe l'exige, elle ne peut pas être
désactivée.
<!-- endif -->
