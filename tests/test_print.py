"""Offline checks of the print book (no Word needed)."""
import zipfile
import xml.dom.minidom
from datetime import date

from sermonbook import bible, printbook
from sermonbook.project import DEFAULTS


def test_kdp_inside_margin_grows_with_pages():
    assert printbook.kdp_inside(120) == 0.375
    assert printbook.kdp_inside(151) == 0.5
    assert printbook.kdp_inside(500) == 0.625
    assert printbook.kdp_inside(501) == 0.75
    assert printbook.kdp_inside(828) == 0.875


def test_smart_quotes():
    assert printbook.smart_quotes('He said, "It\'s finished." (\'Amen\')') == "He said, “It’s finished.” (‘Amen’)"


def test_refs_in_text():
    ks = printbook.refs_in("Turn to Romans 8:28–30, then Psalm 23 and Jude 24, and back to John 3:16.")
    assert [printbook.label(k) for k in ks] == ["8:28–30", "23", "24", "3:16"]
    assert [bible.BOOKS[k[0]] for k in ks] == ["Romans", "Psalms", "Jude", "John"]
    assert printbook.refs_in("Romans 99:1 and Mark 500") == []   # no such chapters


def test_within_main_passage():
    main = printbook.key_of("Romans 8:28-39")
    assert printbook.within(printbook.key_of("Romans 8:31"), main)
    assert not printbook.within(printbook.key_of("Romans 9:1"), main)
    assert printbook.within(printbook.key_of("Psalm 23:1"), printbook.key_of("Psalm 23"))


def test_scripture_keys_sort_in_bible_order():
    ks = sorted(printbook.key_of(r) for r in ["John 3:16", "Genesis 1:1", "Psalm 23", "Psalm 23:4", "Psalm 3:1"])
    assert [f"{bible.BOOKS[k[0]]} {printbook.label(k)}" for k in ks] == \
        ["Genesis 1:1", "Psalms 3:1", "Psalms 23", "Psalms 23:4", "John 3:16"]


def test_subjects_merge_through_aliases():
    built = [{"topics": ["Prayer", "assurance"], "occasions": ["Easter"]},
             {"topics": ["Assurance of salvation", "prayer", "Christian living"], "occasions": []}]
    out = printbook.subjects(built, {"assurance": "Assurance of salvation"}, {"christian living"})
    assert out == {"Prayer": [0, 1], "Assurance of salvation": [0, 1], "Easter": [0]}


def test_compose_writes_valid_word_xml(tmp_path):
    s = {**DEFAULTS, "book_title": "Test Sermons", "pastor": "John Smith", "church": "First Church"}
    b = {"id": "a", "title": "The Vine", "date": date(2026, 4, 5), "series": "John", "passages": ["John 15:1-8"],
         "topics": ["Abiding"], "occasions": [], "speaker": "John Smith", "service": "Sunday Morning",
         "paras": [{"type": "text", "text": 'Jesus said, "I am the vine," and Psalm 1 says the same.'},
                   {"type": "quote", "text": "I am the true vine, and my Father is the gardener.", "ref": "John 15:1"},
                   {"type": "text", "text": '."'},
                   {"type": "text", "text": "Read Romans 8:28 this week."}]}
    built = [b, {**b, "id": "b", "series": "Psalms", "passages": ["Psalm 1"], "date": date(2026, 4, 12)}]
    groups = {"John": [built[0]], "Psalms": [built[1]]}
    layout = printbook.Layout("6x9", 200)
    doc, stats = printbook.compose(built, groups, s, layout, {}, set(), "NLT")
    out = tmp_path / "t.docx"
    doc.save(out, s["book_title"], update_on_open=True)
    z = zipfile.ZipFile(out)
    for n in z.namelist():
        xml.dom.minidom.parseString(z.read(n))
    body = z.read("word/document.xml").decode("utf-8")
    assert "Tyndale House Foundation" in body and "Bible:" not in body and "hyperlink" not in body
    assert body.count("PAGEREF") > 4 and "TOC \\o" in body
    assert "“I am the vine,”" in body
    # John 15:1-8 (main of the first; its 15:1 quote is inside it), Psalm 1, Romans 8:28, and John 15:1 (quoted in the second)
    assert stats["scripture_entries"] == 4
    assert b'w:updateFields' in z.read("word/settings.xml")


def test_biography_parts():
    md = "# About Todd Haneline\n\nHe grew up in *Ohio*.\nHe was saved at 15.\n\n## The church\n\nIt began in 2001 [check]."
    title, blocks = printbook.biography_parts(md, "Todd Haneline")
    assert title == "About Todd Haneline"
    assert blocks == [("para", "He grew up in *Ohio*. He was saved at 15."), ("head", "The church"),
                      ("para", "It began in 2001 [check].")]
    assert '<w:i/></w:rPr><w:t xml:space="preserve">Ohio' in printbook.inline("He grew up in *Ohio*.")


def test_compose_opens_with_the_biography():
    s = {**DEFAULTS, "book_title": "T", "pastor": "Todd Haneline", "church": "Restoration Hill"}
    b = {"id": "a", "title": "Go Love", "date": date(2026, 5, 3), "series": "", "passages": [], "topics": [],
         "occasions": [], "speaker": "Todd Haneline", "service": "", "paras": [{"type": "text", "text": "Amen."}]}
    doc, _ = printbook.compose([b], {"Other sermons": [b]}, s, printbook.Layout("6x9", 200), {}, set(), "NLT",
                               "# About Todd\n\nHe was saved at 15.")
    body = "".join(doc.body)
    assert body.index("About Todd") < body.index("Go Love")
    assert body.count('w:start="1"') == 1   # page 1 is the biography's first page, not the first sermon's


def test_bio_notes_keep_his_life_and_any_church_history(tmp_path):
    import json
    from sermonbook import pipeline
    from sermonbook.project import Project
    (tmp_path / "settings.json").write_text(json.dumps({"pastor": "Todd Haneline", "church": "Restoration Hill"}))
    (tmp_path / "sermons.json").write_text(json.dumps({
        "a": {"id": "a", "title": "Go Love", "date": "2026-05-03", "source": "feed"},
        "g": {"id": "g", "title": "Missions Night", "date": "2026-05-10", "source": "feed"}}))
    (tmp_path / "pre").mkdir()
    for sid, kind in (("a", "sermon"), ("g", "guest_or_missionary")):
        (tmp_path / "pre" / f"{sid}.json").write_text(json.dumps({"service_type": kind}))
    fact = {"quote": "q", "when": "", "speaker": "preacher", "sensitive": False}
    (tmp_path / "bio").mkdir()
    (tmp_path / "bio" / "a.json").write_text(json.dumps({"facts": [
        {**fact, "category": "faith", "statement": "He was saved at 15."},
        {**fact, "category": "family", "statement": "His father drank.", "sensitive": True}]}))
    (tmp_path / "bio" / "g.json").write_text(json.dumps({"facts": [
        {**fact, "category": "upbringing", "statement": "The missionary grew up in Peru."},
        {**fact, "category": "church_history", "statement": "The church began in 2001."}]}))
    p = Project(tmp_path)
    facts = pipeline.bio_facts(p)   # a guest's life story is left out; his church history is kept
    assert [x["statement"] for x in facts] == ["His father drank.", "He was saved at 15.", "The church began in 2001."]
    md = pipeline.bio_notes(p, facts).read_text(encoding="utf-8")
    assert "⚠ His father drank." in md and "## Coming to faith" in md and "Peru" not in md
