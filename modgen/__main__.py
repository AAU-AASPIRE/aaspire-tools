"""python -m modgen [cell/modules/filling.yaml ...]: regenerate ModLib and the modules' 4diac projects.

    python -m modgen --list    # project|folder|type manifest|package per line, ModLib first (for build-modules.ps1)
"""
import argparse
from contextlib import nullcontext
from pathlib import Path

from . import LIBRARY_PROJECT, generate, generate_library, line_specs, load_any, manifest_path, project_dir, combined_specs, specs, library_specs
from .fbxml import laid_out_anew
from .library import LIB


def main():
    """Validate module specifications and regenerate the library and module projects."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("spec", nargs="*", help="Module specifications (default: all cell/modules/*.yaml and the test module)")
    parser.add_argument("--list", action="store_true", help="Only list the projects, generate nothing")
    parser.add_argument("--relayout", action="store_true",
                        help="Lay every block and state machine of the given projects out anew. This throws away what somebody "
                             "arranged in the IDE (Filling and Stoppering are): only when they ask for it. A type whose groups move "
                             "gets another hash, so the IDE deploys it only to a FORTE built anew. "
                             "Default: keep everything where it is")
    args = parser.parse_args()
    paths = [Path(p) for p in args.spec] or [*specs(), *combined_specs(), *line_specs(), *library_specs()]
    if args.list:
        rows = [(LIBRARY_PROJECT, LIB)] + [(s.project, s.package) for s in map(load_any, paths)]
        for project, package in rows:
            print(project, project_dir(project), manifest_path(project), package, sep="|")
        return
    with laid_out_anew() if args.relayout else nullcontext():
        write(paths)
    print("Build all modules into one FORTE: build-modules.ps1 in forte-runtime [-Config modules-win | pi/modules-pi]")


def write(paths: list[Path]):
    """Regenerate the library and the modules of ``paths``."""
    library = generate_library()
    print(f"Generated {library.root} ({sum(e for *_, e in library.manifest)} exported types)")
    for path in paths:
        project = generate(load_any(path))
        print(f"Generated {project.root} ({sum(e for *_, e in project.manifest)} exported types)")


if __name__ == "__main__":
    main()
