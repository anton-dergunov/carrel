"""The chats' settings: the models a chat may run on and the efforts it may think with, and a
note about the reader for the system prompt.

The note is kept on the server, so every device shares it. The model and the effort are each
device's own (a page sends them with a question). All apply when a chat's Claude Code process starts (a new
chat, or one resumed after its cache expired); a running chat keeps what it started with, so
its prompt cache stays valid.
"""

import json
import os
import re
from pathlib import Path

from .usage import state_dir

# What a chat runs on when the page names no model, or one Claude Code does not offer: the one it
# recommends.
DEFAULT_MODEL = "default"
# The aliases Claude Code takes, each the latest version its release knows: what is offered while
# it has not said what it has (`offered`), and what the default is then.
MODELS = {"fable": "Fable", "opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku"}
UNASKED_DEFAULT = "opus"
# The efforts Claude Code takes (`--effort`). None of them, Auto, leaves the model's own default.
EFFORTS = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra high", "max": "Max"}
DEFAULTS = {"note": ""}
LONGEST_NOTE = 4000


def settings_file() -> Path:
    return state_dir() / "settings.json"


def checked(data: object) -> dict:
    """The settings in `data`, over the defaults for what it leaves out; ValueError when a
    value does not fit."""
    if not isinstance(data, dict):
        raise ValueError("Settings are an object.")
    settings = {**DEFAULTS, **{key: data[key] for key in DEFAULTS if key in data}}
    if not isinstance(settings["note"], str):
        raise ValueError("The note is text.")
    if len(settings["note"]) > LONGEST_NOTE:
        raise ValueError(f"The note is longer than {LONGEST_NOTE} characters.")
    return settings


def _version(exact: str) -> tuple[str, tuple[int, ...]] | None:
    """ "claude-opus-5-6" → ("opus", (5, 6)); a date at the end is not part of the version."""
    found = re.fullmatch(r"claude-([a-z]+)((?:-\d{1,2})+)(?:-\d{8})?(?:\[\w+\])?", exact)
    return (found[1], tuple(int(n) for n in found[2][1:].split("-"))) if found else None


def offered(listed: object) -> list[dict]:
    """The models a page offers, from Claude Code's own list (`models` in its initialize reply):
    {id, name, hint, exact, older}. `id` is what to ask for (an alias, or an exact version),
    `exact` the version it runs. `older` marks all but the newest version of each family, so a new
    version, or a family nobody here has heard of, takes its place with no change to carrel."""
    models = []
    for each in listed if isinstance(listed, list) else []:
        if not isinstance(each, dict) or not each.get("value"):
            continue
        exact = str(each.get("resolvedModel") or each["value"])
        name = str(each.get("displayName") or each["value"])
        hint = str(each.get("description") or "")
        if each["value"] == DEFAULT_MODEL:
            name, hint = (
                "Default",
                f"{hint.split(' · ')[0]}, recommended".lstrip(", "),
            )
        elif exact.startswith("claude-fable-"):
            hint = " · ".join(filter(None, [hint, "may use credits"]))
        models.append({"id": str(each["value"]), "name": name, "hint": hint, "exact": exact})
    newest: dict[str, tuple[int, ...]] = {}
    for each in models:
        if found := _version(each["exact"]):
            newest[found[0]] = max(newest.get(found[0], ()), found[1])
    for each in models:
        found = _version(each["exact"])
        each["older"] = each["id"] != DEFAULT_MODEL and bool(found) and found[1] < newest[found[0]]
    return models


def unasked() -> list[dict]:
    """The models to offer when Claude Code cannot be asked: its aliases, versions unknown."""
    names = {DEFAULT_MODEL: "Default", **MODELS}
    return [
        {"id": alias, "name": name, "hint": "", "exact": None, "older": False}
        for alias, name in names.items()
    ]


def model(name: object, models: list[dict] | None = None) -> str:
    """The model a page asked for, when Claude Code offers it (`models`, from `offered`). Until it
    has said, an alias or an exact name is taken at its word."""
    if not isinstance(name, str):
        return DEFAULT_MODEL
    if models:
        known = any(each["id"] == name for each in models)
    else:
        known = name in MODELS or _version(name) is not None
    return name if known else DEFAULT_MODEL


def runs(name: str, models: list[dict] | None = None) -> str:
    """What to start Claude Code with for `name`. The default is named outright: left out, or as
    "default", it could be the model the reader's own Claude Code settings choose."""
    if name != DEFAULT_MODEL:
        return name
    return next((m["exact"] for m in models or [] if m["id"] == name), None) or UNASKED_DEFAULT


def effort(name: object) -> str | None:
    """The effort a page asked for, when it is one of ours; None, Claude Code's default."""
    return name if isinstance(name, str) and name in EFFORTS else None


def load(path: Path) -> dict:
    """The saved settings, or the defaults when there are none or they cannot be read."""
    try:
        return checked(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(path: Path, settings: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        partial.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(partial, path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


class Settings:
    """The settings as saved in `path`; with no path, kept in memory only."""

    def __init__(self, path: Path | None = None, **values):
        self.path = path
        self._values = checked({**(load(path) if path else {}), **values})

    def get(self) -> dict:
        return dict(self._values)

    def update(self, values: object) -> dict:
        """Saves the settings with `values` changed; ValueError when one does not fit, and
        nothing is saved."""
        if not isinstance(values, dict):
            raise ValueError("Settings are an object.")
        settings = checked({**self._values, **values})
        if self.path:
            save(self.path, settings)
        self._values = settings
        return self.get()
