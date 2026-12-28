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
        self.write = None
        self.profile = {"isLoggedIn": True, "userId": "90001", "country": "US", "selectedCurrency": {"code": "USD"},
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
        self.assertEqual(args[args.index("--retry") + 1], "0")
        self.assertEqual(args[args.index("--max-redirs") + 1], "0")
        self.assertEqual(args[args.index("--proto") + 1], "=https")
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
            if kwargs.get("pass_fds"):
                fd, = kwargs["pass_fds"]
                self.assertEqual(args[args.index("--cookie")+1], f"/dev/fd/{fd}")
                self.assertTrue(os.path.samestat(os.fstat(fd), os.stat(self.jar)))
            else:
                self.assertEqual(args[args.index("--cookie")+1], self.jar)
            if url.path in {"/cart/add/101", "/cart/remove/222"}:
                self.assertEqual(url.geturl(), "https://embed.gog.com" + url.path)
                self.assertTrue(kwargs["pass_fds"])
                self.assertIn("--http1.1", args)
                self.assertIsNotNone(self.write, "Read-only flow attempted a write")
                return self.write(args)
            data = {"/cart": self.cart, "/userData.json": self.profile,
                    "/user/data/games": {"owned": self.owned}}[url.path]
        return subprocess.CompletedProcess(args, 0, (json.dumps(data)+"\n200").encode())

    def cli(self, *args):
        with patch.object(sys, "argv", ["store.py", *args]):
            result = store.main()
        self.assertNotIn("PRIVATE_FIXTURE", json.dumps(result))
        self.assertNotIn("90001", json.dumps(result))
        return result

    def accept(self, args):
        self.cart["cart"]["101"] = {"id": "101", "title": "Example"}
        return subprocess.CompletedProcess(args, 0, (json.dumps(self.cart) + "\n200").encode())

    def add(self, token):
        return self.cli("add", *self.base, "--plan", token)

    def preview_remove(self):
        return self.cli("preview-remove", "--product-id", "222")

    def remove(self, token):
        return self.cli("remove", "--product-id", "222", "--plan", token)

    def accept_removal(self, args):
        self.cart["cart"].pop("222")
        return subprocess.CompletedProcess(args, 0, (json.dumps(self.cart) + "\n200").encode())

    def test_remove_one_reviewed_edition_and_preserve_other_edition(self):
        self.cart["cart"]["222"].update(title="Example Deluxe", edition="Deluxe")
        self.cart["cart"]["444"] = {"id": 444, "title": "Example Standard"}
        preview = self.preview_remove()
        self.assertEqual(self.reads, ["/cart", "/userData.json"])
        self.assertEqual(preview["product"]["edition"], "Deluxe")
        self.assertEqual(preview["other_item_count"], 1)
        self.write = self.accept_removal
        result = self.remove(preview["plan"])
        self.assertEqual(result["status"], "removed")
        self.assertTrue(result["other_items_preserved"])
        self.assertFalse(result["in_cart"])
        self.assertEqual(self.reads[-3:], ["/cart/remove/222", "/cart", "/userData.json"])
        self.assertEqual(set(self.cart["cart"]), {"444"})
        self.assertEqual(self.remove(preview["plan"])["status"], "already_absent")
        self.assertNotIn("plan", self.preview_remove())
        self.assertEqual(self.reads.count("/cart/remove/222"), 1)

    def test_remove_last_item_by_its_exact_id(self):
        self.write = self.accept_removal
        self.assertEqual(self.remove(self.preview_remove()["plan"])["status"], "removed")
        self.assertEqual(self.cli("cart")["items"], [])

    def test_remove_plan_binds_action_id_account_and_cart(self):
        token = self.preview_remove()["plan"]
        other_action = self.cli("preview", *self.base)["plan"]
        with self.assertRaises(Error):
            self.remove(other_action)
        self.cart["cart"]["444"] = {"id": "444", "title": "Example Standard"}
        with self.assertRaises(Error):
            self.remove(token)
        with self.assertRaises(Error):
            self.cli("remove", "--product-id", "444", "--plan", self.preview_remove()["plan"])
        self.cart["cart"].pop("444")
        self.profile["userId"] = "90002"
        with self.assertRaises(Error):
            self.remove(token)
        self.profile["userId"] = "90001"
        self.profile["checksum"]["cart"] = self.cart["checksum"] = "changed"
        with self.assertRaises(Error):
            self.remove(token)
        token = self.preview_remove()["plan"]
        self.cart["cart"]["222"]["title"] = "Different edition"
        with self.assertRaises(Error):
            self.remove(token)
        self.assertNotIn("/cart/remove/222", self.reads)

    def test_remove_requires_unambiguous_authenticated_single_id(self):
        for pid in ("", "222/444", "all", "Existing item"):
            with self.assertRaises(Error):
                self.cli("remove", "--product-id", pid, "--plan", "invalid")
        self.assertFalse(self.reads)
        self.cart["cart"] = [self.cart["cart"]["222"]] * 2
        with self.assertRaises(Error):
            self.preview_remove()
        self.cart["cart"] = self.cart["cart"][:1]
        self.profile.pop("userId")
        with self.assertRaises(Error):
            self.remove("invalid")
        self.profile["isLoggedIn"] = False
        with self.assertRaisesRegex(Error, "signed out"):
            self.remove("invalid")
        self.assertNotIn("/cart/remove/222", self.reads)

    def test_remove_rejects_ambiguous_responses_and_never_retries(self):
        token = self.preview_remove()["plan"]
        for code, payload in ((0, b"\n302"), (0, b"denied\n403"), (28, b"\n000"),
                              (0, b"<login>\n200"), (0, b'{"cart":null}\n200'),
                              (0, b'{"cart":[]}\n200')):
            with self.subTest(code=code, payload=payload):
                self.reads.clear()
                self.write = lambda args: subprocess.CompletedProcess(args, code, payload)
                result = self.remove(token)
                self.assertEqual(result["status"], "unconfirmed")
                self.assertTrue(result["in_cart"])
                self.assertEqual(self.reads.count("/cart/remove/222"), 1)

    def test_remove_checks_other_items_and_handles_failed_readback(self):
        self.cart["cart"]["444"] = {"id": "444", "title": "Example Standard"}
        def lose_other(args):
            response = self.accept_removal(args)
            del self.cart["cart"]["444"]
            return response
        self.write = lose_other
        result = self.remove(self.preview_remove()["plan"])
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(result["other_items_preserved"])
        self.assertFalse(result["in_cart"])
        for failure in ("switch", "expire"):
            self.profile.update(isLoggedIn=True, userId="90001")
            self.cart["cart"]["222"] = {"id": "222", "title": "Existing item"}
            def change_session(args):
                self.profile.update(userId="90002", isLoggedIn=failure != "expire")
                return self.accept_removal(args)
            self.write = change_session
            result = self.remove(self.preview_remove()["plan"])
            self.assertEqual(result["status"], "unconfirmed")
            self.assertIsNone(result["in_cart"])
            self.assertIsNone(result["other_items_preserved"])

    def test_observed_absence_alone_cannot_confirm_removal(self):
        for scenario in ("bad_acknowledgment", "concurrent_addition"):
            self.cart["cart"] = {"222": {"id": "222", "title": "Existing item"}}
            def uncertain(args):
                acknowledgment = self.accept_removal(args)
                if scenario == "bad_acknowledgment":
                    return subprocess.CompletedProcess(args, 0, b"<login>\n200")
                self.cart["cart"]["444"] = {"id": "444", "title": "Concurrent item"}
                return acknowledgment
            self.write = uncertain
            self.reads.clear()
            result = self.remove(self.preview_remove()["plan"])
            self.assertEqual(result["status"], "unconfirmed")
            self.assertFalse(result["in_cart"])
            self.assertTrue(result["other_items_preserved"])
            self.assertEqual(self.reads.count("/cart/remove/222"), 1)

    def test_explicit_add_confirms_membership_and_preservation(self):
        token = self.cli("preview", *self.base)["plan"]
        self.write = self.accept
        result = self.add(token)
        self.assertEqual(result["status"], "added")
        self.assertTrue(result["in_cart"] and result["previous_items_preserved"])
        self.assertEqual(self.reads[-3:], ["/cart/add/101", "/cart", "/userData.json"])
        self.assertEqual(self.add(token)["status"], "already_in_cart")
        self.assertEqual(self.reads.count("/cart/add/101"), 1)

    def test_add_rechecks_account_and_offer(self):
        token = self.cli("preview", *self.base)["plan"]
        self.profile["userId"] = "90002"
        with self.assertRaises(Error):
            self.add(token)
        self.profile["userId"] = "90001"
        self.rows[0]["price"]["finalMoney"]["amount"] = "5.00"
        with self.assertRaises(Error):
            self.add(token)
        self.profile.pop("userId")
        token = self.cli("preview", *self.base)["plan"]
        with self.assertRaisesRegex(Error, "manual link"):
            self.add(token)
        self.assertNotIn("/cart/add/101", self.reads)

    def test_add_stops_if_account_switches_during_preflight(self):
        token = self.cli("preview", *self.base)["plan"]
        user, cart = store.cart_state()
        switched = dict(user, account="90002")
        with patch.object(store, "cart_state", side_effect=[(user, cart), (switched, cart)]):
            with self.assertRaises(Error):
                self.add(token)
        self.assertNotIn("/cart/add/101", self.reads)

    def test_ambiguous_add_is_never_retried(self):
        token = self.cli("preview", *self.base)["plan"]
        for body, exitcode in ((b"PRIVATE_FIXTURE\n302", 0), (b"PRIVATE_FIXTURE\n403", 0),
                               (b"PRIVATE_FIXTURE\n429", 0), (b"\n000", 28),
                               (b"<login>PRIVATE_FIXTURE\n200", 0), (b'{"cart":{}}\n200', 0)):
            with self.subTest(body=body):
                self.reads.clear()
                self.write = lambda args: subprocess.CompletedProcess(args, exitcode, body)
                result = self.add(token)
                self.assertEqual(result["status"], "unconfirmed")
                self.assertFalse(result["in_cart"])
                self.assertEqual(self.reads.count("/cart/add/101"), 1)

    def test_add_refuses_session_file_replacement(self):
        token = self.cli("preview", *self.base)["plan"]
        read_cart = store.cart_state
        calls = []
        def rotated_cart(fd=None):
            state = read_cart(fd)
            calls.append(True)
            if len(calls) == 2:
                replacement = Path(self.jar).with_name("replacement")
                replacement.write_text("new session")
                replacement.replace(self.jar)
            return state
        with patch.object(store, "cart_state", side_effect=rotated_cart):
            with self.assertRaises(Error):
                self.add(token)
        self.assertNotIn("/cart/add/101", self.reads)

    def test_add_blocks_unsafe_or_ineligible_selection(self):
        token = self.cli("preview", *self.base)["plan"]
        for pid in ("101/102", "https://elsewhere.invalid", ""):
            with self.assertRaises(Error):
                self.cli("add", "--query", "Example", "--product-id", pid, "--plan", token)
        self.assertEqual(self.cli("add", *self.base, "--currency", "EUR", "--plan", token)["status"],
                         "different_account_market")
        self.owned.append("101")
        self.assertEqual(self.add(token)["status"], "already_owned")
        self.owned.remove("101")
        self.rows[0]["price"]["finalMoney"]["amount"] = "0"
        self.assertEqual(self.add(token)["status"], "no_eligible_paid_offer")
        self.assertNotIn("/cart/add/101", self.reads)

    def test_add_handles_failed_readback_after_accepted_request(self):
        token = self.cli("preview", *self.base)["plan"]
        def expire(args):
            self.profile["isLoggedIn"] = False
            return self.accept(args)
        self.write = expire
        result = self.add(token)
        self.assertEqual(result["status"], "unconfirmed")
        self.assertIsNone(result["in_cart"])
        self.assertIsNone(result["previous_items_preserved"])
        self.assertEqual(self.reads.count("/cart/add/101"), 1)

    def test_add_requires_independent_readback(self):
        token = self.cli("preview", *self.base)["plan"]
        self.write = lambda args: subprocess.CompletedProcess(args, 0, b'{"cart":[{"id":"101"}]}\n200')
        self.assertEqual(self.add(token)["status"], "unconfirmed")
        def lose_previous(args):
            self.cart["cart"].clear()
            return self.accept(args)
        self.write = lose_previous
        result = self.add(token)
        self.assertTrue(result["in_cart"])
        self.assertFalse(result["previous_items_preserved"])
        self.assertEqual(result["status"], "unconfirmed")

    def test_add_does_not_attribute_another_accounts_cart(self):
        token = self.cli("preview", *self.base)["plan"]
        def switch_account(args):
            self.profile["userId"] = "90002"
            return self.accept(args)
        self.write = switch_account
        result = self.add(token)
        self.assertEqual(result["reason"], "account_changed")
        self.assertIsNone(result["in_cart"])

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
