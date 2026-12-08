from mornye.core.connect.link_lyrics_translations import LinkLyricsTranslations


def _update(source_hash="a" * 64, *, updated_ms=1):
    return {
        "sourceHash": source_hash,
        "language": "it",
        "translations": ["ciao"],
        "romanizations": [],
        "updatedMs": updated_ms,
    }


def test_translation_is_relayed_and_cached_for_later_requests():
    sent = []
    connected = ["phone-a", "phone-b", "phone-c"]
    relay = LinkLyricsTranslations(
        lambda device, frame: sent.append((device, frame)), lambda: connected
    )

    assert relay.on_message(
        "phone-a", {"type": "lyrics.translation", "translation": _update()}
    )
    assert [device for device, _ in sent] == ["phone-b", "phone-c"]
    assert all(frame["translation"] == _update() for _, frame in sent)

    sent.clear()
    assert relay.on_message(
        "phone-c", {"type": "lyrics.translation.request", "sourceHash": "a" * 64}
    )
    assert sent == [
        ("phone-c", {"type": "lyrics.translation", "translation": _update()})
    ]


def test_translation_rejects_bad_payloads_and_older_replacements():
    sent = []
    relay = LinkLyricsTranslations(
        lambda device, frame: sent.append((device, frame)), lambda: ["phone-b"]
    )
    assert relay.on_message(
        "phone-a", {"type": "lyrics.translation", "translation": _update()}
    )
    sent.clear()

    invalid = _update(updated_ms=True)
    assert relay.on_message(
        "phone-a", {"type": "lyrics.translation", "translation": invalid}
    )
    assert relay.on_message(
        "phone-a", {"type": "lyrics.translation", "translation": _update(updated_ms=0)}
    )
    assert sent == []

    malformed_alignment = _update()
    malformed_alignment["alignments"] = [[[0, "wrong"]]]
    assert relay.on_message(
        "phone-a", {"type": "lyrics.translation", "translation": malformed_alignment}
    )
    assert sent == []


def test_translation_cache_is_bounded_and_close_clears_it():
    sent = []
    relay = LinkLyricsTranslations(
        lambda device, frame: sent.append((device, frame)), lambda: []
    )
    for index in range(51):
        source_hash = f"{index:064x}"
        assert relay.on_message(
            "phone-a",
            {"type": "lyrics.translation", "translation": _update(source_hash)},
        )
    assert relay.on_message(
        "phone-b", {"type": "lyrics.translation.request", "sourceHash": f"{0:064x}"}
    )
    assert sent == []
    relay.close()
    assert relay.on_message(
        "phone-b", {"type": "lyrics.translation.request", "sourceHash": f"{50:064x}"}
    )
    assert sent == []
