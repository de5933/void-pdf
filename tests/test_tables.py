import openpyxl
import pymupdf
import pytest

from pdfeditor.core import Document, find_tables, to_number, write_xlsx
from tests.helpers import draw_table

SALES = [["Region", "Q1", "Q2", "Total"],
         ["North", "1,250.00", "980.50", "2,230.50"],
         ["South", "$3,100", "2,900", "6,000"],
         ["West", "12%", "(450.00)", "-450"]]


@pytest.fixture
def tables_pdf(tmp_path):
    pdf = pymupdf.open()
    p = pdf.new_page()
    p.insert_text((72, 60), "Quarterly sales", fontsize=16)
    draw_table(p, SALES)
    draw_table(p, [["Code", "Qty"], ["007", "3"], ["A12", "15"]], origin=(72, 300))
    pdf.new_page().insert_text((72, 72), "No tables on this page.")
    p = pdf.new_page()
    draw_table(p, [["Name", "Score"], ["Ann", "91"], ["Bob", "78"], ["Cy", "85"]], ruled=False)
    p.insert_text((72, 400), "An ordinary paragraph below.")
    path = tmp_path / "tables.pdf"
    pdf.save(path)
    return path


@pytest.mark.parametrize("text,expected", [
    ("1,250.00", (1250.0, "#,##0.00")),
    ("980.50", (980.5, "0.00")),
    ("-450", (-450, "0")),
    ("(450.00)", (-450.0, "0.00;(0.00)")),
    ("12%", (0.12, "0%")),
    ("$3,100", (3100, '"$"#,##0')),
    ("2024", (2024, "0")),
    ("0.5", (0.5, "0.0")),
])
def test_to_number(text, expected):
    value, fmt = to_number(text)
    assert value == pytest.approx(expected[0]) and fmt == expected[1]


@pytest.mark.parametrize("text", ["007", "A12", "1.2.3", "12/03/2024", "(5", "", "n/a", "1,25"])
def test_to_number_leaves_text(text):
    assert to_number(text) is None


def test_find_ruled_tables(tables_pdf):
    doc = Document.open(tables_pdf)
    found = find_tables(doc, range(doc.page_count))
    assert [(t.page, t.number) for t in found] == [(0, 1), (0, 2)]  # unruled table not found
    assert found[0].rows == SALES
    assert found[0].caption == "Page 1, table 1"


def test_find_unruled_tables(tables_pdf):
    doc = Document.open(tables_pdf)
    found = find_tables(doc, [2], detect_unruled=True)
    assert found and found[0].rows[0] == ["Name", "Score"]
    assert ["Bob", "78"] in found[0].rows
    assert all(any(cell for cell in row) for row in found[0].rows)  # empty rows dropped


def test_progress_can_stop(tables_pdf):
    doc = Document.open(tables_pdf)
    seen = []
    find_tables(doc, [0, 1, 2], progress=lambda n: seen.append(n) or False)
    assert seen == [1]


def test_write_sheet_per_table(tables_pdf, tmp_path):
    doc = Document.open(tables_pdf)
    out = write_xlsx(find_tables(doc, range(doc.page_count)), tmp_path / "out.xlsx")
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames == ["p1 t1", "p1 t2"]
    ws = wb["p1 t1"]
    assert [c.value for c in ws[1]] == ["Region", "Q1", "Q2", "Total"]
    assert ws["A1"].font.bold and ws.freeze_panes == "A2"
    assert ws["B2"].value == 1250.0 and ws["B2"].number_format == "#,##0.00"
    assert ws["C4"].value == -450.0 and ws["B4"].value == pytest.approx(0.12)
    assert ws["B3"].value == 3100
    codes = wb["p1 t2"]
    assert codes["A2"].value == "007" and codes["B2"].value == 3  # IDs stay text


def test_write_one_sheet_and_text_only(tables_pdf, tmp_path):
    doc = Document.open(tables_pdf)
    found = find_tables(doc, range(doc.page_count))
    out = write_xlsx(found, tmp_path / "one.xlsx", one_sheet=True, convert_numbers=False)
    ws = openpyxl.load_workbook(out).active
    col_a = [c.value for c in ws["A"]]
    assert col_a[0] == "Page 1, table 1" and "Page 1, table 2" in col_a
    assert ws["B3"].value == "1,250.00"


def test_write_nothing_raises(tmp_path):
    with pytest.raises(ValueError):
        write_xlsx([], tmp_path / "x.xlsx")
    assert not list(tmp_path.iterdir())
