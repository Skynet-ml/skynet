"""Join one chat's sandboxes to the environment that the chat uses (SKY-1406)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from functools import partial
from typing import Any

from ...sandbox import sync_bridge
from ...sandbox.environment import SandboxEnvironment
from ...sandbox.errors import is_snapshot_unusable
from .chat_box_hold import BoxHoldError
from .chat_box_image import BoxImage
from .chat_environment import ChatEnvironment
from .chat_environment_setup import EnvironmentSetup

logger = logging.getLogger(__name__)

_DOCKER_WAIT_SECONDS = 60
# Runs as the agent, because an image with no Docker can have no ``sudo`` either. It prints nothing for such an
# image. The agent's own PATH can lack the folders where root finds the daemon.
_DOCKER_GROUP = "(PATH=$PATH:/usr/local/sbin:/usr/sbin:/sbin; command -v dockerd) >/dev/null 2>&1 || exit 0\nid -g"
# Root starts the daemon, because an agent command has no way to root. The agent's group gets the socket. That
# gives the agent root in this box through a container, so no rule of a chat may depend on anything in the box.
# A daemon of the last box left its pid file in the image, and a new daemon refuses to start with it.
_START_DOCKER = """\
rm -f /var/run/docker.pid /run/docker/containerd/containerd.pid
setsid nohup dockerd >/var/log/dockerd.log 2>&1 </dev/null &
for _ in $(seq {tries}); do
  if docker info >/dev/null 2>&1; then
    chgrp {group} /var/run/docker.sock && chmod 660 /var/run/docker.sock || exit 1
    echo ready
    docker ps --all --filter status=exited --filter status=created --filter status=dead --format '{{{{.Names}}}}'
    exit 0
  fi
  sleep 0.5
done
tail -n 3 /var/log/dockerd.log >&2
exit 1
"""


def start_docker(env: SandboxEnvironment) -> str:
    """Start the Docker daemon of a new sandbox, because no process outlives the last one.

    Args:
        env: The running sandbox.

    Returns:
        What the agent must know: the containers that stopped, or why Docker does not run. Empty for a sandbox
        whose image has no Docker.
    """
    try:
        found = sync_bridge.run(partial(env.exec, _DOCKER_GROUP, timeout_sec=_DOCKER_WAIT_SECONDS))
        group = found.stdout.strip()
        if found.ok and not group:
            return ""
        if not group.isdigit():
            raise ValueError("the sandbox named no group")
        script = _START_DOCKER.format(group=group, tries=_DOCKER_WAIT_SECONDS)
        result = sync_bridge.run(partial(env.exec, script, timeout_sec=_DOCKER_WAIT_SECONDS, sudo=True))
    except Exception as error:
        logger.warning("Docker did not start in a chat sandbox: %s", type(error).__name__)
        return "Note: Docker did not start in this sandbox, so docker commands fail.\n"
    if not result.ok:
        return f"Note: Docker did not start in this sandbox, so docker commands fail: {result.stderr.strip()[-500:]}\n"
    ready, *stopped = result.stdout.split() or [""]
    if ready != "ready" or not stopped:
        return ""
    # Root in the sandbox chooses this text, and it goes to the model.
    names = ", ".join(stopped[:50])[:2000]
    return f"Note: this is a new sandbox, so these containers do not run: {names}.\n"


class ChatBoxEnvironment:
    """Prepare each sandbox of one chat, and give the chat's commands their variables."""

    def __init__(self, setup: EnvironmentSetup) -> None:
        """Use the setup of the chat's environment.

        Args:
            setup: Loads the environment and makes its saved copy.
        """
        self._setup = setup
        # The environment of the open sandbox. An edit counts from the next sandbox.
        self._open: ChatEnvironment | None = None
        self._copy_id: str | None = None
        self._image: BoxImage | None = None
        self._told_hosts: tuple[str, ...] = ()
        self._ran = False
        self._setup_note = ""
        # Set before the runner takes its lock to close, so a long setup does not hold the close.
        self.stopped = threading.Event()

    @property
    def used_copy(self) -> bool:
        """Tell whether the last :meth:`options` found a saved copy, so no script ran."""
        return self._copy_id is not None and not self._ran

    @property
    def has_script(self) -> bool:
        """Tell whether the environment of the last :meth:`options` has a setup script that its image can run."""
        return self._open is not None and bool(self._open.setup_script.strip()) and not self._setup_note

    def options(
        self, *, resumed: bool, archive: bytes | None = None, on_run: Callable[[], None] | None = None
    ) -> dict[str, Any]:
        """Return the options of the next sandbox, and run the setup first when it must run.

        Args:
            resumed: The sandbox starts from the chat's own image, which already holds the setup's result.
            archive: The packed repository of the chat, or None.
            on_run: Called when the setup script is about to run.

        Returns:
            Extra arguments of the sandbox factory.
        """
        self._copy_id, self._image, self._ran, self._setup_note = None, None, False, ""
        if resumed:
            self._open = self._setup.load()
        else:
            prepared = self._setup.prepare(archive=archive, stopped=self.stopped, on_run=on_run)
            self._open, self._copy_id, self._ran = prepared.environment, prepared.snapshot_id, prepared.ran
            self._image, self._setup_note = prepared.image, prepared.note
        options: dict[str, Any] = {"allowed_hosts": self._open.allowed_hosts}
        if self._copy_id is not None:
            options["snapshot_id"] = self._copy_id
        elif self._image is not None and (image_options := self._setup.images.options(self._image)):
            options["image_options"] = image_options
        return options

    def start_failed(self, error: Exception) -> None:
        """Drop the repository's image that the sandbox did not start from, or a saved copy that is gone.

        A new copy costs the user a new setup, so an outage of the provider keeps the copy for the next try.

        Args:
            error: The failure of the start.
        """
        if isinstance(error, BoxHoldError):
            # The wallet stopped the start, so nothing is wrong with what the sandbox starts from.
            return
        if self._copy_id is None:
            if self._image is not None:
                self._setup.images.start_failed(self._image, error)
            return
        if not is_snapshot_unusable(error):
            return
        try:
            self._setup.forget_copy(self._copy_id)
        except Exception as failure:
            logger.warning("A saved copy that did not start was kept: %s", type(failure).__name__)

    def started(self, env: SandboxEnvironment) -> str:
        """Tell the agent what a new sandbox has.

        Args:
            env: The running sandbox.

        Returns:
            Notes for the next command's result, or an empty string.
        """
        environment = self._open
        if environment is None:
            return ""
        notes = [] if self._image is None else [self._image.note, self._setup_note]
        if self._ran:
            notes.append(f"Note: the setup script of the environment {environment.name!r} ran in this sandbox.\n")
        if environment.allowed_hosts != self._told_hosts:
            hosts = ", ".join(environment.allowed_hosts)
            notes.append(f"Note: this sandbox can reach only these hosts: {hosts or 'none'}.\n")
            self._told_hosts = environment.allowed_hosts
        notes.append(start_docker(env))
        return "".join(notes)

    def command(self, command: str) -> str:
        """Give the environment variables to one command.

        Args:
            command: The agent's shell command.

        Returns:
            The command that runs in the sandbox.
        """
        return command if self._open is None else self._open.export_variables(command)

    def take_cents(self) -> int:
        """Take the cents that the image and the setup took from the wallet.

        Returns:
            The whole cents since the last call.
        """
        return self._setup.take_cents()
