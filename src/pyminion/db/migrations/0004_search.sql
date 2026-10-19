-- Search: rebuild the catalog index with the trigram tokenizer, so a search matches anywhere in a
-- name ("addonmenu" finds LibAddonMenu-2.0), and keep ESOUI's category names for the filter.
DROP TABLE catalog_fts;
CREATE VIRTUAL TABLE catalog_fts USING fts5(
    name, author, content='catalog', content_rowid='uid', tokenize='trigram'
);
INSERT INTO catalog_fts (catalog_fts) VALUES ('rebuild');

CREATE TABLE category (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL
);
