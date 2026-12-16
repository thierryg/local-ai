<!-- if tokens -->
# Memasang dan menghubungkan klien CLI {#install-and-connect-cli-clients}

Alat `local-ai` menyiapkan klien AI baris perintah (OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue; Claude Code secara eksperimental) di komputer Anda sendiri
hanya dengan beberapa perintah. Alat ini tidak memerlukan hak administrator: semuanya dipasang di direktori
home Anda.

**1. Buat token API pribadi** di [Akun saya](/_auth/account): satu token per komputer,
dengan masa berlaku yang singkat. Salin token tersebut: token hanya ditampilkan sekali.

**2. Pasang alat ini** (Linux atau macOS; di Windows, gunakan WSL2). Jika alat ini belum dipublikasikan,
administrator Anda akan memberi tahu sumber paket yang harus digunakan.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. Login** dari terminal dan tempelkan token saat diminta (input tidak ditampilkan). Setelah itu, alat ini
menampilkan daftar model yang boleh digunakan oleh akun Anda.

```sh
local-ai clients login --server https://<server>
```

Jika server menggunakan otoritas sertifikat privat, tambahkan `--fetch-ca`: alat ini menampilkan
sidik jari SHA-256 dari otoritas tersebut. Ketik `yes` hanya jika sidik jari itu sama dengan yang diberikan administrator
kepada Anda (atau dengan yang tercantum di Akun saya, jika browser Anda sudah memercayai situs ini).

**4. Pasang klien** hanya untuk pengguna Anda, dengan metode resmi dari masing-masing vendor. Alat yang
belum ada (Node.js, uv, curl...) ditampilkan beserta halaman unduhan resminya. Skrip pemasangan vendor
hanya dijalankan setelah Anda mengonfirmasi.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. Konfigurasikan** klien dengan model yang diizinkan untuk Anda, lalu **uji** klien tersebut.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. Jalankan** klien melalui wrapper-nya, yang membaca token Anda saat dimulai: `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local`...

Langkah 3 sampai 5 dalam satu perintah terpandu: `local-ai clients setup --server https://<server>`.

**Praktik yang baik.** Jangan pernah menempelkan token di chat, tiket, atau repositori, dan jangan pernah mengetiknya
di baris perintah. Jika token kedaluwarsa, buat token baru dan jalankan lagi `local-ai clients login`.
Jika komputer hilang, **cabut** token komputer tersebut di Akun saya: `local-ai clients logout`
hanya menghapus salinan lokal.

**Kesalahan umum.** *401*: token sudah kedaluwarsa atau telah dicabut (buat token baru). *403*:
model tidak diizinkan untuk akun Anda, atau akun dinonaktifkan. *429*: terlalu banyak permintaan,
tunggu sebentar. *Kesalahan sertifikat (TLS)*: jalankan `local-ai clients login --fetch-ca`.

Administrator Anda memiliki panduan lengkapnya (`docs/users/cli-quickstart.md` dalam dokumentasi
local-ai): semua klien, pemecahan masalah, skrip, dan CI.
<!-- endif -->
