"""Offline checks of the pieces that don't come from the original project."""
import zipfile
from datetime import date

from sermonbook import bible, book, captions, sources, transcribe
from sermonbook.project import DEFAULTS

YT_VTT = """WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:03.000 align:start position:0%
turn<00:00:01.500><c> with</c><00:00:02.000><c> me</c>

00:00:03.000 --> 00:00:03.010 align:start position:0%
turn with me


00:00:03.010 --> 00:00:05.000 align:start position:0%
turn with me
to<00:00:03.500><c> Romans</c><00:00:04.000><c> chapter</c><00:00:04.500><c> eight</c>
"""


def test_youtube_vtt_rolling_lines_removed():
    segs = transcribe.parse_captions(YT_VTT)
    assert transcribe.joined(segs) == "turn with me to Romans chapter eight"
    assert segs[0]["start"] == 1.0 and segs[-1]["end"] == 5.0


def test_srt():
    srt = "1\n00:00:01,000 --> 00:00:02,500\nHello &amp; welcome\n\n2\n00:01:02,000 --> 00:01:04,000\n<i>Amen.</i>\n"
    segs = transcribe.parse_captions(srt)
    assert [s["text"] for s in segs] == ["Hello & welcome", "Amen."]
    assert segs[1]["start"] == 62.0


def test_token_times_follow_text():
    segs = [{"start": 0, "end": 2, "text": " Good morning. "}, {"start": 2, "end": 4, "text": ""},
            {"start": 4, "end": 6, "text": "Turn to Luke."}]
    times = transcribe.token_times(segs)
    assert len(times) == len(transcribe.joined(segs).split(" ")) == 5
    assert times[0] == 0 and times[2] == 4


def test_dates_from_file_names():
    assert sources.date_from_name("2024-03-17 Romans 8.mp3") == "2024-03-17"
    assert sources.date_from_name("20240317_AM.mp3") == "2024-03-17"
    assert sources.date_from_name("Sermon 3-17-2024.mp3") == "2024-03-17"
    assert sources.date_from_name("March 17, 2024 - Grace.mp3") == "2024-03-17"
    assert sources.date_from_name("Psalm 23.mp3") == ""
    assert sources.title_from_name("2024-03-17 - The Good Shepherd") == "The Good Shepherd"


def test_service_date():
    s = dict(DEFAULTS)
    # Monday 01:30 UTC = Sunday evening in Central time
    assert book.service_date({"source": "youtube", "date": "2024-03-18T01:30:00Z", "title": "x"}, s) == date(2024, 3, 17)
    # an upload on Monday afternoon belongs to Sunday
    assert book.service_date({"source": "youtube", "date": "2024-03-18T19:00:00Z", "title": "x"}, s) == date(2024, 3, 17)
    # a title date wins
    assert book.service_date({"source": "feed", "date": "2024-03-20", "title": "AM Worship 3/17"}, s) == date(2024, 3, 17)


def test_captions_follow_the_edit():
    transcript = {"text": "song song welcome turn to luke chapter one verse fifty seven now elisabeth's full time came amen bye",
                  "segments": []}
    words = transcript["text"].split(" ")
    transcript["segments"] = [{"start": i * 0.4, "end": (i + 1) * 0.4, "text": w} for i, w in enumerate(words)]
    trim = {"start": 2, "end": 17}
    piece = " ".join(words[2:17])
    edited = 'Welcome. Turn to Luke 1:57.\n\n<q ref="Luke 1:57">"Now Elisabeth\'s full time came,"</q> amen.'
    toks = captions.timed_tokens(transcript, trim, [[piece, edited]])
    assert [w for w, _ in toks][:3] == ["song", "song", "Welcome."]
    assert toks[-1] == ("bye", 17 * 0.4)
    t = dict(toks)
    assert t["Welcome."] == 2 * 0.4 and t['"Now'] == 11 * 0.4
    assert all(a <= b for (_, a), (_, b) in zip(toks, toks[1:]))
    srt = captions.srt(captions.cues(toks, 18 * 0.4))
    assert srt.startswith("1\n00:00:00,000 --> ") and "Luke 1:57." in srt


def test_docx_is_a_valid_zip(tmp_path):
    d = book.Docx()
    d.heading("Luke (May 2024)", 1)
    d.heading("A Title & More", 2, "[[@Bible:Luke 1:57-66]]")
    d.table([("Sermon File Type", "Sermon"), ("Passages", "Luke 1:57-66")])
    d.link("Video: ", "https://youtu.be/x", "https://youtu.be/x?a=1&b=2")
    d.quote('"Now Elisabeth\'s full time came."', "Luke 1:57")
    d.para("Text <with> brackets.")
    f = tmp_path / "b.docx"
    d.save(f)
    with zipfile.ZipFile(f) as z:
        assert z.testzip() is None
        doc = z.read("word/document.xml").decode()
        assert "A Title &amp; More" in doc and "Text &lt;with&gt; brackets." in doc
        assert "a=1&amp;b=2" in z.read("word/_rels/document.xml.rels").decode()


def test_one_chapter_books_are_cited_by_verse():
    assert bible.parse_ref("Jude 24") == ("Jude", 1, 24, 24)
    assert bible.parse_ref("Jude 24-25") == ("Jude", 1, 24, 25)
    assert bible.parse_ref("Jude 1:3") == ("Jude", 1, 3, 3)
    assert bible.parse_ref("Jude 1") == ("Jude", 1, 1, 200)
    assert bible.parse_ref("Psalm 23") == ("Psalms", 23, 1, 200)
    assert bible.parse_ref("John 3-4") is None


def test_numbered_verses():
    assert bible.numbered("  [1] In the beginning\n God created.  [2] And the earth ") == {
        1: "In the beginning God created.", 2: "And the earth"}


class _Fake(bible.Translation):
    online, abbrev = True, "FAKE"

    def __init__(self, text):
        self.text, self.asked = text, 0

    def verses(self, book, chapter, frm, to):
        self.asked += 1
        return self.text


def test_unchecked_quotations_are_not_remembered():
    q = "For God so loved the world that he gave his only Son"
    verdicts = {}
    down = _Fake(None)
    assert bible.quote_verified(q, "John 3:16", down, verdicts) is None and verdicts == {}
    up = _Fake("For God so loved the world, that he gave his only Son, that whoever believes")
    assert bible.quote_verified(q, "John 3:16", up, verdicts) is True and list(verdicts.values()) == [True]
    assert bible.quote_verified(q, "John 3:16", up, verdicts) is True and up.asked == 1   # answered from memory
    paras, quotes = book.paragraphs(f'He said, <q ref="John 3:16">{q}</q> and more.', _Fake(None), {})
    assert quotes[0]["ok"] is None and all(p["type"] == "text" for p in paras)
