from builders import make_epub, make_fb2, make_mobi, make_pdf

from ebook_manager.metadata import extract


def test_epub(tmp_path):
    p = make_epub(tmp_path / "x.epub", title="Ensaio sobre a Cegueira", authors=["José Saramago"],
                  isbn="978-0-306-40615-7", year="1995", lang="pt", publisher="Caminho")
    m = extract(p)
    assert m.title == "Ensaio sobre a Cegueira"
    assert m.authors == ["José Saramago"]
    assert m.isbn == "9780306406157"
    assert (m.year, m.language, m.publisher, m.source) == (1995, "pt", "Caminho", "embedded")


def test_pdf_info_and_isbn_from_text(tmp_path):
    p = make_pdf(tmp_path / "x.pdf", title="Clean Code", author="Robert C. Martin",
                 page_text="ISBN 978-0-306-40615-7", pages=3)
    m = extract(p)
    assert m.title == "Clean Code"
    assert m.authors == ["Robert C. Martin"]
    assert m.pages == 3
    assert m.isbn == "9780306406157"
    assert m.year is None  # PDF creation date is not a publication year


def test_pdf_without_metadata_falls_back_to_filename(tmp_path):
    p = make_pdf(tmp_path / "Robert Martin - Clean Code (2008).pdf")
    m = extract(p, pdf_text_pages=0)
    assert m.title == "Clean Code"
    assert m.authors == ["Robert Martin"]
    assert m.year == 2008
    assert m.source == "filename"


def test_mobi(tmp_path):
    p = make_mobi(tmp_path / "x.azw3", title="Dune", authors=["Frank Herbert"],
                  isbn="0-306-40615-2", publisher="Ace", pubdate="1965-08-01")
    m = extract(p)
    assert m.title == "Dune"
    assert m.authors == ["Frank Herbert"]
    assert m.isbn == "9780306406157"
    assert (m.publisher, m.year) == ("Ace", 1965)


def test_fb2(tmp_path):
    p = make_fb2(tmp_path / "x.fb2", title="Mensagem", first="Fernando", last="Pessoa",
                 isbn="0306406152", year="1934")
    m = extract(p)
    assert (m.title, m.authors, m.isbn, m.year, m.language) == (
        "Mensagem", ["Fernando Pessoa"], "9780306406157", 1934, "pt")


def test_corrupt_file_does_not_raise(tmp_path):
    p = tmp_path / "Author Name - Broken Book.epub"
    p.write_bytes(b"not a zip")
    m = extract(p)
    assert m.error
    assert m.title == "Broken Book"
