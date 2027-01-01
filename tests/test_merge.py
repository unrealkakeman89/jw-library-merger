import hashlib
import random

import pytest
from conftest import Maker

NOTES = "SELECT Guid, Content FROM Note ORDER BY Guid"
RANGES = (
    "SELECT UserMarkGuid, ColorIndex, StartToken, EndToken FROM UserMark "
    "JOIN BlockRange USING (UserMarkId) ORDER BY UserMarkGuid, StartToken"
)


def test_references_follow_their_rows_to_new_ids(older, newer, merge):
    # Both use the same IDs for different things
    newer.offset = older.offset
    for maker, number in ((older, 111), (newer, 222)):
        location = maker.document(number)
        mark = maker.highlight(location, f"mark{number}", 0, 5)
        note = maker.note(f"note{number}", f"text{number}", location=location, mark=mark)
        maker.tag(f"tag{number}", NoteId=note)
        maker.tag("shared", NoteId=note)
    result = merge(older, newer)
    rows = result.all(
        "SELECT Guid, UserMarkGuid, l.DocumentId, group_concat(Name) FROM Note n "
        "JOIN Location l USING (LocationId) JOIN UserMark u ON u.UserMarkId = n.UserMarkId "
        "AND u.LocationId = l.LocationId JOIN TagMap USING (NoteId) "
        "JOIN (SELECT * FROM Tag ORDER BY Name) USING (TagId) GROUP BY Guid"
    )
    assert [(*r[:3], set(r[3].split(","))) for r in rows] == [
        ("note111", "mark111", 111, {"shared", "tag111"}),
        ("note222", "mark222", 222, {"shared", "tag222"}),
    ]
    assert result.conflicts == 0


@pytest.mark.parametrize("latest", ["older", "newer"])
def test_latest_note_wins_and_the_other_text_is_reported(older, newer, merge, latest):
    # A note's own time counts, not that of its backup. Time zones have to be respected.
    early, late = "2026-01-05T10:00:00+05:00", "2026-01-05T06:00:00Z"
    older.note("n", "from older", late if latest == "older" else early)
    newer.note("N", "from newer", late if latest == "newer" else early)
    result = merge(older, newer)
    assert [content for _, content in result.all(NOTES)] == [f"from {latest}"]
    assert result.conflicts == 1
    assert "from older" in result.report and "from newer" in result.report


def test_same_place_is_matched_in_every_form(older, newer, merge):
    for maker in (older, newer):
        empty = None if maker is older else 0
        maker.document(111, Title=None if maker is newer else "Title")
        bible = dict(KeySymbol="nwtsty", MepsLanguage=0, DocumentId=empty)
        maker.add("Location", BookNumber=40, ChapterNumber=5, Type=0, **bible)
        maker.add("Location", BookNumber=empty, ChapterNumber=empty, Type=1, **bible)
    result = merge(older, newer)
    assert result.all("SELECT count(*) FROM Location") == [(3,)]
    assert result.all("SELECT Title FROM Location WHERE DocumentId = 111") == [("Title",)]


def test_overlapping_highlights_of_one_color_are_joined(older, newer, merge):
    place, other_place = newer.document(1), older.document(1)
    newer.highlight(place, "a", 0, 5)
    newer.note("on b", "", mark=newer.highlight(place, "b", 10, 15), location=place)
    older.note("on c", "", mark=older.highlight(other_place, "c", 4, 11), location=other_place)
    older.highlight(other_place, "d", 14, 20)  # touches b, which c has already absorbed
    older.highlight(other_place, "e", 30, 31)
    result = merge(older, newer)
    assert result.all(RANGES) == [("a", 1, 0, 20), ("e", 1, 30, 31)]
    sql = "SELECT Guid, UserMarkGuid FROM Note JOIN UserMark USING (UserMarkId) ORDER BY Guid"
    assert result.all(sql) == [("on b", "a"), ("on c", "a")]
    assert result.conflicts == 0


def test_overlap_in_another_color_keeps_the_newer_backup(older, newer, merge):
    place, other_place = newer.document(1), older.document(1)
    newer.highlight(place, "a", 0, 5, color=1)
    older.note("n", "", mark=older.highlight(other_place, "b", 3, 9, color=2))
    older.highlight(other_place, "c", 3, 9, color=2, block=2)
    result = merge(older, newer)
    assert result.all(RANGES) == [("a", 1, 0, 5), ("c", 2, 3, 9)]
    assert result.all("SELECT count(UserMarkId) FROM Note") == [(1,)]
    assert result.conflicts == 1
    assert "green, paragraph 1 (words 3-9)" in result.report


def test_recolored_highlight(older, newer, merge):
    newer.highlight(newer.document(1), "a", 0, 5, color=3)
    older.highlight(older.document(1), "a", 0, 5, color=2)
    result = merge(newer, older)
    assert result.all(RANGES) == [("a", 3, 0, 5)]
    assert result.conflicts == 1


def test_bookmarks_move_to_a_free_slot_until_all_are_taken(older, newer, merge):
    for maker, slots in ((newer, range(9)), (older, range(3))):
        publication = maker.document(None, Type=1)
        for slot in slots:
            # Slot 0 is the same bookmark in both backups
            number = slot if slot == 0 or maker is newer else slot + 100
            maker.add(
                "Bookmark",
                LocationId=maker.document(1000 + number), PublicationLocationId=publication,
                Slot=slot, Title=f"Bookmark {number}",
            )  # fmt: skip
    result = merge(older, newer)
    titles = dict(result.all("SELECT Slot, Title FROM Bookmark"))
    assert len(titles) == 10
    assert titles[9] == "Bookmark 101"
    assert result.conflicts == 1
    assert "Bookmark 102" in result.report


def test_answers(older, newer, merge):
    for maker, values in ((older, dict(a="old", b="1")), (newer, dict(a="new", c="2"))):
        place = maker.document(1)
        for tag, value in values.items():
            maker.add("InputField", LocationId=place, TextTag=tag, Value=value)
    result = merge(older, newer)
    fields = result.all("SELECT TextTag, Value FROM InputField ORDER BY TextTag")
    assert fields == [("a", "new"), ("b", "1"), ("c", "2")]
    assert result.conflicts == 1


def test_playlists(older, newer, merge):
    for maker in (older, newer):
        shared = maker.media("shared.jpg", b"shared")
        maker.playlist_item("Both", "Shared", shared, "shared.jpg")
        maker.playlist_item("Both", "Shared", shared, "shared.jpg")  # twice on purpose
    older.playlist_item("Both", "Shared", 1, "shared.jpg")  # and a third time in this one
    # Same name, different picture
    newer.playlist_item("Both", "New", newer.media("Photo.jpg", b"new"), "Photo.jpg")
    item = older.playlist_item("Both", "Old", older.media("photo.jpg", b"old"), "photo.jpg")
    marker = older.add(
        "PlaylistItemMarker",
        PlaylistItemId=item, Label="m", StartTimeTicks=1, DurationTicks=1,
        EndTransitionDurationTicks=0,
    )  # fmt: skip
    older.add("PlaylistItemMarkerBibleVerseMap", PlaylistItemMarkerId=marker, VerseId=7)
    result = merge(older, newer)
    rows = result.all(
        "SELECT Label, ThumbnailFilePath, FilePath FROM TagMap JOIN PlaylistItem "
        "USING (PlaylistItemId) JOIN PlaylistItemIndependentMediaMap USING (PlaylistItemId) "
        "JOIN IndependentMedia USING (IndependentMediaId) ORDER BY Position"
    )
    shared = ("Shared", "shared.jpg", "shared.jpg")
    new, old = ("New", "Photo.jpg", "Photo.jpg"), ("Old", "photo_1.jpg", "photo_1.jpg")
    assert rows == [shared, shared, new, shared, old]
    assert result.files["Photo.jpg"] == b"new"
    assert result.files["photo_1.jpg"] == b"old"
    verses = "SELECT Label, VerseId FROM PlaylistItemMarkerBibleVerseMap JOIN PlaylistItemMarker"
    assert result.all(f"{verses} USING (PlaylistItemMarkerId)") == [("m", 7)]


def test_media_missing_in_one_backup_is_taken_from_the_other(older, newer, merge):
    newer.playlist_item("P", "x", newer.media("new.jpg", b"x", in_archive=False), "new.jpg")
    older.playlist_item("P", "x", older.media("old.jpg", b"x"), "old.jpg")
    result = merge(older, newer)
    assert result.files["new.jpg"] == b"x"
    assert "old.jpg" not in result.files
    assert result.all("SELECT count(*) FROM PlaylistItem") == [(1,)]


@pytest.mark.parametrize("old_is_newer", [True, False])
def test_schema_14_is_merged_into_16(tmp_path, merge, old_is_newer):
    dates = ("2026-02-01", "2026-01-01") if old_is_newer else ("2026-01-01", "2026-02-01")
    old = Maker(tmp_path / "14.jwlibrary", dates[0], schema=14)
    new = Maker(tmp_path / "16.jwlibrary", dates[1], offset=9)
    for maker in (old, new):
        maker.note(maker.path.stem, "text", location=maker.document(1))
        maker.note("same", maker.path.stem)
    new.document(2, Edition="E")
    result = merge(old, new)
    assert result.manifest["userDataBackup"]["schemaVersion"] == 16
    winner = "14" if old_is_newer else "16"
    assert result.all(NOTES) == [("14", "text"), ("16", "text"), ("same", winner)]
    assert result.all("SELECT Edition FROM Location ORDER BY DocumentId") == [(None,), ("E",)]


def test_result_is_a_valid_backup(older, newer, merge):
    result = merge(older, newer)
    info = result.manifest["userDataBackup"]
    assert info["hash"] == hashlib.sha256(result.files["userData.db"]).hexdigest()
    assert result.all("SELECT LastModified FROM LastModified") == [(info["lastModifiedDate"],)]
    assert result.files["default_thumbnail.png"] == b"default"


def fill_randomly(maker, rng):
    places = [maker.document(n) for n in rng.sample(range(8), 5)]
    document = dict(maker.db.execute("SELECT LocationId, DocumentId FROM Location"))
    marks = []
    for place in places:
        for block in range(3):
            position = 0
            while (position := position + rng.randint(1, 12)) < 30:
                end = position + rng.randint(0, 8)
                # Some highlights have the same GUID in both backups
                guid = f"{document[place]}-{block}-{position}"
                if rng.random() < 0.5:
                    guid += maker.path.stem
                color = rng.randint(1, 2)
                mark = maker.highlight(place, guid, position, end, color, block)
                marks.append((mark, place))
                position = end
    for number in rng.sample(range(40), 25):
        mark, place = rng.choice([*marks, (None, rng.choice(places)), (None, None)])
        time = f"2026-01-{rng.randint(1, 28):02}T00:00:00Z"
        note = maker.note(f"n{number:02}", f"{maker.path.stem}{number}", time, place, mark)
        for tag in rng.sample("abcd", rng.randint(0, 3)):
            maker.tag(tag, NoteId=note)


def highlighted(db):
    """Every highlighted word as (document, block, word)."""
    sql = (
        "SELECT DocumentId, Identifier, StartToken, EndToken, UserMarkId FROM BlockRange "
        "JOIN UserMark USING (UserMarkId) JOIN Location USING (LocationId)"
    )
    return [
        (document, block, word)
        for document, block, start, end, _ in db.execute(sql)
        for word in range(start, end + 1)
    ]


@pytest.mark.parametrize("seed", range(40))
def test_random_backups(older, newer, merge, seed):
    rng = random.Random(seed)
    fill_randomly(older, rng)
    fill_randomly(newer, rng)
    tags = "SELECT Guid, Name FROM TagMap JOIN Note USING (NoteId) JOIN Tag USING (TagId)"
    guids, tagged, words = set(), set(), set()
    for maker in (older, newer):
        guids |= {guid for guid, _ in maker.db.execute(NOTES)}
        tagged |= set(maker.db.execute(tags))
    words = set(highlighted(newer.db))

    result = merge(older, newer)
    assert {guid for guid, _ in result.all(NOTES)} == guids
    assert set(result.all(tags)) == tagged
    merged_words = highlighted(result.db)
    assert len(merged_words) == len(set(merged_words)), "highlights overlap"
    assert words <= set(merged_words), "the newer backup lost a highlight"
    wrong = "SELECT 1 FROM Note n JOIN UserMark u USING (UserMarkId) WHERE n.LocationId"
    assert not result.all(f"{wrong} != u.LocationId")

    # Merging an input into the result again must not add or change anything
    again = merge(result.path, older.path, "again")
    for sql in (NOTES, RANGES, tags):
        assert sorted(again.all(sql)) == sorted(result.all(sql))
