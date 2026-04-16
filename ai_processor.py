"""
Use Gemini (when GEMINI_API_KEY is set) or a local Ollama model to generate
a summary and tags for a fetched page.
"""

import os
import time
import json
import ollama

# Ollama model — can be overridden via OLLAMA_MODEL or changed at runtime
MODEL = os.getenv("OLLAMA_MODEL", "gemma4:e2b")

AVAILABLE_MODELS = [
    "llama3.2:latest",
    "llama3.2:3b",
    "mistral:latest",
    "gemma4:e2b",   # 2.3B — fits in 4GB VRAM (recommended for your T600)
    "gemma4:e4b",   # 4.5B — needs CPU offload on your GPU
]

# Gemini setup — used automatically when GEMINI_API_KEY is present
_GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
_GEMINI_MODEL = "gemma-3-4b-it"
_gemini_client = None

if _GEMINI_API_KEY:
    try:
        from google import genai as _genai
        from google.genai import types as _genai_types
        _gemini_client = _genai.Client(api_key=_GEMINI_API_KEY)
        print(f"[ai_processor] Using Gemini ({_GEMINI_MODEL})")
    except Exception as e:
        print(f"[ai_processor] Gemini init failed, falling back to Ollama: {e}")


def get_model() -> str:
    return _GEMINI_MODEL if _gemini_client else MODEL


def set_model(name: str):
    global MODEL
    MODEL = name


PROMPT_TEMPLATE = """\
You are a research assistant helping someone build a personal link library.
Given a URL and its content, output a JSON object with exactly three keys:
- "title": the exact title of the page or paper. For scientific papers use the real paper title. Never generate a description as a title.
- "summary": 2-3 sentences explaining specifically what this content covers and what makes it useful. Be concrete — mention key concepts, findings, tools, or names. Never start with "This is", "This article", "This paper", "Article about", "A study about", or any generic opening. Do NOT mention who posted, shared, or authored the social media post — focus entirely on the subject matter.
- "tags": an array of 2-5 short lowercase tags (single words or short phrases) that categorize the content

Respond with valid JSON only, no markdown fences or extra text.

URL: {url}

{content}
"""


def _call_llm(prompt: str, temperature: float = 0.2, retries: int = 3) -> str:
    """Call Gemini if available, otherwise Ollama. Retries on 429 with backoff."""
    if _gemini_client:
        for attempt in range(retries):
            try:
                response = _gemini_client.models.generate_content(
                    model=_GEMINI_MODEL,
                    contents=prompt,
                    config=_genai_types.GenerateContentConfig(temperature=temperature),
                )
                return (response.text or "").strip()
            except Exception as e:
                msg = str(e)
                if "429" in msg and attempt < retries - 1:
                    wait = 30 * (attempt + 1)
                    print(f"[ai_processor] Rate limited, waiting {wait}s… (attempt {attempt + 1}/{retries})")
                    time.sleep(wait)
                else:
                    raise
    else:
        response = ollama.chat(
            model=MODEL,
            messages=[{"role": "user", "content": prompt}],
            options={"temperature": temperature},
        )
        return (response.message.content or "").strip()


def extract_title(url: str, summary: str, tags: list) -> str:
    """Ask the model to infer the real title from the summary and URL alone."""
    prompt = (
        "Return ONLY the exact title of the page or paper described below.\n"
        "Rules:\n"
        "- Output the title only — no explanation, no quotes, no punctuation before or after\n"
        "- For scientific papers, use the real paper title (e.g. 'Attention Is All You Need')\n"
        "- Never start with 'This is', 'This article', 'This paper', 'A study', 'An article'\n"
        "- If unsure, use the most specific noun phrase that names the content\n\n"
        f"URL: {url}\n"
        f"Summary: {summary}\n"
        f"Tags: {', '.join(tags)}"
    )
    return _call_llm(prompt, temperature=0.1).strip().strip('"').strip("'")


def answer_question(question: str, sources: list) -> str:
    """
    Synthesise an answer to `question` from a list of source dicts
    (keys: title, url, summary).  Returns a plain-text answer with
    inline [N] citations that match the 1-based index of `sources`.
    """
    context = "\n\n".join(
        f"[{i+1}] {s.get('title') or s.get('url', '')}\nURL: {s.get('url', '')}\n{s.get('summary', '')}"
        for i, s in enumerate(sources)
    )
    prompt = (
        "You are a research assistant with access to a personal link library.\n"
        "Answer the question below using ONLY the provided sources.\n"
        "Rules:\n"
        "- Write 3-6 sentences, organised into 1-2 short paragraphs.\n"
        "- After each claim, cite the source number in brackets, e.g. [1] or [2,3].\n"
        "- Be specific: mention key findings, data, tools, or concepts from the sources.\n"
        "- If the sources don't contain enough to answer well, say so briefly.\n"
        "- Do NOT invent information not present in the sources.\n\n"
        f"Question: {question}\n\n"
        f"Sources:\n{context}\n\n"
        "Answer:"
    )
    return _call_llm(prompt, temperature=0.3).strip()


def process(url: str, title: str, description: str, body: str) -> dict:
    """
    Return {"success": bool, "title": str, "summary": str, "tags": list[str]}.
    """
    content_parts = []
    if title:
        content_parts.append(f"Title: {title}")
    if description:
        content_parts.append(f"Description: {description}")
    if body:
        content_parts.append(f"Page content (truncated):\n{body}")
    if not content_parts:
        content_parts.append("(No page content could be fetched — infer from URL only)")

    prompt = PROMPT_TEMPLATE.format(
        url=url,
        content="\n\n".join(content_parts),
    )

    for attempt in range(2):
        try:
            raw = _call_llm(prompt, temperature=0.2 if attempt == 0 else 0.0)
            if not raw:
                raise ValueError("Model returned an empty response")

            start = raw.find("{")
            end = raw.rfind("}") + 1
            if start == -1 or end == 0:
                raise ValueError("No JSON object found in model response")

            result = json.loads(raw[start:end])
            return {
                "success": True,
                "title": str(result.get("title", "")),
                "summary": str(result.get("summary", "")),
                "tags": [str(t).lower() for t in result.get("tags", [])],
            }
        except (ValueError, json.JSONDecodeError) as e:
            if attempt == 0:
                # Retry with a stricter prompt
                prompt = prompt + "\n\nIMPORTANT: Output ONLY a valid JSON object. No prose, no markdown, no explanation."
                continue
            raise
