# Certificats {#certificates}

Caddy assure la terminaison TLS pour la console, l'API et le chat. **Certificats** affiche le certificat de chaque
site (émetteur, noms, expiration) et un bandeau avertit avant l'expiration.

- `letsencrypt` : renouvelé automatiquement par Caddy (les ports 80/443 doivent être accessibles).
- `internal` : une autorité de certification locale ; installez son certificat racine sur les machines clientes.
- `provided` : téléversez un nouveau certificat et sa clé sur la page ; Caddy est redémarré.

Les clés privées ne sont jamais affichées ni téléchargeables depuis la console.

Version détaillée : `docs/administration/web-console.md`.
