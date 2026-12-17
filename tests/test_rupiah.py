from decimal import Decimal

import pytest

from rb_magpie.rupiah import (
    MAX_AMOUNT,
    format_rupiah,
    terbilang,
    terbilang_int,
    terbilang_rupiah,
    to_decimal,
)


@pytest.mark.parametrize(
    ("n", "words"),
    [
        (0, "nol"),
        (1, "satu"),
        (9, "sembilan"),
        (10, "sepuluh"),
        (11, "sebelas"),
        (12, "dua belas"),
        (15, "lima belas"),
        (19, "sembilan belas"),
        (20, "dua puluh"),
        (21, "dua puluh satu"),
        (99, "sembilan puluh sembilan"),
        (100, "seratus"),
        (101, "seratus satu"),
        (110, "seratus sepuluh"),
        (111, "seratus sebelas"),
        (115, "seratus lima belas"),
        (250, "dua ratus lima puluh"),
        (999, "sembilan ratus sembilan puluh sembilan"),
        (1000, "seribu"),
        (1001, "seribu satu"),
        (1100, "seribu seratus"),
        (2000, "dua ribu"),
        (11_000, "sebelas ribu"),
        (100_000, "seratus ribu"),
        (101_000, "seratus satu ribu"),
        (1_000_000, "satu juta"),
        (1_001_000, "satu juta seribu"),
        (1_110_000, "satu juta seratus sepuluh ribu"),
        (21_500_750, "dua puluh satu juta lima ratus ribu tujuh ratus lima puluh"),
        (1_000_000_000, "satu miliar"),
        (1_000_000_001, "satu miliar satu"),
        (3_000_000_001_000, "tiga triliun seribu"),
        (
            MAX_AMOUNT,
            "sembilan ratus sembilan puluh sembilan triliun sembilan ratus sembilan puluh "
            "sembilan miliar sembilan ratus sembilan puluh sembilan juta sembilan ratus "
            "sembilan puluh sembilan ribu sembilan ratus sembilan puluh sembilan",
        ),
        (-5, "minus lima"),
        (-1000, "minus seribu"),
    ],
)
def test_terbilang_int(n, words):
    assert terbilang_int(n) == words


def test_terbilang_int_limits():
    with pytest.raises(ValueError, match="too large"):
        terbilang_int(MAX_AMOUNT + 1)
    with pytest.raises(TypeError):
        terbilang_int(True)
    with pytest.raises(TypeError):
        terbilang_int(5.0)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "words"),
    [
        ("3.14", "tiga koma satu empat"),
        ("3.05", "tiga koma nol lima"),
        ("2.50", "dua koma lima"),
        ("-0.5", "minus nol koma lima"),
        (0.1, "nol koma satu"),
        (Decimal("1E+3"), "seribu"),
        ("1e-7", "nol koma nol nol nol nol nol nol satu"),
        ("-0", "nol"),
        (12, "dua belas"),
    ],
)
def test_terbilang_decimals(value, words):
    assert terbilang(value) == words


@pytest.mark.parametrize(
    ("amount", "words"),
    [
        (0, "nol rupiah"),
        ("1250000.50", "satu juta dua ratus lima puluh ribu rupiah lima puluh sen"),
        (-5000, "minus lima ribu rupiah"),
        ("0.01", "nol rupiah satu sen"),
        ("0.005", "nol rupiah satu sen"),  # half up to the sen
        ("-0.004", "nol rupiah"),
        (1000.1, "seribu rupiah sepuluh sen"),
    ],
)
def test_terbilang_rupiah(amount, words):
    assert terbilang_rupiah(amount) == words


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-inf", True, "lots", "1.250.000", "", " "])
def test_bad_amounts_are_value_errors(bad):
    with pytest.raises(ValueError):
        to_decimal(bad)
    with pytest.raises(ValueError):
        terbilang_rupiah(bad)


@pytest.mark.parametrize("huge", ["1e30", "-1e30", "1e999999999", Decimal("9" * 40)])
def test_amounts_too_large_to_write_are_value_errors(huge):
    # not decimal.InvalidOperation or Overflow, which callers don't expect
    with pytest.raises(ValueError, match="too large"):
        terbilang(huge)
    with pytest.raises(ValueError, match="too large"):
        terbilang_rupiah(huge)
    with pytest.raises(ValueError, match="too large"):
        format_rupiah(huge)
    assert terbilang(Decimal(MAX_AMOUNT) + Decimal("0.5")).endswith("sembilan koma lima")


def test_format_rupiah():
    assert format_rupiah(0) == "Rp 0"
    assert format_rupiah(1_110_000) == "Rp 1.110.000"
    assert format_rupiah(Decimal("1250.5")) == "Rp 1.250,50"
    assert format_rupiah("999.999") == "Rp 1.000"
    assert format_rupiah(-750) == "-Rp 750"


def test_module_examples():
    import doctest

    import rb_magpie.rupiah

    assert doctest.testmod(rb_magpie.rupiah).failed == 0
