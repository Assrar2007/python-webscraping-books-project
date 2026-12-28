from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def listing_html() -> str:
    return (FIXTURES / "listing_page.html").read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def detail_html() -> str:
    return (FIXTURES / "detail_page.html").read_text(encoding="utf-8")


@pytest.fixture()
def store(tmp_path):
    from booksapp.storage import CatalogStore

    return CatalogStore(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
