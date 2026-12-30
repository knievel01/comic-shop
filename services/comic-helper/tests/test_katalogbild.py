"""Place of an entry on the page of the printed catalog (review popup, ADR-0011)."""

from comic_helper import katalogbild

STELLE = {"ausgabe": 2027, "seite": 124, "serie": "ASTERIX", "nr_text": "5", "titel": None, "preise": [20.0, 6.0]}
ORTE = {"ASTERIX|5||20.00|6.00": [1042, 1957, 1069]}


def test_place_of_an_entry():
    assert katalogbild.ort(ORTE, STELLE) == [1042, 1957, 1069]
    assert katalogbild.ort(ORTE, {**STELLE, "nr_text": "6"}) is None
