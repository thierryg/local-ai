# Double authentification {#two-factor-authentication}

Les administrateurs de la console comme les utilisateurs du chat peuvent protéger leur compte avec un mot de passe
à usage unique basé sur le temps (TOTP, RFC 6238) fourni par une application d'authentification.

## Administrateurs {#administrators}

La politique est définie par `web.admin_mfa` : `off`, `optional` (par défaut) ou `required`.

1. Ouvrez **Paramètres** et choisissez **Activer la double authentification**.
2. Scannez le QR code, ou saisissez le secret affiché en dessous, dans votre application d'authentification.
3. Saisissez le code à 6 chiffres pour confirmer.
4. Conservez les codes de secours affichés une seule fois ; chacun ne fonctionne qu'une fois.

À la connexion, la console demande ensuite un code après le mot de passe. Avec `required`, un
administrateur sans second facteur doit en enregistrer un à sa prochaine connexion. Un autre
administrateur peut réinitialiser un second facteur perdu depuis **Identifiants**.

## Utilisateurs du chat {#chat-users}

La politique est définie par `chat.mfa` : `off`, `optional` (par défaut) ou `required`. Un groupe ou un utilisateur peut
aussi l'exiger. Les utilisateurs enregistrent leur second facteur depuis la page de leur compte dans le chat. Si un utilisateur perd son
appareil, utilisez **Réinitialiser le second facteur** sur la page de l'utilisateur : celui-ci enregistre de nouveau un second facteur à sa prochaine
connexion, et il en est informé par e-mail lorsque SMTP est configuré.

## Bonnes pratiques {#good-practice}

- Maintenez l'horloge du serveur synchronisée (NTP) : les codes dépendent de l'heure.
- Les codes de secours sont aussi sensibles qu'un mot de passe.
