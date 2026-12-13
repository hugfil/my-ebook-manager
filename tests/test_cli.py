import json

from builders import make_epub

from ebook_manager.cli import main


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

    assert main(["--db", dbp, "export", str(tmp_path / "out.csv")]) == 0
    assert (tmp_path / "out.csv").read_text(encoding="utf-8-sig").count("\n") == 3
