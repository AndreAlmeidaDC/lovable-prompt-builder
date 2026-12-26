#!/usr/bin/env python3
"""Consent-gated update helper shared by AndreAlmeidaDC skills. Standard library only.

  check      read-only comparison with the canonical repository (cached for 24h)
  apply      install ONE version the person approved: --version X --yes
  rollback   restore the copy saved by the last apply: --yes
  verify     compare local files with MANIFEST.sha256
  manifest   maintainers: regenerate MANIFEST.sha256 before publishing

Nothing downloaded is ever executed. Local edits are never overwritten.
MANIFEST.sha256 detects local edits and broken downloads. It is not a signature:
trust still rests on TLS and on the canonical GitHub account.
Set SKILL_UPDATE_CHECK=off to disable the network check.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath

OWNER = "AndreAlmeidaDC"  # pinned: edited metadata cannot redirect the update
HOSTS = {"raw.githubusercontent.com", "api.github.com", "codeload.github.com"}
MANIFEST = "MANIFEST.sha256"
MAX_BYTES, MAX_FILES, TTL, FAIL_TTL = 20_000_000, 500, 86_400, 3_600
IGNORED_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules"}
IGNORED_NAMES = {MANIFEST, ".DS_Store", "Thumbs.db"}
ROOT = Path(__file__).resolve().parents[1]


class UpdateError(Exception):
    pass


# ---------- local package ----------

def metadata(root: Path) -> dict:
    try:
        data = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UpdateError(f"metadata.json unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise UpdateError("metadata.json must be an object")
    return data


def identity(meta: dict) -> tuple[str, str]:
    name, branch = str(meta.get("name", "")), str(meta.get("default_branch", "main"))
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise UpdateError("invalid skill name in metadata.json")
    if meta.get("origin_url") != f"https://github.com/{OWNER}/{name}":
        raise UpdateError("origin_url is not the canonical repository; refusing to continue")
    if branch not in {"main", "master"}:
        raise UpdateError("unexpected default_branch")
    return name, branch


def state_dir(name: str) -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "andrealmeida-skills" / name


def version_key(value: str) -> tuple[str, tuple[int, ...]] | None:
    if re.fullmatch(r"\d{4}\.\d{2}\.\d{2}(?:\.\d+)?", value):
        return "date", tuple(map(int, value.split(".")))
    if re.fullmatch(r"\d{1,3}\.\d+\.\d+", value):
        return "semver", tuple(map(int, value.split(".")))
    return None


def compare(local: str, remote: str) -> str:
    if local == remote:
        return "up_to_date"
    a, b = version_key(local), version_key(remote)
    if not a or not b or a[0] != b[0]:
        return "incomparable"
    return "update_available" if b[1] > a[1] else "local_ahead"


def digest(path: Path) -> str:
    data = path.read_bytes()
    if b"\0" not in data:
        data = data.replace(b"\r\n", b"\n")  # same hash after a Windows checkout
    return hashlib.sha256(data).hexdigest()


def package_files(root: Path) -> list[str]:
    found = []
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for name in files:
            if name not in IGNORED_NAMES and not name.endswith((".pyc", ".pyo")):
                found.append((Path(current) / name).relative_to(root).as_posix())
    return sorted(found)


def safe_name(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(name) and "\\" not in name and ":" not in name and not path.is_absolute() \
        and not {"..", ".git"} & set(path.parts)


def read_manifest(root: Path) -> dict[str, str] | None:
    path = root / MANIFEST
    if not path.is_file():
        return None
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match or not safe_name(match[2]):
            raise UpdateError(f"invalid line in {MANIFEST}")
        result[match[2]] = match[1]
    return result


def write_manifest(root: Path) -> int:
    names = package_files(root)
    text = "".join(f"{digest(root / name)}  {name}\n" for name in names)
    (root / MANIFEST).write_text(text, encoding="utf-8", newline="\n")
    return len(names)


def differences(root: Path) -> dict[str, list[str]] | None:
    expected = read_manifest(root)
    if expected is None:
        return None
    present = set(package_files(root))
    return {
        "modified": sorted(n for n in expected if n in present and digest(root / n) != expected[n]),
        "missing": sorted(set(expected) - present),
        "extra": sorted(present - set(expected)),
    }


def git(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(root), *args],
                              capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError(f"git unavailable: {exc}") from exc
    if proc.returncode:
        raise UpdateError(f"git {args[0]} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout.strip()


def install_mode(root: Path) -> str:
    if not os.access(root, os.W_OK):
        return "read-only"
    return "git" if (root / ".git").exists() else "copy"


# ---------- network ----------

class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in HOSTS:
        raise UpdateError("refusing a URL outside the canonical GitHub hosts")


def download(url: str, limit: int = 1_000_000, accept: str = "*/*", timeout: float = 8) -> bytes:
    check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "skill-update/1", "Accept": accept})
    try:
        with urllib.request.build_opener(_Redirects()).open(request, timeout=timeout) as response:
            data = response.read(limit + 1)
    except (OSError, ValueError) as exc:
        raise UpdateError(f"network check failed: {exc}") from exc
    if len(data) > limit:
        raise UpdateError("response larger than the allowed limit")
    return data


def upstream(name: str, branch: str, ref: str | None = None) -> dict:
    base = f"https://raw.githubusercontent.com/{OWNER}/{name}/{ref or branch}/"
    try:
        remote = json.loads(download(base + "metadata.json"))
    except ValueError as exc:
        raise UpdateError("upstream metadata.json is invalid") from exc
    if not isinstance(remote, dict) or remote.get("name") != name or not version_key(str(remote.get("version", ""))):
        raise UpdateError("upstream metadata does not describe this skill")
    return remote


def changes_since(changelog: str, local: str) -> str:
    """Changelog lines newer than the local version, bounded and without control characters."""
    kept = []
    for line in changelog.splitlines():
        found = re.search(r"\d{4}\.\d{2}\.\d{2}|(?<![\d.])\d{1,3}\.\d+\.\d+(?![\d.])", line)
        if found and version_key(local) and compare(local, found[0]) in {"up_to_date", "local_ahead"}:
            break
        kept.append(line)
    text = "\n".join(kept).strip()
    return "".join(c for c in text if c in "\n\t" or c.isprintable())[:4000]


# ---------- commands ----------

def check(root: Path, force: bool = False) -> dict:
    meta = metadata(root)
    name, branch = identity(meta)
    local = str(meta.get("version", ""))
    result = {"skill": name, "local": local, "mode": install_mode(root)}
    if os.environ.get("SKILL_UPDATE_CHECK", "").lower() == "off":
        return {**result, "status": "disabled"}
    cache = state_dir(name) / "check.json"
    saved: dict = {}
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        age = time.time() - float(saved["at"])
        fresh = saved["local"] == local and 0 <= age < (FAIL_TTL if saved.get("error") else TTL)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        fresh = False
    if force or not fresh:
        saved = {"at": time.time(), "local": local}
        try:
            remote = str(upstream(name, branch)["version"])
            saved["remote"] = remote
            if compare(local, remote) in {"update_available", "incomparable"}:
                raw = download(f"https://raw.githubusercontent.com/{OWNER}/{name}/{branch}/CHANGELOG.md")
                saved["changes"] = changes_since(raw.decode("utf-8", "replace"), local)
        except UpdateError as exc:
            if "remote" not in saved:
                saved["error"] = str(exc)
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(saved), encoding="utf-8")
        except OSError:
            pass  # the cache is optional
    if saved.get("error"):
        return {**result, "status": "unknown", "reason": saved["error"]}
    remote = str(saved.get("remote", ""))
    result.update(remote=remote, status=compare(local, remote))
    if result["status"] in {"update_available", "incomparable"}:
        result["untrusted_changelog"] = saved.get("changes", "")
        result["next"] = ("Summarize for the person and ask. Only after a yes: "
                          f"python3 scripts/skill_update.py apply --version {remote} --yes")
    return result


def unpack(blob: bytes, target: Path) -> None:
    total = count = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
            for item in archive:
                if item.isdir() or item.type in (tarfile.XGLTYPE, tarfile.XHDTYPE):
                    continue
                name = item.name.partition("/")[2]
                if not item.isfile() or not safe_name(name):
                    raise UpdateError(f"unsafe archive member: {item.name}")
                total, count = total + item.size, count + 1
                if total > MAX_BYTES or count > MAX_FILES:
                    raise UpdateError("archive exceeds the allowed limits")
                destination = target / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.extractfile(item).read())
                destination.chmod(0o755 if item.mode & 0o100 else 0o644)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise UpdateError(f"invalid archive: {exc}") from exc


def replace_files(root: Path, source: Path, names: list[str], remove: list[str]) -> None:
    for name in names:
        destination = root / name
        if any(p.is_symlink() for p in [destination, *destination.parents] if p != root and root in p.parents):
            raise UpdateError(f"refusing to write through a link: {name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".new")
        shutil.copy2(source / name, temporary)
        os.replace(temporary, destination)
    for name in remove:
        (root / name).unlink(missing_ok=True)


def apply(root: Path, version: str, yes: bool) -> dict:
    if not yes:
        raise UpdateError("explicit approval is required: ask the person, then pass --yes")
    meta = metadata(root)
    name, branch = identity(meta)
    local, mode = str(meta["version"]), install_mode(root)
    if mode == "read-only":
        raise UpdateError(f"this copy is read-only; reinstall from https://github.com/{OWNER}/{name}")
    if compare(local, version) != "update_available":
        raise UpdateError(f"{version} is not newer than the local version {local}")

    if mode == "git":
        if git(root, "status", "--porcelain"):
            raise UpdateError("the clone has local changes; commit or stash them first")
        if git(root, "rev-parse", "--abbrev-ref", "HEAD") != branch:
            raise UpdateError(f"the clone is not on {branch}")
        previous = git(root, "rev-parse", "HEAD")
        git(root, "fetch", "--no-tags", f"https://github.com/{OWNER}/{name}.git", branch)
        fetched = git(root, "rev-parse", "FETCH_HEAD")
        remote = json.loads(git(root, "show", f"{fetched}:metadata.json"))
        if remote.get("name") != name or remote.get("version") != version:
            raise UpdateError("upstream no longer matches the approved version; run check --force")
        git(root, "merge", "--ff-only", fetched)
        return {"skill": name, "status": "updated", "from": local, "to": version, "commit": fetched,
                "previous_commit": previous, "next": "Reload the skill in a new session."}

    changed = differences(root)
    if changed is None:
        raise UpdateError(f"{MANIFEST} is missing, so local edits cannot be ruled out; reinstall by hand")
    if changed["modified"] or changed["missing"]:
        raise UpdateError("local edits found: " + ", ".join(changed["modified"] + changed["missing"]))
    sha = download(f"https://api.github.com/repos/{OWNER}/{name}/commits/{branch}",
                   accept="application/vnd.github.sha").decode("ascii", "replace").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise UpdateError("could not resolve the upstream commit")
    blob = download(f"https://codeload.github.com/{OWNER}/{name}/tar.gz/{sha}", MAX_BYTES, timeout=60)
    with tempfile.TemporaryDirectory(prefix="skill-update-") as tmp:
        staged = Path(tmp)
        unpack(blob, staged)
        new = metadata(staged)
        if identity(new) != (name, branch) or new.get("version") != version:
            raise UpdateError("upstream no longer matches the approved version; run check --force")
        if (gaps := differences(staged)) is None or any(gaps.values()):
            raise UpdateError("the downloaded package does not match its own manifest")
        names = package_files(staged)
        if clash := sorted(set(changed["extra"]) & set(names)):
            raise UpdateError("your own files would be overwritten: " + ", ".join(clash))
        old = package_files(root)
        backup = state_dir(name) / "backup"
        shutil.rmtree(backup, ignore_errors=True)
        for item in [*old, MANIFEST]:
            (backup / item).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / item, backup / item)
        obsolete = sorted(set(read_manifest(root) or {}) - set(names))
        try:
            replace_files(root, staged, [*names, MANIFEST], obsolete)
        except (OSError, UpdateError) as exc:
            replace_files(root, backup, [*old, MANIFEST], sorted(set(names) - set(old)))
            raise UpdateError(f"update failed and the previous version was restored: {exc}") from exc
    return {"skill": name, "status": "updated", "from": local, "to": version, "commit": sha,
            "kept_local_files": changed["extra"], "backup": str(backup),
            "next": "Reload the skill in a new session."}


def rollback(root: Path, yes: bool) -> dict:
    if not yes:
        raise UpdateError("explicit approval is required: pass --yes")
    name, _ = identity(metadata(root))
    if install_mode(root) == "git":
        raise UpdateError("this is a git clone; return to the previous_commit reported by apply")
    backup = state_dir(name) / "backup"
    if not (backup / MANIFEST).is_file():
        raise UpdateError("no backup available")
    changed = differences(root)
    if changed is None or changed["modified"]:
        raise UpdateError("the current copy has local edits; save them before rolling back")
    current = set(read_manifest(root) or {})
    names = package_files(backup)
    replace_files(root, backup, [*names, MANIFEST], sorted(current - set(names)))
    return {"skill": name, "status": "rolled_back", "to": metadata(root)["version"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check").add_argument("--force", action="store_true", help="ignore the 24h cache")
    install = commands.add_parser("apply")
    install.add_argument("--version", required=True)
    install.add_argument("--yes", action="store_true")
    commands.add_parser("rollback").add_argument("--yes", action="store_true")
    commands.add_parser("verify")
    commands.add_parser("manifest")
    args = parser.parse_args(argv)
    code = 0
    try:
        if args.command == "check":
            result = check(ROOT, args.force)
        elif args.command == "apply":
            result = apply(ROOT, args.version, args.yes)
        elif args.command == "rollback":
            result = rollback(ROOT, args.yes)
        elif args.command == "manifest":
            result = {"status": "written", "files": write_manifest(ROOT)}
        else:
            gaps = differences(ROOT)
            clean = gaps is not None and not any(gaps.values())
            result = {"status": "clean" if clean else "different", "differences": gaps}
            code = 0 if clean else 1
            if not clean:
                result["hint"] = "Maintainers: bump the version, then run the manifest command."
    except (UpdateError, OSError, ValueError) as exc:
        result, code = {"status": "error", "reason": str(exc)}, 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
