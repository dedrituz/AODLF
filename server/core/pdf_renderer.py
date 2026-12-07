"""
Markdown-to-PDF Renderer backed by fpdf2.
Produces clean, paginated US-Letter PDFs for generated Assignments and Revision Notes.
"""

from pathlib import Path
import re
from typing import List, Optional, Tuple

from fpdf import FPDF


_LATIN1_REPLACEMENTS = {
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "--",
    "\u2022": "*",
    "\u2026": "...",
    "\u2192": "->",
    "\u2190": "<-",
    "\u2194": "<->",
    "\u2264": "<=",
    "\u2265": ">=",
    "\u2260": "!=",
    "\u00d7": "x",
    "\u00f7": "/",
    "\u2212": "-",
    "\u200b": "",
    "\ufeff": "",
}


def _to_latin1_safe(text: str) -> str:
    out = str(text or "")
    for src, dst in _LATIN1_REPLACEMENTS.items():
        out = out.replace(src, dst)
    return out.encode("latin-1", errors="replace").decode("latin-1")


def _strip_inline_markdown(text: str) -> str:
    s = str(text or "")
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"__([^_]+)__", r"\1", s)
    s = re.sub(r"\*([^*\n]+)\*", r"\1", s)
    s = re.sub(r"`([^`\n]+)`", r"\1", s)
    return s


def _find_unicode_fonts() -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Returns (regular, bold, italic, mono) TTF paths if available on the host OS."""
    candidates_sans = [
        (
            Path(r"C:\Windows\Fonts\segoeui.ttf"),
            Path(r"C:\Windows\Fonts\segoeuib.ttf"),
            Path(r"C:\Windows\Fonts\segoeuii.ttf"),
        ),
        (
            Path(r"C:\Windows\Fonts\arial.ttf"),
            Path(r"C:\Windows\Fonts\arialbd.ttf"),
            Path(r"C:\Windows\Fonts\ariali.ttf"),
        ),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"),
        ),
        (
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Italic.ttf"),
        ),
    ]
    candidates_mono = [
        Path(r"C:\Windows\Fonts\consola.ttf"),
        Path(r"C:\Windows\Fonts\cour.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"),
    ]
    reg = bold = italic = mono = None
    for r, b, i in candidates_sans:
        if r.exists():
            reg = str(r)
            bold = str(b) if b.exists() else None
            italic = str(i) if i.exists() else None
            break
    for m in candidates_mono:
        if m.exists():
            mono = str(m)
            break
    return reg, bold, italic, mono


class _MarkdownPDF(FPDF):
    def __init__(self, doc_title: str = ""):
        super().__init__(orientation="P", unit="pt", format="Letter")
        self.doc_title = doc_title
        self.alias_nb_pages()
        self.set_margins(54, 54, 54)
        self.set_auto_page_break(auto=True, margin=54)

        self.body_family = "Helvetica"
        self.mono_family = "Courier"
        self.has_unicode_font = False

        reg, bold, italic, mono = _find_unicode_fonts()
        if reg:
            try:
                self.add_font("BodySans", "", reg)
                self.add_font("BodySans", "B", bold or reg)
                self.add_font("BodySans", "I", italic or reg)
                self.body_family = "BodySans"
                self.has_unicode_font = True
            except Exception:
                self.body_family = "Helvetica"
                self.has_unicode_font = False
        if mono and self.has_unicode_font:
            try:
                self.add_font("BodyMono", "", mono)
                self.mono_family = "BodyMono"
            except Exception:
                self.mono_family = "Courier"

    def clean(self, text: str) -> str:
        s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        if self.has_unicode_font:
            return s.replace("\u200b", "").replace("\ufeff", "")
        return _to_latin1_safe(s)

    def footer(self) -> None:
        self.set_y(-34)
        self.set_font(self.body_family, "", 8.5)
        self.set_text_color(120, 125, 135)
        self.cell(0, 12, self.clean(f"Page {self.page_no()} of {{nb}}"), align="C")


def _parse_pipe_row(line: str) -> List[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _parse_pipe_row(line)
    if not cells:
        return False
    return all(bool(re.match(r"^:?-{2,}:?$", c)) for c in cells)


def render_markdown_to_pdf(markdown_text: str, title: str = "") -> bytes:
    """Renders Markdown text into a formatted PDF document and returns raw bytes."""
    pdf = _MarkdownPDF(doc_title=title)
    pdf.add_page()

    if title:
        pdf.set_font(pdf.body_family, "B", 18)
        pdf.set_text_color(20, 26, 38)
        pdf.multi_cell(0, 24, pdf.clean(title))
        pdf.ln(4)
        pdf.set_draw_color(205, 212, 224)
        y = pdf.get_y()
        pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
        pdf.ln(10)

    lines = str(markdown_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    idx = 0
    in_code = False
    code_lines: List[str] = []

    def flush_code_block() -> None:
        if not code_lines:
            return
        pdf.set_fill_color(244, 246, 250)
        pdf.set_text_color(30, 35, 45)
        pdf.set_font(pdf.mono_family, "", 9)
        block_text = "\n".join(code_lines)
        pdf.multi_cell(0, 13, pdf.clean(block_text), fill=True)
        pdf.ln(6)
        code_lines.clear()

    while idx < len(lines):
        raw_line = lines[idx]
        stripped = raw_line.strip()

        if stripped.startswith("```"):
            if in_code:
                flush_code_block()
                in_code = False
            else:
                in_code = True
                code_lines.clear()
            idx += 1
            continue

        if in_code:
            code_lines.append(raw_line)
            idx += 1
            continue

        if not stripped:
            pdf.ln(5)
            idx += 1
            continue

        if re.match(r"^[-*_]{3,}$", stripped):
            pdf.ln(4)
            pdf.set_draw_color(215, 220, 230)
            y = pdf.get_y()
            pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
            pdf.ln(8)
            idx += 1
            continue

        h_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if h_match:
            level = len(h_match.group(1))
            text = _strip_inline_markdown(h_match.group(2))
            sizes = {1: 15, 2: 13, 3: 11.5, 4: 10.5}
            pdf.ln(6)
            pdf.set_font(pdf.body_family, "B", sizes.get(level, 11))
            pdf.set_text_color(24, 32, 48)
            pdf.multi_cell(0, sizes.get(level, 11) + 5, pdf.clean(text))
            pdf.ln(3)
            idx += 1
            continue

        # Markdown pipe table
        if "|" in stripped and idx + 1 < len(lines) and _is_table_separator(lines[idx + 1]):
            headers = _parse_pipe_row(stripped)
            idx += 2
            rows: List[List[str]] = []
            while idx < len(lines) and "|" in lines[idx] and lines[idx].strip():
                rows.append(_parse_pipe_row(lines[idx]))
                idx += 1
            col_count = max(len(headers), *(len(r) for r in rows)) if rows else len(headers)
            if col_count > 0:
                usable_w = pdf.w - pdf.l_margin - pdf.r_margin
                col_w = usable_w / col_count
                pdf.set_font(pdf.body_family, "B", 9.5)
                pdf.set_fill_color(238, 242, 248)
                pdf.set_text_color(25, 30, 42)
                for c_i in range(col_count):
                    cell_txt = _strip_inline_markdown(headers[c_i] if c_i < len(headers) else "")
                    pdf.cell(col_w, 18, pdf.clean(cell_txt[:45]), border=1, fill=True)
                pdf.ln()
                pdf.set_font(pdf.body_family, "", 9.5)
                for row in rows:
                    for c_i in range(col_count):
                        cell_txt = _strip_inline_markdown(row[c_i] if c_i < len(row) else "")
                        pdf.cell(col_w, 17, pdf.clean(cell_txt[:45]), border=1)
                    pdf.ln()
                pdf.ln(6)
            continue

        ul_match = re.match(r"^(\s*)[-*+]\s+(.+)$", raw_line)
        if ul_match:
            indent_lvl = min(3, len(ul_match.group(1)) // 2)
            text = _strip_inline_markdown(ul_match.group(2))
            pdf.set_font(pdf.body_family, "", 10.5)
            pdf.set_text_color(34, 38, 46)
            x_offset = pdf.l_margin + 12 + indent_lvl * 14
            pdf.set_x(x_offset)
            bullet = "•" if pdf.has_unicode_font else "*"
            pdf.multi_cell(pdf.w - pdf.r_margin - x_offset, 15, pdf.clean(f"{bullet}  {text}"))
            pdf.ln(2)
            idx += 1
            continue

        ol_match = re.match(r"^(\s*)(\d+)\.\s+(.+)$", raw_line)
        if ol_match:
            indent_lvl = min(3, len(ol_match.group(1)) // 2)
            num = ol_match.group(2)
            text = _strip_inline_markdown(ol_match.group(3))
            pdf.set_font(pdf.body_family, "", 10.5)
            pdf.set_text_color(34, 38, 46)
            x_offset = pdf.l_margin + 12 + indent_lvl * 14
            pdf.set_x(x_offset)
            pdf.multi_cell(pdf.w - pdf.r_margin - x_offset, 15, pdf.clean(f"{num}. {text}"))
            pdf.ln(2)
            idx += 1
            continue

        if stripped.startswith(">"):
            quote_text = _strip_inline_markdown(stripped.lstrip(">").strip())
            pdf.set_font(pdf.body_family, "I", 10.5)
            pdf.set_text_color(75, 85, 99)
            pdf.set_x(pdf.l_margin + 14)
            pdf.multi_cell(pdf.w - pdf.r_margin - (pdf.l_margin + 14), 15, pdf.clean(quote_text))
            pdf.ln(3)
            idx += 1
            continue

        para = _strip_inline_markdown(stripped)
        pdf.set_font(pdf.body_family, "", 10.5)
        pdf.set_text_color(34, 38, 46)
        pdf.multi_cell(0, 15.5, pdf.clean(para))
        pdf.ln(3)
        idx += 1

    if in_code:
        flush_code_block()

    raw_bytes = pdf.output()
    return bytes(raw_bytes)
