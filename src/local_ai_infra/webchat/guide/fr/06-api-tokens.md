<!-- if tokens -->
# Utiliser votre compte depuis un client en ligne de commande {#use-your-account-from-a-cli-client}

Un **jeton d'API personnel** permet à un client en ligne de commande ou d'IDE (OpenCode, Aider, Codex, Continue,
Zed...) d'utiliser les modèles autorisés pour votre compte, via l'API compatible OpenAI du serveur.

1. Ouvrez [Mon compte](/_auth/account), section **Jetons d'API personnels**.
2. Donnez au jeton un libellé (par exemple `laptop opencode`) et une durée de validité (la plus courte
   qui soit utile), confirmez avec votre mot de passe et créez-le.
3. **Copiez le jeton maintenant** : il n'est affiché qu'une seule fois. La page indique aussi le point d'accès de l'API
   (`https://<server>:8443/v1`) et une configuration prête à l'emploi :

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

Le jeton agit **en votre nom** : gardez-le secret et ne le committez jamais. **Révoquez**-le lorsque vous cessez
de l'utiliser ou s'il a pu fuiter (« Révoquer tous mes jetons » en un clic). Les jetons expirent
d'eux-mêmes et cessent immédiatement de fonctionner lorsque votre compte est désactivé.

Si le serveur utilise une autorité de certification privée, demandez à votre administrateur son certificat
racine et ajoutez-le au magasin de certificats de confiance de votre système (ou passez `--ca-file`).
<!-- endif -->
