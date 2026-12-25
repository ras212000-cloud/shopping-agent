"""Flipkart Minutes checker.

Minutes items are hyperlocal: price and availability depend on a logged-in
session and delivery pincode (122011). The inherited FlipkartChecker sets the
delivery pincode on a session per worker thread (no login needed) and reads the
embedded buy-box state of the exact listing (lid) URL. On GitHub Actions there
is no such login, so live checks are attempted without login and otherwise
degrade to the historical Minutes price from the order export. The product
link includes marketplace=HYPERLOCAL, which opens the item in Minutes when the
user is logged in.
"""
from __future__ import annotations

import config
from .base import CheckResult
from .flipkart import FlipkartChecker


class FlipkartMinutesChecker(FlipkartChecker):
    platform = "flipkart_minutes"

    def check(self, item: dict) -> CheckResult:
        f = item.get("flipkart") or {}
        res = CheckResult(
            platform=self.platform,
            product_url=f.get("product_url") or "",
            link_url=f.get("product_url") or "",
            link_label="Open in Minutes",
            historical_price=f.get("avg_price_inr"),
        )

        # Only attempt a live check when this item is actually a Minutes item.
        platforms = f.get("platforms") or []
        is_minutes = (
            f.get("platform") == self.platform
            or self.platform in platforms
            or "hyperlocal" in (f.get("product_url") or "").lower()
        )
        if is_minutes and res.product_url:
            price, note, available, _ = self._lookup(res.product_url)
            if price is not None and not self._live_price_plausible(price, res.historical_price):
                res.note = (
                    f"Live price Rs {price:.0f} looked anomalous vs your average; showing historical avg"
                )
                available = None
                price = None
            elif price is None:
                res.available = available
                res.note = note
            if price is not None:
                res.set_live(price)
                res.available = True
                res.note = (
                    f"Live price for pincode {config.PINCODE} "
                    "(in stock & deliverable; no login)"
                )
                return res

        if not res.note:
            res.note = (
                "Minutes needs a logged-in session + pincode; showing historical price. "
                "Open the link while logged in to see today's price."
            )
        return res
