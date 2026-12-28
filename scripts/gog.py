"""Shared CLI and catalog handling for LGOGDownloader 3.21."""
import argparse
import hashlib
import json
import locale
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

SLUG = r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
PLATFORMS = ("windows", "mac", "linux")
LANGUAGES = ("en de fr pl ru cn cz es hu it jp tr pt ko nl sv no da fi br sk bl uk "
             "es_mx ar ro he th").split()
RECEIPT = "gog-receipt.json"


class Error(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def parse_args(self):
        options = [arg.partition("=")[0] for arg in sys.argv[1:] if arg.startswith("--")]
        if len(options) != len(set(options)):
            raise Error("Each option accepts one selection per invocation.")
        return super().parse_args()

    def error(self, message):
        raise Error("Invalid arguments. See --help for accepted options.")


def run_cli(action):
    try:
        result = action()
        print(json.dumps(result, indent=2))
    except Error as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, TypeError, UnicodeError):
        print('{"error":"Malformed metadata or receipt."}', file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        print(json.dumps({"error": "Filesystem or process error.", "errno": exc.errno}), file=sys.stderr)
        sys.exit(1)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(SLUG, value):
        raise Error("Expected one exact game, DLC or file ID from the catalog.")
    return value


def filename(value):
    if (not isinstance(value, str) or not value or value.startswith(".")
            or value.endswith((" ", ".")) or value.casefold() == RECEIPT
            or re.search(r'[\x00-\x1f\x7f\\/:*?"<>|&=#]', value)):
        raise Error("Unsafe or reserved filename in metadata.")
    return value


def invoke(args, *, transfer=False):
    try:
        proc = subprocess.run(
            ["lgogdownloader", *args, "--no-color", "--no-window-progress", "--verbosity", "-1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL if transfer else subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=None if transfer else 300, start_new_session=True,
        )
    except FileNotFoundError:
        raise Error("Install lgogdownloader and ensure it is on PATH.") from None
    except subprocess.TimeoutExpired:
        raise Error("LGOGDownloader metadata request timed out.") from None
    data = (proc.stdout or b"").decode("utf-8", errors="replace")
    if "--check-login-status" in args:
        if "Login status: Not logged in" in data.splitlines():
            raise Error("GOG session is signed out. Run lgogdownloader --login in your own terminal.")
        if proc.returncode or "Login status: Logged in" not in data.splitlines():
            raise Error("Could not determine GOG login status.")
    elif proc.returncode:
        raise Error(f"LGOGDownloader operation failed (exit {proc.returncode}). Check your session and connection.")
    return data


def login_status():
    invoke(["--check-login-status"])


def shelf(query, target):
    login_status()
    result = []
    for line in invoke(["--list=games", "--platform", target, "--include", "bi"]).splitlines():
        if line.strip():
            match = re.fullmatch(rf"({SLUG})(?: \[\d+\])?", line)
            if not match:
                raise Error("Unexpected LGOGDownloader library output.")
            if query.casefold() in match[1].casefold():
                result.append(match[1])
    return {"game_ids": result}


def members(node, key):
    value = node.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise Error("Unexpected LGOGDownloader catalog format.")
    return value


def decoded(mask, names):
    if type(mask) is not int or mask <= 0:
        raise Error("Missing platform or language metadata.")
    return [name for i, name in enumerate(names) if mask & (1 << i)]


def size(value):
    if not re.fullmatch(r"[0-9]{1,19}", str(value)) or int(value) <= 0:
        raise Error("Missing or invalid file size.")
    return int(value)


def catalog(game):
    game = identifier(game)
    login_status()
    raw = invoke(["--list=json", "--game", "^" + re.escape(game) + "$", "--platform", "all",
                  "--language", "all", "--include", "all", "--no-duplicate-handling"])
    games = json.loads(raw)
    if (not isinstance(games, list) or len(games) != 1 or not isinstance(games[0], dict)
            or games[0].get("gamename") != game):
        raise Error("Expected exactly one matching game. Check the ID with library.py.")
    files = []
    owners = set()
    for node in [games[0], *members(games[0], "dlcs")]:
        owner = identifier(node["gamename"])
        if owner in owners:
            raise Error("Duplicate game or DLC ID in catalog.")
        owners.add(owner)
        for group in ("installers", "extras", "patches", "languagepacks"):
            for item in members(node, group):
                if item["gamename"] != owner:
                    raise Error("Unexpected file owner in catalog.")
                path = item["path"]
                if not isinstance(path, str) or any(p == ".." for p in path.split("/")) or re.search(r"[?#\\]", path):
                    raise Error("Unexpected file path in catalog.")
                entry = {"owner": owner, "kind": group, "id": identifier(item["id"]),
                         "filename": filename(path.split("/")[-1]), "bytes": size(item["size"]),
                         "name": item["name"], "version": item.get("version", "")}
                if group != "extras":
                    entry["platforms"] = decoded(item["platform"], PLATFORMS)
                    entry["languages"] = decoded(item["language"], LANGUAGES)
                files.append(entry)
    return {"game_id": game, "title": games[0]["title"], "files": files}


def preferences(language):
    if language is not None:
        return [language]
    loc = next((os.environ[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)),
               locale.getlocale()[0] or "en")
    tag = loc.split(".")[0].split("@")[0].lower().replace("-", "_")
    lang = tag.split("_")[0]
    aliases = {"ja": "jp", "zh": "cn", "cs": "cz", "nb": "no", "nn": "no", "bg": "bl",
               "pt_br": "br", "es_mx": "es_mx", "es_419": "es_mx"}
    lang = aliases.get(tag, aliases.get(lang, lang))
    return [lang, "en"] if lang in LANGUAGES and lang != "en" else ["en"]


def host_platform():
    return {"Darwin": "mac", "Linux": "linux", "Windows": "windows"}.get(platform.system())


def destination_root():
    if host_platform() == "linux":
        xdg = Path(os.getenv("XDG_DATA_HOME") or "")
        return (xdg if xdg.is_absolute() else Path.home()/".local/share") / "gog-games"
    return Path.home() / "Downloads" / "GOG"


def hashes(path):
    sha = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(block)
            md5.update(block)
    return sha.hexdigest(), md5.hexdigest()

