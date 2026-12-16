<!-- if tokens -->
# 從 CLI 用戶端使用您的帳號 {#use-your-account-from-a-cli-client}

**個人 API 權杖**可讓命令列或 IDE 用戶端（OpenCode、Aider、Codex、Continue、
Zed 等）透過伺服器的 OpenAI 相容 API，使用您的帳號可存取的模型。

1. 開啟[我的帳號](/_auth/account)中的**個人 API 權杖**區段。
2. 為權杖設定標籤（例如 `laptop opencode`）與有效期限（選擇夠用的最短期限），輸入密碼確認後建立權杖。
3. **請立即複製權杖**：它只會顯示一次。頁面也會顯示 API 端點（`https://<server>:8443/v1`）以及可直接使用的設定方式：

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

權杖**代表您本人**執行操作：請妥善保密，切勿提交至版本控制。
當您不再使用或懷疑可能外洩時，請將其**撤銷**（「撤銷我的所有權杖」可一鍵完成）。
權杖會自動到期，且在您的帳號被停用時立即失效。

若伺服器使用私有憑證授權單位，請向管理員索取其根憑證，
並將其加入您系統的信任存放區（或使用 `--ca-file` 參數）。
<!-- endif -->
