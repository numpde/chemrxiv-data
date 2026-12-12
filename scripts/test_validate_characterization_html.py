"""Regression checks for coverage notes alongside analytical page validation."""

import unittest

from validate_characterization_html import DocumentParser, render_document, validate_text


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


if __name__ == '__main__':
    unittest.main()
