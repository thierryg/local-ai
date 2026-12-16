# Primeiro início de sessão {#first-login}

A sua conta é criada pelo administrador. Recebe:

- uma **ligação de convite** (`/_auth/link/...`): abra-a, escolha a sua palavra-passe e depois inicie sessão. A
  ligação funciona uma única vez e expira (48 horas por predefinição); peça uma nova se tiver expirado;
- ou uma **palavra-passe temporária**: inicie sessão com ela e escolha de imediato a sua própria palavra-passe (o
  chat pede-a antes de qualquer outra coisa).

Inicie sessão com o seu **nome de utilizador ou o seu endereço de e-mail** e a sua palavra-passe. Após cinco tentativas
falhadas, o início de sessão fica bloqueado durante algum tempo (a espera duplica de cada vez); isto protege a sua
conta contra tentativas de adivinhar a palavra-passe.
<!-- if mfa -->

Se a sua conta exigir um segundo fator, após a palavra-passe é pedido um código de 6 dígitos
(consulte [Autenticação de dois fatores](#two-factor-authentication)).
<!-- endif -->

A sua sessão termina após um período de inatividade e, em qualquer caso, ao fim de algumas horas: inicie sessão
novamente. Utilize **Terminar sessão** (no canto superior direito, ou no painel de notificações em ecrãs pequenos) num computador partilhado.
<!-- if sso -->

## Iniciar sessão com SSO {#sign-in-with-sso}

A sua organização também pode permitir o início de sessão através do seu próprio fornecedor de identidade (início de sessão único).
A página de início de sessão mostra então um botão **Iniciar sessão com ...** com o nome da sua organização:

1. Escolha **Iniciar sessão com ...**. O seu navegador abre a página de início de sessão da sua organização.
2. Inicie sessão aí como habitualmente (com o respetivo segundo fator, se for pedido).
3. Regressa ao chat com a sessão iniciada. No primeiro início de sessão, a sua conta é criada a partir
   das informações do fornecedor de identidade (nome, e-mail, grupos).

Com o início de sessão único:

- **não tem palavra-passe do chat**: altere ou reponha a sua palavra-passe junto da sua organização
  (as páginas de palavra-passe do chat não se aplicam a si);
- o seu nome e e-mail provêm do fornecedor de identidade e são atualizados em cada início de sessão;
- ao **Terminar sessão**, o chat pode também terminar a sua sessão no fornecedor de identidade;
- criar um token de API pessoal ou desativar o segundo fator exige que inicie sessão novamente
  com o início de sessão único quando o último início de sessão tiver mais de alguns minutos.

Se o chat indicar que já existe uma conta com o seu endereço de e-mail, tinha anteriormente uma conta local
do chat: peça ao administrador que a associe à sua identidade de início de sessão único (as suas
conversas e tokens mantêm-se). Se o acesso for recusado, a sua conta pode não pertencer a um grupo
autorizado a utilizar o chat: contacte o administrador.
<!-- endif -->
