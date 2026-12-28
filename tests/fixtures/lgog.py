#!/usr/bin/env python3
"""Local stand-in for selected LGOGDownloader 3.21 commands. No network calls."""
import hashlib
import json
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

args = sys.argv[1:]
state = os.environ.get("GOG_FIXTURE", "ok")
with open(os.environ["GOG_TEST_LOG"], "a") as log:
    print(json.dumps(args), file=log)


def option(name):
    return args[args.index(name) + 1]


game = "example.game"
addon = "example_dlc"
payload = b"fixture"

def file(owner, file_id, name, display="Example installer", language=1):
    return {"id": file_id, "gamename": owner, "path": "/" + owner + "/" + name,
            "name": display, "size": "7", "platform": 4, "language": language}


def details():
    base = {"gamename": game, "title": "Example", "serials": "PRIVATE_TEST_VALUE",
            "installers": [file(game, "i0", "setup.sh"), file(game, "i1", "setup-1.bin"),
                           file(game, "f0", "setup-fr.sh", language=4)],
            "extras": [file(game, "e1", "manual.pdf", "Manual")],
            "dlcs": [{"gamename": addon, "title": "Expansion",
                      "installers": [file(addon, "d1", "expansion.sh")],
                      "extras": [file(addon, "e1", "guide.pdf", "Guide")]}]}
    if state == "duplicate":
        base["installers"].append(base["installers"][0])
    if state == "path":
        base["installers"][0]["path"] = "/example.game/../bad"
    if state == "collision":
        base["installers"][1]["path"] = "/example.game/SETUP.SH"
    if state == "unknown-size":
        base["installers"][0]["size"] = "unknown"
    if state == "low-space":
        base["installers"][0]["size"] = "999999999999999999"
    if state == "variants":
        base["installers"][1]["name"] = "Alternative"
    if state == "catalog-changed":
        base["installers"][0]["version"] = "new"
    if state in ("stale-size", "stale-bad-hash"):
        base["installers"][0]["size"] = "6"
    if state == "stale-extra":
        base["extras"][0]["size"] = "9"
    return base


if "--check-login-status" in args:
    if state in ("expired", "cli-failed"):
        print("PRIVATE_TEST_VALUE", file=sys.stderr)
        if state == "expired":
            print("Login status: Not logged in")
        sys.exit(1)
    print("Login status: Logged in")
elif "--list=games" in args:
    if state != "empty":
        print(game + " [2]\nexample_game_deluxe")
elif "--list=json" in args:
    assert option("--game") == r"^example\.game$" or state == "no-match"
    if state == "malformed":
        print("PRIVATE_TEST_VALUE invalid json")
    else:
        n = 0 if state == "no-match" else 2 if state == "ambiguous" else 1
        print(json.dumps([details()] * n))
elif "--download-file" in args:
    base, owner, fid = option("--download-file").split("/")
    assert base == r"example\.game" and owner in (game, addon)
    if state == "fail-second" and fid == "i1":
        print("PRIVATE_TEST_VALUE", file=sys.stderr)
        sys.exit(1)
    path = Path(option("--output-file"))
    if state != "missing-file":
        path.write_bytes(payload if state != "short" else b"x")
    if fid != "e1":
        xml = Path(option("--xml-directory")) / owner / (path.name + ".xml")
        xml.parent.mkdir(parents=True, exist_ok=True)
        md5 = "0" * 32 if state in ("bad-hash", "stale-bad-hash") else hashlib.md5(payload).hexdigest()
        attrs = {"md5": md5, "total_size": "6" if state == "wrong-xml-size" else "7",
                 "name": "other.bin" if state == "wrong-xml-name" else path.name}
        if state == "missing-xml-md5":
            del attrs["md5"]
        if state == "missing-xml-size":
            del attrs["total_size"]
        if state == "bad-xml-size":
            attrs["total_size"] = "-1"
        if state == "unavailable-xml":
            attrs["available"] = "0"
        xml.write_bytes(b"<file" if state == "broken-xml" else ET.tostring(ET.Element("file", attrs)))
else:
    sys.exit(2)

