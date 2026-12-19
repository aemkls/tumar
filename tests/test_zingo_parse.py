from tumar.wallet import ZingoWallet


def test_extract_incoming_skips_sends_and_counts_confirmations():
    data = {"value_transfers": [
        {"txid": "a" * 64, "kind": "received", "value": 2_000_000, "memos": ["Tumar TMR-ABCDEFGH"],
         "blockheight": 100, "status": "confirmed"},
        {"txid": "b" * 64, "kind": "sent", "value": 50_000, "memos": [], "blockheight": 101},
    ]}
    out = ZingoWallet._extract_incoming(data, tip=105)
    assert len(out) == 1
    assert out[0].amount_zat == 2_000_000 and out[0].confirmations == 6
    assert "TMR-ABCDEFGH" in out[0].memo


def test_output_index_does_not_shift_when_new_tx_arrives():
    a = {"txid": "a" * 64, "kind": "received", "value": 1, "blockheight": 100}
    b = {"txid": "b" * 64, "kind": "received", "value": 2, "blockheight": 101}
    first = ZingoWallet._extract_incoming({"value_transfers": [a]}, tip=110)
    later = ZingoWallet._extract_incoming({"value_transfers": [b, a]}, tip=110)
    key = lambda x: (x.txid, x.output_index)  # noqa: E731
    assert key(first[0]) in {key(x) for x in later}
