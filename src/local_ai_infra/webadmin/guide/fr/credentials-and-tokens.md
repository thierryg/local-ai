# Identifiants et jetons {#credentials-and-tokens}

**Identifiants** (`/admin/credentials`) liste tous les identifiants que local-ai stocke ou lit,
avec leur chemin de stockage et les actions disponibles. Les valeurs secrètes ne sont jamais réaffichées :
un nouveau jeton est affiché une seule fois à sa création, et les secrets stockés dans des fichiers sont en écriture seule.

| Identifiant | Emplacement | Actions |
|---|---|---|
| Administrateurs de la console | `/etc/local-ai/web/admins.json` (Argon2id) | créer, changer le mot de passe, réinitialiser le second facteur, supprimer (jamais le dernier) |
| Utilisateurs du chat | `/etc/local-ai/chat/users.json` | voir [Utilisateurs et groupes du chat](/admin/guide/chat-users-and-groups) |
| Jetons d'API personnels | `/etc/local-ai/tokens/api-tokens.json` (empreintes SHA-256) | créer pour un utilisateur, révoquer, tout révoquer |
| Jetons d'API clients | même fichier | créer, révoquer |
| Jeton de la passerelle du chat | `/etc/local-ai/tokens/chat-gateway.token` | renouveler (redémarre le service de chat) |
| Jeton d'amorçage | `/etc/local-ai/tokens/api.token` | renouveler (redémarre le frontal de l'API et les runtimes) |
| Jeton Hugging Face, clé d'API NVD, jeton GitHub, mot de passe SMTP | fichiers sous `/etc/local-ai/` | remplacer, effacer |
| Clés privées TLS | jamais affichées | voir **Certificats** |

## Jetons d'API personnels {#personal-api-tokens}

Un utilisateur du chat peut détenir des jetons personnels pour des clients en ligne de commande et des IDE. Chaque jeton expire
(`chat.personal_token_max_days`, 90 jours par défaut) et un utilisateur détient au plus
`chat.personal_token_max_per_user` jetons actifs. À chaque requête, le frontal de l'API vérifie
que le propriétaire existe toujours et qu'il est activé, et applique les modèles autorisés pour ce propriétaire. L'utilisation
apparaît sous la forme `chat:<username>`.

## Jetons d'API clients {#client-api-tokens}

Pour les outils partagés et l'automatisation. Privilégiez un jeton par client et par poste de travail, afin de pouvoir
en révoquer un sans perturber les autres. Les jetons de portée administrateur donnent accès à
l'API d'automatisation `/admin/api`.

## Renouvellement {#rotation}

Renouvelez un secret lorsqu'une personne qui y avait accès s'en va, lorsqu'il a pu fuiter, et
périodiquement. Le renouvellement d'un jeton de service s'exécute sous forme de tâche : suivez-la sur **Tâches**.

Version détaillée : `docs/administration/credentials.md`.
