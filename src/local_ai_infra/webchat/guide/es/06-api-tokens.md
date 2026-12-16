<!-- if tokens -->
# Usar su cuenta desde un cliente de línea de comandos {#use-your-account-from-a-cli-client}

Un **token de API personal** permite que un cliente de línea de comandos o de IDE (OpenCode, Aider, Codex, Continue,
Zed...) use los modelos autorizados para su cuenta, a través de la API compatible con OpenAI del servidor.

1. Abra [Mi cuenta](/_auth/account), sección **Tokens de API personales**.
2. Asigne al token una etiqueta (por ejemplo `laptop opencode`) y una validez (la más corta
   que le resulte útil), confirme con su contraseña y créelo.
3. **Copie el token ahora**: solo se muestra una vez. La página también muestra el endpoint de la API
   (`https://<server>:8443/v1`) y una configuración lista para usar:

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

El token actúa **en su nombre**: manténgalo en secreto y no lo incluya nunca en un commit. **Revóquelo** cuando deje de
usarlo o si ha podido filtrarse ("Revocar todos mis tokens" en un solo clic). Los tokens caducan por
sí solos y dejan de funcionar de inmediato cuando se desactiva su cuenta.

Si el servidor usa una autoridad de certificación privada, pida a su administrador su certificado
raíz y añádalo al almacén de confianza de su sistema (o use `--ca-file`).
<!-- endif -->
