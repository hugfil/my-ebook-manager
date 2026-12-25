import json

from builders import make_epub

from shelfwise.cli import main


def test_cli_end_to_end(tmp_path, capsys):
    dbp = str(tmp_path / "c.sqlite")
    make_epub(tmp_path / "a" / "x.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "b" / "y.epub", title="Dune", authors=["Frank Herbert"], body="v2")
    assert main(["--db", dbp, "scan", str(tmp_path / "a"), "--name", "A", "-q"]) == 0
    assert main(["--db", dbp, "scan", str(tmp_path / "b"), "--name", "B", "-q"]) == 0
    capsys.readouterr()

    assert main(["--db", dbp, "dupes", "--json"]) == 0
    groups = json.loads(capsys.readouterr().out)
    assert len(groups) == 1 and len(groups[0]["versions"]) == 2
    ids = [v["files"][0]["id"] for v in groups[0]["versions"]]

    for cmd in (["volumes"], ["stats"], ["list", "dune"], ["show", str(ids[0])], ["dupes"]):
        assert main(["--db", dbp, *cmd]) == 0
    out = capsys.readouterr().out
    assert "Dune" in out

    assert main(["--db", dbp, "not-dupes", *map(str, ids)]) == 0
    capsys.readouterr()
    main(["--db", dbp, "dupes", "--json"])
    assert json.loads(capsys.readouterr().out) == []

    assert main(["--db", dbp, "same-book", *map(str, ids)]) == 0  # and back
    assert main(["--db", dbp, "same-book", str(ids[0])]) == 1
    capsys.readouterr()
    main(["--db", dbp, "dupes", "--json"])
    assert len(json.loads(capsys.readouterr().out)) == 1

    assert main(["--db", dbp, "export", str(tmp_path / "out.csv")]) == 0
    assert (tmp_path / "out.csv").read_text(encoding="utf-8-sig").count("\n") == 3


def test_cli_keep_and_undecide(tmp_path, capsys):
    dbp = str(tmp_path / "c.sqlite")
    make_epub(tmp_path / "a" / "x.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "b" / "y.epub", title="Dune", authors=["Frank Herbert"], body="v2")
    main(["--db", dbp, "scan", str(tmp_path / "a"), "--name", "A", "-q"])
    main(["--db", dbp, "scan", str(tmp_path / "b"), "--name", "B", "-q"])
    capsys.readouterr()
    main(["--db", dbp, "dupes", "--json"])
    [g] = json.loads(capsys.readouterr().out)
    first = g["versions"][0]["files"][0]["id"]

    assert main(["--db", dbp, "keep", str(first)]) == 0
    main(["--db", dbp, "dupes", "--pending", "--json"])
    assert json.loads(capsys.readouterr().out.split("\n", 1)[1]) == []
    main(["--db", dbp, "dupes", "--decided", "--json"])
    [g] = json.loads(capsys.readouterr().out)
    assert {v["decision"] for v in g["versions"]} == {"keep", "discard"}

    assert main(["--db", dbp, "undecide", str(first)]) == 0
    capsys.readouterr()
    main(["--db", dbp, "dupes", "--pending", "--json"])
    assert len(json.loads(capsys.readouterr().out)) == 1


def test_volume_rename_and_remove(tmp_path, capsys):
    from builders import make_epub
    from shelfwise import db
    from shelfwise.cli import main

    dbp = str(tmp_path / "c.sqlite")
    make_epub(tmp_path / "a" / "dune.epub", title="Dune", authors=["Frank Herbert"])
    make_epub(tmp_path / "b" / "dune.epub", title="Dune", authors=["Frank Herbert"])
    assert main(["--db", dbp, "scan", str(tmp_path / "a"), "--name", "Arquivo Mal"]) == 0
    assert main(["--db", dbp, "scan", str(tmp_path / "b"), "--name", "Other"]) == 0
    assert main(["--db", dbp, "volume", "rename", "Arquivo Mal", "other"]) == 1  # taken (any case)
    assert main(["--db", dbp, "volume", "rename", "Arquivo Mal", "  Arquivo  "]) == 0
    conn = db.connect(dbp)
    assert [r[0] for r in conn.execute("SELECT name FROM volumes ORDER BY name")] == ["Arquivo", "Other"]
    sha = conn.execute("SELECT sha256 FROM files LIMIT 1").fetchone()[0]
    conn.execute("INSERT INTO book_categories (sha256, category, source, updated_at) VALUES (?, 'Fiction', 'manual', 'x')", (sha,))
    conn.commit()
    conn.close()
    assert main(["--db", dbp, "volume", "remove", "Nope", "--yes"]) == 1
    assert main(["--db", dbp, "volume", "remove", "Other", "--yes"]) == 0
    assert "Copy of the catalog" in capsys.readouterr().out
    conn = db.connect(dbp)
    assert [r[0] for r in conn.execute("SELECT name FROM volumes")] == ["Arquivo"]
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM scans s JOIN volumes v ON v.id = s.volume_id").fetchone()[0] == \
        conn.execute("SELECT COUNT(*) FROM scans").fetchone()[0]
    assert conn.execute("SELECT category FROM book_categories").fetchone()[0] == "Fiction"
    assert (tmp_path / "b" / "dune.epub").exists()
    assert list(tmp_path.glob("c.before-remove-*.sqlite"))
