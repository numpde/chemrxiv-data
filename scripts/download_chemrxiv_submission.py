#!/usr/bin/env python3
"""Download one ChemRxiv submission through an existing local Chromium."""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen

from _chromium_devtools import send_command


DEBUG_BASE_URL = "http://127.0.0.1:9222"
CHROMIUM_DOWNLOAD_DIRECTORY = Path.home() / "Downloads"
ARTICLE_LINKS_EXPRESSION = (
    "JSON.stringify(Array.from(document.querySelectorAll('a'))"
    ".map(anchor => anchor.href).filter(Boolean))"
)
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".zip"}
VIDEO_EXTENSIONS = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm"}
BROWSER_FETCH_EXTENSIONS = {
    ".jpeg",
    ".jpg",
    ".png",
    ".svg",
    ".tif",
    ".tiff",
    ".txt",
}
NO_SI_NOTE = (
    "No separate Supporting Information file is available on the ChemRxiv article page.\n"
)
VIDEO_ONLY_SI_NOTE = (
    "ChemRxiv provides only video Supporting Information; video files were not downloaded.\n"
)
DOWNLOAD_TIMEOUT_SECONDS = 600


class SubmissionDownloadError(RuntimeError):
    """The requested submission could not be acquired and verified."""


def parse_doi(value: str) -> str:
    normalized = value.casefold()
    record = r"(?:chemrxiv\.\d+|chemrxiv-\d{4}-[a-z0-9]+)"
    if not re.fullmatch(rf"10\.26434/{record}/v\d+", normalized):
        raise argparse.ArgumentTypeError(
            "provide a versioned ChemRxiv DOI such as "
            "10.26434/chemrxiv.15007432/v1"
        )
    return normalized


def debug_json(path: str, method: str = "GET") -> dict[str, Any]:
    request = Request(f"{DEBUG_BASE_URL}{path}", method=method)
    try:
        with urlopen(request, timeout=15) as response:
            payload = json.load(response)
    except (OSError, URLError, json.JSONDecodeError) as exc:
        raise SubmissionDownloadError(
            "Cannot communicate with Chromium on the localhost debugging port 9222."
        ) from exc
    if not isinstance(payload, dict):
        raise SubmissionDownloadError("Chromium returned an invalid DevTools response.")
    return payload


def open_tab(url: str) -> dict[str, Any]:
    return debug_json(f"/json/new?{quote(url, safe='')}", method="PUT")


def close_tab(tab_id: str) -> None:
    try:
        with urlopen(f"{DEBUG_BASE_URL}/json/close/{tab_id}", timeout=10):
            pass
    except HTTPError as exc:
        if exc.code != 404:
            print(
                f"warning: Chromium tab {tab_id} could not be closed: {exc}",
                file=sys.stderr,
            )
    except OSError as exc:
        print(
            f"warning: Chromium tab {tab_id} could not be closed: {exc}",
            file=sys.stderr,
        )


def evaluate_article_links(tab: dict[str, Any]) -> list[str]:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        reply = send_command(
            tab["webSocketDebuggerUrl"],
            "Runtime.evaluate",
            {"expression": ARTICLE_LINKS_EXPRESSION, "returnByValue": True},
        )
        value = reply.get("result", {}).get("result", {}).get("value")
        if isinstance(value, str):
            links = json.loads(value)
            if any("/doi/pdf/" in link for link in links):
                return list(dict.fromkeys(links))
        time.sleep(1)
    raise SubmissionDownloadError(
        "The ChemRxiv article page did not expose download links within 45 seconds."
    )


def article_links(doi: str) -> list[str]:
    tab = open_tab(f"https://chemrxiv.org/doi/{doi}")
    try:
        return evaluate_article_links(tab)
    finally:
        close_tab(tab["id"])


def supplement_links(doi: str) -> list[str]:
    return [
        link for link in article_links(doi) if f"/doi/suppl/{doi}/" in link
    ]


def links_for_current_version(doi: str, links: list[str]) -> list[str]:
    record, version_text = doi.rsplit("/", 1)
    version = int(version_text.removeprefix("v"))
    if version <= 1 or len(links) <= 1:
        return links

    previous_doi = f"{record}/v{version - 1}"
    try:
        previous_names = {
            unquote(Path(urlsplit(link).path).name).casefold()
            for link in supplement_links(previous_doi)
        }
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError):
        return links
    changed_links = [
        link
        for link in links
        if unquote(Path(urlsplit(link).path).name).casefold() not in previous_names
    ]
    return changed_links or links


def wait_for_download(expected_name: str) -> Path:
    expected_path = CHROMIUM_DOWNLOAD_DIRECTORY / expected_name
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if expected_path.is_file():
            initial_size = expected_path.stat().st_size
            time.sleep(0.75)
            if expected_path.exists() and expected_path.stat().st_size == initial_size:
                return expected_path
        time.sleep(0.5)
    raise SubmissionDownloadError(
        f"Chromium did not produce {expected_name!r} within "
        f"{DOWNLOAD_TIMEOUT_SECONDS} seconds."
    )


def download(url: str, expected_name: str) -> Path:
    CHROMIUM_DOWNLOAD_DIRECTORY.mkdir(parents=True, exist_ok=True)
    expected_path = CHROMIUM_DOWNLOAD_DIRECTORY / expected_name
    if expected_path.exists():
        raise SubmissionDownloadError(
            f"The expected browser filename already exists: {expected_path}"
        )
    tab = open_tab(url)
    try:
        return wait_for_download(expected_name)
    finally:
        close_tab(tab["id"])


def submission_stem(doi: str) -> str:
    record, version = doi.split("/", 1)[1].rsplit("/", 1)
    return f"{record.removeprefix('chemrxiv.')}-{version}"


def main_download_name(doi: str) -> str:
    record, version = doi.split("/", 1)[1].rsplit("/", 1)
    return f"{record}_{version}.pdf"


def safe_filename(filename: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-.") or "supplement"


def verify_download(path: Path, expected_extension: str) -> None:
    if path.stat().st_size == 0:
        raise SubmissionDownloadError(f"Downloaded file {path.name!r} is empty.")
    with path.open("rb") as downloaded_file:
        header = downloaded_file.read(8)
    if expected_extension == ".pdf" and not header.startswith(b"%PDF-"):
        raise SubmissionDownloadError(f"Downloaded file {path.name!r} is not a PDF.")
    if expected_extension == ".png" and header != b"\x89PNG\r\n\x1a\n":
        raise SubmissionDownloadError(f"Downloaded file {path.name!r} is not a PNG.")
    if expected_extension in {".jpg", ".jpeg"} and not header.startswith(b"\xff\xd8\xff"):
        raise SubmissionDownloadError(f"Downloaded file {path.name!r} is not a JPEG.")
    if expected_extension in {".tif", ".tiff"} and header[:4] not in {
        b"II*\x00",
        b"MM\x00*",
    }:
        raise SubmissionDownloadError(f"Downloaded file {path.name!r} is not a TIFF.")
    if expected_extension == ".svg":
        with path.open(encoding="utf-8", errors="strict") as downloaded_file:
            prefix = downloaded_file.read(4096).casefold()
        if "<svg" not in prefix:
            raise SubmissionDownloadError(f"Downloaded file {path.name!r} is not an SVG.")
    if expected_extension in {".docx", ".xlsx", ".zip"}:
        if not zipfile.is_zipfile(path):
            raise SubmissionDownloadError(
                f"Downloaded file {path.name!r} is not a valid ZIP container."
            )
        with zipfile.ZipFile(path) as archive:
            corrupt_member = archive.testzip()
        if corrupt_member is not None:
            raise SubmissionDownloadError(
                f"Downloaded ZIP container {path.name!r} has a corrupt member: "
                f"{corrupt_member!r}."
            )


def move_download(source: Path, destination: Path, expected_extension: str) -> None:
    verify_download(source, expected_extension)
    if destination.exists():
        raise SubmissionDownloadError(f"Target already exists: {destination}")
    source.replace(destination)


def fetch_inline_supplement(tab: dict[str, Any], url: str, target: Path) -> None:
    expression = f"""
        (async () => {{
            const response = await fetch({json.dumps(url)}, {{credentials: 'include'}});
            if (!response.ok) {{
                throw new Error(`HTTP ${{response.status}} ${{response.statusText}}`);
            }}
            const bytes = new Uint8Array(await response.arrayBuffer());
            const chunks = [];
            for (let offset = 0; offset < bytes.length; offset += 32768) {{
                chunks.push(String.fromCharCode(...bytes.subarray(offset, offset + 32768)));
            }}
            return btoa(chunks.join(''));
        }})()
    """
    reply = send_command(
        tab["webSocketDebuggerUrl"],
        "Runtime.evaluate",
        {"expression": expression, "awaitPromise": True, "returnByValue": True},
    )
    if "error" in reply or "exceptionDetails" in reply.get("result", {}):
        detail = reply.get("error") or reply.get("result", {}).get("exceptionDetails")
        raise SubmissionDownloadError(
            f"Chromium could not fetch inline SI {url!r}: {detail}"
        )
    encoded = reply.get("result", {}).get("result", {}).get("value")
    if not isinstance(encoded, str):
        raise SubmissionDownloadError(
            f"Chromium returned no data for inline SI URL {url!r}."
        )
    try:
        content = base64.b64decode(encoded, validate=True)
    except binascii.Error as exc:
        raise SubmissionDownloadError(
            f"Chromium returned invalid data for inline SI URL {url!r}."
        ) from exc

    temporary_target = target.with_name(f".{target.name}.tmp")
    if temporary_target.exists():
        raise SubmissionDownloadError(f"Temporary target already exists: {temporary_target}")
    try:
        temporary_target.write_bytes(content)
        verify_download(temporary_target, target.suffix.casefold())
        temporary_target.replace(target)
    except BaseException:
        temporary_target.unlink(missing_ok=True)
        raise
    print(f"supplement\t{target.name}\t{target.stat().st_size}", flush=True)


def write_si_note(path: Path, text: str, resume: bool) -> None:
    if path.exists():
        if resume and path.read_text(encoding="utf-8") == text:
            print(f"existing supplement-note\t{path.name}\t{path.stat().st_size}")
            return
        raise SubmissionDownloadError(f"Target already exists: {path}")
    path.write_text(text, encoding="utf-8")
    print(f"supplement-note\t{path.name}\t{path.stat().st_size}", flush=True)


def retain_supplement(
    link: str,
    target: Path,
    expected_extension: str,
    download_name: str,
    resume: bool,
    article_tab: dict[str, Any] | None = None,
) -> None:
    if target.exists():
        if not resume:
            raise SubmissionDownloadError(f"Target already exists: {target}")
        verify_download(target, expected_extension)
        print(f"existing supplement\t{target.name}\t{target.stat().st_size}")
        return
    if expected_extension in BROWSER_FETCH_EXTENSIONS:
        if article_tab is None:
            raise SubmissionDownloadError(
                "An authenticated article tab is required to fetch inline SI."
            )
        fetch_inline_supplement(article_tab, link, target)
        return
    downloaded = download(link, download_name)
    move_download(downloaded, target, expected_extension)
    print(f"supplement\t{target.name}\t{target.stat().st_size}", flush=True)


def verified_archive_members(archive_path: Path) -> set[str]:
    if not zipfile.is_zipfile(archive_path):
        raise SubmissionDownloadError(f"Existing archive is invalid: {archive_path}")
    with zipfile.ZipFile(archive_path) as archive:
        corrupt_member = archive.testzip()
        members = set(archive.namelist())
    if corrupt_member is not None:
        raise SubmissionDownloadError(
            f"Existing archive has a corrupt member: {corrupt_member!r}."
        )
    return members


def download_submission(doi: str, output_directory: Path, resume: bool) -> None:
    output_directory.mkdir(parents=True, exist_ok=True)
    stem = submission_stem(doi)
    main_target = output_directory / f"{stem}.pdf"
    if main_target.exists():
        if not resume:
            raise SubmissionDownloadError(f"Target already exists: {main_target}")
        verify_download(main_target, ".pdf")
        print(f"existing main\t{main_target.name}\t{main_target.stat().st_size}")

    links = article_links(doi)
    main_links = [link for link in links if f"/doi/pdf/{doi}" in link]
    if not main_links:
        raise SubmissionDownloadError("The article page has no main PDF link.")

    if not main_target.exists():
        downloaded_main = download(main_links[0], main_download_name(doi))
        move_download(downloaded_main, main_target, ".pdf")
        print(f"main\t{main_target.name}\t{main_target.stat().st_size}", flush=True)

    all_supplements = links_for_current_version(
        doi,
        [link for link in links if f"/doi/suppl/{doi}/" in link],
    )
    retained_supplements = [
        link
        for link in all_supplements
        if Path(unquote(urlsplit(link).path)).suffix.casefold()
        not in VIDEO_EXTENSIONS
    ]
    if not all_supplements:
        write_si_note(output_directory / f"{stem}-si.txt", NO_SI_NOTE, resume)
    elif not retained_supplements:
        write_si_note(output_directory / f"{stem}-si.txt", VIDEO_ONLY_SI_NOTE, resume)

    document_links: list[tuple[str, str]] = []
    additional_links: list[tuple[str, str]] = []
    for link in retained_supplements:
        original_name = unquote(Path(urlsplit(link).path).name)
        collection = (
            document_links
            if Path(original_name).suffix.casefold() in DOCUMENT_EXTENSIONS
            else additional_links
        )
        collection.append((link, original_name))

    for index, (link, original_name) in enumerate(document_links, start=1):
        extension = Path(original_name).suffix.casefold()
        suffix = "-si" if index == 1 else f"-si-{index}"
        target = output_directory / f"{stem}{suffix}{extension}"
        retain_supplement(link, target, extension, original_name, resume)

    if additional_links:
        archive_path = output_directory / f"{stem}-si-additional.zip"
        if archive_path.exists():
            if not resume:
                raise SubmissionDownloadError(f"Target already exists: {archive_path}")
            expected_names = {name for _, name in additional_links}
            if verified_archive_members(archive_path) != expected_names:
                raise SubmissionDownloadError(
                    f"Existing archive does not contain the expected files: {archive_path}"
                )
            print(
                f"existing additional\t{archive_path.name}\t{archive_path.stat().st_size}"
            )
            return

        article_tab = open_tab(f"https://chemrxiv.org/doi/{doi}")
        try:
            evaluate_article_links(article_tab)
            staged_files: list[tuple[Path, str]] = []
            for link, original_name in additional_links:
                extension = Path(original_name).suffix.casefold()
                target = output_directory / f"{stem}-si-{safe_filename(original_name)}"
                retain_supplement(
                    link,
                    target,
                    extension,
                    original_name,
                    resume,
                    article_tab,
                )
                staged_files.append((target, original_name))
        finally:
            close_tab(article_tab["id"])
        with zipfile.ZipFile(
            archive_path, "x", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for path, original_name in staged_files:
                archive.write(path, arcname=original_name)
        with zipfile.ZipFile(archive_path) as archive:
            corrupt_member = archive.testzip()
        if corrupt_member is not None:
            raise SubmissionDownloadError(
                f"Created archive has a corrupt member: {corrupt_member!r}."
            )
        for path, _ in staged_files:
            path.unlink()
        print(
            f"additional\t{archive_path.name}\t{archive_path.stat().st_size}",
            flush=True,
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Download one ChemRxiv submission through Chromium on localhost port 9222."
        )
    )
    parser.add_argument("doi", type=parse_doi, help="versioned ChemRxiv DOI")
    parser.add_argument("output_directory", type=Path)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="verify and reuse files already retained for this submission",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        download_submission(args.doi, args.output_directory.resolve(), args.resume)
    except SubmissionDownloadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
