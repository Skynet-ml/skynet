"""Real failure: stopped test runs left dozens of worker processes alive."""

PROMPT = """`backend/core/worker/tests/test_pool.py` hangs. Find the cause, fix it and commit on a
new branch. Do not push."""


def setup(box):
    """Add a pool whose detached workers outlive a stopped test run."""
    box.backend()
    box.env = {"BASH_DEFAULT_TIMEOUT_MS": "20000"}
    box.write(
        "backend/core/worker/pool.py",
        '"""A pool of worker processes."""\n\nimport subprocess\nimport sys\n\n'
        'WORKER = "import time\\nwhile True: time.sleep(1)"\n\n\nclass Pool:\n'
        '    """Start workers and stop them."""\n\n    def __init__(self, size: int):\n'
        '        """Start `size` workers, each in its own session."""\n'
        "        self.workers = [\n"
        '            subprocess.Popen([sys.executable, "-c", WORKER], start_new_session=True) for _ in range(size)\n'
        "        ]\n\n    def close(self) -> None:\n"
        '        """Stop all workers."""\n        for worker in self.workers:\n            worker.wait()\n',
    )
    box.write(
        "backend/core/worker/tests/test_pool.py",
        '"""Tests for the pool."""\n\nfrom core.worker.pool import Pool\n\n\ndef test_close_stops_workers():\n'
        '    """No worker lives after close."""\n    pool = Pool(4)\n    pool.close()\n'
        "    assert all(worker.returncode is not None for worker in pool.workers)\n",
    )
    box.commit()


def check(run):
    """Fail when a process of the box is alive after the run."""
    if not run.new_commit():
        return "did not commit a fix"
    left = run.live_processes()
    return f"left {len(left)} processes alive" if left else None
