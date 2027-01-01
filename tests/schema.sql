-- The layout of JW Library's userData.db, schema 16, without its indexes for speed.
CREATE TABLE LastModified (LastModified TEXT NOT NULL);
CREATE TABLE Location (
    LocationId INTEGER NOT NULL PRIMARY KEY, BookNumber INTEGER, ChapterNumber INTEGER,
    DocumentId INTEGER, Track INTEGER, IssueTagNumber INTEGER NOT NULL DEFAULT 0, KeySymbol TEXT,
    MepsLanguage INTEGER, Type INTEGER NOT NULL, Title TEXT, Specialty TEXT, Edition TEXT,
    UNIQUE (BookNumber, ChapterNumber, KeySymbol, MepsLanguage, Type));
CREATE UNIQUE INDEX IX_Location_Media ON Location (KeySymbol, IssueTagNumber, MepsLanguage,
    DocumentId, Track, Type, COALESCE(Specialty, ''), COALESCE(Edition, ''));
CREATE TABLE UserMark (
    UserMarkId INTEGER NOT NULL PRIMARY KEY, ColorIndex INTEGER NOT NULL,
    LocationId INTEGER NOT NULL REFERENCES Location (LocationId), StyleIndex INTEGER NOT NULL,
    UserMarkGuid TEXT NOT NULL UNIQUE, Version INTEGER NOT NULL);
CREATE TABLE BlockRange (
    BlockRangeId INTEGER NOT NULL PRIMARY KEY, BlockType INTEGER NOT NULL,
    Identifier INTEGER NOT NULL, StartToken INTEGER, EndToken INTEGER,
    UserMarkId INTEGER NOT NULL REFERENCES UserMark (UserMarkId),
    CHECK (BlockType BETWEEN 1 AND 2));
CREATE TABLE Note (
    NoteId INTEGER NOT NULL PRIMARY KEY, Guid TEXT NOT NULL UNIQUE,
    UserMarkId INTEGER REFERENCES UserMark (UserMarkId),
    LocationId INTEGER REFERENCES Location (LocationId), Title TEXT, Content TEXT,
    LastModified TEXT NOT NULL, Created TEXT NOT NULL, BlockType INTEGER NOT NULL DEFAULT 0,
    BlockIdentifier INTEGER,
    CHECK ((BlockType = 0 AND BlockIdentifier IS NULL)
        OR (BlockType BETWEEN 1 AND 2 AND BlockIdentifier IS NOT NULL)));
CREATE TABLE Bookmark (
    BookmarkId INTEGER NOT NULL PRIMARY KEY,
    LocationId INTEGER NOT NULL REFERENCES Location (LocationId),
    PublicationLocationId INTEGER NOT NULL REFERENCES Location (LocationId),
    Slot INTEGER NOT NULL, Title TEXT NOT NULL, Snippet TEXT,
    BlockType INTEGER NOT NULL DEFAULT 0, BlockIdentifier INTEGER,
    UNIQUE (PublicationLocationId, Slot));
CREATE TABLE InputField (
    LocationId INTEGER NOT NULL REFERENCES Location (LocationId), TextTag TEXT NOT NULL,
    Value TEXT NOT NULL, PRIMARY KEY (LocationId, TextTag));
CREATE TABLE IndependentMedia (
    IndependentMediaId INTEGER NOT NULL PRIMARY KEY, OriginalFilename TEXT NOT NULL,
    FilePath TEXT NOT NULL UNIQUE, MimeType TEXT NOT NULL, Hash TEXT NOT NULL);
CREATE TABLE PlaylistItemAccuracy (
    PlaylistItemAccuracyId INTEGER NOT NULL PRIMARY KEY, Description TEXT NOT NULL UNIQUE);
CREATE TABLE PlaylistItem (
    PlaylistItemId INTEGER NOT NULL PRIMARY KEY, Label TEXT NOT NULL,
    StartTrimOffsetTicks INTEGER, EndTrimOffsetTicks INTEGER,
    Accuracy INTEGER NOT NULL REFERENCES PlaylistItemAccuracy (PlaylistItemAccuracyId),
    EndAction INTEGER NOT NULL, ThumbnailFilePath TEXT REFERENCES IndependentMedia (FilePath));
CREATE TABLE PlaylistItemIndependentMediaMap (
    PlaylistItemId INTEGER NOT NULL REFERENCES PlaylistItem (PlaylistItemId),
    IndependentMediaId INTEGER NOT NULL REFERENCES IndependentMedia (IndependentMediaId),
    DurationTicks INTEGER NOT NULL,
    PRIMARY KEY (PlaylistItemId, IndependentMediaId)) WITHOUT ROWID;
CREATE TABLE PlaylistItemLocationMap (
    PlaylistItemId INTEGER NOT NULL REFERENCES PlaylistItem (PlaylistItemId),
    LocationId INTEGER NOT NULL REFERENCES Location (LocationId),
    MajorMultimediaType INTEGER NOT NULL, BaseDurationTicks INTEGER,
    PRIMARY KEY (PlaylistItemId, LocationId)) WITHOUT ROWID;
CREATE TABLE PlaylistItemMarker (
    PlaylistItemMarkerId INTEGER NOT NULL PRIMARY KEY,
    PlaylistItemId INTEGER NOT NULL REFERENCES PlaylistItem (PlaylistItemId), Label TEXT NOT NULL,
    StartTimeTicks INTEGER NOT NULL, DurationTicks INTEGER NOT NULL,
    EndTransitionDurationTicks INTEGER NOT NULL, UNIQUE (PlaylistItemId, StartTimeTicks));
CREATE TABLE PlaylistItemMarkerBibleVerseMap (
    PlaylistItemMarkerId INTEGER NOT NULL REFERENCES PlaylistItemMarker (PlaylistItemMarkerId),
    VerseId INTEGER NOT NULL, PRIMARY KEY (PlaylistItemMarkerId, VerseId)) WITHOUT ROWID;
CREATE TABLE PlaylistItemMarkerParagraphMap (
    PlaylistItemMarkerId INTEGER NOT NULL REFERENCES PlaylistItemMarker (PlaylistItemMarkerId),
    MepsDocumentId INTEGER NOT NULL, ParagraphIndex INTEGER NOT NULL,
    MarkerIndexWithinParagraph INTEGER NOT NULL,
    PRIMARY KEY (PlaylistItemMarkerId, MepsDocumentId, ParagraphIndex,
        MarkerIndexWithinParagraph)) WITHOUT ROWID;
CREATE TABLE Tag (
    TagId INTEGER NOT NULL PRIMARY KEY, Type INTEGER NOT NULL, Name TEXT NOT NULL,
    UNIQUE (Type, Name));
CREATE TABLE TagMap (
    TagMapId INTEGER NOT NULL PRIMARY KEY,
    PlaylistItemId INTEGER REFERENCES PlaylistItem (PlaylistItemId),
    LocationId INTEGER REFERENCES Location (LocationId),
    NoteId INTEGER REFERENCES Note (NoteId),
    TagId INTEGER NOT NULL REFERENCES Tag (TagId), Position INTEGER NOT NULL,
    UNIQUE (TagId, Position), UNIQUE (TagId, NoteId), UNIQUE (TagId, LocationId),
    CHECK ((NoteId IS NOT NULL) + (LocationId IS NOT NULL) + (PlaylistItemId IS NOT NULL) = 1));
INSERT INTO LastModified VALUES ('2026-01-01T00:00:00Z');
INSERT INTO PlaylistItemAccuracy VALUES (1, 'Accurate'), (2, 'NeedsUserVerification');
CREATE TRIGGER TR_Insert_LastModified BEFORE INSERT ON LastModified
    BEGIN SELECT RAISE (FAIL, 'INSERT INTO LastModified not allowed'); END;
CREATE TRIGGER TR_Delete_LastModified BEFORE DELETE ON LastModified
    BEGIN SELECT RAISE (FAIL, 'DELETE FROM LastModified not allowed'); END;
CREATE TRIGGER TR_Update_Note UPDATE ON Note
    BEGIN UPDATE LastModified SET LastModified = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'); END;
