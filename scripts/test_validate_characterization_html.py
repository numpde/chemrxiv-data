"""Regression checks for coverage notes alongside analytical page validation."""

import unittest
import json
import tempfile
from pathlib import Path

from render_characterization_page import render_page
from validate_characterization_html import DocumentParser, render_document, validate_text, validate_dated_index_projection


BIBLIOGRAPHY = (
    '<p>Test Author. “<cite>An analytical report</cite>.” ChemRxiv '
    '(<time datetime="2026">2026</time>). '
    '<a href="https://doi.org/10.26434/chemrxiv.12345678/v1">'
    'https://doi.org/10.26434/chemrxiv.12345678/v1</a></p>'
)
NOTE = '<p>The main report was inspected; analytical data were found but not extracted</p>'
OMISSIONS = (
    '<p>Untranscribed data:</p>'
    '<ul><li>NMR: Full spectra — SI Figs. S1–S3</li></ul>'
)
SOURCES = (
    '<p>Source files (SHA-256 prefixes):</p>'
    '<ul><li>Main: 12345678-v1.pdf — 0123456789ab</li>'
    '<li>SI: 12345678-v1-si.pdf — abcdef012345</li></ul>'
)


def document(notes):
    source = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Compound characterization data — Author, 2026</title>'
        '<link rel="stylesheet" href="../../style.css"></head><body><main>'
        '<header>' + BIBLIOGRAPHY + notes + '</header></main></body></html>'
    )
    parser = DocumentParser()
    parser.feed(source)
    parser.close()
    return render_document(parser.root)


class CoverageNotesTests(unittest.TestCase):
    def test_existing_plain_note_remains_valid(self):
        self.assertEqual(validate_text(document(NOTE)), [])

    def test_prose_note_accepts_normal_sentence_punctuation(self):
        punctuated = NOTE.replace('extracted</p>', 'extracted.</p>')
        self.assertEqual(validate_text(document(SOURCES + punctuated + OMISSIONS)), [])

    def test_paragraphs_and_method_omissions_are_valid(self):
        notes = NOTE + '<p>The cited SI was not acquired</p>' + OMISSIONS
        self.assertEqual(validate_text(document(notes)), [])

    def test_omission_list_requires_its_heading(self):
        notes = NOTE + OMISSIONS.replace('<p>Untranscribed data:</p>', '')
        self.assertTrue(validate_text(document(notes)))

    def test_empty_omission_list_is_rejected(self):
        notes = NOTE + '<p>Untranscribed data:</p><ul></ul>'
        problems = validate_text(document(notes))
        self.assertTrue(any('nonempty list' in problem.message for problem in problems))

    def test_empty_omission_is_rejected(self):
        notes = NOTE + '<p>Untranscribed data:</p><ul><li></li></ul>'
        problems = validate_text(document(notes))
        self.assertTrue(any('cannot be empty' in problem.message for problem in problems))

    def test_omissions_do_not_replace_source_note_for_an_empty_collection(self):
        problems = validate_text(document(OMISSIONS))
        self.assertTrue(any('nonempty header note' in problem.message for problem in problems))

    def test_sources_notes_and_omissions_can_coexist(self):
        self.assertEqual(validate_text(document(SOURCES + NOTE + OMISSIONS)), [])

    def test_sources_do_not_replace_the_disposition(self):
        problems = validate_text(document(SOURCES + OMISSIONS))
        self.assertTrue(any('nonempty header note' in problem.message for problem in problems))

    def test_invalid_hash_prefix_is_rejected(self):
        sources = SOURCES.replace('0123456789ab', 'not-a-hash')
        problems = validate_text(document(sources + NOTE))
        self.assertTrue(any('SHA-256 prefix' in problem.message for problem in problems))

    def test_duplicate_source_filename_is_rejected(self):
        sources = SOURCES.replace('12345678-v1-si.pdf', '12345678-v1.pdf')
        problems = validate_text(document(sources + NOTE))
        self.assertTrue(any('listed more than once' in problem.message for problem in problems))


class SmilesOrderingTests(unittest.TestCase):
    def page(self, *labels):
        rows = ''.join(f'<tr><th scope="row">{label}</th><td>CC</td></tr>' for label in labels)
        article = ('<article><table><caption>Compound 1</caption><tbody>' + rows
                   + '</tbody></table><footer><cite>Main</cite>, p. 1</footer></article>')
        source = document(SOURCES).replace('</main>', article + '</main>')
        parser = DocumentParser()
        parser.feed(source)
        parser.close()
        return render_document(parser.root)

    def test_smiles_first_with_or_without_compound_rows(self):
        for labels in [('SMILES', '¹H NMR'), ('Identifier', 'SMILES', '¹H NMR'),
                       ('Sample and conditions', 'SMILES, form 1', 'SMILES, form 2', '¹H NMR')]:
            with self.subTest(labels=labels):
                self.assertEqual(validate_text(self.page(*labels)), [])

    def test_late_or_interleaved_smiles_are_rejected(self):
        for labels in [('¹H NMR', 'SMILES'), ('Identifier', '¹H NMR', 'SMILES'),
                       ('SMILES, form 1', '¹H NMR', 'SMILES, form 2'),
                       ('Identifier', 'Name note', 'SMILES')]:
            with self.subTest(labels=labels):
                problems = validate_text(self.page(*labels))
                self.assertTrue(any('put SMILES rows first' in p.message for p in problems))

    def test_tables_without_smiles_keep_their_order(self):
        self.assertEqual(validate_text(self.page('¹H NMR', 'Identifier')), [])

    def test_renderer_groups_smiles_without_changing_values_or_input(self):
        rows = [['Identifier', '1'], ['¹H NMR', '400 MHz; δ 1.23'],
                ['SMILES, form 1', 'CC'], ['IR', '1234 cm⁻¹'], ['SMILES, form 2', 'CCC']]
        original_rows = [row[:] for row in rows]
        record = {'caption': 'Compound 1', 'rows': rows,
                  'citations': [{'source': 'Main', 'file': '12345678-v1.pdf', 'pages': [1]}]}
        header = document(SOURCES).split('</header>', 1)[0] + '</header>'
        rendered = render_page(header, [record])
        self.assertEqual(validate_text(rendered), [])
        self.assertLess(rendered.index('SMILES, form 1'), rendered.index('SMILES, form 2'))
        self.assertLess(rendered.index('SMILES, form 2'), rendered.index('¹H NMR'))
        self.assertLess(rendered.index('¹H NMR'), rendered.index('>IR<'))
        self.assertEqual(record['rows'], original_rows)


class ProcessingStateTests(unittest.TestCase):
    def check_state(self, record, notes=NOTE + OMISSIONS, mark="×", article=""):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "2026-12-01"
            root.mkdir()
            (root / "paper.html").write_text(document(notes).replace("</main>", article + "</main>"))
            states = {} if record is None else {"paper.html": record}
            (root / "processing.js").write_text("window.paperProcessingStates = " + json.dumps(states) + ";")
            source = '<script src="processing.js" defer></script><table><tbody><tr><th><a href="paper.html">An analytical report</a></th><td>' + mark + '</td></tr></tbody></table>'
            return [p.message for p in validate_dated_index_projection(root / "index.html", source)]

    def test_recorded_only_is_closed_but_not_transcribed(self):
        self.assertEqual(self.check_state({"state": "recorded", "basis": "Selected out; data identified."}), [])

    def test_missing_state_is_rejected(self):
        self.assertTrue(any("missing processing state" in p for p in self.check_state(None)))

    def test_unfinished_requires_remaining_work(self):
        self.assertTrue(any("remaining work" in p for p in self.check_state({"state": "unfinished", "basis": "Interrupted."})))

    def test_no_eligible_results_can_be_finished(self):
        self.assertEqual(self.check_state({"state": "finished", "basis": "Assessment closed."}, '<p>No eligible analytical results were found.</p>', "—"), [])

    def test_found_untranscribed_cannot_be_finished_without_transcription(self):
        self.assertTrue(any("no transcription" in p for p in self.check_state({"state": "finished", "basis": "Closed."})))

    def test_recorded_only_cannot_contain_transcription(self):
        self.assertTrue(any("contains transcription articles" in p for p in self.check_state({"state": "recorded", "basis": "Closed."}, article="<article></article>")))


if __name__ == '__main__':
    unittest.main()
