import os
import pathlib
import pwd
import sys

from app.lib import commands
from app.tasks.preview_api.command import TasksPreviewAPICommand


def _verify_no_docker_socket() -> None:
    for path in ("/var/run/docker.sock", "/run/docker.sock"):
        if pathlib.Path(path).exists() and os.access(path, os.R_OK | os.W_OK):
            raise SystemExit(f"HTTP preview process must not access Docker socket at {path}")


def main() -> None:
    if os.environ.get("TASKS_PREVIEW_VERIFY_NO_DOCKER", "1") == "1":
        _verify_no_docker_socket()
    if hasattr(os, "getuid") and os.getuid() == 0:
        raise SystemExit("HTTP preview process must not run as root")
    try:
        pwd.getpwuid(os.getuid())
    except KeyError:
        raise SystemExit("HTTP preview process user is invalid") from None
    commands.run(TasksPreviewAPICommand())


if __name__ == "__main__":
    main()
    sys.exit(0)
