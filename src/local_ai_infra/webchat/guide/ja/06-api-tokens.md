<!-- if tokens -->
# CLI クライアントからアカウントを使う {#use-your-account-from-a-cli-client}

**個人用 API トークン**を使うと、コマンドラインや IDE のクライアント（OpenCode、Aider、Codex、Continue、
Zed など）から、サーバーの OpenAI 互換 API を通じて、アカウントに許可されたモデルを利用できます。

1. [マイアカウント](/_auth/account)の**個人用 API トークン**セクションを開きます。
2. トークンにラベル（例：`laptop opencode`）と有効期間（必要最小限の期間）を設定し、パスワードで確認して作成します。
3. **今すぐトークンをコピーしてください**。トークンは一度しか表示されません。ページには API エンドポイント（`https://<server>:8443/v1`）とすぐに使える設定例も表示されます。

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

トークンは**あなた本人として**動作します。秘密に保ち、決してコミットしないでください。
使わなくなったときや漏えいした可能性があるときは**失効**させてください（「すべてのトークンを失効」でまとめて失効できます）。
トークンは自動的に期限切れになり、アカウントが無効化されるとすぐに使えなくなります。

サーバーがプライベート認証局を使用している場合は、管理者にそのルート証明書を依頼し、
システムの信頼ストアに追加してください（または `--ca-file` を指定してください）。
<!-- endif -->
