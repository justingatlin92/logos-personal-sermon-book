# Sermon Book

Turn a church's sermon recordings into a **Logos Personal Book**. Each sermon becomes a clean, readable transcript, filed under its series, tied to its main passage and indexed by date, topic, speaker and occasion. When you study a passage in Logos, your own sermons on it show up in the Passage Guide.

It runs on your own computer. Whisper transcribes the audio locally. Claude (Anthropic's Haiku model) punctuates and paragraphs the text, using your own API key. Two checks make sure the sermon was not reworded:

- a **word check** compares every edited part with the transcript;
- a **quotation check** compares every Scripture quotation with the Bible text.

The tool then writes the `.docx` file that Logos's Personal Book Builder compiles. It can also write corrected caption files (SRT and WebVTT) for your videos or your Logos Sermons uploads.

The process was built for one church's archive of about 700 sermons. This tool is that process made general. It is free and open source (MIT).

> **Status: early.** It works end to end, in a window or on the command line. Windows users can download the program; Mac and Linux users install from source (below).

## What you need

- **Recordings.** Any of these:
  - a podcast feed (including a Logos Sermons feed);
  - a folder of audio files;
  - a folder of transcripts (`.txt`, `.docx`, `.srt` or `.vtt`);
  - a YouTube channel (read the caveat below first).
- **An Anthropic API key.** Get one at [console.anthropic.com](https://console.anthropic.com/), under API keys, and add a few dollars of credit.
  - In the pilot, 690 sermons cost **$13.24** in all, about 2 cents a sermon, including re-runs. Most of the work goes through Anthropic's Batch API, at half price.
  - You set a budget, and the tool stops before spending passes it.
- **Nothing else for Whisper.** It is downloaded the first time it is needed (see [Whisper](#whisper)).
- **Logos Bible Software** with the Personal Book Builder (Tools → Personal Books).

## Install (Windows)

1. Download `SermonBook-…-windows.zip` from the latest [release](https://github.com/justingatlin92/logos-personal-sermon-book/releases/latest).
2. Right-click it, choose **Extract All…**, and put the folder wherever you like (Documents is fine). Run it from the extracted folder, not from inside the zip.
3. Open **Sermon Book.exe**. Pin it to Start or make a desktop shortcut if you like.

The program isn't code-signed: signing costs money every year, and this is a free tool. The first time, Windows SmartScreen will say "Windows protected your PC". Click **More info → Run anyway**.

The folder also holds `sermonbook.exe`, the command line (see below). `sermonbook check` shows what the program can see: which keys are saved, the graphics card, Whisper, and the shared Bible service. It's handy when something isn't working.

To update, extract the new release in place of the old folder. Your books, keys and Whisper downloads are kept elsewhere and stay where they are.

### From source (Windows, Mac, Linux)

1. Install Python 3.11 or newer from [python.org](https://www.python.org/downloads/). On Windows, keep "tcl/tk and IDLE" ticked; the window needs it.
2. In a terminal:

   ```
   git clone https://github.com/justingatlin92/logos-personal-sermon-book
   cd logos-personal-sermon-book
   py -m venv .venv
   .venv\Scripts\pip install -e .
   ```

3. Start it with `.venv\Scripts\sermon-book`. On Mac and Linux, use `python3 -m venv .venv`, then `.venv/bin/pip install -e .`, then `.venv/bin/sermon-book`.

To build the Windows program yourself: `.venv\Scripts\pip install pyinstaller`, then `.venv\Scripts\pyinstaller packaging\sermon-book.spec`. It lands in `dist\Sermon Book`.

## Quick start

1. **New book…**: choose an empty folder for the book.
2. **Book** tab: the title, church and pastor, the Bible translation, the church's regular services and a budget. **Only recordings from** limits the book to a date range, which is handy for trying one year first.
3. **Recordings** tab: add your podcast feed, a folder of audio or transcripts, or a YouTube channel.
4. **API keys** tab: paste your Anthropic key and press Save. **Get a key** opens the page that makes one.
5. **Run** tab, **Step 1**: finds the recordings, transcribes them with Whisper on your computer, and finds where each sermon starts and ends. The first time, Whisper downloads itself.
6. **Review** tab: check which recordings go in the book. Double-click a row to put it in or leave it out. Add a guest speaker's name, your own title, extra tags, or note a recording that lost the start or end of the sermon.
7. **Run** tab, **Step 3**: shows the cost, then edits the sermons, builds the book and writes caption files. **Open the book folder** shows the result.

**Stop** is always safe. Everything done so far is kept, and pressing the same step again carries on where it stopped.

## The book

The book is written to `output\<title>.docx`, next to two companion files:

- `preview.md`: the same text, easy to read through;
- `report.md`: every part left as transcribed and every quotation, checked or not, so you can spot-check before compiling.

Then, in Logos:

1. Tools → **Personal Books** → **Add book**.
2. Give it a title, set the type to **Monograph**, and add the `.docx` file.
3. Click **Build book**.

After that, sermons on a passage appear in the Passage Guide, and the book has indexes by date, passage, topic, tag, speaker and venue.

## Command line

Everything the window does can also be run from a terminal:

```
sermonbook init D:\SermonBook --church "First Baptist Church" --pastor "John Smith" --title "Sermons of John Smith"
cd D:\SermonBook
sermonbook add feed https://example.org/sermons/feed
sermonbook key anthropic
sermonbook run --budget 10
```

- `key` asks you to paste the key. It is kept in Windows Credential Manager (on a Mac, the Keychain), never in the book folder. You can also set the `ANTHROPIC_API_KEY` environment variable instead.
- `run` does every step and picks up where it stopped if you interrupt it.

## The steps

You can run each step on its own:

| Command | What it does | Paid? |
| --- | --- | --- |
| `scan` | finds recordings in every source (sermons.json) | no |
| `transcribe` | Whisper on each recording, keeping timestamps (or fetches captions) | no |
| `prepass` | finds where the sermon starts and ends in the service, its main passage, its title, and whether it is a sermon at all | yes, about $0.001 a sermon |
| `review` | writes **review.csv**: what goes in the book | no |
| `edit` | punctuates and paragraphs each sermon, with the checks, and gets its metadata | yes |
| `bio` | print book: notes on the preacher's life and the church (`biography-notes.md`); `--draft` writes a biography to edit | yes, about $0.001 a sermon |
| `build` | writes the books chosen in settings.json (`books`): the Logos .docx and preview, the print book, or both; and the report | no |
| `print` | writes the print book only (`build --print`) | no |
| `captions` | writes `captions\<id>.srt` and `.vtt` | no |
| `status` | how far along the book is | no |
| `cleanup` | lists, then with `--yes` removes, the Whisper downloads and the book's downloaded audio | no |

The paid steps take `--estimate` to show the cost without spending anything. They also take:

- `--budget N`: the default is the `budget` in settings.json, $5;
- `--direct`: send every request now, at full price;
- `--batch`: half price, and the results can take a few hours.

Without either flag, 20 requests or fewer go out directly and larger runs go to the Batch API.

### review.csv

After the pre-pass, open `review.csv` in Excel. It has one row per recording.

- **include**: `yes` or `no`. It starts as `yes` for an ordinary sermon by the pastor. Guest speakers, funerals, weddings, programs and duplicates start as `no`. A duplicate is the same date and passage from two sources; the better transcript is kept.
- **title**: leave it blank for the automatic title, or type your own.
- **speaker**: leave it blank for the pastor, or type a guest's name.
- **tags**: extra tags, separated by semicolons, for example `Funeral` or `Revival`.
- **gap**: `start` or `end`, when the recording lost the beginning or end of the sermon. The book then notes it.

Save the file and run `edit` and `build` again. Your changes are kept when new recordings are added.

### Settings (settings.json)

- `book_title`, `church`, `pastor`.
- `services`: the church's regular services, for example `["Sunday Morning", "Sunday Evening", "Wednesday Evening"]`. Every sermon gets one of these, or "Other", as a tag.
- `occasions`: the occasion tags the model may choose from, such as Christmas, Easter or Communion.
- `timezone`: for YouTube upload times.
- `min_minutes`: shorter recordings are skipped.
- `translation`: see below.
- `whisper`: see below.
- `print`: see [A printed book](#a-printed-book).
- `budget`.
- `books`: what `build` writes: `["logos"]` (the default), `["print"]` or both. See [A printed book](#a-printed-book).

### Series (optional series.txt)

The model reads the series from what the preacher says. To set series by date instead, put a `series.txt` in the book folder:

```
rule: Luke | 2019-01-06 | 2020-03-15 | Luke | service=Sunday Morning
rule: The Fruit of the Spirit | 2025-01-05 | 2025-04-27 | * | title~fruit
alias: Gospel of Luke => Luke
```

Each `rule` line gives, separated by `|`:

1. the series name;
2. the first date;
3. the last date;
4. the books of the sermon's main passage: a list, `OT` for any Old Testament book, or `*` for any book;
5. conditions, separated by `; `. A condition is `service`, `day`, `title` or `heard` (the series the model heard), followed by `=` for an exact match or `~` for a pattern. A leading `!` turns the condition around.

An `alias` line merges names the model hears differently. A series with only one sermon in the book is filed under "Other sermons".

## Translations

The edit punctuates Scripture the way your translation does, and the quotation check compares quotations with it.

- **KJV**: built in.
- **ESV, NASB (1995), NIV, NLT**: no key needed. Verses come through a free shared service that holds the project's keys, so nobody's key is in the app. The service has limits: a few hundred chapters per computer per day, and a monthly total for the NASB, NIV and NLT shared by everyone. When a limit is reached, the quotations it couldn't check stay in the text and are marked "?" in the build report. Build again later, at no cost, and only those are checked.
- **Your own key**, if you'd rather not depend on the shared service:
  - ESV: get a free key at [api.esv.org](https://api.esv.org/) (free for non-commercial use) and run `sermonbook key esv`.
  - NASB, NIV, NLT: get a key at [api.bible](https://api.bible/) and run `sermonbook key api.bible`.
  - Once a key is saved, it is used instead of the shared service.
- **Any other translation through API.Bible**: save your API.Bible key, then run `sermonbook bibles` to list the translations it can read. Set `"translation": "API.Bible"` and fill in `api_bible` in settings.json:
  - `bible_id`;
  - `abbrev`;
  - `name`;
  - `lowercase_deity_pronouns`: false for translations that capitalize He and Him for God.

Verses are fetched a chapter at a time, only to check quotations. They are never stored, and never written into the book: the book holds only what the preacher said. The book's folder keeps `quote-checks.json`, which holds only yes/no answers, so a later build doesn't ask again.

Scripture text for the check comes from the [ESV API](https://api.esv.org/) (Crossway) and [API.Bible](https://api.bible/).

## Whisper

There is nothing to install. Transcription uses [faster-whisper](https://github.com/SYSTRAN/faster-whisper) with the large-v3-turbo model. The first time the tool transcribes, it downloads what it needs, once, into `%LOCALAPPDATA%\sermon-book`. Every book uses the same copy.

- **With an NVIDIA graphics card:** the model (about 1.6 GB) and NVIDIA's CUDA libraries (about 1 GB to download, 2 GB unpacked). An hour of audio takes about 4 minutes on a GTX 1660, and less on newer cards. If the card won't work (an old driver, say), the tool switches to the CPU by itself.
- **Without one:** the model only. On the CPU, an hour of audio takes roughly as long as the recording, so a big archive is an overnight job.

To download ahead of time, run `sermonbook setup`. Audio is decoded with PyAV, so ffmpeg isn't needed.

**When the book is finished,** run `sermonbook cleanup` to see what the downloads take up, then `sermonbook cleanup --yes` to remove them, together with any audio the book downloaded. Transcripts and the book are kept. If you transcribe again later, Whisper is downloaded again.

**Settings** (`whisper` in settings.json):

- `device`: `auto`, `cuda` or `cpu`.
- `compute_type`: leave it blank for `int8_float16` on the card and `int8` on the CPU. `float16` is several times slower on consumer cards.
- `model`: another faster-whisper model name, such as `small.en` for a slow computer. Expect more misheard words.

**whisper.cpp instead:** on a Mac, [whisper.cpp](https://github.com/ggml-org/whisper.cpp) can use Apple's graphics. Install it (`brew install whisper-cpp`) and set `"engine": "whisper.cpp"`; its model is downloaded for you. To use a whisper.cpp you already have, also set `whisper.binary` (the path to `whisper-cli`) and `whisper.model` (a ggml model file).

## YouTube: faster, but a worse book

A YouTube channel can be used two ways:

- `sermonbook add youtube URL`: downloads the audio and runs Whisper on it. This is the default, and it is recommended.
- `sermonbook add youtube URL --captions`: uses YouTube's automatic captions. This is fast and needs no Whisper, but the text is much worse.

Automatic captions have no punctuation. They drop words, and they mishear more often than Whisper. In the pilot, captions needed about **6 corrections per 1,000 words**, against 0.6 to 2 for Whisper. The model fills a dropped word from memory, which the word check rightly rejects, so a captioned part often stays as transcribed. **Only 49 of 397 caption-based sermons passed the check in every part.**

Two passages from the pilot, each edited from captions and from Whisper:

**Isaiah 6:1-4.** From captions, the reading is unpunctuated and cut off mid-verse:

> "And the year that King Uzziah died he says, I saw the Lord sitting upon a throne high and lifted up and his train filled the temple above it stood the seraphims each one had six wings with twain he covered his face with twain he covered his feet and with twain he did fly and one cried unto another and said holy holy holy is the Lord of hosts the whole earth is full of his glory and the posts of the door moved at the

From Whisper:

> "In the year that King Uzziah died," he says, "I saw the Lord sitting upon a throne, high and lifted up, and his train filled the temple. Above it stood the seraphims: each one had six wings; with twain he covered his face, and with twain he covered his feet, and with twain he did fly. And one cried unto another, and said, Holy, holy, holy, is the Lord of hosts: the whole earth is full of his glory. And the posts of the door moved at the voice of him that cried, and the house was filled with smoke." **[Isaiah 6:1-4]**

**Revelation 19:4-7.** The captions lost the opening words and changed "and ye that fear him" into "and neither fear him":

> "sat down and worshiped God that sat on the throne, saying, Amen, hallelujah, and a voice came out of the throne, saying, Praise our God, all ye his servants, and neither fear him, both small and great, …"

From Whisper:

> "And the twenty-four elders and the four beasts sat down and worshipped God that sat on the throne, saying, Amen, Hallelujah. And a voice came out of the throne, saying, Praise our God, all ye his servants, and ye that fear him, both small and great. …" **[Revelation 19:4-7]**

Downloading from YouTube is also against YouTube's terms of service, and YouTube asks for a sign-in after a few dozen downloads. If you can, use your podcast feed or the original audio files instead. If you do use YouTube:

- the tool waits 20 seconds between downloads (`youtube.pause` in settings.json);
- it can use your browser's sign-in: `"youtube": {"cookies_from_browser": "firefox"}`. Signed in, YouTube sets a JavaScript puzzle before each download. Solving it needs a JavaScript runtime: one already on the computer ([Deno](https://deno.com), [Node.js](https://nodejs.org), Bun or QuickJS) is used, and otherwise the tool downloads Deno (about 40 MB) the first time, into the same folder as Whisper. `sermonbook cleanup` removes it with the rest.

## A printed book

The print book sets the same sermons for a paperback, laid out for Amazon KDP. To build it with every `build` (and `run`), set `"books": ["logos", "print"]` in settings.json; the default is the Logos book alone. Both books come from one pass over the sermons, so the quotations are checked once. `build --print` or `sermonbook print` builds only the print book, `build --logos --print` both, whatever the settings say. It has no Bible milestones, no Logos table and no links. Instead it has:

- a title page, a copyright page with the translation's Scripture notice, and a contents page;
- a part-title page for each series, and each sermon on a new page under its passage, service and date;
- running heads: the book's title on left-hand pages, the sermon's title on right-hand pages;
- two indexes by page number:
  - **Scripture**, in Bible order. It lists each sermon's passage, with its page range in bold, and every passage quoted or named elsewhere. A verse inside the sermon's own passage isn't listed again.
  - **Subjects**: the sermons' topics and occasions, each with its sermons' page ranges.

If Word is installed (Windows), the tool opens the book in Word to fill in the page numbers. It then saves `output\<title> (print).pdf` with its fonts embedded, ready to upload to KDP. KDP's least inside margin grows with the page count, so if the book comes out longer than estimated, it is laid out again with a wider margin. Without Word, open the `.docx`, answer Yes to updating its fields, and save it as PDF (Options: "PDF/A compliant", which embeds the fonts).

- `--sample 8` builds only the first 8 sermons, to try the layout quickly.
- `print` in settings.json:
  - `trim`: `5x8`, `5.25x8`, `5.5x8.5` or `6x9` (inches);
  - `font` and `size`. The font must allow embedding; Palatino Linotype, the default, comes with Windows;
  - `copyright`, `copyright_year`, `scripture_notice` and `isbn`, for the copyright page.
- **topics.txt** (optional) tightens the subject index. `alias: Assurance => Assurance of salvation` merges one topic into another, and `drop: Christian living` leaves a topic out.

### An opening chapter about the preacher

A printed book made as a gift can open with a short biography of the preacher and a history of the church, drawn from what the sermons say.

1. **Notes.** When `books` includes `print`, the pre-pass also asks, for each recording, what it says about the preacher's life and about the church. It goes in the same batch, for about as much again as the pre-pass, roughly a tenth of a cent a sermon. The pre-pass's own question is unchanged. For a book that already had its pre-pass, `sermonbook bio` asks for the notes on its own.
   - A guest preacher's life story is left out; what a guest says about the church is kept.
   - Introductions by someone else count.
2. **`sermonbook bio`** writes `output\biography-notes.md`: every fact under a heading (upbringing, family, coming to faith, call and training, work and ministry, the church's history, the church today). Each fact gives the sermon and date, and the words it came from.
   - ⚠ marks anything a family might not want printed: illness, addiction, divorce, money trouble, church conflict, other people's private matters.
3. **`sermonbook bio --draft`** also writes `output\biography-draft.md`: about 600 to 1,200 words, from the facts not marked ⚠. It is one call, costing well under a cent. It uses only the facts, and `[check]` marks a likely misheard name or date.
4. **Edit the draft**, using the notes, and save it as `biography.md` in the book's folder. The print book opens with it, on page 1 and in the contents.
   - Its first line, `# About …`, is the chapter's title.
   - `## ` lines are headings, and `*italics*` are kept.
   - The tool never writes `biography.md` itself, so your edits are never overwritten.

The build says how many verses of the translation the book quotes. The ESV, NIV, NLT and NASB may be quoted up to 500 verses without written permission, as long as they make up less than a quarter of the book. Check the publisher's current terms before you print.

## Captions

Because Whisper keeps timestamps, `sermonbook captions` can write caption files for each edited sermon.

- Inside the sermon, the captions use the edited text: punctuated, with corrected words and written-out references. Each word takes the time of the word it came from in the transcript.
- Outside the sermon (songs, announcements), the captions are the transcript as it is, so the file covers the whole recording.

You can upload the `.srt` or `.vtt` to YouTube (Subtitles → Upload file) or to your sermon host in place of its automatic captions.

If you already have caption files, put them in a folder and add it as a transcripts source. They are edited the same way, and their timings are kept.

## How the editing works

1. **Pre-pass.** The model reads the whole service. It says whether it is a sermon, and quotes the first and last words of the sermon. The transcript is cut there. It also gives the main passage and a title.
2. **Edit.** The sermon is edited in parts of about 7,000 characters. The model may only:
   - add punctuation, capitals and paragraphs;
   - tag Scripture quotations with their reference;
   - write spoken references as references ("Luke 1:57");
   - fix plainly misheard words and drop "um" and "uh".
   It may never reword, summarize or "fix" grammar.
3. **Word check.** Each edited part is compared with the transcript, word by word.
   - It fails if more than 8% of the words are dropped or new, or if a run of more than 15 words is dropped or more than 8 are added.
   - A failed part has its reworded stretches put back as transcribed. If it still fails, it is asked again, then in two halves.
   - Whatever still fails stays exactly as transcribed, and the report lists it.
4. **Quotation check.** A tagged quotation is set apart as Scripture, with its reference in bold, only if at least 60% of its words appear in the cited verses (one verse of slack each side). An unconfirmed tag is dropped, and the words stay in the text.
5. **Metadata.** Title, series, speaker, topics, service and occasions.
6. **Book.**
   - a Heading 1 per series;
   - a Heading 2 per sermon, starting with a Bible milestone (`[[@Bible:Luke 1:57-66]]`);
   - the "Sermon File Type" table Logos reads (Passages, Topics, Tags, Date, Speakers, Venues);
   - links to the video and audio;
   - the text.

**What is sent where:**

- Transcripts go to Anthropic's API for the pre-pass, the edit and the metadata.
- Bible references go to the ESV API or API.Bible, if you chose one.
- Nothing else leaves your computer.

## Files in a book folder

```
settings.json   sermons.json   review.csv   series.txt (optional)
transcripts\    Whisper or caption text, with timings
pre\  edits\  meta\    results of the paid steps (never paid for twice)
captions\       .srt and .vtt
output\         the .docx, preview.md, report.md
spend.json      every paid call and its cost
```

## Licence

MIT. See [LICENSE](LICENSE).
