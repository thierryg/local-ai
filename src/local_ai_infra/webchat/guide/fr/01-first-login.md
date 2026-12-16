# Première connexion {#first-login}

Votre compte est créé par votre administrateur. Vous recevez soit :

- un **lien d'invitation** (`/_auth/link/...`) : ouvrez-le, choisissez votre mot de passe, puis connectez-vous. Le
  lien ne fonctionne qu'une fois et expire (au bout de 48 heures par défaut) ; demandez-en un nouveau s'il a expiré ;
- soit un **mot de passe temporaire** : connectez-vous avec, puis choisissez immédiatement votre propre mot de passe (le
  chat vous le demande avant toute autre chose).

Connectez-vous avec votre **nom d'utilisateur ou votre adresse e-mail** et votre mot de passe. Après cinq tentatives
erronées, la connexion est bloquée pendant un certain temps (l'attente double à chaque fois) ; cela protège votre
compte contre les tentatives de deviner votre mot de passe.
<!-- if mfa -->

Si votre compte exige un second facteur, la connexion demande un code à 6 chiffres après le mot de passe
(voir [Double authentification](#two-factor-authentication)).
<!-- endif -->

Votre session prend fin après une période d'inactivité, et dans tous les cas au bout de quelques heures : reconnectez-vous
alors. Sur un ordinateur partagé, choisissez **Se déconnecter** (en haut à droite, ou dans le panneau des notifications sur un petit écran).
<!-- if sso -->

## Se connecter avec le SSO {#sign-in-with-sso}

Votre organisation peut aussi vous permettre de vous connecter via son propre fournisseur d'identité (authentification unique).
La page de connexion affiche alors un bouton **Se connecter avec ...** portant le nom de votre organisation :

1. Choisissez **Se connecter avec ...**. Votre navigateur est redirigé vers la page de connexion de votre organisation.
2. Connectez-vous-y comme d'habitude (avec son second facteur s'il en demande un).
3. Vous revenez au chat, connecté. Lors de votre première connexion, votre compte est créé à partir des
   informations du fournisseur d'identité (nom, e-mail, groupes).

Avec l'authentification unique :

- vous n'avez **pas de mot de passe pour le chat** : changez ou réinitialisez votre mot de passe auprès de votre organisation
  (les pages de mot de passe du chat ne vous concernent pas) ;
- votre nom et votre e-mail proviennent du fournisseur d'identité et sont mis à jour à chaque connexion ;
- lorsque vous choisissez **Se déconnecter**, le chat peut aussi fermer votre session auprès du fournisseur d'identité ;
- la création d'un jeton d'API personnel ou la désactivation du second facteur vous demande de vous reconnecter
  par authentification unique lorsque votre dernière connexion date de plus de quelques minutes.

Si le chat indique qu'un compte avec votre adresse e-mail existe déjà, c'est que vous aviez un compte local
sur le chat : demandez à votre administrateur de le lier à votre identité d'authentification unique (vos
conversations et vos jetons sont conservés). Si l'accès vous est refusé, votre compte n'appartient peut-être pas à un groupe
autorisé à utiliser le chat : adressez-vous à votre administrateur.
<!-- endif -->
