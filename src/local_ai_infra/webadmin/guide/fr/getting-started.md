# Prise en main {#getting-started}

La console d'administration gère un serveur local d'inférence IA : modèles, runtimes, clients de l'API,
utilisateurs du chat, identifiants et certificats. Elle est publiée par Caddy en HTTPS et seuls
les administrateurs peuvent s'y connecter.

## Premières étapes {#first-steps}

1. Connectez-vous avec le compte administrateur créé par le programme d'installation
   (`sudo local-ai web set-password --user admin` le crée ou le réinitialise sur le serveur).
2. Activez la double authentification pour votre compte dans **Paramètres** (voir
   [Double authentification](/admin/guide/two-factor)).
3. Consultez le **Tableau de bord** : runtimes actifs, utilisation du GPU et de la mémoire, requêtes récentes.
4. Installez ou changez de modèle dans **Modèles** et **Runtimes**.
5. Donnez les accès :
   - aux personnes qui utilisent le chat dans un navigateur : **Utilisateurs du chat** (voir
     [Utilisateurs et groupes du chat](/admin/guide/chat-users-and-groups)) ;
   - aux outils et aux scripts : un jeton d'API dans **Clients** ou **Identifiants**.

## Pages {#pages}

| Page | Rôle |
|---|---|
| Tableau de bord | État de santé, charge et métriques en direct |
| Inventaire | Inventaire matériel et logiciel du serveur |
| Modèles / Runtimes | Installer, changer et piloter les modèles et les runtimes d'inférence |
| Utilisation | Requêtes et tokens par client et par modèle |
| Clients | Étapes de configuration des agents de code et des clients de l'API, jetons d'API clients |
| Utilisateurs du chat / Groupes du chat | Comptes du chat web |
| Identifiants | Tous les identifiants au même endroit (jetons, mots de passe, clés) |
| Sécurité | Scans CVE, vérification des modèles, SBOM |
| Certificats | Certificats TLS des sites de la console, de l'API et du chat |
| Tâches | Actions de longue durée et leurs journaux |
| Paramètres | Votre mot de passe et votre second facteur, paramètres de la console (lecture seule) |

Chaque modification effectuée dans la console demande une confirmation lorsqu'elle est destructrice et est
consignée dans le journal d'audit (`/var/log/local-ai/web-audit.log`) sans aucun secret.

## Langue {#language}

La barre supérieure propose un sélecteur **Langue** (également sur la page de connexion). Votre
choix est enregistré dans votre compte administrateur et s'applique aussi aux e-mails qui vous
sont envoyés (alertes CVE). **Paramètres > Langue** propose **Automatique** (la langue du
navigateur, puis la langue par défaut du serveur) et affiche les langues par défaut de la console
et du chat, définies par l'installateur (ou sur le serveur avec `local-ai config set web.default_language ...`).
Les utilisateurs du chat choisissent leur propre langue ; vous pouvez la prédéfinir sur la page
d'un utilisateur, ce qui détermine la langue de l'e-mail d'invitation. La CLI, l'API JSON et les
journaux restent en anglais. Voir `docs/administration/i18n.md`.

## Référence {#reference}

La documentation détaillée se trouve dans le dossier `docs/administration/` du projet, par exemple
`docs/administration/web-console.md`.
