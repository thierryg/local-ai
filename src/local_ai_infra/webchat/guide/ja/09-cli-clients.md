<!-- if tokens -->
# CLI クライアントのインストールと接続 {#install-and-connect-cli-clients}

`local-ai` ツールを使うと、数個のコマンドでご自身のコンピューターにコマンドライン AI クライアント（OpenCode、Codex CLI、Aider、Qwen Code、Goose、Crush、Kilo Code、Cline、Continue。Claude Code は試験的に対応）をセットアップできます。管理者権限は不要です。すべてホームディレクトリにインストールされます。

**1. 個人用 API トークンを作成します**。[マイアカウント](/_auth/account)で、コンピューターごとに 1 つ、有効期間の短いトークンを作成してください。トークンは一度しか表示されないため、すぐにコピーしてください。

**2. ツールをインストールします**（Linux または macOS。Windows では WSL2 を使用してください）。ツールが公開されていない場合は、使用するパッケージソースを管理者が案内します。

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. ターミナルからサインインします**。求められたらトークンを貼り付けます（入力内容は表示されません）。その後、アカウントで使用できるモデルが一覧表示されます。

```sh
local-ai clients login --server https://<server>
```

サーバーがプライベート認証局を使用している場合は、`--fetch-ca` を追加してください。ツールが認証局の SHA-256 フィンガープリントを表示します。管理者から伝えられたもの（またはブラウザーがすでにこのサイトを信頼している場合はマイアカウントに表示されているもの）と一致する場合にのみ `yes` と入力してください。

**4. クライアントをインストールします**。各ベンダーの公式の方法で、ご自身のユーザーにのみインストールされます。不足しているツール（Node.js、uv、curl など）は、公式のダウンロードページとともに一覧表示されます。ベンダーのインストールスクリプトは、確認後にのみ実行されます。

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. クライアントを設定します**。許可されたモデルを指定して設定し、**テスト**してください。

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. 実行します**。起動時にトークンを読み込むラッパー（`opencode-local`、`codex-local`、`aider-local`、`qwen-local`、`goose-local` など）を使って実行してください。

手順 3〜5 は、1 つのガイド付きコマンドでまとめて実行できます：`local-ai clients setup --server https://<server>`。

**推奨事項。** トークンをチャット、チケット、リポジトリに貼り付けたり、コマンドラインに入力したりしないでください。期限が切れたら新しいトークンを作成し、もう一度 `local-ai clients login` を実行してください。コンピューターを紛失した場合は、マイアカウントでそのトークンを**失効**させてください。`local-ai clients logout` はローカルのコピーを削除するだけです。

**よくあるエラー。** *401*：トークンの期限が切れているか、失効しています（新しいトークンを作成してください）。*403*：そのモデルはアカウントに許可されていないか、アカウントが無効化されています。*429*：リクエストが多すぎます。しばらく待ってください。*証明書（TLS）エラー*：`local-ai clients login --fetch-ca` を実行してください。

完全なガイド（local-ai ドキュメントの `docs/users/cli-quickstart.md`）は管理者が持っています。すべてのクライアント、トラブルシューティング、スクリプト、CI について記載されています。
<!-- endif -->
