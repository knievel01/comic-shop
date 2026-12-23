"""Passage of the printed catalog as a picture (review popup, ADR-0011)."""

import io

from PIL import Image

from comic_helper import katalogbild

STELLE = {"ausgabe": 2027, "seite": 124, "serie": "ASTERIX", "nr_text": "5", "titel": None, "preise": [20.0, 6.0]}
ORTE = {"ASTERIX|5||20.00|6.00": [1042, 1957, 1069]}


def _seite(size=(2140, 3000)):
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, "JPEG")
    return out.getvalue()


def test_passage_is_a_small_picture_with_the_line_marked():
    im = Image.open(io.BytesIO(katalogbild.passage(_seite(), ORTE, STELLE))).convert("RGB")
    assert im.size == (720, 707)
    line, above = im.getpixel((400, 433)), im.getpixel((400, 380))
    assert line[2] < 190 and above[2] > 240   # yellow marker behind the line only


def test_whole_page_when_the_place_is_unknown():
    im = Image.open(io.BytesIO(katalogbild.passage(_seite(), ORTE, {**STELLE, "nr_text": "6"})))
    assert im.size == (2140, 3000)
