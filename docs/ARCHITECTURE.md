# PyMinion Architecture

Companion to `pyminion-explanation.md`. This captures the design decisions made so far.

## Decisions

| Topic         | Decision                                                                    |
| ------------- | --------------------------------------------------------------------------- |
| Platforms     | macOS, Windows, Linux                                                       |
| Run mode      | `uv run pyminion` (no packaging, no license yet)                            |
| Game install  | `live` only (PTS later, maybe)                                              |
| Python        | 3.13, uv + `pyproject.toml`, ruff, pytest                                   |
| GUI           | PySide6 (Qt 6, LGPL)                                                        |
| HTTP          | httpx (sync client, run on Qt worker threads)                               |
| Storage       | stdlib `sqlite3`; app dirs via `platformdirs`                               |
| XML           | `defusedxml` for the RSS feed                                               |
| Data source   | ESOUI/MMOUI v3 API (unofficial, used by Minion) + user's favorites RSS feed |
| Prices        | Tamriel Trade Centre price table (optional, when TTC is installed)          |
| Minion import | Skipped. Initial state comes from scanning the AddOns folder                |

## External data sources

### ESOUI API (`https://api.mmoui.com/v3/game/ESO/`)

No auth. Discovered from `https://api.mmoui.com/v3/globalconfig.json` -> `gameconfig.json` -> `APIFeeds`.

| Endpoint                                 | Use                                                                                                                                                                                                           |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `filelist.json` (~2.6 MB, ~3.3k entries) | Catalog: `UID`, `UIName`, `UIAuthorName`, `UIVersion`, `UIDate` (ms epoch), `UICATID`, `UIFileInfoURL`, `UIDir` (top-level folders the zip installs), `UIDownloadTotal`, `UIFavoriteTotal`, `UICompatibility` |
| `filedetails/{uid}.json`                 | `UIDownload` (direct zip URL), `UIFileName`, `UIMD5`, `UIChangeLog`, `UIDescription` (BBCode)                                                                                                                 |
| `gameconfig.json`                        | Default AddOns path per OS, current game version, library category IDs (`AddOnLibraries`: `["53"]`)                                                                                                           |
| `categorylist.json`                      | Category names for the search filter (`UICATID`, `UICATTitle`), fetched on each refresh; a failure is only logged                                                                                             |

Notes:

- **No archived versions** are exposed. Undo is possible only for versions PyMinion has kept locally.
- The update check is a single `filelist.json` fetch, compared against local state. The server sends no `ETag`/`Last-Modified` (only `Cache-Control: max-age=3600`), so it is downloaded on every refresh; the last good copy is cached as an offline fallback.
- Names and authors can contain HTML entities (`&amp;`, `&#1048;`) and are unescaped on parse.
- The API is unofficial. It is isolated in `net/esoui.py`, which validates every field and skips malformed entries.

### Favorites RSS feed

Only used to **import favorites** as tracked add-ons (`net/rss.py`). Each item links to an add-on page (`https://www.esoui.com/downloads/info{UID}-{slug}.html`, or `.../fileinfo.php?id={UID}`). We take the UID from the link, look it up in the catalog, and ignore everything else in the item. RSS 2.0 and Atom are accepted.

- Each UID is imported **once** (`rss_seen` table). Removing an imported add-on from the list in PyMinion sticks, even while it's still a favorite on ESOUI.
- New favorites are tracked as `mode='install'`, `source='rss'` and show as **Not installed**. Nothing is installed automatically.
- The import runs after the scan and matching, so favorites that are already installed are left alone and don't count as "added".
- There is no separate favorite flag inside PyMinion. The spec's "favorite, but don't download" is the **Watch** mode.
- A feed failure is reported in the status bar and doesn't stop the refresh.

### Tamriel Trade Centre

`https://{us|eu}.tamrieltradecentre.com/download/PriceTable` (`net/ttc.py`) serves `PriceTable.zip`, about 3.5 MB. It holds loose files, no folders, that belong in `AddOns/TamrielTradeCentre/`:

| File                          | Region      |
| ----------------------------- | ----------- |
| `PriceTableNA.lua`            | `us` only   |
| `PriceTableEU.lua`            | `eu` only   |
| `ItemLookUpTable_{XX}.lua` ×7 | both (same) |

The server sends no `ETag` or `Last-Modified` and answers `HEAD` with 404, so there is no cheap "has it changed?" check. TTC regenerates the tables about once a day.

`core/pricetable.py`:

1. Runs after a refresh when TTC is installed (a `TamrielTradeCentre` folder with its manifest, not a symlink), the **Update the price table once a day** setting is on, and `meta.last_ttc_update` is at least 24 hours old (or was for other regions, or is in the future). **File ▸ Update TTC Price Table** runs it any time. Installing or updating TTC itself also runs it, because the clean replace removes the price files the TTC zip doesn't ship.
2. Downloads each region's zip into a hidden staging folder inside the TTC folder (same volume), and extracts only names matching `PriceTable(NA|EU)?.lua` or `ItemLookUpTable_XX.lua` (`safezip.extract_files`; everything else in the zip is ignored). Each zip must contain its region's price file. Nothing in the TTC folder changes until every region has downloaded and checked out.
3. Moves each file into place (`os.replace`). A locked file raises the usual "exit ESO" error. The TTC add-on's own files are never touched.
4. Records `last_ttc_update` and `ttc_regions` in `meta`. An automatic update that fails only shows a status bar message; the menu item shows a dialog.

Region is a setting: North America (`us`), Europe (`eu`), or both.

## Local data

Everything PyMinion stores lives in its data directory, `platformdirs.user_data_dir("PyMinion", appauthor=False)` (`paths.data_dir()`):

| OS      | Default data directory                                              |
| ------- | ------------------------------------------------------------------- |
| macOS   | `~/Library/Application Support/PyMinion`                            |
| Windows | `%LOCALAPPDATA%\PyMinion` (`C:\Users\<you>\AppData\Local\PyMinion`) |
| Linux   | `$XDG_DATA_HOME/PyMinion`, normally `~/.local/share/PyMinion`       |

Set the `PYMINION_DATA_DIR` environment variable to use a different directory instead (tests, scratch runs, or keeping the database somewhere synced). `~` is expanded.

```text
pyminion.db          # SQLite
archive/{uid}/{UIDate}/{UIFileName}   # downloaded zips (retention = N versions); default location, a setting
cache/filelist.json  # last catalog copy + ETag
```

Downloads folder and AddOns folder are user settings. Defaults: `<data directory>/archive`, and `Elder Scrolls Online/live/AddOns` inside the user's Documents folder (`paths.default_addons_dir()`; on Linux it also checks the Steam Proton prefix).

### SQLite schema (first draft)

The authoritative schema is `src/pyminion/db/migrations/`. Differences from this draft: `tracked.uid` has no foreign key to `catalog`, so an add-on removed from ESOUI stays tracked; `installed_dir.uid` is `ON DELETE SET NULL`; `dependency` cascades with `provider`.

```sql
-- Catalog mirror of filelist.json (refreshed on each check). FTS5 for search.
CREATE TABLE catalog (
  uid INTEGER PRIMARY KEY, name TEXT, author TEXT, version TEXT, date_ms INTEGER,
  category_id INTEGER, info_url TEXT, dirs TEXT /* JSON array */, downloads INTEGER,
  favorites INTEGER, is_library INTEGER
);
CREATE VIRTUAL TABLE catalog_fts USING fts5(name, author, content='catalog', content_rowid='uid',
  tokenize='trigram');  -- substring search (0004)
CREATE TABLE category (id INTEGER PRIMARY KEY, title TEXT);  -- from categorylist.json

-- Add-ons the user cares about.
CREATE TABLE tracked (
  uid INTEGER PRIMARY KEY REFERENCES catalog(uid),
  mode TEXT NOT NULL CHECK (mode IN ('install','download_only','watch')),
  favorite INTEGER NOT NULL DEFAULT 0,  -- unused (from 0001; kept to avoid a table rebuild)
  source TEXT NOT NULL,              -- 'rss' | 'scan' | 'search' | 'dependency'
  installed_version TEXT,            -- NULL if not installed
  installed_date_ms INTEGER,         -- catalog UIDate of installed version (primary update signal)
  previous_version TEXT              -- for Undo bookkeeping
);

-- Which add-on owns which top-level folder in AddOns.
CREATE TABLE installed_dir (
  dir_name TEXT PRIMARY KEY,
  uid INTEGER REFERENCES tracked(uid)   -- NULL = unmanaged
);

-- Downloaded zips kept for Undo.
CREATE TABLE archive (
  id INTEGER PRIMARY KEY, uid INTEGER, version TEXT, date_ms INTEGER,
  file_name TEXT, path TEXT, md5 TEXT, size INTEGER, downloaded_at TEXT,
  UNIQUE (uid, version)
);

CREATE TABLE denylist (uid INTEGER, version TEXT, created_at TEXT, PRIMARY KEY (uid, version));

-- Every manifest found on disk, top-level or nested (see "Embedded libraries").
CREATE TABLE provider (
  name TEXT,              -- manifest base name, e.g. 'LibExtendedJournal'
  addon_version INTEGER,  -- ## AddOnVersion, nullable
  top_dir TEXT,           -- top-level AddOns folder it lives in, e.g. 'CharacterKnowledge'
  rel_path TEXT,          -- path of its folder relative to AddOns
  embedded INTEGER,       -- 1 if nested inside another add-on's folder
  PRIMARY KEY (rel_path)
);

-- Parsed from manifests (## DependsOn / ## OptionalDependsOn), refreshed on install/scan.
CREATE TABLE dependency (
  provider_path TEXT REFERENCES provider(rel_path),  -- the dependent manifest
  depends_on TEXT,        -- required add-on/library name (matches provider.name)
  min_version INTEGER,    -- from "Name>=123", nullable
  optional INTEGER,
  PRIMARY KEY (provider_path, depends_on)
);

-- Candidates that need the user to confirm a match during the initial scan.
CREATE TABLE match_candidate (dir_name TEXT, uid INTEGER, score REAL, PRIMARY KEY (dir_name, uid));

CREATE TABLE rss_seen (uid INTEGER PRIMARY KEY, seen_at TEXT);  -- favorites already imported
CREATE TABLE setting (key TEXT PRIMARY KEY, value TEXT);   -- JSON values
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);      -- etag, last_check, last_ttc_update
```

Settings: `rss_url`, `archive_dir`, `addons_dir`, `versions_to_keep` (default 3), `theme` (`light|dark|auto`), `ttc_region` (`us|eu|both`), `ttc_auto_update` (default on).

## Package layout

```text
src/pyminion/
  __main__.py            # entry point -> app.main()
  app.py                 # QApplication bootstrap, theme, startup flow
  paths.py               # platformdirs, AddOns default detection, path-safety helpers
  settings.py            # typed settings backed by `setting` table
  db/
    connection.py        # connect, migrations (PRAGMA user_version)
    migrations/          # NNNN_description.sql, applied in order, one transaction each
    repo.py              # queries (parameterized only)
  net/
    http.py              # httpx client: HTTPS-only, host allowlist, timeouts, size caps
    esoui.py             # filelist / filedetails / gameconfig -> dataclasses
    rss.py               # defusedxml parse -> list[uid]
    ttc.py               # TTC price table download
  core/
    manifest.py          # parse AddOn .txt/.addon manifests
    scanner.py           # scan AddOns folder, nested libs
    matcher.py           # folder -> catalog UID matching
    deps.py              # dependency graph: satisfied/missing, broken by removal, orphans, tree
    versions.py          # version string comparison
    inventory.py         # rows for the main table
    refresh.py           # fetch catalog -> scan -> match -> sync versions (worker thread)
    downloader.py        # stream to temp, MD5 verify, archive + retention
    safezip.py           # validated extraction
    installer.py         # filesystem: clean replace, remove, lock detection, crash recovery
    operations.py        # install/update/uninstall: API + archive + installer + database
    updates.py           # compare catalog vs tracked, honoring denylist
    pricetable.py        # install the TTC price table, daily schedule
  ui/
    main_window.py
    addon_table.py       # QAbstractTableModel + proxy for filtering
    search_dialog.py     # find add-ons on ESOUI: install / download only / watch
    deps_dialog.py       # dependency tree: per add-on and per library
    match_dialog.py      # confirm ambiguous matches
    settings_dialog.py
    theme.py             # light/dark/auto via QStyleHints.setColorScheme (Fusion off macOS)
    workers.py           # QRunnable + signals for background jobs (progress, exceptions)
tests/
```

`core/` and `net/` have no Qt imports, so they can be tested without a display.

## Key flows

### Startup

1. Load settings. On first run, open Settings (AddOns folder, RSS URL) and then run the **initial scan**.
2. Background: fetch `filelist.json` -> refresh `catalog`.
3. Background: fetch RSS -> add any new favorite UIDs to `tracked` (`mode='install'`, `source='rss'`).
4. Rescan the AddOns folder (pick up manual changes, refresh `dependency`).
5. Compute updates and mark rows. **Notify and wait**: nothing is installed until the user clicks Update or Update All. `download_only` add-ons with updates are downloaded automatically (download, no install).
6. If TTC is installed and `last_ttc_update` is more than 24h ago, refresh the price table (see Tamriel Trade Centre).

A **Refresh** button re-runs steps 2–6. Steps 5 and 6 are background jobs, so they wait their turn (`MainWindow.run_when_idle`).

### Initial scan / matching

For each top-level folder in AddOns that has a manifest:

1. Build an index `dir_name -> [catalog entries whose UIDir contains it]`.
2. One candidate: auto-match.
3. Several: score them (`core/matcher.py`). Signals: share of the entry's `UIDir` present locally (×2), `UIDir == [dir_name]` exactly (+1), title similarity to `UIName` (×2), catalog author appearing in the manifest `## Author` (+2), versions agree (+1.5), download count (tie-breaker only). Auto-accept when the top score beats the runner-up by ≥ 1.0; otherwise put it in `match_candidate` for the Match dialog. The user can also choose "leave unmanaged" (`installed_dir.unmanaged_confirmed`), which stops future prompts.
4. None: **unmanaged** (listed, never touched by updates, can still be uninstalled).
5. Installed version: the manifest `## Version` compared with the catalog `UIVersion` (`core/versions.py`: equal after normalizing, or equal number sequences, so `9.01` = `9.1`). If they agree we record the catalog `UIDate` as `installed_date_ms`. If not, the status is **Update available** when the local numbers are lower (`4.6.17` < `4.7`) and **Version differs** otherwise (e.g. no local version). After PyMinion installs something, `installed_date_ms` is exact. `tracked.manifest_version` remembers the last manifest version seen, so a rescan only resets these fields when the files on disk actually changed.

Measured on the dev machine: 36 folders, 28 unique matches, 8 multi-candidate (mostly patch/translation add-ons that reuse a folder name).

Only **top-level** folders are matched to catalog entries. Nested manifests (e.g. `HarvestMap/Modules/HarvestMapAD`) are never treated as separate add-ons; they are recorded only as providers.

### Embedded libraries

Add-ons often ship their own copy of a library inside their folder. For example, the Extended Journal family (Character Knowledge, Loot Log, Item Set Browser, Collectibles Tracker, Raidificator) bundles `LibExtendedJournal`, and its ESOUI page tells users *not* to install it separately. ESO scans nested folders. When several copies of the same add-on name exist, it loads the one with the highest `## AddOnVersion` (**verify this rule in-game before relying on it**).

Seen on the dev machine:

| Top-level folder     | Embedded manifests                                                                             |
| -------------------- | ---------------------------------------------------------------------------------------------- |
| `CharacterKnowledge` | `LibExtendedJournal` 205031, `LibCharacterKnowledge` 301020 (standalone copy is older, 301010) |
| `HarvestMap`         | `Libs/NodeDetection`, `Modules/HarvestMap*` (6)                                                |
| `LibMediaProvider`   | `PC/LibMediaProvider-1.0`                                                                      |

Rules:

- **Scanner** walks each top-level folder up to 3 levels deep. It records every manifest whose folder name equals its file base name in `provider` (no symlink following, depth/file-count caps).
- **Platform directives**: since Update 45 manifests can declare dependencies per platform. `PCDependsOn` / `PCOptionalDependsOn` count like `DependsOn` / `OptionalDependsOn`, since macOS, Windows and Linux all run the PC client. `ConsoleDependsOn` and the like are ignored. (Dolgubon's Lazy Writ Crafter declares LibAddonMenu-2.0 only through `PCDependsOn`.)
- **Satisfied dependency**: `depends_on` is satisfied if *any* provider (embedded or standalone) has that name and `addon_version >= min_version`. The effective version is the highest one present. A dependency is only "missing" when no provider satisfies it. Only then do we offer to install the standalone library.
- **Uninstall / update of an add-on that carries embedded libraries**: before removing or replacing it, compute which *other* add-ons are satisfied only by its embedded copies. Warn the user ("TraitBuddy relies on LibCharacterKnowledge bundled in CharacterKnowledge") and offer to install or update the standalone library first.
- **Orphaned standalone libraries**: a standalone library is orphaned when no remaining manifest requires it. `OptionalDependsOn` doesn't count: add-ons list libraries they merely integrate with there (for load order) and work without them; LibAddonMenu-2.0, for example, optionally depends on LibHarvensAddonSettings. Embedded copies are never offered for deletion separately; they go with their parent folder.
- **Informational**: flag a standalone library that is older than an embedded copy (it's shadowed) or the same version (a duplicate). Never auto-delete it.
- **Dependency tree UI** shows where each dependency is satisfied from, e.g. `LibExtendedJournal 205031 (bundled in CharacterKnowledge)`. See "Dependency tree".

### Update detection

`catalog.date_ms > tracked.installed_date_ms` (fallback: version comparison, see above) **and** `(uid, catalog.version)` is not in `denylist`. A newer version than a denylisted one is offered normally. Statuses (`core/updates.py`): Update available, Version differs, Not downloaded, Up to date, Rolled back, Downloaded, Not installed, Not on ESOUI, Needs match, Unmanaged.

### Modes

Each tracked add-on has a mode (Add-ons ▸ Mode, or the context menu):

| Mode                      | Behavior                                                                                                                                                                                                                       |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Install updates (default) | Updates are offered with Update / Update All.                                                                                                                                                                                  |
| Download only             | The latest release is downloaded to the Downloads folder automatically after each refresh (and when the mode is chosen), but never installed. Status is **Downloaded** or **Not downloaded**. Works without the AddOns folder. |
| Watch                     | Updates are shown but never offered for install.                                                                                                                                                                               |

The Mode column is blank for the default, so the exceptions stand out. "Show Downloaded Files" opens an add-on's folder in the Downloads folder.

If the AddOns folder is missing at refresh time (e.g. an unmounted drive), the scan is skipped and recorded state is kept, so add-ons aren't all treated as deleted.

### Download

1. `filedetails/{uid}` -> URL, filename, MD5 (`net/esoui.fetch_file_details`). Downloads come straight from `cdn.esoui.com` (no redirects observed).
2. If the archive already holds this version with a matching MD5, reuse it. Otherwise stream to a temp file next to its final place through the hardened client (200 MB cap), verify the MD5, then rename into `archive/{uid}/{UIDate}/{UIFileName}` (`core/downloader.py`). The release timestamp names the folder because version strings can contain anything. `archive.path` is stored relative to the archive folder.
3. After a successful install, enforce retention: keep the newest `versions_to_keep` zips per add-on, always including the installed one.

### Install (clean replace)

1. **Folder conflicts**: if a top-level folder in the zip is owned by a *different* tracked add-on (e.g. a bundle that ships its own copy of a library), stop with `FolderConflictError`. A single install asks the user and retries with `replace_conflicts=True`, which transfers ownership. Update All skips it and reports it. Unmanaged folders with the same name are simply taken over.
2. `safezip` extracts into `AddOns/.pyminion-staging-<id>/` (`core/installer.py`). Staging inside AddOns keeps every later step a same-volume rename, even when AddOns is on another drive. Hidden names are ignored by the scanner and rejected as add-on folder names.
3. The top-level folders in the zip should equal the catalog `UIDir` set. If not, it's reported as a warning.
4. Lock check: for each target folder that exists, rename it to `AddOns/.<dir>.pyminion-old`. A `PermissionError` (Windows file locks) aborts and restores everything: "If ESO is running, exit it and try again." On macOS/Linux, proceed while the game runs. Symlinked add-on folders are never replaced.
5. Move the staged folders into AddOns. On any failure, roll back by restoring the `-old` folders.
6. Delete the `-old` folders and the staging folder. Folders the previous version had that the new one doesn't are removed too (clean replace). Rescan, then `record_install` sets `installed_version`/`installed_date_ms` from the release and `previous_version` from what was installed before.
7. `recover_leftovers` runs before each install and on refresh. After a crash it deletes staging folders and either deletes each `-old` backup (if the replacement is in place) or restores it.
8. Update All installs each add-on in turn. One failure doesn't stop the rest, except a locked AddOns folder, which skips the remaining add-ons.
9. Dependency check, comparing the dependency graph before and after (`Operations._dependency_check`):
   - **Missing**: a required dependency of the installed add-on, or of any add-on it broke, with no manifest of that name at all. The window offers to install the ESOUI add-on that provides it (`source='dependency'`). The provider is the catalog entry that installs a folder of that name, preferring libraries, then single-folder downloads, then the most downloaded.
   - **Broken**: another add-on's dependency was satisfied before and isn't now, e.g. an update dropped or downgraded a bundled library copy. Reported as a warning, and offered for install if missing.
   - **Too old**: a provider exists but its `AddOnVersion` is below `DependsOn: Name>=N`. Warning only (the regular update flow fixes it).
   - A missing library that isn't on ESOUI is a warning.

This check runs *after* the install rather than before: the dependency information lives in the manifests inside the zip, and the fix (install the standalone library) is the same either way.

A banner above the table shows libraries that installed add-ons need but that aren't installed anywhere (only those found on ESOUI), with **Install Libraries…**. Optional dependencies are never reported.

### Uninstall

1. Before confirming, compute which remaining add-ons would lose a required dependency (`deps.broken_by_removal`) and list them in the confirmation ("TraitBuddy needs LibExtendedJournal (bundled in CharacterKnowledge)"). If they relied only on copies embedded in the add-ons being removed, offer **Install Library, Then Uninstall**: the standalone library is installed first, and if that fails nothing is uninstalled. If they rely on a standalone library being removed, just warn.
2. Remove the add-on's owned folders (only names recorded in `installed_dir` for that UID, validated, inside AddOns). Like install, everything is renamed aside first, so a locked file leaves AddOns untouched instead of half-deleted. The add-on stays in the list as **Not installed**, with its archive, so it can be reinstalled or rolled back; **Remove from List** stops tracking it and deletes its archived zips. Unmanaged folders can be uninstalled directly.
3. Compute standalone libraries that are now orphaned (`deps.orphaned_libraries`): libraries the removed add-ons required that no remaining manifest requires (optional dependencies ignored on both sides), transitively (a library used only by an orphaned library is orphaned too). They're re-checked against the AddOns folder after the removal, then offered: "No remaining add-on uses these libraries… Uninstall them too?". A tracked library is offered only if all of its folders are orphaned. Embedded copies are never offered; they go with their parent folder.
4. Never touch `SavedVariables`, `AddOnSettings.txt`, or anything outside the AddOns folder.

### Undo

Enabled only when an archived zip of an older, non-denylisted release exists (`repo.undo_target`: the newest archive with `date_ms < installed_date_ms`). The tooltip and confirmation show the version it will reinstall.

1. Verify the archived zip's MD5 (refuse if it is missing or damaged; nothing changes).
2. Install it (same clean-replace flow, without a network connection).
3. Add the installed release to `denylist`, using the version string as ESOUI spells it (from the archive or catalog), since that is what update detection compares. The row shows **Rolled back** until a newer release appears; Update All skips it.
4. Retention drops denylisted zips first, so the kept versions stay useful for another Undo. Undoing again goes one release further back.
5. Installing a release on purpose (e.g. reinstalling after an uninstall) removes that version from the denylist. Installing a newer release keeps older denylist entries, so a later Undo still skips them.

### Search

**Add-ons ▸ Find Add-ons…** (Ctrl+F) searches the catalog (`repo.search_catalog`):

- Every word must appear in the name or author, anywhere and in any case. Words of 3+ characters use the FTS5 index with the `trigram` tokenizer, so "addonmenu" finds `LibAddonMenu-2.0` (a word-based index can't). Shorter words fall back to `LIKE`. Each word is quoted, so FTS syntax typed by the user (`OR`, `NEAR(`, `*`, `"`) is matched literally.
- Order: names that start with the text, then names containing every word (rather than matching only the author), then the most downloaded. An empty search lists everything that passes the filters, most downloaded first.
- Filters: category, libraries only, hide add-ons already in the list. At most 300 results are shown; the dialog says when there are more.
- The "In your list" column shows Installed, Not installed, Download only or Watch.
- **Install** adds the chosen add-ons with `mode='install'`, `source='search'` and installs them (missing-library offers and folder conflicts work as usual). **Download Only** and **Watch** add them with that mode (or switch the mode of ones already listed); download-only add-ons are downloaded right away.
- Searching takes 0.1–2 ms over the 3.3k entries, so it runs on the UI thread as the user types (250 ms debounce).

### Dependency tree

**Add-ons ▸ Dependencies…**, or **Show Dependencies…** on an installed add-on, which opens with that add-on expanded. Read-only. The dialog has two tabs:

- **Add-ons**: each top-level folder, with the dependencies its manifest declares (required first, then optional). Each one shows the AddOnVersion of the copy ESO loads and where it comes from ("✓ installed", "✓ bundled in Character Knowledge", "✗ missing", "⚠ too old: needs AddOnVersion ≥ 41"). Dependencies expand into their own dependencies; a cycle is marked and not expanded. Folders that carry bundled copies list them under **Bundled**, with their own dependencies and whether ESO loads that copy.
- **Libraries**: every installed library, plus anything another add-on requires, with all of its copies and who requires it (with the minimum version) or lists it as optional. A module requiring its own add-on (HarvestMap's modules) doesn't count.
- A summary line lists missing and too-old dependencies, standalone libraries shadowed by a newer bundled copy, and same-version duplicates. **Problems only** keeps the add-ons and libraries with missing or too-old required dependencies. Shadowed and duplicate copies are informational and never acted on: the standalone copy is still needed if the add-on carrying the bundled one is removed.

The copy ESO loads is taken to be the one with the highest AddOnVersion, the standalone copy on a tie (`DepGraph.loaded`).

## Security

The threats: a hostile or compromised feed/API/CDN, malformed RSS, malicious zips (path traversal, symlinks, zip bombs), and HTML/markup injection into the UI.

- **Network**: HTTPS only. Host allowlist (`api.mmoui.com`, `cdn.esoui.com`, `www.esoui.com`, `cdn-eso.mmoui.com`, `us.` and `eu.tamrieltradecentre.com`). Every redirect hop is re-checked against the allowlist. Timeouts. Response size caps (JSON/RSS small, zips larger).
- **Integrity**: verify MD5 from `filedetails` for every add-on zip before extraction. (MD5 only catches corruption, not tampering; we rely on TLS for authenticity.) TTC publishes no checksum, so the price table relies on TLS alone; only its known `.lua` file names are ever written, and only inside the TTC folder.
- **RSS**: parse with `defusedxml` (entity declarations and external references are refused, so entity expansion and XXE fail). 2 MB cap. Accept only `esoui.com` add-on page links (`/downloads/info{UID}-….html` or `/downloads/fileinfo.php?id={UID}`). The link is never fetched: the UID is looked up in the catalog, and the feed's text is ignored.
- **API fields**: validate types. Folder names (`UIDir`, zip top-level entries, scanned dirs) must pass `paths.is_safe_dir_name`. Real add-ons use `' ! & +` and spaces, so instead of allowlisting characters it rejects path separators, control characters, characters Windows forbids (`<>:"/\|?*`), a leading `.` or space, a trailing `.` or space, Windows device names, and `SavedVariables`.
- **Zip extraction (`safezip`)**:
  - reject absolute paths, drive letters, `..` components, backslash tricks (normalize `\` to `/` first), NUL bytes
  - reject symlinks and other non-regular entries (check `external_attr` mode bits)
  - cap file count, total uncompressed size, and per-file compression ratio (zip bomb)
  - after joining, `resolved.is_relative_to(staging_root)` must hold for every path
  - never use `ZipFile.extractall`; write each member ourselves
  - `extract_files` (TTC): loose files only, written only if the whole name matches an allowlist pattern; at most 100 entries
- **Filesystem sandbox**: all writes go through a helper that resolves the path and asserts it is inside one of `{addons_dir, archive_dir, user_data_dir}`. Deletes only target folders recorded as owned (or explicitly chosen unmanaged folders), always directly under `addons_dir`, never following symlinks.
- **UI**: all remote strings shown as plain text (`Qt.TextFormat.PlainText`). Qt labels auto-detect rich text otherwise. BBCode descriptions are rendered by our own small whitelist converter, or shown as plain text. Links open only if they are on the allowlisted ESOUI hosts.
- **SQL**: parameterized queries only.

## Concurrency

Qt main thread for UI. Network and disk jobs run as `QRunnable`s on `QThreadPool` with a synchronous `httpx.Client`, and report results, progress and exceptions via signals. **One background job at a time** (refresh, install, uninstall, price table): the window is "busy" while one runs and its actions are disabled, so two jobs never touch AddOns or the database at once. Follow-up work (download-only downloads, the price table) is queued with `run_when_idle` and starts when the running job, and anything it started, has finished. Downloads are sequential for now.

SQLite connections can't be shared across threads: jobs open their own connection, and anything they need from the UI's connection (e.g. settings) is read on the UI thread before the job starts.

## Milestones

1. **Skeleton**: project setup, settings, DB + migrations, empty main window, theme switching.
2. **Read-only**: catalog fetch, scanner, manifest parser, matcher + Match dialog, add-on table with update badges and links.
3. **Write path**: hardened HTTP, downloader + archive retention, safezip, installer (install/update/update all/uninstall).
4. **Lifecycle**: Undo + denylist, download-only/watch modes, RSS import, dependency warnings, orphaned-library removal.
5. **Extras**: search dialog, TTC price table, dependency tree view.
