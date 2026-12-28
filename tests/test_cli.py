import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import gog


class Commands(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        work = Path(self.temp.name)
        self.dest = work / "with spaces" / "bundle"
        self.log = work / "log"
        self.log.touch()
        exe = work / "lgogdownloader"
        shutil.copy(ROOT / "tests/fixtures/lgog.py", exe)
        exe.chmod(0o700)
        self.env = {**os.environ, "PATH": str(work) + os.pathsep + os.environ["PATH"],
                    "LC_ALL": "C", "GOG_TEST_LOG": str(self.log), "PYTHONDONTWRITEBYTECODE": "1"}
        self.base = ["--game-id", "example.game", "--dest", str(self.dest)]

    def cli(self, tool, args, state="ok", ok=True):
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / (tool + ".py")), *args],
                              capture_output=True, text=True, env={**self.env, "GOG_FIXTURE": state})
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        self.assertNotIn("PRIVATE_TEST_VALUE", proc.stdout + proc.stderr)
        return json.loads(proc.stdout or proc.stderr)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def preview(self, *args, state="ok", ok=True):
        return self.cli("download", [*self.base, "--dry-run", *args], state, ok)

    def transfer(self, *args, state="ok", ok=True):
        plan = self.preview(*args, state=state)["plan"]
        return self.cli("download", [*self.base, "--plan", plan, *args], state, ok)

    def test_library(self):
        self.assertEqual(self.cli("library", ["--query", ".GAME"])["game_ids"], ["example.game"])
        self.assertEqual(self.cli("library", ["--query", ".*"])["game_ids"], [])
        self.assertEqual(self.cli("library", [], "empty")["game_ids"], [])
        data = self.cli("library", self.base[:2])
        self.assertEqual({f["owner"] for f in data["files"]}, {"example.game", "example_dlc"})

    def test_auth_and_errors_redacted(self):
        for state in ("expired", "cli-failed"):
            self.cli("library", [], state, False)
        self.assertTrue(all("--check-login-status" in args for args in self.calls()))
        self.cli("library", self.base[:2], "malformed", False)

    def test_missing_and_unsafe_ids(self):
        for args in ([], ["--game-id", ""], ["--game-id", ".*"], ["--game-id", "x,y"],
                     ["--game-id", "../x"], ["--game-id", "-a"], [*self.base, "--extra-id", "a/b"],
                     [*self.base, "--game-id=second"]):
            self.cli("download", ["--dry-run", *args], ok=False)
        self.assertFalse(self.calls())

    def test_reject_invalid_catalog(self):
        for state in ("no-match", "ambiguous", "duplicate", "collision", "path", "unknown-size",
                      "low-space", "variants"):
            with self.subTest(state=state):
                self.preview("--platform", "linux", state=state, ok=False)
        self.assertFalse(any("--download-file" in args for args in self.calls()))
        self.assertFalse(self.dest.parent.exists())

    def test_split_and_changed_plan(self):
        flags = ["--platform", "linux", "--language", "en"]
        preview = self.preview(*flags)
        self.assertEqual(preview["total_bytes"], 14)
        self.assertFalse(self.dest.parent.exists())
        self.cli("download", [*self.base, *flags, "--plan", preview["plan"]], "catalog-changed", False)
        self.assertFalse(any("--download-file" in args for args in self.calls()))

    def test_variants(self):
        result = self.preview("--platform", "linux", "--installer-name", "Alternative", state="variants")
        self.assertEqual([f["id"] for f in result["files"]], ["i1"])

    def test_dlc_language_and_platform(self):
        for flags in (["--platform", "mac"], ["--platform", "linux", "--language", "de"],
                      ["--dlc-id", "wrong"], ["--extra-id", "wrong"], ["--extra-id", "e1", "--language", "en"]):
            self.preview(*flags, ok=False)
        result = self.preview("--dlc-id", "example_dlc", "--platform", "linux")
        self.assertEqual([f["id"] for f in result["files"]], ["d1"])
        result = self.preview("--platform", "linux", "--language", "fr")
        self.assertEqual([f["id"] for f in result["files"]], ["f0"])

    def test_download_verify_and_preserve(self):
        result = self.transfer("--platform", "linux")
        self.assertEqual(len(result["files"]), 2)
        self.assertTrue(self.cli("verify", self.base)["ok"])
        self.assertEqual(len([a for a in self.calls() if "--download-file" in a]), 2)
        self.preview("--platform", "linux", ok=False)
        self.assertTrue((self.dest / "setup-1.bin").is_file())
        path = self.dest / "setup.sh"
        for value, status in ((b"changed", "checksum_mismatch"), (b"x", "size_mismatch"),
                              (None, "missing_or_not_regular")):
            if value is None:
                path.unlink()
            else:
                path.write_bytes(value)
            self.assertEqual(self.cli("verify", self.base, ok=False)["files"][0]["status"], status)

    def test_manual(self):
        result = self.transfer("--dlc-id", "example_dlc", "--extra-id", "e1")
        self.assertEqual([f["filename"] for f in result["files"]], ["guide.pdf"])
        self.assertEqual(self.cli("verify", self.base)["files"][0]["status"], "local_sha256_only")
        self.cli("verify", ["--game-id", "wrong", "--dest", str(self.dest)], ok=False)

    def test_partial_failure(self):
        for state in ("fail-second", "short", "bad-hash"):
            self.transfer("--platform", "linux", state=state, ok=False)
            self.assertEqual(list(self.dest.parent.iterdir()), [])

    def test_stale_catalog_size_uses_matching_gog_xml(self):
        flags = ["--platform", "linux"]
        preview = self.preview(*flags, state="stale-size")
        self.assertEqual(preview["total_bytes"], 13)
        saved = self.cli("download", [*self.base, *flags, "--plan", preview["plan"]], "stale-size")
        self.assertEqual(saved["catalog_total_bytes"], 13)
        self.assertEqual(saved["total_bytes"], 14)
        receipt = json.loads((self.dest / gog.RECEIPT).read_text())
        self.assertEqual([(f["catalog_bytes"], f["bytes"]) for f in receipt["files"]], [(6, 7), (7, 7)])
        verified = self.cli("verify", self.base)
        self.assertTrue(verified["ok"])
        self.assertTrue(all(f["status"] == "gog_md5_and_local_sha256" for f in verified["files"]))

    def test_invalid_transfer_or_checksum_cannot_fall_back_to_catalog(self):
        for state in ("wrong-xml-name", "wrong-xml-size", "broken-xml", "missing-xml-md5",
                      "missing-xml-size", "bad-xml-size", "unavailable-xml", "stale-bad-hash",
                      "missing-file"):
            with self.subTest(state=state):
                self.transfer("--platform", "linux", state=state, ok=False)
                self.assertEqual(list(self.dest.parent.iterdir()), [])

    def test_extra_without_xml_must_match_catalog_size(self):
        error = self.transfer("--extra-id", "e1", state="stale-extra", ok=False)
        self.assertIn("no GOG checksum XML", error["error"])
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    def test_local_defaults(self):
        for loc, expected in (("fr_FR.UTF-8", ["fr", "en"]), ("pt_BR", ["br", "en"]), ("C", ["en"])):
            with patch.dict(os.environ, {"LC_ALL": loc}):
                self.assertEqual(gog.preferences(None), expected)
                self.assertEqual(gog.preferences("ko"), ["ko"])
        for system, platform in (("Darwin", "mac"), ("Linux", "linux"), ("Windows", "windows")):
            with patch("platform.system", return_value=system), patch.dict(os.environ, {"XDG_DATA_HOME": "/example"}):
                self.assertEqual(gog.host_platform(), platform)
                root = Path("/example/gog-games") if system == "Linux" else Path.home() / "Downloads/GOG"
                self.assertEqual(gog.destination_root(), root)

    def test_existing_directory_preserved(self):
        self.dest.mkdir(parents=True)
        old = self.dest / "setup.sh"
        old.write_bytes(b"existing version")
        self.cli("download", [*self.base, "--platform", "linux", "--plan", "old"], ok=False)
        self.assertEqual(old.read_bytes(), b"existing version")
        self.assertFalse(any("--download-file" in args for args in self.calls()))

    def test_concurrent_save(self):
        token = self.preview("--platform", "linux")["plan"]
        cmd = [sys.executable, "-B", str(ROOT / "scripts/download.py"), *self.base,
               "--platform", "linux", "--plan", token]
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(subprocess.run, cmd, capture_output=True, env=self.env) for _ in range(2)]
        self.assertEqual(sorted(job.result().returncode for job in jobs), [0, 1])
        self.assertTrue(self.cli("verify", self.base)["ok"])
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])

    def test_verify_rejects_links_and_unsafe_receipt(self):
        self.transfer("--extra-id", "e1")
        path = self.dest / "manual.pdf"
        outside = self.dest.parent / "outside"
        path.rename(outside)
        path.symlink_to(outside)
        failed = self.cli("verify", self.base, ok=False)
        self.assertEqual(failed["files"][0]["status"], "missing_or_not_regular")
        receipt = self.dest / gog.RECEIPT
        data = json.loads(receipt.read_text())
        data["files"][0]["filename"] = "../outside"
        receipt.write_text(json.dumps(data))
        self.assertIn("error", self.cli("verify", self.base, ok=False))


if __name__ == "__main__":
    unittest.main()

