"""Reading and writing .jwlibrary files.

A backup is a ZIP archive holding manifest.json, a SQLite database and the media
files that playlists use.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
import zlib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

MANIFEST = "manifest.json"
MIN_SCHEMA, MAX_SCHEMA = 14, 16

# Every table and column the merge knows how to carry over. Anything else makes a
# backup unsupported, because merging it would silently lose data.
TABLES = {
    "Location": "LocationId BookNumber ChapterNumber DocumentId Track IssueTagNumber KeySymbol "
    "MepsLanguage Type Title Specialty Edition",
    "Tag": "TagId Type Name",
    "IndependentMedia": "IndependentMediaId OriginalFilename FilePath MimeType Hash",
    "PlaylistItemAccuracy": "PlaylistItemAccuracyId Description",
    "UserMark": "UserMarkId ColorIndex LocationId StyleIndex UserMarkGuid Version",
    "BlockRange": "BlockRangeId BlockType Identifier StartToken EndToken UserMarkId",
    "Note": "NoteId Guid UserMarkId LocationId Title Content LastModified Created BlockType "
    "BlockIdentifier",
    "Bookmark": "BookmarkId LocationId PublicationLocationId Slot Title Snippet BlockType "
    "BlockIdentifier",
    "InputField": "LocationId TextTag Value",
    "PlaylistItem": "PlaylistItemId Label StartTrimOffsetTicks EndTrimOffsetTicks Accuracy "
    "EndAction ThumbnailFilePath",
    "PlaylistItemIndependentMediaMap": "PlaylistItemId IndependentMediaId DurationTicks",
    "PlaylistItemLocationMap": "PlaylistItemId LocationId MajorMultimediaType BaseDurationTicks",
    "PlaylistItemMarker": "PlaylistItemMarkerId PlaylistItemId Label StartTimeTicks "
    "DurationTicks EndTransitionDurationTicks",
    "PlaylistItemMarkerBibleVerseMap": "PlaylistItemMarkerId VerseId",
    "PlaylistItemMarkerParagraphMap": "PlaylistItemMarkerId MepsDocumentId ParagraphIndex "
    "MarkerIndexWithinParagraph",
    "TagMap": "TagMapId PlaylistItemId LocationId NoteId TagId Position",
}
TABLES = {table: set(columns.split()) for table, columns in TABLES.items()}
OPTIONAL_COLUMNS = {"Specialty", "Edition"}  # added to Location in schema 16
# LastModified is rewritten on save; the others are bookkeeping of the Android and iOS apps.
OTHER_TABLES = {"LastModified", "android_metadata", "grdb_migrations"}


class MergeError(Exception):
    """A problem to show to the user as is."""


def parse_time(text):
    """Parse a timestamp from a backup. Unreadable ones count as very old."""
    try:
        time = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=UTC)
    return time if time.tzinfo else time.replace(tzinfo=UTC)


def table_columns(db, table):
    return {row["name"] for row in db.execute(f'PRAGMA table_info("{table}")')}


def open_db(path):
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def sha256(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class Backup:
    """An opened backup. Works on a temporary copy, so the original is never changed."""

    def __init__(self, path):
        self.path = Path(path)
        self.warnings = []
        self.zip = self.db = None
        self._tmp = tempfile.TemporaryDirectory(prefix="jwlmerge-")
        try:
            self._open()
        except BaseException as error:
            self.close()
            if isinstance(error, (zipfile.BadZipFile, sqlite3.DatabaseError, zlib.error)):
                raise MergeError(f"{self.path.name} is damaged or not a backup: {error}") from error
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.db:
            self.db.close()
        if self.zip:
            self.zip.close()
        self._tmp.cleanup()

    def _open(self):
        name = self.path.name
        try:
            self.zip = zipfile.ZipFile(self.path)
        except OSError as error:
            raise MergeError(f"Cannot open {self.path}: {error.strerror}") from error

        members = [info.filename for info in self.zip.infolist() if not info.is_dir()]
        for member in members:
            if PurePosixPath(member).is_absolute() or ".." in member.replace("\\", "/").split("/"):
                raise MergeError(f"{name} contains a file with an unsafe name: {member}")

        try:
            self.manifest = json.loads(self.zip.read(MANIFEST))
            info = self.manifest["userDataBackup"]
            db_name, schema = info["databaseName"], int(info["schemaVersion"])
        except (KeyError, TypeError, ValueError) as error:
            raise MergeError(f"{name} is not a JW Library backup (no usable manifest)") from error
        if db_name not in members:
            raise MergeError(f"{name} has no database")
        if self.manifest.get("type", 0) != 0:
            raise MergeError(f"{name} is not a full backup (is it an exported playlist?)")
        if self.manifest.get("version", 1) != 1 or schema > MAX_SCHEMA:
            raise MergeError(f"{name} comes from a newer JW Library than this program supports")
        # Some app versions wrote 0. The table check below decides in that case.
        if 0 < schema < MIN_SCHEMA:
            raise MergeError(
                f"{name} is in an old format. Restore it in an up-to-date JW Library, "
                "then create a new backup there"
            )

        # A leftover write-ahead log holds the latest changes. SQLite picks it up by its name.
        self.db_path = Path(self._tmp.name) / "userData.db"
        for suffix in ("", "-wal"):
            if db_name + suffix in members:
                with (
                    self.zip.open(db_name + suffix) as source,
                    open(f"{self.db_path}{suffix}", "wb") as target,
                ):
                    shutil.copyfileobj(source, target)
        if str(info.get("hash")).lower() != sha256(self.db_path):
            self.warnings.append(
                f"{name}: the database does not match its checksum. It may have been edited by "
                "another program; its contents passed the other checks."
            )
        internal = {MANIFEST, db_name, db_name + "-wal", db_name + "-shm"}
        self.files = {member for member in members if member not in internal}

        self.db = open_db(self.db_path)
        self._check_db()
        row = self.db.execute("SELECT LastModified FROM LastModified").fetchone()
        self.modified = parse_time(row[0] if row else info.get("lastModifiedDate"))

    def _check_db(self):
        name = self.path.name
        if (result := self.db.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
            raise MergeError(f"The database in {name} is damaged: {result}")
        found = {
            row[0]
            for row in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite~_%'"
                " ESCAPE '~'"
            )
        }
        problems = [f"missing table {t}" for t in sorted({*TABLES, "LastModified"} - found)]
        problems += [f"unknown table {t}" for t in sorted(found - TABLES.keys() - OTHER_TABLES)]
        for table in sorted(TABLES.keys() & found):
            columns = table_columns(self.db, table)
            missing = TABLES[table] - columns - OPTIONAL_COLUMNS
            problems += [f"missing column {table}.{c}" for c in sorted(missing)]
            problems += [f"unknown column {table}.{c}" for c in sorted(columns - TABLES[table])]
        if problems:
            raise MergeError(f"{name} has an unsupported database layout: {', '.join(problems)}")
        if broken := self.db.execute("PRAGMA foreign_key_check").fetchall():
            tables = ", ".join(sorted({row[0] for row in broken}))
            raise MergeError(f"The database in {name} has broken links between rows in: {tables}")


def write_backup(target, db_path, manifest, files):
    """Write a backup. `files` maps each name in the archive to its (Backup, name) source."""
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with closing(open_db(db_path)) as db:
        db.execute("UPDATE LastModified SET LastModified = ?", (now,))
        db.execute("VACUUM")
    # Closing folds the write-ahead log into the database, so the file is now complete.
    info = {
        **manifest["userDataBackup"],
        "lastModifiedDate": now,
        "deviceName": "jw-library-merger",
        "databaseName": "userData.db",
        "hash": sha256(db_path),
    }
    manifest = {**manifest, "name": target.stem, "creationDate": now, "userDataBackup": info}

    # Write next to the target and rename, so a failure never leaves half a backup behind.
    handle, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".jwlmerge-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as out:
            out.writestr(MANIFEST, json.dumps(manifest, separators=(",", ":")))
            out.write(db_path, "userData.db")
            for name, (backup, member) in sorted(files.items()):
                with backup.zip.open(member) as source, out.open(name, "w", force_zip64=True) as to:
                    shutil.copyfileobj(source, to)
        Backup(tmp_name).close()  # the result has to pass the same checks as the inputs
        os.replace(tmp_name, target)
    except BaseException:
        os.unlink(tmp_name)
        raise
