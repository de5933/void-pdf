import pymupdf
import pytest

from pdfeditor.core import (
    Document,
    every_n_pages,
    merge_documents,
    merge_files,
    one_per_page,
    parse_ranges,
    split_document,
    split_output_names,
)
from tests.helpers import make_pdf, page_labels


def test_merge_files_order_and_bookmarks(tmp_path):
    a = make_pdf(tmp_path / "alpha.pdf", 2, label="A")
    b = make_pdf(tmp_path / "beta.pdf", 3, label="B")
    with pymupdf.open(b) as d:  # give beta its own outline, which should nest
        d.set_toc([[1, "Intro", 1], [2, "Detail", 2]])
        d.saveIncr()
    out = merge_files([b, a], tmp_path / "merged.pdf")
    assert page_labels(out) == ["B 1", "B 2", "B 3", "A 1", "A 2"]
    with pymupdf.open(out) as m:
        assert m.get_toc() == [[1, "beta", 1], [2, "Intro", 1], [3, "Detail", 2], [1, "alpha", 4]]


def test_merge_without_bookmarks(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1)
    out = merge_files([a, a], tmp_path / "m.pdf", bookmarks=False)
    with pymupdf.open(out) as m:
        assert m.page_count == 2 and m.get_toc() == []


def test_merge_keeps_annotations(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 1)
    with pymupdf.open(a) as d:
        d[0].add_rect_annot((50, 50, 150, 150))
        d.saveIncr()
    out = merge_files([a, a], tmp_path / "m.pdf")
    with pymupdf.open(out) as m:
        assert [len(list(p.annots())) for p in m] == [1, 1]


def test_merge_empty():
    with pytest.raises(ValueError):
        merge_documents([])


def test_merged_document_is_modified(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 2)
    with pymupdf.open(a) as src:
        doc = Document(merge_documents([("a", src)]), modified=True)
    assert doc.is_dirty and doc.path is None
    doc.save(tmp_path / "out.pdf")
    assert not doc.is_dirty


@pytest.mark.parametrize(
    "text, expected",
    [
        ("1-3, 4-10", [[0, 1, 2], list(range(3, 10))]),
        ("5", [[4]]),
        ("8-", [[7, 8, 9]]),
        ("-2", [[0, 1]]),
        (" 1 - 2 ,3", [[0, 1], [2]]),
        ("1-10", [list(range(10))]),
    ],
)
def test_parse_ranges(text, expected):
    assert parse_ranges(text, 10) == expected


@pytest.mark.parametrize("text", ["", "abc", "0", "11", "5-3", "1-11", "1--2", "3 4", ","])
def test_parse_ranges_errors(text):
    with pytest.raises(ValueError):
        parse_ranges(text, 10)


def test_every_n_and_one_per_page():
    assert every_n_pages(7, 3) == [[0, 1, 2], [3, 4, 5], [6]]
    assert one_per_page(3) == [[0], [1], [2]]
    with pytest.raises(ValueError):
        every_n_pages(5, 0)


def test_output_names():
    assert split_output_names("doc", [[0, 1, 2], [3], [0, 1, 2]]) == ["doc_p1-3.pdf", "doc_p4.pdf", "doc_p1-3_2.pdf"]


def test_split_document(tmp_path):
    src = pymupdf.open(make_pdf(tmp_path / "src.pdf", 10))
    out_dir = tmp_path / "out"
    paths = split_document(src, parse_ranges("1-3, 4-10", 10), out_dir, "src")
    assert [p.name for p in paths] == ["src_p1-3.pdf", "src_p4-10.pdf"]
    assert page_labels(paths[0]) == ["Page 1", "Page 2", "Page 3"]
    assert page_labels(paths[1])[0] == "Page 4" and len(page_labels(paths[1])) == 7
    paths = split_document(src, every_n_pages(10, 4), out_dir, "src")
    assert [len(page_labels(p)) for p in paths] == [4, 4, 2]
    paths = split_document(src, one_per_page(10), out_dir, "src")
    assert len(paths) == 10 and page_labels(paths[9]) == ["Page 10"]
    assert not [p for p in out_dir.iterdir() if p.suffix == ".tmp"]
