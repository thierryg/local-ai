<!-- if tokens -->
# Instalar e ligar clientes de linha de comandos {#install-and-connect-cli-clients}

A ferramenta `local-ai` instala clientes de IA de linha de comandos (OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue; Claude Code a título experimental) no seu próprio computador
com poucos comandos. Não precisa de direitos de administrador: tudo é instalado na sua pasta
pessoal.

**1. Crie um token de API pessoal** em [A minha conta](/_auth/account): um token por computador,
com uma validade curta. Copie-o: só é apresentado uma vez.

**2. Instale a ferramenta** (Linux ou macOS; no Windows, utilize o WSL2). O seu administrador indica-lhe
que origem de pacotes deve utilizar se a ferramenta não estiver publicada.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. Inicie sessão** a partir de um terminal e cole o token quando lhe for pedido (o texto introduzido fica oculto). A ferramenta
apresenta então os modelos que a sua conta pode utilizar.

```sh
local-ai clients login --server https://<server>
```

Se o servidor utilizar uma autoridade de certificação privada, acrescente `--fetch-ca`: a ferramenta apresenta a
impressão digital SHA-256 da autoridade. Escreva `yes` apenas se corresponder à que o seu administrador
lhe forneceu (ou à que aparece em A minha conta, quando o seu navegador já confia neste site).

**4. Instale os clientes** apenas para o seu utilizador, com o método oficial de cada fornecedor. As ferramentas
em falta (Node.js, uv, curl...) são indicadas com a respetiva página oficial de transferência. Os scripts de
instalação dos fornecedores só são executados depois de os confirmar.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. Configure** um cliente com um modelo que lhe esteja autorizado e, em seguida, **teste-o**.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. Execute-o** através do respetivo script de arranque, que lê o seu token ao iniciar: `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local`...

Os passos 3 a 5 num único comando guiado: `local-ai clients setup --server https://<server>`.

**Boas práticas.** Nunca cole o token num chat, num pedido de suporte ou num repositório, e nunca o escreva
numa linha de comandos. Quando expirar, crie um novo e volte a executar `local-ai clients login`.
Se perder um computador, **revogue** o respetivo token em A minha conta: `local-ai clients logout`
apenas elimina a cópia local.

**Erros comuns.** *401*: o token expirou ou foi revogado (crie um novo). *403*: o
modelo não está autorizado para a sua conta, ou a conta está desativada. *429*: demasiados pedidos,
aguarde um momento. *Erro de certificado (TLS)*: execute `local-ai clients login --fetch-ca`.

O seu administrador dispõe do guia completo (`docs/users/cli-quickstart.md` na documentação
do local-ai): todos os clientes, resolução de problemas, scripts e integração contínua.
<!-- endif -->
