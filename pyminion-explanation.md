# PyMinion explanation

## Overview

Elder Scrolls Online is a MMORPG created by Bethesda Software and Zenimax Online. The game allows user to create and include add-ons to change gameplay such as add map markers, reconfigure and improve the HUD, and so forth. The single, best, if not only, repository for these add-on is [ESO UI](https://esoui.com). The organization that runs the website, who is not affiliated with Bethesda nor Zenimax, created a companion app called Minion that is supposed to, among other things, keep track of the add-ons the user wants installed, and if a new version of the add-on is created, then download and install the files to the correct folder. The problem is that Minion is written in Java/JavaFX and uses extremely old libraries. These libraries do not work on Apple Silicon MacOS. I would like to replicate the core functionality of Minion but using a modern language like Python with PyQT or Kivy as the GUI.

## Features

The app should be self-contained, and have a UI in order to handle the functionality required. The basic feature set should include:

- Read an RSS feed that lists all the add-ons a user has favorited on the add-on website
- View a list of all their add-ons including add-on name, author, and current version number based on local information
- Visual notification if an add-on has been updated
- Link from the add-on in the app to the add-on page in ESOUI Website
- Allow users to favorite, but not download the add-on
- Allow users to download, but not install add-ons
- Allow users to uninstall an add-on (delete from the live/add-on folder)
- "Undo" installing an add-on. Meaning, if the user finds a bug in the current version of an add-on, they can click a button to remove the current version, re-install the previous version, and add the current version to a denylist (so it won't try to update to that version again and wait for the next release)
- User-controlled settings

### User-controlled settings

- The user's RSS feed link
- Where to save downloaded files (this must be separate from where the add-ons are extracted for the game to read)
- Number of versions to save of each add-on (such as curren version and the two previous versions)
- Where to save the unzipped files (where add-ons exist for the game)
- Light/Dark/Auto mode

### Nice to have

- Show a tree of add-on and their dependents (some add-ons require other "lib" files in order to work)
  - I have not found a way to do this directly. Only by actually reading the add-on homepage, looking for a section that explains what is required and manually adding them to the favorite list
  - There doesn't seem to be a required file in the add-on zip that will list any required library add-ons. That doesn't mean it doesn't exist, so there may be a way to get the dependency list accurately.
  - Some pages will have links to other add-ons that the creator has made, or other add-ons that work (or don't work) with the current add-on. So just parsing for certain types of links on the ESOUI webpage is not a viable option
- Connect to the Tamriel Trade Center website to download the latest price list zip and install it.
  - This is only important if the TTC add-on is installed in the first place
  - The price list is modified regularly so it would be safe to download once per day

## Expectations

When a user starts the app, it should automatically import the RSS feed to determine if any of the favorited add-ons are out of date. They are presented with a list of all add-ons with options to update each individually, or update all. Those add-ons that are marked download only are downloaded but not installed/updated. There should be a way to have PyMinion refresh the RSS feed to look for and download updated add-ons beyond just starting the application.

I don't expect anyone using the app to leave it running 24/7 so do not depend on background processes running at certain times.

I expect the app to be located somewhere outside of where the live add-ons are stored; the files are usually saved at `~/Documents/Elder Scrolls Online/live/add-ons`. So the app needs to be able to read and write to the filesystem beyond its own folder structure.

The RSS feed links to the homepage of the add-on, not the link to download the add-on. This means there needs to be a helper method for either parsing the homepage for a download link, or if standardized, manipulate the homepage link to construct the download link.

The app should be designed with security and mitigating vulnerabilities in mind to prevent bad actors. The app would be susceptible to malformed RSS feeds, path traversal links, and other issues so steps should be taken to make sure files are valid, operations are correctly sandboxed, and other precautions are taken.

## Technology

- Python v3.13
  - uv/pyproject.toml for package management
  - ruff for linting/formatting
  - (PyQT6/Kivy)? for GUI
    - Will need to go over the pros and cons of each
  - FastAPI for HTTP API calls
- SQLite3 for database
