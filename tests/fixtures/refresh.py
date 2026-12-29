"""Copy the aseptic line's module specs into the tests' fixture cell: python tests/fixtures/refresh.py [line]

The tools' tests run without a line, on copies of its specs. ``test_fixtures.py`` fails when the copies are
behind the line beside this repository."""
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
COPIES = HERE / "cell" / "modules"
LINE = HERE.parents[2] / "aseptic-line"


def texts(folder: Path) -> dict[str, str]:
    """The specs and components in ``folder``, by their path in it."""
    return {path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8") for path in sorted(folder.rglob("*.yaml"))}


if __name__ == "__main__":
    line = Path(sys.argv[1]) if len(sys.argv) > 1 else LINE
    found = texts(line / "cell" / "modules")
    if not found:
        sys.exit(f"no specs in {line / 'cell' / 'modules'}")
    shutil.rmtree(COPIES, ignore_errors=True)
    for name, text in found.items():
        (COPIES / name).parent.mkdir(parents=True, exist_ok=True)
        (COPIES / name).write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(found)} specs copied from {line}")
