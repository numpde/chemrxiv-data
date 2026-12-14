#!/usr/bin/env python3
"""Render accepted records for one paper, optionally updating its dated index.

    python3 scripts/render_characterization_page.py records.json \
        --header header.html --output ext/YYYY-MM-DD/ID.html

The header contains the document opening through </header>. Records are a JSON
list of {caption, rows: [[label, value]], citations: [{source, file, pages}]}.
Values remain strings, verbatim. Scope, scientific grouping, source review and
SMILES verification belong upstream; this command checks presentation only.
"""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from html import escape
from pathlib import Path

from validate_characterization_html import (
    COMPOUND_IDENTITY_LABEL, SMILES_LABEL,
    DocumentParser, PAGE_ITEM, descendant_elements, elements, paper_title,
    render_document, text_content, validate_dated_index_projection,
    validate_navigation_text, validate_text,
)


def parse(source: str):
    parser = DocumentParser()
    parser.feed(source)
    parser.close()
    if parser.problems:
        raise ValueError("; ".join(p.message for p in parser.problems))
    return parser.root


def checked(source: str, path: Path, *, index: bool = False) -> None:
    problems = validate_navigation_text(source) if index else validate_text(source)
    if problems:
        raise ValueError("\n".join(f"{path}:{p.line}: {p.message}" for p in problems))


def listed_sources(header: str) -> dict[str, list[str]]:
    root = parse(header + "</main></body></html>")
    sources: dict[str, list[str]] = {}
    for node in descendant_elements(root):
        if node.tag == "li":
            match = re.fullmatch(r"([^:\n]+): ([^/\\\n]+) — [0-9a-f]{12}", text_content(node))
            if match:
                sources.setdefault(match[1], []).append(match[2])
    return sources


def render_page(header: str, records: list[dict]) -> str:
    sources = listed_sources(header)
    if not isinstance(records, list):
        raise ValueError("records must be a JSON list")
    if any(SMILES_LABEL.match(row[0]) for record in records for row in record.get("rows", [])):
        if 'src="../../smiles-viewer.js"' not in header:
            header = header.replace("</head>", '  <script src="../../smiles-viewer.js" defer="defer"></script>\n</head>')
    parts = [header]
    for number, record in enumerate(records, 1):
        if not isinstance(record, dict) or set(record) != {"caption", "rows", "citations"}:
            raise ValueError(f"record {number}: expected caption, rows and citations only")
        if not isinstance(record["caption"], str) or not record["caption"]:
            raise ValueError(f"record {number}: caption must be nonempty text")
        parts.append("<article><table><caption>" + escape(record["caption"]) + "</caption><tbody>")
        if not isinstance(record["rows"], list):
            raise ValueError(f"record {number}: rows must be a list")
        for row in record["rows"]:
            if not isinstance(row, list) or len(row) != 2 or not all(isinstance(v, str) for v in row):
                raise ValueError(f"record {number}: each row must contain two strings")
        rows = record["rows"]
        identity_end = 0
        while identity_end < len(rows) and COMPOUND_IDENTITY_LABEL.match(rows[identity_end][0].strip()):
            identity_end += 1
        remaining = rows[identity_end:]
        smiles = [row for row in remaining if SMILES_LABEL.match(row[0].strip())]
        measurements = [row for row in remaining if not SMILES_LABEL.match(row[0].strip())]
        for row in rows[:identity_end] + smiles + measurements:
            parts.append(f'<tr><th scope="row">{escape(row[0])}</th><td>{escape(row[1])}</td></tr>')
        parts.append("</tbody></table><footer>")
        grouped: dict[tuple[str, str], list[str]] = {}
        if not isinstance(record["citations"], list) or not record["citations"]:
            raise ValueError(f"record {number}: citations must be a nonempty list")
        for citation in record["citations"]:
            if not isinstance(citation, dict) or set(citation) != {"source", "file", "pages"}:
                raise ValueError(f"record {number}: citation requires source, file and pages")
            role, filename = citation["source"], citation["file"]
            if role not in ("Main", "SI") or filename not in sources.get(role, []):
                raise ValueError(f"record {number}: unlisted {role!r} source file {filename!r}")
            pages = citation["pages"]
            if not isinstance(pages, list) or not pages or not all(re.fullmatch(PAGE_ITEM, str(p)) for p in pages):
                raise ValueError(f"record {number}: pages must contain explicit valid page labels")
            target = grouped.setdefault((role, filename), [])
            target.extend(str(p) for p in pages if str(p) not in target)
        references = []
        for (role, filename), pages in sorted(grouped.items(), key=lambda item: item[0][0] != "Main"):
            label = f"SI ({filename})" if role == "SI" and len(sources["SI"]) > 1 else role
            plural = len(pages) > 1 or "–" in pages[0]
            references.append(f'<cite>{escape(label)}</cite>, {"pp." if plural else "p."} {", ".join(pages)}')
        parts.append("; ".join(references) + "</footer></article>")
    return render_document(parse("".join(parts) + "</main></body></html>"))


def update_index(source: str, filename: str, title: str, marks: list[str]) -> str:
    allowed = {"✓", "×", "✓×", "—", "○", "?", "✓?", "×?", "✓×?"}
    if len(marks) != 13 or any(mark not in allowed for mark in marks):
        raise ValueError("coverage requires 13 comma-separated method marks in index-column order")
    cells = [f"<td>{mark}</td>" for mark in marks]
    fragment = f'<table><tbody><tr><th scope="row"><a href="{escape(filename)}">{escape(title)}</a></th>'
    row_root = parse(fragment + "".join(cells) + "</tr></tbody></table>")
    replacement = next(n for n in descendant_elements(row_root) if n.tag == "tr")
    root = parse(source)
    tables = [n for n in descendant_elements(root) if n.tag == "table" and dict(n.attrs).get("class") == "coverage-index"]
    if len(tables) != 1:
        raise ValueError("dated index must contain one coverage-index table")
    bodies = [n for n in elements(tables[0]) if n.tag == "tbody"]
    if len(bodies) != 1:
        raise ValueError("dated index must contain one table body")
    body = bodies[0]
    matches = [n for n in elements(body) if any(a.tag == "a" and dict(a.attrs).get("href") == filename for a in descendant_elements(n))]
    if len(matches) > 1:
        raise ValueError(f"dated index repeats {filename!r}")
    if matches:
        body.children[body.children.index(matches[0])] = replacement
    else:
        body.children.append(replacement)
    return render_document(root)


def stage_output(path: Path, source: str) -> Path:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(source)
            stream.flush()
            staged.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o644)
        except OSError:
            staged.unlink(missing_ok=True)
            raise
    return staged


def write_outputs(outputs: dict[Path, str]) -> None:
    """Stage every candidate first; restore completed writes on a write error."""
    originals = {path: path.read_text(encoding="utf-8") if path.exists() else None for path in outputs}
    staged: dict[Path, Path] = {}
    replaced: list[Path] = []
    try:
        for path, source in outputs.items():
            if source != originals[path]:
                staged[path] = stage_output(path, source)
        for path, candidate in staged.items():
            candidate.replace(path)
            replaced.append(path)
    except OSError as error:
        failures = []
        for path in reversed(replaced):
            try:
                if originals[path] is None:
                    path.unlink()
                else:
                    rollback = stage_output(path, originals[path])
                    try:
                        rollback.replace(path)
                    finally:
                        rollback.unlink(missing_ok=True)
            except OSError as restore_error:
                failures.append(f"{path}: {restore_error}")
        if failures:
            raise OSError(f"{error}; could not restore outputs: {'; '.join(failures)}") from error
        raise
    finally:
        for candidate in staged.values():
            candidate.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--header", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--index", type=Path, help="update one row in an existing sibling dated index")
    parser.add_argument("--coverage", help="13 comma-separated marks, required with --index")
    args = parser.parse_args()
    try:
        if bool(args.index) != bool(args.coverage):
            raise ValueError("--index and --coverage must be supplied together")
        output = args.output.resolve()
        records = json.loads(args.records.read_text(encoding="utf-8"))
        page = render_page(args.header.read_text(encoding="utf-8"), records)
        checked(page, output)
        index = args.index.resolve() if args.index else None
        if index:
            if index.parent != output.parent or index.name != "index.html" or output == index:
                raise ValueError("page and dated index must be distinct sibling files")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", index.parent.name):
                raise ValueError("dated index directory must be YYYY-MM-DD")
            original = index.read_text(encoding="utf-8")
            title = paper_title(page)
            if title is None:
                raise ValueError("cannot determine the validated paper title")
            index_source = update_index(original, output.name, title, args.coverage.split(","))
            checked(index_source, index, index=True)
            with tempfile.TemporaryDirectory() as temporary:
                date = Path(temporary) / index.parent.name
                date.mkdir()
                for sibling in index.parent.glob("*.html"):
                    if sibling.name not in (output.name, "index.html"):
                        (date / sibling.name).symlink_to(sibling.resolve())
                (date / output.name).write_text(page, encoding="utf-8")
                staged_index = date / "index.html"
                staged_index.write_text(index_source, encoding="utf-8")
                problems = validate_dated_index_projection(staged_index, index_source)
                if problems:
                    raise ValueError("; ".join(p.message for p in problems))
            if index.read_text(encoding="utf-8") != original:
                raise ValueError("dated index changed during rendering; retry with its current contents")
        outputs = {output: page}
        if index:
            outputs[index] = index_source
        write_outputs(outputs)
        print(f"Rendered {len(records)} records: {output}")
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Cannot render characterization page: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
