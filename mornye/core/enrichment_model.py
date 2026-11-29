"""enrichment_model.py — what an enrichment lookup returns, and the checks
every source applies before its answer is believed.

Shared by the built-in lookups (metadata_enrichment.py) and the extensions'
own (extension_enrichment.py). It lives apart so that neither of those has
to import the other for it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .isrc_utils import normalize_isrc
from .text_match import fold, is_latin_script, ratio, titles_match

#: Everything merge() carries across, in the order the tag names are built
#: from. `explicit` is handled apart because it is a flag: absent and False
#: are the same value, so "already set" cannot mean "do not replace".
_MERGE_ATTRS = (
    "genre",
    "label",
    "bpm",
    "upc",
    "isrc",
    "cover_url_hd",
    "composer",
    "copyright",
    "release_date",
    "album_type",
    "total_tracks",
    "total_discs",
    "lyricist",
    "producer",
    "mixer",
    "engineer",
)


@dataclass
class EnrichedMetadata:
    genre: str = ""
    label: str = ""
    bpm: int = 0
    explicit: bool = False
    upc: str = ""
    isrc: str = ""
    cover_url_hd: str = ""
    composer: str = ""
    copyright: str = ""
    release_date: str = ""
    album_type: str = ""
    #: The release's own totals. These matter more than they look: nothing
    #: else in the pipeline knows the disc count, so a two-disc album was
    #: tagged DISCTOTAL=1 — the model's default — on every track of it.
    total_tracks: int = 0
    total_discs: int = 0
    #: Credits, from services that publish them (Qobuz's performer list,
    #: Tidal's credits). Several names are joined with "; ".
    lyricist: str = ""
    producer: str = ""
    mixer: str = ""
    engineer: str = ""
    _sources: dict[str, str] = field(default_factory=dict, repr=False)

    def as_tags(self) -> dict[str, str]:
        tags: dict[str, str] = {}
        if self.genre:
            tags["GENRE"] = self.genre
        if self.label:
            tags["ORGANIZATION"] = self.label
        if self.bpm:
            tags["BPM"] = str(self.bpm)
        if self.upc:
            tags["UPC"] = self.upc
        if self.isrc:
            isrc_n = normalize_isrc(self.isrc)
            if isrc_n:
                tags["ISRC"] = isrc_n
        if self.composer:
            tags["COMPOSER"] = self.composer
        if self.copyright:
            tags["COPYRIGHT"] = self.copyright
        if self.release_date:
            tags["DATE"] = self.release_date
        if self.album_type:
            tags["RELEASETYPE"] = self.album_type
        if self.total_tracks > 0:
            tags["TRACKTOTAL"] = str(self.total_tracks)
        if self.total_discs > 0:
            tags["DISCTOTAL"] = str(self.total_discs)
        if self.explicit:
            tags["ITUNESADVISORY"] = "1"
        for attr, tag in (
            ("lyricist", "LYRICIST"),
            ("producer", "PRODUCER"),
            ("mixer", "MIXER"),
            ("engineer", "ENGINEER"),
        ):
            if getattr(self, attr):
                tags[tag] = getattr(self, attr)
        return tags

    def merge(self, other: EnrichedMetadata, source: str) -> None:
        for attr in _MERGE_ATTRS:
            if not getattr(self, attr) and getattr(other, attr):
                setattr(self, attr, getattr(other, attr))
                self._sources[attr] = source
        if not self.explicit and other.explicit:
            self.explicit = True
            self._sources["explicit"] = source

    def is_complete(self) -> bool:
        return bool(self.genre and self.label and self.cover_url_hd)


def _same_release(expected: str, found: str) -> bool:
    """Whether two album titles name the same release.

    Deliberately loose — "Abbey Road" and "Abbey Road (Remastered)" are the
    same record for tagging purposes — but not blind: fold() already strips
    case, accents and punctuation, and the containment test catches the
    edition suffixes that folding leaves behind.
    """
    left, right = fold(expected), fold(found)
    if not left or not right:
        return False
    if left == right or left in right or right in left:
        return True
    return ratio(expected, found) >= 0.85


#: A credited role, reduced to letters, and the credit field(s) it fills.
#: Covers Qobuz's performer roles ("MixingEngineer", "ComposerLyricist")
#: and Tidal's credit types ("Mixing Engineer").
_CREDIT_ROLES: dict[str, tuple[str, ...]] = {
    "composer": ("composer",),
    "composerlyricist": ("composer", "lyricist"),
    "songwriter": ("composer", "lyricist"),
    "writer": ("lyricist",),
    "lyricist": ("lyricist",),
    "producer": ("producer",),
    "coproducer": ("producer",),
    "mixer": ("mixer",),
    "mixingengineer": ("mixer",),
    "mixengineer": ("mixer",),
    "engineer": ("engineer",),
    "masteringengineer": ("engineer",),
    "recordingengineer": ("engineer",),
}


def _apply_credits(out: EnrichedMetadata, pairs) -> None:
    """Fills the credit fields of `out` from (name, role) pairs, leaving any
    field already set alone."""
    buckets: dict[str, list[str]] = {}
    for name, role in pairs:
        name = str(name or "").strip()
        fields = _CREDIT_ROLES.get(re.sub(r"[^a-z]", "", str(role or "").lower()))
        if not name or not fields:
            continue
        for field_name in fields:
            buckets.setdefault(field_name, []).append(name)
    for field_name, names in buckets.items():
        if not getattr(out, field_name):
            setattr(out, field_name, "; ".join(dict.fromkeys(names)))


def _other_recording(expected: str, found: str) -> bool:
    """Whether a lookup's title shows it answered about another song.

    An ISRC lookup is an identity lookup, but only as good as the ISRC: a
    wrong one — a typo, a reissue's code reused — returns a stranger's
    track, and its credits and ℗ line would be written into the file. So a
    title that is plainly a different song discards the answer.

    Plainly: both titles in Latin script and nowhere near each other. A
    Hangul title against its romanisation shares no letters at all, and
    that is the same song.
    """
    if not expected or not found:
        return False
    if not (is_latin_script(expected) and is_latin_script(found)):
        return False
    return not titles_match(expected, found) and ratio(expected, found) < 0.5
