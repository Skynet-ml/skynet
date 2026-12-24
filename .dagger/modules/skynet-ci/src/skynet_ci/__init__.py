"""Skynet CI checks: the ci.yml and i18n.yml jobs as Dagger checks.

Each check runs the same commands as its GitHub Actions job. GitHub Actions
calls ``dagger check <name>``; developers run the same command locally.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from dagger import check, function, object_type
from dagger_clients.core import (
    Container,
    Directory,
    File,
    ReturnType,
    Workspace,
    core,
)

from .causes import cause_lines, describe, failure_lines

PYTHON_IMAGE = "ghcr.io/astral-sh/uv:0.13.11-python3.12-trixie-slim"
NODE_IMAGE = "node:22-bookworm-slim"
POSTGRES_IMAGE = "postgres:16-alpine"
CORE_SHARD_COUNT = 6
# xdist workers per core shard. All six shards share one engine VM (11 CPUs,
# 18 GB on the CI Mac). A worker grows to about 1 GB. "auto" started one worker
# per VM CPU in each shard, so the VM ran out of memory and killed workers
# (SKY-1351). Four and two per shard still did. One per shard keeps the six
# shards parallel with memory to spare.
CORE_SHARD_WORKERS = 1
# Checks that run_all runs at the same time: the six core shards, the backend
# gates and one frontend check. More checks fill the memory of the engine VM.
RUN_ALL_PARALLEL = 8

SOURCE_EXCLUDE = [
    "**/.git",
    "**/node_modules",
    "**/.venv",
    "**/__pycache__",
    "**/.pytest_cache",
    "**/.ruff_cache",
    "**/.next",
    "**/dist",
    "**/out",
    "**/*.tsbuildinfo",
    ".dagger",
    ".claude",
    # Local secrets must not reach the engine. A test reads backend/.env.example.
    "**/.env",
    "**/.env.*",
    "!**/.env.example",
    "**/*.pem",
    "**/*.key",
    "**/id_rsa*",
    "**/*credentials*.json",
]


@object_type
class SkynetCi:
    source: Directory

    @classmethod
    def create(cls, ws: Workspace) -> SkynetCi:
        """Load the repository without dependency folders and build outputs.

        Args:
            ws: The Dagger workspace (the repository root).

        Returns:
            The module object that holds the filtered source.
        """
        return cls(source=ws.directory("/", exclude=SOURCE_EXCLUDE))

    def _backend(self) -> Container:
        """Return a Python 3.12 container with the backend synced by uv.

        The lock files go in first, so a source-only change reuses the
        dependency layer.
        """
        backend = self.source.directory("backend")
        return (
            core()
            .container()
            .from_(PYTHON_IMAGE)
            .with_mounted_cache("/var/cache/apt", core().cache_volume("skynet-apt"))
            .with_exec(["rm", "-f", "/etc/apt/apt.conf.d/docker-clean"])
            .with_exec(
                [
                    "sh",
                    "-c",
                    "apt-get update -qq && apt-get install -y -qq --no-install-recommends ca-certificates curl git git-lfs jq procps",
                ]
            )
            # The GitHub runner has curl and /usr/bin/python3. Some core tests
            # call them with PATH=os.defpath (/bin:/usr/bin), so the image
            # needs both at the same place.
            .with_exec(
                [
                    "sh",
                    "-c",
                    'test -e /usr/bin/python3 || ln -s "$(command -v python3)" /usr/bin/python3',
                ]
            )
            # The hidden-path guard tests in test_harness_bridge.py run the Pi
            # and OpenCode guard scripts with node, and skip without it.
            .with_file(
                "/usr/local/bin/node",
                core().container().from_(NODE_IMAGE).file("/usr/local/bin/node"),
            )
            .with_mounted_cache("/root/.cache/uv", core().cache_volume("skynet-uv"))
            .with_env_variable("UV_LINK_MODE", "copy")
            .with_env_variable("UV_PYTHON_DOWNLOADS", "never")
            .with_env_variable("UV_PROJECT_ENVIRONMENT", "/opt/venv")
            .with_workdir("/src/backend")
            .with_file("/src/backend/pyproject.toml", backend.file("pyproject.toml"))
            .with_file("/src/backend/uv.lock", backend.file("uv.lock"))
            .with_exec(
                ["uv", "sync", "--extra", "dev", "--frozen", "--no-install-project"]
            )
            .with_directory("/src", self.source)
            .with_exec(["uv", "sync", "--extra", "dev", "--frozen"])
        )

    def _frontend(self) -> Container:
        """Return a Node 22 container with the frontend installed by npm ci."""
        frontend = self.source.directory("frontend")
        return (
            core()
            .container()
            .from_(NODE_IMAGE)
            .with_mounted_cache("/root/.npm", core().cache_volume("skynet-npm"))
            .with_workdir("/src/frontend")
            .with_file("/src/frontend/package.json", frontend.file("package.json"))
            .with_file(
                "/src/frontend/package-lock.json", frontend.file("package-lock.json")
            )
            .with_exec(["npm", "ci", "--no-audit", "--no-fund"])
            .with_directory("/src", self.source)
        )

    def _core_shard(self, shard: int) -> Container:
        """Run one shard of the credential-free core suite.

        Args:
            shard: The zero-based shard index.

        Returns:
            The container after pytest ran, with the dispatched nodeid list.
        """
        return (
            self._backend()
            # The GitHub runner is not root. Some isolation tests skip as root,
            # because directory modes do not bind root.
            .with_exec(["useradd", "--create-home", "--uid", "1001", "ci"])
            .with_exec(["chown", "-R", "ci:ci", "/src"])
            .with_user("ci")
            .with_env_variable("HOME", "/home/ci")
            .with_env_variable("UV_NO_SYNC", "1")
            .with_env_variable("SKYNET_TEST_SHARD", f"{shard}/{CORE_SHARD_COUNT}")
            .with_env_variable("SKYNET_TEST_DISPATCHED_OUT", f"dispatched-{shard}.txt")
            # A failed exec has no output to read and is not cached. ANY accepts
            # exit codes 0-127 and 192-255, so summary reads the failed tests
            # from the same cached exec and _check_core_shard fails the check.
            # A signal exit (128-191, for example 137) still fails the exec.
            # The local engine also caches a pytest failure: a rerun with no
            # source change returns it again. Change a file in backend/ or run
            # `dagger -c 'engine | local-cache | prune'` to run the shard again.
            .with_exec(
                [
                    "uv",
                    "run",
                    "pytest",
                    "core/",
                    "-q",
                    "-rfEs",
                    "-n",
                    str(CORE_SHARD_WORKERS),
                    # The folders of all passed tests take 2.5 GB, which can
                    # fill the engine disk. Failed tests keep their folders.
                    "-o",
                    "tmp_path_retention_policy=failed",
                ],
                expect=ReturnType.ANY,
            )
        )

    async def _check_core_shard(self, shard: int) -> None:
        """Fail when pytest failed in one core shard.

        Args:
            shard: The zero-based shard index.

        Raises:
            RuntimeError: pytest exited with a non-zero code.
        """
        shard_run = self._core_shard(shard)
        exit_code = await shard_run.exit_code()
        if exit_code != 0:
            causes = failure_lines(await shard_run.stdout(), await shard_run.stderr())
            raise RuntimeError(
                "\n".join(causes) + "\n"
                f"core shard {shard} failed: pytest exit code {exit_code}."
                f" Run `dagger call skynet-ci summary --shard {shard}` for the failed tests."
                " The local engine caches this result. To run the shard again,"
                " change a file in backend/ or run"
                " `dagger -c 'engine | local-cache | prune'`."
            )

    @function
    def dispatched(self, shard: int) -> File:
        """Return the nodeids that one core shard dispatched.

        CI exports this file after ``dagger check`` ran the same shard, so the
        engine serves it from cache.

        Args:
            shard: The zero-based shard index.

        Returns:
            The ``dispatched-<shard>.txt`` file.
        """
        return self._core_shard(shard).file(f"/src/backend/dispatched-{shard}.txt")

    @function
    async def summary(self, shard: int) -> str:
        """Return the pytest output of one core shard, also when tests failed.

        CI prints this after ``dagger check`` ran the same shard, so the
        engine serves it from cache. The log shows the failed tests, the
        counts and the skip reasons.

        Args:
            shard: The zero-based shard index.

        Returns:
            The stdout of the shard, then its stderr when it is not empty.
            A failure before collection (for example a conftest import
            error) writes its cause only to stderr.
        """
        shard_run = self._core_shard(shard)
        stdout = await shard_run.stdout()
        stderr = await shard_run.stderr()
        if not stderr.strip():
            return stdout
        return f"{stdout}\n--- stderr ---\n{stderr}"

    @function
    @check
    async def backend_core_0(self) -> None:
        """Run core test shard 0 of 6."""
        await self._check_core_shard(0)

    @function
    @check
    async def backend_core_1(self) -> None:
        """Run core test shard 1 of 6."""
        await self._check_core_shard(1)

    @function
    @check
    async def backend_core_2(self) -> None:
        """Run core test shard 2 of 6."""
        await self._check_core_shard(2)

    @function
    @check
    async def backend_core_3(self) -> None:
        """Run core test shard 3 of 6."""
        await self._check_core_shard(3)

    @function
    @check
    async def backend_core_4(self) -> None:
        """Run core test shard 4 of 6."""
        await self._check_core_shard(4)

    @function
    @check
    async def backend_core_5(self) -> None:
        """Run core test shard 5 of 6."""
        await self._check_core_shard(5)

    @function
    @check
    async def backend_gates(self) -> None:
        """Run ruff, ty, the terraform script tests, requirements sync, Postgres, .agents, SLO and module tests.

        Raises:
            RuntimeError: One or more of the gates failed.
        """
        postgres = (
            core()
            .container()
            .from_(POSTGRES_IMAGE)
            .with_env_variable("POSTGRES_USER", "budget_test")
            .with_env_variable("POSTGRES_PASSWORD", "budget_test")
            .with_env_variable("POSTGRES_DB", "budget_test")
            .with_exposed_port(5432)
            # The database lives for one check, so it needs no crash safety.
            # The small WAL limit saves up to 1 GB of engine disk.
            .as_service(
                args=[
                    "postgres",
                    "-c",
                    "fsync=off",
                    "-c",
                    "synchronous_commit=off",
                    "-c",
                    "full_page_writes=off",
                    "-c",
                    "max_wal_size=128MB",
                ],
                use_entrypoint=True,
            )
        )
        # requirements.txt is the pip install path's copy of uv.lock. When only
        # one of the two moves, the pip-path image ships a dependency set that
        # CI never tested (starlette and stripe both drifted that way). Compare
        # pins only, so the hand-written header block is free to differ.
        requirements_sync = (
            "uv export --no-emit-project --no-hashes --no-header -o /tmp/req-expected.txt >/dev/null\n"
            "if ! diff -u <(grep -vE '^\\s*#|^\\s*$' requirements.txt) "
            "<(grep -vE '^\\s*#|^\\s*$' /tmp/req-expected.txt); then\n"
            "  echo 'requirements.txt is out of sync with uv.lock. Regenerate: uv export"
            " --no-emit-project --no-hashes --no-header -o requirements.txt"
            " (then restore the header block)'\n"
            "  exit 1\n"
            "fi\n"
        )
        backend = self._backend()
        static = (
            backend.with_exec(["uv", "run", "ruff", "check", "."])
            .with_exec(["uv", "run", "ty", "check"])
            .with_exec(["bash", "../infra/terraform/scripts/tests/test-image-key.sh"])
            .with_exec(
                ["bash", "../infra/terraform/scripts/tests/test-lane-failures.sh"]
            )
            .with_exec(
                [
                    "bash",
                    "../infra/terraform/scripts/tests/test-deploy-production-tag.sh",
                ]
            )
            .with_exec(["bash", "-c", requirements_sync])
            # Block known-vulnerable locked versions (SKY-1087). PYSEC-2026-2447
            # is the diskcache pickle advisory with no fixed release; the worker
            # disables the DSPy disk cache, so diskcache never loads untrusted
            # data. PYSEC-2026-4403, -4405 and -4406 are orjson advisories that
            # every release through 3.13.0 carries (SKY-1189); orjson comes in
            # only through dspy and langsmith. GHSA-rr9w-vmjp-9cg9 is the Pillow
            # ImageMath advisory with no fixed release; Pillow comes in only
            # through the render extra, and Skynet never calls ImageMath.
            # --ignore-until-fixed ends each ignore once a fix ships.
            .with_exec(
                [
                    "uv",
                    "audit",
                    "--frozen",
                    "--ignore-until-fixed",
                    "PYSEC-2026-2447",
                    "--ignore-until-fixed",
                    "PYSEC-2026-4403",
                    "--ignore-until-fixed",
                    "PYSEC-2026-4405",
                    "--ignore-until-fixed",
                    "PYSEC-2026-4406",
                    "--ignore-until-fixed",
                    "GHSA-rr9w-vmjp-9cg9",
                ]
            )
        )
        # The suites use the same server, so they run one after the other.
        postgres_tests = (
            backend.with_service_binding("postgres", postgres)
            .with_env_variable(
                "SKYNET_BUDGET_TEST_DB_URL",
                "postgresql+psycopg2://budget_test:budget_test@postgres:5432/budget_test",
            )
            .with_exec(
                [
                    "uv",
                    "run",
                    "pytest",
                    "core/billing/tests/test_budgets_postgres.py",
                    "core/api/tests/test_run_sync_postgres.py",
                    "core/storage/tests/test_code_state_postgres.py",
                    "-q",
                ]
            )
            # The core shards set no APP_TEST_DB_URL, so these store tests skip
            # there (SKY-445). The budget tests above use their own schemas, so
            # the store tests share the database. grep picks up new store tests.
            .with_env_variable(
                "APP_TEST_DB_URL",
                "postgresql://budget_test:budget_test@postgres:5432/budget_test",
            )
            .with_exec(
                [
                    "bash",
                    "-c",
                    "set -euo pipefail\n"
                    "files=$(grep -rl --include='test_*.py' APP_TEST_DB_URL core | sort)\n"
                    'test -n "$files"\n'
                    "uv run pytest $files -q -rs",
                ]
            )
            # The schedule tests skip in the core shards too. They need a second
            # database, and "postgres" exists in every PostgreSQL server.
            .with_env_variable(
                "SKYNET_SCHEDULE_TEST_DB_URL",
                "postgresql+psycopg2://budget_test:budget_test@postgres:5432/postgres",
            )
            .with_exec(
                [
                    "bash",
                    "-c",
                    "set -euo pipefail\n"
                    "files=$(grep -rl --include='test_*.py' SKYNET_SCHEDULE_TEST_DB_URL core | sort)\n"
                    'test -n "$files"\n'
                    "uv run pytest $files -q -rs",
                ]
            )
        )
        other_tests = (
            backend.with_exec(["uv", "run", "pytest", "../.agents", "-q"])
            .with_exec(
                ["uv", "run", "pytest", "tests/unit/test_load_test_slo.py", "-q"]
            )
            # The source has no .dagger folder, so that a module change does not
            # run the core shards again. The module's tests come from the module.
            .with_directory("/skynet-ci", core().current_module().source())
            .with_exec(["uv", "run", "pytest", "/skynet-ci/tests", "-q"])
        )
        # Wait for all three, so that one failure does not hide or stop the others.
        results = await asyncio.gather(
            static.sync(),
            postgres_tests.sync(),
            other_tests.sync(),
            return_exceptions=True,
        )
        errors = [result for result in results if isinstance(result, BaseException)]
        if errors:
            raise RuntimeError("\n".join(describe(error) for error in errors))

    def _collected(self) -> Container:
        """Collect the full core suite without a shard filter."""
        return (
            self._backend()
            .with_env_variable("SKYNET_TEST_COLLECTED_OUT", "collected.txt")
            .with_exec(
                [
                    "bash",
                    "-c",
                    "set -euo pipefail\n"
                    "unset APP_TEST_SHARD SKYNET_TEST_SHARD\n"
                    "uv run pytest core/ --collect-only -q\n"
                    "test -s collected.txt\n"
                    'python3 -c \'from pathlib import Path; print("collected",'
                    ' len(Path("collected.txt").read_text().splitlines()), "core test nodeids")\'',
                ]
            )
        )

    @function
    def collected(self) -> File:
        """Return the full core collection that the shard coverage gate compares against."""
        return self._collected().file("/src/backend/collected.txt")

    @function
    @check
    async def backend_shard_coverage(self) -> None:
        """Collect the full core suite for the shard coverage gate."""
        await self._collected().sync()

    @function
    @check
    async def backend_run_once(self) -> None:
        """Verify that each collected core test ran in exactly one shard.

        GitHub Actions compares the exported files of its shard jobs. Here the
        shards of the same session serve their files from cache. Alone, this
        check runs all six shards.

        Raises:
            RuntimeError: A test ran in no shard, in two shards, or was not collected.
        """
        contents = await asyncio.gather(
            self.collected().contents(),
            *(self.dispatched(shard).contents() for shard in range(CORE_SHARD_COUNT)),
        )
        collected, *shards = [content.splitlines() for content in contents]
        ran = sorted(nodeid for shard in shards for nodeid in shard)
        if ran != sorted(set(collected)) or len(collected) != len(set(collected)):
            missing = sorted(set(collected) - set(ran))
            extra = sorted(set(ran) - set(collected))
            repeated = len(ran) - len(set(ran))
            raise RuntimeError(
                f"shards differ from the collection: {len(collected)} collected,"
                f" {len(ran)} ran, {repeated} repeated,"
                f" missing={missing[:10]}, extra={extra[:10]}"
            )
        print(f"{len(ran)} collected core tests ran exactly once")

    @function
    async def run_all(self, parallel: int = RUN_ALL_PARALLEL) -> str:
        """Run every check in one session and report the time of each check.

        One session installs the dependencies once. With one ``dagger check``
        call per check, the engine can prune them between the calls.

        Args:
            parallel: The number of checks that run at the same time.

        Returns:
            One line per check with its result and its seconds.

        Raises:
            RuntimeError: One or more checks failed, or the lists below do not
                hold each check of this module once.
        """
        # The slowest checks start first, so they do not end last.
        checks: list[Callable[[], Awaitable[None]]] = [
            self.backend_core_0,
            self.backend_core_1,
            self.backend_core_2,
            self.backend_core_3,
            self.backend_core_4,
            self.backend_core_5,
            self.backend_gates,
            self.frontend_build,
            self.frontend_typecheck,
            self.backend_shard_coverage,
            self.locale_drift,
            self.backend_run_once,
        ]
        # These run alone, after the others. ESLint takes up to 6.4 GB. The unit
        # tests start one Node process per CPU, and their client tests have a 60
        # second limit that they miss beside the core shards or the build.
        alone = [self.frontend_lint, self.frontend_unit]
        # A check cannot guard its own place in the lists, so this is no test.
        # The attribute is the mark that Dagger's `check` decorator sets.
        listed = sorted(run_check.__name__ for run_check in [*checks, *alone])
        marked = sorted(
            name
            for name, member in vars(type(self)).items()
            if getattr(member, "__dagger_check__", False)
        )
        if listed != marked:
            text = f"run_all lists {listed}, but the checks are {marked}"
            print("\n".join(cause_lines("run-all", text)), flush=True)
            raise RuntimeError(text)
        slots = asyncio.Semaphore(parallel)
        lines: list[str] = []
        errors: list[str] = []

        async def run(run_check: Callable[[], Awaitable[None]]) -> None:
            """Run one check and record its result.

            Args:
                run_check: The check method.
            """
            name = run_check.__name__.replace("_", "-")
            async with slots:
                start = time.monotonic()
                result = "PASS"
                cause = ""
                # One failure must not hide the results of the other checks.
                try:
                    await run_check()
                except Exception as error:  # noqa: BLE001
                    result = "FAIL"
                    cause = describe(error)
                    errors.append(f"--- {name} ---\n{cause}")
                line = f"{result} {name} {time.monotonic() - start:.0f}s"
                lines.append(line)
                # `just ci` shows only these lines of the log.
                print("\n".join([line, *cause_lines(name, cause)]), flush=True)

        start = time.monotonic()
        await asyncio.gather(*(run(run_check) for run_check in checks))
        for run_check in alone:
            await run(run_check)
        lines.append(
            f"{len(lines)} checks, {len(errors)} failed, {time.monotonic() - start:.0f}s"
        )
        report = "\n".join([*errors, *lines])
        if errors:
            raise RuntimeError(report)
        return report

    @function
    @check
    async def frontend_typecheck(self) -> None:
        """Run the frontend TypeScript check."""
        await self._frontend().with_exec(["npm", "run", "typecheck"]).sync()

    @function
    @check
    async def frontend_lint(self) -> None:
        """Run ESLint and the module-scope i18n check."""
        await self._frontend().with_exec(["npm", "run", "lint"]).sync()

    @function
    @check
    async def frontend_unit(self) -> None:
        """Run the frontend unit tests."""
        await self._frontend().with_exec(["npm", "run", "test:unit"]).sync()

    @function
    @check
    async def frontend_build(self) -> None:
        """Run the Next.js production build."""
        # No check reads the build output, and it takes 700 MB of engine disk.
        await (
            self._frontend()
            .with_exec(["sh", "-c", "npm run build && rm -rf .next"])
            .sync()
        )

    @function
    async def source_exclude_proof(self) -> str:
        """Prove that the source filter drops credentials JSON files.

        The filter runs in the engine, so this uses the engine's own pattern
        matcher, not a Python glob port (SKY-543).

        Returns:
            A one-line summary of the dropped and kept sample files.

        Raises:
            ValueError: A credentials JSON file passed the filter, or keep.py did not.
        """
        dropped = [
            "gcp-credentials.json",
            "credentials.json",
            "a/b/svc_credentials.json",
        ]
        samples = core().directory().with_new_file("keep.py", "")
        for path in dropped:
            samples = samples.with_new_file(path, "{}")
        filtered = (
            core().directory().with_directory(".", samples, exclude=SOURCE_EXCLUDE)
        )
        entries = {entry.rstrip("/") for entry in await filtered.glob("**")}
        leaked = sorted(entries.intersection(dropped))
        if leaked or "keep.py" not in entries:
            raise ValueError(
                f"SOURCE_EXCLUDE is wrong: leaked={leaked}, entries={sorted(entries)}"
            )
        return f"ok: dropped {', '.join(dropped)}; kept keep.py"

    @function
    @check
    async def locale_drift(self) -> None:
        """Verify that the generated i18n artefacts match the catalog."""
        await (
            core()
            .container()
            .from_("python:3.12-slim")
            .with_mounted_cache("/root/.cache/pip", core().cache_volume("skynet-pip"))
            .with_exec(["pip", "install", "--quiet", "jsonschema"])
            .with_workdir("/src")
            .with_directory("/src", self.source)
            .with_exec(["python", "scripts/generate_i18n.py", "--check"])
            .sync()
        )
