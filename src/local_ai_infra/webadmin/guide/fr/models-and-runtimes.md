# Modèles et runtimes {#models-and-runtimes}

## Modèles {#models}

**Modèles** liste les modèles installés et permet de rechercher dans le catalogue. L'installation ou le changement d'un
modèle s'exécute sous forme de tâche (téléchargement, somme de contrôle, configuration, redémarrage, contrôle de santé) ; suivez-la
dans **Tâches**. Sur le serveur :

```
sudo local-ai models list
sudo local-ai models search qwen
sudo local-ai models install <model-id>
sudo local-ai models switch <model-id>
```

Les modèles à accès restreint nécessitent un jeton Hugging Face : définissez-le dans **Identifiants**.

## Runtimes {#runtimes}

**Runtimes** affiche chaque runtime d'inférence (llama.cpp, vLLM, Ollama), son état, sa santé et le
modèle qu'il sert, avec les actions de démarrage, d'arrêt et de redémarrage, les journaux et la configuration.

```
sudo local-ai runtime list
sudo local-ai runtime restart <name>
sudo local-ai runtime logs <name>
```

Les clients n'accèdent jamais directement à un runtime : chaque requête passe par le frontal authentifié de
l'API, qui route selon le nom du modèle.

Version détaillée : `docs/administration/runtimes.md` et `docs/administration/api-front.md`.
