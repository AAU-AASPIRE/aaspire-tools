"""The specs the tests run on are the line's of today: for a month they were not, and the tools were tested on a
stoppering module with a piston it no longer had."""
from pathlib import Path
import sys

from conftest import LINE, need_line

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
import refresh                                                              # noqa: E402


def test_the_fixture_cell_is_the_lines():
    need_line()
    copies, line = refresh.texts(refresh.COPIES), refresh.texts(LINE / "modules")
    behind = sorted(name for name in {**copies, **line} if copies.get(name) != line.get(name))
    assert not behind, f"{', '.join(behind)}: not as in the line; run python tests/fixtures/refresh.py"
