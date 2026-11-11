"""Turn an uploaded CV file into plain text.

Accepts PDF, DOCX and TXT. Everything here runs on untrusted input, so each
format is bounded before it is parsed: total upload size, PDF page count, and
the uncompressed size of a DOCX (a zip archive, so a small file can expand
into a very large one).
"""

import io
import zipfile

from docx import Document
from pypdf import PdfReader

# Vercel rejects request bodies over 4.5 MB, so the limit sits just under it.
MAX_UPLOAD_BYTES = 4 * 1024 * 1024
MAX_PDF_PAGES = 10
MAX_DOCX_UNCOMPRESSED_BYTES = 20 * 1024 * 1024

ALLOWED_EXTENSIONS = ('.pdf', '.docx', '.txt')


class UploadError(Exception):
    """A problem with the uploaded file, with a message safe to show the user."""


def extract_text_from_upload(upload):
    """Return the text content of an uploaded CV file.

    Raises UploadError with a user-facing message for any file that is too
    large, of an unsupported type, unreadable, or has no extractable text.
    """
    name = (upload.name or '').lower()
    if not name.endswith(ALLOWED_EXTENSIONS):
        raise UploadError('Upload a PDF, Word (.docx) or plain text (.txt) file.')

    if upload.size > MAX_UPLOAD_BYTES:
        raise UploadError(f'Files must be under {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.')

    data = upload.read()

    if name.endswith('.pdf'):
        text = _pdf_text(data)
    elif name.endswith('.docx'):
        text = _docx_text(data)
    else:
        text = _txt_text(data)

    text = text.strip()
    if not text:
        raise UploadError(
            'No text could be read from that file. If it is a scanned image, '
            'paste the CV text instead.'
        )
    return text


def _pdf_text(data):
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise UploadError('That PDF is password protected. Remove the password or paste the text instead.')
        if len(reader.pages) > MAX_PDF_PAGES:
            raise UploadError(f'CVs longer than {MAX_PDF_PAGES} pages are not supported.')
        return '\n'.join(page.extract_text() or '' for page in reader.pages)
    except UploadError:
        raise
    except Exception:
        # Malformed PDFs raise a wide range of exception types from inside
        # the parser; any of them means the same thing to the user.
        raise UploadError('That PDF could not be read. Try exporting it again, or paste the text instead.')


def _docx_text(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise UploadError('That Word file is too large to process.')
        document = Document(io.BytesIO(data))
    except UploadError:
        raise
    except Exception:
        raise UploadError('That Word file could not be read. Save it as .docx, or paste the text instead.')

    lines = [p.text for p in document.paragraphs]
    # Many CV templates lay out skills and dates in tables.
    for table in document.tables:
        for row in table.rows:
            lines.append(' | '.join(cell.text for cell in row.cells))
    return '\n'.join(lines)


def _txt_text(data):
    for encoding in ('utf-8-sig', 'cp1252'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise UploadError('That text file could not be read. Save it as UTF-8, or paste the text instead.')
