"""Shared price-check runner used by both the daily job and the live web server.

Checks run in parallel because each item needs 1-2 network requests and a
sequential run would take minutes. Each worker creates its own checker
instances (requests.Session is not shared across threads).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

import config
from checkers import (
    AmazonChecker,
    BlinkitChecker,
    FlipkartChecker,
    FlipkartMinutesChecker,
    InstamartChecker,
)
from checkers.base import CheckResult


def choose_best(results: list[CheckResult]) -> CheckResult | None:
    candidates = [r for r in results if r.final_price is not None]
    if not candidates:
        return None

    def rank(r: CheckResult) -> int:
        if r.source == "live":
            return 0
        if r.available is False:
            return 2  # no buyable offer: only use if nothing else exists
        return 1

    # Prefer a live price, then an available historical fallback, then a
    # no-offer fallback; among equals prefer the lowest price.
    return min(candidates, key=lambda r: (rank(r), r.final_price))


def check_item(item: dict) -> dict:
    a = item.get("amazon") or {}
    f = item.get("flipkart") or {}
    checkers = []
    # Only check platforms the item actually exists on (some items are
    # Amazon-only or Flipkart-only in the watchlist).
    if a.get("asin") or a.get("avg_price_inr") is not None:
        checkers.append(AmazonChecker())
    if f.get("product_url"):
        is_minutes = f.get("platform") == "flipkart_minutes" or "hyperlocal" in f["product_url"].lower()
        checkers.append(FlipkartMinutesChecker() if is_minutes else FlipkartChecker())
    # Blinkit and Instamart have no purchase history in the watchlist; their
    # products are matched from the live catalogue for every item.
    if getattr(config, "BLINKIT_ENABLED", True):
        checkers.append(BlinkitChecker())
    if getattr(config, "INSTAMART_ENABLED", True):
        checkers.append(InstamartChecker())

    results: list[CheckResult] = []
    errors: list[str] = []
    for checker in checkers:
        try:
            results.append(checker.check(item))
        except Exception as exc:  # a broken checker must not stop the run
            errors.append(f"{checker.platform} check failed for {item.get('name','')}: {exc}")
            results.append(CheckResult(platform=checker.platform, note="checker error", error=str(exc)))
    return {"item": item, "results": results, "best": choose_best(results), "errors": errors}


def check_items(items: list[dict], max_workers: int = 8, progress_cb=None) -> tuple[list[dict], list[str]]:
    """Check items in parallel, preserving input order. Returns (results, errors)."""
    if not items:
        return [], []
    ordered: list[dict | None] = [None] * len(items)
    errors: list[str] = []
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(items)))) as ex:
        futures = {ex.submit(check_item, item): idx for idx, item in enumerate(items)}
        for fut in as_completed(futures):
            idx = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:
                item = items[idx]
                res = {
                    "item": item,
                    "results": [],
                    "best": None,
                    "errors": [f"unexpected error for {item.get('name','')}: {exc}"],
                }
            ordered[idx] = res
            errors.extend(res.get("errors", []))
            done += 1
            if progress_cb:
                try:
                    progress_cb(done, len(items))
                except Exception:
                    pass
    return [r for r in ordered if r], errors


def _include_on_page(r: CheckResult) -> bool:
    """Quick-commerce platforms only appear with a confident live price.

    Amazon/Flipkart keep historical/out-of-stock cards with their product link;
    Blinkit/Instamart have no purchase history, so a link without a price would
    render as an empty/historical option on the page and is omitted instead.
    """
    if r.platform in ("blinkit", "instamart"):
        return r.final_price is not None
    return r.final_price is not None or bool(r.link_url)


def clear_live_caches() -> None:
    """Drop cached live prices for quick-commerce platforms (forced refresh)."""
    try:
        import blinkit_fetcher
        blinkit_fetcher.clear_cache()
    except Exception:
        pass
    try:
        import instamart_catalog as im_catalog
        im_catalog.clear_pdp_cache()
    except Exception:
        pass


def build_payload(output: list[dict], pincode: str, city: str, errors: list[str] | None = None) -> dict:
    """Build the JSON payload consumed by the shopping page / API."""
    return {
        "date": date.today().isoformat(),
        "pincode": pincode,
        "city": city,
        "items": [
            {
                "key": e["item"].get("key", ""),
                "name": e["item"].get("name", ""),
                "buy_count": e["item"].get("total_buy_count_12m", 0),
                "best": {
                    "platform": e["best"].platform if e["best"] else None,
                    "price": e["best"].final_price if e["best"] else None,
                    "source": e["best"].source if e["best"] else None,
                },
                "platforms": [
                    {
                        "platform": r.platform,
                        "price": r.final_price,
                        "source": r.source,
                        "available": r.available,
                        "live_price": r.live_price,
                        "historical_price": r.historical_price,
                        "link_url": r.link_url,
                        "link_label": r.link_label,
                        "product_url": r.product_url,
                        "note": r.note,
                    }
                    for r in e["results"]
                    if _include_on_page(r)
                ],
            }
            for e in output
        ],
        "errors": errors or [],
    }
