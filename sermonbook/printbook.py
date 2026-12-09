"""The print book: a Word file laid out for a paperback (Amazon KDP), and its PDF when Word is installed.

The same sermons and text as the Logos book (pipeline.collect), set for paper: no Bible milestones, no "Sermon
File Type" table, no links. A title page, a copyright page with the translation's notice, and a contents page; a
part-title page per series; each sermon on a new page, with running heads. At the back, two indexes by page:

- Scripture: every passage preached on (page range in bold) and every quotation or reference elsewhere, in Bible
  order. A reference inside the sermon's own passage isn't listed again: the sermon covers it.
- Subjects: the sermons' topics and occasions (merged through topics.txt), each with its sermons' page ranges.

Page numbers are Word fields (PAGEREF to bookmarks, a TOC, STYLEREF running heads). They have numbers only once
Word lays out the pages, so with Word installed the tool opens the file in Word, updates them, saves, and exports
the PDF with its fonts embedded. Without Word the file asks to update its fields when it is opened.

KDP's least inside margin grows with the page count, so the first layout uses an estimate; if Word's count needs
a wider margin, the book is laid out again.
"""
from __future__ import annotations

import math
import re
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from . import bible
from .book import GAP_NOTE, _esc, _zip
from .project import Project

TW = 1440   # twips an inch

TRIMS = {"5x8": (5.0, 8.0), "5.25x8": (5.25, 8.0), "5.5x8.5": (5.5, 8.5), "6x9": (6.0, 9.0)}

# KDP paperback without bleed: the least inside margin (inches) for a page count
KDP_INSIDE = [(150, 0.375), (300, 0.5), (500, 0.625), (700, 0.75), (828, 0.875)]
KDP_MAX_PAGES = 828
EXTRA_INSIDE = 0.25   # on top of KDP's least, so text doesn't run into the fold
OUTSIDE, TOP, BOTTOM, HEADER = 0.6, 0.75, 0.75, 0.4

# The copyright page's Scripture notice, as the publishers ask for it. Check the publisher's current terms before
# printing; "scripture_notice" in the print settings replaces it.
NOTICES = {
    "KJV": "Scripture quotations are from the King James Version.",
    "NLT": "Scripture quotations are taken from the Holy Bible, New Living Translation, copyright © 1996, 2004, "
           "2015 by Tyndale House Foundation. Used by permission of Tyndale House Publishers, Carol Stream, "
           "Illinois 60188. All rights reserved.",
    "ESV": "Scripture quotations are from the ESV® Bible (The Holy Bible, English Standard Version®), copyright © "
           "2001 by Crossway, a publishing ministry of Good News Publishers. Used by permission. All rights reserved.",
    "NIV": "Scripture quotations are taken from The Holy Bible, New International Version® NIV®. Copyright © 1973, "
           "1978, 1984, 2011 by Biblica, Inc.™ Used by permission. All rights reserved worldwide.",
    "NASB": "Scripture quotations are taken from the New American Standard Bible® (NASB), copyright © 1960, 1962, "
            "1963, 1968, 1971, 1972, 1973, 1975, 1977, 1995 by The Lockman Foundation. Used by permission. "
            "www.lockman.org",
}
# Verses that may be quoted without written permission, under each publisher's terms (with a share of the work)
VERSE_LIMIT = {"NLT": 500, "ESV": 500, "NIV": 500, "NASB": 500}


def kdp_inside(pages: int) -> float:
    for most, inches in KDP_INSIDE:
        if pages <= most:
            return inches
    return KDP_INSIDE[-1][1]


# --- Text --------------------------------------------------------------------------------------------------------

def smart_quotes(s: str) -> str:
    """Straight quotes to printer's quotes."""
    s = re.sub(r'(^|[\s(\[{—–-])"', "\\1“", s)
    s = s.replace('"', "”")
    s = re.sub(r"(^|[\s(\[{“—–-])'", "\\1‘", s)
    return s.replace("'", "’")


_BOOK_NAMES = sorted(bible.BOOKS + ["Psalm"], key=len, reverse=True)
_REF = re.compile(r"\b(" + "|".join(re.escape(b) for b in _BOOK_NAMES) + r")\s+(\d{1,3})"
                  r"(?::(\d{1,3})(?:\s*[-–]\s*(\d{1,3})(?![\d:]))?)?(?![\d:])")

Key = tuple   # (book index, chapter, first verse, last verse); first verse 0 = the whole chapter


def _key(book: str, ch: int, v1: int, v2: int) -> Key | None:
    book = "Psalms" if book == "Psalm" else book
    n = bible.chapter_length(book, ch)
    if book not in bible.BOOKS or not n:
        return None
    if v1 <= 1 and v2 >= n:
        return (bible.BOOKS.index(book), ch, 0, 0)
    if v1 > n + 3:   # versifications differ by a verse or two; more is a misreading
        return None
    return (bible.BOOKS.index(book), ch, v1, max(v1, min(v2, n + 3)))


def key_of(ref: str) -> Key | None:
    """"Romans 8:28-30" -> a key; None if it isn't a reference."""
    r = bible.parse_ref(ref)
    return _key(*r) if r else None


def refs_in(text: str) -> list[Key]:
    """The references written in a paragraph ("Luke 1:57", "Psalm 23", "Romans 8:28–30"), in order."""
    out = []
    for m in _REF.finditer(text):
        book, ch = m.group(1), int(m.group(2))
        if book in bible.ONE_CHAPTER and not m.group(3):
            k = _key(book, 1, ch, int(m.group(4) or ch))
        elif m.group(3):
            v1 = int(m.group(3))
            k = _key(book, ch, v1, int(m.group(4) or v1))
        else:
            k = _key(book, ch, 1, 999)
        if k:
            out.append(k)
    return out


def within(k: Key, outer: Key) -> bool:
    return k[:2] == outer[:2] and (outer[2] == 0 or (k[2] != 0 and outer[2] <= k[2] and k[3] <= outer[3]))


def label(k: Key) -> str:
    book, ch, v1, v2 = bible.BOOKS[k[0]], k[1], k[2], k[3]
    if v1 == 0:
        return str(ch)
    v = f"{v1}–{v2}" if v2 > v1 else str(v1)
    return v if book in bible.ONE_CHAPTER else f"{ch}:{v}"


# --- Topics (optional topics.txt in the book folder) --------------------------------------------------------------

def topic_rules(project: Project) -> tuple[dict, set]:
    """alias: Assurance => Assurance of salvation      drop: Christian living"""
    alias, drop = {}, set()
    f = project.root / "topics.txt"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^alias:\s*(.+?)\s*=>\s*(.+?)\s*$", line)
            if m:
                alias[m.group(1).lower()] = m.group(2)
            m = re.match(r"^drop:\s*(.+?)\s*$", line)
            if m:
                drop.add(m.group(1).lower())
    return alias, drop


def subjects(built: list[dict], alias: dict, drop: set) -> dict[str, list[int]]:
    """Subject -> the sermons (their order in the book) that it indexes. Topics and occasions, merged through
    the aliases; one spelling (the commonest) per subject."""
    spelled: dict[str, Counter] = defaultdict(Counter)
    hits: dict[str, list[int]] = defaultdict(list)
    for n, b in enumerate(built):
        for t in list(b["topics"]) + list(b.get("occasions") or []):
            t = alias.get(t.strip().lower(), t.strip())
            k = t.lower()
            if not t or k in drop:
                continue
            spelled[k][t] += 1
            if n not in hits[k]:
                hits[k].append(n)
    return {spelled[k].most_common(1)[0][0]: v for k, v in hits.items()}


def _sort_name(s: str) -> str:
    return re.sub(r"^(the|a|an)\s+", "", s.lower())


# --- Word XML ---------------------------------------------------------------------------------------------------

NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
HDR = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'


def run(text: str, rpr: str = "") -> str:
    return f'<w:r>{"<w:rPr>" + rpr + "</w:rPr>" if rpr else ""}<w:t xml:space="preserve">{_esc(text)}</w:t></w:r>'


def field(instr: str, shown: str = "", rpr: str = "") -> str:
    r = f"<w:rPr>{rpr}</w:rPr>" if rpr else ""
    return (f'<w:r>{r}<w:fldChar w:fldCharType="begin" w:dirty="true"/></w:r>'
            f'<w:r>{r}<w:instrText xml:space="preserve"> {_esc(instr)} </w:instrText></w:r>'
            f'<w:r>{r}<w:fldChar w:fldCharType="separate"/></w:r>{run(shown or "#", rpr)}'
            f'<w:r>{r}<w:fldChar w:fldCharType="end"/></w:r>')


def para(content: str, style: str = "", ppr: str = "") -> str:
    p = (f'<w:pStyle w:val="{style}"/>' if style else "") + ppr
    return "<w:p>" + (f"<w:pPr>{p}</w:pPr>" if p else "") + content + "</w:p>"


TAB = "<w:r><w:tab/></w:r>"
# a right-aligned tab with dot leader to the column's edge, whatever the tab stops and indents (index entries)
LEADER = '<w:r><w:ptab w:relativeTo="margin" w:alignment="right" w:leader="dot"/></w:r>'


class Layout:
    """Page geometry, in twips."""

    def __init__(self, trim: str, pages: int):
        if trim not in TRIMS:
            raise SystemExit(f'print.trim must be one of {", ".join(TRIMS)} (inches), not "{trim}"')
        w, h = TRIMS[trim]
        self.inside_in = kdp_inside(pages) + EXTRA_INSIDE
        self.w, self.h = round(w * TW), round(h * TW)
        self.inside, self.outside = round(self.inside_in * TW), round(OUTSIDE * TW)
        self.top, self.bottom, self.header = round(TOP * TW), round(BOTTOM * TW), round(HEADER * TW)
        self.text_w = self.w - self.inside - self.outside
        self.col_gap = round(0.25 * TW)
        self.col_w = (self.text_w - self.col_gap) // 2

    def sect(self, start: str, headers: dict, footers: dict, title_pg: bool = True, page_start: int | None = None,
             fmt: str = "decimal", valign: str = "", cols: int = 1) -> str:
        refs = "".join(f'<w:headerReference w:type="{t}" r:id="{rid}"/>' for t, rid in headers.items())
        refs += "".join(f'<w:footerReference w:type="{t}" r:id="{rid}"/>' for t, rid in footers.items())
        num = f'<w:pgNumType w:fmt="{fmt}"' + (f' w:start="{page_start}"' if page_start else "") + "/>"
        return (f'<w:sectPr>{refs}<w:type w:val="{start}"/><w:pgSz w:w="{self.w}" w:h="{self.h}"/>'
                f'<w:pgMar w:top="{self.top}" w:right="{self.outside}" w:bottom="{self.bottom}" w:left="{self.inside}" '
                f'w:header="{self.header}" w:footer="{self.header}" w:gutter="0"/>{num}'
                f'<w:cols w:num="{cols}" w:space="{self.col_gap}"/>'
                + (f'<w:vAlign w:val="{valign}"/>' if valign else "") + ("<w:titlePg/>" if title_pg else "")
                + "</w:sectPr>")


# header and footer parts: (relationship id, file, kind)
PARTS = {"hBlank": "header1.xml", "hEven": "header2.xml", "hOdd": "header3.xml", "hBack": "header4.xml",
         "fBlank": "footer1.xml", "fFolio": "footer2.xml"}
BLANK = ({"default": "hBlank", "even": "hBlank", "first": "hBlank"},
         {"default": "fBlank", "even": "fBlank", "first": "fBlank"})
SERMON = ({"default": "hOdd", "even": "hEven", "first": "hBlank"},
          {"default": "fBlank", "even": "fBlank", "first": "fFolio"})
BACK = ({"default": "hBack", "even": "hEven", "first": "hBlank"},
        {"default": "fBlank", "even": "fBlank", "first": "fFolio"})


class PrintDoc:
    def __init__(self, layout: Layout, settings: dict):
        self.l, self.s = layout, settings
        self.body: list[str] = []
        self.n_bm = 0

    def bookmark(self) -> tuple[str, str]:
        self.n_bm += 1
        name = f"_Ref{self.n_bm:06d}"
        return name, f'<w:bookmarkStart w:id="{self.n_bm}" w:name="{name}"/><w:bookmarkEnd w:id="{self.n_bm}"/>'

    def end_section(self, sect: str):
        """A section ends in the pPr of a paragraph: an empty one, kept a point high so it never adds a page."""
        self.body.append('<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/>'
                         f'<w:rPr><w:sz w:val="2"/></w:rPr>{sect}</w:pPr></w:p>')

    def headers(self, book_title: str) -> dict[str, str]:
        tw, mid = self.l.text_w, self.l.text_w // 2
        tabs = f'<w:tabs><w:tab w:val="center" w:pos="{mid}"/><w:tab w:val="right" w:pos="{tw}"/></w:tabs>'
        small = "<w:smallCaps/><w:spacing w:val=\"10\"/>"

        def hdr(content: str, tag: str = "hdr") -> str:
            return f'{HDR}<w:{tag} {NS}>{content}</w:{tag}>'
        return {
            "hBlank": hdr(para("", "Header")),
            "hEven": hdr(para(field("PAGE", "2") + TAB + run(book_title, small), "Header", tabs)),
            "hOdd": hdr(para(TAB + field('STYLEREF "Heading 2"', "Sermon", small) + TAB + field("PAGE", "3"), "Header", tabs)),
            "hBack": hdr(para(TAB + field('STYLEREF "Heading 1"', "Index", small) + TAB + field("PAGE", "3"), "Header", tabs)),
            "fBlank": hdr(para("", "Footer"), "ftr"),
            "fFolio": hdr(para(field("PAGE", "1"), "Footer", '<w:jc w:val="center"/>'), "ftr"),
        }

    def save(self, path: Path, book_title: str, update_on_open: bool) -> int:
        doc = f'{HDR}<w:document {NS}><w:body>' + "".join(self.body) + "</w:body></w:document>"
        rels = "".join(f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                       f'{"header" if f.startswith("header") else "footer"}" Target="{f}"/>' for rid, f in PARTS.items())
        ct = "".join(f'<Override PartName="/word/{f}" ContentType="application/vnd.openxmlformats-officedocument.'
                     f'wordprocessingml.{"header" if f.startswith("header") else "footer"}+xml"/>' for f in PARTS.values())
        settings = (f'{HDR}<w:settings {NS}><w:mirrorMargins/><w:defaultTabStop w:val="360"/><w:autoHyphenation/>'
                    '<w:consecutiveHyphenLimit w:val="2"/><w:evenAndOddHeaders/>'
                    + ('<w:updateFields w:val="true"/>' if update_on_open else "")
                    + '<w:compat><w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" '
                    'w:val="15"/></w:compat></w:settings>')
        files = {
            "[Content_Types].xml": HDR + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
            + ct + "</Types>",
            "_rels/.rels": HDR + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
            "word/_rels/document.xml.rels": HDR + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdS" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="rIdT" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/>'
            + rels + "</Relationships>",
            "word/styles.xml": styles(self.s, self.l),
            "word/settings.xml": settings,
            "word/document.xml": doc,
        }
        files.update({f"word/{f}": x for f, x in ((PARTS[k], v) for k, v in self.headers(book_title).items())})
        data = _zip({k: v.encode("utf-8") for k, v in files.items()})
        Path(path).write_bytes(data)
        return len(data)


def styles(ps: dict, l: Layout) -> str:
    font, size = ps["font"], float(ps["size"])
    hp = round(size * 2)                     # half-points
    lead = round(size * 1.3 * 20)            # exact leading, twips

    def st(sid, name, ppr="", rpr="", based="Normal", nxt="", extra=""):
        return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/>'
                + (f'<w:basedOn w:val="{based}"/>' if based else "") + (f'<w:next w:val="{nxt}"/>' if nxt else "")
                + f"{extra}<w:pPr>{ppr}</w:pPr><w:rPr>{rpr}</w:rPr></w:style>")
    right_leader = f'<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="{l.text_w}"/></w:tabs>'
    col_leader = f'<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="{l.col_w}"/></w:tabs>'
    return (f'{HDR}<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f'<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="{_esc(font)}" w:hAnsi="{_esc(font)}" w:cs="{_esc(font)}" '
            f'w:eastAsia="{_esc(font)}"/><w:sz w:val="{hp}"/><w:szCs w:val="{hp}"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault>'
            f'<w:pPrDefault><w:pPr><w:spacing w:after="0" w:line="{lead}" w:lineRule="exact"/></w:pPr></w:pPrDefault></w:docDefaults>'
            + st("Normal", "Normal", f'<w:widowControl/><w:ind w:firstLine="{round(0.2 * TW)}"/><w:jc w:val="both"/>',
                 based="", extra='<w:qFormat/>').replace('<w:style w:type="paragraph"', '<w:style w:type="paragraph" w:default="1"', 1)
            + st("FirstPara", "First Paragraph", '<w:ind w:firstLine="0"/>', nxt="Normal")
            + st("Scripture", "Scripture", f'<w:spacing w:before="120" w:after="120" w:line="{round(lead * 0.95)}" w:lineRule="exact"/>'
                 f'<w:ind w:left="{round(0.3 * TW)}" w:right="{round(0.3 * TW)}" w:firstLine="0"/>',
                 f'<w:sz w:val="{hp - 1}"/><w:szCs w:val="{hp - 1}"/>', nxt="FirstPara")
            + st("Heading1", "heading 1", '<w:keepNext/><w:spacing w:before="0" w:after="360" w:line="480" w:lineRule="exact"/>'
                 '<w:ind w:firstLine="0"/><w:jc w:val="center"/><w:outlineLvl w:val="0"/>',
                 '<w:smallCaps/><w:spacing w:val="20"/><w:sz w:val="36"/>', nxt="PartInfo", extra="<w:qFormat/>")
            + st("BioHead", "Biography Heading", '<w:keepNext/><w:spacing w:before="360" w:after="120"/><w:ind w:firstLine="0"/>'
                 '<w:jc w:val="center"/>', '<w:smallCaps/><w:spacing w:val="10"/>', nxt="FirstPara")
            + st("PartInfo", "Part Info", '<w:ind w:firstLine="0"/><w:jc w:val="center"/>', "<w:i/>")
            + st("Heading2", "heading 2", '<w:keepNext/><w:keepLines/><w:suppressAutoHyphens/>'
                 '<w:spacing w:before="1080" w:after="160" w:line="400" w:lineRule="exact"/>'
                 '<w:ind w:left="360" w:right="360" w:firstLine="0"/><w:jc w:val="center"/><w:outlineLvl w:val="1"/>',
                 '<w:sz w:val="30"/>', nxt="SermonInfo", extra="<w:qFormat/>")
            + st("SermonInfo", "Sermon Info", '<w:keepNext/><w:ind w:firstLine="0"/><w:jc w:val="center"/>',
                 f'<w:i/><w:sz w:val="{hp - 2}"/>', nxt="FirstPara")
            + st("FrontTitle", "Book Title", '<w:spacing w:before="2880" w:after="480" w:line="720" w:lineRule="exact"/>'
                 '<w:ind w:firstLine="0"/><w:jc w:val="center"/><w:suppressAutoHyphens/>', '<w:sz w:val="56"/>')
            + st("FrontAuthor", "Book Author", '<w:spacing w:after="120" w:line="360" w:lineRule="exact"/><w:ind w:firstLine="0"/>'
                 '<w:jc w:val="center"/>', '<w:smallCaps/><w:spacing w:val="20"/><w:sz w:val="28"/>')
            + st("FrontChurch", "Book Church", '<w:ind w:firstLine="0"/><w:jc w:val="center"/>', "<w:i/>")
            + st("FrontHead", "Front Heading", '<w:spacing w:before="720" w:after="480" w:line="480" w:lineRule="exact"/>'
                 '<w:ind w:firstLine="0"/><w:jc w:val="center"/>', '<w:smallCaps/><w:spacing w:val="20"/><w:sz w:val="36"/>')
            + st("Copyright", "Copyright", f'<w:spacing w:after="160" w:line="{round(lead * 0.85)}" w:lineRule="exact"/>'
                 '<w:ind w:firstLine="0"/><w:jc w:val="left"/>', f'<w:sz w:val="{hp - 3}"/><w:szCs w:val="{hp - 3}"/>')
            + st("TOC1", "toc 1", f'{right_leader}<w:keepNext/><w:spacing w:before="200" w:after="40"/><w:ind w:firstLine="0"/>'
                 '<w:jc w:val="left"/>', "<w:smallCaps/>", nxt="Normal")
            + st("TOC2", "toc 2", f'{right_leader}<w:ind w:left="360" w:right="480" w:hanging="0" w:firstLine="0"/><w:jc w:val="left"/>',
                 "", nxt="Normal")
            + st("IndexNote", "Index Note", '<w:spacing w:after="240"/><w:ind w:firstLine="0"/><w:jc w:val="center"/>',
                 f'<w:i/><w:sz w:val="{hp - 2}"/>')
            + st("IndexBook", "Index Book", '<w:keepNext/><w:spacing w:before="160" w:after="20"/><w:ind w:firstLine="0"/>'
                 '<w:jc w:val="left"/>', f'<w:b/><w:sz w:val="{hp - 2}"/>')
            + st("IndexEntry", "Index Entry", f'{col_leader}<w:suppressAutoHyphens/><w:spacing w:line="{round(lead * 0.85)}" '
                 'w:lineRule="exact"/><w:ind w:left="240" w:hanging="240"/><w:jc w:val="left"/>',
                 f'<w:sz w:val="{hp - 3}"/><w:szCs w:val="{hp - 3}"/>')
            + st("Header", "header", '<w:ind w:firstLine="0"/><w:jc w:val="left"/>', f'<w:sz w:val="{hp - 3}"/>')
            + st("Footer", "footer", '<w:ind w:firstLine="0"/><w:jc w:val="center"/>', f'<w:sz w:val="{hp - 3}"/>')
            + "</w:styles>")


# --- The book ----------------------------------------------------------------------------------------------------

def _fmt(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _span(a: date, b: date) -> str:
    if (a.year, a.month) == (b.year, b.month):
        return a.strftime("%B %Y")
    return f"{a.strftime('%B')} – {b.strftime('%B %Y')}" if a.year == b.year else f"{a.strftime('%B %Y')} – {b.strftime('%B %Y')}"


def _from_to(a: date, b: date) -> str:
    """In April 2020; from April to June 2020; from November 2019 to March 2020."""
    if (a.year, a.month) == (b.year, b.month):
        return f"in {a.strftime('%B %Y')}"
    return (f"from {a.strftime('%B')} to {b.strftime('%B %Y')}" if a.year == b.year
            else f"from {a.strftime('%B %Y')} to {b.strftime('%B %Y')}")


def words_per_page(l: Layout, size: float) -> float:
    lines = (l.h - l.top - l.bottom) / (size * 1.3 * 20)
    return lines * (l.text_w / 20) / (size * 0.5) / 5.9


def estimate_pages(built: list[dict], groups: dict, l: Layout, size: float) -> int:
    wpp = words_per_page(l, size)
    pages = 8 + (2 * len(groups) if len(groups) > 1 else 0)
    for b in built:
        words = sum(len(p["text"].split()) for p in b["paras"])
        pages += math.ceil(words / wpp + 0.3)
    return pages + 4 + math.ceil(len(built) / 6)


def inline(text: str) -> str:
    """Runs for a line of the biography: *italics* kept, printer's quotes."""
    return "".join(run(smart_quotes(part[1:-1]), "<w:i/>") if part.startswith("*") and part.endswith("*") and len(part) > 2
                   else run(smart_quotes(part)) for part in re.split(r"(\*[^*\n]+\*)", text) if part)


def biography_parts(md: str, pastor: str) -> tuple[str, list[tuple[str, str]]]:
    """biography.md -> (chapter title, [(kind, text)]) with kind "head" (## line) or "para". The first "# " line
    is the title; paragraphs are separated by blank lines."""
    title, out = f"About {pastor}" if pastor else "About the Preacher", []
    for block in re.split(r"\n\s*\n", md.strip()):
        block = " ".join(line.strip() for line in block.splitlines()).strip()
        if not block:
            continue
        if block.startswith("# "):
            title = block[2:].strip()
        elif block.startswith("## "):
            out.append(("head", block[3:].strip()))
        else:
            out.append(("para", block))
    return title, out


def compose(built: list[dict], groups: dict, settings: dict, layout: Layout, alias: dict, drop: set,
            tr_abbrev: str, bio: str = "") -> tuple[PrintDoc, dict]:
    s, ps = settings, settings["print"]
    doc, l = PrintDoc(layout, ps), layout
    stats = {"verses": set(), "quote_words": 0, "words": 0, "scripture_entries": 0, "subjects": 0}
    first, last = min(b["date"] for b in built), max(b["date"] for b in built)

    # front matter: title page, copyright page (at the foot of the page), contents
    doc.body.append(para(run(s["book_title"]), "FrontTitle"))
    doc.body.append(para(run(s["pastor"]), "FrontAuthor"))
    if s["church"]:
        doc.body.append(para(run(s["church"]), "FrontChurch"))
    doc.end_section(l.sect("oddPage", *BLANK, title_pg=False, fmt="lowerRoman"))
    year = ps.get("copyright_year") or str(last.year)
    copy = ps.get("copyright") or f"Copyright © {year} {s['pastor']}. All rights reserved."
    lines = [copy,
             (f"These sermons were preached at {s['church'] or 'church'} {_from_to(first, last)}. "
              "They are printed from the recordings, as they were preached: punctuation and paragraphs have been "
              "added, filler words removed, and plainly misheard words corrected."),
             ps.get("scripture_notice") or NOTICES.get(tr_abbrev, "")]
    if ps.get("isbn"):
        lines.append(f"ISBN {ps['isbn']}")
    for x in [x for x in lines if x]:
        doc.body.append(para(run(x), "Copyright"))
    doc.end_section(l.sect("nextPage", *BLANK, title_pg=False, fmt="lowerRoman", valign="bottom"))
    doc.body.append(para(run("Contents"), "FrontHead"))
    doc.body.append(para(field('TOC \\o "1-2" \\z', "Update the fields (F9) to fill in the contents."), "TOC2"))
    doc.end_section(l.sect("oddPage", *BLANK, title_pg=False, fmt="lowerRoman"))

    # the biography (biography.md), as the first chapter
    numbered = False
    if bio.strip():
        title, blocks = biography_parts(bio, s["pastor"])
        doc.body.append(para(run(smart_quotes(title)), "Heading1"))
        style = "FirstPara"
        for kind, text in blocks:
            if kind == "head":
                doc.body.append(para(inline(text), "BioHead"))
                style = "FirstPara"
            else:
                doc.body.append(para(inline(text), style))
                style = ""
        doc.end_section(l.sect("oddPage", *BACK, page_start=1))
        numbered = True

    # sermons, a part-title page per series (when there is more than one)
    scripture: dict[Key, list] = defaultdict(list)   # key -> [(order, start bm, end bm or None)]
    ranges: list[tuple[str, str]] = []
    parts = len(groups) > 1
    order = 0
    for name, lst in groups.items():
        if parts:
            doc.body.append(para(run(name), "Heading1"))
            doc.body.append(para(run(_span(lst[0]["date"], lst[-1]["date"])), "PartInfo"))
            doc.end_section(l.sect("oddPage", *BLANK, page_start=None if numbered else 1, valign="center"))
            numbered = True
        for i, b in enumerate(lst):
            start, bm_start = doc.bookmark()
            mains = [k for k in (key_of(p) for p in b["passages"]) if k]
            seen = set(mains)
            for k in mains:
                scripture[k].append((order, start, None))
            doc.body.append(para(bm_start + run(smart_quotes(b["title"])), "Heading2"))
            info = "; ".join(b["passages"]).replace("-", "–")
            when = " · ".join(x for x in [b.get("service") if b.get("service") not in ("", "Other") else "", _fmt(b["date"])] if x)
            if b["speaker"] and b["speaker"] != s["pastor"]:
                when = f"{b['speaker']} · {when}"
            info_lines = [x for x in [info, when] if x]
            for n_line, x in enumerate(info_lines):
                last_line = n_line == len(info_lines) - 1
                doc.body.append(para(run(x), "SermonInfo", '<w:spacing w:after="360"/>' if last_line else ""))
            style = "FirstPara"
            paras_ = [p for p in b["paras"] if p["type"] == "quote" or re.search(r"\w", p["text"])]
            for j, p in enumerate(paras_):
                text = smart_quotes(p["text"])
                ks = [key_of(p["ref"])] if p["type"] == "quote" else refs_in(p["text"])
                marks = ""
                for k in ks:
                    if not k or k in seen or any(within(k, m) for m in mains):
                        continue
                    seen.add(k)
                    nm, bm = doc.bookmark()
                    marks += bm
                    scripture[k].append((order, nm, None))
                end_mark = ""
                if j == len(paras_) - 1:
                    end, end_mark = doc.bookmark()
                    ranges.append((start, end))
                    for k in mains:
                        scripture[k] = [(o, a, end if a == start else e) for o, a, e in scripture[k]]
                stats["words"] += len(text.split())
                if p["type"] == "quote":
                    stats["quote_words"] += len(text.split())
                    r = bible.parse_ref(p["ref"])
                    if r:
                        stats["verses"].update((r[0], r[1], v) for v in range(r[2], min(r[3], r[2] + 200) + 1))
                    doc.body.append(para(marks + run(text) + run(f" ({p['ref'].replace('-', '–')})", "<w:i/>")
                                         + end_mark, "Scripture"))
                    style = "FirstPara"
                else:
                    rpr = "<w:i/>" if p["text"] == GAP_NOTE else ""
                    doc.body.append(para(marks + run(text, rpr) + end_mark, style))
                    style = ""
            if not paras_:
                ranges.append((start, start))
            # a right-hand page for the first sermon of a series (after its part-title page) and of the book
            recto = (parts and i == 0) or order == 0
            doc.end_section(l.sect("oddPage" if recto else "nextPage", *SERMON,
                                   page_start=None if numbered else 1))
            numbered = True
            order += 1

    # Index of Scripture
    doc.body.append(para(run("Index of Scripture"), "Heading1"))
    doc.body.append(para(run("Page numbers in bold are sermons on the passage."), "IndexNote"))
    doc.end_section(l.sect("oddPage", *BACK))
    book_now = None
    for k in sorted(scripture):
        if k[0] != book_now:
            book_now = k[0]
            doc.body.append(para(run(bible.BOOKS[k[0]]), "IndexBook"))
        refs = []
        for _, a, e in sorted(scripture[k]):
            if e:
                refs.append(field(f"PAGEREF {a}", "1", "<w:b/>") + run("–", "<w:b/>") + field(f"PAGEREF {e}", "2", "<w:b/>"))
            else:
                refs.append(field(f"PAGEREF {a}", "1"))
        doc.body.append(para(run(label(k)) + LEADER + run(", ").join(refs), "IndexEntry"))
        stats["scripture_entries"] += 1
    doc.end_section(l.sect("continuous", *BACK, title_pg=False, cols=2))

    # Index of subjects
    subj = subjects(built, alias, drop)
    stats["subjects"] = len(subj)
    doc.body.append(para(run("Index of Subjects"), "Heading1"))
    doc.end_section(l.sect("oddPage", *BACK))
    for name in sorted(subj, key=_sort_name):
        refs = [field(f"PAGEREF {ranges[n][0]}", "1") + run("–") + field(f"PAGEREF {ranges[n][1]}", "2") for n in subj[name]]
        doc.body.append(para(run(smart_quotes(name)) + LEADER + run(", ").join(refs), "IndexEntry"))
    doc.body.append(l.sect("continuous", *BACK, title_pg=False, cols=2))   # the last section's sectPr is the body's
    return doc, stats


# --- Word: update the fields, count the pages, export the PDF -----------------------------------------------------

_PS = r"""
param([string]$src, [string]$docx, [string]$pdf, [string]$font)
$ErrorActionPreference = 'Stop'
$w = New-Object -ComObject Word.Application
$w.Visible = $false
$w.DisplayAlerts = 0
try {
  $d = $w.Documents.Open($src, $false, $false, $false)
  foreach ($t in $d.TablesOfContents) { $t.Update() }
  [void]$d.Fields.Update()
  foreach ($t in $d.TablesOfContents) { $t.UpdatePageNumbers(); $t.Range.Font.Name = $font }
  $d.Repaginate()
  $pages = $d.ComputeStatistics(2)
  $d.SaveAs2($docx, 16)
  # PDF for print, every font embedded (PDF/A), no bookmarks or links
  $d.ExportAsFixedFormat($pdf, 17, $false, 0, 0, 1, 1, 0, $true, $true, 0, $true, $true, $true)
  $d.Close($false)
  Write-Output "PAGES $pages"
} finally { $w.Quit() }
"""


def word_available() -> bool:
    if not shutil.which("powershell"):
        return False
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "try { $w = New-Object -ComObject Word.Application; $w.Quit(); 'yes' } catch { 'no' }"],
                           capture_output=True, text=True, timeout=120)
        return r.stdout.strip() == "yes"
    except (OSError, subprocess.TimeoutExpired):
        return False


def pdf_pages(pdf: Path) -> int:
    data = pdf.read_bytes()
    counts = [int(x) for x in re.findall(rb"/Type\s*/Pages\b[^>]*?/Count\s+(\d+)", data)]
    counts += [int(x) for x in re.findall(rb"/Count\s+(\d+)[^>]*?/Type\s*/Pages\b", data)]
    return max(counts, default=0)


def finish_in_word(src: Path, docx: Path, pdf: Path, font: str) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "finish.ps1"
        script.write_text(_PS, encoding="utf-8-sig")
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                            str(src), str(docx), str(pdf), font], capture_output=True, text=True, timeout=1800)
    m = re.search(r"PAGES (\d+)", r.stdout)
    if r.returncode or not m:
        raise SystemExit(f"Word couldn't finish the book:\n{(r.stderr or r.stdout).strip()[-1500:]}")
    return max(int(m.group(1)), pdf_pages(pdf))


# --- The step ----------------------------------------------------------------------------------------------------

def build_print(project: Project, collected: dict, use_word: bool = True, sample: int = 0, log=print) -> Path | None:
    s = project.settings
    ps = s["print"]
    built, groups = collected["built"], collected["groups"]
    if sample:
        keep = {b["id"] for b in built[:sample]}
        groups = {k: [b for b in v if b["id"] in keep] for k, v in groups.items()}
        groups = {k: v for k, v in groups.items() if v}
        built = [b for v in groups.values() for b in v]
    else:
        built = [b for v in groups.values() for b in v]   # book order: series, then date
    alias, drop = topic_rules(project)
    tr = project.translation()
    bio_file = project.root / "biography.md"
    bio = bio_file.read_text(encoding="utf-8") if bio_file.exists() else ""
    name = re.sub(r'[<>:"/\\|?*]+', "", s["book_title"]).strip() or "Sermons"
    docx, pdf = project.path("output", f"{name} (print).docx"), project.path("output", f"{name} (print).pdf")
    word = use_word and word_available()

    pages = estimate_pages(built, groups, Layout(ps["trim"], 300), float(ps["size"]))
    for attempt in range(3):
        layout = Layout(ps["trim"], pages)
        doc, stats = compose(built, groups, s, layout, alias, drop, tr.abbrev, bio)
        if not word:
            doc.save(docx, s["book_title"], update_on_open=True)
            break
        tmp = project.path("output", f"~{name} (print, fields not updated).docx")
        doc.save(tmp, s["book_title"], update_on_open=False)
        log(f"Laying out {len(built)} sermons in Word (inside margin {layout.inside_in:.3g} in. for about {pages} pages)...")
        actual = finish_in_word(tmp, docx, pdf, ps["font"])
        tmp.unlink(missing_ok=True)
        if kdp_inside(actual) <= kdp_inside(pages):
            pages = actual
            break
        log(f"  {actual} pages need a wider inside margin for KDP; laying out again")
        pages = actual

    w, h = TRIMS[ps["trim"]]
    log(f"{docx.name}: {len(built)} sermons in {len(groups)} series, {w:g} x {h:g} in., "
        f"inside margin {layout.inside_in:.3g} in., {stats['scripture_entries']} Scripture index entries, "
        f"{stats['subjects']} subjects")
    if word:
        log(f"  {pages} pages; PDF for KDP: {pdf}")
        if pages > KDP_MAX_PAGES:
            log(f"  KDP prints at most {KDP_MAX_PAGES} pages in a paperback: split the book, or choose a larger trim")
    else:
        log("  Word isn't available here, so the page numbers aren't filled in yet. Open the file in Word and answer "
            "Yes to updating its fields, then save it as PDF (File > Save As > PDF, Options: \"PDF/A compliant\").")
    log(f"  Opening chapter: {bio_file.name}" if bio else
        "  No biography.md in the book's folder, so no opening chapter: run sermonbook bio --draft for a draft to edit")
    verses, limit = len(stats["verses"]), VERSE_LIMIT.get(tr.abbrev)
    share = stats["quote_words"] / max(1, stats["words"])
    if limit:
        log(f"  {tr.abbrev}: {verses} verses quoted, {share:.0%} of the text. Without written permission the publisher "
            f"allows up to {limit} verses (and not 25% of the work); check its current terms.")
        if verses > limit or share >= 0.25:
            log(f"  ** Over the {tr.abbrev} publisher's limit: ask for permission before printing. **")
    return docx
