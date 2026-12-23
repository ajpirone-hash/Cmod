import pytest

from print_reader import words as W


@pytest.mark.parametrize("s,size,system", [
    ('3/4" CW', "3/4", "Cold water"), ("1 1/2\" HW-R", "1-1/2", "Hot water return"), ('4"Ø', "4", None), ('1½" V', "1-1/2", "Vent"),
    ('11/2" HW', "1-1/2", "Hot water"), ('NEW 6" ST DN', "6", "Storm"), ('EX 1"', "1", None), ("3/4 CW", "3/4", "Cold water"),
    ('2.5" SAN', "2-1/2", "Sanitary waste")])
def test_tags(s, size, system):
    g = W.pipe_tag(s)
    assert (g["size"], g["system"]) == (size, system)


@pytest.mark.parametrize("s", ['9" V', '?2"', "P-101", "2 S", '3/4" H & CW', '1/2" CW AND 1/2" HW', "4", '7/16"', "ROOM 104", "", '12\'-6"'])
def test_unclear_tags_are_never_guessed(s):
    assert W.pipe_tag(s) is None


@pytest.mark.parametrize("s,f", [('1/8" = 1\'-0"', 8), ('SCALE: 1/4"=1\'-0"', 4), ('SCALE 1/4" - 1\'-0"', 4), ('1 1/2" = 1\'-0"', 8 / 12),
                                 ("1\" = 20'", 20), ("NTS", 0), ("N.T.S.", 0), ("NOT TO SCALE", 0), ('3/16" = l\'-O"', 16 / 3), ("NOTES", None), ('3/4" CW', None)])
def test_scales(s, f):
    got = W.scale_of(s)
    assert got is None if f is None else got == pytest.approx(f)


@pytest.mark.parametrize("s,size,system", [
    ('4" SAN @ 1/8"/FT', "4", "Sanitary waste"), ('6" CW (HDPE WATER SERVICE)', "6", "Cold water"), ('- 2" SAN-FM (HDPE)', "2", "Pumped discharge"),
    ('|" CW', "1", "Cold water"), ('4" SAN DOWN FROM 50-WC-1', "4", "Sanitary waste")])
def test_tags_with_slope_material_or_target(s, size, system):
    g = W.pipe_tag(s)
    assert (g["size"], g["system"]) == (size, system)


def test_pieces_of_dimensions_are_not_tags():
    assert W.pipe_tag("|'-4\"") is None and W.pipe_tag("(-1'-6\")") is None


def test_written_lengths_and_lost_fractions():
    assert W.written_length("(APPROX. 880 LF)") == 880 and W.written_length("1,125 LF") == 1125 and W.written_length("880 PSI") is None
    assert W.scale_of("SCALE: 4\"=1'-0\"") == 4 and W.scale_lost_fraction("SCALE: 4\"=1'-0\"") and not W.scale_lost_fraction("1/4\"=1'-0\"")
    assert W.scale_unread("SCALE: %\"=1'-0\"") and not W.scale_unread("SCALE: 1/4\"=1'-0\"")


def test_dimensions():
    assert W.dimension("12'-6\"") == 12.5
    assert W.dimension("12'-6 1/2\"") == pytest.approx(12.5417, abs=1e-3)
    assert W.dimension("SEE 12'-6\"") is None


def test_items():
    assert W.item_tag('4" FCO') == ("FCO", "4", None)
    assert W.item_tag("(2) FD-1") == ("FD-1", None, 2)
    assert W.item_tag("P-101") is None
    assert W.item_tag("STAIR") is None


def test_sheet_numbers():
    assert all(W.sheet_number(s) for s in ("P-101", "P2.1", "P-100.00", "M101"))
    assert not W.sheet_number("PLUMBING")
