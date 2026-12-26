# Load tests

These scenarios run the current run path in process: the engine loop, the
actor tree, the step log and the tree sandbox (SKY-727). The model is a mock
and the boxes are local or fake. They need no running server and spend no
money.

| Scenario | What it checks | Runs by default |
| --- | --- | --- |
| `reference_shapes` | Four small run shapes finish with the exact result that their score formula gives. | Yes |
| `chaos_gate` | The same shapes finish correctly when boxes and workers die, and a replay does no new work. | Yes |
| `swarm_10k` | The step log keeps the target commit rate and step wait for 10,000 agents. | No, only when named |

The module docstring of each scenario gives its full gate.

## Run them

From `backend/`:

```bash
.venv/bin/python -m load_tests.run_all
.venv/bin/python -m load_tests.run_all --scenarios=chaos_gate
```

`--help` lists the flags. Each scenario flag sets the `LOAD_TEST_*` variable
that it names.

## Run the swarm gate

The swarm gate passes only with about 10,000 agents, on a throwaway Postgres
and a local S3 server such as MinIO. Set `LOAD_TEST_SWARM_DB_URL`,
`LOAD_TEST_SWARM_S3_BUCKET` and `LOAD_TEST_SWARM_S3_ENDPOINT` in the
environment. The database name must start with `loadtest`. Then run:

```bash
.venv/bin/python -m load_tests.run_all --scenarios=swarm_10k --swarm-agents=10000
```

## Results

Each run writes a JSON and a Markdown report to `load_tests/results/`. The
process exits with 1 when a gate fails and with 2 for an unknown scenario name.

A pass does not show how the HTTP API, the frontend or a real provider behaves
under load.
