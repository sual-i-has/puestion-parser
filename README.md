# qparser — Sınav PDF Soru Ayrıştırıcı (Prototip)

YKS, TYT, AYT, DGS, LGS vb. sınav PDF'lerindeki soruları otomatik ayrıştırır:
soru metni + şıklar (denklemler LaTeX), soruya ait görseller (vektör çizimler
dahil) kırpılmış PNG olarak, ortak paragraflar ayrı kayıt olarak çıkar.

## Mimari (hibrit)

| Katman | Araç | Görev |
|---|---|---|
| Koordinat + render + kırpma | PyMuPDF | Metin blokları, vektör/bitmap görsel bölgeleri, yüksek DPI render |
| Anlama + segmentasyon | Claude (vision + structured output) | Blokları sorulara gruplama, şık/paragraf ayrıştırma, LaTeX |
| Denklem OCR (isteğe bağlı) | Mathpix | LaTeX referansı olarak segmenter'a verilir |

Görseller PDF'ten "çıkarılmaz"; sayfa render'ından koordinatla kırpılır — bu
sayede vektör çizimler (geometri şekilleri) de yakalanır.

## Kurulum

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env   # ANTHROPIC_API_KEY değerini doldur
```

## Kullanım

```powershell
# Tam pipeline
.\.venv\Scripts\python.exe -m qparser girdi.pdf -o cikti

# Sadece PDF analizi (LLM çağrısı yok, ücretsiz) — blok/bölge tespitini incele
.\.venv\Scripts\python.exe -m qparser girdi.pdf -o cikti --dry-run

# Sayfa aralığı, Mathpix desteği
.\.venv\Scripts\python.exe -m qparser girdi.pdf -o cikti --pages 1-5 --use-mathpix
```

Test PDF'i üretmek için: `.\.venv\Scripts\python.exe scripts\make_sample_pdf.py`

## HTTP API

```powershell
.\.venv\Scripts\python.exe -m uvicorn qparser.api:app --port 8000
```

İşleme asenkron kuyrukla yapılır — istek anında döner, sonuç sorgulanır:

```bash
curl -X POST "http://localhost:8000/jobs?pages=1-10" -F "file=@sinav.pdf"
# -> {"is_id": "abc123...", "durum": "kuyrukta", "takip": "/jobs/abc123..."}

curl http://localhost:8000/jobs/abc123...          # durum + sayfa ilerlemesi
curl http://localhost:8000/jobs/abc123.../sonuc    # bitince JSON sonuç
curl http://localhost:8000/jobs                    # tüm işler
```

`POST /jobs` sorgu parametreleri: `pages`, `backend` (openai|claude), `model`,
`use_mathpix`; sonuç ucunda `gorsel_base64` (false: base64 gömme, yanıt
küçülür). İnteraktif dokümantasyon: `http://localhost:8000/docs`.

Yanıt şeması `sorular.json` ile aynıdır; ek olarak `uyarilar` listesi ve her
soruda `gorseller: [{ad, boyut_bayt, png_base64}]` döner.

Not: Kuyruk bellek içidir (prototip) — sunucu yeniden başlarsa işler kaybolur.
Üretimde kalıcı kuyruk (ör. Redis + ayrı worker) önerilir.

## Çıktı

```
cikti/
  sorular.json          # tüm sorular + ortak paragraflar
  gorseller/            # soru başına kırpılmış PNG'ler
```

`sorular.json` içindeki her soru: `soru_no`, `test_id`, `metin` (LaTeX'li),
`secenekler` (her şık: `harf`, `metin`, `gorseller` — şıkkın kendisi görselse
dolu), `gorseller`, `cevap` (sayfadaki cevap anahtarından, yoksa null),
`ortak_paragraf_id`, `ders_tahmini`, `kaynak` (pdf/sayfa/bbox/devam_ediyor).

Sonuçtaki `testler` listesi, tespit edilen testleri verir (`id`, `test_no`,
`test_adi`, `konu`, `unite`, `sayfalar`, `cevap_anahtari`). Sorular `test_id`
ile bu listeye bağlanır; soru numarası ardışıklık kontrolü test bazında yapılır
(her test 1'den başladığı için testler arası "eksik numara" yanlış alarmı
üretilmez).

Test sınırı öncelikle **soru numaralandırmasından** belirlenir: 1'den başlayan
sayfa yeni test, önceki testin kaldığı numaradan devam eden sayfa aynı testtir.
Başlık bilgisi (test_no/konu) yalnızca destekleyici sinyaldir — çünkü aynı test
sayfadan sayfaya farklı başlıklarla yazılabiliyor ("TEST-1 Polinomlar" ilk
sayfada, "Polinomlar - I" devam sayfasında). Sorusuz sayfalar (konu anlatımı,
kapak, yalnızca cevap anahtarı taşıyan sayfa) mevcut teste dahil edilir.

Cevap anahtarı eşlemesi test bazındadır: anahtar testin başında, sonunda veya
her sayfasında olabilir — hangi sayfada bulunursa bulunsun o testin anahtarına
eklenir ve tüm sayfalar işlendikten sonra testin bütün sorularına uygulanır
(testin anahtar sayfasının da işlenen aralıkta olması gerekir). Her testin
toplanan anahtarı `testler[].cevap_anahtari` alanında ayrıca döner. Cevap harfi
şıklarla tutmazsa `uyarilar` listesine kayıt düşülür.

## Bilinen sınırlar (prototip)

- Sayfa sonunda bölünen sorular `devam_ediyor: true` ile işaretlenir ama
  henüz sonraki sayfayla otomatik birleştirilmez.
- Numaralandırma kontrolü (eksik/tekrar soru no) sadece uyarı basar.
- Mathpix şu an tüm sayfayı OCR'lar; blok bazlı (sadece denklemli bölgeler)
  gönderim maliyet optimizasyonu olarak eklenecek.
