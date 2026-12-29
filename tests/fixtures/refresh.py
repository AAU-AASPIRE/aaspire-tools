"""Copy the aseptic line's specs (its modules' and its line program's, with the AASs that is made from) into the tests' fixture cell: python tests/fixtures/refresh.py [line]

The tools' tests run without a line, on copies of its specs. ``test_fixtures.py`` fails when the copies are
behind the line beside this repository."""
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
COPIES = HERE / "cell"
FOLDERS = ("modules", "lines")
LINE = HERE.parents[2] / "aseptic-line"


def texts(cell: Path) -> dict[str, str]:
    """The specs, components and AASs of ``cell``, by their path in it."""
    return {path.relative_to(cell).as_posix(): path.read_text(encoding="utf-8")
            for folder in FOLDERS for path in sorted((cell / folder).rglob("*.*"))
            if path.suffix in (".yaml", ".json")}


if __name__ == "__main__":
    line = Path(sys.argv[1]) if len(sys.argv) > 1 else LINE
    found = texts(line / "cell")
    if not found:
        sys.exit(f"no specs in {line / 'cell'}")
    shutil.rmtree(COPIES, ignore_errors=True)
    for name, text in found.items():
        (COPIES / name).parent.mkdir(parents=True, exist_ok=True)
        (COPIES / name).write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(found)} specs copied from {line}")
