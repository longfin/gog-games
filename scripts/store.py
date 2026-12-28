"""Search GOG offers, inspect a cart and prepare a user-opened add link."""
import hashlib
import json
import os
import re
import subprocess
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from gog import Error, Parser, run_cli

STORE = "https://www.gog.com"
EMBED = "https://embed.gog.com"
# Only these read operations may reach the transport. Cart links are output data.
READ_URLS = {
    "catalog": "https://catalog.gog.com/v1/catalog",
    "profile": EMBED + "/userData.json",
    "owned": EMBED + "/user/data/games",
    "cart": EMBED + "/cart",
}


def product_id(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        raise Error("Expected one exact numeric GOG store product ID.")
    return str(value)


def read_json(resource, params=None):
    url = READ_URLS[resource]
    args = ["curl", "--disable", "--silent", "--globoff", "--proto", "=https",
            "--max-time", "25", "--header", "Accept: application/json",
            "--header", "Cache-Control: no-cache", "--write-out", "\n%{http_code}"]
    if resource == "catalog":
        url += "?" + urlencode(params)
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        jar = config / "lgogdownloader" / "cookies.txt"
        if not config.is_absolute() or "=" in str(jar):
            raise Error("Unsupported LGOGDownloader configuration path.")
        if not jar.is_file():
            raise Error("No active LGOGDownloader website session.")
        # curl reads its native cookie format directly. Never copy, print or
        # update the jar, follow redirects, or send it to the catalog host.
        args.extend(["--cookie", str(jar)])
    try:
        proc = subprocess.run([*args, "--url", url], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        raise Error("Install curl and ensure it is on PATH.") from None
    body, _, status = proc.stdout.rpartition(b"\n")
    if status in {b"401", b"403"} and resource != "catalog":
        raise Error("GOG website session is signed out or access was denied.")
    if proc.returncode or status != b"200":
        raise Error("GOG read request failed. Check availability and try the read again.")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise Error("Unexpected GOG response.")
    return data


def profile():
    data = read_json("profile")
    if data.get("isLoggedIn") is not True:
        raise Error("GOG website session is signed out.")
    return {"country": data["country"], "currency": data["selectedCurrency"]["code"],
            "cart_checksum": data["checksum"]["cart"],
            "offers": data.get("personalizedProductPrices")}


def owned_ids():
    ids = read_json("owned")["owned"]
    if not isinstance(ids, list):
        raise Error("Unknown GOG ownership response.")
    return {product_id(i) for i in ids}


def cart_state():
    data = read_json("cart")
    user = profile()
    rows = data["cart"]
    if isinstance(rows, dict):
        rows = list(rows.values())
    if not isinstance(rows, list):
        raise Error("Unknown GOG cart format.")
    items = {}
    for row in rows:
        pid = product_id(row["id"])
        if pid in items or not isinstance(row["title"], str) or not row["title"]:
            raise Error("Ambiguous GOG cart entry.")
        items[pid] = {"product_id": pid, "title": row["title"]}
    checksum = user["cart_checksum"]
    if (items or checksum is not None) and (not checksum or checksum != data["checksum"]):
        raise Error("Cart and account snapshots disagree. Refresh the cart.")
    return user, items


def market(args, user):
    country = args.country or (user and user["country"])
    currency = args.currency or (user and user["currency"])
    if not re.fullmatch("[A-Z]{2}", country or "") or not re.fullmatch("[A-Z]{3}", currency or ""):
        raise Error("Specify --country and --currency or use the signed-in account market.")
    return {"country": country, "currency": currency}


def money(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,8})?", value):
        raise Error("Unrecognized catalog price.")
    return Decimal(value)


def price(row, currency):
    data = row.get("price")
    if not isinstance(data, dict):
        return None
    base, final = data.get("baseMoney"), data.get("finalMoney")
    if not isinstance(base, dict) or not isinstance(final, dict):
        return None
    if base.get("currency") != currency or final.get("currency") != currency:
        return None
    original, current = money(base["amount"]), money(final["amount"])
    percent = data.get("discount")
    if original == current and percent in (None, "", "0%", "-0%"):
        discount = 0
    elif isinstance(percent, str) and re.fullmatch(r"-?[0-9]{1,3}%", percent):
        discount = abs(int(percent[:-1]))
    else:
        discount = None
    if current > original or (discount is not None and discount > 100):
        raise Error("Inconsistent catalog price.")
    return {"currency": currency, "base": str(original), "final": str(current), "discount_percent": discount}


def product(row, region):
    pid = product_id(row["id"])
    slug = row["slug"]
    if not isinstance(slug, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]+", slug) or slug in (".", ".."):
        raise Error("Invalid catalog product slug.")
    editions = [e["name"] for e in row.get("editions", []) if product_id(e["id"]) == pid]
    if len(editions) > 1 or not isinstance(row["title"], str):
        raise Error("Ambiguous catalog product.")
    return {"product_id": pid, "title": row["title"], "edition": editions[0] if editions else None,
            "product_type": row["productType"], "state": row["productState"],
            "product_page": STORE + "/en/game/" + slug, "price": price(row, region["currency"])}


def search(query, page, region):
    if not 1 <= len(query.strip()) <= 160 or page < 1:
        raise Error("Supply a nonempty title query and a positive page number.")
    data = read_json("catalog", {"query": query, "page": page, "limit": 48, "locale": "en-US",
                                 "countryCode": region["country"], "currencyCode": region["currency"],
                                 "productType": "in:game,pack,dlc,extras"})
    if not isinstance(data["products"], list):
        raise Error("Unexpected catalog results.")
    products = [product(row, region) for row in data["products"]]
    if len({p["product_id"] for p in products}) != len(products):
        raise Error("Duplicate product IDs in catalog results.")
    return {"market": region, "page": page, "pages": data["pages"], "products": products}


def personalized(offers, pid):
    if isinstance(offers, dict):
        if not all(re.fullmatch(r"[1-9][0-9]{0,18}", key) for key in offers):
            return None
        return pid in offers
    if isinstance(offers, list):
        for offer in offers:
            if not isinstance(offer, dict) or "productId" not in offer:
                return None
            if product_id(offer["productId"]) == pid:
                return True
        return False
    return None


def selection(args):
    pid = product_id(args.product_id)
    user, cart = cart_state()
    region = market(args, user)
    matches = [p for p in search(args.query, args.page, region)["products"] if p["product_id"] == pid]
    if len(matches) != 1:
        raise Error("This page no longer contains the selected ID. Search again and review the edition.")
    selected = matches[0]
    owned = pid in owned_ids()
    state = "ready_for_review"
    if pid in cart:
        state = "already_in_cart"
    elif owned:
        state = "already_owned"
    elif region != {"country": user["country"], "currency": user["currency"]}:
        state = "different_account_market"
    elif (selected["state"] != "default" or selected["product_type"] not in {"game", "pack", "dlc", "extras"}
          or selected["price"] is None or money(selected["price"]["final"]) == 0):
        state = "no_eligible_paid_offer"
    elif personalized(user["offers"], pid) is not False:
        state = "review_personalized_price_on_gog"
    quote = {"market": region, "product": selected, "owned": owned, "in_cart": pid in cart, "status": state}
    if state != "ready_for_review":
        return quote
    token = hashlib.sha256(json.dumps(quote, sort_keys=True).encode()).hexdigest()
    if args.command == "preview":
        return {**quote, "plan": token}
    if args.plan != token:
        raise Error("The reviewed product, edition, price or market changed. Preview again.")
    return {**quote, "status": "awaiting_user_action", "add_to_cart_url": EMBED + "/cart/add/" + pid}


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="command", required=True)
    for cmd in ("search", "preview", "link", "cart", "check"):
        sub = modes.add_parser(cmd, allow_abbrev=False)
        if cmd in ("search", "preview", "link"):
            sub.add_argument("--query", required=True, help="Catalog title search string")
            sub.add_argument("--page", type=int, default=1)
            sub.add_argument("--country", help="Two-letter country code")
            sub.add_argument("--currency", help="Three-letter currency code")
        if cmd in ("preview", "link", "check"):
            sub.add_argument("--product-id", required=True, help="Exact numeric store ID")
        if cmd == "search":
            sub.add_argument("--account", action="store_true", help="Include exact-ID ownership and cart membership")
        if cmd == "link":
            sub.add_argument("--plan", required=True, help="Fingerprint from the matching preview")
    args = parser.parse_args()
    if args.command == "search":
        user, cart = cart_state() if args.account else (None, {})
        owned = owned_ids() if args.account else set()
        results = search(args.query, args.page, market(args, user))
        for p in results["products"]:
            p["owned"] = p["product_id"] in owned if args.account else None
            p["in_cart"] = p["product_id"] in cart if args.account else None
        return results
    if args.command in {"cart", "check"}:
        pid = product_id(args.product_id) if args.command == "check" else None
        _, items = cart_state()
        if pid is not None:
            return {"product_id": pid, "in_cart": pid in items, "status": "present" if pid in items else "absent"}
        return {"items": list(items.values())}
    return selection(args)


if __name__ == "__main__":
    run_cli(main)
