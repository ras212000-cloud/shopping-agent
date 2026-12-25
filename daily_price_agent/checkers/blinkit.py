"""Blinkit price checker via catalogue search.

Blinkit has no purchase history in the watchlist, so the product is found by
searching the Blinkit catalogue (through a headless browser, see
blinkit_fetcher.py) and matching the result cards to the watchlist item name
and pack size (checkers/matching.py). Prices are live for the configured
Sector 56 location (config.LAT/LON). If no confident match is found, or the
browser/search is unavailable, the result has no price and no link so the page
omits Blinkit for that item. Items where every good match is out of stock keep
the product link but no price.

An optional ``item["blinkit"]`` dict in the watchlist takes precedence:
``{"product_url": ..., "price": 31, "query": ...}`` or ``{"product_id": ...}``.
"""
from __future__ import annotations

import re
from typing import Optional

import config
import blinkit_fetcher
from .base import BaseChecker, CheckResult, history_from_item
from .matching import (
    Candidate,
    MatchSpec,
    Size,
    evaluate_candidates,
    query_for_search,
)


def _sizes_from_card(card: dict) -> list[Size]:
    out: list[Size] = []
    for s in card.get("sizes") or []:
        try:
            out.append(Size(base=float(s["base"]), kind=str(s["kind"]),
                             packs=int(s.get("packs") or 1), text=str(s.get("text") or "")))
        except (KeyError, TypeError, ValueError):
            continue
    return out


class BlinkitChecker(BaseChecker):
    platform = "blinkit"

    def check(self, item: dict) -> CheckResult:
        explicit = item.get("blinkit") or {}
        if not isinstance(explicit, dict):
            explicit = {}
        name = item.get("name", "")
        res = CheckResult(platform=self.platform)
        hist = history_from_item(item)

        # -- explicit watchlist entry (takes precedence) --------------------
        exp_url = str(explicit.get("product_url") or explicit.get("url") or "").strip()
        exp_pid = str(explicit.get("product_id") or "").strip()
        if not exp_pid and exp_url:
            m = re.search(r"/prid/(\d+)", exp_url) or re.search(r"product_id=(\d+)", exp_url)
            if m:
                exp_pid = m.group(1)
        exp_price = explicit.get("price", explicit.get("avg_price_inr"))
        if exp_url and exp_price is not None:
            try:
                price = float(exp_price)
            except (TypeError, ValueError):
                price = None
            if price is not None and 1 <= price <= 100_000:
                res.product_url = exp_url
                res.link_url = exp_url
                res.link_label = "Open in Blinkit"
                res.historical_price = price
                res.available = True
                res.note = "Explicit Blinkit price from watchlist"
                return res

        if not getattr(config, "BLINKIT_ENABLED", True):
            res.note = "Blinkit checks disabled"
            return res

        spec = MatchSpec.from_name(name)
        if not spec.tokens:
            res.note = "No Blinkit match (empty item name)"
            return res

        queries: list[str] = []
        q0 = str(explicit.get("query") or query_for_search(name)).strip()
        if q0:
            queries.append(q0)
        if len(spec.tokens) > 2:
            q1 = " ".join(spec.tokens[:2])
            if q1 and q1 != q0:
                queries.append(q1)

        any_search_ok = False
        fallback: Optional[Candidate] = None

        for query in queries:
            cards = blinkit_fetcher.search_cards(query)
            if cards is None:
                continue
            any_search_ok = True

            candidates: list[Candidate] = []
            for card in cards:
                price = card.get("price")
                if price is not None and hist is not None and not self.plausible_price(float(price), hist):
                    continue
                # Match on the product name + pack size, not the Blinkit brand
                # field: cards often prepend a private label ("Freshbury",
                # "Green Earth") that the watchlist name does not mention and
                # that would unfairly lower the precision score.
                cname = str(card.get("name") or "").strip()
                variant = str(card.get("variant") or "").strip()
                text = " ".join(
                    x for x in (cname, "" if variant and variant.lower() in cname.lower() else variant) if x
                ) or str(card.get("text") or "")
                candidates.append(Candidate(
                    text=text,
                    sizes=_sizes_from_card(card),
                    price=price,
                    in_stock=bool(card.get("in_stock")),
                    order=int(card.get("order") or 0),
                    payload=card,
                ))

            pick: Optional[Candidate] = None
            forced = False
            if exp_pid:
                matches = [c for c in candidates if str(c.payload.get("product_id") or "") == exp_pid]
                if matches:
                    ready = [c for c in matches if c.in_stock and c.price is not None]
                    if ready:
                        pick = ready[0]
                        forced = True
                    elif fallback is None:
                        fallback = matches[0]

            if pick is None:
                ranked = evaluate_candidates(spec, candidates, hist)
                in_stock = [c for c in ranked if c.in_stock and c.price is not None]
                if in_stock:
                    pick = in_stock[0]
                elif ranked and fallback is None:
                    fallback = ranked[0]

            if pick is not None:
                return self._result_from_candidate(res, pick, exp_url, exp_pid, forced)

        if fallback is not None:
            card = fallback.payload
            url = exp_url if (exp_url and exp_pid and str(card.get("product_id")) == exp_pid) else str(card.get("url") or "")
            res.product_url = url
            res.link_url = url
            res.link_label = "Open in Blinkit"
            res.available = False
            res.note = "Out of stock on Blinkit at this location"
            return res

        res.note = "No confident Blinkit match" if any_search_ok else "Blinkit search unavailable"
        return res

    @staticmethod
    def _result_from_candidate(res: CheckResult, cand: Candidate, exp_url: str,
                               exp_pid: str, forced: bool) -> CheckResult:
        card = cand.payload
        url = str(card.get("url") or "")
        if exp_url and exp_pid and str(card.get("product_id") or "") == exp_pid:
            url = exp_url
        res.product_url = url
        res.link_url = url
        res.link_label = "Open in Blinkit"
        res.available = True
        if cand.price is not None:
            res.set_live(float(cand.price))
        variant = str(card.get("variant") or "").strip()
        res.note = "Live price on Blinkit" + (f" ({variant})" if variant else "")
        if forced:
            res.note = "Matched explicit Blinkit product; " + res.note.lower()
        return res
