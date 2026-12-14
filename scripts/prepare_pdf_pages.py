#!/usr/bin/env python3
"""Cache text, page previews and native images for one PDF review batch.

Example:
    python3 scripts/prepare_pdf_pages.py data/paper-si.pdf \
        --pages 42,60-64 --output /tmp/paper-si

Requires Python 3.11+, Poppler and Pillow. Page numbers are physical and 1-based.
Native images preserve printed labels without requiring a reviewer to crop a large page render. Use the page preview
and caption to identify experimental versus predicted panels; image order does
not establish their meaning. This tool performs no OCR or data transcription.
Adjacent pages are included as context because captions can cross page breaks.
The rendered page is authoritative: native images may contain clipped content
and omit vector labels or arrows overlaid in the PDF.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    raise SystemExit("Cannot prepare PDF review pages: Pillow is required") from None


def run(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr.strip()}")
    if result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr)
    return result.stdout


def selected_pages(value: str, count: int) -> list[int]:
    pages = set()
    for item in value.split(","):
        bounds = item.strip().split("-")
        if len(bounds) not in (1, 2) or any(not part.isdigit() for part in bounds):
            raise ValueError("--pages must contain physical page numbers or ranges, such as 42,60-64")
        first, last = int(bounds[0]), int(bounds[-1])
        if not 1 <= first <= last <= count:
            raise ValueError(f"page range {item!r} is outside this PDF's 1–{count} pages")
        pages.update(range(first, last + 1))
    return sorted(pages)


def repeated_image_objects(pdf: Path) -> dict[str, list[int]]:
    objects: dict[str, set[int]] = {}
    for line in run("pdfimages", "-list", str(pdf)).splitlines():
        fields = line.split()
        if (len(fields) >= 12 and fields[0].isdigit() and fields[2] == "image"
                and fields[10].isdigit() and fields[11].isdigit()):
            key = " ".join(fields[10:12])
            objects.setdefault(key, set()).add(int(fields[0]))
    return {key: sorted(pages) for key, pages in objects.items() if len(pages) > 1}


def native_images(pdf: Path, page: int, output: Path) -> list[dict]:
    listing = run("pdfimages", "-f", str(page), "-l", str(page), "-list", str(pdf))
    rows = []
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) >= 12 and fields[0].isdigit() and fields[1].isdigit():
            rows.append({"number": int(fields[1]), "type": fields[2],
                         "width": int(fields[3]), "height": int(fields[4]),
                         "object": fields[10] if fields[10] == "[inline]" else " ".join(fields[10:12])})
    run("pdfimages", "-f", str(page), "-l", str(page), "-png", str(pdf), str(output / "image"))
    images = []
    for index, row in enumerate(rows):
        filename = f"image-{row['number']:03}.png"
        path = output / filename
        if not path.is_file():
            raise RuntimeError(f"pdfimages did not create expected file {path.name} for page {page}")
        if row["type"] != "image":
            continue
        entry = {**row, "file": filename, "view": filename}
        if index + 1 < len(rows) and rows[index + 1]["type"] == "smask":
            mask = output / f"image-{rows[index + 1]['number']:03}.png"
            with Image.open(path) as raw, Image.open(mask) as alpha:
                if raw.size != alpha.size:
                    entry["note"] = "Separate alpha mask has a different size; use the page preview"
                else:
                    rgba = raw.convert("RGBA")
                    rgba.putalpha(alpha.convert("L"))
                    visible = Image.new("RGBA", rgba.size, "white")
                    visible.alpha_composite(rgba)
                    entry["view"] = f"image-{row['number']:03}-visible.png"
                    visible.convert("RGB").save(output / entry["view"])
            entry["alpha_mask"] = mask.name
        images.append(entry)
    return images


def prepare_page(pdf: Path, page: int, text: str, output: Path) -> tuple[Path, bool]:
    target = output / f"page-{page:04}"
    receipt = target / "page.json"
    if receipt.is_file():
        info = json.loads(receipt.read_text())
        expected = ["page.txt", "page.png"]
        for image in info["images"]:
            expected.extend([image["file"], image["view"]])
            if "alpha_mask" in image:
                expected.append(image["alpha_mask"])
        if all((target / name).is_file() for name in expected):
            return receipt, False
        raise RuntimeError(f"Incomplete cached page at {target}; remove that page directory and retry")
    if target.exists():
        raise RuntimeError(f"Unfinished page directory {target}; remove it and retry")
    temporary = Path(tempfile.mkdtemp(prefix=f".page-{page:04}-", dir=output))
    try:
        (temporary / "page.txt").write_text(text)
        run("pdftoppm", "-f", str(page), "-l", str(page), "-r", "120", "-png",
            "-singlefile", str(pdf), str(temporary / "page"))
        images = native_images(pdf, page, temporary)
        info = {"physical_page": page, "text": "page.txt", "preview": "page.png", "images": images}
        (temporary / "page.json").write_text(json.dumps(info, indent=2) + "\n")
        temporary.rename(target)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return receipt, True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--pages", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--no-context", action="store_true", help="omit adjacent boundary pages")
    parser.add_argument("--rotate", type=int, choices=(0, 90, 180, 270), default=0,
                        help="also cache native-image reading copies rotated clockwise")
    args = parser.parse_args()
    try:
        pdf = args.pdf.resolve(strict=True)
        for tool in ("pdfinfo", "pdftotext", "pdfimages", "pdftoppm"):
            if not shutil.which(tool):
                raise RuntimeError(f"Required Poppler command is unavailable: {tool}")
        count = next(int(line.split(":", 1)[1]) for line in run("pdfinfo", str(pdf)).splitlines()
                     if line.startswith("Pages:"))
        pages = selected_pages(args.pages, count)
        context_pages = [] if args.no_context else sorted({
            adjacent for page in pages for adjacent in (page - 1, page + 1)
            if 1 <= adjacent <= count and adjacent not in pages
        })
        with pdf.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=True)
        with (output / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            source = output / "source.json"
            if source.exists() and json.loads(source.read_text())["sha256"] != digest:
                raise RuntimeError(f"Cache {output} belongs to another PDF; choose a different --output directory")
            if not source.exists():
                if any(item.name != ".lock" for item in output.iterdir()):
                    raise RuntimeError(f"Cache {output} has no source identity; choose an empty --output directory")
                staged_source = output / ".source.json"
                staged_source.write_text(json.dumps({"file": str(pdf), "sha256": digest, "pages": count}, indent=2) + "\n")
                staged_source.replace(source)
            source_info = json.loads(source.read_text())
            if "repeated_images" not in source_info:
                source_info["repeated_images"] = repeated_image_objects(pdf)
                staged_source = output / ".source.json"
                staged_source.write_text(json.dumps(source_info, indent=2) + "\n")
                staged_source.replace(source)
            text_file = output / "source.txt"
            if not text_file.exists():
                text = run("pdftotext", "-layout", str(pdf), "-")
                staged = output / ".source.txt"
                staged.write_text(text)
                staged.replace(text_file)
            texts = text_file.read_text().split("\f")
            if len(texts) < count:
                raise RuntimeError("pdftotext returned fewer page boundaries than pdfinfo; cache cannot be used")
            for page in sorted(pages + context_pages):
                receipt, created = prepare_page(pdf, page, texts[page - 1], output)
                info = json.loads(receipt.read_text())
                for image in info["images"]:
                    image["also_on_physical_pages"] = [
                        other for other in source_info["repeated_images"].get(image["object"], [])
                        if other != page
                    ]
                    if args.rotate:
                        original = receipt.parent / image["view"]
                        reading = original.with_name(f"{original.stem}-cw{args.rotate}.png")
                        if not reading.exists():
                            operation = {90: Image.Transpose.ROTATE_270,
                                         180: Image.Transpose.ROTATE_180,
                                         270: Image.Transpose.ROTATE_90}[args.rotate]
                            staged_image = reading.with_suffix(".png.tmp")
                            with Image.open(original) as pixels:
                                pixels.transpose(operation).save(staged_image, format="PNG")
                            staged_image.replace(reading)
                        image.setdefault("reading_views", {})[str(args.rotate)] = reading.name
                rendered = json.dumps(info, indent=2) + "\n"
                if receipt.read_text() != rendered:
                    staged_receipt = receipt.with_suffix(".json.tmp")
                    staged_receipt.write_text(rendered)
                    staged_receipt.replace(receipt)
                role = "context" if page in context_pages else "requested"
                print(f"{'Prepared' if created else 'Reused'} {role} {receipt}", flush=True)
            batch = {"source": str(source), "physical_pages": pages,
                     "context_only_pages": context_pages,
                     "reading_rotation_clockwise": args.rotate,
                     "note": "Bind figures and captions using page layout; context pages are not automatically assigned for transcription"}
            key = hashlib.sha256(json.dumps(pages).encode()).hexdigest()[:8]
            handoff = output / f"batch-{pages[0]:04}-{pages[-1]:04}-{key}.json"
            staged_handoff = handoff.with_suffix(".json.tmp")
            staged_handoff.write_text(json.dumps(batch, indent=2) + "\n")
            staged_handoff.replace(handoff)
            print(f"Handoff {handoff}", flush=True)
    except (OSError, RuntimeError, ValueError, StopIteration) as exc:
        parser.exit(1, f"Cannot prepare PDF review pages: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
