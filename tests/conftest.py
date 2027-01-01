import hashlib
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from jw_library_merger.cli import main

SCHEMA = (Path(__file__).parent / "schema.sql").read_text()


class Maker:
    """Builds a made-up backup. IDs start at `offset`, so they differ between backups."""

    def __init__(self, path, modified="2026-01-01T00:00:00Z", offset=1, schema=16):
        self.path, self.modified, self.schema, self.offset = path, modified, schema, offset
        self.files = {"default_thumbnail.png": b"default"}
        self.db_path = path.with_suffix(".db")
        self.db = sqlite3.connect(self.db_path)
        self.db.executescript(SCHEMA)
        if schema < 16:
            self.db.executescript(
                "DROP INDEX IX_Location_Media; ALTER TABLE Location DROP COLUMN Specialty;"
                "ALTER TABLE Location DROP COLUMN Edition;"
            )

    def add(self, table, **values):
        columns = [row[1] for row in self.db.execute(f"PRAGMA table_info({table})")]
        if columns[0] == f"{table}Id" and columns[0] not in values:
            top = self.db.execute(f"SELECT max({table}Id) FROM {table}").fetchone()[0] or 0
            values[columns[0]] = max(top + 1, self.offset)
        marks = ", ".join("?" * len(values))
        sql = f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})"
        self.db.execute(sql, tuple(values.values()))
        return values.get(f"{table}Id")

    def document(self, number, **values):
        values = dict(DocumentId=number, KeySymbol="w", MepsLanguage=0, Type=0) | values
        return self.add("Location", **values)

    def highlight(self, location, guid, start, end, color=1, block=1):
        mark = self.add(
            "UserMark",
            ColorIndex=color, LocationId=location, StyleIndex=0, UserMarkGuid=guid, Version=1,
        )  # fmt: skip
        self.add(
            "BlockRange",
            BlockType=1, Identifier=block, StartToken=start, EndToken=end, UserMarkId=mark,
        )  # fmt: skip
        return mark

    def note(self, guid, text, modified="2026-01-01T00:00:00Z", location=None, mark=None):
        return self.add(
            "Note",
            Guid=guid, Title="Title", Content=text, LastModified=modified, Created=modified,
            LocationId=location, UserMarkId=mark,
        )  # fmt: skip

    def tag(self, name, kind=1, **target):
        row = self.db.execute("SELECT TagId FROM Tag WHERE Type = ? AND Name = ?", (kind, name))
        found = row.fetchone()
        tag = found[0] if found else self.add("Tag", Type=kind, Name=name)
        sql = "SELECT ifnull(max(Position), -1) + 1 FROM TagMap WHERE TagId = ?"
        position = self.db.execute(sql, (tag,)).fetchone()[0]
        self.add("TagMap", TagId=tag, Position=position, **target)

    def media(self, name, content, in_archive=True):
        if in_archive:
            self.files[name] = content
        digest = hashlib.sha256(content).hexdigest()
        return self.add(
            "IndependentMedia",
            OriginalFilename=name, FilePath=name, MimeType="image/jpeg", Hash=digest,
        )  # fmt: skip

    def playlist_item(self, playlist, label, media_id, thumbnail):
        item = self.add(
            "PlaylistItem", Label=label, Accuracy=1, EndAction=0, ThumbnailFilePath=thumbnail
        )
        self.add(
            "PlaylistItemIndependentMediaMap",
            PlaylistItemId=item, IndependentMediaId=media_id, DurationTicks=5,
        )  # fmt: skip
        self.tag(playlist, kind=2, PlaylistItemId=item)
        return item

    def save(self, **manifest):
        self.db.execute("UPDATE LastModified SET LastModified = ?", (self.modified,))
        self.db.commit()
        self.db.close()
        content = self.db_path.read_bytes()
        info = {
            "lastModifiedDate": self.modified,
            "deviceName": "Test",
            "databaseName": "userData.db",
            "hash": hashlib.sha256(content).hexdigest(),
            "schemaVersion": self.schema,
        }
        manifest = {"name": "x", "version": 1, "type": 0, "userDataBackup": info} | manifest
        with zipfile.ZipFile(self.path, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("userData.db", content)
            for name, data in self.files.items():
                archive.writestr(name, data)
        return self.path


class Result:
    def __init__(self, path, work_dir):
        self.path = path
        self.report = path.with_suffix(".report.txt").read_text()
        with zipfile.ZipFile(path) as archive:
            self.files = {name: archive.read(name) for name in archive.namelist()}
        self.manifest = json.loads(self.files["manifest.json"])
        db_path = work_dir / f"{path.stem}-result.db"
        db_path.write_bytes(self.files["userData.db"])
        self.db = sqlite3.connect(db_path)

    def all(self, sql):
        return self.db.execute(sql).fetchall()

    @property
    def conflicts(self):
        return int(self.report.split("Conflicts: ")[1].split()[0])


@pytest.fixture
def older(tmp_path):
    return Maker(tmp_path / "older.jwlibrary", "2026-01-01T00:00:00Z")


@pytest.fixture
def newer(tmp_path):
    return Maker(tmp_path / "newer.jwlibrary", "2026-02-01T00:00:00Z", offset=50)


@pytest.fixture
def merge(tmp_path):
    def run(first, second, name="merged"):
        paths = [x.save() if isinstance(x, Maker) else x for x in (first, second)]
        before = [path.read_bytes() for path in paths]
        target = tmp_path / f"{name}.jwlibrary"
        assert main([*map(str, paths), str(target)]) == 0
        assert [path.read_bytes() for path in paths] == before
        return Result(target, tmp_path)

    return run
