<!-- if tokens -->
# 安裝並連線 CLI 用戶端 {#install-and-connect-cli-clients}

`local-ai` 工具只需幾個指令，就能在您自己的電腦上設定命令列 AI 用戶端（OpenCode、Codex CLI、Aider、Qwen Code、Goose、Crush、Kilo Code、Cline、Continue；Claude Code 為實驗性支援）。它不需要管理員權限：所有內容都會安裝到您的家目錄中。

**1. 建立個人 API 權杖**：前往[我的帳號](/_auth/account)，每台電腦使用一個權杖，並設定較短的有效期限。請立即複製權杖：它只會顯示一次。

**2. 安裝工具**（Linux 或 macOS；Windows 請使用 WSL2）。若此工具尚未公開發布，管理員會告訴您應使用哪個套件來源。

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. 登入**：在終端機中執行下列指令，並在提示時貼上權杖（輸入內容不會顯示）。接著工具會列出您的帳號可使用的模型。

```sh
local-ai clients login --server https://<server>
```

若伺服器使用私有憑證授權單位，請加上 `--fetch-ca`：工具會顯示該授權單位的 SHA-256 指紋。只有在它與管理員提供給您的指紋（或在瀏覽器已信任本網站時，我的帳號頁面上顯示的指紋）相符時，才輸入 `yes`。

**4. 安裝用戶端**：僅為您的使用者安裝，並採用各廠商的官方安裝方式。缺少的工具（Node.js、uv、curl 等）會連同其官方下載頁面一併列出。廠商的安裝指令碼只會在您確認後才執行。

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. 設定**用戶端，選擇您有權使用的模型，然後進行**測試**。

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. 執行**：透過其包裝指令執行用戶端，包裝指令會在啟動時讀取您的權杖：`opencode-local`、`codex-local`、`aider-local`、`qwen-local`、`goose-local` 等。

步驟 3 至 5 可用一個引導式指令完成：`local-ai clients setup --server https://<server>`。

**良好做法。** 切勿將權杖貼到聊天、工單或程式碼儲存庫中，也切勿在命令列上直接輸入權杖。權杖到期時，請建立新的權杖並重新執行 `local-ai clients login`。若遺失電腦，請在我的帳號頁面**撤銷**該電腦的權杖：`local-ai clients logout` 只會刪除本機副本。

**常見錯誤。** *401*：權杖已過期或已被撤銷（請建立新的權杖）。*403*：您的帳號無權使用該模型，或帳號已被停用。*429*：請求過多，請稍候再試。*憑證（TLS）錯誤*：請執行 `local-ai clients login --fetch-ca`。

管理員持有完整指南（local-ai 文件中的 `docs/users/cli-quickstart.md`），內容涵蓋所有用戶端、疑難排解、指令碼與 CI。
<!-- endif -->
