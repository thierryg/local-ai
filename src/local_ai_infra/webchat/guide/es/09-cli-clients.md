<!-- if tokens -->
# Instalar y conectar clientes de línea de comandos {#install-and-connect-cli-clients}

La herramienta `local-ai` instala clientes de IA de línea de comandos (OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue; Claude Code de forma experimental) en su propio equipo
con unos pocos comandos. No necesita permisos de administrador: todo se instala en su directorio
personal.

**1. Cree un token de API personal** en [Mi cuenta](/_auth/account): un token por equipo,
con una validez corta. Cópielo: solo se muestra una vez.

**2. Instale la herramienta** (Linux o macOS; en Windows, use WSL2). Su administrador le indicará
qué fuente de paquetes debe usar si no está publicada.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. Inicie sesión** desde un terminal y pegue el token cuando se le solicite (lo que escriba no se muestra). A continuación,
la herramienta muestra los modelos que su cuenta puede usar.

```sh
local-ai clients login --server https://<server>
```

Si el servidor usa una autoridad de certificación privada, añada `--fetch-ca`: la herramienta muestra la
huella SHA-256 de la autoridad. Escriba `yes` solo si coincide con la que le ha facilitado su administrador
(o con la que aparece en Mi cuenta, cuando su navegador ya confía en este sitio).

**4. Instale los clientes** solo para su usuario, con el método oficial de cada proveedor. Las herramientas
que falten (Node.js, uv, curl...) se indican junto con su página oficial de descarga. Los scripts de
instalación de los proveedores solo se ejecutan después de que usted lo confirme.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. Configure** un cliente con un modelo que tenga autorizado y, a continuación, **pruébelo**.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. Ejecútelo** mediante su script envoltorio, que lee su token al iniciarse: `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local`...

Los pasos 3 a 5 en un solo comando guiado: `local-ai clients setup --server https://<server>`.

**Buenas prácticas.** No pegue nunca el token en un chat, un ticket o un repositorio, ni lo escriba nunca
en una línea de comandos. Cuando caduque, cree uno nuevo y vuelva a ejecutar `local-ai clients login`.
Si pierde un equipo, **revoque** su token en Mi cuenta: `local-ai clients logout`
solo elimina la copia local.

**Errores habituales.** *401*: el token ha caducado o ha sido revocado (cree uno nuevo). *403*: el
modelo no está autorizado para su cuenta, o la cuenta está desactivada. *429*: demasiadas solicitudes,
espere un momento. *Error de certificado (TLS)*: ejecute `local-ai clients login --fetch-ca`.

Su administrador dispone de la guía completa (`docs/users/cli-quickstart.md` en la documentación
de local-ai): todos los clientes, resolución de problemas, scripts e integración continua.
<!-- endif -->
