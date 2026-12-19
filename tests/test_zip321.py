import pytest

from zenith import zip321
from zenith.money import kzt_to_zat, zat_to_zec_str, zec_to_zat


def test_amount_formatting():
    assert zat_to_zec_str(100_000_000) == "1"
    assert zat_to_zec_str(1) == "0.00000001"
    assert zat_to_zec_str(123_450_000) == "1.2345"
    assert zec_to_zat("0.00000001") == 1


def test_kzt_conversion():
    assert kzt_to_zat(150_000, 150_000) == 100_000_000
    assert kzt_to_zat(1_500, 150_000) == 1_000_000


def test_single_payment_roundtrip():
    p = zip321.Payment("utest1abc", 1_000_000, memo="Zenith ZNTH-ABCDEFGH", label="Shop & Co", message="Pro plan")
    uri = zip321.build_uri(p)
    assert uri.startswith("zcash:utest1abc?amount=0.01&memo=")
    assert "=" not in uri.split("memo=")[1].split("&")[0]  # no base64 padding
    assert "label=Shop%20%26%20Co" in uri
    back = zip321.parse_uri(uri)[0]
    assert back == p


def test_spec_memo_example():
    # memo example from ZIP-321
    assert zip321.encode_memo("This is a simple memo.") == "VGhpcyBpcyBhIHNpbXBsZSBtZW1vLg"


def test_multi_payment():
    uri = zip321.build_uri([zip321.Payment("utest1a", 100), zip321.Payment("utest1b", 200, memo="hi")])
    assert "address.1=utest1b" in uri and "amount.1=0.000002" in uri
    assert [p.address for p in zip321.parse_uri(uri)] == ["utest1a", "utest1b"]


def test_transparent_memo_rejected():
    with pytest.raises(ValueError):
        zip321.build_uri(zip321.Payment("tmXYZ", 1, memo="nope"))


def test_memo_too_long():
    with pytest.raises(ValueError):
        zip321.encode_memo("x" * 513)


def test_duplicate_param_rejected():
    with pytest.raises(ValueError):
        zip321.parse_uri("zcash:utest1a?amount=1&amount=2")
