from seiten_hochladen import orte

def ocr(*rows):
    return "\n".join(f"{x} {y} {x + 80} {y + 27}\t{t}" for x, y, t in rows)


def zeile(x, y, *preise):
    return [(x + 100 * i, y + i % 2, p) for i, p in enumerate(preise)]


def eintrag(nr, *preise):
    return {"serie": "ASTERIX", "nr_text": nr, "titel": "", **dict(zip(("z1", "z2", "z3"), [*map(str, preise), "", ""]))}


def test_equal_prices_are_told_apart_by_the_printed_order():
    text = ocr(*zeile(1130, 100, "20,00", "6,00", "3,00"), *zeile(1130, 300, "80,00", "20,00", "8,00"),
               *zeile(1130, 500, "20,00", "6,00", "3,00"), *zeile(500, 900, "20,00", "6,00", "3,00"), *zeile(500, 1200, "1,00", "2,00", "3,00"))
    found = orte([eintrag("1", 20, 6, 3), eintrag("4", 20, 6, 3), eintrag("5", 80, 20, 8), eintrag("7", 20, 6, 3)], text)
    assert [v[0] for v in found.values()] == [900, 100, 300, 500]   # column 1 comes before column 2


def test_a_line_the_text_recognition_missed_shifts_nothing():
    text = ocr(*zeile(1130, 100, "20,00", "6,00", "3,00"), *zeile(1130, 500, "15,00", "5,00", "2,50"))
    found = orte([eintrag("4", 20, 6, 3), eintrag("5", 1200, 20, 8), eintrag("6", 15, 5, 2.5)], text)
    assert found == {"ASTERIX|4||20.00|6.00|3.00": [100, 1410, 128], "ASTERIX|6||15.00|5.00|2.50": [500, 1410, 528]}


def test_thousands_with_or_without_a_dot():
    text = ocr((1130, 100, "1.200,00"), (1130, 200, "4000,00"))
    assert len(orte([eintrag("1", 1200), eintrag("2", 4000)], text)) == 2
