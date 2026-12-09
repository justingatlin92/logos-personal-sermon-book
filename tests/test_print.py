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
