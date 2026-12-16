<!-- if tokens -->
# Installer et connecter des clients en ligne de commande {#install-and-connect-cli-clients}

L'outil `local-ai` installe des clients d'IA en ligne de commande (OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue ; Claude Code à titre expérimental) sur votre propre ordinateur
en quelques commandes. Il ne nécessite aucun droit d'administrateur : tout est installé dans votre
répertoire personnel.

**1. Créez un jeton d'API personnel** dans [Mon compte](/_auth/account) : un jeton par ordinateur,
avec une courte durée de validité. Copiez-le : il n'est affiché qu'une seule fois.

**2. Installez l'outil** (Linux ou macOS ; sous Windows, utilisez WSL2). Votre administrateur vous indique
quelle source de paquets utiliser s'il n'est pas publié.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. Connectez-vous** depuis un terminal et collez le jeton lorsqu'il vous est demandé (la saisie est masquée). L'outil
affiche ensuite les modèles que votre compte peut utiliser.

```sh
local-ai clients login --server https://<server>
```

Si le serveur utilise une autorité de certification privée, ajoutez `--fetch-ca` : l'outil affiche
l'empreinte SHA-256 de l'autorité. Tapez `yes` uniquement si elle correspond à celle que votre administrateur
vous a communiquée (ou à celle affichée dans Mon compte, lorsque votre navigateur fait déjà confiance à ce site).

**4. Installez les clients** pour votre seul utilisateur, avec la méthode officielle de chaque éditeur. Les outils
manquants (Node.js, uv, curl...) sont listés avec leur page de téléchargement officielle. Les scripts
d'installation des éditeurs ne s'exécutent qu'après votre confirmation.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. Configurez** un client avec un modèle qui vous est autorisé, puis **testez**-le.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. Lancez**-le via son script lanceur, qui lit votre jeton au démarrage : `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local`...

Les étapes 3 à 5 en une seule commande guidée : `local-ai clients setup --server https://<server>`.

**Bonnes pratiques.** Ne collez jamais le jeton dans une conversation, un ticket ou un dépôt, et ne le tapez
jamais sur une ligne de commande. Lorsqu'il expire, créez-en un nouveau et relancez `local-ai clients login`.
Si un ordinateur est perdu, **révoquez** son jeton dans Mon compte : `local-ai clients logout`
ne supprime que la copie locale.

**Erreurs courantes.** *401* : le jeton a expiré ou a été révoqué (créez-en un nouveau). *403* : le
modèle n'est pas autorisé pour votre compte, ou le compte est désactivé. *429* : trop de requêtes,
patientez un instant. *Erreur de certificat (TLS)* : exécutez `local-ai clients login --fetch-ca`.

Votre administrateur dispose du guide complet (`docs/users/cli-quickstart.md` dans la documentation
de local-ai) : tous les clients, le dépannage, les scripts et la CI.
<!-- endif -->
