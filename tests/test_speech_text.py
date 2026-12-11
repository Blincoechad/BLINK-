from blink.speech_text import SentenceSplitter, clean_for_speech


def feed_all(pieces):
    s = SentenceSplitter()
    out = []
    for p in pieces:
        out += s.feed(p)
    return out + s.flush()


def test_splits_sentences_as_they_stream():
    s = SentenceSplitter()
    assert s.feed("Good morning, sir. It's 74") == ["Good morning, sir."]
    assert s.feed(" degrees.") == []           # could still be a decimal, wait
    assert s.feed(" Shall I") == ["It's 74 degrees."]
    assert s.flush() == ["Shall I"]


def test_does_not_split_decimals_or_abbreviations():
    out = feed_all(["Bitcoin is up 3.5 percent today. ", "Mr. Stark called. ", "Done."])
    assert out == ["Bitcoin is up 3.5 percent today.", "Mr. Stark called.", "Done."]


def test_clean_for_speech():
    assert clean_for_speech("**Bold** and `code` at https://x.com, 72°F") == "Bold and code at the link, 72 degrees"
