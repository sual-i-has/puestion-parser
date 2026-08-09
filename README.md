# qparser — Sınav PDF Soru Ayrıştırıcı (Prototip)

YKS, TYT, AYT, DGS, LGS vb. sınav PDF'lerindeki soruları otomatik ayrıştırır.
Her soru için: soru metni (matematik ifadeler LaTeX olarak), şıklar, soruya ve
şıklara ait görseller (vektör çizimler dahil) kırpılmış PNG olarak, ortak
paragraflar, cevap anahtarı ve hangi teste ait olduğu bilgisi çıkar.

Bu README'nin ana bölümü **3. Baştan sona akış** — bir PDF'in içeri girdiği
andan JSON çıktığı ana kadar hangi kodun, hangi sırayla, ne yaptığını anlatır.
Projeyi ilk kez kuruyorsan **0. Hızlı başlangıç** ile başla.

---

## 0. Hızlı başlangıç

### Gerekenler

| | Ne için |
|---|---|
| **Python 3.12** | Proje bu sürümde geliştirildi |
| **OpenAI API anahtarı** | LLM çağrıları — zorunlu, ücretli |
| **Docker Desktop** | Redis için. *Yalnızca kuyruk yolunda gerekir* |
| **Cloudflare R2 hesabı** | PDF + görsel deposu. *Yalnızca kuyruk yolunda gerekir* |

### Kurulum (bir kez)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
copy .env.example .env
```

`.env`'i aç, en azından `OPENAI_API_KEY` satırını doldur. Kuyruk yolunu da
kullanacaksan `R2_*` (5 değişken) ve `REDIS_URL` gerekir — tam liste
[§5 Kurulum](#5-kurulum)'da.

> ⚠️ Bütün komutlarda **`.\.venv\Scripts\python.exe`** yaz — sistem Python'u
> değil. Sanal ortamı `activate` etmen gerekmez.

Kurulumun sağlamasını yap (LLM'e gitmez, ücretsiz):

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

Redis / R2 / `sample\ayt.pdf` yoksa ilgili testler **atlanır**, hata vermez.

### Çalıştırmanın iki yolu

Sistemi kullanmanın birbirinden bağımsız iki yolu var. İhtiyacına göre seç:

**A) CLI — tek seferlik iş, altyapı gerektirmez**

Docker ve R2 olmadan çalışır; girdi de çıktı da diskte durur.

```powershell
.\.venv\Scripts\python.exe -m qparser sample\ayt.pdf -o cikti --pages 11-14
```

Sonuç: `cikti\sorular.json` + `cikti\gorseller\*.png`. Denemek için önce
`--dry-run` ekle: LLM'e hiç gitmez, **ücretsizdir**, blok/bölge tespitini
gösterir.

**B) Kuyruk — asıl üretim yolu (gRPC + worker)**

İş kuyruğa girer, arka planda işlenir, kesintiden kaldığı yerden devam eder.

```powershell
docker compose up -d                                    # 1) Redis
.\.venv\Scripts\python.exe scripts\r2_lifecycle.py      # 2) bir kez: R2 temizlik kuralı
```

Sonra **iki ayrı terminalde**, ikisi de sürekli açık kalacak şekilde:

```powershell
.\.venv\Scripts\python.exe -m qparser.grpc_server    # terminal 1 — port 50051
.\.venv\Scripts\python.exe -m qparser.worker         # terminal 2 — işi asıl yapan
```

İkisi ayrı süreçtir: gRPC servisi **işi işlemez**, yalnızca kuyruğa koyar.
Worker'ı çoğaltabilirsin, hepsi aynı kuyruktan beslenir.

Ayakta olduklarını doğrula:

```powershell
docker ps                                  # qparser-redis "healthy" görünmeli
netstat -ano | findstr :50051              # LISTENING satırı olmalı
```

Uçtan uca bir iş gönder:

```powershell
.\.venv\Scripts\python.exe -m qparser.kuyruk gonder sample\ayt.pdf --pages 11-14
.\.venv\Scripts\python.exe -m qparser.kuyruk bekle <is_id>
```

Postman'dan kullanacaksan PDF'i R2'de `temporary/` altına koy, sonra
`SubmitJob`'a yalnızca anahtarı geç — detay [§7](#7-kuyruk-yolu-grpc--worker)'de.

### Sık takılınan yerler

| Belirti | Sebep |
|---|---|
| `ModuleNotFoundError` | Sistem Python'u kullanıldı; `.\.venv\Scripts\python.exe` yaz |
| gRPC'de `UNAVAILABLE` | `grpc_server` süreci kapanmış — terminal 1'e bak |
| İş `kuyrukta` takılı kaldı | Worker çalışmıyor; kuyruk doludur ama çeken yoktur |
| `redis.ConnectionError` | `docker compose up -d` unutulmuş |
| `SubmitJob` → `NOT_FOUND` | `pdf_key` R2'de yok; anahtarı harfi harfine kontrol et |

---

## 1. Temel fikir — sistem neden böyle kurulu?

Bir PDF dosyasının içinde "soru", "paragraf", "başlık" diye bir kavram **yoktur**.
PDF'in içinde sadece şuna benzer komutlar vardır:

```
soldan 45.2, üstten 88.1 noktasına, Arial 11pt ile "5. " yaz
soldan 52.0, üstten 88.1 noktasına, MT-Extra 11pt ile "P(x)" yaz
```

Yani PDF "şu harfi şu koordinata bas" der, anlam taşımaz. Buradan soru çıkarmak
için iki bilgiye ihtiyaç var:

| İhtiyaç | Kim sağlıyor |
|---|---|
| Harflerin **tam koordinatı** ve metni | PyMuPDF (kesin, hatasız) |
| Bunların **hangi soruya ait olduğu** | LLM (yorum) |

Sistem bu iki kaynağı birleştirir. **Ölçme ve kesme işini kod yapar, anlamlandırma
işini model yapar.** Bu ayrım kasıtlıdır: model yanlış bölgeyi seçerse gözle fark
edilir bir hata olur (yanlış resim), ama seçtiği bölgeyi 2 piksel kaydırarak
kesemez — çünkü kesme işine hiç karışmaz.

---

## 2. Dosya haritası

**Ayrıştırma çekirdeği** — PDF'ten soruya:

| Dosya | Görevi | LLM çağırır mı? |
|---|---|---|
| `qparser/pipeline.py` | **Motor.** `build_page_result` + `assemble` + `parse_pdf`. | Evet (segmenter üzerinden) |
| `qparser/pdf_loader.py` | PDF'ten render + metin blokları + görsel bölgeler çıkarır. | **Hayır** |
| `qparser/cropper.py` | Verilen koordinattan render üzerinden PNG keser. | **Hayır** |
| `qparser/segmenter.py` | **Prompt + JSON şeması burada.** Claude backend'i. | **Evet** |
| `qparser/segmenter_openai.py` | OpenAI backend'i. Prompt ve şemayı `segmenter.py`'dan alır. | **Evet** |
| `qparser/models.py` | Veri yapıları: `TextBlock`, `ImageRegion`, `PageData`. | Hayır |

**Servis katmanı** — kuyruk, depo, arayüz:

| Dosya | Görevi |
|---|---|
| `qparser/grpc_server.py` | gRPC servisi. İşi kuyruğa koyar, durum/sonuç döner. **İşi kendisi işlemez.** |
| `qparser/worker.py` | İşçi süreci. Kuyruktan alır, sayfa sayfa işler, checkpoint yazar. |
| `qparser/jobstore.py` | Redis: kuyruk (Stream), iş durumu, sayfa checkpoint'leri, iptal bayrağı. |
| `qparser/storage.py` | Cloudflare R2: girdi PDF'i + üretilen soru görselleri. |
| `qparser/kuyruk.py` | Geliştirme aracı: PDF yükle, iş gönder, durum sor, sonucu indir. |
| `qparser/cli.py` | Altyapısız tek seferlik çalıştırma (kuyruk/depo kullanmaz). |
| `proto/qparser/pb/service.proto` | gRPC sözleşmesi. `qparser/pb/` altındaki Python kodu buradan üretilir. |

**Bağımlılık yönü:**

```
grpc_server.py ─┐
                ├─> jobstore.py (Redis)
worker.py ──────┘
   │
   ├─> storage.py (R2)
   └─> pipeline.py ─> (pdf_loader.py, segmenter*.py, cropper.py)

cli.py ─────────────> pipeline.py          (Redis/R2 yok)
```

`pipeline.py` **ne Redis'i ne R2'yi bilir.** Bu kasıtlıdır: CLI hiçbir altyapı
kurmadan çalışır, testler ağa çıkmadan koşar.

---

## 3. Baştan sona akış

### 3.0 — Sistem nasıl kurulu?

Üç ayrı süreç var, birbirinden bağımsız çalışırlar:

```
Ana servis
    │  1. PDF'i R2'ye yükler
    │  2. SubmitJob(pdf_key) ──────────> gRPC servisi (50051)
    │                                         │  işi Redis'e yazar, is_id döner
    │  3. GetStatus(is_id) <───────────────── │  (PDF'i İŞLEMEZ)
    │  4. GetResult(is_id) <───────────────── ┘
    │
    └──────────────────────────────────> Redis (kuyruk + durum + checkpoint)
                                              ▲
                                              │  iş al / checkpoint yaz
                                              ▼
                                          Worker (1..N adet)
                                              │  PDF'i R2'den çeker
                                              │  sayfa sayfa işler
                                              └─> görselleri R2'ye yazar
```

**Neden ayrı süreçler?** gRPC servisi çökse bile işler devam eder; worker sayısı
ayrı ölçeklenir; uzun süren iş isteği bloke etmez.

**Neden dosya gRPC'den geçmiyor?** PDF R2'de durur, mesajda yalnızca anahtarı
gider. Mesaj birkaç yüz bayt kalır — boyut sınırı, parçalama, bellek derdi olmaz.
(Deposu olmayan istemciler için `UploadPdf` akışı da var.)

---

### 3.1 — İş yaşam döngüsü

**`SubmitJob`** → `jobstore.gonder()`:

1. Redis'te iş kaydı açılır (`durum="kuyrukta"`, `pdf_key`, parametreler).
2. **Sonra** kuyruğa (Stream) atılır. Sıra bu yönde olmalı — tersi olsa worker
   işi kaydı oluşmadan alabilirdi.
3. `is_id` hemen döner. PDF henüz işlenmemiştir.

**Worker** kuyruktan alır ve:

1. PDF'i R2'den çeker, `store.basladi(sayfa_toplam)`.
2. **Kayıtlı sayfaları atlar** — kesintiden dönüşte tekrar LLM'e gitmez.
3. Kalan sayfaları **öbek öbek** (5'erli) işler:
   - render **SIRAYLA** (PyMuPDF thread-güvenli değil)
   - LLM + kırpma + yükleme + checkpoint **PARALEL**
   - her sayfa için: **önce görseller R2'ye → sonra Redis'e "sayfa bitti"**
4. Her öbekten önce iptal bayrağına bakar.
5. Hepsi bitince `assemble()` çalışır, sonuç Redis'e yazılır, mesaj onaylanır.

> **Yazma sırası neden kritik?** Ters sırada (önce Redis, sonra R2) çökülürse
> Redis sayfayı bitmiş sayar ama görsel ortada olmaz — devam eden worker o sayfayı
> atlar ve **çıktı sessizce eksik kalır.** Doğru sırada en kötü ihtimalle sayfa
> iki kez işlenir; aynı anahtarın üzerine yazıldığı için zararsızdır.

**Worker çökerse:** mesaj "teslim edildi ama onaylanmadı" durumunda kalır.
Başka bir worker `devral()` ile alır ve **kaldığı sayfadan** devam eder.
Kuyruğun liste değil Stream olmasının sebebi budur.

**İptal kooperatiftir:** devam eden bir LLM çağrısı dışarıdan temiz şekilde
durdurulamaz, o yüzden bayrak **öbek sınırında** kontrol edilir. İptal anlık
değildir — o an işlenen öbek biter, sonrası durur.

---

### 3.2 — Neyin nerede durduğu

| Ne | Nerede | Ömrü |
|---|---|---|
| Girdi PDF'i | R2 `temporary/{dosya_adi}` | 7 gün (yaşam döngüsü kuralı) |
| Sayfa render'ı | **Hiçbir yerde** | Anlık — PDF'ten 0.1 sn'de bedavaya yeniden üretilir |
| Kesilmiş soru görselleri | R2 `question_image/{is_id}/` | Kalıcı (ürünün kendisi) |
| İş durumu + sayfa checkpoint'leri | Redis | İş bitince 24 saat TTL |
| Sonuç JSON'u | Redis | 24 saat TTL |

Redis'te **binary yok** — sadece metin ve depo anahtarları. Bu yüzden AOF dosyası
şişmez, bellek rahat eder.

---

### 3.3 — Motor: `pipeline.py`

`parse_pdf` üç aşamadan oluşur ve iki ayrı fonksiyona bölünmüştür:

| Fonksiyon | Ne yapar | Neye ihtiyacı var |
|---|---|---|
| `build_page_result()` | LLM cevabı + **görselleri keser** → kendi kendine yeten sayfa sonucu | O sayfa |
| `assemble()` | Test gruplama, cevap dağıtımı, uyarılar | **Sadece JSON** |
| `parse_pdf()` | İkisini sırayla çalıştırır (CLI yolu) | PDF |

**Bu ayrım checkpoint'in temelidir.** `build_page_result` döndükten sonra sayfanın
render'ına bir daha ihtiyaç kalmaz — sayfa sonucu tek başına kalıcılaştırılabilir.
`assemble` ise saf bir JSON işlemidir; PDF'e de LLM'e de ihtiyaç duymaz, bu yüzden
kesintiden dönüldüğünde **bedavaya baştan çalıştırılabilir.**

Sayfa sonucunda eksik kalan tek şey `test_id` ve `cevap` alanlarıdır; ikisi de
sayfalar arası bilgi gerektirir ve `assemble` tarafından doldurulur.

#### Hazırlık

```python
client, default_model = make_client(backend)   # OpenAI() veya anthropic.Anthropic()
segment = get_segment_fn(backend)              # hangi segmenter fonksiyonu?
page_indices = parse_pages_spec(pages, doc.page_count)
```

`make_client` ve `get_segment_fn` backend'e göre dallanır. Böylece `parse_pdf`'in
geri kalanı "hangi model kullanılıyor" bilmez — sadece `segment(...)` çağırır.

---

#### Aşama 1a — Sayfaları hazırla (SIRAYLA, LLM yok)

```python
page_datas = [pdf_loader.analyze_page(doc[pno], zoom=zoom) for pno in page_indices]
```

Her sayfa için `pdf_loader.analyze_page()` çalışır ve bir `PageData` üretir.
İçinde üç iş yapılır:

**(a) Render** — `page.get_pixmap(matrix=Matrix(zoom, zoom))`
Sayfa PNG'ye çevrilir. `zoom=2.5` ≈ 180 DPI. A4 sayfa → ~1490×2105 piksel.
Sonuç `PageData.render_png` içinde **bellekte** durur.

**(b) Metin blokları** — `_extract_blocks(page)`
`page.get_text("dict")` PDF'in harf-koordinat komutlarını okur ve üç seviyede
gruplar:

| Seviye | Kural |
|---|---|
| **span** | Aynı font + boyut + renk, bitişik karakterler |
| **line** | Aynı satır çizgisindeki span'lar |
| **block** | Birbirine yakın, düzenli aralıklı satırlar |

Biz en üst seviyeyi (block) alırız. Her blok için:
- `index` — 0'dan başlayan numara (**modelin işaret edeceği numara budur**)
- `bbox` — `(x0, y0, x1, y1)`, PDF punto cinsinden kesin koordinat
- `text` — satırlar `\n` ile birleştirilmiş
- `fonts` — blokta geçen tüm font isimleri
- `math_suspect` — font adında `symbol`, `cmmi`, `mtextra` vb. geçiyorsa `True`

> **`math_suspect` neden var?** Denklemler sembol fontlarıyla yazıldığında
> `get_text()` çöp döndürür (`P(x)` yerine `î¥Ø` gibi). Bu bayrak modele
> "bu bloğun metnine güvenme, fotoğrafa bak" demek için kullanılır.

**(c) Görsel bölgeler** — `_detect_image_regions(page)`

Sınav PDF'lerindeki geometri şekilleri, grafikler çoğunlukla **gömülü resim
değil, vektör çizimdir** — yani PDF içinde çizgi/eğri komutlarıdır.
`get_images()` bunları göremez. O yüzden:

1. `page.get_image_info()` → gömülü bitmap'lerin dikdörtgenleri
2. `page.get_drawings()` → her çizim komutunun dikdörtgeni
3. Sayfa alanının %55'inden büyük olanlar elenir (sayfa çerçevesi, sütun ayırıcı)
4. **`_cluster_rects(rects, gap=8.0)`** — birbirine 8 punto'dan yakın dikdörtgenler
   birleştirilir. Bir geometri şekli yüzlerce ayrı çizgi komutundan oluşur;
   bu adım onları tek bölgeye toplar.
5. Kısa kenarı 18 punto'dan küçük olanlar elenir (çizgi, süs)

Sonuç: numaralı `ImageRegion` listesi — `index`, `bbox`, `kind` (`vector`/`bitmap`).

> **Bu aşama neden sırayla?** PyMuPDF thread-güvenli değildir; aynı `Document`
> nesnesine birden çok thread'den erişmek çökmeye yol açar. Render zaten hızlıdır
> (~0.1 sn/sayfa), darboğaz değildir.

---

#### Aşama 1b — LLM çağrıları (PARALEL)

```python
with ThreadPoolExecutor(max_workers=5) as ex:
    islenmis = list(ex.map(isle, page_datas))   # ex.map sırayı korur
```

`isle()` her sayfa için:

1. **`segment(client, page_data, model)`** — asıl LLM çağrısı.
2. `progress()` callback'i tetiklenir (API'de ilerleme sayacı buradan artar).

Bu aşama paralel çalışabilir çünkü sadece **bellekteki byte'lar** ve **ağ
çağrıları** üzerinde iş yapar — `pymupdf.Document`'a dokunmaz.

---

#### 3.4 — LLM çağrısının içi: `segment_page_openai()`

Bu fonksiyon `segmenter_openai.py`'da, ama **prompt'u ve şemayı
`segmenter.py`'dan alır** — iki backend birebir aynı sözleşmeyi kullanır:

```python
from .segmenter import OUTPUT_SCHEMA, SYSTEM_PROMPT, _blocks_payload
```

**Modele giden paket:**

**1) Sistem mesajı** — `SYSTEM_PROMPT`, 10 maddelik talimat listesi. Özeti:
soruları tespit et, matematiği `$...$` ile sar, ortak paragrafları ayır, her
soruya ait blok/görsel indekslerini yaz, gürültü bloklarını ayıkla, cevap
anahtarını oku, test başlığını çıkar.

**2) Sayfanın resmi** — `render_png` base64'e çevrilip gönderilir.

**3) Blok ve bölge listesi** — `_blocks_payload(page_data)` şu metni üretir:

```
## Metin blokları (PDF punto koordinatları, x0 y0 x1 y1)
Blok 0 [45.2, 88.1, 280.5, 102.3]
5. P(x) = (x-4)^{m-1} + 3x^2 - 28 polinomunun

Blok 1 [45.2, 104.0, 275.1, 118.2]  [MATEMATIK-FONTU: metne guvenme, goruntuden oku]
derecesi 5 ise m kaçtır?

Blok 2 [50.0, 130.5, 90.2, 142.0]
A) 4
...

## Tespit edilen görsel bölgeler
Görsel bölge 0 [320.5, 200.0, 480.2, 340.8] (vector)
```

> Sayfada metin katmanı yoksa (taranmış PDF) blok listesi yerine
> `"(metin katmani yok — tum icerigi goruntuden oku)"` yazılır. Yani sistem
> **taranmış PDF'lerde de çalışır**, sadece resimden okur.

**Zorunlu çıktı formatı:**

```python
response_format={"type": "json_schema",
                 "json_schema": {"name": "sinav_sayfasi", "strict": True,
                                 "schema": OUTPUT_SCHEMA}}
```

`strict: True` **kısıtlı üretim** demektir — model şemanın dışına çıkamaz, bu
teknik olarak imkânsızdır. (Claude tarafında karşılığı `output_config.format`.)

**Modelin dönen JSON'u:**

```json
{
  "sorular": [{
    "soru_no": 5,
    "metin": "$P(x) = (x-4)^{m-1} + 3x^{2} - 28$ polinomunun derecesi 5 ise $m$ kaçtır?",
    "secenekler": [{"harf": "A", "metin": "$4$", "gorsel_bolge_indeksleri": [], "ek_gorsel_bbox": []}],
    "blok_indeksleri": [0, 1, 2],
    "gorsel_bolge_indeksleri": [0],
    "ortak_paragraf_id": null,
    "ders_tahmini": "matematik",
    "devam_ediyor": false
  }],
  "paragraflar": [],
  "gurultu_blok_indeksleri": [14],
  "cevap_anahtari": [{"soru_no": 5, "cevap": "B"}],
  "test_bilgisi": {"test_no": 3, "test_adi": null, "konu": "Polinomlar", "unite": null}
}
```

**Modelin yaptığı tam olarak iki iş:**

| İş | Ne demek | Risk |
|---|---|---|
| **Eşleme** | "5. soru = Blok 0,1,2 + Bölge 0", "Blok 14 gürültü" | Düşük — yanlış numara derse gözle fark edilir |
| **Metin üretimi** | Bozuk blok metnini fotoğrafa bakıp düzgün LaTeX yazmak | **Yüksek — asıl dikkat edilecek yer** |

Çıkışta iki kontrol var: `finish_reason == "length"` ise token sınırına takılmış
demektir (hata fırlatılır), `refusal` doluysa model reddetmiştir.

---

#### Aşama 1c — Sayfa sonucunu tamamla: `build_page_result()`

LLM cevabı geldiği anda, **hâlâ o sayfanın render'ı elimizdeyken**, görseller
kesilir ve soru bbox'ları hesaplanır:

```
Model dedi ki:   "gorsel_bolge_indeksleri": [0]
         ↓
Bölge 0'ın bbox'ı:  [320.5, 200.0, 480.2, 340.8]     ← Aşama 1a'dan, PDF'ten
         ↓
cropper.crop_region(render_png, bbox, zoom=2.5)
    piksel kutusu = ((320.5-3)×2.5, (200.0-3)×2.5, (480.2+3)×2.5, (340.8+3)×2.5)
                  = (793, 492, 1208, 859)              ← 3pt pay eklenir
         ↓
PIL ile kesilir → s007_soru5_g0.png (bytes, bellekte)
```

Model sadece **"Bölge 0"** dedi; koordinat ve kesme tamamen deterministik.
Model listede olmayan bir görsel görürse `ek_gorsel_bbox` ile kendi koordinatını
verebilir — bu daha az güvenilirdir, nadiren devreye girer.

Ayrıca **sorunun sayfadaki yeri** hesaplanır: `blok_indeksleri`'nin bbox'ları
birleştirilir (min x0, min y0, max x1, max y1) → `kaynak.bbox`. Şüphelendiğin bir
çıktıyı orijinal PDF'te aynı yerde kontrol etmene yarar.

> **Kırpma neden burada, montajda değil?** Görsel kesmenin diğer sayfalarla hiçbir
> ilgisi yok. Montajda dursaydı hiçbir sayfanın çıktısı tüm iş bitmeden
> tamamlanmış olmaz, **checkpoint yazılamazdı.** Buraya taşınınca sayfa sonucu
> kendi kendine yeter hale geldi — worker onu R2'ye yazıp Redis'e kaydedebiliyor.

---

#### Aşama 2 — Montaj: `assemble()` (SIRAYLA, LLM yok)

20 sayfadan 20 ayrı sonuç geldi. Şimdi bunlar birleştirilir. Bu aşama **sırayla
olmak zorundadır** çünkü test gruplama sayfa sırasına bağlıdır. Buna karşılık
**saf bir JSON işlemidir** — PDF, LLM, ağ ya da dosya sistemi gerektirmez.

Her sayfa için sırayla:

**(a) Test kimliği belirlenir.** Öncelik **soru numarasındadır**, başlık
destekleyicidir:

```
prev yok                          → yeni test
sayfada hiç soru yok              → mevcut teste ekle (konu anlatımı, kapak)
başlıkta farklı test_no yazıyor   → yeni test
sayfa 1'den başlıyor              → yeni test (önceki testte soru varsa)
önceki testin son no + 1'den devam → aynı test
diğer durumlar                    → _same_test() ile başlıkları kıyasla
```

> **Neden başlık birincil değil?** Aynı test sayfadan sayfaya farklı yazılabiliyor:
> ilk sayfada "TEST-1 Polinomlar", devam sayfasında "Polinomlar - I".
> `_same_test()` sadece **iki tarafta da dolu olan** alanları kıyaslar.

Devam sayfasıysa boş alanlar doldurulur, daha spesifik başlık tercih edilir.

**(b) Cevap anahtarı toplanır.** Anahtar **teste** aittir, sayfaya değil:

```python
testler[-1]["cevap_anahtari"].update({c["soru_no"]: c["cevap"].strip().upper()
                                      for c in result.get("cevap_anahtari", [])})
```

Anahtar testin başında, sonunda veya her sayfasında olabilir — hangi sayfada
bulunursa bulunsun testin havuzuna eklenir.

**(c) Sorulara `test_id` yazılır.** Sayfa sonucunda bu alan boştu; sayfalar arası
bilgi gerektirdiği için ancak burada doldurulabiliyor.

---

#### Kapanış — cevaplar ve uyarılar

Tüm sayfalar bittikten sonra:

**1. Cevaplar doldurulur.** Şimdi her testin anahtar havuzu tamamdır:

```python
anahtar_by_test = {t["id"]: t["cevap_anahtari"] for t in testler}
for q in all_questions:
    q["cevap"] = anahtar_by_test.get(q["test_id"], {}).get(q["soru_no"])
```

Bu yüzden sayfa 7'deki bir sorunun cevabı, sayfa 11'de bulunan anahtardan gelebilir.

**2. Uyarılar üretilir** — üç otomatik kontrol:

| Kontrol | Nerede | Ne yakalar |
|---|---|---|
| Numara ardışıklığı | `check_numbering()` | Eksik/tekrarlanan soru numarası (**test bazında** gruplanır, testler arası yanlış alarm vermez) |
| Cevap–şık tutarlılığı | `parse_pdf` sonu | Anahtar "E" diyor ama şıklar A–D |

> **Bu neden işe yarıyor?** Model aynı bilgiyi **iki bağımsız yerden** üretiyor:
> cevap anahtarı şeridini okuyor *ve* şıkları okuyor. İkisi çelişirse yakalanıyor.
> Aynı şekilde soru numaralarını okuyor, ardışıklık kırılırsa yakalanıyor.
>
> **Bu ağın kapsamadığı tek alan: LaTeX metni.** Onun çapraz kontrolü yok.
> Kritik kullanımda gözle doğrulama önerilir.

**3. Sonuç sözlüğü döner:**

```python
{"testler": [...], "paragraflar": [...], "sorular": [...], "uyarilar": [...]}
```

`pipeline.py` **dosya sistemine ve ağa dokunmaz.** Görseller CLI yolunda bellekte
PNG bytes olarak durur; worker yolunda `build_page_result` çıktısındaki bytes'ları
worker R2'ye yazar ve yerlerine anahtarları koyar.

---

### 3.5 — Özet akış şeması

```
PDF
 │
 ├─ cli.main()                    (altyapısız, tek seferlik)
 └─ worker.isi_yurut()            (kuyruktan, checkpoint'li)
                            │
    ┌───────────────────────┴────────────────────────┐
    │ AŞAMA 1a — SIRAYLA, LLM YOK                    │
    │ pdf_loader.analyze_page() her sayfa için:      │
    │   • get_pixmap()            → render_png       │
    │   • _extract_blocks()       → TextBlock[]      │
    │   • _detect_image_regions() → ImageRegion[]    │
    └───────────────────────┬────────────────────────┘
                            ▼
    ┌────────────────────────────────────────────────┐
    │ AŞAMA 1b — PARALEL (5 sayfa), LLM VAR          │
    │   • segment_page_openai()  ← TEK LLM ÇAĞRISI   │
    │       girdi:  resim + blok listesi + bölgeler  │
    │       çıktı:  şema garantili JSON              │
    └───────────────────────┬────────────────────────┘
                            ▼
    ┌────────────────────────────────────────────────┐
    │ AŞAMA 1c — build_page_result()  (hâlâ paralel) │
    │   • _collect_images() → cropper.crop_region()  │
    │   • kaynak.bbox hesaplama                      │
    │   → SAYFA SONUCU: kendi kendine yeter          │
    │                                                │
    │   worker yolunda ayrıca:                       │
    │     görseller R2'ye  →  SONRA Redis'e checkpoint│
    └───────────────────────┬────────────────────────┘
                            ▼
    ┌────────────────────────────────────────────────┐
    │ AŞAMA 2 — assemble()  SIRAYLA, LLM YOK         │
    │   • test gruplama (soru no önceliği)           │
    │   • cevap anahtarı toplama + dağıtma           │
    │   • uyarı üretme                               │
    │   SAF JSON — PDF gerektirmez, tekrar edilebilir│
    └───────────────────────┬────────────────────────┘
                            ▼
              {testler, paragraflar, sorular, uyarilar}
                            │
              ┌─────────────┴─────────────┐
              ▼                           ▼
     cli: diske yaz              worker: Redis'e yaz
     sorular.json                (görseller R2'de, yol olarak)
     gorseller/*.png
```

---

## 4. Kim ne yapıyor — neye güvenebilirsin?

| İş | Yapan | Tür | Güven |
|---|---|---|---|
| Sayfa görüntüsü, metin, koordinatlar | PyMuPDF | Deterministik | PDF'ten birebir, hata payı yok |
| Görsel bölge tespiti | PyMuPDF | Deterministik | Koordinat kesin; "anlamlı şekil mi" kararı sezgisel (kümeleme eşikleri) |
| Görsel kırpma | PyMuPDF + PIL | Deterministik | Verilen koordinattan piksel piksel keser |
| Test gruplama | Kod | Deterministik | Soru numarası aritmetiği |
| Cevap → soru eşlemesi | Kod | Deterministik | Sözlük araması |
| Uyarı üretimi | Kod | Deterministik | — |
| Soru gruplama, şık ayrıştırma | **LLM** | Yorum | Genelde çok iyi; hata yapabilir |
| Görselin hangi soruya ait olduğu | **LLM** | Yorum | Karar LLM'in, kırpma koordinatı PyMuPDF'ten |
| Cevap anahtarı okuma | **LLM** | Yorum | Çapraz kontrolü var |
| **LaTeX yazımı** | **LLM** | Yorum | **Çapraz kontrolü yok — en riskli alan** |

**LaTeX'i kim yazıyor?** Tamamen LLM. Sayfa görüntüsüne bakıp yazar; başka hiçbir
OCR katmanı yok, çapraz kontrolü de yok. Sistemdeki en riskli alan burasıdır.

---

## 5. Kurulum (ayrıntı)

Komutların kendisi [§0 Hızlı başlangıç](#0-hızlı-başlangıç)'ta; burası ortam
değişkenlerinin ve altyapının referansı.

### `.env` değişkenleri

| Değişken | Ne için | Zorunlu mu |
|---|---|---|
| `OPENAI_API_KEY` | Varsayılan LLM backend'i | **Evet** |
| `ANTHROPIC_API_KEY` | `--backend claude` için | Hayır |
| `R2_ACCOUNT_ID` | R2 hesap kimliği | Kuyruk için **evet** |
| `R2_ACCESS_KEY_ID` | R2 erişim anahtarı | Kuyruk için **evet** |
| `R2_SECRET_ACCESS_KEY` | R2 gizli anahtar | Kuyruk için **evet** |
| `R2_BUCKET_NAME` | Bucket adı | Kuyruk için **evet** |
| `R2_ENDPOINT` | `https://<hesap>.r2.cloudflarestorage.com` | Kuyruk için **evet** |
| `R2_PUBLIC_URL` | Görsel URL'lerinin tabanı | Hayır (yoksa yanıtta `url` boş kalır) |
| `REDIS_URL` | Varsayılan `redis://localhost:6379/0` | Kuyruk için **evet** |
| `GRPC_PORT` | Varsayılan `50051` | Hayır |

`.env` **git'e girmez** (`.gitignore`'da). Anahtarlar sızarsa Cloudflare
panelinden token'ı iptal edip yenisini üret.

### Altyapı

`docker compose up -d` Redis'i **AOF açık** başlatır (`appendfsync everysec`) —
Redis yeniden başlarsa kuyruk ve checkpoint'ler hayatta kalır. Kapatmadan
verileri korumak için `docker compose stop`, temizlemek için `down -v`.

`scripts\r2_lifecycle.py` bucket'a bir yaşam döngüsü kuralı yazar:
`temporary/` altındaki nesneler **7 gün** sonra silinir. Bir kez çalıştırılır;
işlenmiş PDF'lerin sonsuza dek yer kaplamasını engeller. Üretilen görseller
`question_image/` altında olduğu için bu kuraldan etkilenmez.

### Testler

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

71 test, ~100 saniye. **LLM'e hiç gitmez** — model cevapları
`tests/fixtures/*.json` dosyalarından oynatılır, dolayısıyla ücretsiz ve
deterministiktir. Redis, R2 ya da `sample/ayt.pdf` yoksa ilgili testler
atlanır, hata vermez.

Testler gerçek Redis ve gerçek R2 kullanır ama yalnızca `_test_*` /
`qparser_test_*` önekli anahtarlara dokunur ve kendi temizliğini yapar.

---

## 6. Kullanım (CLI)

```powershell
# Tam pipeline
.\.venv\Scripts\python.exe -m qparser girdi.pdf -o cikti

# Sadece PDF analizi — LLM çağrısı YOK, ÜCRETSİZ
# Blokları ve bölgeleri incelemek için; her bölgeyi ayrı PNG olarak da keser
.\.venv\Scripts\python.exe -m qparser girdi.pdf -o cikti --dry-run

# Sayfa aralığı
.\.venv\Scripts\python.exe -m qparser girdi.pdf -o cikti --pages 1-5
```

`--dry-run` çıktısı: `sayfa_001_analiz.json` (bloklar + bölgeler),
`sayfa_001.png` (render), `sayfa_001_bolge_0.png` (kesilmiş bölgeler).
**Blok tespiti nasıl çalışıyor görmek istersen buradan başla.**

Elinde PDF yoksa sahte bir test PDF'i üretmek için:

```powershell
.\.venv\Scripts\python.exe scripts\make_sample_pdf.py
```

---

## 7. Kuyruk yolu (gRPC + worker)

İki süreci ayrı terminallerde başlat:

```powershell
.\.venv\Scripts\python.exe -m qparser.grpc_server     # 50051, işi kuyruğa koyar
.\.venv\Scripts\python.exe -m qparser.worker          # işi asıl yapan
```

Worker'ı istediğin kadar çoğaltabilirsin; aynı kuyruktan beslenirler.

### Geliştirme aracı (`qparser.kuyruk`)

PDF'i R2'ye yükleyip işi kuyruğa atmanın en kısa yolu:

```powershell
.\.venv\Scripts\python.exe -m qparser.kuyruk gonder sample\ayt.pdf --pages 11-14
.\.venv\Scripts\python.exe -m qparser.kuyruk bekle  <is_id>      # canlı ilerleme
.\.venv\Scripts\python.exe -m qparser.kuyruk sonuc  <is_id> -o cikti
.\.venv\Scripts\python.exe -m qparser.kuyruk isler
.\.venv\Scripts\python.exe -m qparser.kuyruk iptal  <is_id>
```

`sonuc` komutu görselleri R2'den indirip `cikti/gorseller/` altına yazar ve
JSON'daki yolları dosya adlarına çevirir — CLI çıktısıyla aynı biçim.

### gRPC arayüzü

Sözleşme: `proto/qparser/pb/service.proto`. Sunucu **yansıma** (reflection)
açıktır — Postman/grpcurl `.proto` dosyası olmadan servisi keşfeder.

| RPC | Ne yapar |
|---|---|
| `UploadPdf` | Client-streaming: ilk mesaj metadata, sonrakiler bayt parçaları → `pdf_key` |
| `SubmitJob` | `pdf_key` + parametreler → `is_id`. **İşi işlemez**, kuyruğa koyar |
| `GetStatus` | Durum + `sayfa_islenen/sayfa_toplam` + yüzde |
| `GetResult` | Sonuç. İş bitmediyse `FAILED_PRECONDITION`, hatalıysa `ABORTED` |
| `CancelJob` | İptal bayrağını basar (kooperatif — anlık değil) |
| `ListJobs` | Kayıtlı işler, yenisi önce |

Üretimde ana servis PDF'i doğrudan R2'ye yükler ve `SubmitJob`'a yalnızca
`pdf_key` geçer; `UploadPdf` deposu olmayan istemciler içindir.

> **Görsel baytları yanıtta taşınmaz.** `Gorsel` mesajı yalnızca `ad`, `key`,
> `url`, `boyut_bayt` içerir; dosyalar R2'de durur.

### Çıktıyı gözle inceleme

Proje kökündeki `test.html`'i tarayıcıda aç (sunucu gerekmez), **çıktı klasörü**
olarak `cikti`'yı seç. MathJax ile LaTeX'i dizgiler, kesilmiş görselleri gösterir,
ham JSON'u açılır panelde verir. LaTeX kalitesini kontrol etmenin tek yolu budur.

---

## 8. Çıktı şeması

CLI ve `kuyruk sonuc` komutu `cikti/sorular.json` + `cikti/gorseller/*.png`
üretir. gRPC aynı yapıyı tipli mesaj olarak döner (görseller depo anahtarı).

- **`testler`** — `id`, `test_no`, `test_adi`, `konu`, `unite`, `sayfalar`,
  `cevap_anahtari`
- **`paragraflar`** — ortak paragraflar: `id`, `metin`, `sayfa`
- **`sorular`** — her soru:
  - `soru_no`, `test_id`
  - `metin` — matematik `$...$` içinde LaTeX
  - `secenekler` — `{harf, metin, gorseller}`. Şıkkın kendisi görselse
    `gorseller` dolu, `metin` boş
  - `gorseller` — soru köküne ait kesilmiş PNG'ler
  - `cevap` — testin anahtarından (yoksa `null`)
  - `ortak_paragraf_id`, `ders_tahmini`
  - `kaynak` — `{pdf, sayfa, bbox, devam_ediyor}`
- **`uyarilar`** — otomatik kontrollerin bulduğu şüpheli durumlar

> **Dikkat:** Anahtarın bulunduğu sayfa da işlenen aralıkta olmalı. `--pages` ile
> anahtar sayfasını dışarıda bırakırsan o testin cevapları `null` kalır.

---

## 9. Ayar düğmeleri

| Ayar | Yer | Varsayılan | Etkisi |
|---|---|---|---|
| `model` | CLI `--model` / `SubmitJob` | `gpt-5-mini` | `gpt-5` daha kaliteli/pahalı, `gpt-5-nano` daha ucuz |
| `REASONING_EFFORT` | `segmenter_openai.py` | `low` | Muhakeme derinliği. `low` hızlı |
| `OBEK` | `worker.py` | `5` | Bir öbekte kaç sayfa — hem paralellik hem bellek sınırı |
| `max_workers` | `pipeline.parse_pdf` | `5` | CLI yolunda kaç sayfa paralel |
| Worker sayısı | Kaç süreç başlattığın | 1 | Gerçek eşzamanlılık = worker × `OBEK`. **Rate limit'e dikkat** |
| `zoom` | CLI `--zoom` / `SubmitJob` | `2.5` (~180 DPI) | Render çözünürlüğü. Düşürmek küçük yazıyı bozar |
| `BITEN_IS_TTL` | `jobstore.py` | 24 saat | Biten işin Redis'te kalma süresi |
| `CLUSTER_GAP` | `pdf_loader.py` | `8.0` pt | Görsel kümeleme mesafesi. Şekiller parçalanıyorsa artır |
| `MIN_REGION_SIZE` | `pdf_loader.py` | `18.0` pt | Bundan küçük bölgeler elenir |

**Süre nerede geçiyor?** Sayfa başına ~30 saniyenin ~25'i **modelin JSON'u
yazmasında** geçer. Yazma işi seri, okuma paralel — model 4000 token'lık girdiyi
2 saniyede yutar, 2500 token'lık çıktıyı 25 saniyede yazar. O çıktının ezici
çoğunluğu soru/şık metinleridir.

**Performans:** 20 sayfa ≈ birkaç dakika, ~15-20 cent (gpt-5-mini, `reasoning=low`).

---

## 10. Bilinen sınırlar ve açık kararlar

**Eksikler:**
- **Bölünen sorular** `devam_ediyor: true` ile işaretlenir ama sonraki sayfayla
  otomatik **birleştirilmez**.
- **Toplu cevap anahtarı sayfaları** (kitabın sonunda tüm testlerin anahtarı)
  henüz teste bağlanmıyor.
- **Kalıcı veritabanı yok** — sonuç Redis'te 24 saat durur, sonra düşer.
  Planlanan: iş bitince MSSQL'e yazmak. Şema tasarımı (JSON kolonu mu, normalize
  tablolar mı) henüz yapılmadı.
- **LaTeX'in çapraz kontrolü yok** — diğer alanların var.
- **Kimlik doğrulama yok** — gRPC servisi şifresiz ve TLS'siz. Yerel geliştirme
  içindir; dışarı açılacaksa TLS + token gerekir.
- **Başarısız iş yeniden denenmiyor** — hata durumu kaydedilir, iş onaylanır.
  Yeniden deneme istenirse elle gönderilmeli.

**Ölçek notları (1000 sayfalık PDF için):**
- Worker öbek öbek çalıştığı için **bellek sabittir** — sayfa sayısıyla büyümez.
- Checkpoint sayfa bazındadır: 900. sayfada çökme = 900 sayfanın parası **korunur**,
  yeni worker 901'den devam eder.
- CLI yolu (`parse_pdf`) hâlâ bütün sayfaları başta render edip bellekte tutar.
  Büyük PDF'ler için kuyruk yolunu kullan.
- Gerçek eşzamanlılık = worker sayısı × `OBEK`. 3 worker = 15 paralel LLM çağrısı;
  rate limit'i bilinçli seç.

**Açık kararlar (henüz test edilmedi):**
- **LaTeX'e ikinci bir kaynak gerekir mi?** Mathpix bir süre "referans girdi"
  olarak duruyordu (LLM'e ipucu), ama hiç ölçülmediği ve o rolde **hiçbir sinyal
  üretmediği** için kaldırıldı. Tekrar gerekirse doğru rolü **denetçi** olmalı:
  model LaTeX'ini yazsın, kod bağımsız bir OCR ile karşılaştırıp uyuşmazlıkta
  uyarı bassın — sistemin diğer kontrolleri (numara ardışıklığı, cevap–şık) zaten
  böyle çalışıyor. Karar için önce LaTeX kalitesinin ölçülmesi gerekiyor.
- **Blok listesi gerekli mi?** Modele hem resim hem blok veriyoruz. Sadece resim
  verilse ne olur test edilmedi. Kod bunu zaten destekliyor (taranmış PDF yolu).
  Beklenti: matematikte resim-only daha iyi, paragraflı derslerde daha kötü.
- **Metni yeniden yazdırmayı bırakmak.** Model, blok metnini JSON'a yeniden
  yazıyor — süre ve maliyetin ana kalemi. Şemaya "blok 4,5'i aynen kullan"
  seçeneği eklenebilir. En güvenli uygulama alanı **ortak paragraflar** (düz
  nesir, matematik yok, kazanç en büyük).
- **Eğitim verisi biriktirme.** İşlenen her sayfa (görsel + JSON + gözle onay)
  saklanırsa, ileride küçük bir VLM fine-tune edilebilir. Sıfır maliyet, ama
  şimdi başlanmazsa sonra baştan biriktirmek gerekir.
