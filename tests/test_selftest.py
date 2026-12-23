from pdfeditor.selftest import run


def test_selftest_passes(tmp_path):
    report = tmp_path / "report.txt"
    assert run(str(report)) == 0
    text = report.read_text()
    assert "RESULT: all checks passed" in text and text.count("PASS") == 5
