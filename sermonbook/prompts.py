"""The three prompts. With the KJV and the default schedule they are exactly the prompts of the original pilot."""
from __future__ import annotations

from .bible import BOOKS, Translation

PRE_SYSTEM = """You read automatic transcripts of church services (captions or speech-to-text, so expect errors) and describe them for a sermon-notes project.

Report:
- service_type: "sermon" for an ordinary preaching service by the church's pastor. Otherwise "guest_or_missionary" (a visiting preacher or missionary presentation), "funeral_or_memorial", "wedding", "ordination_or_special_event", "interview", "q_and_a", or "other" (no real sermon, e.g. a program or business meeting).
- sermon_start: the first 10-15 words of the sermon itself, copied EXACTLY as they appear in the transcript. The sermon usually begins after the songs, announcements and offering, often with the Scripture reading ("turn with me to..."). If you cannot tell, use the first words of the transcript.
- sermon_end: the last 10-15 words of the sermon, copied EXACTLY, before the closing invitation hymn or closing announcements. If unclear, use the last words of the transcript.
- main_passages: the passage(s) the sermon expounds as its main text (not passing references); usually one. Give book, chapter, and verse range.
- sermon_title: the sermon's title if the preacher announces one ("my message this morning is titled ..."), in title case; otherwise a short title (2-6 words) drawn from his own key phrase or main point. Do not just repeat the date or the service name."""

SERVICE_TYPES = ["sermon", "guest_or_missionary", "funeral_or_memorial", "wedding", "ordination_or_special_event",
                 "interview", "q_and_a", "other"]


def pre_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "service_type": {"type": "string", "enum": SERVICE_TYPES},
            "sermon_start": {"type": "string"},
            "sermon_end": {"type": "string"},
            "sermon_title": {"type": "string"},
            "main_passages": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "book": {"type": "string", "enum": BOOKS},
                        "chapter": {"type": "integer"},
                        "verse_start": {"type": "integer"},
                        "verse_end": {"type": "integer"},
                    },
                    "required": ["book", "chapter", "verse_start", "verse_end"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["service_type", "sermon_start", "sermon_end", "sermon_title", "main_passages"],
        "additionalProperties": False,
    }


def pre_user(item: dict, text: str, home_church: str) -> str:
    church = item.get("church") or ""
    return (f"Title: {item['title']}\nDate: {item.get('date', '')}\n"
            + (f"Church: {church}\n" if church and church != home_church else "")
            + f"\nTranscript:\n{text}")


def edit_system(tr: Translation) -> str:
    kjv = tr.abbrev == "KJV"
    pronouns = (f"Do not capitalize pronouns for God (he, him, his), as in the {tr.name}."
                if tr.lowercase_deity_pronouns else f"Capitalize pronouns for God (He, Him, His), as in the {tr.name}.")
    example = '"I will never leave thee, nor forsake thee."' if kjv else '"I will never leave you nor forsake you."'
    wording = "modernize the King James wording" if kjv else f"change the wording of the {tr.name}"
    return f"""You edit one part of a sermon transcript for a book of a pastor's sermons. The transcript comes from speech recognition. It may be punctuated, or it may have no punctuation or capitals at all, in places or throughout ("and god said surely i will go with you and i will give you rest in the new testament jesus says").

Keep every word he said, in the order he said it. Do only this:

1. Punctuation and capitals throughout: sentence breaks, commas, question marks, quotation marks for what someone says, and capitals for "I", God, Lord, Jesus, Christ, the Holy Spirit, names, places and books of the Bible. {pronouns} Scripture he reads or quotes is punctuated and capitalized too, the way the {tr.name} punctuates it, even where the transcript has none.
2. Paragraphs: put a blank line between paragraphs. Start a new one where he moves to a new point, story or application; aim for about 400 to 1,200 characters each.
3. Scripture he quotes or reads: put it in its own paragraph, inside quotation marks, wrapped in a tag that gives the reference:
<q ref="Hebrews 13:5">{example}</q>
   Use one tag for one continuous quotation; a reading of several verses is one tag with a range (ref="Revelation 21:3-5"). The words he says around it stay outside the tag, in the paragraphs before and after ("In the New Testament, Jesus says to us," / the quotation / "because I'm with you."). Tag only words that are really Scripture, quoted or read closely, and only with a reference you are sure of. A retelling in his own words is not a quotation: leave it untagged.
4. Spoken references become written references: "Luke chapter one, verse fifty-seven" -> "Luke 1:57"; "first Corinthians three sixteen" -> "1 Corinthians 3:16".
5. Plain speech-recognition errors: a misheard word that makes no sense where it stands ("you can have fraternal life" -> "eternal life"; reading Romans 11:16, "the Lamb is also holy" -> "the lump is also holy"). Drop "um" and "uh" and a word doubled by a stumble ("the the").

Never reword, shorten, summarize, explain, add words, {wording}, or correct his grammar. Never finish a verse he quotes only in part, and never put in Scripture he did not say. Output only the edited text: no notes, no headings."""


def edit_user(title: str, passages: list[str], piece: str, before: str) -> str:
    return (f"Sermon: {title}\nMain passage: " + ("; ".join(passages) or "unknown")
            + (f"\n\nThe part before this one ended (context only, do not output it):\n…{before}" if before else "")
            + f"\n\nPart to edit:\n{piece}")


def _schedule(services: list[str]) -> str:
    names = [s[0] + s[1:].lower() if " " in s else s for s in services]  # "Sunday Morning" -> "Sunday morning"
    if not names:
        return ""
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"; the church meets {joined}"


def meta_system(services: list[str]) -> str:
    return f"""You read a sermon transcript (from speech recognition) for a Logos Bible Software book of a pastor's sermons and give its metadata.
title: the sermon's title. Use the title he announces, if he does; otherwise the given title if it is a real title; otherwise a short title (2 to 6 words) from the sermon's main point. Title case.
series: the series it belongs to, if he names one or the given title shows it (e.g. "Luke", "The Fruit of the Spirit"); else empty.
speaker: the preacher's full name if he is introduced by name or names himself; else empty.
topics: 2 to 4 subjects for a topical index, as standard short headings ("Prayer", "Assurance of salvation", "Second Coming", "Christmas"), not phrases from the sermon.
service: the service it was preached in. Use the day given, the title ("AM", "PM", "Evening") and what he says ("this morning", "tonight"){_schedule(services)}. "Other" for anything else (a funeral, a revival meeting on a weeknight, a special service).
occasions: the special occasions it was preached for, if any, from the list; most sermons have none. Only when the service is for that occasion or he makes it a theme (a Christmas sermon, a sermon before the Lord's Supper), not a passing mention."""


def meta_schema(services: list[str], occasions: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "title": {"type": "string"},
            "series": {"type": "string"},
            "speaker": {"type": "string"},
            "topics": {"type": "array", "items": {"type": "string"}},
            "service": {"type": "string", "enum": list(services) + ["Other"]},
            "occasions": {"type": "array", "items": {"type": "string", "enum": list(occasions)}},
        },
        "required": ["title", "series", "speaker", "topics", "service", "occasions"],
    }


def meta_user(title: str, when: str, passages: list[str], church: str, text: str) -> str:
    return (f"Given title: {title}\n{when}\nMain passage: " + ("; ".join(passages) or "unknown")
            + f"\nChurch: {church}\n\nTranscript:\n{text}")
