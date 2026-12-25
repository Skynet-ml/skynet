"""Smoke tests for main.py — verifies the module is importable and
run_server() can be called without starting a real server.

These tests use sys.modules tricks to prevent the module-level side effects
(ServiceRegistry(), create_app(), load_dotenv()) from hitting the real
registry / database / filesystem during the test run.
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import uvicorn

from core.config import Settings

from ..mocks import import_main_fresh as _import_main_fresh

_MAIN_FILE = Path(__file__).resolve().parents[2] / "main.py"


class TestMainImportable:
    """B-L1: main.py is importable without side effects."""

    def test_import_does_not_raise(self) -> None:
        """Importing ``main`` does not raise when its side effects are patched."""
        _import_main_fresh()  # should not raise

    def test_module_exposes_run_server(self) -> None:
        """``main`` exposes a callable ``run_server``."""
        main = _import_main_fresh()

        assert callable(main.run_server)

    def test_module_exposes_app(self) -> None:
        """``main`` exposes a non-None ``app`` object."""
        main = _import_main_fresh()

        assert main.app is not None

    def test_run_server_calls_uvicorn_run(self) -> None:
        """``run_server`` calls ``uvicorn.run`` once with the app that ``main`` built."""
        main = _import_main_fresh()

        with patch("uvicorn.run") as mock_run:
            main.run_server()

        mock_run.assert_called_once()
        call_args = mock_run.call_args
        assert call_args.args[0] is main.app

    def test_run_server_binds_the_settings_port(self) -> None:
        """``run_server`` binds ``settings.port``, the port the agent's MCP URL uses."""
        main = _import_main_fresh()
        config = Settings(_env_file=None, port=48100)

        with patch.object(main, "settings", config), patch("uvicorn.run") as mock_run:
            main.run_server()

        assert mock_run.call_args.kwargs["port"] == 48100
        assert config.generalist_agent_mcp_url.endswith(":48100/mcp/")

    def test_run_server_limits_the_request_drain_in_local_mode_only(self) -> None:
        """The Mac app waits 15 s for the exit; a hosted deploy lets open requests end."""
        main = _import_main_fresh()

        drains = {}
        for local in (True, False):
            with patch.object(main.settings, "local_mode", local), patch("uvicorn.run") as mock_run:
                main.run_server()
            drains[local] = mock_run.call_args.kwargs["timeout_graceful_shutdown"]

        assert drains == {True: 5, False: None}

    def test_run_server_does_not_start_real_server(self) -> None:
        """``run_server`` returns immediately when ``uvicorn.run`` is patched out."""
        main = _import_main_fresh()

        with patch("uvicorn.run"):
            # If uvicorn.run were real, this would block indefinitely.
            main.run_server()


class TestAppBuilds:
    """One server start builds one app, and a run's child process builds none."""

    @pytest.mark.parametrize("web_concurrency", [None, "2"])
    def test_script_start_builds_the_app_once(
        self, monkeypatch: pytest.MonkeyPatch, web_concurrency: str | None
    ) -> None:
        """``python main.py`` builds one app, and uvicorn serves that one in one process.

        Args:
            monkeypatch: Sets the environment and drops the cached ``main`` module.
            web_concurrency: Value of uvicorn's worker count variable, or ``None`` for unset.
        """
        monkeypatch.delitem(sys.modules, "main", raising=False)
        monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
        if web_concurrency is not None:
            monkeypatch.setenv("WEB_CONCURRENCY", web_concurrency)
        served: list[uvicorn.Config] = []

        def load_only(app: Any, **options: Any) -> None:
            """Load the app as ``uvicorn.run`` does, without a server.

            Args:
                app: The app object or its import string.
                options: The other ``uvicorn.run`` options.
            """
            config = uvicorn.Config(app, log_config=None, proxy_headers=False, interface="asgi3", **options)
            config.load()
            served.append(config)

        app = MagicMock(name="app", side_effect=TypeError)
        with (
            patch("dotenv.load_dotenv"),
            patch("core.registry.ServiceRegistry"),
            patch("core.api.app.create_app", return_value=app) as create_app,
            patch("uvicorn.run", side_effect=load_only),
        ):
            runpy.run_path(str(_MAIN_FILE), run_name="__main__")
        sys.modules.pop("main", None)

        assert create_app.call_count == 1
        assert [config.loaded_app for config in served] == [app]
        assert served[0].workers == 1

    def test_spawned_child_gets_the_setup_but_builds_no_app(self) -> None:
        """A spawned child runs the file as ``__mp_main__``: env, logging and DSPy setup stay, the app does not."""
        with (
            patch("dotenv.load_dotenv") as load_dotenv,
            patch("core.registry.ServiceRegistry") as registry,
            patch("core.api.app.create_app") as create_app,
            patch("core.api.observability.configure_logging") as configure_logging,
            patch("core.error_reporting.configure_error_reporting") as configure_error_reporting,
            patch("core.service_gateway.react_compat.configure_native_tool_calling") as configure_native_tools,
            patch("dspy.configure_cache") as configure_cache,
            patch("uvicorn.run") as serve,
        ):
            # The same call that multiprocessing.spawn makes in the child.
            runpy.run_path(str(_MAIN_FILE), run_name="__mp_main__")

        for step in (
            load_dotenv,
            configure_logging,
            configure_error_reporting,
            configure_native_tools,
            configure_cache,
        ):
            step.assert_called_once()
        registry.assert_not_called()
        create_app.assert_not_called()
        serve.assert_not_called()
