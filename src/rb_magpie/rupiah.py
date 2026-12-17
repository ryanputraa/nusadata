"""Numbers and rupiah amounts in Indonesian words (terbilang), and rupiah formatting.

>>> terbilang(1_250_000)
'satu juta dua ratus lima puluh ribu'
>>> terbilang("3.05")
'tiga koma nol lima'
>>> terbilang_rupiah("1250000.50")
'satu juta dua ratus lima puluh ribu rupiah lima puluh sen'
>>> format_rupiah(1250000.5)
'Rp 1.250.000,50'

Pure functions with no network access.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

Amount = Decimal | int | float | str

_UNITS = (
    "",
    "satu",
    "dua",
    "tiga",
    "empat",
    "lima",
    "enam",
    "tujuh",
    "delapan",
    "sembilan",
    "sepuluh",
    "sebelas",
)
_DIGITS = ("nol", *_UNITS[1:10])
_SCALES = ((10**12, "triliun"), (10**9, "miliar"), (10**6, "juta"), (10**3, "ribu"))
#: The largest whole number written in words: just under 1,000 triliun (10^15).
MAX_AMOUNT = 10**15 - 1
_TOO_LARGE = "number is too large (the limit is just under 1.000 triliun)"
_CENT = Decimal("0.01")


def to_decimal(value: Amount) -> Decimal:
    """Read an amount as a finite Decimal.

    Accepts ints, Decimals, floats (via their shortest repr, so ``0.1`` is ``0.1``) and
    plain numeric strings such as ``"1250000.50"``. Rejects booleans, NaN, infinities and
    locale-formatted text such as ``"1.250.000"`` (ambiguous between thousands and
    decimals), raising ``ValueError``.
    """
    if isinstance(value, bool):
        raise ValueError("expected an amount, got a boolean")
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError(f"not a number: {value!r}") from None
    if not number.is_finite():
        raise ValueError(f"not a finite number: {value!r}")
    return number


def _below_thousand(n: int) -> str:
    if n < 12:
        return _UNITS[n]
    if n < 20:
        return f"{_UNITS[n - 10]} belas"
    if n < 100:
        tens, rest = divmod(n, 10)
        return f"{_UNITS[tens]} puluh" + (f" {_UNITS[rest]}" if rest else "")
    hundreds, rest = divmod(n, 100)
    head = "seratus" if hundreds == 1 else f"{_UNITS[hundreds]} ratus"
    return head + (f" {_below_thousand(rest)}" if rest else "")


def terbilang_int(n: int) -> str:
    """A whole number in Indonesian words: ``1001`` -> ``"seribu satu"``.

    Handles zero (``"nol"``), negatives (``"minus ..."``) and magnitudes up to
    :data:`MAX_AMOUNT` (``ribu``, ``juta``, ``miliar``, ``triliun``).
    """
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError(f"expected an int, got {type(n).__name__}")
    if n < 0:
        return "minus " + terbilang_int(-n)
    if n == 0:
        return "nol"
    if n > MAX_AMOUNT:
        raise ValueError(_TOO_LARGE)
    words: list[str] = []
    for value, name in _SCALES:
        count, n = divmod(n, value)
        if count:
            # 1,000 is "seribu", not "satu ribu"; 1,000,000 stays "satu juta".
            words.append(
                "seribu" if count == 1 and name == "ribu" else f"{_below_thousand(count)} {name}"
            )
    if n:
        words.append(_below_thousand(n))
    return " ".join(words)


def terbilang(value: Amount) -> str:
    """Any number in words; decimals are read digit by digit after ``koma``.

    ``"3.14"`` -> ``"tiga koma satu empat"``, ``"-0.5"`` -> ``"minus nol koma lima"``.
    Trailing zeros after the decimal point are not read (``"2.50"`` is ``"dua koma lima"``).
    """
    number = to_decimal(value)
    if number.copy_abs() >= MAX_AMOUNT + 1:  # before abs() and int(), which can overflow
        raise ValueError(_TOO_LARGE)
    sign = "minus " if number < 0 else ""
    number = abs(number)
    whole = int(number)
    text = sign + terbilang_int(whole)
    fraction = format(number - whole, "f").partition(".")[2].rstrip("0")
    if fraction:
        text += " koma " + " ".join(_DIGITS[int(d)] for d in fraction)
    return text


def _to_sen(amount: Amount) -> Decimal:
    """An amount rounded to the sen, half up; ``ValueError`` when it has too many digits."""
    try:
        return to_decimal(amount).quantize(_CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValueError(f"amount is too large: {amount!r}") from None


def terbilang_rupiah(amount: Amount) -> str:
    """A rupiah amount in words, rounded to the sen (half up), as written on receipts.

    ``1250000.5`` -> ``"satu juta dua ratus lima puluh ribu rupiah lima puluh sen"``.
    """
    value = _to_sen(amount)
    negative = value < 0
    value = abs(value)
    whole = int(value)
    sen = int((value - whole) * 100)
    text = f"{terbilang_int(whole)} rupiah"
    if sen:
        text += f" {terbilang_int(sen)} sen"
    return ("minus " if negative else "") + text


def format_rupiah(amount: Amount) -> str:
    """``1250000.5`` -> ``"Rp 1.250.000,50"``: dots group thousands, a comma marks sen.

    Sen are shown only when the amount has them. Rounds to the sen, half up.
    """
    value = _to_sen(amount)
    whole = int(abs(value))
    cents = int((abs(value) - whole) * 100)
    text = f"{whole:,}".replace(",", ".")
    if cents:
        text += f",{cents:02d}"
    return ("-" if value < 0 else "") + "Rp " + text
