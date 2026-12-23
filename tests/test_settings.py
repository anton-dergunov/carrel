import pytest

from carrel.settings import (
    DEFAULTS,
    LONGEST_NOTE,
    Settings,
    checked,
    effort,
    load,
    model,
    offered,
    runs,
    unasked,
)


def test_the_defaults_when_nothing_is_saved_or_it_cannot_be_read(tmp_path):
    path = tmp_path / "settings.json"
    assert load(path) == DEFAULTS
    path.write_text("{not json")
    assert load(path) == DEFAULTS
    path.write_text('{"note": 3}')
    assert load(path) == DEFAULTS


@pytest.mark.parametrize("values", [[], {"note": 3}, {"note": "x" * (LONGEST_NOTE + 1)}])
def test_what_does_not_fit(values):
    with pytest.raises(ValueError):
        checked(values)


def test_saved_and_read_again(tmp_path):
    path = tmp_path / "state" / "settings.json"
    settings = Settings(path)
    assert settings.update({"note": "A reader of papers.", "other": 1}) == {
        "note": "A reader of papers."
    }
    assert Settings(path).get() == {"note": "A reader of papers."}
    with pytest.raises(ValueError):
        settings.update({"note": None})
    assert Settings(path).get()["note"] == "A reader of papers."
    assert [file.name for file in path.parent.iterdir()] == ["settings.json"]


def test_a_model_a_page_names():
    asked = ("haiku", "claude-opus-5-5", "gpt", None, 3)
    # Before Claude Code has said what it offers, an alias or an exact name is believed.
    assert [model(name) for name in asked] == ["haiku", "claude-opus-5-5", *["default"] * 3]
    models = offered(LISTED)
    assert [model(name, models) for name in asked] == ["haiku", "claude-opus-5-5", *["default"] * 3]
    assert model("claude-opus-4-1", models) == "default"


def listed(value, resolved, name, description=""):
    return {
        "value": value,
        "resolvedModel": resolved,
        "displayName": name,
        "description": description,
    }


# Claude Code 2.1.357's list, in part, with a family it does not have.
LISTED = [
    listed("default", "claude-opus-5-6", "Default (recommended)", "Opus 5.6 · For complex work"),
    listed("opus", "claude-opus-5-6", "Opus 5.6", "For complex work"),
    listed("fable", "claude-fable-5-2", "Fable 5.2", "For your toughest challenges"),
    listed("haiku", "claude-haiku-5-5", "Haiku 5.5", "Fastest for quick answers"),
    listed("claude-opus-5-5", "claude-opus-5-5", "Opus 5.5", "For complex work"),
    listed("claude-haiku-4-5-20251001", "claude-haiku-4-5-20251001", "Haiku 4.5"),
    listed("claude-opus-5", "claude-opus-5", "Opus 5"),
    listed("saga", "claude-saga-1", "Saga 1", "New"),
]


def test_the_models_are_claude_codes_the_newest_of_each_family_first():
    models = offered(LISTED)
    assert [m["name"] for m in models if not m["older"]] == [
        "Default",
        "Opus 5.6",
        "Fable 5.2",
        "Haiku 5.5",
        "Saga 1",
    ]
    assert [m["id"] for m in models if m["older"]] == [
        "claude-opus-5-5",
        "claude-haiku-4-5-20251001",
        "claude-opus-5",
    ]
    hints = {m["id"]: m["hint"] for m in models}
    assert hints["default"] == "Opus 5.6, recommended"
    assert hints["fable"] == "For your toughest challenges · may use credits"


def test_a_version_newer_than_its_alias_is_the_newest():
    """As 2.1.310 listed Fable 5.2 by its full name while its `fable` was still 5.1."""
    models = offered(
        [
            listed("claude-fable-5-2", "claude-fable-5-2", "Fable 5.2"),
            listed("fable", "claude-fable-5-1", "Fable 5.1"),
        ]
    )
    assert [(m["id"], m["older"]) for m in models] == [("claude-fable-5-2", False), ("fable", True)]


@pytest.mark.parametrize("reply", [None, "models", [], [3, {}, {"value": ""}]])
def test_no_list_of_models(reply):
    assert offered(reply) == []


def test_the_default_is_started_by_its_name():
    assert runs("default", offered(LISTED)) == "claude-opus-5-6"
    assert runs("default") == runs("default", unasked()) == "opus"
    assert runs("haiku", offered(LISTED)) == "haiku"


def test_an_effort_a_page_names():
    """An effort not ours, or none, is Auto: Claude Code's own default for the model."""
    assert [effort(name) for name in ("low", "xhigh", "max", "huge", None, 3)] == [
        "low",
        "xhigh",
        "max",
        None,
        None,
        None,
    ]
