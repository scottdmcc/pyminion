-- Manifest details for folders that aren't matched to ESOUI, the user's "leave unmanaged" choice,
-- and the manifest version last seen for each tracked add-on (to notice manual changes on disk).
ALTER TABLE provider ADD COLUMN title TEXT NOT NULL DEFAULT '';
ALTER TABLE provider ADD COLUMN author TEXT NOT NULL DEFAULT '';
ALTER TABLE provider ADD COLUMN version TEXT NOT NULL DEFAULT '';
ALTER TABLE provider ADD COLUMN is_library INTEGER NOT NULL DEFAULT 0;
ALTER TABLE installed_dir ADD COLUMN unmanaged_confirmed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tracked ADD COLUMN manifest_version TEXT;
