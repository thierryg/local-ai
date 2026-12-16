<!-- if mfa -->
# Autenticação de dois fatores {#two-factor-authentication}

Um segundo fator protege a sua conta mesmo que a palavra-passe seja divulgada: após a palavra-passe, o
início de sessão pede um código de 6 dígitos de uma aplicação de autenticação (qualquer aplicação TOTP: Aegis, FreeOTP,
Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden...).

## Configurar {#set-it-up}

1. Abra [A minha conta](/_auth/account) e escolha **Ativar a autenticação de dois fatores** (quando
   o administrador a exige, o chat encaminha-o para esta página logo após o início de sessão).
2. Leia o código QR com a aplicação ou introduza o segredo apresentado por baixo.
3. Introduza o código de 6 dígitos apresentado pela aplicação para confirmar.
4. **Guarde os códigos de recuperação**, apresentados uma única vez: cada um substitui um código uma única vez, caso o
   telemóvel se perca ou avarie. Guarde-os num gestor de palavras-passe ou em papel, não no telemóvel.

## Códigos de recuperação e perda do telemóvel {#recovery-codes-and-a-lost-phone}

Quando o código for pedido, pode introduzir um código de recuperação em vez do código de 6 dígitos. Em
[A minha conta](/_auth/account) pode gerar novos códigos de recuperação (os anteriores deixam de
funcionar). Sem o telemóvel e sem códigos de recuperação, peça ao administrador que reponha
o seu segundo fator.

## Desativar {#turn-it-off}

Quando for opcional para si, [A minha conta](/_auth/account) permite desativá-la (são necessários a palavra-passe e um
código atual). Quando o administrador ou o seu grupo a exigem, não pode ser
desativada.
<!-- endif -->
