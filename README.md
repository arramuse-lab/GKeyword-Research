# Riset Kata Kunci Jerman & Eropa (Google Suggest)

Alat CLI komprehensif untuk marketer dan praktisi SEO Indonesia yang mencari dan memprioritaskan kandidat kata kunci di pasar **Jerman (DACH) dan Eropa** menggunakan endpoint publik **Google Suggest**. Skrip ini ditulis dalam satu file Python 3 yang hanya memakai **standard library** — tanpa API key, tanpa paket pihak ketiga, dan tanpa biaya langganan API.

> **Kejujuran Data:** Alat ini **tidak pernah mengarang angka volume pencarian maupun CPC**. Nilai `Skor Proksi` (`0–100`) adalah **indikator proksi prioritas** dari sinyal autocomplete Google Suggest, **bukan volume pencarian bulanan asli**. Tanpa impor Google Keyword Planner (`--impor-kp`), kolom `volume_asli`, `cpc_rendah`, dan `cpc_tinggi` dibiarkan kosong dan `sumber_data` bernilai `proksi`. Autocomplete juga tidak memiliki data historis waktu — tren naik atau turun harus dibaca secara manual melalui tautan **Google Trends** yang dihasilkan skrip.

---

## Fitur Utama

- **Tanpa API Key & Satu File Standard Library**: Mengambil saran langsung dari `suggestqueries.google.com/complete/search?client=firefox` memakai modul bawaan Python 3 (`urllib`, `json`, `csv`, `re`, `argparse`, `datetime`).
- **Dukungan 9 Negara Eropa + Pemetaan Bahasa Otomatis**:
  - `--negara` mendukung `DE` (default), `AT`, `CH`, `NL`, `FR`, `PL`, `IT`, `ES`, `GB`.
  - `--bahasa` otomatis mengikuti negara target (`DE/AT/CH` -> `de`, `NL` -> `nl`, `FR` -> `fr`, `PL` -> `pl`, `IT` -> `it`, `ES` -> `es`, `GB` -> `en`) dan tetap bisa ditimpa secara manual (misalnya `--negara CH --bahasa fr`).
- **Rentang Waktu & Tautan Google Trends (`--rentang`)**:
  - Pilihan `--rentang`: `7d`, `30d`, `90d`, `12m` (default), `5y`.
  - Karena Google Suggest tidak memiliki data historis, `--rentang` digunakan untuk menyusun tautan perbandingan **Google Trends** (`trends.google.com/trends/explore`) dengan `geo=<negara>`, `date` sesuai rentang, dan `q` berisi hingga **5 kata kunci skor prioritas teratas** dipisah koma ter-encode.
  - Tautan ditampilkan di ringkasan terminal dan disimpan di kolom `tautan_trends` pada CSV (**hanya pada baris teratas/peringkat 1** dan kosong pada baris lainnya agar konsisten dan bersih).
- **Ekspansi Kueri Otomatis (Alfabet, Pemicu Intent, Tahun, & Musim)**:
  - Ekspansi huruf `a–z` (dapat dimatikan dengan `--tanpa-alfabet`).
  - **Pemicu tahun (semua bahasa)**: otomatis menambahkan **tahun berjalan** dan **tahun berikutnya** (misalnya `2026` dan `2027`).
  - **Bahasa Jerman (`de`)** — 17 kata/frasa pemicu intent (`wie`, `was`, `warum`, `wo`, `wann`, `welche`, `beste`, `besten`, `kaufen`, `preis`, `günstig`, `test`, `vergleich`, `erfahrungen`, `bewertung`, `anleitung`, `"in der nähe"`) + **2 frasa musim Jerman** (`"im winter"`, `"im sommer"`).
  - **Bahasa Inggris (`en`)** — 10 kata/frasa pemicu intent (`how`, `what`, `why`, `best`, `buy`, `price`, `cheap`, `review`, `vs`, `"near me"`).
  - **Bahasa lain (`nl`, `fr`, `pl`, `it`, `es`, dll.)** — menggunakan ekspansi alfabet `a–z` + pemicu tahun berjalan/berikutnya (tanpa pemicu intent/musim khusus bahasa tersebut).
- **Impor Volume & CPC Asli dari Google Keyword Planner (`--impor-kp`)**:
  - Parser CSV toleran: mendeteksi pemisah **koma (`,`)**, **titik koma (`;`)**, atau **tab (`\t`)**; melewati baris judul/metadata di atas header; mendukung encoding UTF-16/UTF-8 BOM; serta mengenali header fleksibel bahasa **Inggris, Indonesia, dan Jerman**.
  - Menggabungkan data asli (`volume_asli`, `cpc_rendah`, `cpc_tinggi`) ke hasil riset berdasarkan kata kunci ternormalisasi, menandai `sumber_data` (`keyword-planner` bila terisi, `proksi` bila tidak), dan melaporkan jumlah kata kunci yang terisi data asli di ringkasan.
- **Klasifikasi Intent 5 Kelas (Memakai Batas Kata `\b`) & Peta `halaman_target` SEO**:
  1. `transaksional` -> `halaman produk/harga` (`kaufen`, `preis`, `bestellen`, `shop`, `angebot`, `günstig`, `rabatt`, `buy`, `price`, `cheap`, `order`, `deal`)
  2. `lokal` -> `halaman lokasi` (`in der nähe`, `near me`)
  3. `pertimbangan` -> `halaman perbandingan/review` (`beste`, `besten`, `best`, `test`, `vergleich`, `erfahrungen`, `bewertung`, `review`, `vs`, `alternative`)
  4. `informasional` -> `artikel panduan` (`wie`, `was`, `warum`, `anleitung`, `erklärung`, `how`, `what`, `why`, `guide`)
  5. `umum` -> `halaman kategori/topik` (kata kunci lainnya)
  - **Prioritas kelas saat cocok lebih dari satu**: `transaksional` > `lokal` > `pertimbangan` > `informasional` > `umum`.
- **Skor Proksi & Skor Prioritas Akhir SEO (`0–100`)**:
  - `skor_proksi`: gabungan berbobot frekuensi, posisi rata-rata saran, dan bobot intent.
  - `skor_prioritas`: skor prioritas akhir yang menggabungkan `skor_proksi` (atau **volume asli ternormalisasi** bila tersedia dari `--impor-kp`), dikali bobot intent, dikali **faktor peluang long tail** (bonus `>= 3` kata, penalti `1` kata).
- **Output Terminal, Rekomendasi SEO, & CSV 13 Kolom**:
  - Tabel terminal urut `skor_prioritas` menurun (dibatasi `--maks`, default `100`), otomatis menampilkan kolom `Vol Asli` dan `CPC` saat data Keyword Planner tersedia.
  - Ringkasan memuat tautan Google Trends, jumlah kata kunci yang terisi data asli KP, distribusi intent + halaman targetnya, **10 teratas transaksional**, **10 teratas pertimbangan**, **rekomendasi SEO anti kanibalisasi (satu intent satu halaman) & bukti pengalaman asli**, serta statistik request berhasil/gagal.
  - Ekspor CSV (`--out`) menyimpan **seluruh hasil unik** dalam 13 kolom UTF-8.
- **Tahan Gangguan & Mode `--self-test` Offline**:
  - Timeout `10` detik, jeda sopan `0.3` detik, error per request tidak memutus skrip, dan `Ctrl+C` tetap menampilkan serta menyimpan hasil parsial.
  - `--self-test` menjalankan 13 kelompok uji offline tanpa internet (intent, halaman target, normalisasi, skor proksi, skor prioritas, pemetaan rentang & tautan Trends, ekspansi tahun/musim, parser 3 bahasa Keyword Planner, penggabungan data, serta output tabel/ringkasan/CSV).

---

## Persyaratan

- **Python 3.10+** (tidak perlu `pip install` atau API key).

---

## Cara Pakai & Contoh

### 1. Riset Dasar Pasar Jerman (default `--negara DE`, `--rentang 12m`)

```bash
python3 riset-kata-kunci-jerman.py "kaffeevollautomat"
```

### 2. Riset dengan Rentang Tren 90 Hari & Ekspor CSV Lengkap

```bash
python3 riset-kata-kunci-jerman.py "kaffeevollautomat, espressomaschine" --negara DE --rentang 90d --maks 50 --out hasil-jerman.csv
```

> **Catatan:** `--maks 50` hanya membatasi tampilan tabel di terminal hingga 50 baris teratas, sedangkan file `hasil-jerman.csv` tetap menyimpan seluruh kata kunci unik yang berhasil dikumpulkan.

### 3. Menggabungkan Volume & CPC Asli dari Google Keyword Planner (`--impor-kp`)

```bash
python3 riset-kata-kunci-jerman.py "kaffeevollautomat" --negara DE --rentang 12m --impor-kp ekspor-kp.csv --out hasil-final.csv
```

### 4. Pasar Inggris Raya (`--negara GB`, bahasa otomatis `en`) & Tren 5 Tahun

```bash
python3 riset-kata-kunci-jerman.py "espresso machine, coffee grinder" --negara GB --rentang 5y --out hasil-uk.csv
```

### 5. Override Bahasa secara Manual (Swiss Prancis atau Ekspatriat di Jerman)

```bash
python3 riset-kata-kunci-jerman.py "machine à café" --negara CH --bahasa fr --out hasil-ch-fr.csv
python3 riset-kata-kunci-jerman.py "coworking space" --negara DE --bahasa en --rentang 30d
```

### 6. Pasar Eropa Lainnya (Belanda, Polandia, Italia, Spanyol, Prancis)

```bash
python3 riset-kata-kunci-jerman.py "koffiemachine" --negara NL --out hasil-nl.csv
python3 riset-kata-kunci-jerman.py "ekspres do kawy" --negara PL --maks 80
```

### 7. Riset Cepat Tanpa Ekspansi Alfabet `a–z`

Cocok bila ingin memanen pemicu intent + tahun/musim lebih cepat (`22` kueri per benih untuk `de`, `13` kueri per benih untuk `en`, `3` kueri per benih untuk bahasa lain):

```bash
python3 riset-kata-kunci-jerman.py "laufschuhe" --negara AT --tanpa-alfabet --rentang 7d
```

### 8. Menjalankan Self-Test Offline (Tanpa Internet)

```bash
python3 riset-kata-kunci-jerman.py --self-test
```

### 9. Menghentikan Lebih Awal dengan `Ctrl+C`

Tekan `Ctrl+C` kapan saja saat proses pengambilan saran berlangsung. Skrip akan berhenti rapi dan tetap mencetak tabel, ringkasan, tautan Trends, statistik request, serta menyimpan CSV parsial (bila `--out` dipakai).

---

## Opsi CLI, Pemetaan Negara, & Rentang Waktu

| Opsi | Default | Keterangan |
| --- | --- | --- |
| `kata_benih` | *(wajib, kecuali `--self-test`)* | Satu atau lebih kata benih dipisahkan koma. |
| `--negara` | `DE` | Kode negara target (`gl` Google Suggest & `geo` Trends): `DE`, `AT`, `CH`, `NL`, `FR`, `PL`, `IT`, `ES`, `GB`. |
| `--bahasa` | *(mengikuti `--negara`)* | Kode bahasa (`hl`), dapat menimpa default negara (mis. `de`, `en`, `fr`, `nl`). |
| `--rentang` | `12m` | Rentang waktu tautan Google Trends: `7d`, `30d`, `90d`, `12m`, `5y`. |
| `--impor-kp FILE_CSV` | *(tidak dipakai)* | Impor CSV ekspor Google Keyword Planner untuk mengisi `volume_asli`, `cpc_rendah`, `cpc_tinggi`. |
| `--maks N` | `100` | Jumlah maksimum baris yang ditampilkan di tabel terminal (minimal `1`). |
| `--out FILE_CSV` | *(tidak disimpan)* | Simpan seluruh kata kunci unik ke file CSV UTF-8 (13 kolom). |
| `--tanpa-alfabet` | `False` | Matikan ekspansi huruf `a–z` (tetap menjalankan pemicu intent `de`/`en` + tahun/musim). |
| `--self-test` | `False` | Jalankan pengujian offline dan keluar dengan kode `0` bila semua lulus. |

### Pemetaan `--rentang` ke Parameter Google Trends

Karena Google Suggest (autocomplete) **tidak memiliki data deret waktu**, parameter `--rentang` digunakan untuk membangun URL eksplorasi Google Trends (`https://trends.google.com/trends/explore?geo=...&date=...&q=...`) agar Anda bisa **membaca tren naik/turun dan musiman secara manual**:

| Nilai `--rentang` | Parameter `date` Google Trends | Kegunaan Utama |
| --- | --- | --- |
| `7d` | `now 7-d` | Memantau lonjakan mendadak / berita / promo singkat |
| `30d` | `today 1-m` | Memantau tren jangka pendek bulanan |
| `90d` | `today 3-m` | Memantau pergeseran minat kuartalan / perubahan musim |
| `12m` *(default)* | `today 12-m` | Melihat siklus 1 tahun penuh (Black Friday, Natal, musim panas/dingin) |
| `5y` | `today 5-y` | Menilai apakah niche sedang bertumbuh atau menurun secara jangka panjang |

Parameter `q` otomatis diisi maksimal **5 kata kunci dengan `skor_prioritas` tertinggi**, dipisahkan koma dan di-encode (`%2C` untuk koma, `%20` untuk spasi, serta encoding UTF-8 untuk karakter Jerman seperti `ä`, `ö`, `ü`, `ß`).

### Pemetaan Bahasa Default & Ekspansi per Negara

| Kode Negara | Negara | Bahasa Default (`hl`) | Ekspansi Otomatis per Kata Benih |
| --- | --- | --- | --- |
| `DE` | Jerman | `de` | Benih + `a–z` (26) + 17 pemicu intent DE + 2 tahun + 2 musim (`im winter`, `im sommer`) = 48 kueri |
| `AT` | Austria | `de` | Sama seperti `DE` (48 kueri) |
| `CH` | Swiss | `de` | Sama seperti `DE` (48 kueri) |
| `GB` | Inggris Raya | `en` | Benih + `a–z` (26) + 10 pemicu intent EN + 2 tahun = 39 kueri |
| `NL` | Belanda | `nl` | Benih + `a–z` (26) + 2 tahun = 29 kueri |
| `FR` | Prancis | `fr` | Benih + `a–z` (26) + 2 tahun = 29 kueri |
| `PL` | Polandia | `pl` | Benih + `a–z` (26) + 2 tahun = 29 kueri |
| `IT` | Italia | `it` | Benih + `a–z` (26) + 2 tahun = 29 kueri |
| `ES` | Spanyol | `es` | Benih + `a–z` (26) + 2 tahun = 29 kueri |

### Struktur 13 Kolom CSV (`--out`)

```csv
kata_kunci,intent,halaman_target,skor_prioritas,skor_proksi,frekuensi,posisi_rata_rata,volume_asli,cpc_rendah,cpc_tinggi,sumber_data,kata_benih,tautan_trends
kaffeevollautomat günstig online kaufen,transaksional,halaman produk/harga,82.5,82.5,4,1.75,4400,0.52,2.10,keyword-planner,kaffeevollautomat,"https://trends.google.com/trends/explore?geo=DE&date=today%2012-m&q=..."
kaffeevollautomat kaufen,transaksional,halaman produk/harga,79.8,87.4,6,1.83,12100,0.45,1.85,keyword-planner,kaffeevollautomat,
kaffeevollautomat siemens,umum,halaman kategori/topik,9.1,43.5,1,6.00,,,,proksi,kaffeevollautomat,
```

**Penjelasan kolom penting:**
- `halaman_target`: rekomendasi jenis halaman sesuai intent (`halaman produk/harga`, `halaman perbandingan/review`, `artikel panduan`, `halaman lokasi`, atau `halaman kategori/topik`).
- `volume_asli`, `cpc_rendah`, `cpc_tinggi`: hanya terisi bila cocok dengan file `--impor-kp`. Jika tidak memakai `--impor-kp` atau kata kunci tidak ada datanya, ketiganya **kosong** (tidak ada angka tebakan). Bila akun Google Ads menampilkan volume sebagai rentang (misalnya `1K - 10K`), teks rentang tetap dipertahankan apa adanya.
- `sumber_data`: bernilai `keyword-planner` bila minimal satu metrik asli (volume atau CPC) terisi dari impor, atau `proksi` bila tidak.
- `tautan_trends`: **secara konsisten hanya diisi pada baris teratas (baris ke-1 / peringkat 1)** berisi tautan perbandingan hingga 5 kata kunci `skor_prioritas` teratas, dan **dikosongkan pada baris ke-2 dan seterusnya** agar file CSV tetap rapi tanpa mengulang URL panjang di setiap baris.

---

## Format CSV Google Keyword Planner (`--impor-kp`)

Parser `--impor-kp` dirancang toleran terhadap ekspor asli dari antarmuka Google Ads Keyword Planner:
- Otomatis mendeteksi pemisah **tab (`\t`)**, **titik koma (`;`)**, atau **koma (`,`)**.
- Otomatis melewati baris judul/metadata dan rentang tanggal di atas baris header.
- Mendukung encoding **UTF-16 (dengan BOM)**, **UTF-8 (dengan/tanpa BOM)**, hingga **CP1252/Latin-1**.
- Mengenali nama kolom dalam 3 bahasa (serta variasi penulisan minor):
  - **Kata kunci**: `Keyword`, `Kata kunci`, `Suchbegriff`
  - **Volume**: `Avg. monthly searches`, `Rata-rata penelusuran bulanan`, `Durchschnittliche monatliche Suchanfragen` / `Durchschn. Suchanfragen pro Monat`
  - **CPC rendah/tinggi**: `Top of page bid (low/high range)`, `Tawaran bagian atas halaman (rentang rendah/tinggi)`, `Gebot für obere Positionen (niedriger/hoher Bereich)`

### Contoh 1 — Ekspor Bahasa Inggris (Pemisah Tab / TSV)

```tsv
Keyword Stats 2026-12-01 at 10_00_00
December 1, 2025 - November 30, 2026
Keyword	Currency	Avg. monthly searches	Competition	Top of page bid (low range)	Top of page bid (high range)
kaffeevollautomat kaufen	EUR	12,100	High	0.45	1.85
beste kaffeevollautomat	EUR	1K – 10K	Medium	0.30	1.10
wie kaffeevollautomat reinigen	EUR	2,400	Low	—	—
```

### Contoh 2 — Ekspor Bahasa Indonesia (Pemisah Koma / CSV)

```csv
Statistik Kata Kunci 2026-12-01
1 Des 2025 - 30 Nov 2026
Kata kunci,Mata uang,Rata-rata penelusuran bulanan,Persaingan,Tawaran bagian atas halaman (rentang rendah),Tawaran bagian atas halaman (rentang tinggi)
"kaffeevollautomat kaufen",IDR,"12.100",Tinggi,"Rp 7.500,50","Rp 28.000,00"
"kaffee in der nähe",IDR,"1.000 - 10.000",Sedang,"4.200","15.500"
```

### Contoh 3 — Ekspor Bahasa Jerman (Pemisah Titik Koma / Excel DE)

```csv
Keyword-Statistiken 2026-12-01 um 10:00
1. Dez. 2025 - 30. Nov. 2026
Suchbegriff;Währung;Durchschnittliche monatliche Suchanfragen;Wettbewerb;Gebot für obere Positionen (niedriger Bereich);Gebot für obere Positionen (hoher Bereich)
kaffeevollautomat günstig online kaufen;EUR;4.400;Hoch;0,52 €;2,10 €
kaffeevollautomat;EUR;49.500;Hoch;0,65 €;2,40 €
```

---

## Penjelasan Skor Proksi, Skor Prioritas, & Keterbatasan Data

### 1. Skor Proksi (`skor_proksi`, `0–100`)

`Skor Proksi` bukan angka volume pencarian, melainkan indeks relatif dari sinyal autocomplete Google Suggest. Konstanta bobotnya ada di bagian atas `riset-kata-kunci-jerman.py`:

| Komponen | Konstanta di Skrip | Bobot | Cara Penghitungan |
| --- | --- | --- | --- |
| **Frekuensi Kemunculan** | `BOBOT_SKOR_FREKUENSI` | `45%` (`0.45`) | Normalisasi logaritmik `ln(1 + f) / ln(1 + max(f_maks, 5))`. |
| **Posisi Saran Rata-rata** | `BOBOT_SKOR_POSISI` | `25%` (`0.25`) | Posisi `1` mendapat `1.00`, turun `0.10` per peringkat hingga posisi `10` (`0.10`). |
| **Bobot Kelas Intent** | `BOBOT_SKOR_INTENT` | `30%` (`0.30`) | `transaksional = 1.00`, `lokal = 0.85`, `pertimbangan = 0.70`, `informasional = 0.45`, `umum = 0.25`. |

```text
Skor Proksi = 100 * (0.45 * S_frekuensi + 0.25 * S_posisi + 0.30 * S_intent)
```

### 2. Skor Prioritas Akhir (`skor_prioritas`, `0–100`)

`skor_prioritas` menentukan urutan akhir tabel, ringkasan, CSV, dan 5 kandidat teratas untuk tautan Google Trends. Rumusnya memakai konstanta bernama jelas:

```text
Skor Prioritas = (Skor Dasar * BOBOT_INTENT[intent] * Faktor Long Tail) / FAKTOR_NORMALISASI_PRIORITAS
```

Rincian setiap variabel:
- **Skor Dasar (`0–100`)**:
  - Jika kata kunci memiliki `volume_asli` valid dari `--impor-kp`, memakai normalisasi logaritmik `100 * ln(1 + volume) / ln(1 + max(volume_maks, VOLUME_REFERENSI_MINIMUM))` (dengan `VOLUME_REFERENSI_MINIMUM = 1000.0`). Untuk volume berbentuk rentang (misal `1K - 10K`), titik tengah logaritmik (`sqrt(bawah * atas)`) dipakai khusus untuk perhitungan skor tanpa mengubah teks rentang di CSV.
  - Jika tidak memiliki volume asli, memakai `skor_proksi`.
- **Bobot Intent (`BOBOT_INTENT`)**: `transaksional = 1.00`, `lokal = 0.85`, `pertimbangan = 0.70`, `informasional = 0.45`, `umum = 0.25`.
- **Faktor Peluang Long Tail**:
  - `>= 3` kata (`BATAS_KATA_LONG_TAIL = 3`): bonus `FAKTOR_LONG_TAIL_PANJANG = 1.20` (lebih spesifik & peluang peringkat lebih tinggi).
  - `2` kata: netral `FAKTOR_LONG_TAIL_SEDANG = 1.00`.
  - `1` kata: penalti `FAKTOR_LONG_TAIL_PENDEK = 0.75` (*head term* terlalu luas & sangat kompetitif).
- **Normalisasi Rentang (`FAKTOR_NORMALISASI_PRIORITAS`)**: `max(BOBOT_INTENT) * FAKTOR_LONG_TAIL_PANJANG = 1.20`, menjaga rentang akhir tepat di `0.0–100.0` tanpa memotong/meratakan banyak kata kunci teratas menjadi `100.0`.

### 3. Keterbatasan yang Wajib Dipahami

1. **Autocomplete Bukan Volume Asli & Tidak Punya Data Waktu**: Google Suggest tidak menyediakan volume bulanan, CPC, maupun histori tren. Tanpa `--impor-kp`, `volume_asli` dan `cpc_*` sengaja dikosongkan. Tren naik/turun harus diperiksa manual lewat tautan **Google Trends**.
2. **Sifat Relatif per Sesi Riset**: Normalisasi frekuensi maupun volume asli bergantung pada kumpulan kata kunci dalam satu eksekusi. Jangan membandingkan angka skor mentah secara mutlak antar sesi dengan kata benih berbeda.
3. **Pengaruh Lokasi IP & Dinamika Google**: Meski `gl` dan `hl` sudah dikirim, hasil Google Suggest dapat sedikit berubah mengikuti waktu, musim, dan lokasi IP jaringan Anda.
4. **Cakupan Bahasa Pemicu Intent & Klasifikasi**: Aturan pemicu intent dan regex klasifikasi saat ini dioptimalkan untuk **Jerman (`de`)** dan **Inggris (`en`)**; pemicu musim (`im winter`, `im sommer`) khusus untuk `de`.
5. **Batas Permintaan (Rate Limit)**: Skrip memakai jeda `0.3` detik dan timeout `10` detik agar sopan. Menjalankan terlalu banyak kata benih sekaligus (>15 benih) tetap berisiko terkena pembatasan sementara (HTTP `429`).

---

## Strategi SEO Singkat

### 1. Urutan Validasi Data: Suggest -> Google Trends -> Keyword Planner

1. **Penemuan (Google Suggest)**: Jalankan skrip ini dengan `--negara`, `--rentang`, dan `--out kandidat.csv` untuk memanen kandidat kata kunci lengkap beserta intent dan halaman targetnya.
2. **Validasi Tren Naik/Turun (Google Trends — Baca Manual)**: Buka tautan **Google Trends** dari ringkasan terminal atau baris pertama kolom `tautan_trends` di CSV. Periksa apakah minat pencarian sedang **naik, stabil, atau menurun**, kapan puncak musimannya (misalnya musim dingin `im winter` vs musim panas `im sommer`, Black Friday, Natal), dan wilayah bagian mana yang paling tinggi permintaannya. Jangan membuang waktu pada kata kunci yang trennya terus turun dalam 12 bulan–5 tahun.
3. **Validasi Volume & CPC Asli (Google Keyword Planner -> `--impor-kp`)**: Ambil kandidat yang lolos cek Trends, masukkan ke Google Keyword Planner (*Get search volume and forecasts*) dengan **Location** & **Language** sesuai pasar target Eropa dan **Search network = Google**. Ekspor hasilnya ke CSV, lalu jalankan ulang skrip dengan `--impor-kp ekspor-kp.csv --out final.csv` agar `volume_asli`, `cpc_rendah`, `cpc_tinggi`, dan `skor_prioritas` terhitung berbasis data asli.

### 2. Prioritaskan Intent Bernilai Uang & Peluang Long Tail

- Mulailah produksi konten dari intent yang paling dekat dengan transaksi: **`transaksional`** (`kaufen`, `preis`, `günstig`, `buy`) dan **`lokal`** (`in der nähe`, `near me`), diikuti **`pertimbangan`** (`test`, `vergleich`, `erfahrungen`, `review`, `vs`).
- Kata kunci **long tail (`>= 3` kata)** dengan CPC asli tinggi di Keyword Planner umumnya jauh lebih cepat masuk halaman 1 dan mengonversi dibanding kata kunci 1 kata (*head term*) yang didominasi *Amazon.de*, *Idealo*, atau media besar.
- Gunakan konten **`informasional`** (`wie`, `anleitung`, `how`, `guide`) sebagai pendukung topikal yang mengirim tautan internal (*internal link*) ke halaman transaksional & perbandingan Anda.

### 3. Satu Intent Satu Halaman (Anti Kanibalisasi) & Bukti Pengalaman Asli

- Terapkan disiplin **satu intent satu halaman** sesuai peta `halaman_target`:
  - `transaksional` -> **halaman produk/harga**
  - `pertimbangan` -> **halaman perbandingan/review**
  - `informasional` -> **artikel panduan**
  - `lokal` -> **halaman lokasi**
  - `umum` -> **halaman kategori/topik**
- Jangan membuat dua halaman berbeda untuk menargetkan topik & intent yang sama (misalnya dua artikel review berbeda untuk produk yang sama), dan jangan memaksa halaman jualan sekaligus menjadi artikel tutorial panjang — itu memicu **kanibalisasi kata kunci** sehingga peringkat keduanya melemah.
- **Bukti pengalaman asli** adalah pembeda utama di pasar Jerman/Eropa yang sangat kritis terhadap kualitas informasi: sertakan foto/video uji langsung, data pengukuran nyata, kelebihan dan kekurangan yang jujur, perbandingan spesifikasi terverifikasi, serta rincian garansi/pengiriman/harga pasar lokal agar konten Anda sulit dikalahkan artikel generik.

---

## Ringkasan Pengujian Mandiri Offline (`--self-test`)

Menjalankan `python3 riset-kata-kunci-jerman.py --self-test` akan menguji seluruh logika secara offline (tanpa koneksi internet):

1. Klasifikasi 5 kelas intent (Jerman + Inggris), batas kata `\b`, dan prioritas multi-cocok.
2. Pemetaan `halaman_target` untuk seluruh 5 kelas intent.
3. Deduplikasi, normalisasi spasi/huruf, frekuensi, posisi rata-rata, kata benih asal, dan status `proksi` tanpa impor KP.
4. Skor proksi `0–100`, konsistensi bobot, dan sensitivitas metrik.
5. Skor prioritas akhir `0–100`, bonus long tail (`>= 3` kata), penalti `1` kata, bobot intent, normalisasi volume asli, dan urutan menurun.
6. Pemetaan 5 pilihan `--rentang` ke parameter `date` Google Trends dan pembuatan tautan ter-encode maksimal 5 kata kunci.
7. Pemetaan bahasa default 9 negara dan validasi argumen CLI (`--negara`, `--bahasa`, `--rentang`, `--impor-kp`, `--maks`).
8. Ekspansi kueri Jerman (`de`), Inggris (`en`), bahasa lain, `--tanpa-alfabet`, termasuk pemicu tahun berjalan/berikutnya dan frasa musim Jerman (`im winter`, `im sommer`).
9. Parser impor Google Keyword Planner dengan contoh CSV mock 3 varian bahasa (Inggris/tab, Indonesia/koma, Jerman/titik koma), baris metadata, UTF-16 BOM, dan penolakan header tidak valid.
10. Penggabungan data Keyword Planner berdasarkan kata kunci ternormalisasi, pembaruan `sumber_data`, pengaruh volume asli ke `skor_prioritas`, dan kejujuran data (tanpa CPC tebakan).
11. Penguraian JSON mock (karakter `ä/ö/ü/ß`), tabel terminal (dengan & tanpa data KP), ringkasan rekomendasi SEO + tautan Trends + statistik KP, serta verifikasi 13 kolom CSV dan penempatan `tautan_trends` hanya pada baris ke-1.
