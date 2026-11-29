from comic_helper.katalog import expand_issues


def x(nr_text, nr_von=None, nr_bis=None, jahrgang=None):
    return expand_issues(nr_text, nr_von, nr_bis, jahrgang)


def test_plain_numbers_ranges_and_lists():
    assert x("1, 5-7") == [(None, 1), (None, 5), (None, 6), (None, 7)]
    assert x("(3)") == [(None, 3)] and x("SC: 1-2") == [(None, 1), (None, 2)]


def test_no_number_is_one_row_without_nr():
    assert x("") == [(None, None)] and x("", jahrgang=1958) == [(1958, None)]


def test_year_lists_give_year_and_number():
    assert x("1930: 14, 16; 1931: 8") == [(1930, 14), (1930, 16), (1931, 8)]
    assert x("1-3", jahrgang=1958) == [(1958, 1), (1958, 2), (1958, 3)]


def test_volume_year_prefix_and_comments_are_ignored():
    assert x("3. Jg. Bd. 1-3") == [(None, 1), (None, 2), (None, 3)]
    assert x("1 (2. Aufl.), 2-3") == [(None, 1), (None, 2), (None, 3)]
    assert x("1 VC (200 Ex.)") == [(None, 1)] and x("4 VC A") == [(None, 4)]


def test_double_issues():
    assert x("1/2, 3") == [(None, 1), (None, 2), (None, 3)]


def test_unreadable_numbers_are_none():
    for text in ("3211-A.3B", "405E", "35/49", "1. Aufl.", "Sammelmappe 1-2", "1-2, 4 F"):
        assert x(text) is None, text


def test_model_range_is_the_fallback_and_huge_ranges_are_unreadable():
    assert x("Nr. eins bis drei", 1, 3) == [(None, 1), (None, 2), (None, 3)]
    assert x("1-100000") is None and x("?", 1, 10**9) is None


def test_volume_prefix_before_a_year_list():
    assert x("1. Jg. 1972: 26-28, 51") == [(1972, 26), (1972, 27), (1972, 28), (1972, 51)]
    assert x("2. Jg. 1973: 1-2 (Mini-FF)") == [(1973, 1), (1973, 2)]
