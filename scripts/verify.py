"""Verify every file of a saved GOG bundle offline."""
import json
import re
from pathlib import Path

from gog import Error, Parser, RECEIPT, filename, hashes, identifier, run_cli, size


def verify(directory, game):
    identifier(game)
    receipt = directory / RECEIPT
    if not receipt.is_file() or receipt.is_symlink():
        raise Error("Missing or invalid bundle receipt.")
    data = json.loads(receipt.read_text(encoding="utf-8"))
    if data["format"] != 1 or data["game_id"] != game:
        raise Error("Receipt format or game ID does not match.")
    files = data["files"]
    if not isinstance(files, list) or not files:
        raise Error("Empty or invalid receipt.")
    results = []
    names = set()
    for entry in files:
        name = filename(entry["filename"])
        expected = entry["gog_md5"]
        if (name in names or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])
                or (expected is not None and not re.fullmatch("[0-9a-f]{32}", expected))):
            raise Error("Malformed receipt entry.")
        names.add(name)
        path = directory / name
        count = size(entry["bytes"])
        if path.is_symlink() or not path.is_file():
            status = "missing_or_not_regular"
        elif path.stat().st_size != count:
            status = "size_mismatch"
        else:
            sha, md5 = hashes(path)
            if sha != entry["sha256"] or (expected and md5 != expected):
                status = "checksum_mismatch"
            else:
                status = "gog_md5_and_local_sha256" if expected else "local_sha256_only"
        results.append({"filename": name, "status": status})
    ok = all(f["status"] in {"gog_md5_and_local_sha256", "local_sha256_only"} for f in results)
    return {"ok": ok, "game_id": game, "files": results}


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.dest.expanduser(), args.game_id)
    if not result["ok"]:
        print(json.dumps(result, indent=2))
        raise SystemExit(1)
    return result


if __name__ == "__main__":
    run_cli(main)

