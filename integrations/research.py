"""
Notícias da carteira para o assistente (RAG).

O cache no SQLite junta Google Notícias e, quando existir, o Yahoo Finance.
Se o Ollama tiver um modelo de embedding, a pergunta escolhe os trechos por
similaridade. Sem isso, a escolha é por ticker e palavras. Sem Ollama, a
carteira e o aporte seguem iguais.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from storage.db import get_connection

_TICKER_RE = re.compile(r"\b([A-Za-z]{4}\d{2})\b")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS research_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    url TEXT,
    title TEXT,
    publisher TEXT,
    published_at TEXT,
    fetched_at TEXT NOT NULL,
    body TEXT NOT NULL,
    UNIQUE(ticker, external_id)
);

CREATE TABLE IF NOT EXISTS research_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding TEXT
);

CREATE TABLE IF NOT EXISTS research_fetches (
    ticker TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    article_count INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_research_chunks_ticker ON research_chunks(ticker);
"""


def refresh_news(
    tickers: list[str],
    *,
    db_path: str | Path | None = None,
    max_age_hours: float = 12,
    per_ticker: int = 4,
    force: bool = False,
) -> int:
    """Busca notícias novas no Yahoo. Devolve quantos artigos entraram no cache."""
    symbols = _clean_tickers(tickers)
    if not symbols:
        return 0
    conn = get_connection(db_path)
    try:
        _ensure_schema(conn)
        pending = symbols if force else [t for t in symbols if not _is_fresh(conn, t, max_age_hours)]
    finally:
        conn.close()
    if not pending:
        return 0

    fetched: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_fetch_ticker_news, ticker, per_ticker): ticker for ticker in pending}
        for future in as_completed(futures):
            ticker = futures[future]
            try:
                fetched[ticker] = future.result()
            except Exception:
                fetched[ticker] = []

    inserted = 0
    now = _now()
    conn = get_connection(db_path)
    try:
        _ensure_schema(conn)
        for ticker, articles in fetched.items():
            if articles:
                _replace_ticker_docs(conn, ticker)
            for article in articles:
                if _insert_article(conn, article, now):
                    inserted += 1
            conn.execute(
                """
                INSERT INTO research_fetches (ticker, fetched_at, article_count)
                VALUES (?, ?, ?)
                ON CONFLICT(ticker) DO UPDATE SET
                    fetched_at = excluded.fetched_at,
                    article_count = excluded.article_count
                """,
                (ticker, now, len(articles)),
            )
        conn.commit()
    finally:
        conn.close()
    return inserted


def embed_missing(
    host: str,
    model: str,
    *,
    db_path: str | Path | None = None,
        limit: int = 64,
) -> int:
    """Preenche embeddings que ainda estão vazios. Devolve quantos gravou."""
    from integrations.ollama import embed_texts

    conn = get_connection(db_path)
    try:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT id, content FROM research_chunks WHERE embedding IS NULL LIMIT ?",
            (int(limit),),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return 0
    prefixed = [_document_text(model, row[1]) for row in rows]
    vectors = embed_texts(host, prefixed, model)
    if not vectors:
        return 0
    conn = get_connection(db_path)
    try:
        for (chunk_id, _), vector in zip(rows, vectors):
            conn.execute(
                "UPDATE research_chunks SET embedding = ? WHERE id = ?",
                (json.dumps(vector), chunk_id),
            )
        conn.commit()
    finally:
        conn.close()
    return len(vectors)


def retrieve(
    query: str,
    tickers: list[str],
    *,
    host: str | None = None,
    embed_model: str | None = None,
    db_path: str | Path | None = None,
    k: int = 5,
) -> list[dict]:
    """Trechos mais úteis para a pergunta. Sem embedding, ordena por ticker e palavras."""
    symbols = _clean_tickers(tickers)
    mentioned = mentioned_tickers(query, symbols)
    scope = mentioned or symbols
    if not scope:
        return []
    conn = get_connection(db_path)
    try:
        _ensure_schema(conn)
        placeholders = ",".join("?" for _ in scope)
        rows = conn.execute(
            f"""
            SELECT c.id, c.ticker, c.content, c.embedding, d.title, d.url, d.publisher, d.published_at
            FROM research_chunks c
            JOIN research_docs d ON d.id = c.doc_id
            WHERE c.ticker IN ({placeholders})
            """,
            scope,
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return []

    query_vector = None
    if host and embed_model:
        from integrations.ollama import embed_texts

        vectors = embed_texts(host, [_query_text(embed_model, query)], embed_model)
        if vectors:
            query_vector = vectors[0]

    ranked: list[tuple[float, dict]] = []
    for row in rows:
        chunk_id, ticker, content, embedding_json, title, url, publisher, published_at = row
        item = {
            "id": chunk_id,
            "ticker": ticker,
            "content": content,
            "title": title or "",
            "url": url or "",
            "publisher": publisher or "",
            "published_at": published_at or "",
        }
        score = None
        if query_vector and embedding_json:
            try:
                score = _cosine(query_vector, json.loads(embedding_json))
            except (TypeError, ValueError, json.JSONDecodeError):
                score = None
            else:
                if ticker in mentioned:
                    score += 0.05
        if score is None:
            score = _lexical_score(query, item, mentioned)
        ranked.append((score, item))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [item for score, item in ranked[:k] if score > 0 or not query_vector]


def list_recent(
    tickers: list[str],
    *,
    db_path: str | Path | None = None,
    limit: int = 8,
) -> list[dict]:
    """Últimas notícias em cache, sem chamar a rede nem o modelo."""
    symbols = _clean_tickers(tickers)
    if not symbols:
        return []
    conn = get_connection(db_path)
    try:
        _ensure_schema(conn)
        placeholders = ",".join("?" for _ in symbols)
        rows = conn.execute(
            f"""
            SELECT ticker, title, url, publisher, published_at
            FROM research_docs
            WHERE ticker IN ({placeholders})
            ORDER BY COALESCE(published_at, fetched_at) DESC
            LIMIT ?
            """,
            (*symbols, int(limit)),
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "ticker": row[0],
            "title": row[1] or "",
            "url": row[2] or "",
            "publisher": row[3] or "",
            "published_at": row[4] or "",
        }
        for row in rows
    ]


def format_snippets(snippets: list[dict]) -> str:
    """Texto que entra no prompt. Vazio vira um aviso explícito para o modelo não inventar."""
    if not snippets:
        return "Notícias recuperadas: nenhuma notícia em cache para estes ativos."
    lines = [
        "Notícias recuperadas (cite só o que está aqui, com a data de publicação). "
        "Notícia não muda quem o motor manda comprar."
    ]
    for item in snippets:
        when = (item.get("published_at") or "")[:10] or "data não informada"
        source = item.get("publisher") or "Yahoo Finance"
        url = item.get("url") or ""
        lines.append(
            f"- [{item.get('ticker')}] {when} · {item.get('title') or 'Sem título'} · {source}"
            + (f" · {url}" if url else "")
        )
        body = (item.get("content") or "").strip()
        if body:
            lines.append(body[:700])
    return "\n".join(lines)


def format_sources_markdown(snippets: list[dict]) -> str:
    if not snippets:
        return ""
    lines = ["", "**Fontes**"]
    for item in snippets:
        when = (item.get("published_at") or "")[:10]
        title = item.get("title") or item.get("ticker")
        url = item.get("url") or ""
        label = f"{item.get('ticker')} · {title}" + (f" · {when}" if when else "")
        lines.append(f"- [{label}]({url})" if url else f"- {label}")
    return "\n".join(lines)


def mentioned_tickers(query: str, universe: list[str]) -> list[str]:
    known = {ticker.upper() for ticker in universe}
    found = []
    for match in _TICKER_RE.findall(query or ""):
        ticker = match.upper()
        if ticker in known and ticker not in found:
            found.append(ticker)
    return found


def _ensure_schema(conn) -> None:
    conn.executescript(_SCHEMA)


def _is_fresh(conn, ticker: str, max_age_hours: float) -> bool:
    row = conn.execute(
        "SELECT fetched_at FROM research_fetches WHERE ticker = ?",
        (ticker,),
    ).fetchone()
    if not row or not row[0]:
        return False
    try:
        fetched = datetime.fromisoformat(row[0])
    except ValueError:
        return False
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - fetched < timedelta(hours=max_age_hours)


def _fetch_ticker_news(ticker: str, count: int) -> list[dict]:
    articles = []
    seen = set()
    for article in _fetch_google_news(ticker, count) + _fetch_yahoo_news(ticker, count):
        key = article["external_id"]
        if key in seen:
            continue
        seen.add(key)
        articles.append(article)
        if len(articles) >= count:
            break
    return articles


def _fetch_yahoo_news(ticker: str, count: int) -> list[dict]:
    try:
        import yfinance as yf
    except ImportError:
        return []
    try:
        raw_items = yf.Ticker(_ticker_b3(ticker)).get_news(count=count) or []
    except Exception:
        return []
    articles = []
    for raw in raw_items:
        article = _normalize_yahoo(ticker, raw)
        if article:
            articles.append(article)
    return articles


def _fetch_google_news(ticker: str, count: int) -> list[dict]:
    query = urllib.parse.quote(f"{ticker} FII when:30d")
    url = (
        "https://news.google.com/rss/search?q="
        + query
        + "&hl=pt-BR&gl=BR&ceid=BR:pt-419"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "fiis-rebalancer"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = response.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return []
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return []
    articles = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not title or not link:
            continue
        source = item.find("source")
        publisher = (source.text or "").strip() if source is not None and source.text else "Google Notícias"
        published = _iso_date(item.findtext("pubDate") or "")
        articles.append(
            {
                "ticker": ticker,
                "source": "google-news",
                "external_id": _stable_id(link),
                "url": link,
                "title": title,
                "publisher": publisher,
                "published_at": published,
                "body": title,
            }
        )
        if len(articles) >= count * 3:
            break
    matched = [article for article in articles if ticker.lower() in article["title"].lower()]
    return (matched or articles)[:count]


def _normalize_yahoo(ticker: str, raw: dict) -> dict | None:
    content = raw.get("content") if isinstance(raw, dict) else None
    if not isinstance(content, dict):
        content = raw if isinstance(raw, dict) else {}
    title = str(content.get("title") or "").strip()
    summary = str(content.get("summary") or content.get("description") or "").strip()
    if not title and not summary:
        return None
    url = _nested_url(content.get("canonicalUrl")) or _nested_url(content.get("clickThroughUrl"))
    external = str(content.get("id") or raw.get("id") or "").strip()
    if not external:
        external = url or f"{ticker}|{title}"
    publisher = content.get("provider")
    if isinstance(publisher, dict):
        publisher = publisher.get("displayName") or publisher.get("name") or ""
    return {
        "ticker": ticker,
        "source": "yahoo",
        "external_id": _stable_id(external),
        "url": url or "",
        "title": title or summary[:120],
        "publisher": str(publisher or "Yahoo Finance").strip(),
        "published_at": str(content.get("pubDate") or content.get("displayTime") or ""),
        "body": "\n".join(part for part in (title, summary) if part),
    }


def _replace_ticker_docs(conn, ticker: str) -> None:
    ids = [row[0] for row in conn.execute("SELECT id FROM research_docs WHERE ticker = ?", (ticker,))]
    if not ids:
        return
    placeholders = ",".join("?" for _ in ids)
    conn.execute(f"DELETE FROM research_chunks WHERE doc_id IN ({placeholders})", ids)
    conn.execute("DELETE FROM research_docs WHERE ticker = ?", (ticker,))


def _insert_article(conn, article: dict, fetched_at: str) -> bool:
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO research_docs
        (ticker, source, external_id, url, title, publisher, published_at, fetched_at, body)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            article["ticker"],
            article.get("source") or "web",
            article["external_id"],
            article["url"],
            article["title"],
            article["publisher"],
            article["published_at"],
            fetched_at,
            article["body"],
        ),
    )
    if cursor.rowcount != 1:
        return False
    for part in _split_text(article["body"]):
        conn.execute(
            "INSERT INTO research_chunks (doc_id, ticker, content) VALUES (?, ?, ?)",
            (cursor.lastrowid, article["ticker"], part),
        )
    return True


def _lexical_score(query: str, item: dict, mentioned: list[str]) -> float:
    text = f"{item.get('title', '')} {item.get('content', '')}".lower()
    score = 0.15
    if item.get("ticker") in mentioned:
        score += 2.0
    for token in re.findall(r"[a-zA-ZÀ-ÿ]{4,}", (query or "").lower()):
        if token in text:
            score += 0.4
    return score


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right):
        dot += a * b
        left_norm += a * a
        right_norm += b * b
    if left_norm <= 0 or right_norm <= 0:
        return 0.0
    return dot / (math.sqrt(left_norm) * math.sqrt(right_norm))


def _query_text(model: str, text: str) -> str:
    if "nomic" in model.lower():
        return "search_query: " + text
    return text


def _document_text(model: str, text: str) -> str:
    if "nomic" in model.lower():
        return "search_document: " + text
    return text


def _nested_url(value) -> str:
    if isinstance(value, dict):
        return str(value.get("url") or "").strip()
    if isinstance(value, str):
        return value.strip()
    return ""


def _ticker_b3(symbol: str) -> str:
    ticker = str(symbol).strip().upper()
    if not ticker.endswith(".SA"):
        ticker = f"{ticker}.SA"
    return ticker


def _clean_tickers(tickers: list[str]) -> list[str]:
    seen = []
    for ticker in tickers:
        clean = str(ticker).strip().upper().removesuffix(".SA")
        if clean and "TOTAL" not in clean and clean not in seen:
            seen.append(clean)
    return seen


def _split_text(text: str, size: int = 1200) -> list[str]:
    body = (text or "").strip()
    if not body:
        return []
    if len(body) <= size:
        return [body]
    return [body[start:start + size] for start in range(0, len(body), size)]


def _stable_id(value: str) -> str:
    text = (value or "").strip()
    if len(text) <= 180:
        return text
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _iso_date(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    try:
        return parsedate_to_datetime(text).isoformat()
    except (TypeError, ValueError, IndexError):
        return text


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
