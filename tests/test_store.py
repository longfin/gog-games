import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import store
from gog import Error


class StoreCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        config = Path(temp.name)
        jar = config / "lgogdownloader/cookies.txt"
        jar.parent.mkdir()
        jar.write_text("fixture")
        self.jar = str(jar)
        self.enter(patch.dict(os.environ, XDG_CONFIG_HOME=str(config)))
        self.enter(patch.object(subprocess, "run", side_effect=self.respond))
        self.reads = []
        self.profile = {"isLoggedIn": True, "country": "US", "selectedCurrency": {"code": "USD"},
                        "checksum": {"cart": "snapshot"}, "personalizedProductPrices": [],
                        "email": "PRIVATE_FIXTURE"}
        self.cart = {"cart": {"222": {"id": 222, "title": "Existing item"}}, "checksum": "snapshot"}
        self.owned = ["333"]
        self.rows = [self.row("101", "Example"), self.row("102", "Example Deluxe", "pack"),
                     self.row("103", "Example Expansion", "dlc")]
        self.base = ["--query", "Example", "--product-id", "101"]

    def enter(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def row(self, pid, title, kind="game"):
        return {"id": pid, "slug": "example_" + pid, "title": title, "productType": kind,
                "productState": "default", "editions": [{"id": pid, "name": "Example edition"}],
                "price": {"finalMoney": {"amount": "6.00", "currency": "USD"},
                          "baseMoney": {"amount": "8.00", "currency": "USD"}, "discount": "-25%"}}

    def respond(self, args, **kwargs):
        self.assertEqual(args[:2], ["curl", "--disable"])
        self.assertNotIn("--location", args)
        self.assertNotIn("--cookie-jar", args)
        url = urlsplit(args[args.index("--url") + 1])
        self.assertEqual(url.scheme, "https")
        self.reads.append(url.path)
        if url.hostname == "catalog.gog.com":
            self.assertNotIn("--cookie", args)
            self.assertEqual(url.path, "/v1/catalog")
            query = parse_qs(url.query)
            self.assertEqual(query["query"], ["Example"])
            self.assertEqual(query["page"], ["1"])
            data = {"products": self.rows, "pages": 1}
        else:
            self.assertEqual(url.hostname, "embed.gog.com")
            self.assertEqual(args[args.index("--cookie")+1], self.jar)
            data = {"/cart": self.cart, "/userData.json": self.profile,
                    "/user/data/games": {"owned": self.owned}}[url.path]
        return subprocess.CompletedProcess(args, 0, (json.dumps(data)+"\n200").encode())

    def cli(self, *args):
        with patch.object(sys, "argv", ["store.py", *args]):
            result = store.main()
        self.assertNotIn("PRIVATE_FIXTURE", json.dumps(result))
        return result

    def test_public_search_never_uses_session(self):
        result = self.cli("search", "--query", "Example", "--country", "US", "--currency", "USD")
        self.assertEqual(self.reads, ["/v1/catalog"])
        self.assertEqual([p["product_type"] for p in result["products"]], ["game", "pack", "dlc"])
        self.assertTrue(all(p["owned"] is None and p["in_cart"] is None for p in result["products"]))
        self.assertEqual(result["products"][0]["price"]["discount_percent"], 25)

    def test_account_search(self):
        self.owned = [101]
        result = self.cli("search", "--query", "Example", "--account")
        self.assertEqual(result["market"], {"country": "US", "currency": "USD"})
        self.assertEqual([p["owned"] for p in result["products"]], [True, False, False])
        self.assertFalse(result["products"][0]["in_cart"])

    def test_user_handoff_and_subsequent_presence(self):
        review = self.cli("preview", *self.base)
        link = self.cli("link", *self.base, "--plan", review["plan"])
        self.assertEqual(link["add_to_cart_url"], "https://embed.gog.com/cart/add/101")
        self.assertEqual(link["status"], "awaiting_user_action")
        self.assertFalse(self.cli("check", "--product-id", "101")["in_cart"])
        # Only the fixture acts as the user opening the link.
        pid = urlsplit(link["add_to_cart_url"]).path.split("/")[-1]
        self.cart["cart"][pid] = {"id": pid, "title": "Example"}
        self.assertEqual(self.cli("check", "--product-id", pid)["status"], "present")
        self.assertEqual({i["product_id"] for i in self.cli("cart")["items"]}, {"101", "222"})
        duplicate = self.cli("link", *self.base, "--plan", review["plan"])
        self.assertEqual(duplicate["status"], "already_in_cart")
        self.assertNotIn("add_to_cart_url", duplicate)

    def test_quote_is_specific_to_price_selection_and_market(self):
        token = self.cli("preview", *self.base)["plan"]
        with self.assertRaises(Error):
            self.cli("link", "--query", "Example", "--product-id", "102", "--plan", token)
        self.rows[0]["price"]["finalMoney"]["amount"] = "5.00"
        with self.assertRaises(Error):
            self.cli("link", *self.base, "--plan", token)
        self.assertEqual(self.cli("preview", *self.base, "--country", "DE")["status"], "different_account_market")
        for pid in ("0", "101/102", "Example", "444"):
            with self.assertRaises(Error):
                self.cli("preview", "--query", "Example", "--product-id", pid)

    def test_missing_currency_free_owned_and_personalized(self):
        self.owned = ["101"]
        self.assertEqual(self.cli("preview", *self.base)["status"], "already_owned")
        self.owned.clear()
        self.profile["personalizedProductPrices"] = {"101": {}}
        self.assertNotIn("plan", self.cli("preview", *self.base))
        self.profile["personalizedProductPrices"] = []
        for price in (None, {"baseMoney": {"amount":"5","currency":"EUR"},
                             "finalMoney": {"amount":"4","currency":"EUR"}},
                      {"baseMoney": {"amount":"5","currency":"USD"},
                       "finalMoney": {"amount":"0","currency":"USD"}, "discount":"-100%"}):
            self.rows[0]["price"] = price
            self.assertEqual(self.cli("preview", *self.base)["status"], "no_eligible_paid_offer")

    def test_ambiguous_results_or_cart_snapshot(self):
        self.rows.append(self.rows[0])
        with self.assertRaises(Error):
            self.cli("preview", *self.base)
        self.cart["checksum"] = "changed"
        with self.assertRaises(Error):
            self.cli("check", "--product-id", "101")

    def test_signed_out_and_expired(self):
        self.profile["isLoggedIn"] = False
        with self.assertRaisesRegex(Error, "signed out"):
            self.cli("preview", *self.base)
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([],0,b"PRIVATE_FIXTURE\n403")):
            with self.assertRaisesRegex(Error, "denied"):
                self.cli("cart")

    def test_empty_cart_and_full_price(self):
        self.profile["checksum"]["cart"] = None
        self.cart["cart"] = []
        self.assertEqual(self.cli("cart")["items"], [])
        self.rows[0]["price"]["finalMoney"]["amount"] = "8.00"
        del self.rows[0]["price"]["discount"]
        quote = self.cli("preview", *self.base)
        self.assertEqual(quote["product"]["price"]["discount_percent"], 0)
