"""gRPC servisi testleri — gercek sunucu, gercek istemci, gercek Redis + R2.

Sunucu rastgele bos bir portta ayaga kalkar; is isleme worker'da oldugu icin
burada LLM'e hic gidilmez (isler kuyrukta kalir ya da elle tamamlanmis
isaretlenir).
"""

from __future__ import annotations

import uuid

import grpc
import pytest
import redis

from qparser import storage
from qparser.grpc_server import sunucu_kur
from qparser.jobstore import JobStore
from qparser.pb import service_pb2 as pb
from qparser.pb import service_pb2_grpc as pb_grpc
from tests.yardimci import PDF_YOLU

TEST_PREFIX = "qparser_test_grpc"


def _redis_var() -> bool:
    try:
        JobStore(prefix=TEST_PREFIX).r.ping()
        return True
    except (redis.ConnectionError, redis.TimeoutError):
        return False


pytestmark = pytest.mark.skipif(
    not (_redis_var() and storage.is_configured()),
    reason="Redis / R2 gerekli")


@pytest.fixture
def store():
    s = JobStore(prefix=TEST_PREFIX)
    s.temizle()
    s._grup_kur()
    yield s
    s.temizle()


@pytest.fixture
def stub(store):
    sunucu, port = sunucu_kur(store=store, port=0)
    sunucu.start()
    kanal = grpc.insecure_channel(f"localhost:{port}")
    yield pb_grpc.QParserStub(kanal)
    kanal.close()
    sunucu.stop(grace=None)


@pytest.fixture
def pdf_key():
    ad = f"_test_{uuid.uuid4().hex[:12]}_sahte.pdf"
    key = storage.put_pdf(ad, b"%PDF-1.7\n" + b"x" * 500)
    yield key
    storage.delete(key)


# --- SubmitJob -------------------------------------------------------------

def test_is_gonderilir_ve_kuyrukta_baslar(stub, pdf_key):
    cevap = stub.SubmitJob(pb.SubmitJobRequest(
        pdf_key=pdf_key, dosya_adi="sinav.pdf", pages="11-14"))
    assert cevap.is_id
    assert cevap.durum == "kuyrukta"
    assert cevap.dosya_adi == "sinav.pdf"


def test_pdf_key_zorunlu(stub):
    with pytest.raises(grpc.RpcError) as e:
        stub.SubmitJob(pb.SubmitJobRequest(pages="1-2"))
    assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT


def test_depoda_olmayan_pdf_reddedilir(stub):
    """Ana servis yanlis anahtar gonderirse is kuyruga girmemeli."""
    with pytest.raises(grpc.RpcError) as e:
        stub.SubmitJob(pb.SubmitJobRequest(pdf_key="temporary/yok/girdi.pdf"))
    assert e.value.code() == grpc.StatusCode.NOT_FOUND


def test_gecersiz_backend_reddedilir(stub, pdf_key):
    with pytest.raises(grpc.RpcError) as e:
        stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key, backend="gemini"))
    assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT


# --- GetStatus -------------------------------------------------------------

def test_durum_ilerlemeyi_gosterir(stub, store, pdf_key):
    is_id = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key)).is_id
    store.basladi(is_id, sayfa_toplam=4)
    store.sayfa_kaydet(is_id, 11, {"sayfa": 11, "sorular": []})

    d = stub.GetStatus(pb.JobRef(is_id=is_id))
    assert d.durum == "isleniyor"
    assert (d.sayfa_islenen, d.sayfa_toplam, d.yuzde) == (1, 4, 25.0)


def test_durum_isi_isleyen_workeri_soyler(stub, store, pdf_key):
    """Gunluge bakmadan "bu isi kim isliyor" cevaplanabilmeli."""
    is_id = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key)).is_id
    assert stub.GetStatus(pb.JobRef(is_id=is_id)).tuketici == ""

    store.sahiplen(is_id, "taban-1")
    assert stub.GetStatus(pb.JobRef(is_id=is_id)).tuketici == "taban-1"


def test_olmayan_is_not_found(stub):
    with pytest.raises(grpc.RpcError) as e:
        stub.GetStatus(pb.JobRef(is_id="yok"))
    assert e.value.code() == grpc.StatusCode.NOT_FOUND


# --- GetResult -------------------------------------------------------------

def test_bitmemis_isin_sonucu_istenemez(stub, pdf_key):
    is_id = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key)).is_id
    with pytest.raises(grpc.RpcError) as e:
        stub.GetResult(pb.JobRef(is_id=is_id))
    assert e.value.code() == grpc.StatusCode.FAILED_PRECONDITION


def test_hatali_isin_sonucu_hata_mesajiyla_doner(stub, store, pdf_key):
    is_id = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key)).is_id
    store.hata_verdi(is_id, "RuntimeError: token siniri")
    with pytest.raises(grpc.RpcError) as e:
        stub.GetResult(pb.JobRef(is_id=is_id))
    assert e.value.code() == grpc.StatusCode.ABORTED
    assert "token siniri" in e.value.details()


def test_sonuc_tam_yapiyla_doner(stub, store, pdf_key):
    is_id = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key)).is_id
    store.tamamlandi(is_id, {
        "testler": [{"id": "t1", "test_no": 1, "test_adi": "TEST-1",
                     "konu": "Polinomlar - I", "unite": None,
                     "sayfalar": [11, 12], "cevap_anahtari": {"1": "C", "2": "B"}}],
        "paragraflar": [{"id": "p1", "metin": "ortak parca", "sayfa": 11}],
        "sorular": [{
            "soru_no": 1, "test_id": "t1", "metin": "$x^{2}$ kactir?",
            "secenekler": [{"harf": "A", "metin": "$4$", "gorseller": []},
                           {"harf": "B", "metin": "", "gorseller": [
                               {"ad": "b.png", "key": "question_image/x/b.png",
                                "url": "https://ornek/b.png", "boyut_bayt": 1234}]}],
            "gorseller": [{"ad": "g0.png", "key": "question_image/x/g0.png",
                           "boyut_bayt": 999}],
            "cevap": "C", "ortak_paragraf_id": "p1", "ders_tahmini": "matematik",
            "kaynak": {"pdf": "ayt.pdf", "sayfa": 11,
                       "bbox": [45.2, 88.1, 280.5, 102.3], "devam_ediyor": False},
        }],
        "uyarilar": ["ornek uyari"],
    })

    r = stub.GetResult(pb.JobRef(is_id=is_id))

    assert r.testler[0].id == "t1"
    assert dict(r.testler[0].cevap_anahtari) == {1: "C", 2: "B"}   # anahtar int'e donmus
    assert r.testler[0].unite == ""                                # None -> bos string
    assert list(r.testler[0].sayfalar) == [11, 12]
    assert r.paragraflar[0].metin == "ortak parca"

    q = r.sorular[0]
    assert q.metin == "$x^{2}$ kactir?"
    assert q.cevap == "C"
    assert q.kaynak.sayfa == 11
    assert list(q.kaynak.bbox) == pytest.approx([45.2, 88.1, 280.5, 102.3])
    assert q.gorseller[0].key == "question_image/x/g0.png"
    assert q.secenekler[1].metin == ""                             # sik gorselse bos
    assert q.secenekler[1].gorseller[0].url == "https://ornek/b.png"
    assert list(r.uyarilar) == ["ornek uyari"]


def test_gorsel_baytlari_yanitta_tasinmaz(stub, store, pdf_key):
    """Gorseller depoda durur; yanit yalnizca anahtar/URL tasir."""
    is_id = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key)).is_id
    store.tamamlandi(is_id, {
        "testler": [], "paragraflar": [], "uyarilar": [],
        "sorular": [{"soru_no": 1, "test_id": "t1", "metin": "m",
                     "secenekler": [], "cevap": None,
                     "ortak_paragraf_id": None, "ders_tahmini": "matematik",
                     "gorseller": [{"ad": "g.png", "key": "question_image/x/g.png",
                                    "boyut_bayt": 4096}],
                     "kaynak": {"pdf": "a.pdf", "sayfa": 1, "bbox": None,
                                "devam_ediyor": False}}],
    })
    g = stub.GetResult(pb.JobRef(is_id=is_id)).sorular[0].gorseller[0]
    assert (g.key, g.boyut_bayt) == ("question_image/x/g.png", 4096)
    assert not [f for f in g.DESCRIPTOR.fields_by_name if f == "png"]


# --- CancelJob / ListJobs --------------------------------------------------

def test_iptal_bayragi_basilir(stub, store, pdf_key):
    is_id = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key)).is_id
    cevap = stub.CancelJob(pb.JobRef(is_id=is_id))
    assert cevap.iptal_istendi is True
    assert store.iptal_mi(is_id) is True


def test_olmayan_is_iptal_edilemez(stub):
    with pytest.raises(grpc.RpcError) as e:
        stub.CancelJob(pb.JobRef(is_id="yok"))
    assert e.value.code() == grpc.StatusCode.NOT_FOUND


def test_isler_yenisi_once_listelenir(stub, pdf_key):
    ilk = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key, dosya_adi="a.pdf")).is_id
    son = stub.SubmitJob(pb.SubmitJobRequest(pdf_key=pdf_key, dosya_adi="b.pdf")).is_id
    idler = [i.is_id for i in stub.ListJobs(pb.ListJobsRequest()).isler]
    assert idler[0] == son
    assert ilk in idler


# --- UploadPdf (client streaming) ------------------------------------------

def test_pdf_parcali_yuklenir(stub):
    """Dosya gRPC mesaj sinirina takilmasin diye parca parca gonderilir."""
    baytlar = PDF_YOLU.read_bytes() if PDF_YOLU.exists() else None
    if baytlar is None:
        pytest.skip("sample/ayt.pdf yok")

    def istekler():
        yield pb.UploadPdfRequest(metadata=pb.UploadMetadata(dosya_adi="ayt.pdf"))
        for i in range(0, len(baytlar), 256 * 1024):
            yield pb.UploadPdfRequest(chunk=baytlar[i:i + 256 * 1024])

    cevap = stub.UploadPdf(istekler())
    try:
        assert cevap.boyut_bayt == len(baytlar)
        assert storage.exists(cevap.pdf_key)
        assert storage.get(cevap.pdf_key) == baytlar
    finally:
        storage.delete(cevap.pdf_key)


def test_bozuk_pdf_reddedilir(stub):
    def istekler():
        yield pb.UploadPdfRequest(metadata=pb.UploadMetadata(dosya_adi="bozuk.pdf"))
        yield pb.UploadPdfRequest(chunk=b"bu bir PDF degil")

    with pytest.raises(grpc.RpcError) as e:
        stub.UploadPdf(istekler())
    assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT


def test_bos_yukleme_reddedilir(stub):
    def istekler():
        yield pb.UploadPdfRequest(metadata=pb.UploadMetadata(dosya_adi="bos.pdf"))

    with pytest.raises(grpc.RpcError) as e:
        stub.UploadPdf(istekler())
    assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT
