# Sauvegardes {#backups}

Sauvegardez régulièrement la configuration et les bases de comptes, ainsi qu'avant chaque mise à niveau :

```
sudo local-ai backup create
sudo local-ai backup list
sudo local-ai backup verify <archive>
sudo local-ai backup restore <archive>
```

Une sauvegarde inclut `/etc/local-ai` (paramètres, bases de comptes, empreintes des jetons, secrets) et
doit être conservée avec autant de soin qu'une base de mots de passe. Les modèles ne sont pas inclus par défaut :
ils peuvent être téléchargés à nouveau.

Chaque modification effectuée par local-ai est également journalisée avec une copie de sauvegarde du fichier remplacé,
de sorte qu'une opération qui échoue est annulée automatiquement.
