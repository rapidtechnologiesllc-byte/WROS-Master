"""The text of a resume file (PDF, Word .docx, .txt), for every path that reads one: the Create Candidate and Edit
Candidate screens (POST /candidates/resume/parse) and resumes that arrive by email (the HRMS mailbox, Thunder replies).

One reader, so a resume reads the same whichever way it came in. A Word resume is often laid out in tables (a column
of dates beside a column of jobs) and keeps the name and contact line in the page header: all of it is read, in the
order it appears, not only the body's paragraphs.
"""
import io
import re

MAX_TEXT_CHARS = 20000


def _extension(name: str) -> str:
    match = re.search(r"\.[A-Za-z0-9]+$", name or "")
    return match.group(0).lower() if match else ""


def _docx_text(content: bytes) -> str:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(io.BytesIO(content))
    lines = []

    def block(container) -> None:
        for child in container.iter_inner_content():
            if isinstance(child, Paragraph):
                lines.append(child.text)
            elif isinstance(child, Table):
                for row in child.rows:
                    seen = []
                    for cell in row.cells:
                        if cell._tc in seen:  # a merged cell is returned once per column it spans
                            continue
                        seen.append(cell._tc)
                        block(cell)

    for section in document.sections:  # the name and contact line often live in the header
        block(section.header)
    block(document)
    return "\n".join(lines)


def extract_text(name: str, content: bytes) -> str:
    """Text of a PDF, .docx or .txt file. Raises ValueError for a file that cannot be read (the caller says so; the
    file itself is still kept)."""
    ext = _extension(name)
    try:
        if ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        elif ext == ".docx":
            text = _docx_text(content)
        elif ext == ".txt":
            text = content.decode("utf-8", errors="replace")
        else:
            raise ValueError(f"{name}: {ext or 'this'} files cannot be read as text. Use PDF or Word (.docx).")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"{name}: could not read the file ({exc})") from exc
    if not text.strip():
        raise ValueError(f"{name}: the file has no text layer (a scanned image). Fill the details in by hand.")
    return text[:MAX_TEXT_CHARS]
