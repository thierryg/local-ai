# Sécurité et scans CVE {#security-and-cve-scans}

**Sécurité** analyse les logiciels installés (paquets Python, runtimes, paquets du système,
conteneurs) au regard des bases de vulnérabilités publiques (NVD, avis GitHub, CVE.org, CISA
KEV, flux des distributions), vérifie les fichiers de modèles installés et génère un SBOM (CycloneDX ou
SPDX).

- Lancez un scan depuis la page ou avec `sudo local-ai security scan`.
- Une clé d'API NVD et un jeton GitHub relèvent les limites de débit : définissez-les dans **Identifiants**.
- N'excluez un résultat qu'avec une justification écrite ; les exclusions sont listées et
  auditées.

Traitez en priorité les résultats marqués « Exploitation connue (CISA KEV) ».

## Alertes par e-mail {#e-mail-alerts}

Lorsque SMTP est configuré, chaque scan envoie un e-mail aux administrateurs au sujet des **nouveaux** résultats
(gravité haute et critique par défaut ; ceux dont l'exploitation est connue, toujours). Indiquez votre adresse dans
**Paramètres → E-mail d'alerte** ; les boîtes aux lettres partagées et la politique (gravité minimale, synthèse,
limite quotidienne, modèles IA) se trouvent dans **E-mail (SMTP) → Alertes de sécurité**. « Envoyer une alerte CVE de test »
vérifie la distribution avec un faux résultat marqué TEST. Une alerte en échec est signalée sur la page Sécurité
et renvoyée lors du scan suivant ; les résultats déjà signalés ne sont jamais répétés, et les résultats
exclus ne sont jamais envoyés par e-mail.

