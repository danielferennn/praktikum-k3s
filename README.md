# Smart Bus Stop: praktikum K3s

Repository Modul 10 Workshop Edge Computing untuk menghitung estimasi kedatangan bus di Halte A. Simulator menghasilkan telemetri sintetis pada laptop. Raspberry Pi A menjalankan K3s Server; Raspberry Pi B adalah Agent pada skenario alokasi kelas. Nama dan label node mengikuti perangkat yang benar-benar dialokasikan. Service ETA mengarah ke Pod pada Agent, bukan lewat aplikasi di control plane.

- **Percobaan utama:** simulator → ETA → dasbor. ETA menyimpan data kendaraan dalam memori proses; pertahankan satu replika.
- **Tugas Laporan Resmi:** simulator → Telemetry Processor → ETA → dasbor. Processor memvalidasi dan meneruskan data tanpa menyimpan catatan bus. Mahasiswa melengkapi manifest Processor, menguji skala manual, lalu mengonfigurasi HPA **hanya untuk Processor**.

## Mulai dari checkout kelompok

Siapkan laptop dengan Bash, Git, Python 3.10+ (`venv` dan pip), `curl`, peramban, SSH, dan `kubectl` yang kompatibel dengan API K3s. Lab menggunakan dua Raspberry Pi dengan Linux 64-bit; Agent harus ARM64. Untuk build sendiri gunakan host Linux ARM64 berizin dengan Buildah. Jika tidak ada host build, konfirmasi image siap pakai dengan pengelola.

Gunakan akses Git dan **revisi yang dikonfirmasi pengelola untuk kelas**. Perintah berikut dijalankan di laptop pada direktori yang belum memiliki `praktikum-k3s`.

```bash
git clone https://github.com/danielferennn/praktikum-k3s.git &&
  cd praktikum-k3s || exit 1
read -r -p 'Revisi praktikum dari pengelola: ' REV
git switch --detach "$REV"
git rev-parse --short HEAD
```

Jika sudah punya checkout, jangan timpa pekerjaan lokal. Edisi editorial lama menuliskan `2f77a20`; revisi itu memuat konfigurasi historis. Gunakan pin baru hanya setelah pengelola menerbitkannya dan menyelaraskan instruksi Bagian B.1.

| Lokasi | Kategori | Penggunaan |
| --- | --- | --- |
| `edge/`, `processor/` | Disediakan | Source layanan dan Dockerfile; dasbor disajikan ETA. |
| `simulator/`, `requirements.txt` | Disediakan | Simulator, generator sampel, rute, dan paket Python. |
| `k3s/eta/` | Konfigurasi mahasiswa | ConfigMap rute contoh serta dasar Deployment dan Service ETA. Salin, isi alokasi, dan validasi. |
| `k3s/templates/eta/` | Latihan tambahan | Kerangka ETA dan Namespace. Bukan input deployment Bagian B. |
| `k3s/templates/processor/`, `k3s/templates/hpa/` | Tugas mahasiswa | Kerangka yang belum siap diterapkan, bukan solusi tugas. |
| `tests/` | Disediakan | Uji lokal logika ETA, kontrak HTTP, dan simulator. |

## Uji lokal sebelum ke cluster

Diperlukan Python 3.10+ dan pip. Lingkungan virtual terpisah menjaga dependensi proyek tidak mengubah Python sistem.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Jalankan uji dari akar repo. Uji integrasi membuka port sementara pada loopback, tidak menghubungi cluster atau kendaraan nyata.

```bash
.venv/bin/python -m pip check
.venv/bin/python -m compileall -q edge processor simulator tests
.venv/bin/python -m unittest discover -s tests -v
```

Untuk mencoba manual, mulai ETA pada terminal 1. Jalankan Processor pada terminal 2 hanya bila ingin mencoba jalur tugas:

```bash
# Terminal 1: ETA, port 8101
.venv/bin/python edge/main.py --host 127.0.0.1 --port 8101
```

```bash
# Terminal 2: processor, port 8100; harus mengarah ke ETA lokal
HOST=127.0.0.1 PORT=8100 ETA_URL=http://127.0.0.1:8101 .venv/bin/python -m processor.main
```

Di terminal laptop berikutnya, coba jalur utama sebelum beralih ke Processor:

```bash
mkdir -p work
ETA_URL=http://127.0.0.1:8101
curl -fsS "$ETA_URL/ready"
.venv/bin/python simulator/make_sample.py > work/sampel.json
curl -i -H 'Content-Type: application/json' \
  --data-binary @work/sampel.json "$ETA_URL/telemetry"
curl -fsS "$ETA_URL/eta"
.venv/bin/python simulator/simulator.py --endpoints "$ETA_URL/telemetry" \
  --ticks 3 --interval 1 --bus-prefix "lokal-$(date +%s)"
```

Buka `http://127.0.0.1:8101/` untuk dasbor. Pengiriman ulang berkas yang sama menguji 409; buat sampel baru untuk pengujian baru. Untuk jalur tugas, tunggu `curl -fsS http://127.0.0.1:8100/ready`, kirim sampel baru ke `http://127.0.0.1:8100/telemetry`, lalu baca `/vehicles` pada ETA. Hentikan kedua layanan dengan Ctrl+C.

## Source dan image

Kedua Dockerfile memakai konteks **akar repo** dan base `python:3.12-slim`. Pada host build Linux ARM64 yang diizinkan, isi referensi lengkap dari lembar alokasi:

```bash
read -r -p 'Referensi image ETA alokasi: ' ETA_IMAGE
read -r -p 'Referensi image Processor alokasi: ' PROC_IMAGE
buildah bud --arch arm64 --format docker -f edge/Dockerfile -t "$ETA_IMAGE" .
buildah bud --arch arm64 --format docker -f processor/Dockerfile -t "$PROC_IMAGE" .
```

Jalur ekspor, checksum dan impor ada di Bagian B modul. Build lokal tidak mengisi containerd K3s. Operator berizin memverifikasi referensi, platform `linux/arm64`, dan ID image pada Agent sebelum `imagePullPolicy: Never` dipakai. Jangan melakukan push atau impor tanpa izin. Image Processor menyediakan rute bawaan untuk uji lokal; pada cluster gunakan mount ConfigMap dan `ETA_URL=http://eta-halte-a:8101` dalam namespace yang sama.

## Endpoint

ETA menyediakan `GET /health`, `/ready`, `/info`, `/vehicles`, `/eta`, `/stats`, `/stop-relevance`, serta dasbor `/`. Processor menyediakan `GET /health` dan `/ready`; readiness memeriksa `/health` ETA.

Kedua layanan menerima `POST /telemetry` dengan `bus_id`, `trip_id`, `seq`, `ts_ms` (milidetik), `route_id`, `progress_m`, `speed_kmh` dan `status`. Sampel baru menghasilkan 202; duplikat atau urutan lama 409; posisi di luar rute 422. Processor membedakan respons downstream tidak sesuai (502), ETA tidak terjangkau (503), dan timeout ke ETA (504). Jika klien timeout, periksa ID pada `/vehicles` sebelum mengirim ulang.

## Alur K3s sesuai Modul 10

1. **Bagian A:** pengelola mengalokasikan namespace, Agent, label, dua NodePort yang tidak bentrok, image dan bundel akses terbatas. Mahasiswa memeriksa konteks, identitas dan izin; tidak memakai kubeconfig admin. Di cluster bersama, namespace dan RBAC saja tidak membatasi jaringan atau penempatan.
2. **Bagian B:** salin Deployment dan Service dari `k3s/eta/`, lalu bentuk ConfigMap `routes-halte-a` dari `simulator/routes.json` sesuai modul. Ganti `LABEL_HALTE_ALOKASI`, `REFERENSI_ETA_TERVERIFIKASI` dan `PORT_ETA_ALOKASI` pada salinan, bukan pada sumber. Manifest sudah tanpa `metadata.namespace`; pakai `-n \"$NS\"`. Pertahankan `arm64`, `Never`, dan pengaturan Pod Security `restricted` yang sudah ada; jangan menambah kunci YAML kedua. Tambahkan strategi rolling update sesuai modul. Periksa lagi namespace, selector dan angka NodePort alokasi sebelum dry-run klien, dry-run server dan apply. Jangan terapkan `k3s/` langsung.
3. **Bagian C:** hubungi NodePort ETA yang dialokasikan melalui IP Agent. Gunakan `--endpoints` eksplisit agar simulator tidak mengirim ke tujuan keliru. Cek readiness, kirim data sintetis, lalu bandingkan hasil API dan dasbor.
4. **Bagian D:** lakukan self-healing, ubah `DWELL_TIME_S`, rollback, dan sampling `kubectl top pods` hanya pada namespace kelompok yang diizinkan. Pod pengganti tidak membawa data lama; rollback tidak memulihkan data. CPU tidak wajib meningkat selama sampel.
5. **Bagian F:** lengkapi Deployment/Service Processor dan HPA dari direktori template. Terapkan Processor dulu, uji integrasi dan scaling manual sebelum memasang HPA. HPA memerlukan Metrics Server dan CPU request; hasil tanpa scale-out tetap sah bila didukung pengamatan.

**Akses:** jangan simpan token, kubeconfig, atau arsip image di Git. API telemetri tidak diautentikasi; gunakan jaringan lab terbatas dan data sintetis. NodePort dapat terekspos di node lain, bukan hanya pada alamat Agent yang dipakai pengujian.

## Jika percobaan gagal

| Gejala | Pemeriksaan pertama |
| --- | --- |
| `Forbidden` atau konteks tidak cocok | Cocokkan namespace dan konteks. Gunakan `kubectl auth whoami` dan `kubectl auth can-i`; hubungi pengelola bila izin kurang. |
| Pod `Pending` atau `ErrImageNeverPull` | Baca event Pod. Cocokkan label, arsitektur, kapasitas dan referensi image pada Agent, bukan pada Docker laptop. |
| NodePort tidak terjangkau | Periksa port alokasi, selector, readiness dan EndpointSlice. Jangan mengganti port atau kebijakan jaringan tanpa pengelola. |
| `/eta` kosong setelah POST | Periksa ID sampel pada `/vehicles`, usia telemetri, posisi bus dan statusnya. |
| Metrik atau target HPA tidak tersedia | Periksa request CPU, izin metrics API dan sampel Metrics Server. Catat keterbatasannya, jangan menambah beban untuk memaksa scale-out. |

## Lisensi dan distribusi

Lisensi kode sumber dan izin publikasi belum ditetapkan dalam sumber yang diperiksa. Repository ini belum memiliki lisensi terbuka; jangan mempublikasikan atau mendistribusikannya sampai pemilik hak memberi izin dan lisensi disepakati. Dependensi memiliki lisensi masing-masing.
