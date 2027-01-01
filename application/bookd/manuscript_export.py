"""A manuscript as a file its author can keep or send: Word, laid out the way agents and editors ask
for (12 pt serif, double spaced, first lines indented, a new page for each chapter, the author's
name, the title and the page number at the top), or plain text. EPUBs come from epub_export.

The Word file is written by hand: a .docx is a zip of XML, and a manuscript needs few parts of it.
"""

import io
import zipfile
from collections.abc import Callable
from xml.sax.saxutils import escape

from domain.bookd.chapter_format import kind_of, segments
from domain.bookd.look import HIGHLIGHT_COLORS, INK_COLORS

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_NS = (
	f'{_W} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
	'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
	'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
	'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
)
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_MARKS = {"b": "<w:b/>", "i": "<w:i/>", "u": '<w:u w:val="single"/>', "s": "<w:strike/>"}
_STYLES = {"heading": "Heading2", "subheading": "Heading3", "quote": "Quote", "image": "Caption"}
# English Metric Units: 914,400 an inch. Pictures fit the 6 inches between the margins.
_EMU_PX, _EMU_WIDTH, _EMU_HEIGHT = 9525, 5_486_400, 7_315_200
_EXT = {"image/jpeg": "jpg", "image/png": "png"}

# A picture's URL to its bytes and content type, or None when it can't be had.
Fetch = Callable[[str], tuple[bytes, str] | None]


def _style(sid: str, name: str, ppr: str = "", rpr: str = "", based: str = "Normal") -> str:
	base = f'<w:basedOn w:val="{based}"/>' if based else ""
	return (
		f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/>{base}<w:qFormat/>'
		f"<w:pPr>{ppr}</w:pPr><w:rPr>{rpr}</w:rPr></w:style>"
	)


_STYLE_SHEET = (
	f'{_HEAD}<w:styles {_W}><w:docDefaults><w:rPrDefault><w:rPr>'
	'<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="Times New Roman" w:cs="Times New Roman"/>'
	'<w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr></w:rPrDefault></w:docDefaults>'
	'<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/>'
	'<w:pPr><w:widowControl w:val="0"/><w:spacing w:line="480" w:lineRule="auto"/><w:ind w:firstLine="720"/></w:pPr></w:style>'
	+ _style("First", "First Paragraph", '<w:ind w:firstLine="0"/>')
	+ _style("Title", "Title", '<w:spacing w:before="4800" w:line="480" w:lineRule="auto"/><w:ind w:firstLine="0"/><w:jc w:val="center"/>', '<w:sz w:val="32"/>')
	+ _style("Byline", "Byline", '<w:ind w:firstLine="0"/><w:jc w:val="center"/>')
	+ _style("Heading1", "heading 1", '<w:keepNext/><w:pageBreakBefore/><w:spacing w:before="2400" w:after="480"/><w:ind w:firstLine="0"/><w:jc w:val="center"/><w:outlineLvl w:val="0"/>')
	+ _style("Heading2", "heading 2", '<w:keepNext/><w:spacing w:before="240"/><w:ind w:firstLine="0"/><w:outlineLvl w:val="1"/>', "<w:b/>")
	+ _style("Heading3", "heading 3", '<w:keepNext/><w:spacing w:before="240"/><w:ind w:firstLine="0"/><w:outlineLvl w:val="2"/>', "<w:b/><w:i/>")
	+ _style("Quote", "Quote", '<w:ind w:left="720" w:right="720" w:firstLine="0"/>')
	+ _style("ListItem", "List Item", '<w:ind w:left="720" w:hanging="360" w:firstLine="0"/>')
	+ _style("Break", "Scene Break", '<w:ind w:firstLine="0"/><w:jc w:val="center"/>')
	+ _style("Caption", "caption", '<w:ind w:firstLine="0"/><w:jc w:val="center"/>', "<w:i/>")
	+ _style("Header", "header", '<w:spacing w:line="240" w:lineRule="auto"/><w:ind w:firstLine="0"/><w:jc w:val="right"/>')
	+ "</w:styles>"
)


def _runs(text: str, f: dict | None = None) -> str:
	"""`f`: how the paragraph is set (domain.bookd.chapter_format)."""
	out = []
	for piece, letters, style in segments(text, f):
		# In the order Word lists them.
		props = [_MARKS[c] for c in "bis" if c in letters]
		if "ink" in style:
			props.append(f'<w:color w:val="{INK_COLORS[style["ink"]][1:]}"/>')
		if "size" in style:
			# Word counts half points. Normal text here is 12, as in the studio.
			props.append(f'<w:sz w:val="{style["size"] * 2}"/><w:szCs w:val="{style["size"] * 2}"/>')
		if "u" in letters:
			props.append(_MARKS["u"])
		if "highlight" in style:
			# Shading, as Word's own highlighter has only its 15 colours.
			props.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{HIGHLIGHT_COLORS[style["highlight"]][1:]}"/>')
		rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
		lines = "<w:br/>".join(f'<w:t xml:space="preserve">{escape(line)}</w:t>' for line in piece.split("\n"))
		out.append(f"<w:r>{rpr}{lines}</w:r>")
	return "".join(out)


def _p(style: str, runs: str, extra: str = "") -> str:
	return f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{extra}</w:pPr>{runs}</w:p>'


def _picture(rid: str, n: int, w: int, h: int, name: str) -> str:
	cx, cy = w * _EMU_PX, h * _EMU_PX
	scale = min(1.0, _EMU_WIDTH / cx, _EMU_HEIGHT / cy)
	cx, cy = int(cx * scale), int(cy * scale)
	return (
		f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>'
		f'<wp:docPr id="{n}" name="Picture {n}" descr="{escape(name, {chr(34): "&quot;"})}"/><a:graphic>'
		'<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>'
		f'<pic:nvPicPr><pic:cNvPr id="{n}" name="Picture {n}"/><pic:cNvPicPr/></pic:nvPicPr>'
		f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
		f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
		"</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>"
	)


def round_words(n: int) -> int:
	"""Word counts on a title page go to the nearest hundred, or thousand for a long book."""
	step = 1000 if n >= 20_000 else 100
	return max(step, round(n / step) * step) if n else 0


def docx(book: dict, chapters: list[dict], image: Fetch | None = None) -> bytes:
	"""`book`: {title, author, words}; `chapters`: [{title, paragraphs, format}] in order."""
	body: list[str] = [
		_p("Title", _runs(book["title"])),
		_p("Byline", _runs(f"by {book['author']}")),
		_p("Byline", _runs(f"About {round_words(book['words']):,} words")),
	]
	media: dict[str, tuple[str, str, bytes] | None] = {}
	shown = 0
	for c in chapters:
		body.append(_p("Heading1", _runs(c["title"])))
		first, number = True, 0
		for i, text in enumerate(c["paragraphs"]):
			f = (c["format"][i] if c.get("format") and i < len(c["format"]) else None) or {}
			kind = kind_of(c.get("format"), i)
			number = number + 1 if kind == "number" else 0
			if kind == "break":
				body.append(_p("Break", _runs("#")))
				first = True
				continue
			if kind == "image":
				src = f["img"]["src"]
				if src not in media:
					got = image(src) if image else None
					# Word doesn't open WebP; those keep their caption alone.
					media[src] = (f"rImg{len(media) + 1}", _EXT[got[1]], got[0]) if got and got[1] in _EXT else None
				hit = media[src]
				if hit:
					shown += 1
					body.append(_p("Caption", _picture(hit[0], shown, f["img"]["w"], f["img"]["h"], text)))
				if text:
					body.append(_p("Caption", _runs(text, f)))
				continue
			runs = _runs(text, f)
			if kind in ("bullet", "number"):
				lead = "•" if kind == "bullet" else f"{number}."
				body.append(_p("ListItem", f"<w:r><w:t>{lead}</w:t></w:r><w:r><w:tab/></w:r>{runs}"))
			else:
				center = '<w:ind w:firstLine="0"/><w:jc w:val="center"/>' if f.get("center") else ""
				body.append(_p(_STYLES.get(kind) or ("First" if first else "Normal"), runs, center))
			first = False
	surname = book["author"].split()[-1] if book["author"].split() else ""
	running = " / ".join(x for x in (surname, book["title"].upper()[:60]) if x)
	header = (
		f'{_HEAD}<w:hdr {_NS}><w:p><w:pPr><w:pStyle w:val="Header"/></w:pPr>{_runs(f"{running} / ")}'
		'<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
		'<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p></w:hdr>'
	)
	section = (
		'<w:sectPr><w:headerReference w:type="default" r:id="rHeader"/><w:pgSz w:w="12240" w:h="15840"/>'
		'<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>'
		'<w:titlePg/></w:sectPr>'
	)
	pictures = [m for m in media.values() if m]
	rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
	out = io.BytesIO()
	with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
		z.writestr(
			"[Content_Types].xml",
			f'{_HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
			'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
			'<Default Extension="xml" ContentType="application/xml"/><Default Extension="jpg" ContentType="image/jpeg"/>'
			'<Default Extension="png" ContentType="image/png"/>'
			'<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
			'<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
			'<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
			"</Types>",
		)
		z.writestr(
			"_rels/.rels",
			f'{_HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
			f'<Relationship Id="rDoc" Type="{rel}/officeDocument" Target="word/document.xml"/></Relationships>',
		)
		z.writestr(
			"word/_rels/document.xml.rels",
			f'{_HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
			f'<Relationship Id="rStyles" Type="{rel}/styles" Target="styles.xml"/>'
			f'<Relationship Id="rHeader" Type="{rel}/header" Target="header1.xml"/>'
			+ "".join(f'<Relationship Id="{rid}" Type="{rel}/image" Target="media/{rid}.{ext}"/>' for rid, ext, _ in pictures)
			+ "</Relationships>",
		)
		z.writestr("word/styles.xml", _STYLE_SHEET)
		z.writestr("word/header1.xml", header)
		z.writestr("word/document.xml", f'{_HEAD}<w:document {_NS}><w:body>{"".join(body)}{section}</w:body></w:document>')
		for rid, ext, data in pictures:
			z.writestr(f"word/media/{rid}.{ext}", data)
	return out.getvalue()


def text(book: dict, chapters: list[dict]) -> bytes:
	"""Plain text, a blank line between paragraphs. Bold and the rest are left out."""
	out = [book["title"], f"by {book['author']}", ""]
	for c in chapters:
		out += ["", c["title"], ""]
		number = 0
		for i, p in enumerate(c["paragraphs"]):
			kind = kind_of(c.get("format"), i)
			number = number + 1 if kind == "number" else 0
			lead = "- " if kind == "bullet" else f"{number}. " if kind == "number" else "> " if kind == "quote" else ""
			if p:
				out += [f"{lead}{p}", ""]
	return "\n".join(out).encode()


def file_name(title: str, ext: str) -> str:
	safe = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else " " for c in title)
	return f"{'-'.join(safe.split())[:80] or 'book'}.{ext}"
