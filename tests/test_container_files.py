"""The container build copies only what its ignore file lets through."""
from fnmatch import fnmatch
from pathlib import Path

NEO = Path(__file__).resolve().parents[1]


def test_the_container_gets_every_data_file_the_package_reads():
    allowed = [line[1:] for line in (NEO / "Dockerfile.dockerignore").read_text().splitlines() if line.startswith("!")]
    needed = [p.relative_to(NEO).as_posix() for p in (NEO / "taset_neo").glob("*.json")]
    assert needed and [n for n in needed if not any(fnmatch(n, a) for a in allowed)] == []
