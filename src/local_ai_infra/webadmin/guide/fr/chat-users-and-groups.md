# Utilisateurs et groupes du chat {#chat-users-and-groups}

Les utilisateurs du chat sont les personnes qui utilisent le chat web (« prompt web »). Ce ne sont **pas** des
administrateurs de la console et ils ne peuvent pas ouvrir cette console. Une seule liste de comptes sert toutes les interfaces de chat
(intégrée, Open WebUI, LibreChat) : `/etc/local-ai/chat/users.json`.

## Comptes {#accounts}

Ouvrez **Utilisateurs du chat** (`/admin/chat-users`). Un compte comporte un nom d'utilisateur, une adresse e-mail
(unique, utilisée pour se connecter et pour recevoir les liens), un prénom et un nom, des groupes, une liste facultative
de modèles autorisés et un indicateur facultatif « second facteur requis ».

Il existe deux façons de créer un utilisateur :

- **Invitation** (recommandée) : l'utilisateur reçoit un e-mail contenant un lien à usage unique pour choisir
  un mot de passe. Nécessite SMTP (voir [Invitations et SMTP](/admin/guide/invitations-and-smtp)).
- **Mot de passe temporaire** : saisissez-en un ou laissez la console le générer (affiché une seule fois). L'utilisateur
  doit le changer à sa première connexion. N'envoyez jamais de mot de passe par e-mail.

Actions possibles sur un utilisateur : modifier, désactiver / activer, envoyer un lien de réinitialisation du mot de passe, définir un mot de passe
temporaire, réinitialiser le second facteur (appareil perdu), révoquer les jetons d'API personnels, supprimer.

- **Désactiver** met fin aux sessions du navigateur et bloque les jetons d'API personnels dès la requête suivante ; le
  compte et ses jetons sont conservés.
- **Supprimer** retire le compte, son second facteur et ses liens en attente, et révoque ses
  jetons d'API personnels.

## Groupes {#groups}

Ouvrez **Groupes du chat** (`/admin/chat-groups`). Un groupe définit les modèles autorisés et peut exiger un
second facteur pour ses membres.

- La liste de modèles propre à un utilisateur, lorsqu'elle est définie, l'emporte sur celles des groupes.
- Sinon, l'utilisateur peut utiliser l'union des listes de ses groupes ; un membre d'un groupe sans restriction,
  ou qui n'appartient à aucun groupe, peut utiliser tous les modèles servis.

## Ligne de commande {#command-line}

La CLI reproduit la console sur le serveur :

```
sudo local-ai chat users list
sudo local-ai chat users add alice --email alice@example.org --first-name Alice --last-name Doe --group staff
sudo local-ai chat users invite alice
sudo local-ai chat users send-reset alice
sudo local-ai chat users reset-mfa alice
sudo local-ai chat users disable alice
sudo local-ai chat groups list
```

Version détaillée : `docs/administration/chat-users.md`.
