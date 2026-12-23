from shelfwise.normalize import (
    author_surname, book_key, find_isbns, normalize_author, normalize_isbn, normalize_title, parse_filename,
    split_authors,
)


def test_isbn10_converts_to_13():
    assert normalize_isbn("0-306-40615-2") == "9780306406157"
    assert normalize_isbn("urn:isbn:978-0-306-40615-7") == "9780306406157"


def test_isbn_with_x_check_digit():
    assert normalize_isbn("0-8044-2957-X") == "9780804429573"


def test_invalid_isbn():
    assert normalize_isbn("978-0-306-40615-8") is None
    assert normalize_isbn("urn:uuid:1234") is None
    assert normalize_isbn(None) is None


def test_find_isbns_in_text():
    text = "Copyright 2010. ISBN 978-0-306-40615-7 (hardcover)\nISBN-10: 0306406152"
    assert find_isbns(text) == ["9780306406157"]


def test_normalize_title():
    assert normalize_title("The Name of the Wind: Kingkiller Chronicle") == "name of the wind kingkiller chronicle"
    assert normalize_title("Harry Potter: Chamber of Secrets") != normalize_title("Harry Potter: Prisoner of Azkaban")
    assert normalize_title("O Memorial do Convento") == "memorial do convento"
    assert normalize_title("Ensaio sobre a Cegueira (ePub)") == "ensaio sobre a cegueira"


def test_normalize_author_order_and_accents():
    assert normalize_author("Saramago, José") == "jose saramago"
    assert normalize_author("José Saramago") == "jose saramago"


def test_book_key_ignores_author_order_and_format():
    a = book_key("Good Omens", "Terry Pratchett; Neil Gaiman")
    b = book_key("Good omens", "Gaiman, Neil & Pratchett, Terry")
    assert a == b == "good omens|gaiman,pratchett"


def test_parse_filename():
    assert parse_filename("Jose Saramago - Ensaio sobre a Cegueira (1995) [retail]") == {
        "year": 1995, "authors": "Jose Saramago", "title": "Ensaio sobre a Cegueira",
    }
    assert parse_filename("some_book_title") == {"title": "some book title"}


def test_portuguese_e_is_part_of_a_name():
    assert split_authors("Rui Costa e Silva") == ["Rui Costa e Silva"]
    assert split_authors("Rui Costa e Silva & Ana Reis") == ["Rui Costa e Silva", "Ana Reis"]
    assert author_surname("Rui Costa e Silva") == "silva"
    # for matching only, two full names joined by "e" are two people
    assert split_authors("Ana Silva e Rui Costa") == ["Ana Silva e Rui Costa"]
    assert book_key("Livro", "Ana Silva e Rui Costa") == book_key("Livro", "Ana Silva & Rui Costa")
    assert book_key("Livro", "Rui Costa e Silva") == book_key("Livro", "Costa e Silva, Rui") == "livro|silva"
