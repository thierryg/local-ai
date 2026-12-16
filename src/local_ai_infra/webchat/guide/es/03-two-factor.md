<!-- if mfa -->
# Autenticación en dos pasos {#two-factor-authentication}

Un segundo factor protege su cuenta incluso si su contraseña se filtra: tras la contraseña,
se le pide un código de 6 dígitos de una aplicación de autenticación (cualquier aplicación TOTP: Aegis, FreeOTP,
Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden...).

## Configurarla {#set-it-up}

1. Abra [Mi cuenta](/_auth/account) y elija **Activar la autenticación en dos pasos** (cuando
   su administrador la exige, el chat le lleva a esta página justo después de iniciar sesión).
2. Escanee el código QR con su aplicación o escriba el secreto que aparece debajo.
3. Introduzca el código de 6 dígitos que muestra la aplicación para confirmar.
4. **Guarde los códigos de recuperación**, que se muestran una sola vez: cada uno sustituye a un código una única vez, si
   pierde o se le estropea el teléfono. Guárdelos en un gestor de contraseñas o en papel, no en el teléfono.

## Códigos de recuperación y pérdida del teléfono {#recovery-codes-and-a-lost-phone}

Cuando se le pide el código, puede escribir un código de recuperación en lugar del código de 6 dígitos. Desde
[Mi cuenta](/_auth/account) puede generar nuevos códigos de recuperación (los anteriores dejan de
funcionar). Sin el teléfono y sin códigos de recuperación, pida a su administrador que restablezca
su segundo factor.

## Desactivarla {#turn-it-off}

Cuando es opcional para usted, [Mi cuenta](/_auth/account) le permite desactivarla (se requieren la contraseña y un
código actual). Cuando su administrador o su grupo la exigen, no se puede
desactivar.
<!-- endif -->
