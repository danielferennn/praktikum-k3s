# Smart Bus Stop: praktikum K3s

Repository Modul 10 untuk Smart Bus Stop Halte A. ETA menghitung estimasi dan menyajikan dashboard; Processor stateless memvalidasi dan meneruskan telemetry ke ETA; simulator mengirim data sintetis. ETA menyimpan state dalam memori dan tetap satu replika. Jalankan perintah dari akar repository.

## Instalasi lokal

Diperlukan Python 3.10+ dan pip. Lingkungan virtual terpisah menjaga dependensi proyek tidak mengubah Python sistem.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Jalankan dua layanan di terminal terpisah:

```bash
# Terminal 1: ETA, port 8101
.venv/bin/python edge/main.py --host 127.0.0.1 --port 8101
```

```bash
# Terminal 2: processor, port 8100; harus mengarah ke ETA lokal
HOST=127.0.0.1 PORT=8100 ETA_URL=http://127.0.0.1:8101 .venv/bin/python -m processor.main
```

Di terminal ketiga:

```bash
curl -fsS http://127.0.0.1:8101/health
curl -fsS http://127.0.0.1:8100/ready
.venv/bin/python simulator/make_sample.py > /tmp/smartbus-sample.json
curl -i -H 'Content-Type: application/json' --data-binary @/tmp/smartbus-sample.json http://127.0.0.1:8100/telemetry
curl -fsS http://127.0.0.1:8101/eta
.venv/bin/python simulator/simulator.py --endpoints http://127.0.0.1:8100/telemetry --ticks 3 --interval 1
```

Buat sampel baru setiap pengujian; pengiriman ulang sampel yang sama akan ditolak sebagai duplikat. Dashboard ETA tersedia di `http://127.0.0.1:8101/`. Hentikan layanan dengan Ctrl-C.

## Source dan image

`edge/Dockerfile` dan `processor/Dockerfile` menjelaskan cara mengemas source dan dependensi menjadi image container. K3s menjalankan container dari image pada Agent; repository Git tidak menyediakan image secara otomatis. Instruktur menyiapkan `smartbus-edge:1.0.0` dan `smartbus-telemetry-processor:1.0.0` yang kompatibel dengan Agent, termasuk ARM64 bila diperlukan. Mahasiswa tidak wajib melakukan build. Image di Docker laptop belum tentu tersedia di runtime K3s Agent.

## Endpoint

ETA: `POST /telemetry`, `GET /health`, `/ready`, `/info`, `/vehicles`, `/eta`, `/stats`, `/stop-relevance`, dan dashboard `/`. Processor: `POST /telemetry`, `GET /health` dan `/ready`; readiness memeriksa kesehatan ETA. Sampel baru diterima dengan HTTP 202; duplikat atau urutan lama 409. Processor dapat memberi 502, 503 atau 504 untuk masalah downstream. Timeout klien bukan bukti sampel gagal disimpan: periksa ID di `/vehicles` sebelum mengulang.

## K3s dan latihan

- `edge/`: source ETA, dashboard dan Dockerfile.
- `processor/`: source Processor dan Dockerfile.
- `simulator/`: simulator, generator sampel dan rute. Gunakan `--endpoints` eksplisit; default simulator mencakup dua endpoint.
- `k3s/eta/`: ConfigMap, Deployment dan Service ETA lengkap untuk acuan.
- `k3s/templates/{eta,processor,hpa}/`: kerangka latihan yang harus dilengkapi sebelum diterapkan. Namespace sesi disiapkan instruktur.

Ikuti Modul 10 dan Panduan Instruktur untuk instalasi K3s, validasi serta percobaan. ETA menggunakan Service 8101/NodePort 30081; Processor 8100/30083. NodePort berlaku seluruh cluster dan API telemetry tidak diautentikasi: gunakan hanya jaringan lab terisolasi yang disetujui. Cocokkan konteks, label Agent `halte=mulyosari`, namespace, image dan port bersama instruktur sebelum mutasi. Jangan simpan kubeconfig atau token di repository. HPA hanya untuk Processor; metrik CPU memerlukan Metrics Server dan CPU request.

## Lisensi dan distribusi

Lisensi kode sumber dan izin publikasi belum ditetapkan dalam sumber yang diperiksa. Repository ini belum memiliki lisensi terbuka; jangan mempublikasikan atau mendistribusikannya sampai pemilik hak memberi izin dan lisensi disepakati. Dependensi memiliki lisensi masing-masing.
