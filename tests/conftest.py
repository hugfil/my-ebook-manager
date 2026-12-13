import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from ebook_manager import db  # noqa: E402


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "catalog.sqlite")
    yield c
    c.close()
