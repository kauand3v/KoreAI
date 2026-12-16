import io

import pytest
from pypdf import PdfReader, PdfWriter

from app.knowledge import PDFExtractionError, extract_pdf_pages
from app.knowledge.pdf import normalize_text

from .pdfs import make_pdf


def encrypted(data: bytes, user_password: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    writer.encrypt(user_password, "owner-secret", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_text_is_extracted_per_page_with_page_numbers():
    pages = extract_pdf_pages(
        make_pdf(["Notice (2026)\nDeadline: 12 March", "", "Guarantee: 5%"]), max_pages=10
    )

    assert [(p.number, p.text) for p in pages] == [
        (1, "Notice (2026)\nDeadline: 12 March"),
        (2, ""),
        (3, "Guarantee: 5%"),
    ]


def test_owner_password_only_pdfs_are_read():
    pages = extract_pdf_pages(encrypted(make_pdf(["Open text"]), ""), max_pages=5)
    assert pages[0].text == "Open text"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"hello, not a pdf", "not a PDF"),
        (b"%PDF-1.4\nthis is broken", "could not be read"),
        (make_pdf(["", ""]), "no extractable text"),
        (make_pdf(["a", "b", "c"]), "has 3 pages, the limit is 2"),
        (encrypted(make_pdf(["secret"]), "pw"), "password-protected"),
    ],
)
def test_unusable_documents_are_rejected_with_a_safe_message(data, message):
    with pytest.raises(PDFExtractionError, match=message) as info:
        extract_pdf_pages(data, max_pages=2)
    assert "secret" not in str(info.value)


def test_normalize_text_keeps_paragraphs_and_collapses_spaces():
    raw = "  Title \r\n\r\n\r\n\r\nFirst   line\t here\x00\nsecond line  "
    assert normalize_text(raw) == "Title\n\nFirst line here\nsecond line"
