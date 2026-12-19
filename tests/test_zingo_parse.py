from zenith.wallet import ZingoWallet


def test_extract_incoming_skips_sends_and_counts_confirmations():
    data = {"value_transfers": [
        {"txid": "a" * 64, "kind": "received", "value": 2_000_000, "memos": ["Zenith ZNTH-ABCDEFGH"],
         "blockheight": 100, "status": "confirmed"},
        {"txid": "b" * 64, "kind": "sent", "value": 50_000, "memos": [], "blockheight": 101},
    ]}
    out = ZingoWallet._extract_incoming(data, tip=105)
    assert len(out) == 1
    assert out[0].amount_zat == 2_000_000 and out[0].confirmations == 6
    assert "ZNTH-ABCDEFGH" in out[0].memo
