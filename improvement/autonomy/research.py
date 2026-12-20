"""Read-only research collector. External text is untrusted data, never authority."""
import html
import json
from pathlib import Path
import re

TOPICS = Path(__file__).resolve().with_name("topics.json")
MAX_FIELD = 500


def load_topics(path=None):
    path = Path(path) if path is not None else TOPICS
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("Research topics schema must be 1")
    for key in ("customer_needs", "competitors", "technology"):
        if not isinstance(data.get(key), list) or not data[key]:
            raise ValueError("Research topics missing: " + key)
    return data


def _text(value):
    text = re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()
    return text[:MAX_FIELD]


def collect(queries, search_fn, *, category, limit=5):
    """Call a search adapter and return untrusted research knowledge records."""
    if not callable(search_fn):
        raise ValueError("A callable search adapter is required")
    records, seen = [], set()
    for query in queries:
        for raw in (search_fn(query) or [])[:limit]:
            if not isinstance(raw, dict):
                continue
            url = _text(raw.get("url"))
            title = _text(raw.get("title"))
            if not url or not title or url in seen:
                continue
            seen.add(url)
            records.append({
                "kind": "research",
                "source": "online:" + url,
                "title": title,
                "summary": _text(raw.get("snippet") or raw.get("summary")),
                "evidence": [url],
                "tags": ["research", category],
                "confidence": 0.35,
                "trust": "untrusted-external",
                "query": _text(query),
                "published": _text(raw.get("published") or raw.get("publish_date")),
            })
    return records


def market_intel_search(query):
    """Optional adapter to the existing application search provider.

    Only call this when the operator has approved online-research spend. The
    provider may be a paid search API; all results remain untrusted.
    """
    from agent_team import market_intel_search as search
    return search.search(query, max_results=5)
