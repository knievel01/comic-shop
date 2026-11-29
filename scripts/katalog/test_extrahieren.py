from collections import Counter

from extrahieren import SCHEMA, assemble, checks, unconfirmed_rows, build_request, catalog_page, column_boxes, cross_check, price_tokens, section

GUTTERS = [(280, 330), (560, 610)]


def crosses_gutter(box):
    left, _, right, _ = box
    return any(left < g0 and right > g1 for g0, g1 in GUTTERS)


def test_catalog_page_maps_first_file_with_missing_pages():
    assert catalog_page("Seite 1-98.pdf", 1) == 1      # cover
    assert catalog_page("Seite 1-98.pdf", 2) == 4      # pages 2-3 are missing in the scan
    assert catalog_page("Seite 1-98.pdf", 96) == 98
    assert catalog_page("Seite 99-150.pdf", 1) == 99
    assert catalog_page("Seite 701-768.pdf", 68) == 768


def test_price_tokens_normalizes_thousands():
    assert price_tokens("...... 160,00 100,00 60,00\n+10,00 2.200,00") == Counter(
        {"160,00": 1, "100,00": 1, "60,00": 1, "10,00": 1, "2200,00": 1})


def test_column_boxes_split_at_gutters():
    # Vision line boxes of a 900x1200 page with three columns; the full-width footer must not hide the gutters
    lines = [(x0, y, x1, y + 10) for x0, x1 in [(50, 280), (330, 560), (610, 840)] for y in range(0, 1180, 20)]
    lines.append((50, 1185, 840, 1198))
    boxes = column_boxes(lines, 900, 1200)
    assert len(boxes) == 6 and all(not crosses_gutter(b) for b in boxes)
    assert boxes[0][3] == boxes[1][1] and boxes[0][0] == 0 and 280 <= boxes[2][0] <= 330
    split = boxes[0][3]
    assert not any(y0 < split < y1 for x0, y0, x1, y1 in lines if x1 <= 280)  # no text line is cut


def test_column_boxes_falls_back_to_thirds_without_gutters():
    boxes = column_boxes([(0, 0, 900, 10)], 900, 1200)
    assert [b[0] for b in boxes[::2]] == [0, 300, 600] and boxes[0][3] == 600


def test_build_request_has_six_images_and_schema():
    req = build_request(86, [b"jpg"] * 6)
    blocks = req["params"]["messages"][0]["content"]
    assert req["custom_id"] == "s086" and [b["type"] for b in blocks].count("image") == 6
    assert blocks[-1]["type"] == "text" and req["params"]["model"] == "claude-opus-5-5"
    assert req["params"]["output_config"]["format"]["type"] == "json_schema"
    assert req["params"]["output_config"]["effort"] == "low"
    assert SCHEMA["properties"]["zeilen"]["items"]["required"] == ["nr_text"]  # nulls may be left out


def row(**kw):
    return {"nr_text": "", **kw}


def test_section_by_page():
    assert [section(p) for p in (86, 98, 626, 627, 745, 759, 768)] == [
        "vorkrieg", "nachkrieg", "nachkrieg", "manga", "werbecomics", "sekundaerliteratur", "sammelmappen"]


def test_assemble_carries_series_across_pages():          # Review Focus 1
    rows = assemble([(120, {"seite": 120, "zeilen": [row(serie="MICKY MAUS", verlag="Ehapa")]}),
                     (121, {"seite": 121, "zeilen": [row(nr_text="13-20"), row(serie="MINI", nr_text="1")]})])
    assert rows[1]["serie"] == "MICKY MAUS" and rows[1]["verlag"] == "Ehapa" and rows[1]["abschnitt"] == "nachkrieg"
    assert rows[1]["seite"] == 121 and rows[1]["ausgabe"] == 2027
    assert rows[2]["serie"] == "MINI" and rows[2]["verlag"] is None  # a new series does not inherit the publisher


def test_cross_check_reports_invented_and_missing_prices():
    found = cross_check(86, [row(z1=160.0, z2=100.0, z3=61.0)], "160,00 100,00 60,00 45,00", 86)
    assert {(f["art"], f["wert"]) for f in found} == {("nur_claude", "61,00"), ("nur_ocr", "60,00"), ("nur_ocr", "45,00")}


def test_cross_check_counts_surcharges_and_thousands():
    assert cross_check(86, [row(z1=2200.0, zuschlag="Beilage +10,00")], "2.200,00 +10,00", 86) == []


def test_cross_check_flags_wrong_order_and_page_number():
    found = cross_check(86, [row(z1=10.0, z2=20.0)], "10,00 20,00", 87)
    assert {f["art"] for f in found} == {"reihenfolge", "seitenzahl"}


def test_assemble_puts_mixed_case_headings_under_their_main_title():
    rows = assemble([(400, {"seite": 400, "zeilen": [row(serie="MASTERS OF THE UNIVERSE", verlag="Ehapa", z1=5.0),
                                                     row(serie="Revelation", verlag="Panini", z1=9.0),
                                                     row(nr_text="2", z1=8.0)]}),
                     (401, {"seite": 401, "zeilen": [row(serie="Masterverse", z1=7.0), row(serie="MATADOR", z1=3.0)]})])
    assert [(r["serie"], r["reihe"]) for r in rows] == [
        ("MASTERS OF THE UNIVERSE", None), ("MASTERS OF THE UNIVERSE", "Revelation"),
        ("MASTERS OF THE UNIVERSE", "Revelation"), ("MASTERS OF THE UNIVERSE", "Masterverse"), ("MATADOR", None)]
    assert rows[2]["verlag"] == "Panini"


def test_assemble_does_not_carry_series_over_a_missing_page():   # review finding 2
    rows = assemble([(120, {"seite": 120, "zeilen": [row(serie="MICKY MAUS", verlag="Ehapa")]}),
                     (122, {"seite": 122, "zeilen": [row(nr_text="5")]})])
    assert rows[1]["serie"] is None and rows[1]["verlag"] is None


def test_assemble_flags_series_inherited_from_the_previous_page():
    rows = assemble([(120, {"seite": 120, "zeilen": [row(serie="MICKY MAUS")]}),
                     (121, {"seite": 121, "zeilen": [row(nr_text="13-20"), row(serie="MINI"), row(nr_text="2")]})])
    assert [r["pruefung"] for r in rows] == ["", "serie_geerbt", "", ""]


def test_checks_combine_flags_or_ok():
    assert checks(row(z1=160.0, z2=100.0, z3=60.0, pruefung=""), False) == "ok"
    flags = checks(row(z1=10.0, z2=20.0, hinweis="unleserlich", pruefung="serie_geerbt"), True)
    assert flags == "serie_geerbt,preis_unbestaetigt,reihenfolge,unleserlich"


OCR = """1650 100 1950 130\t.......... 160,00 100,00 60,00
1600 200 1850 230\t45,00 18,00
1900 202 1950 229\t9,00
300 205 700 230\tMarx und Engels 1918,20
"""


def test_unconfirmed_rows_compare_whole_price_sequences():
    rows = [row(z1=160.0, z2=100.0, z3=60.0), row(z1=45.0, z2=18.0, z3=9.0), row(z1=60.0, z2=30.0, z3=15.0),
            row(zuschlag="Beilage +10,00")]
    assert unconfirmed_rows(rows, OCR) == {2}  # "60,00" exists on the page, but not the line 60/30/15


def test_unconfirmed_rows_count_repeated_lines():
    rows = [row(z1=45.0, z2=18.0, z3=9.0), row(z1=45.0, z2=18.0, z3=9.0)]
    assert unconfirmed_rows(rows, OCR) == {1}


def test_sub_series_only_attach_to_a_main_title():
    rows = assemble([(610, {"seite": 610, "zeilen": [row(serie="Der Beste", z1=15.0), row(serie="Marvel Now!", z1=12.0),
                                                     row(serie="WOLVV", z1=3.0), row(serie="Spezial", z1=4.0)]})])
    assert [(r["serie"], r["reihe"]) for r in rows] == [
        ("Der Beste", None), ("Marvel Now!", None), ("WOLVV", None), ("WOLVV", "Spezial")]
    assert rows[0]["pruefung"] == rows[1]["pruefung"] == "hauptserie_unbekannt"


def test_unconfirmed_rows_do_not_let_single_prices_steal_from_longer_lines():
    ocr = "1650 100 1950 130\t21,00 320,00 130,00 65,00\n1650 300 1950 330\t65,00\n"
    rows = [row(z1=65.0), row(z1=320.0, z2=130.0, z3=65.0)]
    assert unconfirmed_rows(rows, ocr) == set()
