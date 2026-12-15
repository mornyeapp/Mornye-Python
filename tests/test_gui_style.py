"""Interface style: the music-app look or the modern one."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import mornye.app as app_module
from mornye.app import MornyeAPI
from mornye.webapp import ALLOWED_METHODS
from tests.frontend_sources import app_source

FRONT = Path(__file__).resolve().parents[1] / "mornye" / "frontend"
APP_JS = app_source()


@pytest.fixture
def api(tmp_path, monkeypatch):
    settings_file = tmp_path / "gui-settings.json"
    monkeypatch.setattr(app_module, "cache_path", lambda *parts: settings_file)
    instance = MornyeAPI.__new__(MornyeAPI)
    instance.log = lambda *a, **k: None
    instance.settings_file = settings_file
    return instance


def test_save_style_merges_and_refuses_unknown_values(api):
    api.settings_file.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    assert api.save_style("music")["ok"]
    assert json.loads(api.settings_file.read_text()) == {
        "theme": "dark",
        "style": "music",
    }
    assert not api.save_style("neon")["ok"]


def test_styles_match_between_python_and_js():
    js = re.search(r"const STYLES = \[(.*?)\];", APP_JS).group(1)
    assert [s.strip(" '") for s in js.split(",")] == list(MornyeAPI.STYLES)
    assert MornyeAPI.STYLES[0] == "music", "the music look is the default"


def test_missing_style_defaults_to_music(api):
    assert api.save_style("")["style"] == "music"


def test_reachable_from_the_web_ui():
    assert "save_style" in ALLOWED_METHODS
    assert "'save_style'" in (FRONT / "web-shim.js").read_text(encoding="utf-8")


def test_applied_before_the_first_paint_and_on_change():
    head = (FRONT / "boot-head.js").read_text(encoding="utf-8")
    assert "mornye-style" in head
    assert "css/presets/music.css" in head and "css/presets/modern.css" in head
    assert "setAttribute('data-shell'" in head and "'data-shell'" in APP_JS
    body = (FRONT / "boot-body.js").read_text(encoding="utf-8")
    assert "data-style" in body
    assert "sidebar-collapsed" not in body, "neither look has a collapse control"
    assert "sidebar-collapsed" not in APP_JS, "the sidebar no longer folds"
    assert "localStorage.removeItem('mornye-sidebar')" in APP_JS
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    assert 'id="config-style" data-onchange="changeStyle()"' in html
    assert '<option value="music" selected>Music</option>' in html


def test_edit_home_compacts_the_recommendation_picker_without_reflow():
    css = (FRONT / "css" / "components" / "home.css").read_text(encoding="utf-8")
    assert "html:root:has(#home-edit-modal:not(.hidden)) .m-feed-pick select" in css
    assert "transform: scale(.92); transform-origin: right center;" in css


def test_home_covers_use_consistent_square_centered_frames():
    css = (FRONT / "css" / "components" / "home.css").read_text(encoding="utf-8")
    assert "aspect-ratio: 1 / 1;" in css
    assert "object-fit: contain;" in css
    assert "object-position: center;" in css
    assert "aspect-ratio: 3 / 2;" in css
    assert "object-fit: cover;" in css
    assert "item.featured_cover_url" in APP_JS
    assert 'class="m-featured-cover"' in APP_JS


def test_queue_promotes_downloads_and_compacts_empty_states():
    """Both styles (css/components/): what is downloading comes
    first, and an empty queue takes no more room than it needs."""
    pages = (FRONT / "css" / "components" / "pages.css").read_text(encoding="utf-8")
    feedback = (FRONT / "css" / "components" / "feedback.css").read_text(
        encoding="utf-8"
    )
    assert "html:root #view-queue #queue-counter { order: -1; }" in pages
    assert "html:root #view-queue .queue-content:has(#queue-empty" in pages
    assert "html:root #view-queue #sq-list.is-empty > .empty-state" in feedback


def test_console_queue_promotes_downloads_and_compacts_empty_states():
    css = (FRONT / "css" / "views" / "queue.css").read_text(encoding="utf-8")
    assert (
        "#view-queue .page-section-title,\n#view-queue #queue-drawer { order: -1; }"
        in css
    )
    assert "#view-queue #sq-list.is-empty > .empty-state" in css
    assert "#view-queue .queue-content:has(#queue-empty" in css


def _selectors(css):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@(media|supports)[^{]+\{", "", css)  # the rules inside still count
    css = re.sub(r"@keyframes[^{]+\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)
    # Commas inside :is(…) / :has(…) are not selector separators.
    top_level = r",(?![^()]*\))"
    return [
        s.strip()
        for m in re.finditer(r"([^{}]+)\{", css)
        for s in re.split(top_level, m.group(1))
    ]


def test_shell_rules_are_scoped_to_a_shell():
    """D3: the styles differ only in token values and in the shell. Every
    rule of shell.css sits under html[data-shell] or body[data-shell] (a
    shell's own, or the phone bar both share), but the one that hides the
    rail's bar everywhere else."""
    selectors = _selectors((FRONT / "css" / "shell.css").read_text("utf-8"))
    rest = [
        s
        for s in selectors
        if not re.match(r'(html|body)\[data-shell(="(sidebar|rail)")?\]', s)
    ]
    assert selectors and rest == [".mo-bar-nav", ".mo-bar-win"], rest


def test_no_style_rules_outside_the_presets():
    """The design system's measure (docs/design-system-plan.md, §3): no rule
    outside css/presets/ is written for one interface style."""
    css_dir = FRONT / "css"
    offenders = {
        str(sheet.relative_to(css_dir)): n
        for sheet in css_dir.rglob("*.css")
        if sheet.parent.name != "presets"
        and (
            n := sum("[data-style=" in s for s in _selectors(sheet.read_text("utf-8")))
        )
    }
    assert not offenders, offenders


def test_music_preset_is_scoped_to_the_music_style():
    tokens = re.sub(
        r"/\*.*?\*/",
        "",
        (FRONT / "css" / "presets" / "music.css").read_text("utf-8"),
        flags=re.S,
    )
    selectors = [
        s.strip()
        for m in re.finditer(r"([^{}]+)\{", tokens)
        for s in m.group(1).split(",")
    ]
    assert selectors and all('[data-style="music"]' in s for s in selectors)


def test_home_carries_the_feed_in_the_music_style():
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    assert 'id="explore-feed"' in html and 'id="recent-wrap"' in html
    assert "function mountHomeFeed(" in APP_JS
    assert (
        "if (name === 'home') { ensureHomeFeed(); renderMusicRecentSongs(); }" in APP_JS
    )


def test_music_only_parts_are_hidden_in_the_console_look():
    """The mockup's extra parts (sidebar search, Home title row, Link/Search/
    CSV control, Fetch label, Recently Added) are .m-only: hidden by
    layout.css, shown by music.css."""
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    assert html.count('class="m-only') + html.count(" m-only ") >= 5
    assert ".m-only.m-only { display: none; }" in (
        FRONT / "css" / "layout.css"
    ).read_text("utf-8")
    for name in (
        "setSearchModeTo",
        "musicSearch",
        "placeQueueDock",
        "renderMusicRecentSongs",
        "tintPickCard",
    ):
        assert f"function {name}(" in APP_JS or f"async function {name}(" in APP_JS


def test_the_feed_defaults_to_apple_music():
    assert "const DEFAULT_EXPLORE_SOURCE = 'ext:apple-music';" in APP_JS


def test_the_console_look_is_no_longer_offered(api):
    assert "console" not in MornyeAPI.STYLES
    assert not api.save_style("console")["ok"]
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    assert '<option value="console">' not in html
    head = (FRONT / "boot-head.js").read_text(encoding="utf-8")
    assert "_st !== 'console'" not in head, "a stored console look paints as music"


PRESETS = sorted((FRONT / "css" / "presets").glob("*.css"))


COMPONENTS = sorted((FRONT / "css" / "components").glob("*.css"))


def test_components_load_after_the_presets_and_before_the_shell():
    """The shared components read the preset's tokens; the shell, last,
    wins its ties with them."""
    head = (FRONT / "boot-head.js").read_text(encoding="utf-8")
    preset = head.index('href="css/presets/music.css')
    looks = head.index('href="css/shell.css')
    assert COMPONENTS
    for sheet in COMPONENTS:
        at = head.index(f'href="css/components/{sheet.name}')
        assert preset < at < looks, sheet.name


@pytest.mark.parametrize("sheet", COMPONENTS, ids=lambda p: p.name)
def test_components_are_the_same_in_both_styles(sheet):
    """D3: a component has one set of rules; only token values differ."""
    css = re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.S)
    assert "data-style" not in css


@pytest.mark.parametrize("preset", PRESETS, ids=lambda p: p.name)
def test_presets_only_assign_tokens(preset):
    """A preset changes values, never rules (design-system-plan D3): every
    selector is <html> or <body> with the style, theme or accent, and every
    declaration sets a custom property."""
    css = re.sub(r"/\*.*?\*/", "", preset.read_text("utf-8"), flags=re.S)
    style = preset.stem
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        for selector in match.group(1).split(","):
            selector = selector.strip()
            assert re.fullmatch(
                r"(:root|html|body)(\.light-theme)?"
                rf'\[data-style="{style}"\](:not\(\[data-accent\]\))?',
                selector,
            ), f"{preset.name}: {selector}"
        for decl in filter(None, (d.strip() for d in match.group(2).split(";"))):
            assert decl.startswith("--"), f"{preset.name}: {decl}"


def test_presets_set_the_same_component_tokens():
    """Music takes the defaults of tokens.css; Modern sets each component
    token it changes, and names no component token Music lacks."""
    from mornye import branding_tokens as bt

    modern = (FRONT / "css" / "presets" / "modern.css").read_text("utf-8")
    assert set(re.findall(r"--([\w-]+):", modern)) & set(bt.V2_COMPONENT)


def test_state_transitions_read_the_motion_tokens() -> None:
    """Voce 16: no hand-written time of 300ms or less in a transition; the
    longer ones (the Now Playing backdrop and lyric lines) are on purpose."""
    import re

    offenders = []
    for sheet in sorted((FRONT / "css").rglob("*.css")):
        text = re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.S)
        for m in re.finditer(r"\btransition(?:-duration)?\s*:([^;{}]*)", text):
            value = re.sub(r"var\([^)]*\)", "", m.group(1))
            for num, unit in re.findall(r"(?<![\w.-])(\d*\.?\d+)(ms|s)\b", value):
                ms = float(num) * (1000 if unit == "s" else 1)
                if 0 < ms <= 300 and "!important" not in m.group(1):
                    offenders.append(f"{sheet.name}: {m.group(1).strip()}")
    assert not offenders, offenders


def test_reduced_motion_stops_everything() -> None:
    feedback = (FRONT / "css" / "feedback.css").read_text(encoding="utf-8")
    block = feedback[
        feedback.index(
            "@media (prefers-reduced-motion: reduce) {\n  *, *::before, *::after {"
        ) :
    ]
    assert "transition-duration: 0ms !important" in block[:300]
    assert "animation-duration: 0ms !important" in block[:300]
    assert "behavior: 'smooth'" not in APP_JS
    assert "function scrollBehavior()" in APP_JS


def test_fields_show_focus_in_the_signal_colour() -> None:
    """Voce 17: a field, or the box that frames one, turns the signal colour
    when focused; the shared field rules outweigh the views' own."""
    controls = (FRONT / "css" / "components" / "controls.css").read_text(
        encoding="utf-8"
    )
    assert "):focus-visible {\n  border-color: var(--signal-strong);" in controls
    assert "html:root :is(.tb-field, .pt-search, .pt-sort):focus-within," in controls
    assert (
        ".s-search:focus-within { box-shadow: inset 0 0 0 1px var(--signal-strong); }"
        in controls
    )


def test_dialogs_share_one_keyboard_layer() -> None:
    """Voce 17: every .api-modal takes the focus, keeps Tab inside, closes on
    Escape through its backdrop and hands the focus back."""
    keynav = (FRONT / "keynav.js").read_text(encoding="utf-8")
    layer = keynav[keynav.index("// ── Dialogs (design-system plan, voce 17)") :]
    for needed in (
        "new MutationObserver(",
        "e.key === 'Escape'",
        "backdrop.click()",
        "e.key === 'Tab'",
        "back.focus(",
    ):
        assert needed in layer, needed


def test_styleguide_is_current_and_loads_the_apps_sheets() -> None:
    """Voce 18: docs/styleguide.html is tools/build_styleguide.py's output and
    links the stylesheets boot-head.js writes, in the same order."""
    import importlib.util
    import re

    root = FRONT.parents[1]
    spec = importlib.util.spec_from_file_location(
        "build_styleguide", root / "tools" / "build_styleguide.py"
    )
    assert spec and spec.loader
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    guide = (root / "docs" / "styleguide.html").read_text(encoding="utf-8")
    assert guide == builder.render(), "run: python tools/build_styleguide.py"
    boot = (FRONT / "boot-head.js").read_text(encoding="utf-8")
    app_sheets = re.findall(r'href="(css/[^"?]+)\?', boot)
    guide_sheets = re.findall(r'href="\.\./mornye/frontend/(css/[^"]+)"', guide)
    assert guide_sheets == app_sheets
    for gone in ("base.css", "components.css"):
        assert not (FRONT / "css" / gone).exists()


def test_music_preset_meets_aa() -> None:
    """Voce 19: the music look's own values keep WCAG AA; the generated
    tokens are held to it by test_brand_tokens*.py, the preset is not."""
    import re

    from mornye.branding_tokens import contrast_ratio

    css = (FRONT / "css" / "presets" / "music.css").read_text(encoding="utf-8")

    def block(selector_start: str) -> dict[str, str]:
        body = css[css.index(selector_start) :]
        body = body[body.index("{") + 1 : body.index("}")]
        return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})\s*;", body))

    dark, light = block('body[data-style="music"] {'), block(
        'body.light-theme[data-style="music"] {'
    )
    red_dark = block(':root[data-style="music"]:not([data-accent])')
    red_light = block('html.light-theme[data-style="music"]:not([data-accent])')
    checks = {
        "dark signal-text/surface": (red_dark["signal-text"], dark["surface"], 4.5),
        "dark signal-text/raised": (red_dark["signal-text"], dark["raised"], 4.5),
        "dark ink/signal": (red_dark["signal-ink"], red_dark["signal"], 4.5),
        "dark ink/sidebar row": (
            red_dark["m-nav-active-ink"],
            red_dark["m-nav-active"],
            4.5,
        ),
        "dark error/surface": (dark["error"], dark["surface"], 4.5),
        "dark error/raised": (dark["error"], dark["raised"], 4.5),
        "dark strong/surface": (red_dark["signal-strong"], dark["surface"], 3.0),
        "light signal-text/surface": (red_light["signal-text"], light["surface"], 4.5),
        "light ink/signal": (red_light["signal-ink"], red_light["signal"], 4.5),
        "light error/surface": (light["error"], light["surface"], 4.5),
        "light strong/surface": (red_light["signal-strong"], light["surface"], 3.0),
    }
    low = {
        k: round(contrast_ratio(a, b), 2)
        for k, (a, b, need) in checks.items()
        if contrast_ratio(a, b) < need
    }
    assert not low, low


def test_accent_picker_has_one_red_and_names_the_default() -> None:
    """Music's default swatch is its own red: the Red swatch would repeat it,
    so the preset hides it (unless picked), and the hint names the default."""
    index = (FRONT / "index.html").read_text(encoding="utf-8")
    accents = (FRONT / "css" / "accents.css").read_text(encoding="utf-8")
    music = (FRONT / "css" / "presets" / "music.css").read_text(encoding="utf-8")
    controls = (FRONT / "css" / "components" / "controls.css").read_text(
        encoding="utf-8"
    )
    assert 'Default: <span class="accent-default-name"></span>' in index
    assert "the first swatch" not in index
    assert '--default-swatch-name: "amber";' in accents
    assert '--default-swatch-name: "red";' in music
    assert "--swatch-red-display: none;" in music
    assert (
        '.m-swatches [data-a="red"]:not(.on) { display: var(--swatch-red-display); }'
        in controls
    )


def test_settings_sections_do_not_clip_rings() -> None:
    """Settings has no panels to trim: the ring of the picked accent swatch,
    at the section's left edge, was cut by legacy.css's overflow:hidden."""
    pages = (FRONT / "css" / "components" / "pages.css").read_text(encoding="utf-8")
    rule = pages[pages.index("html:root #view-settings .s-section {") :]
    assert "overflow: visible;" in rule[: rule.index("}")]
