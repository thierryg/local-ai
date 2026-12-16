<!-- if tokens -->
# Menggunakan akun Anda dari klien CLI {#use-your-account-from-a-cli-client}

**Token API pribadi** memungkinkan klien baris perintah atau IDE (OpenCode, Aider, Codex, Continue,
Zed...) menggunakan model yang diizinkan untuk akun Anda, melalui API server yang kompatibel dengan OpenAI.

1. Buka [Akun saya](/_auth/account), bagian **Token API pribadi**.
2. Beri token sebuah label (misalnya `laptop opencode`) dan masa berlaku (yang terpendek
   namun memadai), konfirmasi dengan kata sandi Anda, lalu buat token.
3. **Salin token sekarang**: token hanya ditampilkan sekali. Halaman ini juga menampilkan endpoint API
   (`https://<server>:8443/v1`) dan konfigurasi siap pakai:

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

Token bertindak **atas nama Anda**: rahasiakan, jangan pernah meng-commit-nya. **Cabut** token saat Anda berhenti
menggunakannya atau jika token mungkin telah bocor ("Cabut semua token saya" dengan satu klik). Token kedaluwarsa
dengan sendirinya dan langsung berhenti berfungsi saat akun Anda dinonaktifkan.

Jika server menggunakan otoritas sertifikat privat, mintalah sertifikat akarnya kepada administrator
Anda dan tambahkan ke penyimpanan kepercayaan sistem Anda (atau gunakan `--ca-file`).
<!-- endif -->
