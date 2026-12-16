<!-- if tokens -->
# Utilizar a sua conta a partir de um cliente de linha de comandos {#use-your-account-from-a-cli-client}

Um **token de API pessoal** permite que um cliente de linha de comandos ou de IDE (OpenCode, Aider, Codex, Continue,
Zed...) utilize os modelos autorizados para a sua conta, através da API compatível com OpenAI do servidor.

1. Abra [A minha conta](/_auth/account), secção **Tokens de API pessoais**.
2. Dê ao token uma etiqueta (por exemplo `laptop opencode`) e uma validade (a mais curta
   que for útil), confirme com a sua palavra-passe e crie-o.
3. **Copie o token agora**: só é apresentado uma vez. A página mostra também o endpoint da API
   (`https://<server>:8443/v1`) e uma configuração pronta a utilizar:

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

O token atua **em seu nome**: mantenha-o secreto e nunca o inclua num commit. **Revogue-o** quando deixar de
o utilizar ou se puder ter sido divulgado ("Revogar todos os meus tokens" com um só clique). Os tokens expiram
automaticamente e deixam de funcionar de imediato quando a sua conta é desativada.

Se o servidor utilizar uma autoridade de certificação privada, peça ao administrador o respetivo certificado
raiz e adicione-o ao repositório de certificados de confiança do seu sistema (ou utilize `--ca-file`).
<!-- endif -->
