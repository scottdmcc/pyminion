-- Add-ons already imported from the favorites RSS feed. Each is imported once, so removing one from
-- the list in PyMinion sticks even while it is still a favorite on ESOUI.
CREATE TABLE rss_seen (
    uid INTEGER PRIMARY KEY,
    seen_at TEXT NOT NULL
);
