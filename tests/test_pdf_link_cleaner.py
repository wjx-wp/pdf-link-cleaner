from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import FreeText, Link
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from pdf_link_cleaner import annotation_profile, count_link_annotations, process_pdf


URL = "https://example.com/docs"


def create_linked_pdf(path: Path) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)

    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_reference = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {NameObject("/F1"): font_reference}
            )
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 12 Tf 72 720 Td (Documentation: https://example.com/docs) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)

    writer.add_annotation(
        page_number=0,
        annotation=Link(rect=(150, 710, 330, 730), url=URL),
    )
    writer.add_annotation(
        page_number=0,
        annotation=FreeText(
            text="keep this note",
            rect=(72, 650, 220, 690),
            font_size="10pt",
        ),
    )
    with path.open("wb") as stream_handle:
        writer.write(stream_handle)


def create_signed_pdf(path: Path) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    signature_value = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Sig"),
            NameObject("/ByteRange"): ArrayObject(
                [NumberObject(0), NumberObject(0), NumberObject(0), NumberObject(0)]
            ),
            NameObject("/Contents"): ByteStringObject(b"placeholder"),
        }
    )
    signature_field = DictionaryObject(
        {
            NameObject("/FT"): NameObject("/Sig"),
            NameObject("/T"): TextStringObject("Signature1"),
            NameObject("/V"): writer._add_object(signature_value),
        }
    )
    acro_form = DictionaryObject(
        {
            NameObject("/Fields"): ArrayObject(
                [writer._add_object(signature_field)]
            )
        }
    )
    writer.root_object[NameObject("/AcroForm")] = writer._add_object(acro_form)
    with path.open("wb") as stream_handle:
        writer.write(stream_handle)


def test_removes_only_links_and_preserves_text(tmp_path: Path) -> None:
    source = tmp_path / "knowledge.pdf"
    create_linked_pdf(source)
    source_reader = PdfReader(source)
    source_text = [page.extract_text() or "" for page in source_reader.pages]
    source_other_annotations = annotation_profile(source_reader)

    result = process_pdf(source)

    assert result.status == "success"
    assert result.removed_links == 1
    assert result.output is not None and result.output.exists()
    output_reader = PdfReader(result.output)
    assert count_link_annotations(output_reader) == 0
    assert annotation_profile(output_reader) == source_other_annotations
    assert [page.extract_text() or "" for page in output_reader.pages] == source_text
    assert URL in output_reader.pages[0].extract_text()
    raw_output = result.output.read_bytes()
    assert b"/URI" not in raw_output
    assert b"/Subtype /Link" not in raw_output
    assert b"/Subtype/Link" not in raw_output


def test_never_overwrites_existing_output(tmp_path: Path) -> None:
    source = tmp_path / "knowledge.pdf"
    create_linked_pdf(source)

    first = process_pdf(source)
    second = process_pdf(source)

    assert first.status == second.status == "success"
    assert first.output is not None and second.output is not None
    assert first.output.name == "knowledge_无超链接.pdf"
    assert second.output.name == "knowledge_无超链接_2.pdf"
    assert first.output != second.output


def test_skips_encrypted_pdf(tmp_path: Path) -> None:
    source = tmp_path / "encrypted.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("secret")
    with source.open("wb") as stream_handle:
        writer.write(stream_handle)

    result = process_pdf(source)

    assert result.status == "skipped"
    assert result.output is None


def test_skips_signed_pdf_by_default(tmp_path: Path) -> None:
    source = tmp_path / "signed.pdf"
    create_signed_pdf(source)

    result = process_pdf(source)

    assert result.status == "skipped"
    assert result.output is None
    assert "签名" in result.message
