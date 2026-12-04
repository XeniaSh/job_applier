from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re

from fpdf import FPDF


@dataclass(frozen=True)
class CoverLetterArtifacts:
    txt_path: Path | None
    pdf_path: Path | None
    pdf_error: str | None = None


def resolve_cover_letter_artifact_paths(*, base_dir: Path, source: str, external_id: str) -> tuple[Path, Path]:
    target_dir = base_dir / _safe_segment(source) / _safe_segment(external_id)
    return target_dir / "cover_letter.txt", target_dir / "cover_letter.pdf"


def generate_cover_letter_artifacts(
    *,
    base_dir: Path,
    source: str,
    external_id: str,
    candidate_name: str,
    language: str,
    cover_letter_text: str,
    font_path: Path | None = None,
) -> CoverLetterArtifacts:
    txt_path, pdf_path = resolve_cover_letter_artifact_paths(
        base_dir=base_dir,
        source=source,
        external_id=external_id,
    )
    target_dir = txt_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)

    txt_path.write_text(cover_letter_text.strip() + "\n", encoding="utf-8")

    try:
        _render_cover_letter_pdf(
            output_path=pdf_path,
            candidate_name=candidate_name.strip(),
            language=language.strip().lower(),
            body=cover_letter_text.strip(),
            font_path=font_path,
        )
    except Exception as exc:  # noqa: BLE001
        return CoverLetterArtifacts(
            txt_path=txt_path,
            pdf_path=None,
            pdf_error=f"PDF generation failed: {exc}",
        )

    return CoverLetterArtifacts(txt_path=txt_path, pdf_path=pdf_path, pdf_error=None)


def _render_cover_letter_pdf(
    *,
    output_path: Path,
    candidate_name: str,
    language: str,
    body: str,
    font_path: Path | None,
) -> None:
    use_ru = language == "ru"
    today = datetime.now(timezone.utc).date().isoformat()
    greeting = "Команде по найму," if use_ru else "Dear Hiring Team,"
    closing = "С уважением," if use_ru else "Best regards,"
    header_lines = [today] if not candidate_name else [candidate_name, today]
    footer_lines = [closing] if not candidate_name else [closing, candidate_name]
    full_text = "\n".join([*header_lines, "", greeting, "", body, "", *footer_lines])

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=20)
    pdf.set_margins(20, 20, 20)
    pdf.add_page()

    resolved_font = _resolve_font_path(font_path)
    has_non_ascii = any(ord(char) > 127 for char in full_text)
    if resolved_font is not None:
        pdf.add_font("CoverLetterFont", fname=str(resolved_font))
        font_family = "CoverLetterFont"
    elif has_non_ascii:
        raise ValueError("Unicode text requires COVER_LETTER_PDF_FONT_PATH.")
    else:
        font_family = "Helvetica"

    pdf.set_font(font_family, size=12)
    pdf.multi_cell(w=0, h=7, text=full_text)
    pdf.output(str(output_path))


# Unicode (Cyrillic-capable) TrueType fonts found on common systems; the first
# existing one is used when COVER_LETTER_PDF_FONT_PATH is not set. On Debian/
# Ubuntu, `apt install fonts-dejavu-core` provides the first entry.
_FONT_CANDIDATES = (
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
    Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
    Path("/Library/Fonts/Arial.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
    Path("C:/Windows/Fonts/calibri.ttf"),
    Path("C:/Windows/Fonts/segoeui.ttf"),
)


def _resolve_font_path(font_path: Path | None) -> Path | None:
    if font_path is not None and font_path.exists() and font_path.is_file():
        return font_path.resolve()

    for candidate in _FONT_CANDIDATES:
        if candidate.exists() and candidate.is_file():
            return candidate.resolve()
    return None


def _safe_segment(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "_", value.strip())
    return normalized.strip("_") or "unknown"


# --------------------------------------------------------------------------
# On-demand export of a stored standalone cover letter (no files are kept).

_RU_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
              "октября", "ноября", "декабря")
_EN_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December")
_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r",
                      "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya"]))


@dataclass(frozen=True)
class StoredCoverLetter:
    """Exactly the generated, validated letter text plus verified context."""

    text: str
    language: str  # "ru" or "en"
    title: str
    company: str | None
    created_at: datetime
    candidate_name: str | None = None


class CoverLetterExportError(Exception):
    """The requested document format cannot be produced in this environment."""


def _document_lines(letter: StoredCoverLetter) -> tuple[list[str], list[str], list[str]]:
    """(header, body paragraphs, signature). Only verified data; the body is the stored text unchanged."""
    ru = letter.language == "ru"
    day = letter.created_at.date()
    date = (f"{day.day} {_RU_MONTHS[day.month - 1]} {day.year} г." if ru
            else f"{day.day} {_EN_MONTHS[day.month - 1]} {day.year}")
    vacancy = letter.title + (f", {letter.company}" if letter.company else "")
    header = [line for line in (letter.candidate_name, date) if line]
    header.append(("Вакансия: " if ru else "Position: ") + vacancy)
    body = [p.strip() for p in re.split(r"\n\s*\n", letter.text.strip()) if p.strip()]
    signature = [letter.candidate_name] if letter.candidate_name else []
    return header, body, signature


def render_cover_letter_pdf_bytes(letter: StoredCoverLetter, *, font_path: Path | None = None) -> bytes:
    """A4 PDF via fpdf2; Cyrillic needs a Unicode TrueType font (see _FONT_CANDIDATES)."""
    header, body, signature = _document_lines(letter)
    resolved = _resolve_font_path(font_path)
    text = "\n".join([*header, *body, *signature])
    if resolved is None and any(ord(char) > 127 for char in text):
        raise CoverLetterExportError("no Unicode font available for PDF; set COVER_LETTER_PDF_FONT_PATH "
                                     "or install fonts-dejavu-core")
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=20)
    pdf.set_margins(22, 22, 22)
    pdf.add_page()
    family = "Helvetica"
    if resolved is not None:
        pdf.add_font("CoverLetterFont", fname=str(resolved))
        family = "CoverLetterFont"
    pdf.set_title(header[-1])
    for index, line in enumerate(header):
        pdf.set_font(family, size=13 if index == 0 and letter.candidate_name else 10.5)
        pdf.multi_cell(w=0, h=6.5, text=line, new_x="LMARGIN", new_y="NEXT", align="L")
    pdf.ln(6)
    pdf.set_font(family, size=11.5)
    for paragraph in body:
        pdf.multi_cell(w=0, h=6.6, text=paragraph, new_x="LMARGIN", new_y="NEXT", align="L")
        pdf.ln(3)
    for line in signature:
        pdf.ln(3)
        pdf.multi_cell(w=0, h=6.6, text=line, new_x="LMARGIN", new_y="NEXT", align="L")
    return bytes(pdf.output())


def _xml(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def render_cover_letter_docx_bytes(letter: StoredCoverLetter) -> bytes:
    """Minimal standards-compliant WordprocessingML (no extra dependency); Word/LibreOffice render Cyrillic."""
    import io
    import zipfile

    header, body, signature = _document_lines(letter)

    def paragraph(text: str, *, size: int = 23, bold: bool = False, after: int = 160) -> str:
        props = f'<w:rPr>{"<w:b/>" if bold else ""}<w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr>'
        lines = text.split("\n")
        runs = "".join((f"<w:r>{props}<w:br/></w:r>" if i else "")
                       + f'<w:r>{props}<w:t xml:space="preserve">{_xml(line)}</w:t></w:r>'
                       for i, line in enumerate(lines))
        return f'<w:p><w:pPr><w:spacing w:after="{after}" w:line="300" w:lineRule="auto"/></w:pPr>{runs}</w:p>'

    parts = []
    for index, line in enumerate(header):
        first = index == 0 and bool(letter.candidate_name)
        parts.append(paragraph(line, size=26 if first else 21, bold=first,
                               after=360 if index == len(header) - 1 else 40))
    parts.extend(paragraph(p) for p in body)
    parts.extend(paragraph(line, after=0) for line in signature)
    lang = "ru-RU" if letter.language == "ru" else "en-GB"
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        + "".join(parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1247" w:right="1247" w:bottom="1247" w:left="1247" w:header="708" w:footer="708" w:gutter="0"/>'
        "</w:sectPr></w:body></w:document>")
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults>'
        '<w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/>'
        f'<w:sz w:val="23"/><w:lang w:val="{lang}"/></w:rPr></w:rPrDefault></w:docDefaults></w:styles>')
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>')
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'officeDocument" Target="word/document.xml"/></Relationships>')
    document_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'styles" Target="styles.xml"/></Relationships>')
    buffer = io.BytesIO()
    stamp = letter.created_at.timetuple()[:6] if letter.created_at.year >= 1980 else (1980, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in (("[Content_Types].xml", content_types), ("_rels/.rels", rels),
                              ("word/document.xml", document), ("word/styles.xml", styles),
                              ("word/_rels/document.xml.rels", document_rels)):
            # Fixed entry timestamps (the letter's date): reproducible files, no wall-clock dependency.
            archive.writestr(zipfile.ZipInfo(name, date_time=stamp), content, compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def cover_letter_filename(candidate_name: str | None, company: str | None, extension: str) -> str:
    """ASCII-safe "<Name>_<Company>_Cover_Letter.<ext>" (Cyrillic transliterated; missing parts omitted)."""

    def part(value: str | None) -> str:
        latin = "".join(_TRANSLIT.get(ch, _TRANSLIT.get(ch.lower(), ch).capitalize() if ch.isupper()
                                      and ch.lower() in _TRANSLIT else ch) for ch in (value or ""))
        cleaned = re.sub(r"[^A-Za-z0-9]+", "_", latin).strip("_")
        return cleaned[:40].strip("_")

    pieces = [p for p in (part(candidate_name), part(company)) if p]
    return "_".join([*pieces, "Cover_Letter"]) + "." + extension.lstrip(".")
