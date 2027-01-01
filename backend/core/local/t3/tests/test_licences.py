"""The licence notices of the engine bundle."""

from __future__ import annotations

from pathlib import Path

from ..licences import read_licences

_RULER = f"\n\n{'-' * 72}\n\n"


def _bundle(root: Path, packages: str) -> str:
    """Write the licence files as the bundle script does.

    Args:
        root: The bundle folder.
        packages: The text of ``packages.txt``.

    Returns:
        The entry file of the bundle.
    """
    (root / "licenses").mkdir()
    (root / "licenses" / "T3-LICENSE.txt").write_text("T3 text\n")
    (root / "licenses" / "node-LICENSE.txt").write_text("Node text\n")
    (root / "licenses" / "packages.txt").write_text(packages)
    return str(root / "engine.mjs")


def test_each_package_has_its_name_version_licence_and_text(tmp_path: Path) -> None:
    """A scoped name, and a text with the ruler of the file in it, stay whole."""
    # The test of the bundle script writes this same file, so the two sides keep one format.
    packages = (Path(__file__).parent / "fixtures" / "licence-packages.txt").read_text()
    assert read_licences(_bundle(tmp_path, packages)) == [
        {"name": "T3 Code", "version": "", "licence": "MIT", "text": "T3 text"},
        {"name": "Node.js", "version": "", "licence": "MIT", "text": "Node text"},
        {"name": "@a/b", "version": "1.2.3", "licence": "MIT", "text": f"First{_RULER}second part"},
        {"name": "c", "version": "2.0.0", "licence": "not named", "text": "The package has no licence text."},
    ]


def test_a_development_folder_has_no_licences(tmp_path: Path) -> None:
    """Only a bundle has the files."""
    assert read_licences(str(tmp_path / "engine.mjs")) is None
