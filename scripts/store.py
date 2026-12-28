"""Search GOG offers and add or remove one reviewed cart product."""
import hashlib
import json
import os
import re
import subprocess
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from gog import Error, Parser, run_cli

STORE = "https://www.gog.com"
EMBED = "https://embed.gog.com"
# Read-only URL allowlist. Each cart mutation has its own fixed route.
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


def session_jar():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    jar = config / "lgogdownloader" / "cookies.txt"
    if not config.is_absolute() or "=" in str(jar):
        raise Error("Unsupported LGOGDownloader configuration path.")
    if not jar.is_file():
        raise Error("No active LGOGDownloader website session.")
    return jar


def curl_args(jar=None):
    args = ["curl", "--disable", "--silent", "--globoff", "--proto", "=https",
            "--max-redirs", "0", "--retry", "0",
            "--max-time", "25", "--header", "Accept: application/json",
            "--header", "Cache-Control: no-cache", "--write-out", "\n%{http_code}"]
    if jar is not None:
        # curl reads its native cookie format directly. Never copy, print or
        # update the jar, follow redirects, or send it to the catalog host.
        args.extend(["--cookie", str(jar)])
    return args


def run_curl(args, session_fd=None):
    if session_fd is not None:
        os.lseek(session_fd, 0, os.SEEK_SET)
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, pass_fds=() if session_fd is None else (session_fd,))
    except FileNotFoundError:
        raise Error("Install curl and ensure it is on PATH.") from None


def read_json(resource, params=None, *, session_fd=None):
    url = READ_URLS[resource]
    if resource == "catalog":
        url += "?" + urlencode(params)
        proc = run_curl([*curl_args(), "--url", url])
    else:
        jar = session_jar() if session_fd is None else f"/dev/fd/{session_fd}"
        proc = run_curl([*curl_args(jar), "--url", url], session_fd)
    body, _, status = proc.stdout.rpartition(b"\n")
    if status in {b"401", b"403"} and resource != "catalog":
        raise Error("GOG website session is signed out or access was denied.")
    if proc.returncode or status != b"200":
        raise Error("GOG read request failed. Check availability and try the read again.")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise Error("Unexpected GOG response.")
    return data


def profile(session_fd=None):
    data = read_json("profile", session_fd=session_fd)
    if data.get("isLoggedIn") is not True:
        raise Error("GOG website session is signed out.")
    account = str(data.get("userId", ""))
    return {"account": account if re.fullmatch(r"[1-9][0-9]{0,19}", account) else None,
            "country": data["country"], "currency": data["selectedCurrency"]["code"],
            "cart_checksum": data["checksum"]["cart"],
            "offers": data.get("personalizedProductPrices")}


def owned_ids():
    ids = read_json("owned")["owned"]
    if not isinstance(ids, list):
        raise Error("Unknown GOG ownership response.")
    return {product_id(i) for i in ids}


def cart_items(data):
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
        for key in ("slug", "edition"):
            if isinstance(row.get(key), str) and row[key]:
                items[pid][key] = row[key]
    return items


def cart_state(session_fd=None):
    data = read_json("cart", session_fd=session_fd)
    user = profile(session_fd)
    items = cart_items(data)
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


def add_url(pid):
    return EMBED + "/cart/add/" + product_id(pid)


@contextmanager
def checked_cart_session():
    jar = session_jar()
    # Keep the checked jar open so a simultaneous sign-in cannot replace the
    # filename between the final account check and curl opening its cookies.
    with jar.open("rb") as session:
        fd = session.fileno()
        initial = os.fstat(fd)
        user, before = cart_state(fd)
        current = jar.stat()
        if not os.path.samestat(initial, current) or initial.st_ctime_ns != current.st_ctime_ns:
            raise Error("The website session changed. Preview again.")
        yield fd, user, before


def cart_readback(account):
    try:
        user, after = cart_state()
    except (Error, OSError, ValueError, KeyError, TypeError):
        return None, "cart_readback_unavailable"
    if user["account"] != account:
        return None, "account_changed"
    return after, None


def add_once(pid, quote, account):
    if account is None:
        raise Error("The session account could not be identified. Use the manual link instead.")
    with checked_cart_session() as (fd, user, before):
        if (user["account"] != account or user["country"] != quote["market"]["country"]
                or user["currency"] != quote["market"]["currency"]
                or personalized(user["offers"], pid) is not False):
            raise Error("The account or offer changed. Preview again.")
        if pid in before:
            return {**quote, "in_cart": True, "status": "already_in_cart"}
        args = [*curl_args(f"/dev/fd/{fd}"), "--http1.1", "--url", add_url(pid)]
        proc = run_curl(args, fd)

    # A login page can also return HTTP 200. Require the website's JSON cart
    # acknowledgment as well as an independent authenticated read.
    body, _, http_status = proc.stdout.rpartition(b"\n")
    acknowledged = False
    if proc.returncode == 0 and http_status == b"200":
        try:
            rows = json.loads(body)["cart"]
            entries = rows.values() if isinstance(rows, dict) else rows
            acknowledged = any(product_id(row["id"]) == pid for row in entries)
        except (Error, ValueError, KeyError, TypeError):
            pass
    result = {**quote, "status": "unconfirmed", "in_cart": None, "previous_items_preserved": None}
    after, reason = cart_readback(account)
    if after is None:
        return {**result, "reason": reason}
    present = pid in after
    preserved = before.keys() <= after.keys()
    result.update(in_cart=present, previous_items_preserved=preserved)
    if not preserved:
        return {**result, "reason": "prior_items_missing"}
    if acknowledged and present:
        return {**result, "status": "added"}
    if http_status in {b"401", b"403", b"429"} or http_status.startswith(b"3"):
        return {**result, "reason": "website_access_requires_user_action",
                "next_step": "Review the cart on GOG. If the item is absent, use the manual link."}
    return {**result, "reason": "request_or_membership_unconfirmed"}


def removal_preview(pid, user, items):
    if user["account"] is None:
        raise Error("The session account could not be identified for removal.")
    review = {"action": "remove", "product_id": pid, "in_cart": pid in items}
    if pid not in items:
        return {**review, "status": "already_absent"}
    binding = ["remove", user["account"], pid, user["country"], user["currency"],
               user["cart_checksum"], items]
    token = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return {**review, "product": items[pid], "other_item_count": len(items) - 1,
            "status": "ready_for_review", "plan": token}


def remove_once(pid, plan):
    with checked_cart_session() as (fd, user, before):
        review = removal_preview(pid, user, before)
        if not review["in_cart"]:
            return review
        if plan != review["plan"]:
            raise Error("The removal plan no longer matches the account, target or cart. Preview again.")
        url = EMBED + "/cart/remove/" + product_id(pid)
        proc = run_curl([*curl_args(f"/dev/fd/{fd}"), "--http1.1", "--url", url], fd)

    expected = {key: item for key, item in before.items() if key != pid}
    body, _, status = proc.stdout.rpartition(b"\n")
    acknowledged = False
    if proc.returncode == 0 and status == b"200":
        try:
            acknowledged = cart_items(json.loads(body)) == expected
        except (Error, ValueError, KeyError, TypeError):
            pass
    result = {"action": "remove", "product": review["product"], "status": "unconfirmed",
              "in_cart": None, "other_items_preserved": None}
    after, reason = cart_readback(user["account"])
    if after is None:
        return {**result, "reason": reason}
    preserved = all(after.get(key) == item for key, item in expected.items())
    result.update(in_cart=pid in after, other_items_preserved=preserved)
    if not preserved:
        return {**result, "reason": "other_items_missing_or_changed"}
    if status in {b"401", b"403", b"429"} or status.startswith(b"3"):
        return {**result, "reason": "website_access_requires_user_action"}
    if acknowledged and after == expected:
        return {**result, "status": "removed"}
    return {**result, "reason": "request_or_cart_change_unconfirmed"}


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
    token = hashlib.sha256(json.dumps([user["account"], quote], sort_keys=True).encode()).hexdigest()
    if args.command == "preview":
        return {**quote, "plan": token}
    if args.plan != token:
        raise Error("The reviewed account, product, edition, price or market changed. Preview again.")
    if args.command == "add":
        return add_once(pid, quote, user["account"])
    return {**quote, "status": "awaiting_user_action", "add_to_cart_url": add_url(pid)}


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="command", required=True)
    for cmd in ("search", "preview", "link", "add", "cart", "check", "preview-remove", "remove"):
        sub = modes.add_parser(cmd, allow_abbrev=False)
        if cmd in ("search", "preview", "link", "add"):
            sub.add_argument("--query", required=True, help="Catalog title search string")
            sub.add_argument("--page", type=int, default=1)
            sub.add_argument("--country", help="Two-letter country code")
            sub.add_argument("--currency", help="Three-letter currency code")
        if cmd in ("preview", "link", "add", "check", "preview-remove", "remove"):
            sub.add_argument("--product-id", required=True, help="Exact numeric store ID")
        if cmd == "search":
            sub.add_argument("--account", action="store_true", help="Include exact-ID ownership and cart membership")
        if cmd in ("link", "add", "remove"):
            sub.add_argument("--plan", required=True, help="Fingerprint from the matching preview")
    args = parser.parse_args()
    if args.command == "preview-remove":
        pid = product_id(args.product_id)
        return removal_preview(pid, *cart_state())
    if args.command == "remove":
        return remove_once(product_id(args.product_id), args.plan)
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
