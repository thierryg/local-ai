# Dépannage {#troubleshooting}

## Un utilisateur ne parvient pas à se connecter au chat {#a-user-cannot-sign-in-to-the-chat}

- Vérifiez dans **Utilisateurs du chat** que le compte est activé et n'est pas en attente d'une invitation.
- Trop de tentatives échouées bloquent le compte et l'adresse d'origine pendant un certain temps ; patientez ou
  demandez à l'utilisateur de réessayer plus tard.
- Second facteur perdu : **Réinitialiser le second facteur**.
- Mot de passe oublié : **Envoyer un lien de réinitialisation du mot de passe** (ou définissez un mot de passe temporaire).

## Un client reçoit une erreur 401 ou 403 de l'API {#a-client-gets-401-or-403-from-the-api}

- 401 : le jeton est inconnu, révoqué ou expiré. Créez-en un nouveau.
- 403 : le jeton (ou son propriétaire) n'est pas autorisé à utiliser ce modèle, ou le propriétaire est désactivé.

## Les e-mails ne sont pas distribués {#e-mails-are-not-delivered}

Utilisez **Envoyer un e-mail de test** dans **SMTP** et lisez l'erreur. Vérifiez l'adresse du relais, le port,
le mode de sécurité, les identifiants et l'adresse d'expéditeur acceptée par le relais.

## Commandes utiles {#useful-commands}

```
sudo local-ai doctor
sudo local-ai web status
sudo local-ai api status
sudo local-ai chat status
journalctl -u local-ai-web -u local-ai-api -u local-ai-chat --since "1 hour ago"
```

Journal d'audit des actions de la console : `/var/log/local-ai/web-audit.log`.
