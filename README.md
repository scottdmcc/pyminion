# PyMinion

A cross-platform add-on manager for The Elder Scrolls Online, built on [ESOUI](https://www.esoui.com).

ESOUI is where nearly all ESO add-ons live. Its companion app, Minion, tracks the add-ons you use and installs their updates, but it's built on old Java/JavaFX libraries that don't run on Apple Silicon Macs. PyMinion does the same job in Python and Qt, on macOS, Windows and Linux.

## Features

- **Your add-ons in one list**: everything in your AddOns folder, matched to its ESOUI page, with installed and latest versions, author, and a status (Update available, Up to date, Not installed, and so on). Double-click a row to open its ESOUI page.
- **Updates on your terms**: PyMinion checks ESOUI at startup and whenever you click Refresh, then waits. Nothing is installed until you click **Update** or **Update All**.
- **Modes per add-on**: install updates (the default), **Download only** (keep the latest zip without installing it), or **Watch** (just show when an update comes out).
- **Undo**: if a new version is broken, reinstall the previous one. The broken version is skipped until the author releases a newer one.
- **Uninstall**: removes the add-on's folders, warns if another add-on depends on it, and offers to remove libraries nothing uses anymore.
- **Find add-ons** on ESOUI by name or author, then install, download, or watch them.
- **Favorites import**: add-ons you favorite on ESOUI are added to your list from your favorites RSS feed.
- **Library dependencies**: PyMinion reads each add-on's manifest and offers to install required libraries you're missing, including when a library was only available because another add-on bundled a copy. **Dependencies…** shows the full tree.
- **Tamriel Trade Centre prices**: if the TTC add-on is installed, its price table is updated once a day.
- **Light, dark, or system theme.**

PyMinion never touches your `SavedVariables` (your add-on settings), and it keeps the last few downloaded versions of each add-on so Undo works offline.

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.13 for you if needed)
- The ESO PC client (the `live` server) on macOS, Windows, or Linux (Steam/Proton)

## Running

```sh
uv run pyminion
```

On first launch PyMinion asks for its settings, then scans your AddOns folder and matches each add-on to ESOUI. If a folder could belong to more than one ESOUI add-on (patches and translations often reuse folder names), a banner asks you to choose; you can also leave a folder unmanaged.

## Using PyMinion

| To                                | Do this                                                                                          |
| --------------------------------- | ------------------------------------------------------------------------------------------------ |
| Check for updates                 | **Refresh** (Ctrl+R; ⌘R on macOS). Also runs at startup.                                         |
| Update one or a few add-ons       | Select them, then **Update** (Ctrl+U)                                                            |
| Update everything                 | **Update All** (Ctrl+Shift+U)                                                                    |
| Go back to the previous version   | Select it, then **Undo Update**. Needs an older version saved in your Downloads folder.          |
| Remove an add-on                  | **Uninstall…**. It stays in the list as Not installed; **Remove from List** forgets it entirely. |
| Find something new                | **Find Add-ons…** (Ctrl+F)                                                                       |
| Download only, or just watch      | Add-ons ▸ **Mode**, or right-click                                                               |
| See what needs what               | Add-ons ▸ **Dependencies…**, or right-click ▸ **Show Dependencies…**                             |
| Update TTC prices now             | File ▸ **Update TTC Price Table**                                                                |
| Open the saved zips for an add-on | Right-click ▸ **Show Downloaded Files**                                                          |

On Windows, ESO can lock files in AddOns while it runs. If an update hits a locked file, PyMinion tells you to exit the game and leaves the add-on as it was. On macOS and Linux you can update while playing; the changes apply after `/reloadui` or a restart.

## Settings

| Setting                           | What it's for                                                                                                                                    |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| RSS feed URL                      | Your ESOUI favorites feed (a link like `https://www.esoui.com/rss/myfav-12345.xml`). Each favorite is added to your list once, as Not installed. |
| AddOns folder                     | Where ESO loads add-ons from. Usually `Documents/Elder Scrolls Online/live/AddOns`; PyMinion finds it automatically, including under Proton.     |
| Downloads folder                  | Where downloaded zips are kept. Must be separate from the AddOns folder.                                                                         |
| Versions to keep                  | Zips kept per add-on, including the installed one (default 3). More versions let Undo go further back.                                           |
| Theme                             | Match system, Light, or Dark.                                                                                                                    |
| TTC prices                        | North America, Europe, or both.                                                                                                                  |
| Update the price table once a day | Turn off if you use TTC's own client instead.                                                                                                    |

## Where PyMinion keeps its data

The database, the cached catalog, and (by default) the Downloads folder live in:

| OS      | Folder                                   |
| ------- | ---------------------------------------- |
| macOS   | `~/Library/Application Support/PyMinion` |
| Windows | `%LOCALAPPDATA%\PyMinion`                |
| Linux   | `~/.local/share/PyMinion`                |

Set the `PYMINION_DATA_DIR` environment variable to use somewhere else, for example a synced folder:

```sh
PYMINION_DATA_DIR="~/Library/CloudStorage/Dropbox/Games/Elder Scrolls Online/add-ons" uv run pyminion
```

## Development

```sh
uv run pytest        # tests (no display needed; Qt runs offscreen)
uv run ruff check .  # lint
uv run ruff format . # format
```

[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) covers the design: data sources, the database, how installs, Undo and dependency checks work, and the security measures.
