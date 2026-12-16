#!/usr/bin/env python3
"""Build docs/styleguide.html from real fragments of the GUI's index.html.

The styleguide links the stylesheets boot-head.js writes, in the same order,
and shows the app's own markup (handlers taken out) in both interface styles,
dark and light (docs/design-system-plan.md, voce 18). Run it after changing
the markup it copies; tests/test_gui_style.py checks the file is current.

Usage: python tools/build_styleguide.py
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "styleguide.html"


def render(root: Path = ROOT) -> str:
    """The styleguide's text, from the checkout at ``root``."""
    fe = root / "mornye" / "frontend"
    html = (fe / "index.html").read_text(encoding="utf-8")
    boot = (fe / "boot-head.js").read_text(encoding="utf-8")
    sheets = re.findall(r"href=\"(css/[^\"?]+)\?", boot)
    return _page(html, sheets)


def _page(html: str, sheets: list[str]) -> str:

    def outer(start_pat, src=None):
        src = html if src is None else src
        """Outer HTML of the element whose opening tag matches start_pat."""
        m = re.search(start_pat, src)
        assert m, start_pat
        i = m.start()
        tag = re.match(r"<(\w+)", src[i:]).group(1)
        depth = 0
        tok = re.compile(rf"<{tag}\b[^>]*?(/?)>|</{tag}\s*>")
        for t in tok.finditer(src, i):
            if t.group(0).startswith("</"):
                depth -= 1
            elif not t.group(1):
                depth += 1
            if depth == 0:
                return src[i : t.end()]
        raise ValueError(start_pat)

    def inert(fragment):
        """No handlers and nothing hidden. Ids stay: rules are keyed on them,
        and a frame is its own document with no app script reading them."""
        f = re.sub(r'\s(data-on\w+|data-activate)(="[^"]*")?', "", fragment)
        f = re.sub(r"<audio[^>]*></audio>", "", f)
        f = re.sub(r"<!--.*?-->", "", f, flags=re.S)
        f = re.sub(
            r'class="([^"]*)\bhidden\b([^"]*)"',
            lambda m: f'class="{(m.group(1) + m.group(2)).strip()}"',
            f,
        )
        f = re.sub(r'(src|href)="(assets/)', r'\1="../mornye/frontend/\2', f)
        return re.sub(r"\n\s*\n", "\n", f)

    sidebar = inert(outer(r'<nav id="sidebar"'))
    settings_head = inert(
        outer(r'<div class="s-header">', html[html.index('id="view-settings"') :])
    )
    first_section = html.index(
        '<div class="s-section"', html.index('id="view-settings"')
    )
    settings_sec = inert(outer(r'<div class="s-section"', html[first_section:]))
    seg_tabs = inert(
        outer(r'<div class="seg-tabs" role="tablist" aria-label="Queue by type">')
    )
    m_seg = inert(outer(r'<div class="m-seg"'))
    modal = inert(outer(r'<div id="login-modal"'))
    player = inert(outer(r'<div id="player-bar"'))

    EMPTY = """<div class="empty-state">
        <div class="es-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/></svg></div>
        <div class="es-title">No recent fetches yet</div>
        <div class="es-hint">Paste a Spotify track, album or playlist link above — what you fetch shows up here.</div>
      </div>"""
    ROW = '<div class="skel-row"><span class="skel skel-cover"></span><span class="skel-lines"><span class="skel skel-line"></span><span class="skel skel-line short"></span></span></div>'
    SKEL = f'<div class="skel-rows" role="status" aria-label="Loading">{ROW * 3}</div>'
    TOASTS = "".join(
        f"""<div class="toast {kind}" role="alert"><div class="toast-content"><div class="toast-title">{title}</div><div class="toast-message">{msg}</div></div></div>"""
        for kind, title, msg in [
            ("success", "Downloaded", "12 tracks saved to Music/Mornye."),
            ("error", "Download failed", "The link could not be read."),
            ("info", "Queued", "3 albums added to the queue."),
        ]
    )

    links = "\n".join(
        f'<link rel="stylesheet" href="../mornye/frontend/{s}">' for s in sheets
    )

    page = f"""<!DOCTYPE html>
    <!-- docs/styleguide.html — generated from mornye/frontend/index.html and
         boot-head.js's stylesheet list (docs/design-system-plan.md, voce 18).
         Open it from disk: the top page shows each component in both interface
         styles, dark and light, one frame each; ?style=music|modern&theme=dark|light
         opens one frame alone. The fragments are the app's own markup with the
         handlers and ids taken out, so a rule that changes in css/ shows here. -->
    <html lang="en">
    <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Mornye — styleguide</title>
    <script>
      // Which frame this is: none (the 2 × 2 overview) or one style and theme.
      var q = new URLSearchParams(location.search);
      var frame = q.get('style');
      if (frame) {{
        var st = frame === 'modern' ? 'modern' : 'music';
        var dark = q.get('theme') !== 'light';
        var h = document.documentElement;
        h.setAttribute('data-style', st);
        h.setAttribute('data-shell', st === 'modern' ? 'rail' : 'sidebar');
        h.classList.add(dark ? 'dark-theme' : 'light-theme');
        if (q.get('accent')) h.setAttribute('data-accent', q.get('accent'));
      }}
    </script>
    {links}
    <style>
      /* The styleguide's own frame: nothing here styles a component. The app
         locks the page to the window; here it scrolls. */
      html, body {{ height: auto !important; overflow: auto !important; }}
      body {{ display: block !important; }}
      .sg-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; padding: 12px; }}
      .sg-grid iframe {{ width: 100%; height: 1500px; border: 1px solid #8884; border-radius: 8px; }}
      .sg-grid h2 {{ font: 600 13px system-ui; margin: 0 0 6px; }}
      .sg {{ padding: 24px 28px 160px; display: grid; gap: 28px; }}
      .sg > section > h2.sg-h {{ font-size: var(--text-xs); letter-spacing: .08em; text-transform: uppercase;
        color: var(--text-muted); margin: 0 0 10px; font-weight: 600; }}
      .sg-row {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
      .sg-sw {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; }}
      .sg-sw div {{ border: 1px solid var(--rule); border-radius: var(--radius-1, 6px); padding: 8px;
        font-size: var(--text-xs); color: var(--text-2); }}
      .sg-sw i {{ display: block; height: 36px; border-radius: 4px; margin-bottom: 6px; border: 1px solid var(--rule); }}
      .sg-type > * {{ margin: 0 0 6px; }}
      /* Shell pieces shown in place rather than fixed to the window. */
      .sg-shell {{ position: relative; height: 680px; overflow: hidden; border: 1px solid var(--rule); border-radius: 8px; transform: translateZ(0); }}
      .sg-shell #sidebar, .sg-shell nav {{ position: absolute !important; inset: 0 auto 0 0 !important; height: auto !important; }}
      .sg-dock {{ position: relative; height: 96px; transform: translateZ(0); }}
      .sg-modal .api-modal {{ position: relative !important; inset: auto !important; display: block !important; min-height: 360px; }}
      .sg-modal .api-modal-backdrop {{ position: absolute !important; }}
      .sg-toasts {{ display: grid; gap: 8px; max-width: 380px; }}
      .sg-toasts .toast {{ position: static; opacity: 1; transform: none; animation: none; }}
    </style>
    </head>
    <body>
    <script>
      if (!frame) {{
        document.body.classList.add('sg-overview');
        var frames = [['music', 'dark'], ['music', 'light'], ['modern', 'dark'], ['modern', 'light']];
        document.write('<div class="sg-grid">' + frames.map(function (f) {{
          var src = '?style=' + f[0] + '&theme=' + f[1];
          return '<div><h2><a href="' + src + '">' + f[0] + ' · ' + f[1] + '</a></h2><iframe title="' + f[0] + ' ' + f[1] + '" src="' + src + '"></iframe></div>';
        }}).join('') + '</div>');
      }} else {{
        document.body.classList.add(document.documentElement.classList.contains('dark-theme') ? 'dark-theme' : 'light-theme');
        document.body.setAttribute('data-style', document.documentElement.getAttribute('data-style'));
        document.body.setAttribute('data-shell', document.documentElement.getAttribute('data-shell'));
      }}
    </script>
    <main class="sg" id="sg-frame">
      <section>
        <h2 class="sg-h">Colour — the semantic tokens</h2>
        <div class="sg-sw" id="sg-swatches"></div>
      </section>
      <section class="sg-type">
        <h2 class="sg-h">Type — one family; figures in monospace</h2>
        <div style="font-size: var(--text-xl); font-weight: 700">Queue · text-xl 700</div>
        <div style="font-size: var(--text-lg); font-weight: 700">Recently fetched · text-lg 700</div>
        <div style="font-size: var(--text-md, 15px)">A track title · text-md</div>
        <div style="font-size: var(--text-sm); color: var(--text-2)">An artist, a hint · text-sm</div>
        <div style="font-size: var(--text-xs); color: var(--text-muted)">A caption · text-xs</div>
        <div style="font-family: var(--font-figures); font-size: var(--text-sm)">FLAC 24/96 · 3:42 · 128 MB</div>
      </section>
      <section>
        <h2 class="sg-h">Buttons</h2>
        <div class="sg-row">
          <button class="act-btn primary" type="button">Save Changes</button>
          <button class="act-btn secondary" type="button">Open Config Folder</button>
          <button class="act-btn" type="button">Plain</button>
          <button class="act-btn primary" type="button" disabled>Disabled</button>
          <button class="act-btn secondary" type="button" disabled>Disabled</button>
        </div>
      </section>
      <section>
        <h2 class="sg-h">Segmented controls</h2>
        <div class="sg-row" style="flex-direction: column; align-items: flex-start">
          <div class="view active" style="display:block">{seg_tabs}</div>
          <div class="view active" style="display:block"><div class="mode-wrap">{m_seg}</div></div>
        </div>
      </section>
      <section>
        <h2 class="sg-h">Settings — header, toggles, fields</h2>
        <div class="view active" style="display:block; position:static">
          <div class="sg-settings">{settings_head}{settings_sec}</div>
        </div>
      </section>
      <section>
        <h2 class="sg-h">Loading and empty states</h2>
        <div class="sg-row" style="align-items:flex-start; gap:24px">
          <div style="flex:1; min-width:260px">{SKEL}</div>
          <div style="flex:1; min-width:260px">{EMPTY}</div>
        </div>
      </section>
      <section>
        <h2 class="sg-h">Toasts</h2>
        <div class="sg-toasts">{TOASTS}</div>
      </section>
      <section class="sg-modal">
        <h2 class="sg-h">Dialog</h2>
        {modal}
      </section>
      <section>
        <h2 class="sg-h">Player bar</h2>
        <div class="sg-dock">{player}</div>
      </section>
      <section>
        <h2 class="sg-h">Navigation — the sidebar (Music) or the rail (Modern)</h2>
        <div class="sg-shell">{sidebar}</div>
      </section>
    </main>
    <script>
      // The swatches read the live tokens, so they always show this frame's values.
      (function () {{
        var box = document.getElementById('sg-swatches');
        if (!box || !frame) return;
        var names = ['--ground', '--surface', '--raised', '--rule', '--rule-strong', '--text', '--text-2', '--text-muted',
                     '--signal', '--signal-strong', '--signal-text', '--on-signal', '--ok', '--error', '--selected', '--scrim'];
        var cs = getComputedStyle(document.documentElement);
        box.innerHTML = names.filter(function (n) {{ return cs.getPropertyValue(n).trim(); }}).map(function (n) {{
          return '<div><i style="background: var(' + n + ')"></i>' + n + '<br>' + cs.getPropertyValue(n).trim() + '</div>';
        }}).join('');
      }})();
      if (!frame) document.getElementById('sg-frame').remove();
    </script>
    </body>
    </html>
    """
    return page


if __name__ == "__main__":
    OUT.write_text(render(), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
