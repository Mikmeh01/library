import os
import re
import json
import logging
from flask import Flask, request, jsonify, render_template
from dotenv import load_dotenv

load_dotenv()

import db
import parser
import fetcher
import ai_processor
import embedder

app = Flask(__name__)
db.init_db()

# Failed-link logger — writes to failed_links.log next to this file
_log_path = os.path.join(os.path.dirname(__file__), "failed_links.log")
_fail_logger = logging.getLogger("failed_links")
_fail_logger.setLevel(logging.INFO)
_fail_logger.propagate = False
if not _fail_logger.handlers:
    _fh = logging.FileHandler(_log_path, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s\t%(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    _fail_logger.addHandler(_fh)


def _log_skip(url: str, reason: str):
    _fail_logger.info("SKIP\t%s\t%s", url, reason)


# ---------------------------------------------------------------------------
# HTML UI
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@app.route("/api/links")
def api_links():
    search = request.args.get("q", "").strip() or None
    tag = request.args.get("tag", "").strip() or None
    status = request.args.get("status", "").strip() or None
    limit = min(int(request.args.get("limit", db.PAGE_SIZE)), 200)
    offset = int(request.args.get("offset", 0))
    links = db.get_all_links(search=search, tag=tag, status=status, limit=limit, offset=offset)
    total = db.count_links(search=search, tag=tag, status=status)
    return jsonify({"links": links, "total": total, "offset": offset, "limit": limit})


@app.route("/api/tags")
def api_tags():
    return jsonify(db.get_all_tags())


@app.route("/api/import", methods=["POST"])
def api_import():
    """
    Stream import progress as newline-delimited JSON events.
    Each line is a JSON object:
      {"type": "total", "count": N}
      {"type": "progress", "current": N, "url": "...", "title": "...", "skipped": bool}
      {"type": "done", "imported": N, "skipped": N}
      {"type": "error", "message": "..."}
    """
    if "file" in request.files:
        text = request.files["file"].read().decode("utf-8", errors="replace")
    elif request.is_json:
        text = request.get_json().get("text", "")
    else:
        from flask import Response
        return Response(
            json.dumps({"type": "error", "message": "Send a file or JSON {text: '...'}"}),
            mimetype="application/json", status=400
        )

    def generate(text):
        urls = parser.parse_export(text)
        if not urls:
            yield json.dumps({"type": "error", "message": "No URLs found in the export"}) + "\n"
            return

        yield json.dumps({"type": "total", "count": len(urls)}) + "\n"

        imported = skipped = 0
        for i, item in enumerate(urls, 1):
            url = item["url"]
            try:
                if db.url_exists(url):
                    yield json.dumps({"type": "progress", "current": i, "url": url, "skipped": True}) + "\n"
                    continue
                page = fetcher.fetch(url)
                if page.get("error") and not page.get("soft_error"):
                    skipped += 1
                    _log_skip(url, page["error"])
                    yield json.dumps({"type": "progress", "current": i, "url": url, "skipped": True, "reason": page["error"]}) + "\n"
                    continue
                ai = ai_processor.process(
                    url=url,
                    title=page["title"],
                    description=page["description"],
                    body=page["body"],
                )
                if not ai["success"]:
                    skipped += 1
                    _log_skip(url, "AI processing failed")
                    yield json.dumps({"type": "progress", "current": i, "url": url, "skipped": True}) + "\n"
                    continue
                title = page["title"] or ai.get("title") or url
                emb_text = f"{title} {ai['summary']} {' '.join(ai['tags'])}"
                emb = embedder.embed(emb_text)
                db.upsert_link(
                    url=url,
                    title=title,
                    summary=ai["summary"],
                    tags=ai["tags"],
                    domain=item["domain"],
                    date_sent=item["date_sent"],
                    embedding=emb,
                )
                imported += 1
                yield json.dumps({
                    "type": "progress", "current": i, "url": url,
                    "title": title, "skipped": False,
                }) + "\n"
            except Exception as e:
                skipped += 1
                _log_skip(url, str(e))
                yield json.dumps({"type": "progress", "current": i, "url": url, "skipped": True, "error": str(e)}) + "\n"

        yield json.dumps({"type": "done", "imported": imported, "skipped": skipped}) + "\n"

    from flask import Response
    return Response(generate(text), mimetype="text/plain", headers={"X-Accel-Buffering": "no"})


@app.route("/api/links/add", methods=["POST"])
def api_add_link():
    """
    Add a single URL directly.
    Body: {"url": "https://..."}
    Returns streaming NDJSON, same format as /api/import.
    """
    body = request.get_json() or {}
    url = (body.get("url") or "").strip()
    if not url:
        from flask import Response
        return Response(
            json.dumps({"type": "error", "message": "Provide a URL"}),
            mimetype="application/json", status=400,
        )

    def generate(url):
        yield json.dumps({"type": "total", "count": 1}) + "\n"
        try:
            if db.url_exists(url):
                yield json.dumps({"type": "progress", "current": 1, "url": url, "skipped": True, "reason": "already exists"}) + "\n"
                yield json.dumps({"type": "done", "imported": 0, "skipped": 1}) + "\n"
                return
            from urllib.parse import urlparse
            domain = urlparse(url).netloc or url
            yield json.dumps({"type": "status", "message": "Fetching page…"}) + "\n"
            page = fetcher.fetch(url)
            if page.get("error") and not page.get("soft_error"):
                _log_skip(url, page["error"])
                yield json.dumps({"type": "progress", "current": 1, "url": url, "skipped": True, "reason": page["error"]}) + "\n"
                yield json.dumps({"type": "done", "imported": 0, "skipped": 1}) + "\n"
                return
            yield json.dumps({"type": "status", "message": "Summarising with AI…"}) + "\n"
            ai = ai_processor.process(
                url=url,
                title=page["title"],
                description=page["description"],
                body=page["body"],
            )
            if not ai["success"]:
                _log_skip(url, "AI processing failed")
                yield json.dumps({"type": "progress", "current": 1, "url": url, "skipped": True}) + "\n"
                yield json.dumps({"type": "done", "imported": 0, "skipped": 1}) + "\n"
                return
            title = page["title"] or ai.get("title") or url
            emb_text = f"{title} {ai['summary']} {' '.join(ai['tags'])}"
            yield json.dumps({"type": "status", "message": "Generating embedding…"}) + "\n"
            emb = embedder.embed(emb_text)
            db.upsert_link(
                url=url,
                title=title,
                summary=ai["summary"],
                tags=ai["tags"],
                domain=domain,
                date_sent=None,
                embedding=emb,
            )
            yield json.dumps({"type": "progress", "current": 1, "url": url, "title": title, "skipped": False}) + "\n"
            yield json.dumps({"type": "done", "imported": 1, "skipped": 0}) + "\n"
        except Exception as e:
            _log_skip(url, str(e))
            yield json.dumps({"type": "progress", "current": 1, "url": url, "skipped": True, "error": str(e)}) + "\n"
            yield json.dumps({"type": "done", "imported": 0, "skipped": 1}) + "\n"

    from flask import Response
    return Response(generate(url), mimetype="text/plain", headers={"X-Accel-Buffering": "no"})


@app.route("/api/import/zotero", methods=["POST"])
def api_import_zotero():
    """
    Import a Zotero CSV export.  Same streaming NDJSON format as /api/import.
    """
    if "file" in request.files:
        text = request.files["file"].read().decode("utf-8", errors="replace")
    elif request.is_json:
        text = request.get_json().get("text", "")
    else:
        from flask import Response
        return Response(
            json.dumps({"type": "error", "message": "Send a CSV file or JSON {text: '...'}"}),
            mimetype="application/json", status=400,
        )

    def generate(text):
        urls = parser.parse_zotero_csv(text)
        if not urls:
            yield json.dumps({"type": "error", "message": "No items with a URL or DOI found in the CSV"}) + "\n"
            return

        yield json.dumps({"type": "total", "count": len(urls)}) + "\n"

        imported = skipped = 0
        for i, item in enumerate(urls, 1):
            url = item["url"]
            try:
                if db.url_exists(url):
                    skipped += 1
                    yield json.dumps({"type": "progress", "current": i, "url": url, "skipped": True, "reason": "already exists"}) + "\n"
                    continue

                # Use metadata from Zotero CSV when available (works for paywalled papers).
                # If abstract is missing, enrich via Semantic Scholar before falling back to fetch.
                zotero_title = item.get("title", "")
                zotero_abstract = item.get("abstract", "")

                if zotero_title and not zotero_abstract:
                    # Have title but no abstract — try Semantic Scholar by DOI
                    doi_match = re.search(r'10\.\d{4,}/\S+', url)
                    if doi_match:
                        doi = doi_match.group(0).rstrip(".,)")
                        ss = fetcher._fetch_semantic_scholar(doi)
                        if ss and ss.get("body"):
                            zotero_abstract = ss["body"]

                if zotero_title or zotero_abstract:
                    page_title = zotero_title
                    page_description = zotero_abstract
                    page_body = ""
                else:
                    # No metadata at all — try full fetch (open-access or CrossRef fallback)
                    page = fetcher.fetch(url)
                    if page.get("error") and not page.get("soft_error"):
                        skipped += 1
                        _log_skip(url, page["error"])
                        yield json.dumps({"type": "progress", "current": i, "url": url, "skipped": True, "reason": page["error"]}) + "\n"
                        continue
                    page_title = page["title"]
                    page_description = page["description"]
                    page_body = page["body"]

                ai = ai_processor.process(
                    url=url,
                    title=page_title,
                    description=page_description,
                    body=page_body,
                )
                if not ai["success"]:
                    skipped += 1
                    _log_skip(url, "AI processing failed")
                    yield json.dumps({"type": "progress", "current": i, "url": url, "skipped": True}) + "\n"
                    continue
                title = page_title or ai.get("title") or url
                emb_text = f"{title} {ai['summary']} {' '.join(ai['tags'])}"
                emb = embedder.embed(emb_text)
                db.upsert_link(
                    url=url,
                    title=title,
                    summary=ai["summary"],
                    tags=ai["tags"],
                    domain=item["domain"],
                    date_sent=item["date_sent"],
                    embedding=emb,
                )
                imported += 1
                yield json.dumps({
                    "type": "progress", "current": i, "url": url,
                    "title": title, "skipped": False,
                }) + "\n"
            except Exception as e:
                skipped += 1
                _log_skip(url, str(e))
                yield json.dumps({"type": "progress", "current": i, "url": url, "skipped": True, "error": str(e)}) + "\n"

        yield json.dumps({"type": "done", "imported": imported, "skipped": skipped}) + "\n"

    from flask import Response
    return Response(generate(text), mimetype="text/plain", headers={"X-Accel-Buffering": "no"})


@app.route("/api/settings", methods=["GET"])
def api_settings_get():
    return jsonify({
        "model": ai_processor.get_model(),
        "available_models": ai_processor.AVAILABLE_MODELS,
    })


@app.route("/api/settings", methods=["POST"])
def api_settings_set():
    body = request.get_json() or {}
    model = (body.get("model") or "").strip()
    if not model:
        return jsonify({"error": "Provide a model name"}), 400
    ai_processor.set_model(model)
    return jsonify({"ok": True, "model": ai_processor.get_model()})


@app.route("/api/links/fix-summaries")
def api_fix_summaries():
    def generate():
        links = db.get_links_with_bad_summaries()
        if not links:
            yield json.dumps({"type": "done", "processed": 0}) + "\n"
            return
        yield json.dumps({"type": "total", "count": len(links)}) + "\n"
        for i, link in enumerate(links, 1):
            try:
                page = fetcher.fetch(link["url"])
                ai = ai_processor.process(
                    url=link["url"],
                    title=page["title"] or link["title"] or "",
                    description=page["description"],
                    body=page["body"],
                )
                if ai["success"] and ai["summary"]:
                    db.update_summary(link["id"], ai["summary"])
                yield json.dumps({"type": "progress", "current": i}) + "\n"
            except Exception as e:
                yield json.dumps({"type": "progress", "current": i, "error": str(e)}) + "\n"
        yield json.dumps({"type": "done", "processed": len(links)}) + "\n"

    from flask import Response
    return Response(generate(), mimetype="text/plain", headers={"X-Accel-Buffering": "no"})


@app.route("/api/links/fix-titles")
def api_fix_titles():
    def generate():
        links = db.get_links_with_bad_titles()
        if not links:
            yield json.dumps({"type": "done", "processed": 0}) + "\n"
            return
        yield json.dumps({"type": "total", "count": len(links)}) + "\n"
        for i, link in enumerate(links, 1):
            try:
                # Fetch the real HTML title — only update if the page actually returns one
                page = fetcher.fetch(link["url"])
                title = page["title"].strip() if page["title"] else ""

                if title and title != link["title"]:
                    db.update_title(link["id"], title)
                else:
                    title = link["title"]  # keep existing

                yield json.dumps({"type": "progress", "current": i, "title": title or link["title"]}) + "\n"
            except Exception as e:
                yield json.dumps({"type": "progress", "current": i, "error": str(e)}) + "\n"
        yield json.dumps({"type": "done", "processed": len(links)}) + "\n"

    from flask import Response
    return Response(generate(), mimetype="text/plain", headers={"X-Accel-Buffering": "no"})


@app.route("/api/embeddings/backfill")
def api_backfill_embeddings():
    """Stream embedding generation for links that don't have one yet."""
    def generate():
        links = db.get_links_without_embeddings()
        if not links:
            yield json.dumps({"type": "done", "processed": 0}) + "\n"
            return

        yield json.dumps({"type": "total", "count": len(links)}) + "\n"
        for i, link in enumerate(links, 1):
            try:
                tags = json.loads(link["tags"] or "[]")
                text = f"{link['title'] or ''} {link['summary'] or ''} {' '.join(tags)}"
                emb = embedder.embed(text.strip())
                db.save_embedding(link["id"], emb)
                yield json.dumps({"type": "progress", "current": i}) + "\n"
            except Exception as e:
                yield json.dumps({"type": "progress", "current": i, "error": str(e)}) + "\n"

        yield json.dumps({"type": "done", "processed": len(links)}) + "\n"

    from flask import Response
    return Response(generate(), mimetype="text/plain", headers={"X-Accel-Buffering": "no"})


@app.route("/api/search/semantic", methods=["POST"])
def api_semantic_search():
    question = (request.get_json() or {}).get("question", "").strip()
    if not question:
        return jsonify({"error": "Provide a question"}), 400
    query_emb = embedder.embed(question)
    results = db.semantic_search(query_emb, top_k=20)
    return jsonify(results)


@app.route("/api/search/ask", methods=["POST"])
def api_ask():
    """
    RAG endpoint: embed question → retrieve top sources → synthesise answer.
    Returns {"answer": str, "sources": list}.
    """
    question = (request.get_json() or {}).get("question", "").strip()
    if not question:
        return jsonify({"error": "Provide a question"}), 400
    query_emb = embedder.embed(question)
    sources = db.semantic_search(query_emb, top_k=10)
    if not sources:
        return jsonify({"answer": "No relevant links found in your library.", "sources": []})
    answer = ai_processor.answer_question(question, sources)
    return jsonify({"answer": answer, "sources": sources})


@app.route("/api/links/<int:link_id>/status", methods=["PATCH"])
def api_update_status(link_id):
    body = request.get_json()
    status = body.get("status")
    if status not in ("read", "unread"):
        return jsonify({"error": "status must be 'read' or 'unread'"}), 400
    db.update_status(link_id, status)
    return jsonify({"ok": True})


@app.route("/api/links/<int:link_id>", methods=["DELETE"])
def api_delete(link_id):
    db.delete_link(link_id)
    return jsonify({"ok": True})


@app.route("/api/links", methods=["DELETE"])
def api_delete_all():
    db.delete_all_links()
    return jsonify({"ok": True})


@app.route("/api/export/csv")
def api_export_csv():
    import csv, io
    links = db.get_all_links()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "url", "title", "summary", "tags", "domain", "date_sent", "status"])
    for link in links:
        writer.writerow([
            link["id"], link["url"], link["title"], link["summary"],
            ", ".join(link["tags"]), link["domain"], link["date_sent"], link["status"]
        ])
    from flask import Response
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=links.csv"},
    )


if __name__ == "__main__":
    app.run(debug=True, port=5000)
