#!/usr/bin/env python3
"""Build a dated ChemRxiv DOI manifest from Crossref."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


CHEMRXIV_DOI_PREFIX = "10.26434"
CROSSREF_WORKS_URL = (
    f"https://api.crossref.org/prefixes/{CHEMRXIV_DOI_PREFIX}/works"
)
ROWS_PER_PAGE = 1000
REQUEST_TIMEOUT_SECONDS = 30
MANIFEST_FILE_MODE = 0o644


class FetchError(RuntimeError):
    """The requested DOI listing could not be fetched or verified."""


@dataclass(frozen=True)
class CrossrefDailyQuery:
    posted_date: date

    @property
    def parameters(self) -> dict[str, str | int]:
        date_text = self.posted_date.isoformat()
        return {
            "filter": (
                "type:posted-content,"
                f"from-posted-date:{date_text},until-posted-date:{date_text}"
            ),
            "rows": ROWS_PER_PAGE,
            "select": "DOI,posted",
        }

    def page_url(self, cursor: str) -> str:
        return f"{CROSSREF_WORKS_URL}?{urlencode({**self.parameters, 'cursor': cursor})}"


def parse_date(value: str) -> date:
    try:
        parsed_date = date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Cannot use {value!r} as a date; provide a calendar date as YYYY-MM-DD."
        ) from exc
    if value != parsed_date.isoformat():
        raise argparse.ArgumentTypeError(
            f"Cannot use {value!r} as a date; provide a calendar date as YYYY-MM-DD."
        )
    return parsed_date


def item_posted_date(item: dict[str, Any]) -> date:
    try:
        parts = item["posted"]["date-parts"][0]
        return date(*parts)
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        doi = item.get("DOI", "an unknown DOI")
        raise FetchError(
            f"Cannot verify when {doi!r} was posted; "
            "its Crossref record has no usable posted date."
        ) from exc


def fetch_page(url: str, date_text: str) -> dict[str, Any]:
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "chemrxiv-data/1.0",
        },
    )
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.load(response)
    except HTTPError as exc:
        raise FetchError(
            f"Cannot fetch ChemRxiv DOIs for {date_text}; "
            f"Crossref returned HTTP status {exc.code}."
        ) from exc
    except URLError as exc:
        raise FetchError(
            f"Cannot fetch ChemRxiv DOIs for {date_text}; "
            "the request could not reach Crossref."
        ) from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise FetchError(
            f"Cannot fetch ChemRxiv DOIs for {date_text}; "
            "Crossref returned a response that is not valid JSON."
        ) from exc

    if not isinstance(payload, dict) or payload.get("status") != "ok":
        raise FetchError(
            f"Cannot fetch ChemRxiv DOIs for {date_text}; "
            "Crossref did not return a successful work listing."
        )
    message = payload.get("message")
    if not isinstance(message, dict):
        raise FetchError(
            f"Cannot fetch ChemRxiv DOIs for {date_text}; "
            "the Crossref response has no work-listing object."
        )
    return message


def fetch_dois(query: CrossrefDailyQuery) -> list[str]:
    date_text = query.posted_date.isoformat()
    cursor = "*"
    requested_cursors: set[str] = set()
    expected_total: int | None = None
    dois: set[str] = set()

    while expected_total is None or len(dois) < expected_total:
        if cursor in requested_cursors:
            raise FetchError(
                f"Cannot fetch all ChemRxiv DOIs for {date_text}; "
                "Crossref repeated a pagination cursor before the listing was complete."
            )
        requested_cursors.add(cursor)

        message = fetch_page(query.page_url(cursor), date_text)
        items = message.get("items")
        page_total = message.get("total-results")
        if not isinstance(items, list) or not isinstance(page_total, int) or page_total < 0:
            raise FetchError(
                f"Cannot fetch ChemRxiv DOIs for {date_text}; "
                "the Crossref response has invalid items or result-count metadata."
            )

        if expected_total is None:
            expected_total = page_total
        elif page_total != expected_total:
            raise FetchError(
                f"Cannot fetch a stable ChemRxiv DOI listing for {date_text}; "
                f"Crossref changed the result count from {expected_total} to {page_total} "
                "during pagination."
            )

        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("DOI"), str):
                raise FetchError(
                    f"Cannot fetch ChemRxiv DOIs for {date_text}; "
                    "a Crossref work is missing its DOI."
                )

            doi = item["DOI"].lower()
            if not doi.startswith(f"{CHEMRXIV_DOI_PREFIX}/"):
                raise FetchError(
                    f"Cannot verify the ChemRxiv DOI listing for {date_text}; "
                    f"Crossref returned {doi!r} outside the requested DOI prefix."
                )
            if item_posted_date(item) != query.posted_date:
                raise FetchError(
                    f"Cannot verify the ChemRxiv DOI listing for {date_text}; "
                    f"Crossref returned {doi!r} with a different posted date."
                )
            if doi in dois:
                raise FetchError(
                    f"Cannot verify the complete ChemRxiv DOI listing for {date_text}; "
                    f"Crossref returned the duplicate DOI {doi!r}."
                )
            dois.add(doi)

        if len(dois) > expected_total:
            raise FetchError(
                f"Cannot verify the ChemRxiv DOI listing for {date_text}; "
                f"Crossref reported {expected_total} results but returned more unique DOIs."
            )
        if len(dois) == expected_total:
            break
        if not items:
            raise FetchError(
                f"Cannot fetch all ChemRxiv DOIs for {date_text}; "
                f"Crossref reported {expected_total} results but returned only {len(dois)}."
            )

        next_cursor = message.get("next-cursor")
        if not isinstance(next_cursor, str) or not next_cursor:
            raise FetchError(
                f"Cannot fetch all ChemRxiv DOIs for {date_text}; "
                "Crossref did not provide the next pagination cursor."
            )
        cursor = next_cursor

    return sorted(dois)


def manifest_document(
    query: CrossrefDailyQuery,
    retrieved_at: datetime,
    dois: list[str],
) -> dict[str, Any]:
    return {
        "posted_date": query.posted_date.isoformat(),
        "retrieved_at": retrieved_at.isoformat().replace("+00:00", "Z"),
        "source": {
            "name": "Crossref REST API",
            "endpoint": CROSSREF_WORKS_URL,
            "query": query.parameters,
            "pagination": "cursor",
        },
        "count": len(dois),
        "dois": dois,
    }


def write_manifest(output_path: Path, document: dict[str, Any]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(document, temporary_file, indent=2, ensure_ascii=False)
            temporary_file.write("\n")
        temporary_path.chmod(MANIFEST_FILE_MODE)
        os.replace(temporary_path, output_path)
    except OSError as exc:
        cleanup_error: OSError | None = None
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                cleanup_error = cleanup_exc
        error = FetchError(f"Cannot write the manifest to {str(output_path)!r}.")
        if cleanup_error is not None:
            error.add_note(
                f"The temporary file {str(temporary_path)!r} could not be removed."
            )
        raise error from exc


def parse_args() -> argparse.Namespace:
    repository_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Build a dated ChemRxiv DOI manifest from Crossref."
    )
    parser.add_argument("date", type=parse_date, help="posting date in YYYY-MM-DD format")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=repository_root / "data",
        help="parent data directory (default: repository data directory)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    query = CrossrefDailyQuery(args.date)
    output_path = args.data_dir / args.date.isoformat() / "manifest.json"
    try:
        dois = fetch_dois(query)
        document = manifest_document(query, datetime.now(timezone.utc), dois)
        write_manifest(output_path, document)
    except FetchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Wrote {len(dois)} DOI(s) to {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
