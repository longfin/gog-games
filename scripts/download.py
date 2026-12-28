"""Preview or save a single confirmed GOG selection."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

from gog import (Error, LANGUAGES, PLATFORMS, Parser, RECEIPT, catalog, destination_root,
                 hashes, host_platform, identifier, invoke, preferences, run_cli)


def select(args, details):
    owner = args.dlc_id if args.dlc_id is not None else args.game_id
    owned = [f for f in details["files"] if f["owner"] == owner]
    if args.extra_id is not None:
        selected = [f for f in owned if f["kind"] == "extras" and f["id"] == args.extra_id]
        if len(selected) != 1:
            raise Error("Expected one extra with that exact ID and owner.")
        target = language = None
    else:
        target = args.platform or host_platform()
        if not target:
            raise Error("Unknown host platform. Supply --platform.")
        candidates = [f for f in owned if f["kind"] == "installers" and target in f["platforms"]]
        if args.installer_name is not None:
            candidates = [f for f in candidates if f["name"] == args.installer_name]
        if args.version is not None:
            candidates = [f for f in candidates if f["version"] == args.version]
        for language in preferences(args.language):
            selected = [f for f in candidates if language in f["languages"]]
            if selected:
                break
        else:
            raise Error("No installers for this selection. Inspect the edition, platform and languages.")
        if len({(f["name"], f["version"]) for f in selected}) != 1:
            raise Error("Multiple installer sets match. Choose --installer-name and/or --version.")
    names = set()
    for f in selected:
        if sum(row["id"] == f["id"] for row in owned) != 1:
            raise Error("Ambiguous file ID in this product.")
        key = unicodedata.normalize("NFD", f["filename"]).casefold()
        if key in names:
            raise Error("Multiple selected files would have the same name.")
        names.add(key)
    return {"game_id": args.game_id, "owner": owner, "platform": target, "language": language,
            "files": sorted(selected, key=lambda f: f["id"])}


def check_space(destination, needed):
    parent = destination.parent
    while not parent.exists():
        parent = parent.parent
    if not parent.is_dir():
        raise Error("A destination ancestor is not a directory.")
    free = shutil.disk_usage(parent).free
    if free < needed:
        raise Error(f"Insufficient disk space. Need {needed} bytes, {free} available.")
    return free


def checksum_metadata(xml, filename):
    if xml.is_symlink():
        raise Error("Invalid GOG checksum XML file.")
    if not xml.exists():
        return None
    if not xml.is_file():
        raise Error("Invalid GOG checksum XML file.")
    try:
        root = ET.parse(xml).getroot()
    except (ET.ParseError, LookupError):
        raise Error("Invalid GOG checksum XML.") from None
    count = root.get("total_size", "")
    md5 = root.get("md5", "").lower()
    if (root.tag != "file" or root.get("name") != filename
            or root.get("available", "1").lower() not in {"1", "true"}
            or not re.fullmatch(r"[0-9]{1,19}", count) or int(count) == 0
            or not re.fullmatch(r"[0-9a-f]{32}", md5)):
        raise Error("Invalid GOG checksum metadata for the selected file.")
    return int(count), md5


def download(plan, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".gog-staging-", dir=dest.parent) as temp:
        stage = Path(temp) / "files"
        stage.mkdir()
        xml_dir = Path(temp) / "checksums"
        for f in plan["files"]:
            path = stage / f["filename"]
            # 3.21 anchors the first component as a regex internally. Its three-part
            # form also compares the middle component literally to the file owner.
            remote_id = "/".join((re.escape(plan["game_id"]), plan["owner"], f["id"]))
            invoke(["--download-file", remote_id, "--output-file", str(path),
                    "--directory", str(stage), "--xml-directory", str(xml_dir),
                    "--platform", "all", "--language", "all", "--include", "all"], transfer=True)
            if not path.is_file() or path.is_symlink():
                raise Error("Downloaded file missing or not regular. No bundle saved.")
            xml = xml_dir / plan["owner"] / (path.name + ".xml")
            metadata = checksum_metadata(xml, path.name)
            catalog_bytes = f["bytes"]
            expected_bytes, expected_md5 = metadata if metadata is not None else (catalog_bytes, None)
            actual_bytes = path.stat().st_size
            if actual_bytes != expected_bytes:
                source = "GOG checksum XML" if metadata is not None else "catalog (no GOG checksum XML)"
                raise Error(f"File size mismatch with {source}. No bundle saved.")
            sha, md5 = hashes(path)
            if expected_md5 is not None and md5 != expected_md5:
                raise Error("GOG checksum mismatch. No bundle saved.")
            f.update(bytes=actual_bytes, catalog_bytes=catalog_bytes, sha256=sha, gog_md5=expected_md5)
        (stage / RECEIPT).write_text(json.dumps({"format": 1, **plan}, indent=2) + "\n", encoding="utf-8")
        # Only replace the empty directory just reserved by this invocation. A
        # concurrent saver or an existing version wins the exclusive mkdir.
        try:
            dest.mkdir()
        except FileExistsError:
            raise Error("Destination exists. Choose a new directory.") from None
        try:
            stage.replace(dest)
        except OSError:
            dest.rmdir()
            raise


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--dlc-id", help="Exact DLC owner; defaults to base game")
    parser.add_argument("--extra-id", help="One exact extra ID, including a manual")
    parser.add_argument("--platform", choices=PLATFORMS)
    parser.add_argument("--language", choices=LANGUAGES)
    parser.add_argument("--installer-name")
    parser.add_argument("--version")
    parser.add_argument("--dest", type=Path, help="Exact new directory for this bundle")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--plan", help="Plan fingerprint from the matching dry run")
    args = parser.parse_args()
    for value in (args.game_id, args.dlc_id, args.extra_id):
        if value is not None:
            identifier(value)
    if args.extra_id is not None and any(v is not None for v in
            (args.platform, args.language, args.installer_name, args.version)):
        raise Error("Extras use an exact file ID. Installer filters do not apply.")
    plan = select(args, catalog(args.game_id))
    suffix = ("extra-" + args.extra_id if args.extra_id is not None else
              plan["platform"] + "-" + plan["language"])
    default = destination_root() / args.game_id / (args.dlc_id or "base") / suffix
    requested = (args.dest if args.dest is not None else default).expanduser()
    if requested.is_symlink() or requested.exists():
        raise Error("Destination already exists. Choose a new directory or use verify.py.")
    dest = requested.resolve()
    plan["destination"] = str(dest)
    token = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    estimate = sum(f["bytes"] for f in plan["files"])
    free = check_space(dest, estimate)
    if not args.dry_run:
        if args.plan != token:
            raise Error("Plan changed or fingerprint is invalid. Preview this selection again.")
        download(plan, dest)
    return {"dry_run": args.dry_run, "plan": token, "catalog_total_bytes": estimate,
            "total_bytes": sum(f["bytes"] for f in plan["files"]), "free_bytes": free, **plan}


if __name__ == "__main__":
    run_cli(main)

