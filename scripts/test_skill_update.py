#!/usr/bin/env python3
"""Offline regression tests for skill_update.py. The network is always faked."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill_update as su

SHA = "a" * 40


def build(root: Path, version: str, files: dict[str, str], name: str = "demo-skill") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    meta = {"name": name, "version": version, "default_branch": "main",
            "origin_url": f"https://github.com/{su.OWNER}/{name}"}
    for rel, text in {"metadata.json": json.dumps(meta), **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    su.write_manifest(root)
    return root


def pack(root: Path, extra: tarfile.TarInfo | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.add(root, arcname="demo-skill-" + SHA)
        if extra:
            archive.addfile(extra)
    return buffer.getvalue()


class UpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        env = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.tmp / "cache"), "SKILL_UPDATE_CHECK": ""})
        env.start()
        self.addCleanup(env.stop)
        self.old = build(self.tmp / "old", "2026.09.02", {"SKILL.md": "old", "gone.md": "x"})
        self.new = build(self.tmp / "new", "2026.12.26", {
            "SKILL.md": "new", "added/a.md": "y",
            "CHANGELOG.md": "| 2026.12.26 | fresh |\n| 2026.09.02 | stale |\n"})
        self.calls = 0

    def serve(self, blob: bytes | None = None):
        def fake(url, limit=0, accept="", timeout=0):
            su.check_url(url)
            self.calls += 1
            if "codeload" in url:
                return blob or pack(self.new)
            if "/commits/" in url:
                return SHA.encode()
            return (self.new / url.rsplit("/", 1)[1]).read_bytes()
        return mock.patch.object(su, "download", fake)

    def test_versions_compare_as_numbers(self) -> None:
        self.assertEqual(su.compare("1.9.0", "1.10.0"), "update_available")
        self.assertEqual(su.compare("2026.12.26", "2026.09.02"), "local_ahead")
        self.assertEqual(su.compare("2026.12.26", "2026.12.26.1"), "update_available")
        self.assertEqual(su.compare("1.1.0", "2026.12.26"), "incomparable")

    def test_check_reports_only_new_changes_and_caches(self) -> None:
        with self.serve():
            result = su.check(self.old)
            first = self.calls
            su.check(self.old)
        self.assertEqual(result["status"], "update_available")
        self.assertIn("fresh", result["untrusted_changelog"])
        self.assertNotIn("stale", result["untrusted_changelog"])
        self.assertEqual(self.calls, first)

    def test_network_failure_is_not_fatal(self) -> None:
        with mock.patch.object(su, "download", side_effect=su.UpdateError("offline")):
            self.assertEqual(su.check(self.old)["status"], "unknown")

    def test_apply_needs_consent_and_the_approved_version(self) -> None:
        with self.serve():
            with self.assertRaisesRegex(su.UpdateError, "approval"):
                su.apply(self.old, "2026.12.26", False)
            with self.assertRaisesRegex(su.UpdateError, "approved version"):
                su.apply(self.old, "2026.12.27", True)
        self.assertEqual((self.old / "SKILL.md").read_text(), "old")

    def test_apply_keeps_own_files_and_rolls_back(self) -> None:
        (self.old / "mine.md").write_text("mine")
        with self.serve():
            self.assertEqual(su.apply(self.old, "2026.12.26", True)["kept_local_files"], ["mine.md"])
        self.assertEqual((self.old / "SKILL.md").read_text(), "new")
        self.assertFalse((self.old / "gone.md").exists())
        su.rollback(self.old, True)
        self.assertEqual((self.old / "SKILL.md").read_text(), "old")
        self.assertTrue((self.old / "gone.md").exists())
        self.assertFalse((self.old / "added/a.md").exists())
        self.assertEqual((self.old / "mine.md").read_text(), "mine")

    def test_local_edits_are_never_overwritten(self) -> None:
        (self.old / "SKILL.md").write_text("edited")
        with self.serve(), self.assertRaisesRegex(su.UpdateError, "local edits"):
            su.apply(self.old, "2026.12.26", True)
        self.assertEqual((self.old / "SKILL.md").read_text(), "edited")

    def test_unsafe_or_tampered_archives_are_refused(self) -> None:
        link = tarfile.TarInfo("demo-skill-x/link")
        link.type, link.linkname = tarfile.SYMTYPE, "/outside"
        for extra in (link, tarfile.TarInfo("demo-skill-x/../../evil")):
            with self.serve(pack(self.new, extra)), self.assertRaisesRegex(su.UpdateError, "unsafe"):
                su.apply(self.old, "2026.12.26", True)
        (self.new / "SKILL.md").write_text("tampered")
        with self.serve(), self.assertRaisesRegex(su.UpdateError, "manifest"):
            su.apply(self.old, "2026.12.26", True)

    def test_failed_write_restores_previous_version(self) -> None:
        real, seen = os.replace, []

        def flaky(source, target):
            seen.append(target)
            if len(seen) == 3:
                raise OSError("disk full")
            return real(source, target)
        with self.serve(), mock.patch.object(su.os, "replace", flaky):
            with self.assertRaisesRegex(su.UpdateError, "restored"):
                su.apply(self.old, "2026.12.26", True)
        self.assertEqual((self.old / "SKILL.md").read_text(), "old")

    def test_origin_and_hosts_are_pinned(self) -> None:
        meta = json.loads((self.old / "metadata.json").read_text())
        meta["origin_url"] = "https://github.com/attacker/demo-skill"
        with self.assertRaisesRegex(su.UpdateError, "canonical"):
            su.identity(meta)
        for url in ("http://api.github.com/x", "https://evil.example/x", "https://api.github.com.evil.example/x"):
            with self.assertRaises(su.UpdateError):
                su.check_url(url)

    def test_git_clone_with_changes_is_refused(self) -> None:
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.old)], check=True)
        with self.assertRaisesRegex(su.UpdateError, "local changes"):
            su.apply(self.old, "2026.12.26", True)

    def test_crlf_checkout_is_not_a_local_edit(self) -> None:
        path = self.old / "SKILL.md"
        path.write_bytes(b"a\nb\n")
        su.write_manifest(self.old)
        path.write_bytes(b"a\r\nb\r\n")
        self.assertEqual(su.differences(self.old)["modified"], [])


if __name__ == "__main__":
    unittest.main()
