#!/usr/bin/env python3
"""Download external open-source test fixtures with SHA-256 verification.

External projects are NOT bundled in this repository to respect their original
licenses (GPL-3.0 for CH32H417_Logic_Analyzer_Mini; unspecified license for
easyeda/easyeda-eprj3-format). This script fetches pinned commits directly from
GitHub and verifies exact SHA-256 checksums.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOWNLOAD_DIR = ROOT / "fixtures" / "downloaded"

FIXTURES = {
    "ch32h417": {
        "description": "CH32H417 200MHz Logic Analyzer (OSHWHub origin: https://oshwhub.com/q2h2/project_bszkxrnf; GitHub GPL-3.0)",
        "files": [
            {
                "url": (
                    "https://raw.githubusercontent.com/Calvariaa/CH32H417_Logic_Analyzer_Mini/"
                    "70a2e6844b0649b4ac07f692926f342da991395c/"
                    + urllib.parse.quote("逻辑分析仪_backup/逻辑分析仪_2026-06-23-14-14.epro2")
                ),
                "dest": "ch32h417/ch32h417_logic_analyzer.epro2",
                "sha256": "df24467d63b0d0b002aa33f21635d33bf81b6b16810fd95e60de764e68407d5b",
            }
        ],
    },
    "eprj3-example": {
        "description": "Official EasyEDA Pro .eprj3 format example (https://github.com/easyeda/easyeda-eprj3-format)",
        "files": [
            {
                "url": (
                    "https://raw.githubusercontent.com/easyeda/easyeda-eprj3-format/"
                    "211ebee8cb269a7c7b05950e4f9f1d443b293859/example/eprj3-example/eprj3-example.eprj3"
                ),
                "dest": "eprj3-example/eprj3-example.eprj3",
                "sha256": "ffa09628574487bf78e8df9b7921747dac331d4d0c183cd1f919b68767d5d3cf",
            },
            {
                "url": (
                    "https://raw.githubusercontent.com/easyeda/easyeda-eprj3-format/"
                    "211ebee8cb269a7c7b05950e4f9f1d443b293859/example/eprj3-example/pcb/PCB1.epcb2"
                ),
                "dest": "eprj3-example/pcb/PCB1.epcb2",
                "sha256": "1677ee414708664f24042834c198720596552db914db84eb6ede23cc14b973b2",
            },
        ],
    },
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_one(url: str, dest: Path, expected_sha256: str | None, force: bool = False) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not force:
        if expected_sha256:
            actual = sha256_file(dest)
            if actual == expected_sha256:
                print(f"[OK cached] {dest.relative_to(ROOT)} (sha256 verified)")
                return
            print(f"[RE-FETCH] checksum mismatch on cached {dest.name}, redownloading...")
        else:
            print(f"[OK cached] {dest.relative_to(ROOT)}")
            return

    print(f"[DOWNLOAD] {url} -> {dest.relative_to(ROOT)}")
    req = urllib.request.Request(url, headers={"User-Agent": "eprj3-enclosure-fixture-fetcher/0.1"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    dest.write_bytes(data)

    actual = sha256_file(dest)
    if expected_sha256 and actual != expected_sha256:
        dest.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 verification FAILED for {dest.name}: expected {expected_sha256}, got {actual}"
        )
    print(f"[VERIFIED] {dest.relative_to(ROOT)} ({len(data)} bytes, sha256={actual[:16]}...)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch and verify external open-source test fixtures")
    parser.add_argument(
        "targets",
        nargs="*",
        choices=list(FIXTURES.keys()) + ["all"],
        help="Fixture set(s) to download (default: all)",
    )
    parser.add_argument("--force", action="store_true", help="Force re-download even if cached")
    args = parser.parse_args()

    targets = args.targets or ["all"]
    selected = list(FIXTURES.keys()) if "all" in targets else targets
    for name in selected:
        info = FIXTURES[name]
        print(f"=== {name}: {info['description']} ===")
        for item in info["files"]:
            fetch_one(item["url"], DOWNLOAD_DIR / item["dest"], item["sha256"], force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
