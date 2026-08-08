# qparser — Sınav PDF Soru Ayrıştırıcı (Prototip)

YKS, TYT, AYT, DGS, LGS vb. sınav PDF'lerindeki soruları otomatik ayrıştırır.
Her soru için: soru metni (matematik ifadeler LaTeX olarak), şıklar, soruya ve
şıklara ait görseller (vektör çizimler dahil) kırpılmış PNG olarak, ortak
paragraflar, cevap anahtarı ve hangi teste ait olduğu bilgisi çıkar.

Bu README'nin ana bölümü **3. Baştan sona akış** — bir PDF'in içeri girdiği
andan JSON çıktığı ana kadar hangi kodun, hangi sırayla, ne yaptığını anlatır.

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

| Dosya | Görevi | LLM çağırır mı? |
|---|---|---|
| `qparser/cli.py` | Komut satırı girişi. Argümanları okur, `parse_pdf`'i çağırır, sonucu diske yazar. | Hayır (dolaylı) |
| `qparser/api.py` | HTTP girişi. PDF'i alır, kuyruğa atar, sonucu JSON döner. | Hayır (dolaylı) |
| `qparser/jobs.py` | İş kuyruğu. PDF'i arka planda işler, durumu takip eder. | Hayır (dolaylı) |
| `qparser/pipeline.py` | **Motor.** Tüm akışı yöneten `parse_pdf` burada. | Evet (segmenter üzerinden) |
| `qparser/pdf_loader.py` | PDF'ten render + metin blokları + görsel bölgeler çıkarır. | **Hayır** |
| `qparser/cropper.py` | Verilen koordinattan render üzerinden PNG keser. | **Hayır** |
| `qparser/segmenter.py` | **Prompt + JSON şeması burada.** Claude backend'i. | **Evet** |
| `qparser/segmenter_openai.py` | OpenAI backend'i. Prompt ve şemayı `segmenter.py`'dan alır. | **Evet** |
| `qparser/models.py` | Veri yapıları: `TextBlock`, `ImageRegion`, `PageData`. | Hayır |

**Bağımlılık yönü:** `cli.py` / `api.py` → `jobs.py` → `pipeline.py` → (`pdf_loader.py`, `segmenter*.py`, `cropper.py`)

`pipeline.py` merkez. Her şey oradan geçer.

---

## 3. Baştan sona akış

### 3.0 — PDF nereden giriyor? İki kapı var

**Kapı A — Komut satırı** (`cli.py`)

```powershell
.\.venv\Scripts\python.exe -m qparser girdi.pdf -o cikti
```

`python -m qparser` çağrısı `cli.py` içindeki `main()` fonksiyonunu çalıştırır.

**Kapı B — HTTP** (`api.py`)

```bash
curl -X POST "http://localhost:8000/jobs" -F "file=@sinav.pdf"
```

Bu `api.py` içindeki `create_job()` fonksiyonuna düşer.

İkisi de farklı yollardan **aynı yere** varır: `pipeline.py` içindeki `parse_pdf()`.

---

### 3.1 — Kapı A: CLI ne yapıyor?

`cli.main()` sırayla:

1. **`load_dotenv()`** — `.env` dosyasını okur, `OPENAI_API_KEY` gibi anahtarları
   ortam değişkeni yapar.
2. **`argparse`** — komut satırı parametrelerini ayrıştırır (`--pages`, `--model`,
   `--zoom`, `--dry-run`, `--backend`).
3. **`pdf_loader.open_pdf(path)`** — PDF'i açar, bir `pymupdf.Document` nesnesi döner.
   Bu nesne dosyanın tamamını temsil eder; sayfalara `doc[0]`, `doc[1]` diye erişilir.
4. **`parse_pages_spec(args.pages, doc.page_count)`** — `"1-5,7"` gibi bir metni
   `[0,1,2,3,4,6]` listesine çevirir (0 tabanlı). Sadece kaç sayfa işleneceğini
   ekrana yazmak için.
5. **`--dry-run` verilmişse:** LLM'e hiç gitmez. Her sayfa için `_dump_dry_run()`
   çalışır, blokları/bölgeleri JSON olarak diske yazar ve çıkar. **Ücretsizdir**,
   blok tespitini incelemek için kullanılır.
6. **Normal durumda:** `parse_pdf()` çağrılır → asıl iş orada olur (3.3'e bak).
7. `parse_pdf` bittiğinde elde bir sözlük vardır ve görseller **bellekte PNG
   bytes** olarak durur. `yaz()` yardımcısı bunları `cikti/gorseller/` altına yazar
   ve JSON'daki `gorseller` alanını dosya yoluna çevirir.
8. `cikti/sorular.json` yazılır, `uyarilar` stderr'e basılır.

---

### 3.2 — Kapı B: API ne yapıyor?

**Sunucu açılırken** (`api.py` modülü yüklenirken) iki şey olur:

- `load_dotenv()` — anahtarlar okunur.
  > ⚠️ Bu **sadece bir kez**, başlangıçta olur. `.env`'e sonradan anahtar eklersen
  > çalışan sunucu görmez — **yeniden başlatman gerekir.**
- `jobs = JobStore(max_workers=2)` — iş kuyruğu kurulur. `max_workers=2`, aynı
  anda en fazla **2 PDF** işlenir demektir (sayfa paralelliğinden ayrı bir şey).

**`POST /jobs` geldiğinde** → `create_job()`:

1. **`_read_pdf(file)`** — content-type kontrol edilir, dosya okunur, `pymupdf` ile
   açılıp açılmadığı test edilir. Bozuksa 400 döner. (Açılan doküman hemen kapatılır,
   bu sadece bir doğrulama.)
2. **`jobs.submit(content, dosya_adi, params)`** — `JobStore.submit` çağrılır:
   - Bir `Job` nesnesi yaratılır (`id`, `durum="kuyrukta"`, `pdf_bytes`, parametreler).
   - Sözlüğe eklenir, `ThreadPoolExecutor`'a atılır.
   - **Hemen döner.** İstek burada biter, PDF henüz işlenmemiştir.
3. Kullanıcıya `{"is_id": "...", "durum": "kuyrukta"}` döner.

**Arka planda** `JobStore._run(job)` çalışır:

1. `durum = "isleniyor"`, başlama zamanı kaydedilir.
2. `pymupdf.open(stream=job.pdf_bytes)` — PDF bellekten açılır.
3. `parse_pages_spec(...)` ile `sayfa_toplam` hesaplanır (ilerleme göstermek için).
4. **`parse_pdf(..., progress=on_page)`** çağrılır. `on_page` her sayfa bitince
   `sayfa_islenen`'i bir artırır — durum sorgusunda ilerleme bu sayede görünür.
5. Bitince `durum = "tamamlandi"`, sonuç `job.sonuc`'a yazılır.
6. Hata olursa `durum = "hata"`, mesaj `job.hata`'ya yazılır — **sunucu çökmez.**
7. Her durumda `job.pdf_bytes = b""` yapılır (işlenen PDF'i bellekte tutmamak için).

**`GET /jobs/{id}`** → `job.ozet()`: durum, kaç sayfa işlendi, süre, hata.

**`GET /jobs/{id}/sonuc`** → iş bitmediyse 409, hatalıysa 502, bittiyse
`_encode_images()` sonucu döner — bu fonksiyon PNG bytes'ları base64'e çevirir
(JSON'a bytes konulamaz). Kaynak sözlüğü **değiştirmez**, kopya üretir; böylece
aynı iş birden fazla kez sorgulanabilir.

---

### 3.3 — Motor: `pipeline.parse_pdf()`

Buradan sonrası CLI ve API için aynıdır. `parse_pdf` üç aşamadan oluşur.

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

#### Aşama 2 — Montaj (SIRAYLA, LLM yok)

20 sayfadan 20 ayrı JSON geldi. Şimdi bunlar birleştirilir. Bu aşama **sırayla
olmak zorundadır** çünkü test gruplama sayfa sırasına bağlıdır.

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

**(c) Görseller kesilir.** `_collect_images()` çalışır:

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

**(d) Sorunun sayfadaki yeri hesaplanır.** `blok_indeksleri`'nin bbox'ları
birleştirilir (min x0, min y0, max x1, max y1) → `kaynak.bbox`. Şüphelendiğin bir
çıktıyı orijinal PDF'te aynı yerde kontrol etmene yarar.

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

Görseller hâlâ **bellekte PNG bytes** halindedir. Diske yazma (CLI) veya base64'e
çevirme (API) işini çağıran taraf yapar — `parse_pdf` dosya sistemine dokunmaz.

---

### 3.5 — Özet akış şeması

```
PDF
 │
 ├─ cli.main()  ────────────┐
 └─ api.create_job()        │
      └─ JobStore._run() ───┤
                            ▼
                 pipeline.parse_pdf()
                            │
    ┌───────────────────────┴────────────────────────┐
    │ AŞAMA 1a — SIRAYLA, LLM YOK                    │
    │ pdf_loader.analyze_page() her sayfa için:      │
    │   • get_pixmap()          → render_png         │
    │   • _extract_blocks()     → TextBlock[]        │
    │   • _detect_image_regions() → ImageRegion[]    │
    └───────────────────────┬────────────────────────┘
                            ▼
    ┌────────────────────────────────────────────────┐
    │ AŞAMA 1b — PARALEL (max_workers=5), LLM VAR    │
    │ isle() her sayfa için:                         │
    │   • segment_page_openai()  ← TEK LLM ÇAĞRISI   │
    │       girdi:  resim + blok listesi + bölgeler  │
    │       çıktı:  şema garantili JSON              │
    └───────────────────────┬────────────────────────┘
                            ▼
    ┌────────────────────────────────────────────────┐
    │ AŞAMA 2 — SIRAYLA, LLM YOK                     │
    │   • test gruplama (soru no önceliği)           │
    │   • cevap anahtarı toplama                     │
    │   • _collect_images() → cropper.crop_region()  │
    │   • kaynak.bbox hesaplama                      │
    │   • cevap doldurma + uyarı üretme              │
    └───────────────────────┬────────────────────────┘
                            ▼
              {testler, paragraflar, sorular, uyarilar}
                            │
              ┌─────────────┴─────────────┐
              ▼                           ▼
     cli: diske yaz              api: base64'e çevir
     sorular.json                _encode_images()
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

## 5. Kurulum

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
```

`.env` içine en az `OPENAI_API_KEY` gir. İsteğe bağlı: `ANTHROPIC_API_KEY`
(Claude backend).

> ⚠️ Bütün komutlarda **`.\.venv\Scripts\python.exe`** kullan — sistem
> Python'u değil.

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

## 7. HTTP API

```powershell
.\.venv\Scripts\python.exe -m uvicorn qparser.api:app --port 8000
```

```bash
curl -X POST "http://localhost:8000/jobs?pages=1-10" -F "file=@sinav.pdf"
# -> {"is_id": "abc123...", "durum": "kuyrukta", "takip": "/jobs/abc123..."}

curl http://localhost:8000/jobs/abc123...          # durum + ilerleme
curl http://localhost:8000/jobs/abc123.../sonuc    # bitince JSON sonuç
curl http://localhost:8000/jobs                    # tüm işler
```

`POST /jobs` parametreleri: `pages`, `backend` (openai|claude), `model`.
Sonuç ucunda `gorsel_base64=false` verirsen base64 gömülmez,
yanıt küçülür. İnteraktif dokümantasyon: `http://localhost:8000/docs`.

Tarayıcıdan denemek için proje kökündeki `test.html`'i aç (MathJax ile LaTeX
render eder, görselleri gösterir, ham JSON'u açılır panelde verir).

---

## 8. Çıktı şeması

CLI `cikti/sorular.json` + `cikti/gorseller/*.png` üretir. API aynı yapıyı JSON
olarak döner.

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
| `model` | CLI `--model` / API param | `gpt-5-mini` | `gpt-5` daha kaliteli/pahalı, `gpt-5-nano` daha ucuz |
| `REASONING_EFFORT` | `segmenter_openai.py` | `low` | Muhakeme derinliği. `low` hızlı |
| `max_workers` | `pipeline.parse_pdf` | `5` | Kaç sayfa paralel. **Rate limit izin verdiğince artır** |
| `max_workers` | `api.JobStore` | `2` | Aynı anda kaç **PDF** işlensin |
| `zoom` | CLI `--zoom` | `2.5` (~180 DPI) | Render çözünürlüğü. Düşürmek küçük yazıyı bozar |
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
- **Kuyruk bellek içi** — sunucu yeniden başlarsa işler kaybolur, checkpoint yok.
- **LaTeX'in çapraz kontrolü yok** — diğer alanların var.

**Ölçekte patlayacak yerler (1000 sayfalık PDF için):**
- `parse_pdf` **bütün sayfaları başta render edip bellekte tutar**
  (`page_datas = [...]`). 1000 sayfa ≈ 1 GB RAM. Öbekli işleme gerekiyor.
- Checkpoint olmadığı için 900. sayfada çökme = tüm işin parası boşa.
- `max_workers=5` temkinli bir varsayılan; rate limit tavanına kadar artırılabilir.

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
