# GOG Games

Search GOG.com for games and DLC, compare regional prices, inspect your cart and add or remove one requested edition. For games you own, preview offline installers, save a DLC or manual and verify the files later. This unofficial Agent Skill has no affiliation with GOG or CD PROJEKT.

## Requirements and sign-in

Public store search requires Python 3.9 or newer and curl on PATH. Install curl with `brew install curl` or `sudo apt install curl` if needed. Account reads and downloads use the LGOGDownloader 3.21 session on macOS or Linux. Windows is available as a target installer platform. Host testing covered macOS.

On macOS with Homebrew, run `brew install python lgogdownloader`. Linuxbrew provides the same formula. On Debian or Ubuntu, run `sudo apt install python3 lgogdownloader` and check `lgogdownloader --version`. Distribution versions vary. If yours predates 3.21, use Homebrew on Linux or the upstream build instructions. [Homebrew formula](https://formulae.brew.sh/formula/lgogdownloader/) · [LGOGDownloader source and build instructions](https://github.com/Sude-/lgogdownloader)

Sign in from your own terminal before asking an agent to access your library. Authentication information belongs in that terminal. Keep passwords, codes, cookies and redirect URLs out of chat.

```sh
lgogdownloader --login
lgogdownloader --check-login-status
```

## Install the skill

From the project where you want to use the skill, install the public repository with Node.js, npm and Git.

```sh
DISABLE_TELEMETRY=1 npx skills add longfin/gog-games --skill gog-games --agent codex
```

Substitute `claude-code` or `openclaw` for `codex` to choose another agent. For an existing authorized checkout, replace `longfin/gog-games` with its absolute local directory. The installer reads the root `SKILL.md`. [Skills CLI](https://github.com/vercel-labs/skills)

| Agent | Use in the installed workspace |
| --- | --- |
| Codex | Start a session and ask `$gog-games Find my GOG games with Linux installers.` |
| Claude Code | Run `/gog-games Find the manual for my selected edition.` |
| OpenClaw | Ask the workspace agent to use `gog-games` to preview an installer. Its execution environment needs access to the local CLI and GOG session. |

Local-source installation was tested with skills CLI 1.12.2 for all three agent targets. The command-line helpers were exercised directly. OpenClaw also supports a workspace copy at `skills/gog-games/`. [Codex skills](https://developers.openai.com/codex/skills) · [Claude Code skills](https://code.claude.com/docs/en/skills) · [OpenClaw skills](https://docs.openclaw.ai/tools/skills)

## Search the store and add one product

Run these commands from the installed skill directory. Use a search title and numeric product ID from the same result page. The example ID is synthetic.

```sh
python3 scripts/store.py search --query 'Example' --country US --currency USD
python3 scripts/store.py search --query 'Example' --account
python3 scripts/store.py cart
python3 scripts/store.py preview --query 'Example' --product-id 101
python3 scripts/store.py add --query 'Example' --product-id 101 --plan 'COPIED_FINGERPRINT'
```

The `add` command rechecks the account, exact offer, ownership and membership, sends one request through the existing website session, then reads the cart to confirm that the selected product and all previous items are present. An `unconfirmed` result calls for a read-only `cart` or `check --product-id 101` before taking any further action.

This is an unofficial integration with GOG's own storefront route. For a manual alternative, use `link` in place of `add`. That command only returns the URL for you to open yourself. [Regional pricing, credentials and cart support](references/store.md)

## Remove one cart item

List the cart and select the exact ID for the requested edition. The preview is read-only. Use its plan only when you want to remove that item.

```sh
python3 scripts/store.py cart
python3 scripts/store.py preview-remove --product-id 222
python3 scripts/store.py remove --product-id 222 --plan 'COPIED_REMOVAL_PLAN'
```

A changed cart requires a fresh preview. An absent target produces `already_absent` without sending a removal. After a single removal request, `removed` means both GOG's response and a separate account cart read contained exactly the expected remaining products. For `unconfirmed`, inspect the cart before deciding what to do next. Removal was tested with synthetic carts and network access disabled.

## Download and verify owned files

From the installed skill directory, replace `example_game` with the exact ID returned by the library. Every helper prints JSON. A preview estimates the required space from the catalog. After transfer, the helper records the actual byte count. When GOG supplies checksum XML for the file, both its size and MD5 must match. Without XML, the file must match the catalog size.

```sh
python3 scripts/library.py --query 'example'
python3 scripts/library.py --game-id 'example_game'
python3 scripts/download.py --game-id 'example_game' --platform linux --language en --dry-run
```

To save the previewed files, repeat the last command with `--plan 'COPIED_FINGERPRINT'` in place of `--dry-run`. To save a manual, use `--extra-id` with its catalog ID in both commands. Use `--dlc-id` for an expansion. Existing destinations are preserved. Run `python3 scripts/verify.py --game-id 'example_game' --dest '/path/from/download'` to check the bundle offline.

The default installer matches the host OS and user locale, with English as the fallback language. The default destination is under `~/Downloads/GOG` on macOS and `${XDG_DATA_HOME:-$HOME/.local/share}/gog-games` on Linux. Supply `--dest` to set the exact new bundle directory. [File selection, checksum coverage and native commands](references/lgogdownloader.md)

## Tests and license

Run `python3 -B -m unittest discover -s tests -v` from the source directory. The fixtures use a temporary local CLI and synthetic files. Tests require neither a GOG account nor network access.

The skill and helpers are distributed under the [MIT License](LICENSE).

