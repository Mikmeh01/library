# OPAL — Personal Link Library

A self-hosted web app that turns your saved links (WhatsApp exports, Zotero references, manual additions) into a searchable, AI-enriched knowledge base.

![Python](https://img.shields.io/badge/python-3.11+-blue) ![Flask](https://img.shields.io/badge/flask-3.0-lightgrey) ![SQLite](https://img.shields.io/badge/database-sqlite-green)

## Features

- **Import from WhatsApp** — paste or drop a WhatsApp chat export and all URLs are extracted, fetched, and summarised automatically
- **Import from Zotero** — export your Zotero library as CSV; DOIs are resolved via CrossRef + Semantic Scholar (works for paywalled papers)
- **Add single links** — paste any URL and get an AI-generated summary and tags in seconds
- **AI summarisation** — uses Google Gemini (`gemma-3-4b-it`) by default; falls back to a local Ollama model when no API key is set
- **Semantic search** — ask a question in natural language and get the most relevant links ranked by similarity
- **RAG answers** — ask a question and get a synthesised answer with inline citations drawn from your library
- **Academic paper support** — automatic fallbacks for paywalled journals: CrossRef → Semantic Scholar → Zenodo → arXiv
- **LinkedIn support** — unwraps redirect URLs, resolves `lnkd.in` short links, follows embedded publication links
- **Climate keyword highlighting** — summaries highlight climate risk / adaptation / anticipatory action terms
- **Cards and table views** — browse your library as cards or a full-summary table
- **Tag filtering, status tracking** — filter by tag or read/unread status
- **CSV export** — export your full library at any time

## Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11+, Flask |
| Database | SQLite (FTS5 full-text search + cosine similarity) |
| AI — summarisation | Google Gemini API (`gemma-3-4b-it`) or Ollama |
| AI — embeddings | Ollama `nomic-embed-text` (local) |
| Frontend | Alpine.js, Tailwind CSS (CDN) |

## Setup

### 1. Clone and install dependencies

```bash
git clone https://github.com/your-username/opal-library.git
cd opal-library
python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env`:

```
GEMINI_API_KEY=your_key_here       # from https://aistudio.google.com/app/apikey
LINKEDIN_COOKIE=your_li_at_cookie  # optional, for LinkedIn content
```

If `GEMINI_API_KEY` is not set, the app falls back to a local Ollama model. Install [Ollama](https://ollama.com) and pull the required models:

```bash
ollama pull gemma4:e2b        # summarisation (2.3B, fits in 4 GB VRAM)
ollama pull nomic-embed-text  # embeddings (always required)
```

### 3. Run

```bash
python app.py
```

Open [http://localhost:5000](http://localhost:5000).

## Importing links

### WhatsApp
1. In WhatsApp, open your Saved Messages chat
2. ⋮ Menu → More → Export chat (without media)
3. Save the `.txt` file
4. In the app: **Import → WhatsApp** → drop the file

### Zotero
1. In Zotero: **File → Export Library…** → format **CSV**
2. In the app: **Import → Zotero** → drop the `.csv` file

Items with a DOI are looked up via CrossRef and Semantic Scholar — no access to the paywalled paper needed.

## Project structure

```
app.py          — Flask routes and streaming import logic
db.py           — SQLite schema, FTS5 search, cosine similarity search
fetcher.py      — Page fetching with academic API fallbacks
parser.py       — WhatsApp and Zotero CSV parsers
ai_processor.py — Gemini / Ollama summarisation and RAG answer generation
embedder.py     — Ollama nomic-embed-text wrapper
templates/
  index.html    — Single-page UI (Alpine.js + Tailwind)
```

## Environment variables

| Variable | Required | Description |
|---|---|---|
| `GEMINI_API_KEY` | No | Google Gemini API key. When set, used for all summarisation. |
| `LINKEDIN_COOKIE` | No | Value of the `li_at` cookie from a logged-in LinkedIn session. |
| `OLLAMA_MODEL` | No | Ollama model to use when Gemini is not configured (default: `gemma4:e2b`). |
