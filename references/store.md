# Store and cart

`scripts/store.py` returns JSON and uses curl for HTTPS. GOG's public catalog covers games, packs, DLC and extras. Store product IDs are numeric. The library and download helpers use ownership slugs.

| Command | Result |
| --- | --- |
| `search --query TEXT --country CC --currency CCC` | One catalog page with exact IDs, titles, edition names where available, product types and regional offers. Use `--page N` for more results. |
| `search --query TEXT --account` | Uses the signed-in country and currency and adds exact-ID ownership and cart membership. Public search returns null for both flags. |
| `cart` | Product IDs and titles in the authenticated cart. |
| `preview --query TEXT --product-id ID` | Reads the same catalog page and account state. An eligible offer includes a plan fingerprint. Repeat the search page and market options if used. |
| `link --query TEXT --product-id ID --plan PLAN` | Refreshes the selection and returns a single-product GOG add URL for the user. |
| `add --query TEXT --product-id ID --plan PLAN` | On an explicit request, adds one reviewed product through the authenticated website session and reads back the cart. |
| `preview-remove --product-id ID` | Returns the exact cart title and ID, edition or slug when supplied, the count of other items and a removal plan. |
| `remove --product-id ID --plan PLAN` | On an explicit request, rechecks the removal plan, sends one request and verifies the remaining cart. |
| `check --product-id ID` | Reads current membership. A present ID confirms cart contents at the time of the read. |

The price fields contain decimal amounts in the requested currency and GOG's advertised discount percentage. Missing prices and discount percentages are null. The complete store title identifies the edition when GOG supplies no separate edition name. A bundle's ownership flag applies to the bundle ID. A user may own some of its components separately.

Use the signed-in website market for an add link. The helper withholds links for owned or already carted products, other markets, unpriced or free offers, and recognized or uncertain personalized prices. The user can review any such offer on its product page. A catalog search, sale quote or generated link does not reserve a price. If the price changes before the user opens the link, they can inspect the current price on GOG.

## Account reads and support boundary

GOG documents adding individual titles through its storefront and store widget. LGOGDownloader 3.21 exposes a website session and library commands. Its CLI has no cart command. The Galaxy SDK documentation describes game-specific client credentials. During implementation we found no documented third-party write API for an arbitrary user's shopping cart. [GOG shopping FAQ](https://support.gog.com/hc/en-us/articles/360001948194-FAQ-Shopping-experience) · [GOG Store Widget](https://docs.gog.com/gog-widget/) · [GOG Galaxy SDK](https://docs.gog.com/galaxyapi/)

The public catalog at `catalog.gog.com/v1/catalog` and the authenticated reads at `embed.gog.com/userData.json`, `/user/data/games` and `/cart` are first-party website interfaces. Their response shapes can change. The helper passes LGOGDownloader's existing website cookie file directly to curl for the three fixed authenticated reads. The public catalog request carries no account cookies. The skill does not ask for authentication material or use browser cookie exports. If the website session is unavailable, report the status. [LGOGDownloader 3.21 session configuration](https://github.com/Sude-/lgogdownloader/blob/v3.21/main.cpp)

GOG's storefront menu uses a GET on the single-product `/cart/add/{product_id}` route on its embed host. The unofficial `add` command uses this website interface through the existing LGOGDownloader website session. It accepts an exact numeric ID, binds the preview to the account and reviewed offer, rechecks the cart, and sends at most one HTTPS request to the fixed add route. curl follows no redirects and performs no retries. The helper cannot reserve a price between review and addition. [GOG storefront menu client](https://menu-static.gog-statics.com/assets/js/v3/bundle_min.e4f07e7a.js)

An `added` result requires a successful response identifying the product and an independent matching-account cart read with the target present and every prior item preserved. A timeout, challenge, missing item or ambiguous result can leave the cart changed. Check `in_cart` and `previous_items_preserved`; null means unknown. Read the cart before considering manual action.

Removal uses the storefront client's GET on `/cart/remove/{product_id}` at the fixed HTTPS embed host. The removal fingerprint binds the action, account, market, exact product ID, full cart snapshot and GOG cart checksum. The helper reads the cart through the checked session immediately before sending. A changed plan or ambiguous cart stops the request. Because the website has no atomic compare-and-remove operation exposed in its client, another session may change the cart during the request. The helper compares both the server acknowledgment and an independent same-account read against the expected remaining cart. An unexpected result returns `unconfirmed`, including `in_cart` and `other_items_preserved` when observable. Inspect with a read-only command. There is no bulk removal, retry, automatic restoration, order or payment operation. The route was confirmed in the storefront client and exercised only in isolated fixture tests. [GOG storefront menu client](https://menu-static.gog-statics.com/assets/js/v3/bundle_min.e4f07e7a.js)

For the manual flow, `link` only prints a URL. Present it as code for the user to copy into their signed-in browser. Avoid fetching or unfurling it. When a session expires or access is blocked, the user can inspect their cart and use the official product page themselves. Automated tests exercise writes and failure cases against synthetic fixtures.
