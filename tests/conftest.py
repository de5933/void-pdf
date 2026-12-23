from pathlib import Path

import pytest

from tests.helpers import make_pdf


@pytest.fixture
def pdf5(tmp_path) -> Path:
    return make_pdf(tmp_path / "five.pdf", 5)


@pytest.fixture
def pdf_factory(tmp_path):
    def factory(name: str = "doc.pdf", pages: int = 5, **kw) -> Path:
        return make_pdf(tmp_path / name, pages, **kw)

    return factory
