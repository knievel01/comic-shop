from collections import Counter

from extrahieren import SCHEMA, build_request, catalog_page, column_boxes, price_tokens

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
