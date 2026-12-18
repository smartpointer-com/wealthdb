"""Synthetic ids and dates the erstebank_at tests share. Zero-padded
placeholders only, never a real value."""
from __future__ import annotations

from datetime import date, datetime, timezone

ACCOUNT = "ACCT0000000000A1"
# Its checking-roster row, with the IBAN the load keys it by.
ACCOUNT_ROW = {"id": ACCOUNT, "type": "CURRENT",
               "accountno": {"iban": "ATkkBBBBBRRRRRRR1234"}}
CARD = "CARD0000000000C1"
SHADOW = "SHDW0000000000S1"
# A debit card: the card roster lists it, and nothing reads it.
DEBIT_CARD = {"id": "DEBIT00000000001", "type": "BANK_CARD"}


def noon_ms(day: date) -> int:
    """Noon UTC of `day` in epoch ms: the same calendar day in Vienna."""
    return int(datetime(day.year, day.month, day.day, 12,
                        tzinfo=timezone.utc).timestamp() * 1000)
