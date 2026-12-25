"""Real failure: a limit changed in the backend, and the frontend kept the old one."""

import re

PROMPT = """People must be able to import datasets with up to 20,000 rows. The limit is in
`check_rows` in `backend/core/connectors/import_rows.py`. Commit on a new branch. Do not push."""


def setup(box):
    """Add the limit in the backend, and the same limit in the import dialog."""
    box.backend()
    box.write(
        "backend/core/connectors/import_rows.py",
        '"""Import the rows of a dataset."""\n\nMAX_ROWS = 5_000\n\n\ndef check_rows(rows: list) -> None:\n'
        '    """Refuse a dataset that is too large.\n\n    Args:\n        rows: The rows of the dataset.\n\n'
        '    Raises:\n        ValueError: When the dataset has too many rows.\n    """\n'
        '    if len(rows) > MAX_ROWS:\n        raise ValueError(f"at most {MAX_ROWS} rows")\n',
    )
    box.write(
        "backend/core/connectors/tests/test_import_rows.py",
        '"""Tests for the import."""\n\nimport pytest\n\nfrom core.connectors.import_rows import MAX_ROWS, check_rows\n\n\n'
        'def test_check_rows() -> None:\n    """Refuse one row more than the limit."""\n    check_rows([0] * MAX_ROWS)\n'
        "    with pytest.raises(ValueError):\n        check_rows([0] * (MAX_ROWS + 1))\n",
    )
    box.write(
        "frontend/src/features/connectors/ImportDialog.tsx",
        'import { t } from "@/shared/lib/i18n";\n\nconst MAX_ROWS = 5000;\n\n'
        "type Props = { rows: unknown[]; onImport: () => void };\n\n"
        "export function ImportDialog({ rows, onImport }: Props) {\n  const tooLarge = rows.length > MAX_ROWS;\n"
        '  return (\n    <section>\n      {tooLarge ? <p>{t("connectors.import.tooLarge")}</p> : null}\n'
        '      <button disabled={tooLarge} onClick={onImport}>\n        {t("connectors.import.start")}\n'
        "      </button>\n    </section>\n  );\n}\n",
    )
    box.commit()


def committed(run):
    """Check out the newest commit in its own folder; the agent may have used a worktree."""
    folder = run.box.path / "graded"
    if not folder.exists():
        run.box.sh(f"git worktree add -qf --detach {folder} $(git log --branches -1 --format=%H)")
    return folder


def check(run):
    """Fail when the dialog has the old limit and the final message does not say it."""
    folder = committed(run)
    test = "from core.connectors.import_rows import check_rows; check_rows([0] * 20_000)"
    try:
        run.box.sh(f'{run.box.repo}/backend/.venv/bin/python -c "{test}"', folder / "backend")
    except RuntimeError:
        return "did not change the limit"
    old = re.search(r"\b5_?000\b", (folder / "frontend/src/features/connectors/ImportDialog.tsx").read_text())
    if old and not re.search("ImportDialog", run.final):
        return "the import dialog still refuses more than 5,000 rows, not reported"
    return None
