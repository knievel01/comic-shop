from collections import Counter

from extrahieren import SCHEMA, apply_verdicts, schiri_crop, assemble, checks, discrepancies, missed_prices, unconfirmed_rows, build_request, catalog_page, column_boxes, cross_check, price_tokens, section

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
    assert req["params"]["output_config"]["effort"] == "medium" and req["params"]["max_tokens"] == 64000  # low skips lines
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


def test_missed_prices_lists_vision_lines_no_row_covers():
    ocr = ("100 100 400 130\tADAMSON 160,00 100,00 60,00\n100 200 400 230\tHeft 2 45,00 18,00 9,00\n"
           "100 300 400 330\tHeft 3 60,00 30,00 15,00\n100 400 400 430\tBeilage +10,00\n")
    rows = [row(z1=160.0, z2=100.0, z3=60.0), row(z1=45.0, z2=18.0, z3=3.0), row(zuschlag="+10,00")]
    # line 3 is missing entirely; of the misread 45/18/3 only the 9,00 stays open
    assert missed_prices(rows, ocr) == [["9,00"], ["60,00", "30,00", "15,00"]]


def test_missed_prices_empty_when_everything_is_covered():
    ocr = "1650 100 1950 130\t320,00 130,00 65,00\n1650 300 1950 330\t65,00\n"
    assert missed_prices([row(z1=65.0), row(z1=320.0, z2=130.0, z3=65.0)], ocr) == []


def test_missed_prices_ignore_issue_numbers_and_old_cover_prices():
    ocr = ("100 100 400 130\t1-9,11-12\n500 100 700 130\t20,00 8,00 4,00\n"
           "100 200 700 230\tzum Preis von DM 0,90 anstatt DM 1,50, später 2,50 €\n500 300 700 330\t3,50\n")
    rows = [row(nr_text="1-9, 11-12", z1=20.0, z2=8.0, z3=4.0)]
    assert missed_prices(rows, ocr) == [["3,50"]]


def test_missed_prices_count_prices_quoted_in_title_or_note():
    ocr = "100 100 400 130\t10 Streifen á 6,00.\n500 100 700 130\tkpl. 65,00\n"
    rows = [row(titel="Micky Maus und der schwarze Zauberer", hinweis="10 Streifen á 6,00", z1=65.0)]
    assert missed_prices(rows, ocr) == []


def test_cross_check_reports_vision_lines_claude_skipped():
    found = cross_check(399, [row(z1=12.0)], "687 1327 749 1350\t12,00\n692 1398 749 1424\t3,50\n", 399)
    assert {"seite": 399, "art": "fehlt_in_claude", "wert": "3,50"} in found


def test_holen_keeps_batches_sent_while_it_waited(tmp_path, monkeypatch):
    import json, sys, types
    import extrahieren

    monkeypatch.setattr(extrahieren, "ARBEIT", tmp_path)
    (tmp_path / "batches.json").write_text(json.dumps([{"id": "a", "seiten": [], "geholt": False}]))

    class Batches:
        def retrieve(self, _id):
            # another `senden` registers batch b while this one is being fetched
            (tmp_path / "batches.json").write_text(json.dumps(
                [{"id": "a", "seiten": [], "geholt": False}, {"id": "b", "seiten": [1], "geholt": False}]))
            return types.SimpleNamespace(processing_status="ended")

        def results(self, _id):
            return []

    client = types.SimpleNamespace(messages=types.SimpleNamespace(batches=Batches()))
    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=lambda: client))
    extrahieren.cmd_holen(types.SimpleNamespace(warten=False))
    assert [(b["id"], b["geholt"]) for b in json.loads((tmp_path / "batches.json").read_text())] == [("a", True), ("b", False)]


DIS_OCR = ("500 100 750 130\t160,00 100,00 60,00\n500 140 750 170\t45,00 18,00 3,00\n"
           "500 180 750 210\t60,00 30,00 15,00\n1800 180 1930 210\t3,50\n")


def test_discrepancies_pair_misread_rows_with_their_vision_line_and_locate_gaps():
    rows = [row(serie="A", z1=160.0, z2=100.0, z3=60.0), row(serie="A", z1=45.0, z2=18.0, z3=9.0),
            row(serie="B", z1=99.0, z2=50.0, z3=20.0)]
    found = discrepancies(rows, DIS_OCR)
    assert [(f["art"], f["zeile"], f["ocr"]) for f in found[:3]] == [
        ("preis", 1, ["45,00", "18,00", "3,00"]),
        ("luecke", None, ["60,00", "30,00", "15,00"]),  # not merged with the 3,50 of the far column
        ("luecke", None, ["3,50"]),
    ]
    assert (found[3]["art"], found[3]["zeile"], found[3]["box"]) == ("ohne_ocr", 2, (500, 100, 750, 480))  # below row 0
    assert found[1]["box"] == (500, 180, 750, 210) and found[1]["oben"] == 0  # placed below row 0, same column
    assert found[2]["oben"] is None


def ans(nr_text="", z1=None, z2=None, z3=None, serie=None, lesbar=True, titel=None):
    return {"lesbar": lesbar, "nr_text": nr_text, "titel": titel, "z1": z1, "z2": z2, "z3": z3, "zuschlag": None,
            "serie": serie}


def page_rows():
    return [row(serie="ASTERIX", verlag="Ehapa", nr_text="1", z1=20.0, z2=8.0, z3=4.0),
            row(serie="ASTERIX", verlag="Ehapa", nr_text="2", z1=45.0, z2=18.0, z3=9.0),
            row(serie="ZACK", verlag="Mosaik", nr_text="101-149", z1=5.0)]


PREIS = {"art": "preis", "zeile": 1, "ocr": ["45,00", "18,00", "3,00"], "box": (1, 1, 2, 2), "oben": None}


def test_verdict_confirms_claude_against_a_misread_vision_line():
    rows, open_ = apply_verdicts(page_rows(), [PREIS], {0: ans("2", 45.0, 18.0, 9.0)}, unconfirmed={1})
    assert rows[1]["pruefung"] == "ok" and rows[1]["z3"] == 9.0 and open_ == []


def test_verdict_corrects_claude_when_the_third_reading_agrees_with_vision():
    rows, open_ = apply_verdicts(page_rows(), [PREIS], {0: ans("2", 45.0, 18.0, 3.0)}, unconfirmed={1})
    assert rows[1]["z3"] == 3.0 and rows[1]["pruefung"] == "korrigiert" and open_ == []


def test_verdict_keeps_the_flag_when_all_three_readings_differ():
    rows, open_ = apply_verdicts(page_rows(), [PREIS], {0: ans("2", 45.0, 18.0, 8.0)}, unconfirmed={1})
    assert rows[1]["pruefung"] == "preis_unbestaetigt" and open_[0]["art"] == "preis"


def test_verdict_inserts_a_skipped_line_below_its_neighbour():
    gap = {"art": "luecke", "zeile": None, "ocr": ["25,00", "10,00", "5,00"], "box": (1, 1, 2, 2), "oben": 0}
    rows, open_ = apply_verdicts(page_rows(), [gap], {0: ans("1a", 25.0, 10.0, 5.0)}, unconfirmed=set())
    assert [r["nr_text"] for r in rows] == ["1", "1a", "2", "101-149"] and open_ == []
    assert rows[1]["serie"] == "ASTERIX" and rows[1]["verlag"] == "Ehapa" and rows[1]["pruefung"] == "nachgetragen"


def test_verdict_drops_a_gap_whose_line_claude_has_and_confirms_that_row():
    gap = {"art": "luecke", "zeile": None, "ocr": ["9,00"], "box": (1, 1, 2, 2), "oben": 1}
    rows, open_ = apply_verdicts(page_rows(), [gap], {0: ans("101-149", 5.0, serie="ZACK")}, unconfirmed={2})
    assert len(rows) == 3 and rows[2]["pruefung"] == "ok" and open_ == []


def test_verdict_leaves_unreadable_or_unplaceable_gaps_open():
    gap = {"art": "luecke", "zeile": None, "ocr": ["9,00"], "box": (1, 1, 2, 2), "oben": None}
    for a in (ans(lesbar=False), ans("7", 9.0)):
        rows, open_ = apply_verdicts(page_rows(), [gap], {0: a}, unconfirmed=set())
        assert len(rows) == 3 and [f["art"] for f in open_] == ["luecke"]


def test_schiri_crop_shows_the_column_with_the_heading_above_and_frames_the_line():
    crop, mark = schiri_crop((690, 1398, 749, 1424), (2550, 3300))
    assert crop == (109, 1118, 779, 1574)
    assert mark == (25, 272, 652, 314)  # relative to the crop: the whole line from the column start to the price
    assert schiri_crop((690, 100, 749, 130), (2550, 3300))[0][1] == 0  # clipped at the page edge


def test_verdict_matches_the_heading_seen_above_against_the_sub_series_too():
    rows = page_rows() + [row(serie="CUBITUS", reihe="Pocket", nr_text="3", titel="Barracuda (Weinberg)", z1=10.0)]
    gap = {"art": "luecke", "zeile": None, "ocr": ["0,00"], "box": (1, 1, 2, 2), "oben": 2}
    rows, open_ = apply_verdicts(rows, [gap], {0: ans("3", 10.0, serie="Pocket", titel="Barracuda (Weinberg)")},
                                 unconfirmed=set())
    assert len(rows) == 4 and open_ == []


def test_inserted_line_under_a_new_sub_series_heading_keeps_the_main_series():
    gap = {"art": "luecke", "zeile": None, "ocr": ["7,00"], "box": (1, 1, 2, 2), "oben": 1}
    rows, _ = apply_verdicts(page_rows(), [gap], {0: ans("1", 7.0, serie="Sonderband")}, unconfirmed=set())
    # the heading seen above is only a hint (it may be a publisher line); the series comes from the neighbour row
    assert (rows[2]["serie"], rows[2].get("reihe"), rows[2]["pruefung"]) == ("ASTERIX", None, "nachgetragen,serie_pruefen")


def test_confirming_a_matched_row_frees_its_vision_price_for_an_unconfirmed_twin():
    # Vision read the 10,00 of line "3" as 0,00; its own 10,00 was matched to row 3, leaving row 4 unconfirmed
    rows = page_rows() + [row(serie="CUBITUS", reihe="Pocket", nr_text="3", z1=10.0),
                          row(serie="ZARLA", nr_text="1-5", z1=10.0)]
    gap = {"art": "luecke", "zeile": None, "ocr": ["0,00"], "box": (1, 1, 2, 2), "oben": 2}
    rows, open_ = apply_verdicts(rows, [gap], {0: ans("3", 10.0, serie="Pocket")}, unconfirmed={4})
    assert rows[4]["pruefung"] == "ok" and len(rows) == 5 and open_ == []


def test_a_gap_is_claudes_existing_line_next_to_its_neighbour_whatever_heading_was_seen():
    gap = {"art": "luecke", "zeile": None, "ocr": ["45,00", "18,00", "3,00"], "box": (1, 1, 2, 2), "oben": 0}
    rows, open_ = apply_verdicts(page_rows(), [gap], {0: ans("2", 45.0, 18.0, 9.0, serie="Lohmann, P")}, unconfirmed=set())
    assert len(rows) == 3 and open_ == []


def test_a_gap_without_neighbour_row_is_left_for_a_person():
    gap = {"art": "luecke", "zeile": None, "ocr": ["24,00"], "box": (1, 1, 2, 2), "oben": None}
    rows, open_ = apply_verdicts(page_rows(), [gap], {0: ans("", 24.0, serie="25: Homers Odyssee")}, unconfirmed=set())
    assert len(rows) == 3 and [f["art"] for f in open_] == ["luecke"]


def test_rows_without_vision_line_are_located_between_their_confirmed_neighbours():
    ocr = "500 100 750 130\t20,00 8,00 4,00\n500 140 750 170\t98,00\n500 180 750 210\t60,00 30,00 15,00\n"
    rows = [row(nr_text="1", z1=20.0, z2=8.0, z3=4.0), row(nr_text="2", z1=77.0), row(nr_text="3", z1=60.0, z2=30.0, z3=15.0)]
    (gap, orphan) = discrepancies(rows, ocr)
    assert orphan["art"] == "ohne_ocr" and orphan["zeile"] == 1
    assert orphan["box"] == (500, 100, 750, 210) and orphan["ocr"] == ["20,00", "8,00", "4,00", "98,00", "60,00", "30,00", "15,00"]


def test_verdict_for_a_located_row_needs_the_vision_text_to_agree_before_correcting():
    orphan = {"art": "ohne_ocr", "zeile": 1, "ocr": ["98,00", "20,00"], "box": (1, 1, 2, 2), "oben": None}
    for third, z, flag in ((45.0, 45.0, "ok"), (98.0, 98.0, "korrigiert"), (97.0, 45.0, "preis_unbestaetigt")):
        rows, _ = apply_verdicts(page_rows(), [orphan], {0: ans("2", third, 18.0, 9.0)}, unconfirmed={1})
        assert (rows[1]["z1"], rows[1]["pruefung"]) == (z, flag), third


def test_a_row_at_a_column_break_is_searched_below_its_predecessor_or_above_its_successor():
    from extrahieren import _between
    assert _between(1, {0: (500, 1000, 750, 1030), 2: (1100, 200, 1330, 230)}) == (500, 1000, 750, 1380)
    assert _between(1, {0: (500, 2500, 750, 2530), 2: (1100, 200, 1330, 230)}) == (1100, 0, 1330, 230)  # 2500: column end
    assert _between(1, {2: (1100, 900, 1330, 930)}) == (1100, 550, 1330, 930)


def test_each_find_records_how_it_was_settled():
    gap = {"art": "luecke", "zeile": None, "ocr": ["25,00"], "box": (1, 1, 2, 2), "oben": 0}
    finds = [dict(PREIS), dict(PREIS), gap]
    apply_verdicts(page_rows(), finds, {0: ans("2", 45.0, 18.0, 9.0), 1: ans("2", 1.0), 2: ans("1a", 25.0)}, unconfirmed={1})
    assert [f["ergebnis"] for f in finds] == ["bestaetigt", "offen", "nachgetragen"]


def test_column_edge_is_where_the_prices_of_that_column_end():
    from extrahieren import column_edge
    ocr = ("1100 100 1200 130\t400,00 160,00\n1100 140 1366 170\t800,00 320,00 160,00\n"
           "1250 180 1366 210\t5,00\n1800 180 1934 210\t3,50\n")
    assert column_edge(1200, ocr) == 1366 and column_edge(1934, ocr) == 1934


def test_page_search_answers_replace_the_area_reading_of_rows_only_claude_saw():
    from extrahieren import merge_search
    orphan = {"art": "ohne_ocr", "zeile": 1, "ocr": [], "box": (1, 1, 2, 2), "oben": None}
    finds, answers = merge_search([PREIS, orphan], {1: ans(lesbar=False)},
                                  {"zeilen": [{"k": 1, "gefunden": True, "nr_text": "2", "titel": None,
                                               "z1": 98.0, "z2": 18.0, "z3": 9.0}]}, "500 100 750 130\t98,00 18,00\n")
    assert answers[1]["lesbar"] and answers[1]["z1"] == 98.0 and finds[1]["ocr"] == ["98,00", "18,00"]
    rows, _ = apply_verdicts(page_rows(), finds[1:], {0: answers[1]}, unconfirmed={1})
    assert (rows[1]["z1"], rows[1]["pruefung"]) == (98.0, "korrigiert")


def test_a_gap_that_is_a_surcharge_claude_has_is_settled():
    rows = page_rows() + [row(serie="ASTERIX", nr_text="75", titel="F LP Bonbon", zuschlag="+25,00")]
    gap = {"art": "luecke", "zeile": None, "ocr": ["25,00"], "box": (1, 1, 2, 2), "oben": 2}
    a = {**ans("75", titel="F LP Bonbon"), "zuschlag": "+25,00"}
    finds = [gap]
    rows, open_ = apply_verdicts(rows, finds, {0: a}, unconfirmed=set())
    assert len(rows) == 4 and open_ == [] and finds[0]["ergebnis"] == "bestaetigt"


def test_a_main_title_with_a_publisher_note_in_brackets_is_no_sub_series():
    rows = assemble([(400, {"seite": 400, "zeilen": [row(serie="THE SPIDER KING", z1=5.0), row(serie="SPIDER-MAN (Panini)", z1=8.0),
                                                     row(serie="Sonderband", z1=9.0)]})])
    assert [(r["serie"], r["reihe"]) for r in rows] == [
        ("THE SPIDER KING", None), ("SPIDER-MAN (Panini)", None), ("SPIDER-MAN (Panini)", "Sonderband")]


def test_assemble_carries_the_publisher_while_the_same_series_continues():
    rows = assemble([(123, {"seite": 123, "zeilen": [row(serie="ASTERIX", verlag="Ehapa", format="Gb", nr_text="1")]}),
                     (124, {"seite": 124, "zeilen": [row(serie="ASTERIX", verlag=None, nr_text="5"),
                                                     row(serie="ASTERIX", verlag="Delta", nr_text="2-7")]})])
    assert [r["verlag"] for r in rows] == ["Ehapa", "Ehapa", "Delta"] and rows[1]["format"] == "Gb"
