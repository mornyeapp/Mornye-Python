"""The CLI and the TUI offer exactly the lyrics sources that exist."""

from __future__ import annotations

import pytest

from mornye import launcher
from mornye.core.lyrics import _PROVIDER_MAP
from mornye.tui import config_state


def test_every_list_names_the_sources_that_exist() -> None:
    assert sorted(launcher._BUILTIN_LYRICS_PROVIDERS) == sorted(_PROVIDER_MAP)
    assert sorted(config_state.LYRICS_PROVIDERS) == sorted(_PROVIDER_MAP)
    retired = set(launcher._RETIRED_LYRICS_PROVIDERS)
    assert retired == set(config_state.RETIRED_LYRICS_PROVIDERS)
    assert not retired & set(_PROVIDER_MAP)


def _parse(monkeypatch, *names: str, profile: dict | None = None) -> list[str]:
    argv = ["mornye", "url", "out"]
    if names:
        argv += ["--lyrics-providers", *names]
    monkeypatch.setattr("sys.argv", argv)
    return launcher.parse_args(profile).lyrics_providers


def test_a_retired_name_is_ignored_with_a_warning(monkeypatch, capsys) -> None:
    assert _parse(monkeypatch, "musixmatch", "lrclib") == ["lrclib"]
    assert "musixmatch" in capsys.readouterr().err


@pytest.mark.parametrize("from_profile", [False, True])
def test_only_retired_names_give_the_defaults(monkeypatch, from_profile) -> None:
    names = ["netease", "amazon"]
    got = (
        _parse(monkeypatch, profile={"lyrics_providers": names})
        if from_profile
        else _parse(monkeypatch, *names)
    )
    assert got == ["apple", "binilyrics", "lrclib"]


def test_a_saved_tui_profile_loses_retired_names() -> None:
    def load(names):
        return config_state.ConfigState.from_cfg(
            {"lyrics_providers": names}
        ).lyrics_providers

    assert load(["deezer", "qq"]) == ["qq"]
    assert load(["youtube"]) == list(config_state.DEFAULT_LYRICS_PROVIDERS)
