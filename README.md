# Praktikum K3s: Smart Bus Stop

Bahan **Modul 10 Workshop Edge Computing** untuk menjalankan layanan estimasi kedatangan bus (ETA) di Halte A. Praktikum memakai satu Raspberry Pi sebagai K3s Server, satu Raspberry Pi ARM64 sebagai Agent, dan laptop untuk mengirim telemetri sintetis. Dasbor penumpang dilayani oleh aplikasi ETA.

**Revisi Modul 10:** [`7294dc7`](https://github.com/danielferennn/praktikum-k3s/tree/7294dc7774bb3458dca5eab94596eefa35607341). Gunakan hash lengkapnya pada Tabel 3 atau ikuti revisi lain jika ditetapkan pengelola kelas. Dokumen Modul 10 dan lembar alokasi dibagikan terpisah.

- **Percobaan utama:** simulator → ETA → dasbor. ETA menyimpan catatan bus dalam memori, sehingga dijalankan sebagai satu replika.
- **Tugas Laporan Resmi:** simulator → Processor → ETA → dasbor. Processor memvalidasi dan meneruskan pesan tanpa menyimpan catatan bus. Mahasiswa melengkapi manifest Processor dan HPA, lalu menguji scaling manual sebelum mengaktifkan HPA.

## Mulai di laptop, tanpa K3s

Gunakan Bash, Git, dan Python 3.10+ dengan `venv` dan pip. Untuk mencoba aplikasi secara manual, siapkan juga `curl` dan peramban.

### Clone dan jalankan uji

Jalankan dari direktori induk yang belum memiliki folder `praktikum-k3s`. Jika sudah memiliki checkout dengan pekerjaan lokal, gunakan direktori terpisah agar perubahan tidak tertimpa.

```bash
git clone https://github.com/danielferennn/praktikum-k3s.git &&
  cd praktikum-k3s &&
  git switch --detach 7294dc7774bb3458dca5eab94596eefa35607341
```

Setelah checkout berhasil, dari akar repo:

```bash
python3 -m venv .venv &&
  .venv/bin/python -m pip install -r requirements.txt &&
  .venv/bin/python -m unittest discover -s tests -v
```

Uji integrasi menjalankan ETA dan Processor pada port loopback sementara. Uji tidak memerlukan Kubernetes, Raspberry Pi, atau data kendaraan nyata.

### Coba ETA dan dasbor

Dari akar repo, jalankan ETA di terminal pertama:

```bash
.venv/bin/python edge/main.py --host 127.0.0.1 --port 8101
```

Di terminal kedua, dari akar repo, kirim satu sampel dan baca hasilnya:

```bash
ETA_URL=http://127.0.0.1:8101
SAMPLE=$(mktemp) &&
  .venv/bin/python simulator/make_sample.py > "$SAMPLE" &&
  curl -fsS "$ETA_URL/ready" &&
  curl -i -H 'Content-Type: application/json' \
    --data-binary "@$SAMPLE" "$ETA_URL/telemetry" &&
  curl -fsS "$ETA_URL/eta"
```

Buka dasbor di [`http://127.0.0.1:8101/`](http://127.0.0.1:8101/) saat sampel masih segar. Pengiriman pertama diharapkan menghasilkan `202`. Kirim ulang `$SAMPLE` untuk melihat `409 duplicate`; buat sampel baru untuk percobaan baru. Untuk menjalankan simulator selama tiga putaran:

```bash
.venv/bin/python simulator/simulator.py --endpoints "$ETA_URL/telemetry" \
  --ticks 3 --interval 1 --bus-prefix "lokal-$(date +%s)"
```

### Coba Processor secara opsional

Biarkan ETA berjalan. Jalankan Processor di terminal terpisah dari akar repo:

```bash
HOST=127.0.0.1 PORT=8100 ETA_URL=http://127.0.0.1:8101 .venv/bin/python -m processor.main
```

Setelah `curl -fsS http://127.0.0.1:8100/ready` berhasil, ulangi pengujian sampel dengan **sampel baru** dan tujuan POST `http://127.0.0.1:8100/telemetry`. Baca hasilnya di `/vehicles` atau `/eta` pada port ETA `8101`. Dasbor tetap disajikan oleh ETA. Hentikan kedua layanan dengan `Ctrl+C`.

## Isi repository

| Lokasi | Isi |
| --- | --- |
| [`edge/`](edge/) | Layanan ETA, dasbor penumpang, dan Dockerfile ETA. |
| [`processor/`](processor/) | Layanan penerus telemetri dan Dockerfile Processor. |
| [`simulator/`](simulator/) | Simulator, pembuat sampel, dan data rute Halte A. |
| [`requirements.txt`](requirements.txt) | Dependensi Python untuk laptop dan image container. |
| [`k3s/eta/`](k3s/eta/) | Dasar Deployment dan Service ETA, serta contoh ConfigMap. Salin ke direktori kerja dan isi nilai alokasi. |
| [`k3s/templates/eta/`](k3s/templates/eta/) | Kerangka latihan tambahan; bukan input deployment Bagian B. |
| [`k3s/templates/processor/`](k3s/templates/processor/), [`k3s/templates/hpa/`](k3s/templates/hpa/) | Kerangka Tugas Laporan Resmi yang harus dilengkapi mahasiswa. |
| [`tests/`](tests/) | Uji lokal logika ETA, kontrak HTTP, dan kedua jalur telemetri. |

## Praktikum di cluster K3s

Di laptop, siapkan juga SSH dan `kubectl` yang kompatibel dengan versi API Server. Pengelola memberikan namespace kelompok, Agent dan label penempatan, NodePort ETA dan Processor, referensi image, serta bundel kubeconfig terbatas. Bahan tersebut **bukan** bagian dari clone. Jangan memakai kubeconfig admin sebagai pengganti akses kelompok.

| Bagian modul | Yang dikerjakan mahasiswa |
| --- | --- |
| A. Persiapan K3s | Periksa Server, Agent, konteks, identitas, dan izin kelompok. |
| B. Deployment ETA | Salin manifest dari `k3s/eta/`, buat ConfigMap `routes-halte-a` dari `simulator/routes.json`, dan isi `LABEL_HALTE_ALOKASI`, `REFERENSI_ETA_TERVERIFIKASI`, serta `PORT_ETA_ALOKASI`. Validasi salinan dengan dry-run klien lalu server sebelum menerapkannya. |
| C. Integrasi SmartBus | Periksa readiness, kirim telemetri ke NodePort alokasi dengan `--endpoints`, dan cocokkan hasil API dengan dasbor. |
| D. Pengujian | Amati self-healing, perubahan `DWELL_TIME_S`, rollback, dan metrik pada namespace kelompok. Pod pengganti tidak membawa catatan kendaraan lama. |
| F. Tugas Laporan Resmi | Lengkapi dan terapkan Processor. Uji satu dan dua replika, kembalikan ke satu, lalu aktifkan HPA khusus Processor. HPA memerlukan Metrics Server dan CPU request. |

**Jangan menerapkan direktori `k3s/` langsung.** Gunakan salinan yang sudah diisi, namespace yang disetujui lewat `-n "$NS"`, dan data sintetis. API telemetri tidak diautentikasi; batasi akses ke jaringan lab. Namespace dan RBAC saja tidak mengisolasi trafik, dan NodePort dapat terbuka pada node lain. Jangan simpan bundel akses atau arsip image di Git.

### Image ARM64

Kedua Dockerfile menggunakan `python:3.12-slim` dan **akar repo** sebagai konteks build. Pada host Linux ARM64 yang diizinkan, gunakan Buildah dan referensi image dari lembar alokasi:

```bash
read -r -p 'Referensi image ETA alokasi: ' ETA_IMAGE
read -r -p 'Referensi image Processor alokasi: ' PROC_IMAGE
buildah bud --arch arm64 --format docker -f edge/Dockerfile -t "$ETA_IMAGE" .
buildah bud --arch arm64 --format docker -f processor/Dockerfile -t "$PROC_IMAGE" .
```

Bagian B modul menjelaskan ekspor, checksum, dan impor. Build lokal tidak membuat image tersedia di containerd K3s. Sebelum deployment dengan `imagePullPolicy: Never`, pengelola perlu memastikan referensi, platform `linux/arm64`, dan ID image cocok pada Agent alokasi. Jika image sudah disediakan, ikuti jalur verifikasi di modul; jangan mengimpor image tanpa izin.

## Ringkasan API

| Layanan | Endpoint |
| --- | --- |
| ETA | `GET /health`, `/ready`, `/info`, `/vehicles`, `/eta`, `/stats`, `/stop-relevance`, dan dasbor `/`; `POST /telemetry`. |
| Processor | `GET /health` dan `/ready`; `POST /telemetry`. Readiness Processor memeriksa `/health` ETA. |

Payload telemetri memuat `bus_id`, `trip_id`, `seq`, `ts_ms` (milidetik), `route_id`, `progress_m`, `speed_kmh`, dan `status`. Untuk contoh payload yang dapat dikirim, jalankan [`simulator/make_sample.py`](simulator/make_sample.py).

`202` berarti sampel diterima, `409` berarti duplikat atau urutan lebih lama, dan `422` menandakan payload tidak lolos validasi, misalnya posisi di luar panjang rute. Processor membedakan respons ETA yang tidak sesuai kontrak (`502`), ETA yang tidak terjangkau (`503`), dan timeout ke ETA (`504`). Jika POST timeout, periksa ID pada `/vehicles` sebelum mengirim ulang.

## Jika percobaan gagal

| Gejala | Pemeriksaan pertama |
| --- | --- |
| `Forbidden` atau konteks tidak cocok | Cocokkan namespace dan konteks. Gunakan `kubectl auth whoami` dan `kubectl auth can-i`; hubungi pengelola bila izin kurang. |
| Pod `Pending` atau `ErrImageNeverPull` | Baca event Pod. Cocokkan label, arsitektur, kapasitas dan referensi image pada Agent, bukan pada Docker laptop. |
| NodePort tidak terjangkau | Periksa port alokasi, selector, readiness dan EndpointSlice. Jangan mengganti port atau kebijakan jaringan tanpa pengelola. |
| `/eta` kosong setelah POST | Periksa ID sampel pada `/vehicles`, usia telemetri, posisi bus dan statusnya. |
| Metrik atau target HPA tidak tersedia | Periksa request CPU, izin metrics API dan sampel Metrics Server. Catat keterbatasannya, jangan menambah beban untuk memaksa scale-out. |

## Batas verifikasi

Pada revisi Modul 10 di atas, instalasi dependensi dan empat uji lokal lulus dari clone bersih GitHub. Build ARM64, impor ke Agent, jalur NodePort, dan perilaku HPA tidak diverifikasi pada revisi itu. Ikuti prosedur modul dan catat hasil untuk alokasi kelas Anda.

## Lisensi dan distribusi

Repository ini belum memiliki lisensi sumber terbuka. Ketersediaan kode di GitHub tidak dengan sendirinya memberi izin untuk menyalin, memodifikasi, atau mendistribusikan ulang. Hubungi pemilik hak untuk izin di luar penggunaan praktikum. Dependensi mengikuti lisensi masing-masing.
