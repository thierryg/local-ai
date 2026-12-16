# Models and runtimes

## Models

**Models** lists the installed models and searches the catalog. Installing or switching a
model runs as a job (download, checksum, configuration, restart, health check); follow it
on **Jobs**. On the server:

```
sudo local-ai models list
sudo local-ai models search qwen
sudo local-ai models install <model-id>
sudo local-ai models switch <model-id>
```

Gated models need a Hugging Face token: set it on **Credentials**.

## Runtimes

**Runtimes** shows each inference runtime (llama.cpp, vLLM, Ollama), its state, health and
served model, with start, stop and restart actions, logs and configuration.

```
sudo local-ai runtime list
sudo local-ai runtime restart <name>
sudo local-ai runtime logs <name>
```

Clients never reach a runtime directly: every request goes through the authenticated API
front, which routes by model name.

Long form: `docs/administration/runtimes.md` and `docs/administration/api-front.md`.
