import zipfile

import pytest

from jw_library_merger.cli import main


def fails(capsys, *args):
    assert main([str(arg) for arg in args]) == 1
    return capsys.readouterr().err


def test_existing_output_is_kept_unless_forced(older, newer, tmp_path, capsys):
    first, second, target = older.save(), newer.save(), tmp_path / "out.jwlibrary"
    target.write_text("precious")
    assert "already exists" in fails(capsys, first, second, target)
    assert target.read_text() == "precious"
    assert main([str(first), str(second), str(target), "--force"]) == 0
    assert zipfile.is_zipfile(target)


def test_inputs_are_never_the_output(older, newer, capsys):
    first, second = older.save(), newer.save()
    assert "has to be a new file" in fails(capsys, first, second, second, "--force")
    assert "same backup" in fails(capsys, first, first, first.with_name("out.jwlibrary"))


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("CREATE TABLE Extra (x)", "unknown table Extra"),
        ("ALTER TABLE Note ADD COLUMN Mood TEXT", "unknown column Note.Mood"),
        ("DROP TABLE InputField", "missing table InputField"),
        ("INSERT INTO InputField VALUES (999, 'a', 'b')", "broken links"),
    ],
)
def test_unsupported_databases_are_refused(older, newer, tmp_path, capsys, sql, message):
    older.db.execute(sql)
    target = tmp_path / "out.jwlibrary"
    assert message in fails(capsys, older.save(), newer.save(), target)
    assert not target.exists()


@pytest.mark.parametrize(
    ("schema", "manifest", "message"),
    [
        (17, {}, "newer JW Library"),
        (13, {}, "old format"),
        (16, {"type": 1}, "not a full backup"),
        (16, {"userDataBackup": None}, "no usable manifest"),
    ],
)
def test_unsupported_manifests(older, newer, tmp_path, capsys, schema, manifest, message):
    older.schema = schema
    first = older.save(**manifest)
    assert message in fails(capsys, first, newer.save(), tmp_path / "out.jwlibrary")


def test_damaged_files(older, newer, tmp_path, capsys):
    target, second = tmp_path / "out.jwlibrary", newer.save()
    text = tmp_path / "text.jwlibrary"
    text.write_text("not a zip")
    assert "damaged or not a backup" in fails(capsys, text, second, target)
    assert "Cannot open" in fails(capsys, tmp_path / "none.jwlibrary", second, target)
    first = older.save()
    content = bytearray(first.read_bytes())
    content[2000:3000] = (byte ^ 0xFF for byte in content[2000:3000])
    first.write_bytes(content)
    assert "damaged" in fails(capsys, first, second, target)


def test_unsafe_file_names_are_refused(older, newer, tmp_path, capsys):
    older.files["../evil"] = b""
    assert "unsafe name" in fails(capsys, older.save(), newer.save(), tmp_path / "out.jwlibrary")
