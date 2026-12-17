import pytest

from rb_magpie.tax import calculate_ppn, check_npwp, nik_problem


def test_ppn_on_the_eleven_twelfths_base():
    r = calculate_ppn(1_000_000)
    assert (r["tax_base"], r["ppn"], r["total"]) == ("916667", "110000", "1110000")
    assert r["total_in_words"] == "satu juta seratus sepuluh ribu rupiah"
    assert "PMK 131/2024" in r["tax_base_rule"]
    assert r["note"] is None


def test_ppn_examples():
    r = calculate_ppn(7_500_000)
    assert (r["tax_base"], r["ppn"], r["total"]) == ("6875000", "825000", "8325000")
    assert r["total_formatted"] == "Rp 8.325.000"


def test_ppn_full_rate_and_none():
    full = calculate_ppn(1_000_000, "ppn_full")
    assert (full["tax_base"], full["ppn"]) == ("1000000", "120000")
    none = calculate_ppn(1_000_000, "none")
    assert (none["ppn"], none["total"]) == ("0", "1000000")
    assert calculate_ppn(1_110_000, "none", includes_tax=True)["price"] == "1110000"


def test_ppn_with_sen():
    r = calculate_ppn("100.5", "none")
    assert r["total"] == "100.50"
    assert r["total_in_words"] == "seratus rupiah lima puluh sen"
    assert calculate_ppn(0)["total"] == "0"


@pytest.mark.parametrize("price", [1, 99, 12_345, 1_000_000, 7_500_000, 33_333_333])
@pytest.mark.parametrize("mode", ["ppn", "ppn_full"])
def test_inclusive_totals_split_back_to_the_same_price(price, mode):
    total = calculate_ppn(price, mode)["total"]
    back = calculate_ppn(total, mode, includes_tax=True)
    assert back["price"] == str(price)
    assert back["total"] == total
    assert back["note"] is None


def test_unreachable_inclusive_total_picks_the_closest():
    # 95 -> 106 and 96 -> 108 under ppn_full: 107 can't be produced by rounding.
    r = calculate_ppn(107, "ppn_full", includes_tax=True)
    assert r["price"] == "95"  # tie between 106 and 108: the lower one
    assert r["total"] == "106"
    assert "closest total is Rp 106" in r["note"]
    # every unreachable total in a range is within a rupiah of what was asked
    for t in range(100, 2000):
        r = calculate_ppn(t, "ppn_full", includes_tax=True)
        assert abs(int(r["total"]) - t) <= 1


def test_ppn_rejects_bad_input():
    with pytest.raises(ValueError, match="negative"):
        calculate_ppn(-1)
    with pytest.raises(ValueError, match="mode"):
        calculate_ppn(1, "vat")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        calculate_ppn("NaN")
    with pytest.raises(ValueError):
        calculate_ppn(True)
    for huge in ("1e30", "1e999999999"):
        with pytest.raises(ValueError, match="too large"):
            calculate_ppn(huge)
        with pytest.raises(ValueError, match="too large"):
            calculate_ppn(huge, "ppn_full", includes_tax=True)


def test_npwp_15_digits():
    old = check_npwp("01.234.567.8-901.000")
    assert old["valid_format"]
    assert old["kind"] == "npwp15"
    assert old["npwp16"] == "0012345678901000"
    assert old["branch_code"] == "000"
    assert "NIK" in old["explanation"]  # resident individuals don't get 0 + 15 digits

    branch = check_npwp("01.234.567.8-901.001")
    assert branch["valid_format"]
    assert branch["npwp16"] is None  # no 16-digit NPWP of its own: branches get a NITKU
    assert branch["branch_code"] == "001"
    assert "NITKU" in branch["explanation"]


def test_npwp_16_digits_and_nik():
    new = check_npwp("0012345678901000")
    assert new["kind"] == "npwp16"
    assert new["npwp15_formatted"] == "01.234.567.8-901.000"

    nik = check_npwp("3171 0123 0590 0001")
    assert nik["kind"] == "nik"
    assert nik["valid_format"]
    assert nik["npwp16"] == "3171012305900001"
    assert nik["npwp15_formatted"] is None

    woman = check_npwp("3171016305900001")  # day 63 = 23rd, for a woman
    assert woman["kind"] == "nik"


@pytest.mark.parametrize(
    ("digits", "problem"),
    [
        ("1234567890123456", "day of birth"),
        ("3171012313900001", "month of birth"),
        ("0571012305900001", "province code"),
        ("3171012305900000", "serial"),
        ("317101230590000", "16 digits"),
    ],
)
def test_implausible_niks(digits, problem):
    assert problem in (nik_problem(digits) or "")
    if len(digits) == 16 and not digits.startswith("0"):
        result = check_npwp(digits)
        assert not result["valid_format"]
        assert problem in result["explanation"]


def test_nitku():
    nitku = check_npwp("0012345678901000000001")
    assert nitku["kind"] == "nitku"
    assert nitku["npwp16"] == "0012345678901000"
    assert nitku["branch_code"] == "000001"
    head = check_npwp("3171012305900001000000")
    assert head["kind"] == "nitku"
    assert "head office" in head["explanation"]
    bad = check_npwp("1234567890123456000000")
    assert not bad["valid_format"]
    assert "first 16" in bad["explanation"]


@pytest.mark.parametrize(
    ("value", "message"),
    [("12345", "5 digits"), ("01.234.ABC", "only digits"), ("", "No digits"), ("- .", "No digits")],
)
def test_npwp_rejects(value, message):
    result = check_npwp(value)
    assert not result["valid_format"]
    assert message in result["explanation"]
