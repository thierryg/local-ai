# Backups

Back up the configuration and the account stores regularly, and before upgrades:

```
sudo local-ai backup create
sudo local-ai backup list
sudo local-ai backup verify <archive>
sudo local-ai backup restore <archive>
```

A backup includes `/etc/local-ai` (settings, account stores, token digests, secrets) and
must be stored as carefully as a password database. Models are not included by default:
they can be downloaded again.

Every change made by local-ai is also journaled with a backup copy of the replaced file,
so a failed operation is rolled back automatically.
