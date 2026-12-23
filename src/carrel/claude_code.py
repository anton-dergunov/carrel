"""Which Claude Code carrel's sessions run: the reader's installed `claude` when it is newer than
the one the Agent SDK bundles, else the bundled one.

A release of Claude Code knows the models of its day: "opus" is the latest Opus it has heard of.
The SDK is pinned, so its Claude Code falls behind; the installed one updates itself, and new
models come with it. `carrel serve --claude bundled`, or a path, chooses one for good.
"""

import logging
import re
import shutil
import subprocess
from pathlib import Path

from claude_agent_sdk._cli_version import __cli_version__ as BUNDLED

log = logging.getLogger("carrel")

NEWEST = "newest"
# Where Claude Code's installer puts it, for a PATH without it.
USUAL = Path("~/.local/bin/claude")


def parts(version: str) -> tuple[int, ...]:
    """ "2.1.357 (Claude Code)" → (2, 1, 357); () when there is no version in it."""
    found = re.search(r"\d+(?:\.\d+)+", version)
    return tuple(int(part) for part in found[0].split(".")) if found else ()


def installed() -> Path | None:
    found = shutil.which("claude")
    if found:
        return Path(found)
    usual = USUAL.expanduser()
    return usual if usual.is_file() else None


def version_of(path: Path) -> str:
    """What the program at `path` says its version is, "" when it does not."""
    try:
        done = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("could not ask %s its version: %s", path, error)
        return ""
    return ".".join(map(str, parts(done.stdout)))


class ClaudeCode:
    """`choice`: "newest" of the installed and the bundled one, "bundled", or a program's path."""

    def __init__(self, choice: str = NEWEST):
        self.choice = choice
        # The version of each program asked, by its real path and change time: an update is a
        # new one, and is asked again.
        self._versions: dict[tuple[Path, int], str] = {}
        self._said: tuple | None = None

    def _version(self, path: Path) -> str:
        try:
            real = path.resolve(strict=True)
            key = (real, real.stat().st_mtime_ns)
        except OSError:
            return ""
        if not self._versions.get(key):
            self._versions[key] = version_of(path)
        return self._versions[key]

    def find(self) -> tuple[str | None, str]:
        """The program to run (None: the SDK's own) and its version. Runs `claude --version` once
        for each release, so not for the event loop."""
        if self.choice == "bundled":
            found = (None, BUNDLED)
        elif self.choice != NEWEST:
            path = Path(self.choice).expanduser()
            found = (str(path), self._version(path))
        else:
            path = installed()
            version = self._version(path) if path else ""
            newer = parts(version) > parts(BUNDLED)
            found = (str(path), version) if newer else (None, BUNDLED)
        if found != self._said:
            self._said = found
            log.info("chats run Claude Code %s (%s)", found[1] or "?", found[0] or "bundled")
        return found
