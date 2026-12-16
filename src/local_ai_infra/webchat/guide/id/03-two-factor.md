<!-- if mfa -->
# Autentikasi dua faktor {#two-factor-authentication}

Faktor kedua melindungi akun Anda meskipun kata sandi Anda bocor: setelah kata sandi,
login meminta kode 6 digit dari aplikasi autentikator (aplikasi TOTP apa pun: Aegis, FreeOTP,
Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden...).

## Menyiapkan {#set-it-up}

1. Buka [Akun saya](/_auth/account) dan pilih **Aktifkan autentikasi dua faktor** (jika
   administrator Anda mewajibkannya, chat mengarahkan Anda ke halaman ini segera setelah login).
2. Pindai kode QR dengan aplikasi Anda, atau ketik kunci rahasia yang ditampilkan di bawahnya.
3. Masukkan kode 6 digit yang ditampilkan aplikasi untuk konfirmasi.
4. **Simpan kode pemulihan** yang hanya ditampilkan sekali: masing-masing menggantikan kode satu kali, saat
   ponsel Anda hilang atau rusak. Simpan di pengelola kata sandi atau di kertas, bukan di ponsel.

## Kode pemulihan dan ponsel yang hilang {#recovery-codes-and-a-lost-phone}

Saat diminta kode, Anda dapat mengetik kode pemulihan sebagai pengganti kode 6 digit. Dari
[Akun saya](/_auth/account) Anda dapat membuat kode pemulihan baru (kode lama tidak lagi
berlaku). Tanpa ponsel dan tanpa kode pemulihan, mintalah administrator Anda mengatur ulang
faktor kedua Anda.

## Menonaktifkan {#turn-it-off}

Jika bersifat opsional bagi Anda, [Akun saya](/_auth/account) memungkinkan Anda menonaktifkannya (memerlukan kata sandi dan
kode saat ini). Jika administrator atau grup Anda mewajibkannya, fitur ini tidak dapat
dinonaktifkan.
<!-- endif -->
