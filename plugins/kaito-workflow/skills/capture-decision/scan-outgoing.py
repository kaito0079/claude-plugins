#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["janome==0.5.3"]
# ///
"""Scan everything that a push and a pull request would send out.

Usage:
  uv run --script scan-outgoing.py --repo DIR --base origin/main
      [--terms FILE] [--allowed FILE] [--extra FILE ...]

Checks the branch name, every commit since the base (message, author, file
paths, added lines) and the extra files (PR title and body).

Names are detected with a morphological analyzer that runs on this machine
only. Proper nouns, words missing from its dictionary, and Latin-script words
are listed as NAME unless they are in the allowed list.

Exit codes:
  0  nothing found
  1  a listed term was found, or an item needs a human look
  2  the scan could not run (missing or empty term list, no analyzer, dirty tree, git error)
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "capture-decision"
DEFAULT_TERMS = CONFIG_DIR / "terms.txt"
DEFAULT_ALLOWED = CONFIG_DIR / "allowed.txt"

URL = re.compile(r"https?://[^\s)>\"']+")
LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[._+#-]+[A-Za-z0-9]+)*[+#]*")

# Patterns that often identify a company or a person. They are reported as
# REVIEW because legitimate notes can contain them (e.g. public document URLs).
REVIEW_PATTERNS = {
    "email address": re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    "URL": URL,
    "IPv4 address": re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),
    "ticket id": re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]{1,9}-\d+(?![A-Za-z0-9])"),
    "secret-like string": re.compile(
        r"AKIA[0-9A-Z]{16}|gh[pousr]_\w{20,}|github_pat_\w{20,}|sk-[\w-]{20,}|xox[abpr]-[\w-]{10,}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    ),
}


class ScanError(Exception):
    """The scan could not run, so nothing may be sent."""


def normalize(text: str) -> str:
    """Fold case and full-width/half-width variants."""
    return unicodedata.normalize("NFKC", text).casefold()


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode != 0:
        raise ScanError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def load_list(path: Path) -> list[tuple[int, str]]:
    """Return (line number, normalized entry) pairs."""
    terms = []
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if line and not line.startswith("#"):
            terms.append((number, normalize(line)))
    return terms


def load_terms(path: Path) -> list[tuple[int, str]]:
    """Load the blocked terms. The list is required and must not be empty."""
    if not path.is_file():
        raise ScanError(f"term list not found: {path}")
    terms = load_list(path)
    if not terms:
        raise ScanError(f"term list is empty: {path}")
    return terms


def load_tokenizer():
    try:
        from janome.tokenizer import Tokenizer
    except ImportError as error:
        raise ScanError("janome is not available; run this script with `uv run --script`") from error
    return Tokenizer()


def find_names(text: str, tokenizer) -> list[tuple[str, str]]:
    """Return (word, kind) pairs that may be names."""
    text = URL.sub(" ", unicodedata.normalize("NFKC", text))
    found = [(word, "Latin-script word") for word in LATIN_WORD.findall(text)]
    word, kind = "", ""
    for token in tokenizer.tokenize(LATIN_WORD.sub(" ", text)):
        pos = token.part_of_speech.split(",")
        is_word = pos[0] == "名詞" and pos[1] != "数" and re.search(r"[^\W\d_]", token.surface)
        unknown = token.node_type == "UNKNOWN"
        if is_word and (pos[1] == "固有名詞" or unknown):
            label = f"proper noun ({pos[2]})" if pos[1] == "固有名詞" else "not in dictionary"
            word, kind = word + token.surface, kind or label
        elif word and is_word and pos[1] == "接尾":
            word += token.surface
        elif word:
            found.append((word, kind))
            word, kind = "", ""
    if word:
        found.append((word, kind))
    return found


def collect(repo: Path, base: str, extras: list[Path]) -> list[tuple[str, str]]:
    """Return (location, text) pairs for everything that would be sent."""
    if git(repo, "status", "--porcelain").strip():
        raise ScanError("working tree has uncommitted changes; commit them before the scan")
    commits = git(repo, "rev-list", "--reverse", f"{base}..HEAD").split()
    if not commits:
        raise ScanError(f"no commits to scan between {base} and HEAD")

    items = [("branch name", git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip())]
    for commit in commits:
        short = commit[:8]
        for who in git(repo, "show", "-s", "--format=%an <%ae>%n%cn <%ce>", commit).splitlines():
            items.append((f"{short} author/committer", who))
        for line in git(repo, "show", "-s", "--format=%B", commit).splitlines():
            items.append((f"{short} commit message", line))
        for path in git(repo, "show", "-m", "--format=", "--name-only", commit).splitlines():
            if path:
                items.append((f"{short} file path", path))
        for row in git(repo, "show", "-m", "--format=", "--numstat", commit).splitlines():
            if row.startswith("-\t-\t"):
                raise ScanError(f"binary file cannot be scanned: {row.split(chr(9), 2)[2]}")
        current, line_number, in_hunk = "", 0, False
        for line in git(
            repo, "show", "-m", "--format=", "--unified=0", "--no-color", "--no-ext-diff",
            "--no-textconv", commit
        ).split("\n"):
            hunk = re.match(r"@@ -\S+ \+(\d+)", line)
            if line.startswith("diff --git "):
                in_hunk = False
            elif hunk:
                line_number, in_hunk = int(hunk.group(1)), True
            elif not in_hunk and line.startswith("+++ "):
                current = line[4:].removeprefix("b/").rstrip("\t")
            elif in_hunk and line.startswith("+"):
                items.append((f"{short} {current}:{line_number}", line[1:]))
                line_number += 1
    for extra in extras:
        try:
            text = extra.read_text(encoding="utf-8")
        except OSError as error:
            raise ScanError(f"cannot read {extra}: {error}") from error
        for number, line in enumerate(text.splitlines(), 1):
            items.append((f"{extra.name}:{number}", line))
    return items


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--terms", type=Path, default=DEFAULT_TERMS)
    parser.add_argument("--allowed", type=Path, default=DEFAULT_ALLOWED)
    parser.add_argument("--extra", type=Path, nargs="*", default=[])
    args = parser.parse_args()

    try:
        terms = load_terms(args.terms)
        allowed = {entry for _, entry in load_list(args.allowed)} if args.allowed.is_file() else set()
        tokenizer = load_tokenizer()
        items = collect(args.repo, args.base, args.extra)
    except (ScanError, OSError, UnicodeDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    blocked = reviews = 0
    names: dict[str, tuple[str, str, list[tuple[str, str]]]] = {}
    for location, text in items:
        folded = normalize(text)
        for number, term in terms:
            if term in folded:
                print(f"BLOCK  {location}: matches line {number} of the term list")
                blocked += 1
        for label, pattern in REVIEW_PATTERNS.items():
            for match in pattern.findall(unicodedata.normalize("NFKC", text)):
                if match.lower().endswith("@users.noreply.github.com"):
                    continue
                print(f"REVIEW {location}: {label}: {match}")
                reviews += 1
        if location.endswith("author/committer"):
            continue
        for word, kind in find_names(text, tokenizer):
            key = normalize(word)
            if key not in allowed:
                names.setdefault(key, (word, kind, []))[2].append((location, text.strip()))
    for word, kind, places in names.values():
        location, text = places[0]
        print(f"NAME   {word}: {kind}, {len(places)} place(s), first at {location}: {text[:80]}")
    print(
        f"Scanned {len(items)} items with {len(terms)} terms: "
        f"{blocked} blocked, {reviews} to review, {len(names)} possible names"
    )
    return 1 if blocked or reviews or names else 0


if __name__ == "__main__":
    sys.exit(main())
