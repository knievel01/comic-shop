import uuid

import pytest

from comic_helper import storage
from comic_helper.storage import AKTIV, EINGANG, PAPIERKORB

from .conftest import BUCKET, upload_scan


def new_id():
    return str(uuid.uuid4())


def test_metadata_encoding_roundtrip():
    enc = storage.encode_metadata({"titel": "Fix und Foxi – Größe", "ausgabe": "12", "leer": ""})
    assert all(v.isascii() for v in enc.values())
    assert "leer" not in enc
    assert storage.decode_metadata(enc)["titel"] == "Fix und Foxi – Größe"


def test_metadata_limit():
    with pytest.raises(ValueError):
        storage.encode_metadata({"titel": "ä" * 1000})


def test_short_id():
    cid = "7f3a9c2b-1234-4abc-8def-0123456789ab"
    assert storage.short_id(cid) == "7f3a9c2b1234"


def test_list_ignores_non_scans(s3, store):
    cid = new_id()
    upload_scan(s3, cid)
    s3.put_object(Bucket=BUCKET, Key="eingang/_verify/x.txt", Body=b"x")
    s3.put_object(Bucket=BUCKET, Key="eingang/notauuid.pdf", Body=b"x")
    s3.put_object(Bucket=BUCKET, Key=f"eingang/{cid}.json", Body=b"{}")
    assert [o.copy_id for o in store.list_scans(EINGANG)] == [cid]


def test_claim_exactly_once(s3, store):
    a, b = new_id(), new_id()
    upload_scan(s3, a)
    upload_scan(s3, b)
    first = store.claim_new(limit=10, now=1000)
    assert sorted(first) == sorted([a, b])
    assert store.claim_new(limit=10, now=1100) == []          # already in-arbeit
    assert store.claim_new(limit=10, now=1000 + 3600) == []   # stuck ones are not re-claimed (expire_stuck)


def test_haengende_laeufe_werden_nach_dem_zeitlimit_fehler(s3, store):
    ids = {new_id(), new_id()}
    for i in ids:
        upload_scan(s3, i)
    (a,) = store.claim_new(limit=1, now=1000)                  # one in-arbeit since 1000, the other still neu
    (b,) = ids - {a}
    store.update_tags(store.pdf_key("eingang", a), schritt="preissuche")
    assert store.expire_stuck(600, now=1000 + 600) == []       # exactly at the limit: still running
    assert store.expire_stuck(600, now=1000 + 601) == [a]
    tags = store.get_tags(store.pdf_key("eingang", a))
    assert tags["status"] == "fehler" and "claimed" not in tags and "schritt" not in tags
    grund = store.read_json(store.sidecar_key("eingang", a))["fehler"][-1]["fehler"]
    assert "Zeitüberschreitung" in grund and "10 min" in grund and "preissuche" in grund
    assert store.get_tags(store.pdf_key("eingang", b)).get("status", "neu") == "neu"


def test_claim_limit_and_skips_other_status(s3, store):
    ids = [new_id() for _ in range(3)]
    for i in ids:
        upload_scan(s3, i)
    upload_scan(s3, new_id(), tags="status=offen")
    assert len(store.claim_new(limit=2)) == 2
    assert len(store.claim_new(limit=5)) == 1


def test_move_replace_metadata_and_idempotent(s3, store):
    cid = new_id()
    upload_scan(s3, cid)
    store.write_json(store.sidecar_key(EINGANG, cid), {"id": cid})
    assert store.move(cid, EINGANG, AKTIV, metadata={"titel": "Asterix", "zustand": 2}, tags={"status": "aktiv"})
    head = s3.head_object(Bucket=BUCKET, Key=f"aktiv/{cid}.pdf")
    assert head["Metadata"] == {"titel": "Asterix", "zustand": "2"}
    assert head["ContentType"] == "application/pdf"
    assert store.get_tags(f"aktiv/{cid}.pdf")["status"] == "aktiv"
    assert store.exists(f"aktiv/{cid}.json") and not store.exists(f"eingang/{cid}.json")
    assert not store.exists(f"eingang/{cid}.pdf")
    assert store.move(cid, EINGANG, AKTIV) is False                 # second call: no-op
    assert store.locate(cid) == AKTIV


def test_move_finishes_after_crash_between_deletes(s3, store):
    cid = new_id()
    upload_scan(s3, cid)
    store.write_json(store.sidecar_key(EINGANG, cid), {"id": cid})
    real_delete = store.s3.delete_object
    calls = []

    def crash_on_second(**kw):
        calls.append(kw["Key"])
        if len(calls) == 2:
            raise ConnectionError("cut off")
        return real_delete(**kw)

    store.s3.delete_object = crash_on_second
    with pytest.raises(ConnectionError):
        store.move(cid, EINGANG, AKTIV)
    store.s3.delete_object = real_delete
    assert calls[0] == f"eingang/{cid}.pdf"                      # source PDF never outlives its sidecar
    assert store.move(cid, EINGANG, AKTIV) is False              # retry cleans up
    assert not store.exists(f"eingang/{cid}.json")
    assert store.exists(f"aktiv/{cid}.json") and store.locate(cid) == AKTIV


def test_move_copy_keeps_metadata(s3, store):
    cid = new_id()
    upload_scan(s3, cid, prefix=AKTIV)
    store.move(cid, AKTIV, PAPIERKORB)
    assert s3.head_object(Bucket=BUCKET, Key=f"papierkorb/{cid}.pdf")["Metadata"] == {"exemplar-id": cid}


def test_move_missing_raises(store):
    with pytest.raises(storage.NotFound):
        store.move(new_id(), EINGANG, AKTIV)


# --- SKU numbers (ADR-0012) ---------------------------------------------------------------------------------
def test_sku_nummern_zaehlen_ab_start_hoch_und_merken_den_besitzer(store):
    a, b = new_id(), new_id()
    assert store.claim_sku_number(a, 11000) == 11000
    assert store.claim_sku_number(b, 11000) == 11001
    assert store.get_bytes("skunummern/00011000").decode() == a


def test_sku_nummer_geht_ohne_hinweis_objekt_weiter_ohne_doppelt_zu_vergeben(store, s3):
    for _ in range(3):
        store.claim_sku_number(new_id(), 11000)
    s3.delete_object(Bucket=BUCKET, Key=storage.SKU_HINT)           # hint lost: counts up over the taken numbers
    assert store.claim_sku_number(new_id(), 11000) == 11003


def test_sku_nummern_sind_unter_parallelen_aufrufen_eindeutig(store):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as pool:
        numbers = list(pool.map(lambda _: store.claim_sku_number(new_id(), 11000), range(40)))
    assert len(set(numbers)) == 40 and min(numbers) == 11000 and max(numbers) < 11000 + 40 + 8 * 40
