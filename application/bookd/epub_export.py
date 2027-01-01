"""A catalog book as an EPUB file, for readers to keep or share.

Only the chapters that open for the reader go in: the first 2, or all of them once the book is in
their library. When some are left out, a last page says how to read the rest. EPUB 3 with an EPUB 2
table of contents too, so older readers find the chapters.
"""

import io
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from html import escape
from uuid import NAMESPACE_URL, uuid5

from domain.bookd.chapter_format import segments
from domain.bookd.look import HIGHLIGHT_COLORS, INK_COLORS, TEXT_POINTS

_CSS = """body { font-family: serif; line-height: 1.5; margin: 0 5%; }
h1 { font-size: 1.4em; margin: 2em 0 1em; text-align: center; }
p { margin: 0 0 0.8em; text-indent: 0; }
p.verse { white-space: pre-line; margin-left: 2em; }
h2 { font-size: 1.2em; margin: 1.6em 0 0.8em; }
h3 { font-size: 1.05em; margin: 1.4em 0 0.6em; }
blockquote { margin: 0 0 0.8em 2em; }
ul, ol { margin: 0 0 0.8em; padding-left: 2em; }
li { margin: 0 0 0.3em; }
.center { text-align: center; }
p.break { text-align: center; margin: 1.2em 0; }
figure { margin: 1.2em 0; text-align: center; }
figure img { max-width: 100%; max-height: 90vh; }
figcaption, p.caption { font-size: 0.9em; font-style: italic; text-align: center; margin: 0.4em 0 0.8em; }
.end { margin-top: 3em; text-align: center; font-style: italic; }
"""
# Text colours that read on any page an e-book app gives the book, as they don't say if it's a light or
# a dark one: each has a contrast of 4.5 to 1 on white and on black. Black is left as the page's own.
_INKS = {
    "grey": "#757575",
    "brown": "#B55E1E",
    "red": "#DC3333",
    "green": "#2E8639",
    "teal": "#188191",
    "blue": "#3772DB",
    "purple": "#A24FCF",
}
_CSS += "".join(f".ink-{k} {{ color: {color}; }}\n" for k, color in _INKS.items())
# A highlight is light everywhere, so its words go dark, whatever the page's are.
_CSS += ".marked { color: #1B1B1B; }\n"
_CSS += "".join(f".highlight-{k} {{ background-color: {color}; }}\n" for k, color in HIGHLIGHT_COLORS.items())
_CSS += "".join(f".marked.ink-{k} {{ color: {color}; }}\n" for k, color in INK_COLORS.items())


def _xhtml(title: str, body: str, lang: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'xml:lang="{lang}" lang="{lang}">\n<head><meta charset="utf-8"/><title>{escape(title)}</title>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        f"<body>\n{body}\n</body>\n</html>\n"
    )


def _paragraph(text: str) -> str:
    # Line breaks inside a paragraph are verse.
    if "\n" in text:
        return f'<p class="verse">{"<br/>".join(escape(l) for l in text.split(chr(10)))}</p>'
    return f"<p>{escape(text)}</p>"


_TAGS = {"b": "strong", "i": "em", "u": "u", "s": "s"}
_BLOCK = {"heading": "h2", "subheading": "h3", "quote": "p", "bullet": "li", "number": "li"}
_WRAP = {"quote": "blockquote", "bullet": "ul", "number": "ol"}
# What the style sheet above sets these in, beside the text.
_EM = {"heading": 1.2, "subheading": 1.05, "image": 0.9}


def _inline(text: str, f: dict) -> str:
    out = []
    for piece, letters, style in segments(text, f):
        html = "<br/>".join(escape(l) for l in piece.split("\n"))
        for c in letters:
            html = f"<{_TAGS[c]}>{html}</{_TAGS[c]}>"
        names = ["marked"] if "highlight" in style else []
        names += [f"{k}-{style[k]}" for k in ("highlight", "ink") if k in style]
        attrs = f' class="{" ".join(names)}"' if names else ""
        if "size" in style:
            attrs += f' style="font-size: {style["size"] / TEXT_POINTS / _EM.get(f.get("kind"), 1):.3g}em"'
        out.append(f"<span{attrs}>{html}</span>" if attrs else html)
    return "".join(out)


# A picture's URL to its path in the EPUB, or None when it couldn't be fetched.
Picture = Callable[[str], str | None]
_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def _figure(text: str, f: dict, picture: Picture | None) -> str:
    src = (f.get("img") or {}).get("src")
    href = picture(src) if picture and src else None
    caption = _inline(text, f) if text else ""
    if not href:
        # The picture is missing; its caption still says what was there.
        return f'<p class="caption">{caption}</p>' if caption else ""
    img = f'<img src="{escape(href)}" alt="{escape(text)}"/>'
    return f"<figure>{img}<figcaption>{caption}</figcaption></figure>" if caption else f"<figure>{img}</figure>"


def _formatted(paragraphs: list[str], format: list, picture: Picture | None = None) -> str:
    """A chapter written in the studio with formatting (domain.bookd.chapter_format)."""
    out: list[str] = []
    open_tag: str | None = None
    for i, text in enumerate(paragraphs):
        f = (format[i] if i < len(format) else None) or {}
        kind = f.get("kind")
        wrap = _WRAP.get(kind)
        if wrap != open_tag:
            if open_tag:
                out.append(f"</{open_tag}>")
            if wrap:
                out.append(f"<{wrap}>")
            open_tag = wrap
        if kind == "break":
            out.append('<p class="break">* * *</p>')
            continue
        if kind == "image":
            out.append(_figure(text, f, picture))
            continue
        tag = _BLOCK.get(kind, "p")
        cls = ' class="center"' if f.get("center") else ""
        out.append(f"<{tag}{cls}>{_inline(text, f)}</{tag}>")
    if open_tag:
        out.append(f"</{open_tag}>")
    return "\n".join(out)


def _chapter_body(c: dict, picture: Picture | None = None) -> str:
    if c.get("format"):
        return _formatted(c["paragraphs"], c["format"], picture)
    return "\n".join(_paragraph(p) for p in c["paragraphs"])


def file_name(title: str) -> str:
    safe = "".join(c if c.isalnum() or c in " -_" else " " for c in title)
    return ("-".join(safe.split())[:80] or "book") + ".epub"


def build(
    book: dict,
    chapters: list[dict],
    *,
    locked_note: str | None = None,
    site: str = "bookd",
    image: Callable[[str], tuple[bytes, str] | None] | None = None,
) -> bytes:
    """`chapters`: [{idx, title, paragraphs, format?}] in order. `image` fetches an illustration's
    picture by URL as (bytes, content type); pictures it can't fetch are left out, their captions kept.
    Returns the EPUB's bytes."""
    lang = book.get("language") or "en"
    uid = f"urn:uuid:{uuid5(NAMESPACE_URL, f'/bookd/books/{book["slug"]}')}"
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    files: list[tuple[str, str, str]] = []  # (id, href, title)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        # The mimetype must come first and be stored uncompressed.
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)

        def put(name: str, data: str) -> None:
            z.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)

        put(
            "META-INF/container.xml",
            '<?xml version="1.0"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>\n",
        )
        put("OEBPS/style.css", _CSS)

        # Each picture goes in once, however many times the book shows it.
        pictures: dict[str, tuple[str, str] | None] = {}

        def picture(src: str) -> str | None:
            if src not in pictures:
                got = image(src) if image else None
                if got and got[1] in _EXT:
                    href = f"images/p{len(pictures) + 1}.{_EXT[got[1]]}"
                    # Pictures are compressed already.
                    z.writestr(f"OEBPS/{href}", got[0], compress_type=zipfile.ZIP_STORED)
                    pictures[src] = (href, got[1])
                else:
                    pictures[src] = None
            hit = pictures[src]
            return hit[0] if hit else None

        title_page = (
            f'<h1>{escape(book["title"])}</h1>\n<p style="text-align:center">{escape(book.get("author", ""))}</p>\n'
            f'<p class="end">From {escape(site)}. {escape(book.get("source_note") or "")}</p>'
        )
        put("OEBPS/title.xhtml", _xhtml(book["title"], title_page, lang))
        files.append(("title", "title.xhtml", book["title"]))

        for c in chapters:
            name = f"ch{c['idx'] + 1:03d}.xhtml"
            body = f"<h1>{escape(c['title'])}</h1>\n" + _chapter_body(c, picture)
            put(f"OEBPS/{name}", _xhtml(c["title"], body, lang))
            files.append((f"ch{c['idx'] + 1}", name, c["title"]))

        if locked_note:
            put("OEBPS/more.xhtml", _xhtml("The rest of the book", f'<p class="end">{escape(locked_note)}</p>', lang))
            files.append(("more", "more.xhtml", "The rest of the book"))

        nav_items = "\n".join(f'<li><a href="{h}">{escape(t)}</a></li>' for _, h, t in files)
        put(
            "OEBPS/nav.xhtml",
            _xhtml("Contents", f'<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>\n{nav_items}\n</ol></nav>', lang),
        )
        points = "\n".join(
            f'<navPoint id="n{i}" playOrder="{i}"><navLabel><text>{escape(t)}</text></navLabel>'
            f'<content src="{h}"/></navPoint>'
            for i, (_, h, t) in enumerate(files, 1)
        )
        put(
            "OEBPS/toc.ncx",
            '<?xml version="1.0" encoding="utf-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            f'<head><meta name="dtb:uid" content="{uid}"/></head><docTitle><text>{escape(book["title"])}</text></docTitle>'
            f"<navMap>\n{points}\n</navMap></ncx>\n",
        )
        manifest = "\n".join(
            f'<item id="{i}" href="{h}" media-type="application/xhtml+xml"/>' for i, h, _ in files
        ) + "".join(
            f'\n<item id="img{n}" href="{hit[0]}" media-type="{hit[1]}"/>'
            for n, hit in enumerate((h for h in pictures.values() if h), 1)
        )
        spine = "\n".join(f'<itemref idref="{i}"/>' for i, _, _ in files)
        subjects = "".join(f"<dc:subject>{escape(g)}</dc:subject>" for g in book.get("genres", []))
        put(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:identifier id="uid">{uid}</dc:identifier><dc:title>{escape(book["title"])}</dc:title>'
            f'<dc:creator>{escape(book.get("author", ""))}</dc:creator><dc:language>{escape(lang)}</dc:language>'
            f'{subjects}<dc:rights>{escape(book.get("rights") or "Public domain in the United States.")}</dc:rights>'
            f'<meta property="dcterms:modified">{modified}</meta></metadata>'
            f'<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
            f'<item id="css" href="style.css" media-type="text/css"/>\n{manifest}</manifest>'
            f'<spine toc="ncx">\n{spine}\n</spine></package>\n',
        )
    return out.getvalue()
