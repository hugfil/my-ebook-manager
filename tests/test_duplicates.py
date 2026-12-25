import pytest
from builders import make_epub, make_mobi, make_pdf

from shelfwise import db
from shelfwise.duplicates import find_duplicates, join_books, keep_versions, separate, suggest
from shelfwise.scanner import scan


def _scan_all(conn, tmp_path):
    scan(conn, tmp_path / "laptop", name="Laptop")
    scan(conn, tmp_path / "usb", name="USB")


def test_exact_copies_across_volumes(conn, tmp_path):
    p = make_epub(tmp_path / "laptop" / "a.epub", title="Alpha", authors=["Ann Lee"])
    (tmp_path / "usb").mkdir()
    (tmp_path / "usb" / "copy.epub").write_bytes(p.read_bytes())
    _scan_all(conn, tmp_path)
    groups = find_duplicates(conn)
    assert len(groups) == 1
    assert groups[0].reasons == {"exact"}
    assert len(groups[0].contents) == 1 and len(groups[0].files) == 2
    # nothing to choose between identical copies: not listed for review
    assert groups[0].status == "identical"
    assert find_duplicates(conn, status="pending") == []
    assert suggest(groups[0]) is None


def test_same_isbn_different_formats(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "dune.epub", title="Dune", authors=["Frank Herbert"], isbn="9780306406157")
    make_mobi(tmp_path / "usb" / "whatever.mobi", title="DUNE (Special)", authors=["Herbert, Frank"], isbn="0306406152")
    _scan_all(conn, tmp_path)
    [g] = find_duplicates(conn)
    assert "isbn" in g.reasons
    assert {c.best["format"] for c in g.contents} == {"epub", "mobi"}


def test_title_and_author_match(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="Ensaio sobre a Cegueira", authors=["José Saramago"])
    make_pdf(tmp_path / "usb" / "b.pdf", title="Ensaio Sobre a Cegueira", author="Saramago, Jose")
    _scan_all(conn, tmp_path)
    [g] = find_duplicates(conn)
    assert "title" in g.reasons


def test_fuzzy_match(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="The Lord of the Rings Fellowship of the Ring", authors=["J. R. R. Tolkien"])
    make_epub(tmp_path / "usb" / "b.epub", title="Lord of the Rings, The Fellowship of The Ring", authors=["J.R.R. Tolkien"])
    _scan_all(conn, tmp_path)
    groups = find_duplicates(conn)
    assert len(groups) == 1
    assert groups[0].reasons == {"fuzzy"}
    assert groups[0].score >= 88


def test_different_books_same_author_not_grouped(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="Ensaio sobre a Cegueira", authors=["José Saramago"])
    make_epub(tmp_path / "usb" / "b.epub", title="Memorial do Convento", authors=["José Saramago"])
    _scan_all(conn, tmp_path)
    assert find_duplicates(conn) == []


def test_not_duplicates_is_respected(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="Collected Poems", authors=["Ann Lee"])
    make_epub(tmp_path / "usb" / "b.epub", title="Collected Poems", authors=["Ann Lee"], body="other volume")
    _scan_all(conn, tmp_path)
    [g] = find_duplicates(conn)
    db.add_not_duplicates(conn, [c.sha256 for c in g.contents])
    assert find_duplicates(conn) == []


def test_kind_filter(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "usb" / "b.epub", title="Dune", authors=["Frank Herbert"], body="v2")
    _scan_all(conn, tmp_path)
    assert find_duplicates(conn, kinds=("isbn",)) == []
    assert len(find_duplicates(conn, kinds=("title",))) == 1


def test_subtitle_is_part_of_the_title(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="Harry Potter: Chamber of Secrets", authors=["J. K. Rowling"])
    make_epub(tmp_path / "usb" / "b.epub", title="Harry Potter: Prisoner of Azkaban", authors=["J. K. Rowling"])
    _scan_all(conn, tmp_path)
    assert find_duplicates(conn) == []


def test_title_punctuation_variants_match(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="The Lord of the Rings: The Fellowship of the Ring", authors=["J. R. R. Tolkien"])
    make_epub(tmp_path / "usb" / "b.epub", title="Lord of the Rings, The Fellowship of The Ring", authors=["Tolkien, J.R.R."])
    _scan_all(conn, tmp_path)
    [g] = find_duplicates(conn)
    assert g.reasons & {"title", "fuzzy"}


def test_formats_side_by_side_in_same_folder_are_flagged(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "Dune.epub", title="Dune", authors=["Frank Herbert"], isbn="9780306406157")
    make_mobi(tmp_path / "laptop" / "Dune.mobi", title="Dune", authors=["Frank Herbert"], isbn="9780306406157")
    (tmp_path / "usb").mkdir()
    _scan_all(conn, tmp_path)
    [g] = find_duplicates(conn)
    assert len(g.same_folder_formats) == 1
    assert g.same_folder_formats[0].startswith("Laptop:/") and g.same_folder_formats[0].endswith("/laptop")
    assert g.status == "pending"  # only a notice: still listed for review


def test_formats_in_different_folders_are_not_flagged(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a" / "Dune.epub", title="Dune", authors=["Frank Herbert"], isbn="9780306406157")
    make_mobi(tmp_path / "laptop" / "b" / "Dune.mobi", title="Dune", authors=["Frank Herbert"], isbn="9780306406157")
    (tmp_path / "usb").mkdir()
    make_epub(tmp_path / "laptop" / "a" / "Dune v2.epub", title="Dune", authors=["Frank Herbert"], isbn="9780306406157", body="v2")
    _scan_all(conn, tmp_path)
    [g] = find_duplicates(conn)
    assert g.same_folder_formats == []  # two EPUBs in one folder are not "several formats"


def test_suggest_prefers_epub_with_isbn_and_explains(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "dune.epub", title="Dune", authors=["Frank Herbert"], isbn="9780306406157")
    make_pdf(tmp_path / "usb" / "dune.pdf", title="Dune", author="Frank Herbert", page_text="Dune")
    _scan_all(conn, tmp_path)
    [g] = find_duplicates(conn)
    sha, why = suggest(g)
    assert next(c for c in g.contents if c.sha256 == sha).best["format"] == "epub"
    assert "EPUB format" in why and "has an ISBN" in why
    # only a proposal: nothing is decided until it is accepted
    assert g.status == "pending"
    keep_versions(conn, [sha])
    [g] = find_duplicates(conn)
    assert g.status == "decided"


def test_suggest_tie_gives_none(conn, tmp_path):
    make_epub(tmp_path / "laptop" / "a.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "usb" / "b.epub", title="Dune", authors=["Frank Herbert"], body="other")
    _scan_all(conn, tmp_path)
    [g] = find_duplicates(conn)
    assert suggest(g) is None


def _books(conn, tmp_path, *books):
    """Scan one EPUB per (title, author, isbn); returns their hashes in that order."""
    for i, (title, author, isbn) in enumerate(books):
        make_epub(tmp_path / "d" / f"{i}.epub", title=title, authors=[author], isbn=isbn, body=f"text {i}")
    scan(conn, tmp_path / "d", name="D")
    return [r["sha256"] for r in conn.execute("SELECT sha256 FROM files ORDER BY filename")]


def _groups(conn):
    return sorted(sorted(c.sha256 for c in g.contents) for g in find_duplicates(conn))


def test_join_books_marked_as_different(conn, tmp_path):
    shas = _books(conn, tmp_path, ("Dune", "Frank Herbert", None), ("Dune", "Frank Herbert", None))
    db.add_not_duplicates(conn, shas)
    assert _groups(conn) == []
    assert join_books(conn, shas) == 2
    assert _groups(conn) == [sorted(shas)]
    db.add_not_duplicates(conn, shas)  # the last choice wins
    assert _groups(conn) == []


def test_join_books_with_other_details(conn, tmp_path):
    shas = _books(conn, tmp_path, ("Dune", "Frank Herbert", None), ("scan0001", "Unknown Person", None))
    assert _groups(conn) == []
    join_books(conn, shas)
    [g] = find_duplicates(conn)
    assert g.reasons == {"joined"} and g.status == "pending"
    assert find_duplicates(conn, kinds=("title",)) == []


def test_join_needs_two_contents(conn, tmp_path):
    shas = _books(conn, tmp_path, ("Dune", "Frank Herbert", None))
    with pytest.raises(ValueError):
        join_books(conn, shas * 2)


@pytest.mark.parametrize("wrong", [0, 1, 2])
def test_separate_one_keeps_the_others_together(conn, tmp_path, wrong):
    isbn = "9780306406157"
    shas = _books(conn, tmp_path, ("Alpha", "Ann Lee", isbn), ("Beta", "Bob Ray", isbn), ("Gamma", "Cy Fox", isbn))
    assert _groups(conn) == [sorted(shas)]
    out = shas.pop(wrong)
    assert separate(conn, [out]) == 2
    assert _groups(conn) == [sorted(shas)]


def test_separate_the_one_that_held_the_others_together(conn, tmp_path):
    a, b, c = _books(conn, tmp_path, ("Alpha", "Ann Lee", None), ("Beta", "Bob Ray", None), ("Gamma", "Cy Fox", None))
    db.add_same_book(conn, [a, b])
    db.add_same_book(conn, [b, c])
    separate(conn, [b])
    assert _groups(conn) == [sorted([a, c])]


def test_separate_clears_decisions_that_lost_their_group(conn, tmp_path):
    a, b, c = _books(conn, tmp_path, *[("Dune", "Frank Herbert", None)] * 3)
    db.set_decisions(conn, [a], [b, c])
    separate(conn, [a])
    assert db.decisions(conn) == {}
    db.add_same_book(conn, [a, b, c])
    db.set_decisions(conn, [a], [b, c])
    separate(conn, [c])
    assert db.decisions(conn) == {a: "keep", b: "discard"}


def test_separate_cannot_take_the_whole_group(conn, tmp_path):
    shas = _books(conn, tmp_path, *[("Dune", "Frank Herbert", None)] * 2)
    with pytest.raises(ValueError):
        separate(conn, shas)
    assert _groups(conn) == [sorted(shas)]
