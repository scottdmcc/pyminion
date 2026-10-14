-- Initial schema. See docs/ARCHITECTURE.md ("SQLite schema").

-- Mirror of the ESOUI filelist.json, replaced on each refresh.
CREATE TABLE catalog (
    uid INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    author TEXT NOT NULL,
    version TEXT NOT NULL,
    date_ms INTEGER NOT NULL,
    category_id INTEGER,
    info_url TEXT NOT NULL,
    dirs TEXT NOT NULL DEFAULT '[]',  -- JSON array of top-level folder names
    downloads INTEGER NOT NULL DEFAULT 0,
    favorites INTEGER NOT NULL DEFAULT 0,
    is_library INTEGER NOT NULL DEFAULT 0
);

-- External-content FTS index; rebuild with INSERT INTO catalog_fts(catalog_fts) VALUES ('rebuild')
-- after refreshing catalog.
CREATE VIRTUAL TABLE catalog_fts USING fts5(name, author, content='catalog', content_rowid='uid');

-- Add-ons the user cares about. No foreign key to catalog: an add-on removed from ESOUI stays tracked.
CREATE TABLE tracked (
    uid INTEGER PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('install', 'download_only', 'watch')),
    favorite INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL CHECK (source IN ('rss', 'scan', 'search', 'dependency')),
    installed_version TEXT,
    installed_date_ms INTEGER,
    previous_version TEXT
);

-- Which add-on owns which top-level folder in AddOns. uid NULL = unmanaged.
CREATE TABLE installed_dir (
    dir_name TEXT PRIMARY KEY,
    uid INTEGER REFERENCES tracked (uid) ON DELETE SET NULL
);
CREATE INDEX installed_dir_uid ON installed_dir (uid);

-- Downloaded zips kept for Undo.
CREATE TABLE archive (
    id INTEGER PRIMARY KEY,
    uid INTEGER NOT NULL,
    version TEXT NOT NULL,
    date_ms INTEGER,
    file_name TEXT NOT NULL,
    path TEXT NOT NULL,
    md5 TEXT NOT NULL,
    size INTEGER NOT NULL,
    downloaded_at TEXT NOT NULL,
    UNIQUE (uid, version)
);

CREATE TABLE denylist (
    uid INTEGER NOT NULL,
    version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (uid, version)
);

-- Every manifest found on disk, top-level or nested inside another add-on.
CREATE TABLE provider (
    rel_path TEXT PRIMARY KEY,  -- manifest folder relative to AddOns, '/'-separated
    name TEXT NOT NULL,
    addon_version INTEGER,
    top_dir TEXT NOT NULL,
    embedded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX provider_name ON provider (name);

-- DependsOn / OptionalDependsOn entries from each provider's manifest.
CREATE TABLE dependency (
    provider_path TEXT NOT NULL REFERENCES provider (rel_path) ON DELETE CASCADE,
    depends_on TEXT NOT NULL,
    min_version INTEGER,
    optional INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (provider_path, depends_on)
);
CREATE INDEX dependency_depends_on ON dependency (depends_on);

-- Ambiguous folder -> catalog matches awaiting user confirmation.
CREATE TABLE match_candidate (
    dir_name TEXT NOT NULL,
    uid INTEGER NOT NULL,
    score REAL NOT NULL,
    PRIMARY KEY (dir_name, uid)
);

CREATE TABLE setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);  -- JSON values
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
