"""PPN (Indonesian VAT) arithmetic and NPWP (tax number) format checks.

Pure functions with no network access. They are calculators, not tax advice.

PPN
---
UU No. 7 Tahun 2021 (Harmonisasi Peraturan Perpajakan, "UU HPP") set the PPN rate at 12%
from 1 January 2025. PMK No. 131 Tahun 2024 then set how it applies from that date:

* most goods and services: 12% of a tax base (DPP "nilai lain") of 11/12 of the price,
  which works out at 11% of the price (mode ``"ppn"``);
* goods also subject to PPnBM (the luxury-goods sales tax): 12% of the full price
  (mode ``"ppn_full"``). PMK 131/2024 gave these goods a transition period in January
  2025, when the 11/12 base still applied; ``"ppn_full"`` is the rule from February.

Some goods and services have their own special bases under other regulations; those are
not modelled here. The tax base and the PPN are rounded to whole rupiah, half up; an
invoicing system may round differently.

NPWP
----
Since the move to 16-digit NPWPs (PMK 112/PMK.03/2022), a resident individual's NPWP is
their 16-digit NIK, and other taxpayers (companies, government bodies, non-residents)
use ``0`` followed by their old 15 digits. A place of business has a 22-digit NITKU:
the 16-digit NPWP plus a 6-digit code. Only the format can be checked offline; whether a
number is registered can only be confirmed with DJP.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from ._typing import TypedDict
from .rupiah import MAX_AMOUNT, Amount, format_rupiah, terbilang_rupiah, to_decimal

TaxMode = Literal["ppn", "ppn_full", "none"]
PPN_RATE = Decimal("0.12")
OTHER_VALUE_BASE = Decimal(11) / Decimal(12)

RULES: dict[str, str] = {
    "ppn": "PPN 12% of a tax base (DPP nilai lain) of 11/12 of the price under PMK 131/2024, "
    "i.e. 11% of the price. The rule for most goods and services since 1 January 2025.",
    "ppn_full": "PPN 12% of the full price: goods also subject to PPnBM (luxury goods) under "
    "PMK 131/2024, from 1 February 2025.",
    "none": "No PPN: the seller is not a PKP (registered for VAT), or the supply is exempt "
    "or not taxable.",
}


class PpnResult(TypedDict):
    mode: str
    price: str
    tax_base: str
    tax_base_rule: str
    ppn: str
    total: str
    total_formatted: str
    total_in_words: str
    note: str | None


def _plain(d: Decimal) -> str:
    """``Decimal("7500000.0")`` -> ``"7500000"``; amounts with sen keep two places."""
    if d == d.to_integral_value():
        return str(d.quantize(Decimal(1)))
    return str(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _whole(d: Decimal) -> Decimal:
    return d.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def _forward(price: Decimal, mode: TaxMode) -> tuple[Decimal, Decimal]:
    """``(tax base, PPN)`` for a price before tax."""
    if mode == "none":
        return price, Decimal(0)
    base = _whole(price * OTHER_VALUE_BASE) if mode == "ppn" else _whole(price)
    return base, _whole(base * PPN_RATE)


def calculate_ppn(
    amount: Amount, mode: TaxMode = "ppn", *, includes_tax: bool = False
) -> PpnResult:
    """Work out PPN on a price, or split a tax-inclusive total back into its parts.

    Amounts are in rupiah; results are strings so no precision is lost in JSON.

    With ``includes_tax=True`` the amount is treated as the final price including PPN and
    the whole-rupiah price behind it is found. Because of rounding, some totals can't be
    produced by any whole-rupiah price; then the closest one is used (the lower one on a
    tie) and ``note`` says so.
    """
    if mode not in RULES:
        raise ValueError("mode must be one of: ppn, ppn_full, none")
    value = to_decimal(amount)
    if value < 0:
        raise ValueError("amount can't be negative")
    if value > MAX_AMOUNT:  # the total must still fit in words
        raise ValueError(f"amount is too large; the limit is {format_rupiah(MAX_AMOUNT)}")
    note = None
    price = value
    if includes_tax and mode != "none":
        effective = PPN_RATE * (OTHER_VALUE_BASE if mode == "ppn" else 1)
        guess = _whole(value / (1 + effective))
        candidates = [guess + d for d in range(-3, 4) if guess + d >= 0]

        def miss(candidate: Decimal) -> tuple[Decimal, Decimal]:
            return abs(candidate + _forward(candidate, mode)[1] - value), candidate

        price = min(candidates, key=miss)
        reached = price + _forward(price, mode)[1]
        if reached != value:
            note = (
                f"No whole-rupiah price gives exactly {format_rupiah(value)} after rounding; "
                f"the closest total is {format_rupiah(reached)}."
            )
    base, tax = _forward(price, mode)
    total = price + tax
    return {
        "mode": mode,
        "price": _plain(price),
        "tax_base": _plain(base),
        "tax_base_rule": RULES[mode],
        "ppn": _plain(tax),
        "total": _plain(total),
        "total_formatted": format_rupiah(total),
        "total_in_words": terbilang_rupiah(total),
        "note": note,
    }


class NpwpResult(TypedDict):
    input: str
    valid_format: bool
    kind: Literal["npwp15", "npwp16", "nik", "nitku"] | None
    npwp16: str | None
    npwp15_formatted: str | None
    branch_code: str | None
    explanation: str


def _fmt15(d: str) -> str:
    return f"{d[0:2]}.{d[2:5]}.{d[5:8]}.{d[8]}-{d[9:12]}.{d[12:15]}"


def nik_problem(digits: str) -> str | None:
    """Why 16 digits can't be a NIK, or ``None`` if the layout is plausible.

    A NIK is a 6-digit region code (province, regency, district), the holder's birth date
    as DDMMYY (with 40 added to the day for women) and a 4-digit serial number.
    """
    if len(digits) != 16 or not digits.isdigit():
        return "a NIK has 16 digits"
    if int(digits[0:2]) < 11:
        return "a NIK starts with a province code, 11 or higher"
    day, month = int(digits[6:8]), int(digits[8:10])
    if not (1 <= day <= 31 or 41 <= day <= 71):
        return f"digits 7-8 should be the day of birth (01-31, or 41-71 for women), not {day:02d}"
    if not 1 <= month <= 12:
        return f"digits 9-10 should be the month of birth (01-12), not {month:02d}"
    if digits[12:] == "0000":
        return "the last four digits (the serial number) can't be 0000"
    return None


def _npwp(
    text: str,
    explanation: str,
    kind: Literal["npwp15", "npwp16", "nik", "nitku"] | None = None,
    npwp16: str | None = None,
    npwp15_formatted: str | None = None,
    branch_code: str | None = None,
) -> NpwpResult:
    return {
        "input": text,
        "valid_format": kind is not None,
        "kind": kind,
        "npwp16": npwp16,
        "npwp15_formatted": npwp15_formatted,
        "branch_code": branch_code,
        "explanation": explanation,
    }


def check_npwp(value: str) -> NpwpResult:
    """Check the shape of an NPWP, NIK-as-NPWP or NITKU and convert between the formats.

    Dots, dashes and spaces are ignored. This checks the format only.
    """
    text = value if isinstance(value, str) else ""
    digits = re.sub(r"[\s.\-]", "", text)
    if not digits:
        return _npwp(text, "No digits given.")
    if not digits.isdigit():
        return _npwp(text, "An NPWP has only digits, optionally with dots and a dash.")

    if len(digits) == 15:
        branch = digits[12:]
        if branch == "000":
            return _npwp(
                text,
                "Old 15-digit format. For a company, government body or non-resident the "
                "16-digit NPWP is 0 followed by these digits; a resident individual uses "
                "their NIK instead, which can't be derived from this number.",
                kind="npwp15",
                npwp16="0" + digits,
                npwp15_formatted=_fmt15(digits),
                branch_code=branch,
            )
        return _npwp(
            text,
            f"Old 15-digit format for a branch (code {branch}; 000 is the head office). "
            "In the 16-digit system a branch is identified by a NITKU under the head "
            "office's NPWP, so no 16-digit form follows from this number alone.",
            kind="npwp15",
            npwp15_formatted=_fmt15(digits),
            branch_code=branch,
        )

    if len(digits) == 16 and digits.startswith("0"):
        return _npwp(
            text,
            "16-digit NPWP for a company, government body or non-resident: "
            "0 followed by the old 15 digits.",
            kind="npwp16",
            npwp16=digits,
            npwp15_formatted=_fmt15(digits[1:]),
        )

    if len(digits) == 16:
        problem = nik_problem(digits)
        if problem:
            return _npwp(
                text, f"16 digits not starting with 0 should be a NIK used as NPWP, but {problem}."
            )
        return _npwp(
            text,
            "A resident individual's NIK, used as their NPWP. It has no old 15-digit form "
            "to derive.",
            kind="nik",
            npwp16=digits,
        )

    if len(digits) == 22:
        head, code = digits[:16], digits[16:]
        inner = check_npwp(head)
        if not inner["valid_format"]:
            return _npwp(
                text,
                "22 digits look like a NITKU, but the first 16 are not a valid NPWP: "
                + inner["explanation"],
            )
        office = " (000000 is the head office)." if code == "000000" else "."
        return _npwp(
            text,
            "22-digit NITKU: the 16-digit NPWP followed by a 6-digit place-of-business code"
            + office,
            kind="nitku",
            npwp16=head,
            npwp15_formatted=inner["npwp15_formatted"],
            branch_code=code,
        )

    return _npwp(text, f"{len(digits)} digits; an NPWP has 15 or 16 digits, and a NITKU has 22.")
