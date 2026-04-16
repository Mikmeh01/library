import sqlite3
import json
import os
import math

DB_PATH = os.path.join(os.path.dirname(__file__), "links.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS links (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                url         TEXT UNIQUE NOT NULL,
                title       TEXT,
                summary     TEXT,
                tags        TEXT DEFAULT '[]',
                domain      TEXT,
                date_sent   TEXT,
                date_added  TEXT DEFAULT (datetime('now')),
                status      TEXT DEFAULT 'unread',
                embedding   TEXT
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS links_fts USING fts5(
                title, summary, tags, url,
                content=links, content_rowid=id,
                tokenize='unicode61'
            );

            CREATE TRIGGER IF NOT EXISTS links_ai AFTER INSERT ON links BEGIN
                INSERT INTO links_fts(rowid, title, summary, tags, url)
                VALUES (new.id, new.title, new.summary, new.tags, new.url);
            END;

            CREATE TRIGGER IF NOT EXISTS links_au AFTER UPDATE ON links BEGIN
                INSERT INTO links_fts(links_fts, rowid, title, summary, tags, url)
                VALUES ('delete', old.id, old.title, old.summary, old.tags, old.url);
                INSERT INTO links_fts(rowid, title, summary, tags, url)
                VALUES (new.id, new.title, new.summary, new.tags, new.url);
            END;

            CREATE TRIGGER IF NOT EXISTS links_ad AFTER DELETE ON links BEGIN
                INSERT INTO links_fts(links_fts, rowid, title, summary, tags, url)
                VALUES ('delete', old.id, old.title, old.summary, old.tags, old.url);
            END;
        """)
    _migrate()


def _migrate():
    """Add embedding column to existing databases that predate this feature."""
    with get_conn() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(links)").fetchall()]
        if "embedding" not in cols:
            conn.execute("ALTER TABLE links ADD COLUMN embedding TEXT")


def upsert_link(url, title, summary, tags, domain, date_sent, embedding=None):
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO links (url, title, summary, tags, domain, date_sent, embedding)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                title     = excluded.title,
                summary   = excluded.summary,
                tags      = excluded.tags,
                domain    = excluded.domain,
                embedding = excluded.embedding
        """, (url, title, summary, json.dumps(tags), domain, date_sent,
              json.dumps(embedding) if embedding else None))


def get_all_links(search=None, tag=None, status=None):
    with get_conn() as conn:
        if search:
            rows = conn.execute("""
                SELECT l.* FROM links l
                JOIN links_fts f ON l.id = f.rowid
                WHERE links_fts MATCH ?
                ORDER BY rank
            """, (search,)).fetchall()
        else:
            query = "SELECT * FROM links WHERE 1=1"
            params = []
            if tag:
                query += " AND tags LIKE ?"
                params.append(f'%"{tag}"%')
            if status:
                query += " AND status = ?"
                params.append(status)
            query += " ORDER BY date_sent DESC, date_added DESC"
            rows = conn.execute(query, params).fetchall()

    result = []
    for row in rows:
        d = dict(row)
        d["tags"] = json.loads(d["tags"] or "[]")
        result.append(d)
    return result


def get_all_tags():
    with get_conn() as conn:
        rows = conn.execute("SELECT tags FROM links").fetchall()
    tag_set = set()
    for row in rows:
        for t in json.loads(row["tags"] or "[]"):
            tag_set.add(t)
    return sorted(tag_set)


def url_exists(url: str) -> bool:
    with get_conn() as conn:
        row = conn.execute("SELECT 1 FROM links WHERE url=?", (url,)).fetchone()
    return row is not None


def update_status(link_id, status):
    with get_conn() as conn:
        conn.execute("UPDATE links SET status=? WHERE id=?", (status, link_id))


def delete_link(link_id):
    with get_conn() as conn:
        conn.execute("DELETE FROM links WHERE id=?", (link_id,))


def delete_all_links():
    with get_conn() as conn:
        conn.executescript("""
            DELETE FROM links;
            INSERT INTO links_fts(links_fts) VALUES ('rebuild');
        """)


def _cosine_similarity(a: list, b: list) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def get_links_with_bad_summaries() -> list:
    BAD_STARTS = (
        "this is", "this article", "this paper", "this research",
        "this study", "article about", "a study", "an article",
        "a paper", "the article", "the paper", "click and read",
    )
    with get_conn() as conn:
        rows = conn.execute("SELECT id, url, title, summary, tags FROM links").fetchall()
    bad = []
    for row in rows:
        s = (row["summary"] or "").strip().lower()
        if not s or any(s.startswith(p) for p in BAD_STARTS):
            bad.append(dict(row))
    return bad


def update_summary(link_id: int, summary: str):
    with get_conn() as conn:
        conn.execute("UPDATE links SET summary=? WHERE id=?", (summary, link_id))
    with get_conn() as conn:
        conn.execute("INSERT INTO links_fts(links_fts) VALUES ('rebuild')")


def get_links_with_bad_titles() -> list:
    with get_conn() as conn:
        rows = conn.execute("SELECT id, url, title, summary, tags FROM links").fetchall()
    return [dict(r) for r in rows]


def update_title(link_id: int, title: str):
    with get_conn() as conn:
        conn.execute("UPDATE links SET title=? WHERE id=?", (title, link_id))
        # Rebuild FTS for this row
        conn.execute(
            "INSERT INTO links_fts(links_fts, rowid, title, summary, tags, url) "
            "VALUES ('delete', ?, ?, ?, ?, ?)",
            (link_id, title, "", "", "")
        )
    # Full rebuild is simpler and avoids partial state
    with get_conn() as conn:
        conn.execute("INSERT INTO links_fts(links_fts) VALUES ('rebuild')")


def get_links_without_embeddings() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, title, summary, tags FROM links WHERE embedding IS NULL"
        ).fetchall()
    return [dict(r) for r in rows]


def save_embedding(link_id: int, embedding: list):
    with get_conn() as conn:
        conn.execute(
            "UPDATE links SET embedding=? WHERE id=?",
            (json.dumps(embedding), link_id)
        )


def semantic_search(query_embedding: list, top_k: int = 20) -> list:
    """Return links sorted by cosine similarity to query_embedding."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM links WHERE embedding IS NOT NULL"
        ).fetchall()

    scored = []
    for row in rows:
        emb = json.loads(row["embedding"])
        score = _cosine_similarity(query_embedding, emb)
        d = dict(row)
        d["tags"] = json.loads(d["tags"] or "[]")
        d.pop("embedding", None)
        d["score"] = round(score, 4)
        scored.append(d)

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]
