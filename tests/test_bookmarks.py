import pymupdf
import pytest

from pdfeditor.core import DeletePages, Document, MovePages
from pdfeditor.core.bookmarks import SetBookmarks, new_bookmark, read_bookmarks, to_toc


@pytest.fixture
def doc(pdf5) -> Document:
    d = Document.open(pdf5)
    d.pdf.set_toc([
        [1, "Intro", 1],
        [2, "Detail", 2, {"kind": pymupdf.LINK_GOTO, "page": 1, "to": pymupdf.Point(0, 300)}],
        [1, "Website", -1, {"kind": pymupdf.LINK_URI, "uri": "https://example.org"}],
        [1, "End", 5],
    ])
    return d


def test_read_tree(doc):
    intro, web, end = read_bookmarks(doc)
    assert (intro.title, intro.page, [c.title for c in intro.children]) == ("Intro", 0, ["Detail"])
    assert intro.children[0].y == 300
    assert web.page == -1 and web.y is None
    assert end.page == 4


def test_round_trip_is_exact(doc):
    before = doc.pdf.get_toc(simple=False)
    doc.pdf.set_toc(to_toc(read_bookmarks(doc)))
    strip = lambda toc: [e[:3] + [{k: v for k, v in e[3].items() if k != "xref"}] for e in toc]  # noqa: E731
    assert strip(doc.pdf.get_toc(simple=False)) == strip(before)


def test_edit_undo_redo(doc):
    tree = read_bookmarks(doc)
    tree[0].children.append(new_bookmark("Added", 3, 120))
    tree[0].title = "Introduction"
    del tree[2]
    doc.execute(SetBookmarks(tree, "Add Bookmark"))
    after = [[1, "Introduction", 1], [2, "Detail", 2], [2, "Added", 4], [1, "Website", -1]]
    assert doc.pdf.get_toc() == after
    assert doc.history.undo_label == "Add Bookmark" and doc.is_dirty
    doc.undo()
    assert doc.pdf.get_toc() == [[1, "Intro", 1], [2, "Detail", 2], [1, "Website", -1], [1, "End", 5]]
    doc.redo()
    assert doc.pdf.get_toc() == after
    assert read_bookmarks(doc)[0].children[1].y == 120
    assert doc.pdf.get_toc(simple=False)[3][3]["uri"] == "https://example.org"


def test_saved_and_reopened(doc, tmp_path):
    tree = read_bookmarks(doc)
    tree.append(new_bookmark("Appendix", 2))
    doc.execute(SetBookmarks(tree))
    out = doc.save(tmp_path / "out.pdf")
    with pymupdf.open(out) as pdf:
        assert pdf.get_toc()[-1] == [1, "Appendix", 3]


def test_bookmarks_follow_page_moves(doc):
    doc.execute(MovePages([4], 0))  # "End" page to the front
    assert [b.page for b in read_bookmarks(doc)] == [1, -1, 0]
    doc.execute(DeletePages([1]))  # Intro's page
    doc.undo()
    assert doc.pdf.get_toc()[0] == [1, "Intro", 2]
