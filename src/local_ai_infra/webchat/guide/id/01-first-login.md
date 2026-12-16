# Login pertama {#first-login}

Akun Anda dibuat oleh administrator. Anda akan menerima salah satu dari berikut:

- **tautan undangan** (`/_auth/link/...`): buka tautan tersebut, tentukan kata sandi Anda, lalu login. Tautan
  hanya dapat digunakan sekali dan memiliki masa berlaku (48 jam secara default); mintalah tautan baru jika sudah kedaluwarsa;
- atau **kata sandi sementara**: login dengan kata sandi tersebut, lalu segera tentukan kata sandi Anda sendiri (chat
  akan memintanya sebelum hal lainnya).

Login dengan **nama pengguna atau alamat email** dan kata sandi Anda. Setelah lima kali percobaan
gagal, login dikunci untuk sementara (waktu tunggu berlipat dua setiap kali); ini melindungi
akun Anda dari upaya menebak kata sandi.
<!-- if mfa -->

Jika akun Anda memerlukan faktor kedua, setelah kata sandi Anda akan diminta memasukkan kode 6 digit
(lihat [Autentikasi dua faktor](#two-factor-authentication)).
<!-- endif -->

Sesi Anda berakhir setelah periode tidak aktif, dan bagaimanapun juga setelah beberapa jam: login
kembali. Pilih **Logout** (kanan atas, atau di panel notifikasi pada layar kecil) di komputer bersama.
<!-- if sso -->

## Masuk dengan SSO {#sign-in-with-sso}

Organisasi Anda juga dapat mengizinkan Anda masuk melalui penyedia identitasnya sendiri (single sign-on).
Halaman login kemudian menampilkan tombol **Masuk dengan ...** dengan nama organisasi Anda:

1. Pilih **Masuk dengan ...**. Browser Anda akan membuka halaman masuk organisasi Anda.
2. Masuk di sana seperti biasa (dengan faktor kedua jika diminta).
3. Anda kembali ke chat dalam keadaan sudah masuk. Saat pertama kali masuk, akun Anda dibuat dari
   informasi penyedia identitas (nama, email, grup).

Dengan single sign-on:

- Anda **tidak memiliki kata sandi chat**: ubah atau atur ulang kata sandi Anda di organisasi Anda
  (halaman kata sandi chat tidak berlaku bagi Anda);
- nama dan email Anda berasal dari penyedia identitas dan diperbarui setiap kali Anda masuk;
- saat Anda **Logout**, chat juga dapat mengakhiri sesi Anda di penyedia identitas;
- membuat token API pribadi atau menonaktifkan faktor kedua akan meminta Anda masuk kembali
  dengan single sign-on jika login terakhir Anda sudah lebih dari beberapa menit yang lalu.

Jika chat menyatakan bahwa akun dengan alamat email Anda sudah ada, berarti Anda sebelumnya memiliki akun chat
lokal: mintalah administrator Anda menautkannya ke identitas single sign-on Anda (percakapan
dan token Anda tetap tersimpan). Jika Anda ditolak, akun Anda mungkin tidak termasuk dalam grup yang
diizinkan menggunakan chat: hubungi administrator Anda.
<!-- endif -->
