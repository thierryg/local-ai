# Mengobrol dengan model {#chatting-with-the-models}

Jawaban berasal dari model yang dijalankan **di server ini**: pertanyaan Anda tidak keluar dari server ini.
<!-- if builtin -->

- Pilih **model** dalam daftar di atas kotak pesan. Anda hanya melihat model yang boleh digunakan
  oleh akun Anda.
- Ketik pesan Anda; **Enter** mengirimnya, **Shift+Enter** menambahkan baris baru.
- Jawaban muncul selagi ditulis. **Berhenti** menghentikannya (bagian yang sudah ditulis tetap disimpan).
- Tombol **Salin** menyalin pesan atau blok kode.
- Pesan dibatasi hingga 32.000 karakter. Percakapan yang sangat panjang hanya mengirim bagian
  terbarunya kembali ke model (sekitar 120.000 karakter): mulailah percakapan baru saat
  Anda berganti topik.
- Format: blok kode, paragraf, `inline code`, dan **tebal** ditampilkan; tautan dan
  HTML yang ditulis oleh model sengaja ditampilkan sebagai teks biasa.
<!-- endif -->
<!-- if thirdparty -->

<!-- if openwebui -->
Antarmuka chat adalah Open WebUI, yang dapat diakses setelah login ke server ini.
<!-- endif -->
<!-- if librechat -->
Antarmuka chat adalah LibreChat, yang dapat diakses setelah login ke server ini (tombol "Continue
with local-ai"-nya membawa Anda kembali ke sini bila diperlukan).
<!-- endif -->
Untuk chat itu sendiri, berlaku dokumentasi antarmuka tersebut;
akun, kata sandi, faktor kedua, dan token API Anda dikelola di
[Akun saya](/_auth/account) (bukan di pengaturan antarmuka chat).
<!-- endif -->
