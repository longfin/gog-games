# LGOGDownloader reference

The wrappers target the 3.21 CLI. Use the binary named `lgogdownloader`. The short name `gog` is used by unrelated tools. [Upstream CLI and source](https://github.com/Sude-/lgogdownloader/tree/v3.21)

## Read the catalog

`--list=games` returns ownership slugs with optional update counts. `library.py --query` searches these slugs literally and ignores case. Inspect one confirmed slug with `--game-id`. The wrapper builds an escaped, anchored `--game` expression and requires exactly one identical result. It returns title, owner, file ID, filename, label, byte count and available installer platforms and languages. Raw catalog responses may contain serials and download links. Share the wrapper's selected fields.

Native read-only example for the literal slug `sample.game`:

```sh
lgogdownloader --list=json --game '^sample\.game$' --platform all --language all --include 'bi,di' --no-color
```

| Content | Native include | Wrapper selection |
| --- | --- | --- |
| Base installers | `bi` | Default |
| DLC installers | `di` | `--dlc-id` with the exact owner |
| Base or DLC extras | `be`, `de` | One `--extra-id`, plus `--dlc-id` for a DLC extra |
| Patches or language packs | `bp`, `dp`, `bl`, `dl` | Listed for inspection |

## Choose a download

Use one platform and one language per installer bundle. `--platform mac|linux|windows` overrides host detection. `--language` accepts one LGOGDownloader short code (see `--help`). Without an override, the helper tries the message locale and then English. A requested language or platform that has no installer yields an error. Catalog language refers to the installer, and the game may support additional languages.

For a single manual, use its exact extra ID and owner. Extras have no reliable installer platform or language fields. Check the label and filename when several translations are offered. For installers the plan includes every matching file, including companion .bin files. Use `--installer-name` and `--version` to distinguish alternative sets. Catalog completeness depends on LGOGDownloader and GOG.

A dry run returns the resolved destination, per-file size estimates, estimated total bytes, free bytes on the destination volume and a plan fingerprint. By default the bundle path below the host's download root is `<game>/<base-or-dlc>/<platform>-<language>` or `<game>/<base-or-dlc>/extra-<id>`. Supply `--dest` to choose any new directory, including a path with spaces. The transfer refreshes the catalog, compares the plan, and passes a single file ID to each `--download-file` invocation. It stages the bundle on the destination volume, checks all files, and claims the final directory only after success. Use a new destination for another version.

## Understand verification

The preview and free-space check use catalog estimates. A transfer can need more space. When LGOGDownloader saves checksum XML for the selected file, the helper checks its filename, total_size and MD5. A file can differ from the catalog estimate if it matches both the XML size and digest. Invalid XML or a failed check aborts the transfer. When the XML is absent, the file must match the catalog size, and verification records only a local SHA-256 baseline.

The transfer result reports the catalog estimate in `catalog_total_bytes` and the saved size in `total_bytes`. Each receipt entry stores `catalog_bytes`, the actual `bytes`, a local SHA-256 and the GOG MD5 when available. Offline verification checks the actual size and recorded digests. It does not authenticate the receipt or check whether GOG has since released a new version.

A failed helper exits nonzero. Operational errors go to stderr as JSON. Offline verification returns per-file results on stdout, including on mismatch. No helper invokes repair, launches an installer or manages cloud saves. If interrupted abruptly, an incomplete hidden staging directory may remain under the destination parent.

For an existing LGOGDownloader-native installation, use `--status --no-fast-status-check` with the original directory, layout, exact escaped game filter, platform, language and content flags. Status codes include `ND` (missing), `FS` (size mismatch), `MD5` (hash mismatch) and `OK`. Native status may report OK when no remote checksum is available. Wrapper bundles use their own receipt and layout.

