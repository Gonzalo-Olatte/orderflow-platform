from audit_catalog.domain.shown import MAX_SHOWN, shown


def test_a_short_value_is_shown_whole():
    assert MAX_SHOWN == 60
    assert shown(7) == "7"
    assert shown("x" * (MAX_SHOWN - 2)) == "'" + "x" * (MAX_SHOWN - 2) + "'"


def test_a_long_value_is_shown_cut():
    assert shown("x" * (MAX_SHOWN - 1)) == "'" + "x" * (MAX_SHOWN - 2) + "…"


def test_an_integer_too_long_to_show_is_named_by_its_type():
    assert shown(10**5000) == "<int demasiado largo>"
