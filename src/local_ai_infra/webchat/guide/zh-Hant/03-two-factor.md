<!-- if mfa -->
# 雙重驗證 {#two-factor-authentication}

即使您的密碼外洩，第二重驗證仍能保護您的帳號：輸入密碼後，
登入時會要求輸入驗證器 App 產生的 6 位數驗證碼（任何 TOTP App 皆可：Aegis、FreeOTP、
Google Authenticator、Microsoft Authenticator、1Password、Bitwarden 等）。

## 設定 {#set-it-up}

1. 開啟[我的帳號](/_auth/account)，選擇**啟用雙重驗證**（若管理員要求啟用，聊天介面會在您登入後直接將您導向此頁面）。
2. 用您的 App 掃描 QR 碼，或輸入其下方顯示的密鑰。
3. 輸入 App 顯示的 6 位數驗證碼以確認。
4. **儲存僅顯示一次的復原碼**：當您的手機遺失或損壞時，每組復原碼可取代一次驗證碼。請將它們保存在密碼管理工具或紙本上，不要存放在手機裡。

## 復原碼與遺失手機 {#recovery-codes-and-a-lost-phone}

在要求輸入驗證碼時，您可以輸入復原碼來取代 6 位數驗證碼。
您可以在[我的帳號](/_auth/account)產生新的復原碼（舊的復原碼將會失效）。
若您既沒有手機也沒有復原碼，請管理員重設您的第二重驗證。

## 關閉 {#turn-it-off}

若雙重驗證對您而言是選用的，您可以在[我的帳號](/_auth/account)停用它（需要輸入密碼及目前的驗證碼）。
若您的管理員或群組要求使用，則無法關閉。
<!-- endif -->
