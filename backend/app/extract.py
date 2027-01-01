"""Take the text out of one file. Runs as a program of its own: python -I extract.py <file name> < file

A file from outside is the oldest way into a server: a small zip that unpacks to a terabyte, a PDF that never ends. So
the worker starts this in a separate process without any keys, with a limit on memory and time, and believes nothing it
prints except text. Nothing of the app is imported here.

Prints JSON: {"pages": [[["h", "a heading"], ["p", "a paragraph"], ["row", "a line of a table"]], ...]} or {"problem": "..."}.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sys
import zipfile
from xml.etree import ElementTree as ET  # noqa: S405 - expat stops entity bombs, and the process has little memory

MEMORY, SECONDS = 400_000_000, 30
MOST_PAGES, MOST_CHARS, UNPACKED = 500, 2_000_000, 60_000_000
ROWS, PAGE = 50, 3000  # lines of a table, and characters of plain text, that make a page where a file has none
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
Block = tuple[str, str]
Page = list[Block]


class Problem(Exception):
    """Said to the person who uploaded the file."""


def tidy(s: str) -> str:
    return re.sub(r"[ \t\xa0]+", " ", s.replace("\x00", " ")).strip()


def paginate(blocks: list[Block]) -> list[Page]:
    pages: list[Page] = [[]]
    size = 0
    for kind, text in blocks:
        if size + len(text) > PAGE and pages[-1]:
            heading = pages[-1].pop() if pages[-1][-1][0] == "h" and len(pages[-1]) > 1 else None
            pages.append([heading] if heading else [])
            size = 0
        pages[-1].append((kind, text))
        size += len(text)
    return pages


def pdf(data: bytes) -> list[Page]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise Problem("this PDF is locked with a password; save it without one and try again")
    if len(reader.pages) > MOST_PAGES:
        raise Problem(f"this PDF has {len(reader.pages)} pages, and {MOST_PAGES} is the most; upload it in parts")
    out: list[Page] = []
    total = 0
    for p in reader.pages:
        text = p.extract_text() or ""
        total += len(text)
        if total > MOST_CHARS:
            raise Problem("this file holds too much text; upload it in parts")
        out.append(lines(text))
    if not any(out):
        raise Problem("there is no text in this PDF. It is probably a scan, which is a picture of text")
    return out


def lines(text: str) -> Page:
    """Paragraphs of a page of plain text. A short line on its own, without a full stop, is read as a heading."""
    out: Page = []
    for part in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        rows = [tidy(x) for x in part.split("\n") if tidy(x)]
        if not rows:
            continue
        if m := re.match(r"#{1,6}\s+(.+)", rows[0]):
            out.append(("h", m[1].strip("# ")))
            rows = rows[1:]
        elif re.match(r"(\d+(\.\d+)*[.)]?\s+)?[A-Z][^.!?:;,]{2,70}$", rows[0]) and len(rows) > 1:
            out.append(("h", rows[0]))
            rows = rows[1:]
        elif len(rows) == 1 and len(rows[0]) < 70 and not re.search(r"[.!?,;:]$", rows[0]):
            out.append(("h", rows[0]))
            rows = []
        if rows:
            out.append(("p", "\n".join(rows)))
    return out


def table(rows: list[list[str]], name: str = "") -> list[Page]:
    """Each line says its column names, because a piece of a table without them means nothing."""
    rows = [[tidy(c) for c in r] for r in rows if any(tidy(c) for c in r)]
    if not rows:
        return []
    head, body = rows[0], rows[1:]
    if not body:
        body, head = rows, []
    said = [
        "; ".join(f"{h}: {c}" if (h := head[i] if i < len(head) else "") else c for i, c in enumerate(r) if c)
        for r in body
    ]
    top: Page = [("h", name)] if name else []
    return [top + [("row", s) for s in said[i : i + ROWS]] for i in range(0, len(said), ROWS)]


def unzip(data: bytes) -> zipfile.ZipFile:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise Problem("this file is damaged") from None
    if sum(i.file_size for i in z.infolist()) > UNPACKED:
        raise Problem("this file is too large once it is unpacked")
    return z


def part(z: zipfile.ZipFile, name: str) -> ET.Element | None:
    try:
        with z.open(name) as f:
            raw = f.read(UNPACKED + 1)
    except KeyError:
        return None
    if len(raw) > UNPACKED:  # the list of contents can lie about sizes
        raise Problem("this file is too large once it is unpacked")
    return ET.fromstring(raw)  # noqa: S314 - see the top


def docx(data: bytes) -> list[Page]:
    root = part(unzip(data), "word/document.xml")
    if root is None or (body := root.find(f"{W}body")) is None:
        raise Problem("this is not a Word file")
    pages: list[Page] = [[]]
    broken = False
    for el in body:
        if el.tag == f"{W}tbl":
            rows = [
                [" ".join(t.text or "" for t in c.iter(f"{W}t")) for c in r.iter(f"{W}tc")]
                for r in el.iter(f"{W}tr")
            ]
            for p in table(rows):
                pages[-1] += p
            continue
        if el.tag != f"{W}p":
            continue
        style = el.find(f"{W}pPr/{W}pStyle")
        words = ""
        for x in el.iter():
            if x.tag == f"{W}t":
                words += x.text or ""
            elif x.tag == f"{W}tab":
                words += " "
            elif x.tag == f"{W}lastRenderedPageBreak" or (x.tag == f"{W}br" and x.get(f"{W}type") == "page"):
                broken = True
                if tidy(words):
                    pages[-1].append(("p", tidy(words)))
                if pages[-1]:
                    pages.append([])
                words = ""
        if text := tidy(words):
            name = (style.get(f"{W}val") or "") if style is not None else ""
            pages[-1].append(("h" if name.lower().startswith(("heading", "title")) else "p", text))
    pages = [p for p in pages if p]
    # Word writes down where its pages ended when it last showed them. Without that, pages are made by length.
    return pages if broken else paginate([b for p in pages for b in p])


def xlsx(data: bytes) -> list[Page]:
    z = unzip(data)
    book = part(z, "xl/workbook.xml")
    if book is None:
        raise Problem("this is not an Excel file")
    shared: list[str] = []
    if (s := part(z, "xl/sharedStrings.xml")) is not None:
        shared = ["".join(t.text or "" for t in si.iter(f"{X}t")) for si in s.iter(f"{X}si")]
    names = [x.get("name") or "" for x in book.iter(f"{X}sheet")]
    files = sorted(
        (n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
        key=lambda n: int(re.findall(r"\d+", n)[0]),
    )
    out: list[Page] = []
    for i, file in enumerate(files):
        sheet = part(z, file)
        rows = []
        for r in sheet.iter(f"{X}row") if sheet is not None else ():
            cells: list[str] = []
            for c in r.iter(f"{X}c"):
                col = 0
                for letter in re.match(r"[A-Z]*", c.get("r") or "")[0]:  # type: ignore[index]
                    col = col * 26 + ord(letter) - 64
                v, kind = c.find(f"{X}v"), c.get("t")
                text = (v.text or "") if v is not None else "".join(t.text or "" for t in c.iter(f"{X}t"))
                if kind == "s" and text.isdigit() and int(text) < len(shared):
                    text = shared[int(text)]
                cells += [""] * (min(col, 200) - 1 - len(cells))
                cells.append(text)
            rows.append(cells)
            if len(rows) > MOST_PAGES * ROWS:
                raise Problem("this table is too long; upload it in parts")
        out += table(rows, names[i] if i < len(names) else "")
    return out


def text_of(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    if b"\x00" in data[:4000]:
        raise Problem("this kind of file cannot be read. PDF, Word, Excel, CSV, Markdown and plain text can")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def read(name: str, data: bytes) -> list[Page]:
    end = name.lower().rsplit(".", 1)[-1]
    if data[:5] == b"%PDF-" or end == "pdf":
        pages = pdf(data)
    elif data[:4] == b"PK\x03\x04":
        pages = xlsx(data) if end in ("xlsx", "xlsm") else docx(data)
    elif end in ("csv", "tsv"):
        text = text_of(data)
        sep = (
            "\t"
            if end == "tsv" or "\t" in text[:500]
            else ";"
            if text[:500].count(";") > text[:500].count(",")
            else ","
        )
        pages = table(list(csv.reader(io.StringIO(text), delimiter=sep)))
    else:
        pages = paginate(lines(text_of(data)))
    if not any(t for p in pages for _, t in p):
        raise Problem("there is no text in this file")
    if len(pages) > MOST_PAGES or sum(len(t) for p in pages for _, t in p) > MOST_CHARS:
        raise Problem("this file holds too much text; upload it in parts")
    return pages


def main() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
        resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    except (ImportError, ValueError, OSError):
        pass
    try:
        out = {"pages": read(sys.argv[1], sys.stdin.buffer.read())}
    except Problem as e:
        out = {"problem": str(e)}
    except (Exception, MemoryError, RecursionError) as e:  # noqa: BLE001 - whatever a broken file does
        out = {"problem": f"this file could not be read ({type(e).__name__})"}
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()
