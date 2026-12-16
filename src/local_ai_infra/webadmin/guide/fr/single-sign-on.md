# Authentification unique (SSO) {#single-sign-on-sso}

Les utilisateurs du chat peuvent se connecter via le fournisseur d'identité (IdP) de votre organisation : Keycloak, ou
tout fournisseur OpenID Connect. L'authentification unique est **désactivée par défaut**. Les comptes locaux continuent de
fonctionner lorsque vous l'activez, sauf si vous en décidez autrement. La procédure complète (Keycloak pas à
pas, dépannage) se trouve dans `docs/administration/sso.md`.

## Activation {#turn-it-on}

1. Dans l'IdP, créez un **client OpenID Connect confidentiel** pour le chat. Définissez son
   URI de redirection sur l'**URI de redirection** affichée dans **Fournisseur d'identité (SSO)**
   (`https://<chat host>/_auth/sso/callback`).
2. Ouvrez **Fournisseur d'identité (SSO)** (section Accès) et renseignez l'URL de l'**émetteur** (issuer), l'**ID
   client** et le **secret client**. Le secret est en écriture seule : il est stocké dans un fichier en mode 0600
   et n'est plus jamais réaffiché.
3. Choisissez **Tester la découverte**. La page affiche les points d'accès et les clés de signature de l'IdP, ou la
   raison de l'échec.
4. Associez les groupes de l'IdP (ou ses rôles, notés `role:<name>`) aux groupes du chat, un par ligne :
   `staff = chat-users`. Les utilisateurs qui ne correspondent à aucune ligne sont refusés, sauf si vous autorisez les utilisateurs
   non associés ou définissez des groupes par défaut.
5. Utilisez **Aperçu** avec un exemple de contenu de jeton d'identité (ID token) pour vérifier le résultat avant d'enregistrer.
6. Cochez **Activé** et enregistrez. La page de connexion affiche immédiatement **Se connecter avec ...** ; le service
   de chat n'a pas besoin d'être redémarré.

## Comptes {#accounts}

- Lors de la première connexion SSO, le chat **crée le compte** à partir du jeton (nom d'utilisateur,
  prénom et nom, e-mail, groupes). À chaque connexion ultérieure, il met à jour le compte, identifié par l'identité
  dans l'IdP, de sorte qu'un changement d'e-mail dans l'IdP conserve le même compte.
- Un compte SSO n'a **pas de mot de passe local**. Les réinitialisations de mot de passe et les liens d'invitation ne
  s'y appliquent pas, et le nom et l'e-mail sont en lecture seule dans la console.
- Les groupes issus de l'association sont recalculés à chaque connexion. Les groupes que vous ajoutez à la main et
  que l'association ne gère pas sont conservés.
- **Désactiver** reste prioritaire : un compte désactivé ne peut pas se connecter, quoi qu'en dise l'IdP.
- Une adresse e-mail qui appartient déjà à un **compte local** est refusée et l'événement est audité (pas de prise de contrôle
  silencieuse). Sur la page de l'utilisateur, utilisez **Lier à l'identité SSO** avec le sujet de l'IdP (`sub`,
  l'ID de l'utilisateur dans Keycloak). **Délier** transforme de nouveau le compte en compte local sans
  mot de passe : envoyez ensuite un lien de réinitialisation. Les deux actions mettent fin aux sessions de l'utilisateur.

## Connexion locale et accès de secours {#local-login-and-break-glass}

**Autoriser la connexion locale** est activé par défaut. Lorsque vous le désactivez, seuls les **utilisateurs de
secours** (break-glass) que vous listez peuvent encore utiliser le formulaire de mot de passe, à l'adresse `/_auth/login?local=1`. Conservez au moins
un compte de secours doté d'un mot de passe robuste et d'un second facteur : c'est votre moyen d'accès lorsque
l'IdP est indisponible.

## Second facteur {#second-factor}

- `idp-or-local` (par défaut) : le chat ne demande pas son propre code lorsque l'IdP atteste une connexion
  forte (une valeur `acr` figurant dans **ACR requis**, ou une valeur `amr` telle que `otp`).
  Sinon, la politique de double authentification du groupe ou de l'utilisateur s'applique après l'IdP.
- `idp` : l'IdP fait foi pour le second facteur ; si **ACR requis** est défini, une connexion
  qui n'atteint pas ce niveau est refusée.
- `local` : le chat applique toujours sa propre politique de double authentification.

## Déconnexion {#logout}

- **Déconnexion initiée par le RP** (RP-initiated logout) : **Se déconnecter** dans le chat met aussi fin à la session de l'IdP, puis revient
  à la page de connexion du chat.
- **Déconnexion back-channel** : l'IdP peut mettre fin directement aux sessions du chat. Définissez l'URL de
  déconnexion back-channel du client sur `https://<chat host>/_auth/sso/backchannel-logout`. Les sessions sont
  conservées en mémoire : un redémarrage du service de chat y met fin de toute façon.

## Synchronisation {#synchronization}

Avec le provisionnement **just-in-time**, un utilisateur supprimé de l'IdP reste activé jusqu'à sa prochaine
tentative de connexion, que l'IdP refuse. Ses jetons d'API personnels continuent de fonctionner jusque-là.
Avec **jit+pull** et l'adaptateur Keycloak, le service de chat interroge l'API d'administration de l'IdP au sujet de
chaque compte SSO toutes les `interval` minutes (15 par défaut) :

- un compte supprimé ou désactivé dans l'IdP est désactivé localement, ce qui bloque aussi ses
  jetons d'API personnels ;
- un compte désactivé de cette façon est réactivé lorsque l'IdP le réactive ; un compte
  désactivé par un administrateur reste désactivé ;
- le nom, l'e-mail et les groupes associés sont actualisés ;
- une erreur de l'IdP ne modifie rien ; une exécution qui désactiverait plus de la moitié des comptes
  (`max_disable_ratio`) s'arrête sans rien modifier.

**Synchroniser maintenant** la lance immédiatement et la page affiche le dernier rapport. La ligne de commande offre
les mêmes fonctions : `local-ai chat sso status|test|set|sync|link|unlink|preview`.
