#!/usr/bin/env python3
"""Resolve one chemical name through OPSIN; print SMILES or the full JSON response.

Examples:
    python3 scripts/opsin.py '5-bromoisoquinoline'
    python3 scripts/opsin.py '5-bromoisoquinoline' --output name.json

OPSIN interprets the supplied name. Verify the result against the source drawing
before using it to identify a transcribed compound.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


def resolve_name(name: str, *, timeout: float = 30) -> dict:
    """Return an OPSIN response, including any interpretation warnings."""
    url = f"https://opsin.ch.cam.ac.uk/opsin/{quote(name, safe='')}.json"
    request = Request(url, headers={"Accept": "application/json"})

    try:
        with urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except HTTPError as exc:
        # OPSIN returns its structured name-parsing failures with HTTP 404.
        if exc.code != 404:
            raise RuntimeError(f"Cannot resolve {name!r}: OPSIN returned HTTP {exc.code}.") from exc

        payload = exc.read()
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Cannot reach OPSIN to resolve {name!r}: {exc}.") from exc

    try:
        result = json.loads(payload)
    except (ValueError, UnicodeError) as exc:
        raise RuntimeError(f"Cannot resolve {name!r}: OPSIN returned unreadable JSON.") from exc

    if not isinstance(result, dict):
        raise RuntimeError(f"Cannot resolve {name!r}: OPSIN returned no result object.")

    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("name", help="chemical name, quoted when it contains spaces")
    parser.add_argument("--json", action="store_true", help="print the complete OPSIN response")
    parser.add_argument("--output", type=Path, help="save the complete JSON response; refuse to overwrite")
    parser.add_argument("--timeout", type=float, default=30, help="HTTP timeout in seconds (default: 30)")
    args = parser.parse_args()

    if not args.name.strip():
        parser.error("provide a nonempty chemical name")

    if not math.isfinite(args.timeout) or (args.timeout <= 0):
        parser.error("--timeout must be a finite positive number of seconds")

    if args.output and args.output.exists():
        parser.error(f"response file already exists: {args.output}")

    try:
        result = resolve_name(args.name, timeout=args.timeout)
        rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"

        if args.output:
            with args.output.open("x", encoding="utf-8") as handle:
                handle.write(rendered)

        if args.json:
            print(rendered, end="")

        status = result.get("status")
        smiles = result.get("smiles")

        if (status not in {"SUCCESS", "WARNING"}) or not isinstance(smiles, str) or not smiles.strip():
            reason = result.get("message") or f"status {status!r}, without usable SMILES"

            print(f"Cannot resolve {args.name!r}: OPSIN reported {reason}.", file=sys.stderr)

            return 1

        if status == "WARNING":
            print(
                f"OPSIN warning for {args.name!r}: {result.get('message') or 'inspect the full response'}",
                file=sys.stderr,
            )

        if not args.json:
            print(smiles)

        return 0
    except (RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
