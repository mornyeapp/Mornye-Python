"""Issue #301: --lrc-dir / --save-canvas / --canvas-dir were dropped
under --web."""

from __future__ import annotations

from mornye.core.env_settings import env_defaults
from mornye.launcher import _apply_web_download_flags


def test_web_mode_hands_the_lyrics_and_canvas_flags_on() -> None:
    env: dict[str, str] = {}
    applied = _apply_web_download_flags(
        [
            "--web",
            "--port",
            "8000",
            "--lrc-dir",
            "/metadata/lyrics",
            "--save-canvas",
            "--canvas-dir",
            "/metadata/canvas",
        ],
        env,
    )
    assert applied == env
    parsed = env_defaults(env)
    assert parsed["lrc_library_dir"] == "/metadata/lyrics"
    assert parsed["save_canvas"] is True
    assert parsed["canvas_library_dir"] == "/metadata/canvas"


def test_web_mode_without_the_flags_leaves_the_environment_alone() -> None:
    env = {"MORNYE_SAVE_CANVAS": "1"}
    assert _apply_web_download_flags(["--web"], env) == {}
    assert env == {"MORNYE_SAVE_CANVAS": "1"}
