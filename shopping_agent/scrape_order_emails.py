"""
Scrape Amazon/Flipkart order emails from Gmail/Yahoo via IMAP and build a
frequent-buy watchlist.

- Reads credentials from a local .env file (never hardcode secrets).
- Scans the last N months (default 12) for order emails.
- Extracts item name, qty, price (when present), order id, product link/ASIN.
- Writes output/orders.csv and output/watchlist.json (ranked by frequency).

Usage:
  python scrape_order_emails.py
  python scrape_order_emails.py --months 6
  python scrape_order_emails.py --accounts gmail yahoo --platforms amazon flipkart

Setup:
  1. Copy .env.example to .env and fill in app passwords.
  2. For Gmail: enable IMAP and create an App Password (Google Account > Security).
  3. For Yahoo: create an App Password (Account Security > Generate app password).
"""

from __future__ import annotations

import argparse
import csv
import imaplib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from email import policy
from email.header import decode_header, make_header
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"

# IMAP hosts
HOSTS = {
    "gmail": "imap.gmail.com",
    "yahoo": "imap.mail.yahoo.com",
}

# Sender/subject hints per platform
PLATFORM_RULES = {
    "amazon": {
        "senders": [
            "auto-confirm@amazon.in",
            "shipment-tracking@amazon.in",
            "ship-confirm@amazon.in",
            "order-update@amazon.in",
            "digital-no-reply@amazon.in",
            "no-reply@amazon.in",
            "auto-confirm@amazon.com",
        ],
        "sender_contains": ["amazon."],
        "subject_contains": ["ordered:", "your amazon", "order confirmation", "shipped", "delivered", "dispatched"],
    },
    "flipkart": {
        "senders": [
            "noreply@flipkart.com",
            "no-reply@flipkart.com",
        ],
        "sender_contains": ["flipkart.com"],
        "subject_contains": ["order", "shipped", "delivered", "out for delivery", "item"],
    },
    "flipkart_minutes": {
        "senders": [
            "noreply@flipkart.com",
            "no-reply@flipkart.com",
        ],
        "sender_contains": ["flipkart.com"],
        "subject_contains": ["minutes", "order", "delivered"],
    },
}


@dataclass
class OrderItem:
    platform: str
    account: str
    order_date: str
    subject: str
    sender: str
    order_id: str
    item_name: str
    quantity: int
    price: str
    currency: str
    product_url: str
    asin: str
    source_message_id: str


class TextExtractor(HTMLParser):
    """Extract visible text and links from an HTML email."""

    SKIP_TAGS = {"script", "style", "head", "meta", "title"}

    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []  # (href, anchor_text)
        self._current_href: str | None = None
        self._anchor_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP_TAGS:
            self._skip += 1
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self._current_href = href
                self._anchor_parts = []
        if tag in {"br", "p", "div", "tr", "li", "td", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP_TAGS and self._skip:
            self._skip -= 1
        if tag == "a" and self._current_href:
            text = " ".join("".join(self._anchor_parts).split())
            self.links.append((self._current_href, text))
            self._current_href = None
            self._anchor_parts = []

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self.parts.append(data)
        if self._current_href is not None:
            self._anchor_parts.append(data)

    def get_text(self) -> str:
        text = "".join(self.parts)
        # collapse whitespace but keep newlines
        lines = [" ".join(line.split()) for line in text.splitlines()]
        # drop empties but preserve paragraph breaks
        out: list[str] = []
        for line in lines:
            if line:
                out.append(line)
            elif out and out[-1] != "":
                out.append("")
        return "\n".join(out).strip()


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def decode_mime(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def get_body(msg) -> tuple[str, str]:
    """Return (text, html)."""
    text_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if "attachment" in disp.lower():
                continue
            try:
                payload = part.get_content()
            except Exception:
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    charset = part.get_content_charset() or "utf-8"
                    payload = payload.decode(charset, errors="replace")
            if not isinstance(payload, str):
                continue
            if ctype == "text/plain":
                text_parts.append(payload)
            elif ctype == "text/html":
                html_parts.append(payload)
    else:
        ctype = msg.get_content_type()
        try:
            payload = msg.get_content()
        except Exception:
            payload = msg.get_payload(decode=True)
            if isinstance(payload, bytes):
                payload = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
        if isinstance(payload, str):
            if ctype == "text/html":
                html_parts.append(payload)
            else:
                text_parts.append(payload)
    return ("\n".join(text_parts).strip(), "\n".join(html_parts).strip())


def extract_links_and_text(html: str, plain: str) -> tuple[str, list[tuple[str, str]]]:
    links: list[tuple[str, str]] = []
    text = plain
    if html:
        parser = TextExtractor()
        try:
            parser.feed(html)
            parser.close()
        except Exception:
            pass
        if parser.get_text():
            text = parser.get_text()
        links = parser.links
    # also pull URLs from plain text
    if plain:
        for m in re.finditer(r"https?://[^\s<>\")]+", plain):
            links.append((m.group(0), ""))
    # de-dupe preserving order
    seen = set()
    uniq: list[tuple[str, str]] = []
    for href, anchor in links:
        key = (href.strip(), anchor.strip())
        if not key[0] or key in seen:
            continue
        seen.add(key)
        uniq.append(key)
    return text, uniq


def normalize_space(s: str) -> str:
    return " ".join(s.split()).strip()


def clean_item_name(name: str) -> str:
    name = normalize_space(name)
    # strip common trailing noise
    name = re.sub(r"\s*[|]\s*.*$", "", name)
    name = re.sub(r"\s+", " ", name).strip(" -:|\u00a0")
    return name[:200]


def extract_asin(url: str) -> str:
    # /dp/ASIN or /gp/product/ASIN or /gp/aw/d/ASIN
    m = re.search(r"/(?:dp|gp/product|gp/aw/d|product)/([A-Z0-9]{8,12})", url, re.I)
    return m.group(1).upper() if m else ""


def canonical_product_url(platform: str, url: str, asin: str) -> str:
    if asin:
        host = "www.amazon.in" if "amazon.in" in url or platform == "amazon" else "www.amazon.com"
        return f"https://{host}/dp/{asin}"
    try:
        p = urlparse(url)
    except Exception:
        return url
    # drop tracking params for flipkart/amazon product-ish links
    if "flipkart.com" in p.netloc:
        return f"{p.scheme}://{p.netloc}{p.path}"
    if "amazon." in p.netloc and asin:
        return f"{p.scheme}://{p.netloc}/dp/{asin}"
    return url


def extract_order_id(text: str, subject: str, platform: str) -> str:
    blob = subject + "\n" + text[:4000]
    patterns = [
        r"Order\s*#\s*([0-9A-Z\-]{6,})",
        r"Order\s*(?:Number|No\.?|ID)\s*[:#]?\s*([0-9A-Z\-]{6,})",
        r"orderNumber=([0-9A-Z\-]{6,})",
        r"\b([0-9]{3}-[0-9]{7}-[0-9]{7})\b",  # amazon order id
        r"\b(OD[0-9A-Z]{10,})\b",  # flipkart order id
    ]
    for pat in patterns:
        m = re.search(pat, blob, re.I)
        if m:
            return m.group(1).strip()
    return ""


def extract_prices(text: str) -> list[str]:
    # capture Rs./INR/â‚¹ amounts
    found = []
    for m in re.finditer(r"(?:Rs\.?|INR|â‚¹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", text, re.I):
        found.append(m.group(1).replace(",", ""))
    return found


def detect_platform(sender: str, subject: str, body: str) -> str:
    s = (sender + " " + subject).lower()
    b = body[:2000].lower()
    is_flipkart = "flipkart.com" in s or "flipkart" in s
    is_amazon = "amazon." in s
    if is_flipkart:
        if "minutes" in s or "minutes" in b or "hyperlocal" in b:
            return "flipkart_minutes"
        return "flipkart"
    if is_amazon:
        return "amazon"
    # fallback by content
    if "flipkart" in b:
        return "flipkart_minutes" if "minutes" in b else "flipkart"
    if "amazon.in" in b or "amazon.com" in b:
        return "amazon"
    return ""


def looks_like_order_email(platform: str, sender: str, subject: str) -> bool:
    if not platform:
        return False
    sender_l = sender.lower()
    subj_l = subject.lower()
    rule = PLATFORM_RULES.get(platform) or PLATFORM_RULES.get("flipkart")
    sender_ok = any(x in sender_l for x in rule["sender_contains"])
    subject_ok = any(k in subj_l for k in rule["subject_contains"])
    # allow if sender matches strongly
    if "auto-confirm@amazon" in sender_l or "ship-confirm@amazon" in sender_l:
        return True
    if sender_ok and subject_ok:
        return True
    # some flipkart minutes mails have generic subjects
    if "flipkart" in sender_l and ("order" in subj_l or "delivered" in subj_l):
        return True
    return False


def is_product_link(platform: str, url: str, anchor: str) -> bool:
    u = url.lower()
    a = anchor.lower()
    # skip obvious non-product links
    bad = ["unsubscribe", "privacy", "help", "support", "track", "cancel", "return",
           "facebook.com", "twitter.com", "youtube.com", "play.google", "apps.apple",
           "mailto:", "tel:", "maps.google", "whatsapp"]
    if any(b in u for b in bad):
        return False
    if platform == "amazon":
        if re.search(r"/(?:dp|gp/product|gp/aw/d)/[A-Z0-9]{8,12}", url, re.I):
            return True
        # some emails wrap links via redirect; look for asin in params
        if "amazon." in u and ("asin=" in u or "/dp/" in u):
            return True
        return False
    if platform in ("flipkart", "flipkart_minutes"):
        if "flipkart.com" not in u:
            return False
        if "/p/" in u or "/product/" in u:
            return True
        # minutes items sometimes use different paths; keep if anchor looks like a product
        if anchor and len(anchor) > 8 and not any(x in a for x in ["track", "view order", "help", "download app"]):
            if "flipkart.com" in u and not u.rstrip("/").endswith("flipkart.com"):
                return True
        return False
    return False


def unwrap_redirect(url: str) -> str:
    # handle common redirect wrappers (Amazon/Flipkart emails often use these)
    try:
        p = urlparse(url)
        qs = parse_qs(p.query)
        for key in ("U", "u", "url", "redirectUrl", "redirect", "target", "dest", "link"):
            if key in qs and qs[key]:
                candidate = unquote(qs[key][0])
                if candidate.startswith("http"):
                    return candidate
    except Exception:
        pass
    return url


def extract_items_from_links(platform: str, links: list[tuple[str, str]]) -> list[dict]:
    items: list[dict] = []
    seen = set()
    for href, anchor in links:
        href = href.strip()
        anchor = clean_item_name(anchor)
        if not href.startswith("http"):
            continue
        real = unwrap_redirect(href)
        if not is_product_link(platform, real, anchor):
            continue
        asin = extract_asin(real) if platform == "amazon" else ""
        url = canonical_product_url(platform, real, asin)
        name = anchor
        # skip generic anchors
        if name.lower() in {"view order", "track package", "track your package", "buy it again", "see all orders",
                            "order details", "view item", "shop now", "view or manage order", ""}:
            # keep if we at least have an asin/url (name can be filled later)
            if not asin and platform == "amazon":
                continue
            name = f"Amazon item ({asin})" if asin else name
        key = (url.lower(), name.lower())
        if key in seen:
            continue
        seen.add(key)
        items.append({"item_name": name or "(unknown item)", "product_url": url, "asin": asin})
    return items


def extract_items_from_text(platform: str, subject: str, text: str) -> list[dict]:
    """Fallback: try to pull item-like lines from plain text."""
    items: list[dict] = []
    lines = [normalize_space(l) for l in text.splitlines()]
    # common patterns
    # "1 x Item name" / "Qty: 1 Item" / "Item: ..."
    for line in lines:
        if len(line) < 6 or len(line) > 180:
            continue
        m = re.match(r"^(?:\d+\s*[xX]\s+)(.+)$", line)
        if m:
            name = clean_item_name(m.group(1))
            if name and not name.lower().startswith(("order", "total", "subtotal")):
                items.append({"item_name": name, "product_url": "", "asin": ""})
                continue
        m = re.match(r"^(?:Item|Product)\s*[:\-]\s*(.+)$", line, re.I)
        if m:
            name = clean_item_name(m.group(1))
            if name:
                items.append({"item_name": name, "product_url": "", "asin": ""})
    # Amazon subject often: "Ordered: <item name> and X more items"
    if platform == "amazon":
        m = re.match(r"^(?:Ordered|Delivered|Shipped|Dispatched)\s*:\s*(.+?)(?:\s+and\s+\d+\s+more.*)?$", subject, re.I)
        if m:
            name = clean_item_name(m.group(1))
            if name:
                items.append({"item_name": name, "product_url": "", "asin": ""})
    # de-dupe
    seen = set()
    uniq = []
    for it in items:
        k = it["item_name"].lower()
        if not k or k in seen:
            continue
        seen.add(k)
        uniq.append(it)
    return uniq[:10]


def parse_message(account: str, msg_bytes: bytes, wanted_platforms: set[str]) -> list[OrderItem]:
    msg = BytesParser(policy=policy.default).parsebytes(msg_bytes)
    subject = decode_mime(msg.get("Subject"))
    sender = decode_mime(msg.get("From"))
    date_raw = msg.get("Date")
    try:
        dt = parsedate_to_datetime(date_raw) if date_raw else None
        if dt and dt.tzinfo:
            order_date = dt.date().isoformat()
        elif dt:
            order_date = dt.date().isoformat()
        else:
            order_date = ""
    except Exception:
        order_date = ""
    message_id = (msg.get("Message-ID") or "").strip()

    plain, html = get_body(msg)
    text, links = extract_links_and_text(html, plain)
    platform = detect_platform(sender, subject, text)
    if platform == "flipkart_minutes" and "flipkart" in wanted_platforms and "flipkart_minutes" not in wanted_platforms:
        # treat minutes as flipkart if only flipkart requested
        pass
    if platform not in wanted_platforms:
        # also allow flipkart_minutes to match when flipkart requested? keep explicit
        if not (platform == "flipkart_minutes" and "flipkart" in wanted_platforms):
            # but also handle case where flipkart_minutes requested but detection said flipkart
            if not (platform == "flipkart" and "flipkart_minutes" in wanted_platforms and "minutes" in (subject + " " + text[:1000]).lower()):
                return []
            if platform == "flipkart":
                platform = "flipkart_minutes"

    if not looks_like_order_email(platform, sender, subject):
        # be lenient: if platform detected confidently from sender, still allow
        sender_l = sender.lower()
        confident = ("amazon." in sender_l) or ("flipkart.com" in sender_l)
        if not confident:
            return []

    order_id = extract_order_id(text, subject, platform)
    prices = extract_prices(text)
    price = prices[0] if prices else ""

    link_items = extract_items_from_links(platform, links)
    text_items = extract_items_from_text(platform, subject, text)

    # merge: prefer link items; add text items that don't duplicate
    merged: list[dict] = []
    seen_names = set()
    for it in link_items + text_items:
        name = clean_item_name(it.get("item_name", ""))
        if not name or name.lower() in seen_names:
            continue
        # skip junk names
        if len(name) < 4:
            continue
        seen_names.add(name.lower())
        merged.append({**it, "item_name": name})

    if not merged:
        # last resort: use subject as the item name for amazon confirmations
        if platform == "amazon":
            m = re.match(r"^(?:Ordered|Delivered|Shipped|Dispatched)\s*:\s*(.+)$", subject, re.I)
            if m:
                merged = [{"item_name": clean_item_name(m.group(1)), "product_url": "", "asin": ""}]
        if not merged:
            return []

    results: list[OrderItem] = []
    for it in merged:
        asin = it.get("asin") or (extract_asin(it.get("product_url", "")) if platform == "amazon" else "")
        url = it.get("product_url", "")
        if url:
            url = canonical_product_url(platform, url, asin)
        results.append(OrderItem(
            platform=platform,
            account=account,
            order_date=order_date,
            subject=subject[:200],
            sender=sender[:200],
            order_id=order_id,
            item_name=it["item_name"],
            quantity=1,
            price=price if len(merged) == 1 else "",  # only trust price when single item
            currency="INR" if price else "",
            product_url=url,
            asin=asin,
            source_message_id=message_id,
        ))
    return results


def imap_date(dt: datetime) -> str:
    return dt.strftime("%d-%b-%Y")


def search_message_ids(imap: imaplib.IMAP4_SSL, since: datetime) -> list[bytes]:
    # Search by SINCE; filter by sender/subject client-side for reliability across providers
    criteria = f'(SINCE {imap_date(since)})'
    typ, data = imap.search(None, criteria)
    if typ != "OK" or not data or not data[0]:
        return []
    return data[0].split()


def fetch_message(imap: imaplib.IMAP4_SSL, msg_id: bytes) -> bytes | None:
    typ, data = imap.fetch(msg_id, "(RFC822)")
    if typ != "OK" or not data:
        return None
    for part in data:
        if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
            return bytes(part[1])
    return None


def connect_and_scrape(account_name: str, email_addr: str, password: str, host: str, since: datetime,
                       wanted_platforms: set[str], limit: int | None = None) -> list[OrderItem]:
    print(f"[{account_name}] Connecting to {host} as {email_addr} ...")
    imap = imaplib.IMAP4_SSL(host)
    try:
        imap.login(email_addr, password)
    except imaplib.IMAP4.error as e:
        raise SystemExit(f"[{account_name}] Login failed: {e}. For Gmail/Yahoo use an App Password (not your normal password).")

    try:
        typ, _ = imap.select("INBOX")
        if typ != "OK":
            raise SystemExit(f"[{account_name}] Could not open INBOX")

        ids = search_message_ids(imap, since)
        # newest first to be useful; limit if requested
        ids = list(reversed(ids))
        if limit:
            ids = ids[:limit]
        print(f"[{account_name}] Scanning {len(ids)} messages since {since.date().isoformat()} (newest first)...")

        items: list[OrderItem] = []
        scanned = 0
        matched = 0
        for i, msg_id in enumerate(ids, 1):
            scanned += 1
            if i % 100 == 0:
                print(f"[{account_name}]  ... {i}/{len(ids)} scanned, {matched} order emails matched, {len(items)} items")
            raw = fetch_message(imap, msg_id)
            if not raw:
                continue
            try:
                parsed = parse_message(account_name, raw, wanted_platforms)
            except Exception:
                continue
            if parsed:
                matched += 1
                items.extend(parsed)
        print(f"[{account_name}] Done. Scanned={scanned} matched_emails={matched} items={len(items)}")
        return items
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def scrape_outlook_local(since: datetime, wanted_platforms: set[str], limit: int | None = None,
                         folder_name: str = "Inbox") -> list[OrderItem]:
    """Read order emails from local Outlook desktop app via COM (Windows only).

    This reads the mailbox already synced in Outlook - no passwords needed.
    Requires: pip install pywin32  (and Outlook desktop installed/signed in).
    """
    try:
        import win32com.client  # type: ignore
    except Exception as e:
        raise SystemExit(
            "Outlook local mode needs pywin32. Install it with: pip install pywin32\n"
            f"Original import error: {e}"
        )

    print(f"[outlook-local] Connecting to Outlook desktop (folder={folder_name}) ...")
    outlook = win32com.client.Dispatch("Outlook.Application").GetNamespace("MAPI")

    # Resolve folder: try Inbox by default; also allow "All" to scan Inbox + subfolders
    def get_folder(ns, name: str):
        # 6 = olFolderInbox
        inbox = ns.GetDefaultFolder(6)
        if name.lower() in ("inbox", ""):
            return inbox
        # try to find by name under inbox or root
        for i in range(inbox.Folders.Count):
            f = inbox.Folders.Item(i + 1)
            if f.Name.lower() == name.lower():
                return f
        # try store root folders
        for store_idx in range(ns.Folders.Count):
            store = ns.Folders.Item(store_idx + 1)
            try:
                for j in range(store.Folders.Count):
                    f = store.Folders.Item(j + 1)
                    if f.Name.lower() == name.lower():
                        return f
            except Exception:
                continue
        raise SystemExit(f"[outlook-local] Folder '{name}' not found. Use 'Inbox' or an existing folder name.")

    root_folder = get_folder(outlook, folder_name)

    def iter_messages(folder):
        # Restrict by received time where possible for speed
        items = folder.Items
        items.Sort("[ReceivedTime]", True)
        # DASL filter for date
        since_str = since.strftime("%m/%d/%Y %H:%M %p")
        try:
            restricted = items.Restrict(f"[ReceivedTime] >= '{since_str}'")
        except Exception:
            restricted = items
        count = 0
        for msg in restricted:
            count += 1
            yield msg
            if limit and count >= limit:
                return
        # optionally recurse into subfolders (skip to keep it predictable)

    items_out: list[OrderItem] = []
    scanned = 0
    matched = 0
    for msg in iter_messages(root_folder):
        scanned += 1
        if scanned % 100 == 0:
            print(f"[outlook-local]  ... {scanned} scanned, {matched} matched, {len(items_out)} items")
        try:
            subject = str(getattr(msg, "Subject", "") or "")
            sender = ""
            try:
                sender = str(getattr(msg, "SenderEmailAddress", "") or "")
            except Exception:
                pass
            if not sender:
                try:
                    sender = str(getattr(msg, "SenderName", "") or "")
                except Exception:
                    sender = ""
            try:
                rt = getattr(msg, "ReceivedTime", None)
                order_date = rt.date().isoformat() if rt else ""
            except Exception:
                order_date = ""
            try:
                body_html = str(getattr(msg, "HTMLBody", "") or "")
            except Exception:
                body_html = ""
            try:
                body_plain = str(getattr(msg, "Body", "") or "")
            except Exception:
                body_plain = ""
            message_id = ""
            try:
                message_id = str(getattr(msg, "EntryID", "") or "")
            except Exception:
                pass

            text, links = extract_links_and_text(body_html, body_plain)
            platform = detect_platform(sender, subject, text)
            if platform not in wanted_platforms:
                if platform == "flipkart_minutes" and "flipkart" in wanted_platforms:
                    pass
                elif platform == "flipkart" and "flipkart_minutes" in wanted_platforms and "minutes" in (subject + " " + text[:1000]).lower():
                    platform = "flipkart_minutes"
                else:
                    continue
            if not looks_like_order_email(platform, sender, subject):
                sender_l = sender.lower()
                confident = ("amazon." in sender_l) or ("flipkart.com" in sender_l)
                if not confident:
                    continue

            order_id = extract_order_id(text, subject, platform)
            prices = extract_prices(text)
            price = prices[0] if prices else ""
            link_items = extract_items_from_links(platform, links)
            text_items = extract_items_from_text(platform, subject, text)

            merged: list[dict] = []
            seen_names = set()
            for it in link_items + text_items:
                name = clean_item_name(it.get("item_name", ""))
                if not name or name.lower() in seen_names or len(name) < 4:
                    continue
                seen_names.add(name.lower())
                merged.append({**it, "item_name": name})
            if not merged:
                if platform == "amazon":
                    m = re.match(r"^(?:Ordered|Delivered|Shipped|Dispatched)\s*:\s*(.+)$", subject, re.I)
                    if m:
                        merged = [{"item_name": clean_item_name(m.group(1)), "product_url": "", "asin": ""}]
                if not merged:
                    continue

            matched += 1
            for it in merged:
                asin = it.get("asin") or (extract_asin(it.get("product_url", "")) if platform == "amazon" else "")
                url = it.get("product_url", "")
                if url:
                    url = canonical_product_url(platform, url, asin)
                items_out.append(OrderItem(
                    platform=platform,
                    account="outlook-local",
                    order_date=order_date,
                    subject=subject[:200],
                    sender=sender[:200],
                    order_id=order_id,
                    item_name=it["item_name"],
                    quantity=1,
                    price=price if len(merged) == 1 else "",
                    currency="INR" if price else "",
                    product_url=url,
                    asin=asin,
                    source_message_id=message_id,
                ))
        except Exception:
            # skip malformed COM messages
            continue

    print(f"[outlook-local] Done. Scanned={scanned} matched_emails={matched} items={len(items_out)}")
    return items_out


def build_watchlist(items: list[OrderItem], min_count: int = 1) -> list[dict]:
    """Group items into a frequency-ranked watchlist."""
    # key by normalized name; prefer entries that have a URL/ASIN
    groups: dict[str, dict] = {}
    for it in items:
        key = re.sub(r"[^a-z0-9]+", " ", it.item_name.lower()).strip()
        key = re.sub(r"\s+", " ", key)
        if not key:
            continue
        g = groups.setdefault(key, {
            "name": it.item_name,
            "count": 0,
            "platforms": set(),
            "last_order_date": "",
            "sample_order_ids": set(),
            "amazon_url": "",
            "amazon_asin": "",
            "flipkart_url": "",
            "prices_seen": [],
        })
        g["count"] += 1
        g["platforms"].add(it.platform)
        if it.order_date and it.order_date >= g["last_order_date"]:
            g["last_order_date"] = it.order_date
            # prefer the most recent name form
            if len(it.item_name) >= len(g["name"]) or not g["name"]:
                g["name"] = it.item_name
        if it.order_id:
            g["sample_order_ids"].add(it.order_id)
        if it.platform == "amazon":
            if it.asin and not g["amazon_asin"]:
                g["amazon_asin"] = it.asin
            if it.product_url and not g["amazon_url"]:
                g["amazon_url"] = it.product_url
        if it.platform in ("flipkart", "flipkart_minutes") and it.product_url and not g["flipkart_url"]:
            g["flipkart_url"] = it.product_url
        if it.price:
            g["prices_seen"].append(it.price)

    watch = []
    for key, g in groups.items():
        if g["count"] < min_count:
            continue
        prices = [float(p) for p in g["prices_seen"] if p]
        watch.append({
            "name": g["name"],
            "buy_count": g["count"],
            "platforms_seen": sorted(g["platforms"]),
            "last_order_date": g["last_order_date"],
            "amazon_asin": g["amazon_asin"],
            "amazon_url": g["amazon_url"],
            "amazon_add_to_cart_url": f"https://www.amazon.in/gp/aws/cart/add.html?ASIN={g['amazon_asin']}&Quantity.SS.1=1" if g["amazon_asin"] else "",
            "flipkart_url": g["flipkart_url"],
            "avg_price_seen_inr": round(sum(prices) / len(prices), 2) if prices else None,
            "sample_order_ids": sorted(list(g["sample_order_ids"]))[:5],
        })
    watch.sort(key=lambda x: (-x["buy_count"], x["name"].lower()))
    return watch


def write_outputs(items: list[OrderItem], watchlist: list[dict]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    orders_path = OUTPUT_DIR / "orders.csv"
    watch_path = OUTPUT_DIR / "watchlist.json"
    summary_path = OUTPUT_DIR / "summary.txt"

    # orders.csv
    fieldnames = list(asdict(items[0]).keys()) if items else [
        "platform","account","order_date","subject","sender","order_id","item_name","quantity","price","currency","product_url","asin","source_message_id"
    ]
    with orders_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for it in items:
            w.writerow(asdict(it))

    with watch_path.open("w", encoding="utf-8") as f:
        json.dump(watchlist, f, ensure_ascii=False, indent=2)

    # summary
    by_platform = Counter(it.platform for it in items)
    lines = []
    lines.append(f"Orders/items extracted: {len(items)}")
    lines.append(f"Unique frequent-buy items (watchlist): {len(watchlist)}")
    lines.append("By platform:")
    for k, v in by_platform.most_common():
        lines.append(f"  - {k}: {v}")
    lines.append("")
    lines.append("Top 20 frequent items:")
    for w in watchlist[:20]:
        price = f" | avg seen Rs {w['avg_price_seen_inr']}" if w['avg_price_seen_inr'] else ""
        lines.append(f"  - [{w['buy_count']}x] {w['name']}{price}")
    summary_path.write_text("\n".join(lines), encoding="utf-8")

    print(f"\nWrote: {orders_path}")
    print(f"Wrote: {watch_path}")
    print(f"Wrote: {summary_path}")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Scrape Amazon/Flipkart order emails into a watchlist.")
    p.add_argument("--accounts", nargs="+", default=["gmail", "yahoo", "outlook"],
                   choices=["gmail", "yahoo", "outlook"],
                   help="Which accounts/sources to scan. 'outlook' reads local Outlook desktop (no password).")
    p.add_argument("--platforms", nargs="+", default=["amazon", "flipkart", "flipkart_minutes"],
                   choices=["amazon", "flipkart", "flipkart_minutes"],
                   help="Which shopping platforms to extract.")
    p.add_argument("--months", type=int, default=12, help="How many months back to scan (default 12).")
    p.add_argument("--limit", type=int, default=None, help="Max messages per account (for testing).")
    p.add_argument("--outlook-folder", default="Inbox", help="Outlook folder name (default: Inbox).")
    p.add_argument("--min-count", type=int, default=1, help="Min purchases to include in watchlist (default 1).")
    return p.parse_args()


def main() -> None:
    load_dotenv(BASE_DIR / ".env")
    args = parse_args()
    since = datetime.now() - timedelta(days=args.months * 30)
    wanted_platforms = set(args.platforms)

    all_items: list[OrderItem] = []

    for account in args.accounts:
        if account == "outlook":
            try:
                all_items.extend(scrape_outlook_local(
                    since=since,
                    wanted_platforms=wanted_platforms,
                    limit=args.limit,
                    folder_name=args.outlook_folder,
                ))
            except SystemExit as e:
                print(f"[outlook-local] Skipped: {e}")
            except Exception as e:
                print(f"[outlook-local] Error: {e}")
            continue

        host = HOSTS[account]
        env_user = f"{account.upper()}_EMAIL"
        env_pass = f"{account.upper()}_APP_PASSWORD"
        email_addr = os.environ.get(env_user, "").strip()
        password = os.environ.get(env_pass, "").strip()
        if not email_addr or not password:
            print(f"[{account}] Skipping (set {env_user} and {env_pass} in .env).")
            continue
        try:
            items = connect_and_scrape(account, email_addr, password, host, since, wanted_platforms, limit=args.limit)
            all_items.extend(items)
        except SystemExit as e:
            print(str(e))
        except Exception as e:
            print(f"[{account}] Error: {e}")

    # de-dupe identical rows (same account+message+item+url)
    seen = set()
    deduped: list[OrderItem] = []
    for it in all_items:
        k = (it.account, it.source_message_id, it.item_name.lower(), it.product_url.lower(), it.order_id)
        if k in seen:
            continue
        seen.add(k)
        deduped.append(it)

    watchlist = build_watchlist(deduped, min_count=args.min_count)
    write_outputs(deduped, watchlist)

    if not deduped:
        print("\nNo order items found. Tips:")
        print("- If using Outlook desktop: make sure Outlook is installed, signed in, and the mails are in Inbox (or pass --outlook-folder).")
        print("- If using Gmail/Yahoo IMAP: confirm app password + IMAP is enabled, and the order emails exist in INBOX.")
        print("- Try --months 24 or --limit 500 for a quick test.")
    else:
        print(f"\nDone. Review {OUTPUT_DIR / 'watchlist.json'} and remove anything you don't want tracked.")


if __name__ == "__main__":
    main()
