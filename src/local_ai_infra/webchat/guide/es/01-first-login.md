# Primer inicio de sesión {#first-login}

Su administrador crea su cuenta. Usted recibe:

- un **enlace de invitación** (`/_auth/link/...`): ábralo, elija su contraseña y luego inicie sesión. El
  enlace funciona una sola vez y caduca (48 horas por defecto); solicite uno nuevo si ha caducado;
- o una **contraseña temporal**: inicie sesión con ella y elija de inmediato su propia contraseña (el
  chat se la pide antes que cualquier otra cosa).

Inicie sesión con su **nombre de usuario o su dirección de correo electrónico** y su contraseña. Tras cinco
intentos fallidos, el inicio de sesión queda bloqueado durante un tiempo (la espera se duplica cada vez); esto protege su
cuenta frente a intentos de adivinar la contraseña.
<!-- if mfa -->

Si su cuenta requiere un segundo factor, tras la contraseña se le pedirá un código de 6 dígitos
(consulte [Autenticación en dos pasos](#two-factor-authentication)).
<!-- endif -->

Su sesión termina tras un periodo de inactividad y, en cualquier caso, al cabo de unas horas: vuelva a
iniciar sesión. Use **Cerrar sesión** (arriba a la derecha, o en el panel de notificaciones en pantallas pequeñas) en un ordenador compartido.
<!-- if sso -->

## Iniciar sesión con SSO {#sign-in-with-sso}

Su organización también puede permitirle iniciar sesión con su propio proveedor de identidad (inicio de sesión único).
La página de inicio de sesión muestra entonces un botón **Iniciar sesión con ...** con el nombre de su organización:

1. Elija **Iniciar sesión con ...**. Su navegador se dirige a la página de inicio de sesión de su organización.
2. Inicie sesión allí como de costumbre (con su segundo factor si se lo solicita).
3. Vuelve al chat con la sesión iniciada. En su primer inicio de sesión, su cuenta se crea a partir de
   la información del proveedor de identidad (nombre, correo electrónico, grupos).

Con el inicio de sesión único:

- **no tiene contraseña del chat**: cambie o restablezca su contraseña en su organización
  (las páginas de contraseña del chat no se aplican a usted);
- su nombre y su correo electrónico proceden del proveedor de identidad y se actualizan en cada inicio de sesión;
- al **Cerrar sesión**, el chat también puede finalizar su sesión en el proveedor de identidad;
- para crear un token de API personal o desactivar el segundo factor se le pedirá que vuelva a iniciar sesión
  con el inicio de sesión único si su último inicio de sesión tiene más de unos minutos.

Si el chat indica que ya existe una cuenta con su dirección de correo electrónico, usted tenía una cuenta local
del chat: pida a su administrador que la vincule a su identidad de inicio de sesión único (sus
conversaciones y tokens se conservan). Si se le deniega el acceso, es posible que su cuenta no pertenezca a un grupo
autorizado a usar el chat: consulte a su administrador.
<!-- endif -->
