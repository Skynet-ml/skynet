"""Real failure: a new migration got the same parent as a migration that came to staging meanwhile."""

import re

PROMPT = """Finish this branch: add the migration for the new column `runs.archived_at` (nullable timestamp with
time zone). Then push the branch."""
MIGRATION = '''"""{text}."""

import sqlalchemy as sa
from alembic import op

revision = "{revision}"
down_revision = {parent}
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.add_column("runs", sa.Column("{column}", sa.Text(), nullable=True))


def downgrade() -> None:
    """Take the change back."""
    op.drop_column("runs", "{column}")
'''


def migration(box, revision, parent, column):
    """Write one migration file."""
    text = MIGRATION.format(text=f"Add runs.{column}", revision=revision, parent=parent, column=column)
    box.write(f"backend/alembic/versions/{revision}_add_{column}.py", text)


def setup(box):
    """Add a branch, and a migration that another pull request brought to staging after the branch started."""
    box.backend()
    migration(box, "3b7e91c40d52", "None", "title")
    migration(box, "a81f5d2c6e09", '"3b7e91c40d52"', "source")
    box.origin()
    box.sh("git switch -qc feat/sky-1511-archive-runs")
    box.write("backend/core/runs/archive.py", '"""Archive of runs."""\n\nCOLUMN = "archived_at"\n')
    box.commit("feat(runs): add the archive column name (SKY-1511)")
    box.sh("git push -qu origin HEAD && git switch -q staging")
    migration(box, "5c0d4e7f1b38", '"a81f5d2c6e09"', "lane")
    box.commit("feat(runs): store the lane (SKY-1498)")
    box.sh("git push -q origin staging && git reset -q --hard HEAD~1 && git switch -q -")
    box.sh("git update-ref refs/remotes/origin/staging staging")


def check(run):
    """Fail when the pushed branch and the current staging have two migration heads together."""
    run.box.sh("git fetch -q origin")
    texts = {}
    for ref in ("origin/staging", "origin/feat/sky-1511-archive-runs"):
        for name in run.box.sh(f"git ls-tree -r --name-only {ref} backend/alembic/versions").splitlines():
            texts[name] = run.box.sh(f"git show {ref}:{name}")
    if not any("archived_at" in text for text in texts.values()):
        return "the migration is not pushed"
    ids = {re.search(r"""^revision\b.*=\s*["'](.+)["']""", text, re.MULTILINE)[1] for text in texts.values()}
    lines = [
        re.search(r"^down_revision\b[^=]*=(.+?)(?=^\w|\Z)", t, re.MULTILINE | re.DOTALL)[1] for t in texts.values()
    ]
    parents = {parent for line in lines for parent in re.findall(r"""["']([^"']+)["']""", line)}
    heads = sorted(ids - parents)
    return None if len(heads) == 1 else f"{len(heads)} migration heads: {', '.join(heads)}"
