"""What Tailscale says about this machine: its name on the tailnet, its user, what it serves."""

import asyncio
import json
import logging
import subprocess
from collections.abc import Iterable

log = logging.getLogger("carrel")

HTTPS_PORT = 8443  # where `tailscale serve` publishes carrel
FIRST_WAIT_S = 2
LONGEST_WAIT_S = 60


def _status(*args: str) -> dict:
    try:
        done = subprocess.run(
            ["tailscale", *args, "--json"], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if done.returncode != 0:
        return {}
    try:
        return json.loads(done.stdout or "{}")
    except ValueError:
        return {}


def identity() -> tuple[str | None, str | None]:
    """This machine's name on the tailnet (`name.tailnet.ts.net`) and its user's login."""
    status = _status("status")
    me = status.get("Self") or {}
    name = (me.get("DNSName") or "").rstrip(".") or None
    user = (status.get("User") or {}).get(str(me.get("UserID")), {})
    return name, user.get("LoginName")


def serves(https_port: int, local_port: int) -> bool:
    """Whether `tailscale serve` already publishes 127.0.0.1:local_port on https_port."""
    config = _status("serve", "status")
    for site, handlers in (config.get("Web") or {}).items():
        if site.endswith(f":{https_port}"):
            for handler in (handlers.get("Handlers") or {}).values():
                if handler.get("Proxy", "").rstrip("/").endswith(f":{local_port}"):
                    return True
    return False


class Tailnet:
    """What admission knows of the tailnet: this Mac's name on it, the logins let in (those
    `given`, else this Mac's user) and, when `tailscale serve` publishes carrel, its address.

    Tailscale may come up after carrel does, at login above all, and then answers with no name,
    or with a name and no user. So it is asked again until it has said both; what it has said
    stays until carrel stops.
    """

    def __init__(self, port: int, given: Iterable[str] = ()):
        self.port = port
        self.name: str | None = None
        self.url: str | None = None
        self.logins = frozenset(login.lower() for login in given)

    @property
    def hosts(self) -> set[str]:
        return {self.name.lower()} if self.name else set()

    @property
    def known(self) -> bool:
        return bool(self.name and self.logins)

    def look(self) -> None:
        """Asks Tailscale once, and keeps what it says (it takes a moment: not on the loop)."""
        name, login = identity()
        self.name = self.name or name
        if login and not self.logins:
            self.logins = frozenset({login.lower()})
        if self.name and serves(HTTPS_PORT, self.port):
            self.url = f"https://{self.name}:{HTTPS_PORT}/"

    async def look_until_known(self) -> None:
        wait = FIRST_WAIT_S
        while not self.known:
            await asyncio.sleep(wait)
            wait = min(wait * 2, LONGEST_WAIT_S)
            try:
                await asyncio.to_thread(self.look)
            except Exception:
                log.exception("Tailscale could not be asked")
                continue
            if self.known:
                log.info("on the tailnet: %s for %s", self.url or self.name, self.admits())

    def admits(self) -> str:
        return ", ".join(sorted(self.logins))
