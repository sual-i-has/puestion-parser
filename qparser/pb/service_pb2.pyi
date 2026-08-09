from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class UploadPdfRequest(_message.Message):
    __slots__ = ("metadata", "chunk")
    METADATA_FIELD_NUMBER: _ClassVar[int]
    CHUNK_FIELD_NUMBER: _ClassVar[int]
    metadata: UploadMetadata
    chunk: bytes
    def __init__(self, metadata: _Optional[_Union[UploadMetadata, _Mapping]] = ..., chunk: _Optional[bytes] = ...) -> None: ...

class UploadMetadata(_message.Message):
    __slots__ = ("dosya_adi",)
    DOSYA_ADI_FIELD_NUMBER: _ClassVar[int]
    dosya_adi: str
    def __init__(self, dosya_adi: _Optional[str] = ...) -> None: ...

class UploadPdfResponse(_message.Message):
    __slots__ = ("pdf_key", "boyut_bayt")
    PDF_KEY_FIELD_NUMBER: _ClassVar[int]
    BOYUT_BAYT_FIELD_NUMBER: _ClassVar[int]
    pdf_key: str
    boyut_bayt: int
    def __init__(self, pdf_key: _Optional[str] = ..., boyut_bayt: _Optional[int] = ...) -> None: ...

class SubmitJobRequest(_message.Message):
    __slots__ = ("pdf_key", "dosya_adi", "pages", "backend", "model", "zoom")
    PDF_KEY_FIELD_NUMBER: _ClassVar[int]
    DOSYA_ADI_FIELD_NUMBER: _ClassVar[int]
    PAGES_FIELD_NUMBER: _ClassVar[int]
    BACKEND_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    ZOOM_FIELD_NUMBER: _ClassVar[int]
    pdf_key: str
    dosya_adi: str
    pages: str
    backend: str
    model: str
    zoom: float
    def __init__(self, pdf_key: _Optional[str] = ..., dosya_adi: _Optional[str] = ..., pages: _Optional[str] = ..., backend: _Optional[str] = ..., model: _Optional[str] = ..., zoom: _Optional[float] = ...) -> None: ...

class JobRef(_message.Message):
    __slots__ = ("is_id",)
    IS_ID_FIELD_NUMBER: _ClassVar[int]
    is_id: str
    def __init__(self, is_id: _Optional[str] = ...) -> None: ...

class JobStatus(_message.Message):
    __slots__ = ("is_id", "durum", "dosya_adi", "pdf_key", "sayfa_toplam", "sayfa_islenen", "yuzde", "iptal_istendi", "hata", "olusturma", "baslama", "bitis", "deneme", "tuketici")
    IS_ID_FIELD_NUMBER: _ClassVar[int]
    DURUM_FIELD_NUMBER: _ClassVar[int]
    DOSYA_ADI_FIELD_NUMBER: _ClassVar[int]
    PDF_KEY_FIELD_NUMBER: _ClassVar[int]
    SAYFA_TOPLAM_FIELD_NUMBER: _ClassVar[int]
    SAYFA_ISLENEN_FIELD_NUMBER: _ClassVar[int]
    YUZDE_FIELD_NUMBER: _ClassVar[int]
    IPTAL_ISTENDI_FIELD_NUMBER: _ClassVar[int]
    HATA_FIELD_NUMBER: _ClassVar[int]
    OLUSTURMA_FIELD_NUMBER: _ClassVar[int]
    BASLAMA_FIELD_NUMBER: _ClassVar[int]
    BITIS_FIELD_NUMBER: _ClassVar[int]
    DENEME_FIELD_NUMBER: _ClassVar[int]
    TUKETICI_FIELD_NUMBER: _ClassVar[int]
    is_id: str
    durum: str
    dosya_adi: str
    pdf_key: str
    sayfa_toplam: int
    sayfa_islenen: int
    yuzde: float
    iptal_istendi: bool
    hata: str
    olusturma: float
    baslama: float
    bitis: float
    deneme: int
    tuketici: str
    def __init__(self, is_id: _Optional[str] = ..., durum: _Optional[str] = ..., dosya_adi: _Optional[str] = ..., pdf_key: _Optional[str] = ..., sayfa_toplam: _Optional[int] = ..., sayfa_islenen: _Optional[int] = ..., yuzde: _Optional[float] = ..., iptal_istendi: _Optional[bool] = ..., hata: _Optional[str] = ..., olusturma: _Optional[float] = ..., baslama: _Optional[float] = ..., bitis: _Optional[float] = ..., deneme: _Optional[int] = ..., tuketici: _Optional[str] = ...) -> None: ...

class ListJobsRequest(_message.Message):
    __slots__ = ("limit",)
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    limit: int
    def __init__(self, limit: _Optional[int] = ...) -> None: ...

class ListJobsResponse(_message.Message):
    __slots__ = ("isler",)
    ISLER_FIELD_NUMBER: _ClassVar[int]
    isler: _containers.RepeatedCompositeFieldContainer[JobStatus]
    def __init__(self, isler: _Optional[_Iterable[_Union[JobStatus, _Mapping]]] = ...) -> None: ...

class JobResult(_message.Message):
    __slots__ = ("is_id", "testler", "paragraflar", "sorular", "uyarilar")
    IS_ID_FIELD_NUMBER: _ClassVar[int]
    TESTLER_FIELD_NUMBER: _ClassVar[int]
    PARAGRAFLAR_FIELD_NUMBER: _ClassVar[int]
    SORULAR_FIELD_NUMBER: _ClassVar[int]
    UYARILAR_FIELD_NUMBER: _ClassVar[int]
    is_id: str
    testler: _containers.RepeatedCompositeFieldContainer[Test]
    paragraflar: _containers.RepeatedCompositeFieldContainer[Paragraf]
    sorular: _containers.RepeatedCompositeFieldContainer[Soru]
    uyarilar: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, is_id: _Optional[str] = ..., testler: _Optional[_Iterable[_Union[Test, _Mapping]]] = ..., paragraflar: _Optional[_Iterable[_Union[Paragraf, _Mapping]]] = ..., sorular: _Optional[_Iterable[_Union[Soru, _Mapping]]] = ..., uyarilar: _Optional[_Iterable[str]] = ...) -> None: ...

class Test(_message.Message):
    __slots__ = ("id", "test_no", "test_adi", "konu", "unite", "sayfalar", "cevap_anahtari")
    class CevapAnahtariEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: int
        value: str
        def __init__(self, key: _Optional[int] = ..., value: _Optional[str] = ...) -> None: ...
    ID_FIELD_NUMBER: _ClassVar[int]
    TEST_NO_FIELD_NUMBER: _ClassVar[int]
    TEST_ADI_FIELD_NUMBER: _ClassVar[int]
    KONU_FIELD_NUMBER: _ClassVar[int]
    UNITE_FIELD_NUMBER: _ClassVar[int]
    SAYFALAR_FIELD_NUMBER: _ClassVar[int]
    CEVAP_ANAHTARI_FIELD_NUMBER: _ClassVar[int]
    id: str
    test_no: int
    test_adi: str
    konu: str
    unite: str
    sayfalar: _containers.RepeatedScalarFieldContainer[int]
    cevap_anahtari: _containers.ScalarMap[int, str]
    def __init__(self, id: _Optional[str] = ..., test_no: _Optional[int] = ..., test_adi: _Optional[str] = ..., konu: _Optional[str] = ..., unite: _Optional[str] = ..., sayfalar: _Optional[_Iterable[int]] = ..., cevap_anahtari: _Optional[_Mapping[int, str]] = ...) -> None: ...

class Paragraf(_message.Message):
    __slots__ = ("id", "metin", "sayfa")
    ID_FIELD_NUMBER: _ClassVar[int]
    METIN_FIELD_NUMBER: _ClassVar[int]
    SAYFA_FIELD_NUMBER: _ClassVar[int]
    id: str
    metin: str
    sayfa: int
    def __init__(self, id: _Optional[str] = ..., metin: _Optional[str] = ..., sayfa: _Optional[int] = ...) -> None: ...

class Soru(_message.Message):
    __slots__ = ("soru_no", "test_id", "metin", "secenekler", "gorseller", "cevap", "ortak_paragraf_id", "ders_tahmini", "kaynak")
    SORU_NO_FIELD_NUMBER: _ClassVar[int]
    TEST_ID_FIELD_NUMBER: _ClassVar[int]
    METIN_FIELD_NUMBER: _ClassVar[int]
    SECENEKLER_FIELD_NUMBER: _ClassVar[int]
    GORSELLER_FIELD_NUMBER: _ClassVar[int]
    CEVAP_FIELD_NUMBER: _ClassVar[int]
    ORTAK_PARAGRAF_ID_FIELD_NUMBER: _ClassVar[int]
    DERS_TAHMINI_FIELD_NUMBER: _ClassVar[int]
    KAYNAK_FIELD_NUMBER: _ClassVar[int]
    soru_no: int
    test_id: str
    metin: str
    secenekler: _containers.RepeatedCompositeFieldContainer[Secenek]
    gorseller: _containers.RepeatedCompositeFieldContainer[Gorsel]
    cevap: str
    ortak_paragraf_id: str
    ders_tahmini: str
    kaynak: Kaynak
    def __init__(self, soru_no: _Optional[int] = ..., test_id: _Optional[str] = ..., metin: _Optional[str] = ..., secenekler: _Optional[_Iterable[_Union[Secenek, _Mapping]]] = ..., gorseller: _Optional[_Iterable[_Union[Gorsel, _Mapping]]] = ..., cevap: _Optional[str] = ..., ortak_paragraf_id: _Optional[str] = ..., ders_tahmini: _Optional[str] = ..., kaynak: _Optional[_Union[Kaynak, _Mapping]] = ...) -> None: ...

class Secenek(_message.Message):
    __slots__ = ("harf", "metin", "gorseller")
    HARF_FIELD_NUMBER: _ClassVar[int]
    METIN_FIELD_NUMBER: _ClassVar[int]
    GORSELLER_FIELD_NUMBER: _ClassVar[int]
    harf: str
    metin: str
    gorseller: _containers.RepeatedCompositeFieldContainer[Gorsel]
    def __init__(self, harf: _Optional[str] = ..., metin: _Optional[str] = ..., gorseller: _Optional[_Iterable[_Union[Gorsel, _Mapping]]] = ...) -> None: ...

class Gorsel(_message.Message):
    __slots__ = ("ad", "key", "url", "boyut_bayt")
    AD_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    URL_FIELD_NUMBER: _ClassVar[int]
    BOYUT_BAYT_FIELD_NUMBER: _ClassVar[int]
    ad: str
    key: str
    url: str
    boyut_bayt: int
    def __init__(self, ad: _Optional[str] = ..., key: _Optional[str] = ..., url: _Optional[str] = ..., boyut_bayt: _Optional[int] = ...) -> None: ...

class Kaynak(_message.Message):
    __slots__ = ("pdf", "sayfa", "bbox", "devam_ediyor")
    PDF_FIELD_NUMBER: _ClassVar[int]
    SAYFA_FIELD_NUMBER: _ClassVar[int]
    BBOX_FIELD_NUMBER: _ClassVar[int]
    DEVAM_EDIYOR_FIELD_NUMBER: _ClassVar[int]
    pdf: str
    sayfa: int
    bbox: _containers.RepeatedScalarFieldContainer[float]
    devam_ediyor: bool
    def __init__(self, pdf: _Optional[str] = ..., sayfa: _Optional[int] = ..., bbox: _Optional[_Iterable[float]] = ..., devam_ediyor: _Optional[bool] = ...) -> None: ...
