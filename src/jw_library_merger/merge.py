"""Merging the databases of two backups.

The more recently changed backup is the base. Rows of the other one are added to it under new
IDs, and every reference to them is translated. Where both disagree, the base wins, except for
notes: those carry their own timestamp, so the most recently edited version wins.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .archive import TABLES, MergeError, open_db, parse_time, table_columns, write_backup

BOOKMARK_SLOTS = 10
PLAYLIST_TAG = 2
COLORS = ["grey", "yellow", "green", "blue", "red", "orange", "purple"]
BIBLE_BOOKS = (
    "Genesis|Exodus|Leviticus|Numbers|Deuteronomy|Joshua|Judges|Ruth|1 Samuel|2 Samuel|1 Kings|"
    "2 Kings|1 Chronicles|2 Chronicles|Ezra|Nehemiah|Esther|Job|Psalms|Proverbs|Ecclesiastes|"
    "Song of Solomon|Isaiah|Jeremiah|Lamentations|Ezekiel|Daniel|Hosea|Joel|Amos|Obadiah|Jonah|"
    "Micah|Nahum|Habakkuk|Zephaniah|Haggai|Zechariah|Malachi|Matthew|Mark|Luke|John|Acts|Romans|"
    "1 Corinthians|2 Corinthians|Galatians|Ephesians|Philippians|Colossians|1 Thessalonians|"
    "2 Thessalonians|1 Timothy|2 Timothy|Titus|Philemon|Hebrews|James|1 Peter|2 Peter|1 John|"
    "2 John|3 John|Jude|Revelation"
).split("|")


@dataclass
class Conflict:
    title: str
    kept: str
    dropped: str

    def __str__(self):
        kept, dropped = (text.replace("\n", "\n            ") for text in (self.kept, self.dropped))
        return f"{self.title}\n   Kept:    {kept}\n   Dropped: {dropped}"


@dataclass
class Report:
    base: str = ""
    other: str = ""
    added: Counter = field(default_factory=Counter)
    conflicts: list[Conflict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def text(self):
        lines = [f"Base (changed most recently): {self.base}", f"Merged into it: {self.other}", ""]
        lines += [f"{count} {what}" for what, count in self.added.items()] or ["Nothing to add"]
        lines += [f"\nWarning: {warning}" for warning in self.warnings]
        lines += ["", f"Conflicts: {len(self.conflicts)}"]
        lines += [f"\n{i}. {conflict}" for i, conflict in enumerate(self.conflicts, 1)]
        return "\n".join(lines) + "\n"


@dataclass
class Mark:
    """A highlight. Each range is (block type, block, first token, last token)."""

    id: int
    guid: str
    location: int
    look: tuple  # color, style
    ranges: set


def merge_backups(first, second, target, work_dir):
    """Merge two opened backups into the file `target` and return a Report."""
    base, other = (second, first) if second.modified > first.modified else (first, second)
    report = Report(str(base.path), str(other.path), warnings=first.warnings + second.warnings)

    # Build on the database with the newer layout, so that it has a column for everything.
    def has_edition(backup):
        return "Edition" in table_columns(backup.db, "Location")

    layout = other if has_edition(other) and not has_edition(base) else base
    db_path = Path(work_dir) / "userData.db"
    out = open_db(db_path)
    try:
        layout.db.backup(out)
        out.execute("BEGIN")
        if layout is not base:
            _replace_rows(out, base.db)
        merger = _Merger(out, base, other, report)
        merger.run()
        out.execute("COMMIT")
        if broken := out.execute("PRAGMA foreign_key_check").fetchall():
            raise MergeError(f"Internal error: the merge broke links in {broken[0][0]}")
    finally:
        out.close()

    info = {
        **base.manifest["userDataBackup"],
        "schemaVersion": layout.manifest["userDataBackup"]["schemaVersion"],
    }
    write_backup(target, db_path, {**base.manifest, "userDataBackup": info}, merger.files)
    return report


def _replace_rows(out, source):
    for table in TABLES:
        out.execute(f"DELETE FROM {table}")
    for table in TABLES:
        for row in source.execute(f"SELECT * FROM {table}"):
            _insert(out, table, dict(row))


def _insert(db, table, values, verb="INSERT"):
    columns = ", ".join(values)
    marks = ", ".join("?" * len(values))
    sql = f"{verb} INTO {table} ({columns}) VALUES ({marks})"
    return db.execute(sql, tuple(values.values())).lastrowid


def _location_key(row):
    """What makes two locations the same place, whichever backup they are in."""
    if row["BookNumber"]:
        names = ("BookNumber", "ChapterNumber", "KeySymbol", "MepsLanguage", "Type")
        return tuple(row[name] or None for name in names)
    return (
        row["KeySymbol"] or None,
        row["IssueTagNumber"],
        row["MepsLanguage"],
        row["DocumentId"] or None,
        row["Track"],
        row["Type"],
        row.get("Specialty") or "",
        row.get("Edition") or "",
    )


def _overlap(a, b):
    """Whether two highlight ranges share text. A missing token means an open end."""
    return (
        a[:2] == b[:2]
        and (a[2] or 0) <= (b[3] if b[3] is not None else float("inf"))
        and (b[2] or 0) <= (a[3] if a[3] is not None else float("inf"))
    )


def _join_ranges(ranges):
    """Replace overlapping ranges by one that covers them."""
    joined = []
    for new in sorted(ranges, key=lambda r: (r[0], r[1], r[2] or 0)):
        if joined and _overlap(joined[-1], new):
            last = joined[-1]
            end = None if None in (last[3], new[3]) else max(last[3], new[3])
            joined[-1] = (*last[:3], end)
        else:
            joined.append(new)
    return set(joined)


class _Merger:
    def __init__(self, out, base, other, report):
        self.out = out
        self.base = base
        self.other = other
        self.report = report
        self.files = {name: (base, name) for name in base.files}
        # For each table: ID in the other backup -> ID in the result
        self.ids = defaultdict(dict)

    def run(self):
        self.locations()
        self.tags()
        self.media()
        self.highlights()
        self.notes()
        self.bookmarks()
        self.input_fields()
        self.playlist_items()
        self.tag_maps()

    def rows(self, table, db=None):
        return [dict(row) for row in (db or self.other.db).execute(f"SELECT * FROM {table}")]

    def add(self, table, row, **changes):
        """Insert a row of the other backup under a new ID."""
        key = f"{table}Id"
        new_id = _insert(self.out, table, {k: v for k, v in row.items() if k != key} | changes)
        self.ids[table][row[key]] = new_id
        return new_id

    def conflict(self, title, kept, dropped):
        self.report.conflicts.append(Conflict(title, kept, dropped))

    def place(self, location_id):
        """Describe a location of the result for the report."""
        if location_id is None:
            return "no publication"
        sql = "SELECT * FROM Location WHERE LocationId = ?"
        row = self.out.execute(sql, (location_id,)).fetchone()
        parts = [row["KeySymbol"] or "media"]
        if row["IssueTagNumber"]:
            parts.append(f"issue {row['IssueTagNumber']}")
        if book := row["BookNumber"]:
            name = BIBLE_BOOKS[book - 1] if 0 < book <= len(BIBLE_BOOKS) else f"book {book}"
            parts.append(f"{name} {row['ChapterNumber'] or ''}".strip())
        elif row["DocumentId"]:
            parts.append(f"document {row['DocumentId']}")
        if row["Title"] and row["Title"] not in parts:
            parts.append(f'"{row["Title"]}"')
        return ", ".join(parts)

    def locations(self):
        known = {}
        for row in self.rows("Location", self.out):
            known.setdefault(_location_key(row), row)
        for row in self.rows("Location"):
            match = known.get(_location_key(row))
            if not match:
                new_id = self.add("Location", row)
                known[_location_key(row)] = row | {"LocationId": new_id}
                continue
            self.ids["Location"][row["LocationId"]] = match["LocationId"]
            if row["Title"] and not match["Title"]:
                sql = "UPDATE Location SET Title = ? WHERE LocationId = ?"
                self.out.execute(sql, (row["Title"], match["LocationId"]))
                match["Title"] = row["Title"]

    def tags(self):
        known = {(row["Type"], row["Name"]): row["TagId"] for row in self.rows("Tag", self.out)}
        for row in self.rows("Tag"):
            if (match := known.get((row["Type"], row["Name"]))) is not None:
                self.ids["Tag"][row["TagId"]] = match
            else:
                self.add("Tag", row)
                self.report.added["tags or playlists added"] += 1

    def media(self):
        self.media_paths = {}
        known = {row["Hash"]: row for row in self.rows("IndependentMedia", self.out)}
        # Phones and Windows ignore case in file names, so names must differ by more than that.
        taken = {name.lower() for name in self.files}
        taken |= {row["FilePath"].lower() for row in known.values()}
        media = self.rows("IndependentMedia")
        for row in media:
            source = row["FilePath"]
            match = known.get(row["Hash"])
            if not match:
                name, number = source, 1
                while name.lower() in taken:
                    path = Path(source)
                    name, number = f"{path.stem}_{number}{path.suffix}", number + 1
                taken.add(name.lower())
                new_id = self.add("IndependentMedia", row, FilePath=name)
                match = row | {"IndependentMediaId": new_id, "FilePath": name}
                known[row["Hash"]] = match
            self.ids["IndependentMedia"][row["IndependentMediaId"]] = match["IndependentMediaId"]
            self.media_paths[source] = match["FilePath"]
            if match["FilePath"] not in self.files and source in self.other.files:
                self.files[match["FilePath"]] = (self.other, source)

        for row in self.rows("IndependentMedia", self.out):
            if row["FilePath"] not in self.files:
                self.report.warnings.append(
                    f"The playlist file {row['OriginalFilename']} is in neither backup, "
                    "only its entry."
                )
        # Files that no table mentions, such as the default thumbnail
        for name in self.other.files - {row["FilePath"] for row in media}:
            if name.lower() not in taken:
                self.files[name] = (self.other, name)

    def _read_marks(self, db):
        ranges = defaultdict(set)
        for row in db.execute("SELECT * FROM BlockRange"):
            ranges[row["UserMarkId"]].add(
                (row["BlockType"], row["Identifier"], row["StartToken"], row["EndToken"])
            )
        return [
            Mark(
                row["UserMarkId"],
                row["UserMarkGuid"].lower(),
                row["LocationId"],
                (row["ColorIndex"], row["StyleIndex"]),
                ranges[row["UserMarkId"]],
            )
            for row in db.execute("SELECT * FROM UserMark")
        ]

    def _write_ranges(self, mark_id, ranges):
        for kind, block, start, end in sorted(ranges, key=lambda r: (r[0], r[1], r[2] or 0)):
            values = dict(BlockType=kind, Identifier=block, StartToken=start, EndToken=end)
            _insert(self.out, "BlockRange", values | {"UserMarkId": mark_id})

    def highlights(self):
        marks = self._read_marks(self.out)
        by_guid = {mark.guid: mark for mark in marks}
        by_location = defaultdict(list)
        for mark in marks:
            by_location[mark.location].append(mark)
        rows = {row["UserMarkId"]: row for row in self.rows("UserMark")}
        mapped = self.ids["UserMark"]

        for mark in self._read_marks(self.other.db):
            location = self.ids["Location"][mark.location]
            if same := by_guid.get(mark.guid):
                mapped[mark.id] = same.id
                covered = same.look == mark.look and same.ranges == _join_ranges(
                    same.ranges | mark.ranges
                )
                if not covered:
                    title = f"Highlight changed in one backup: {self.place(same.location)}"
                    self.conflict(title, _describe_mark(same), _describe_mark(mark))
                continue

            touching = [
                kept
                for kept in by_location[location]
                if any(_overlap(a, b) for a in kept.ranges for b in mark.ranges)
            ]
            if not touching:
                self.add("UserMark", rows[mark.id], LocationId=location)
                self._write_ranges(mapped[mark.id], mark.ranges)
                self.report.added["highlights added"] += 1
                continue

            # The app does not allow highlights to overlap. The same look can be joined.
            kept = touching[0]
            mapped[mark.id] = kept.id
            if any(t.look != mark.look for t in touching):
                described = "; ".join(_describe_mark(t) for t in touching)
                title = f"Overlapping highlights: {self.place(location)}"
                self.conflict(title, described, _describe_mark(mark))
                continue
            joined = _join_ranges(mark.ranges.union(*(t.ranges for t in touching)))
            if len(touching) == 1 and joined == kept.ranges:
                continue
            for absorbed in touching[1:]:
                by_location[location].remove(absorbed)
                by_guid[absorbed.guid] = kept
                sql = "UPDATE Note SET UserMarkId = ? WHERE UserMarkId = ?"
                self.out.execute(sql, (kept.id, absorbed.id))
                mapped.update({k: kept.id for k, v in mapped.items() if v == absorbed.id})
            for mark_id in (t.id for t in touching):
                self.out.execute("DELETE FROM BlockRange WHERE UserMarkId = ?", (mark_id,))
                if mark_id != kept.id:
                    self.out.execute("DELETE FROM UserMark WHERE UserMarkId = ?", (mark_id,))
            kept.ranges = joined
            self._write_ranges(kept.id, joined)
            self.report.added["highlights joined with an overlapping one"] += 1

    def notes(self):
        known = {row["Guid"].lower(): row for row in self.rows("Note", self.out)}
        for row in self.rows("Note"):
            links = {
                "UserMarkId": self.ids["UserMark"].get(row["UserMarkId"]),
                "LocationId": self.ids["Location"].get(row["LocationId"]),
            }
            match = known.get(row["Guid"].lower())
            if not match:
                self.add("Note", row, **links)
                self.report.added["notes added"] += 1
                continue
            note_id = self.ids["Note"][row["NoteId"]] = match["NoteId"]
            newer = parse_time(row["LastModified"]) > parse_time(match["LastModified"])
            kept, dropped = (row, match) if newer else (match, row)
            if newer:
                values = row | links | {"NoteId": note_id, "Guid": match["Guid"]}
                assignments = ", ".join(f"{column} = :{column}" for column in values)
                self.out.execute(f"UPDATE Note SET {assignments} WHERE NoteId = :NoteId", values)
                self.report.added["notes updated to a newer version"] += 1
            if _note_text(kept) != _note_text(dropped):
                place = self.place(links["LocationId"] if newer else match["LocationId"])
                self.conflict(
                    f"Note edited differently: {place}", _show_note(kept), _show_note(dropped)
                )

    def bookmarks(self):
        slots = defaultdict(dict)
        for row in self.rows("Bookmark", self.out):
            slots[row["PublicationLocationId"]][row["Slot"]] = row
        for row in self.rows("Bookmark"):
            row["LocationId"] = self.ids["Location"][row["LocationId"]]
            publication = self.ids["Location"][row["PublicationLocationId"]]
            row["PublicationLocationId"] = publication
            used = slots[publication]
            spot = ("LocationId", "BlockType", "BlockIdentifier")
            if any(all(row[c] == other[c] for c in spot) for other in used.values()):
                continue
            free = [slot for slot in range(BOOKMARK_SLOTS) if slot not in used]
            if row["Slot"] in used:
                if not free:
                    self.conflict(
                        f"No free bookmark slot: {self.place(publication)}",
                        f"the {len(used)} bookmarks already there",
                        f"{row['Title']} ({self.place(row['LocationId'])}) {row['Snippet'] or ''}",
                    )
                    continue
                row["Slot"] = free[0]
                self.report.added["bookmarks moved to a free slot"] += 1
            used[row["Slot"]] = row
            self.add("Bookmark", row)
            self.report.added["bookmarks added"] += 1

    def input_fields(self):
        known = {
            (row["LocationId"], row["TextTag"]): row["Value"]
            for row in self.rows("InputField", self.out)
        }
        for row in self.rows("InputField"):
            row["LocationId"] = self.ids["Location"][row["LocationId"]]
            key = (row["LocationId"], row["TextTag"])
            if key not in known:
                known[key] = row["Value"]
                _insert(self.out, "InputField", row)
                self.report.added["answers added"] += 1
            elif known[key] != row["Value"]:
                title = f"Different answers: {self.place(key[0])}, field {key[1]}"
                self.conflict(title, known[key], row["Value"])

    def _playlist_contents(self, db, translate):
        """Everything that defines each playlist item, as it has no ID shared between backups."""
        maps = {name: defaultdict(list) for name in ("location", "media", "marker", "playlist")}
        for row in self.rows("PlaylistItemLocationMap", db):
            location = translate("Location", row["LocationId"])
            maps["location"][row["PlaylistItemId"]].append((location, row["MajorMultimediaType"]))
        for row in self.rows("PlaylistItemIndependentMediaMap", db):
            media = translate("IndependentMedia", row["IndependentMediaId"])
            maps["media"][row["PlaylistItemId"]].append((media, row["DurationTicks"]))
        details = defaultdict(list)
        for table in ("PlaylistItemMarkerBibleVerseMap", "PlaylistItemMarkerParagraphMap"):
            for row in self.rows(table, db):
                details[row.pop("PlaylistItemMarkerId")].append((table, *row.values()))
        for row in self.rows("PlaylistItemMarker", db):
            detail = tuple(sorted(details[row.pop("PlaylistItemMarkerId")]))
            maps["marker"][row.pop("PlaylistItemId")].append((*row.values(), detail))
        sql = (
            "SELECT PlaylistItemId, TagId FROM TagMap JOIN Tag USING (TagId) "
            f"WHERE PlaylistItemId IS NOT NULL AND Type = {PLAYLIST_TAG}"
        )
        for item, tag in db.execute(sql):
            maps["playlist"][item].append(translate("Tag", tag))

        sql = "SELECT * FROM PlaylistItem JOIN PlaylistItemAccuracy ON Accuracy = "
        for row in db.execute(f"{sql} PlaylistItemAccuracyId ORDER BY PlaylistItemId").fetchall():
            item = row["PlaylistItemId"]
            own = ("Label", "StartTrimOffsetTicks", "EndTrimOffsetTicks", "EndAction")
            related = (tuple(sorted(values[item])) for values in maps.values())
            yield item, (*(row[c] for c in own), row["Description"], *related)

    def playlist_items(self):
        # A playlist can hold the same item twice, so each item can only be matched once.
        known = defaultdict(list)
        for item, contents in self._playlist_contents(self.out, lambda _, row_id: row_id):
            known[contents].append(item)
        mapped = self.ids["PlaylistItem"]
        contents_of = self._playlist_contents(
            self.other.db, lambda table, row_id: self.ids[table][row_id]
        )
        for item, contents in contents_of:
            if known[contents]:
                mapped[item] = known[contents].pop(0)
        matched = set(mapped)

        accuracies = {
            row["Description"]: row["PlaylistItemAccuracyId"]
            for row in self.rows("PlaylistItemAccuracy", self.out)
        }
        for row in self.rows("PlaylistItemAccuracy"):
            if row["Description"] in accuracies:
                match = accuracies[row["Description"]]
                self.ids["PlaylistItemAccuracy"][row["PlaylistItemAccuracyId"]] = match
            else:
                self.add("PlaylistItemAccuracy", row)

        for row in self.rows("PlaylistItem"):
            if row["PlaylistItemId"] not in matched:
                accuracy = self.ids["PlaylistItemAccuracy"][row["Accuracy"]]
                thumbnail = self.media_paths.get(row["ThumbnailFilePath"])
                self.add("PlaylistItem", row, Accuracy=accuracy, ThumbnailFilePath=thumbnail)
                self.report.added["playlist items added"] += 1

        for table, target in (
            ("PlaylistItemLocationMap", "Location"),
            ("PlaylistItemIndependentMediaMap", "IndependentMedia"),
        ):
            for row in self.rows(table):
                if row["PlaylistItemId"] not in matched:
                    row["PlaylistItemId"] = mapped[row["PlaylistItemId"]]
                    row[f"{target}Id"] = self.ids[target][row[f"{target}Id"]]
                    _insert(self.out, table, row, "INSERT OR IGNORE")
        for row in self.rows("PlaylistItemMarker"):
            if row["PlaylistItemId"] not in matched:
                self.add("PlaylistItemMarker", row, PlaylistItemId=mapped[row["PlaylistItemId"]])
        for table in ("PlaylistItemMarkerBibleVerseMap", "PlaylistItemMarkerParagraphMap"):
            for row in self.rows(table):
                marker = self.ids["PlaylistItemMarker"].get(row["PlaylistItemMarkerId"])
                if marker is not None:
                    _insert(self.out, table, row | {"PlaylistItemMarkerId": marker})

    def tag_maps(self):
        targets = ("NoteId", "LocationId", "PlaylistItemId")
        known, last = set(), defaultdict(lambda: -1)
        for row in self.rows("TagMap", self.out):
            known.add((row["TagId"], *(row[c] for c in targets)))
            last[row["TagId"]] = max(last[row["TagId"]], row["Position"])
        for row in sorted(self.rows("TagMap"), key=lambda r: (r["TagId"], r["Position"])):
            tag = self.ids["Tag"][row["TagId"]]
            links = {c: self.ids[c.removesuffix("Id")].get(row[c]) for c in targets}
            key = (tag, *links.values())
            if key not in known:
                known.add(key)
                last[tag] += 1
                self.add("TagMap", row, TagId=tag, Position=last[tag], **links)


def _describe_mark(mark):
    color = mark.look[0]
    name = COLORS[color] if 0 <= color < len(COLORS) else f"color {color}"
    blocks = ", ".join(
        f"{'verse' if kind == 2 else 'paragraph'} {block} (words {start}-{end})"
        for kind, block, start, end in sorted(mark.ranges, key=lambda r: (r[0], r[1], r[2] or 0))
    )
    return f"{name}, {blocks}"


def _note_text(row):
    return (row["Title"] or "", row["Content"] or "")


def _show_note(row):
    return f"[{row['LastModified']}] {row['Title'] or '(no title)'}\n{row['Content'] or ''}".strip()
