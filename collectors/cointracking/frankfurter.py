"""Frankfurter ECB-rate client for FX coverage in coin_prices.

Frankfurter (https://api.frankfurter.app/) wraps the European
Central Bank's daily reference rates with a clean REST surface.
Free, no API key, no signup, no rate-limit announced (in practice
a single call per fiat × held-range chunk is all the collector needs).

Used to fill the FX coverage gap for non-USD fiat cash balances
(e.g. EUR). For those instruments, `price_usd` is
populated with the ECB closing reference rate for that day —
inserted into the same `coin_prices` table the crypto path uses,
under `source='frankfurter'`.

ECB publishes weekday-only rates; the client forward-fills across
weekends and ECB holidays (typical FX convention: the last
business day's close applies through the next non-business day),
so the returned series covers every calendar day. The carry ends
CARRY_MAX_DAYS after a rate: a currency the ECB stops publishing
gets no rate from then on.

The public-interface signatures (`FrankfurterClient`,
`fetch_fiat_to_usd`) mirror the shape of the crypto clients so
prices.py can call both with the same ergonomics.
"""
from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Any

import requests

log = logging.getLogger("cointracking.frankfurter")

BASE_URL = "https://api.frankfurter.app"
USER_AGENT = "wealthdb-cointracking/0.1"
RATE_LIMIT_DELAY_S = 0.2  # Conservative; service has no published cap.

PROVIDER = "frankfurter"

# How many days a published rate is carried forward: longer than any
# run of weekend and holidays, and the lead-in a query starts with.
CARRY_MAX_DAYS = 10

# The fiat tickers this client converts. binance.py excludes the
# same set, plus the fiats without a rate here, from its lookup;
# frankfurter is the destination for them. USD is trivially 1.0 and is
# excluded here, so it costs no API call. RUB has rates up to March 2022,
# when the ECB suspended it.
SUPPORTED_FIATS: set[str] = {
    "EUR", "CHF", "GBP", "JPY", "AUD", "CAD", "NZD",
    "SEK", "NOK", "DKK", "PLN", "CZK", "HUF",
    "INR", "CNY", "KRW", "SGD", "HKD", "MXN",
    "BRL", "ZAR", "TRY", "ILS", "THB", "RUB",
}


class FrankfurterClient:
    """Polite synchronous client. No auth, very light rate-limiter."""

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        })
        self._last_call_at = 0.0

    def _request(self, path: str, params: dict | None = None) -> Any:
        wait = (self._last_call_at + RATE_LIMIT_DELAY_S) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        r = self.session.get(BASE_URL + path, params=params, timeout=60)
        self._last_call_at = time.monotonic()
        r.raise_for_status()
        return r.json()

    def fetch_fiat_to_usd(
        self, fiat: str, from_date: date, to_date: date,
    ) -> list[tuple[date, float]]:
        """Daily `<fiat>` → USD rates for [from_date, to_date].
        Returns [(as_of_date, usd_per_one_fiat), …] ascending,
        forward-filled across weekends / ECB holidays so every
        calendar day in the range carries a rate, up to CARRY_MAX_DAYS
        after a published one."""
        fiat_u = fiat.upper()
        if fiat_u == "USD":
            # Trivial: 1 USD = 1 USD. Synthesize the full day range.
            return [
                (from_date + timedelta(days=i), 1.0)
                for i in range((to_date - from_date).days + 1)
            ]
        if fiat_u not in SUPPORTED_FIATS:
            log.warning("fiat %s not in Frankfurter supported set; "
                        "skipping", fiat)
            return []

        # Frankfurter uses /YYYY-MM-DD..YYYY-MM-DD?from=<base>&to=USD.
        # The result rate is "USD per 1 base" — exactly the
        # price_usd of one unit of the base fiat.
        #
        # The query starts early, so a published rate exists to
        # forward-fill from when the requested from_date is itself
        # a weekend / ECB holiday.
        padded_from = from_date - timedelta(days=CARRY_MAX_DAYS)
        data = self._request(
            f"/{padded_from.isoformat()}..{to_date.isoformat()}",
            {"from": fiat_u, "to": "USD"},
        )
        rates = data.get("rates", {})
        # Build the published-rate map first.
        published: dict[date, float] = {}
        for day_str, m in rates.items():
            day = date.fromisoformat(day_str)
            usd_rate = m.get("USD")
            if usd_rate is None:
                continue
            published[day] = float(usd_rate)
        if not published:
            return []

        # Forward-fill across the FULL requested range: walk day by
        # day, carrying the last-known rate through weekends / ECB
        # holidays. Standard FX convention — Friday's close applies
        # through the weekend and stays in force until Monday
        # publishes the next rate.
        carry = timedelta(days=CARRY_MAX_DAYS)
        last_day = max(published)
        if to_date - last_day > carry:
            log.warning("%s: the last published rate is of %s; days more "
                        "than %d days after it get none", fiat_u, last_day,
                        CARRY_MAX_DAYS)
        result: list[tuple[date, float]] = []
        rate_day: date | None = None
        cur = padded_from
        while cur <= to_date:
            if cur in published:
                rate_day = cur
            if (rate_day is not None and cur >= from_date
                    and cur - rate_day <= carry):
                result.append((cur, published[rate_day]))
            cur += timedelta(days=1)
        return result
