# Invitations et SMTP {#invitations-and-smtp}

La console envoie des e-mails pour les invitations aux comptes du chat, les liens de réinitialisation du mot de passe et les avis
de sécurité (réinitialisation du second facteur). Configurez le serveur de messagerie sortant dans **SMTP**
(`/admin/smtp`).

## Paramètres {#settings}

| Champ | Remarques |
|---|---|
| Hôte, port | Votre relais, par ex. le port 587 (STARTTLS) ou 465 (TLS implicite) |
| Sécurité | `starttls` (par défaut), `tls` ou `none` (uniquement pour un relais situé sur cet hôte) |
| Nom d'utilisateur, mot de passe | Le mot de passe est en écriture seule : il n'est plus jamais réaffiché |
| Adresse d'expéditeur, nom d'expéditeur, adresse de réponse | Affichés aux destinataires |
| Vérifier TLS, fichier CA | La vérification des certificats est activée par défaut |

Les paramètres sont stockés dans `/etc/local-ai/smtp.yaml` et le mot de passe dans
`/etc/local-ai/secrets/smtp.password` (mode 0600). Utilisez **Envoyer un e-mail de test** après chaque
modification.

## Contenu d'un e-mail {#what-an-e-mail-contains}

- Invitation : l'adresse du chat, le nom d'utilisateur et un lien à usage unique valable
  `chat.link_ttl_hours` heures (48 par défaut).
- Réinitialisation du mot de passe : un lien à usage unique de même validité.
- Aucun e-mail ne contient jamais de mot de passe, de jeton ni de secret de second facteur.

Un nouveau lien remplace le précédent lien de l'utilisateur. Si l'envoi échoue, la console affiche l'erreur
et la consigne dans le journal d'audit ; rien n'est réessayé silencieusement.

## Sans SMTP {#without-smtp}

Créez plutôt les utilisateurs avec un mot de passe temporaire, et transmettez-le à l'utilisateur par un canal
distinct.

Version détaillée : `docs/administration/smtp.md`.
