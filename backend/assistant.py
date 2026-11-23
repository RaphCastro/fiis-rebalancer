"""O modelo comenta. O registro só acontece quando a pendência é aprovada."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator

from integrations.ollama import (
    OllamaError,
    build_messages,
    build_portfolio_context,
    chat_models,
    default_host,
    default_model,
    embedding_model,
    iter_chat,
    list_models,
)
from integrations.research import embed_missing, format_snippets, format_sources_markdown, list_recent, refresh_news, retrieve

from backend import portfolio as books
from backend.store import add_message, clear_messages, create_action, list_actions, list_messages

_REGISTER = re.compile(
    r"(?:registr\w+|compr\w+|aport\w+)\s+(\d+)\s+cotas?\s+(?:de\s+|do\s+)?([A-Za-z]{4}\d{2})(?:\s+a\s+(?:r\$\s*)?([\d.,]+))?",
    re.IGNORECASE,
)
_REGISTER_ALT = re.compile(
    r"(?:registr\w+|compr\w+)\s+([A-Za-z]{4}\d{2})\s+(\d+)\s+cotas?(?:\s+a\s+(?:r\$\s*)?([\d.,]+))?",
    re.IGNORECASE,
)
_SUGGEST = re.compile(
    r"(?:sugir\w+|recomend\w+).{0,80}?([\d.]{1,12}(?:,\d{2})?)",
    re.IGNORECASE,
)


def ollama_status(host: str | None = None) -> dict:
    base = host or default_host()
    try:
        installed = list_models(base)
    except OllamaError as exc:
        return {"ok": False, "host": base, "model": None, "embed_model": None, "error": str(exc)}
    chat = chat_models(installed)
    model = default_model(chat)
    return {
        "ok": bool(model),
        "host": base,
        "model": model,
        "embed_model": embedding_model(installed),
        "models": [item["name"] for item in chat],
        "error": None if model else "Ollama respondeu, mas não há modelo de chat.",
    }


def conversation(portfolio_id: int) -> dict:
    return {"messages": list_messages(portfolio_id), "actions": list_actions(portfolio_id)}


def reset_conversation(portfolio_id: int) -> None:
    clear_messages(portfolio_id)


def propose_suggestion(portfolio_id: int, amount: float, round_quotes: bool = True) -> dict:
    recommendation = books.recommend(portfolio_id, amount, round_quotes)
    summary = f"Aporte sugerido de R$ {recommendation['total']:,.2f} para um pedido de R$ {amount:,.2f}."
    return create_action(
        portfolio_id,
        "suggestion",
        summary,
        {"amount": amount, "round_quotes": round_quotes, **recommendation},
    )


def propose_register(
    portfolio_id: int,
    ticker: str,
    shares: int,
    price: float | None,
    sector: str = "",
    risk_level: str = "",
    target_weight_pct: float = 0,
) -> dict:
    symbol = ticker.strip().upper()
    view = books.positions(portfolio_id)
    known = {row["ticker"].upper(): row for row in view["positions"]}
    is_new = symbol not in known
    resolved = price
    if resolved is None or resolved <= 0:
        resolved = books.quote(symbol)["price"]
    if resolved is None or resolved <= 0:
        raise ValueError(f"Não há cotação para {symbol}. Informe o preço.")
    if shares <= 0:
        raise ValueError("A quantidade de cotas precisa ser maior que zero.")
    payload = {
        "ticker": symbol,
        "shares": int(shares),
        "price": round(float(resolved), 2),
        "value": round(int(shares) * float(resolved), 2),
        "is_new": is_new,
        "sector": sector.strip() or "Outros",
        "risk_level": risk_level.strip(),
        "target_weight_pct": float(target_weight_pct),
        "low_priority": (not is_new and known[symbol]["low_priority"]) or risk_level.strip().lower() == "alto",
    }
    summary = f"Registrar {payload['shares']} cotas de {symbol} a R$ {payload['price']:.2f}."
    return create_action(portfolio_id, "register", summary, payload)


def iter_reply(
    portfolio_id: int,
    message: str,
    *,
    use_news: bool = True,
    think: bool = False,
    host: str | None = None,
    model: str | None = None,
) -> Iterator[str]:
    text = message.strip()
    if not text:
        yield _event("error", "Escreva uma pergunta.")
        return
    status = ollama_status(host)
    if not status["ok"]:
        yield _event("error", status["error"] or "Ollama indisponível.")
        return
    chosen = model if model in (status.get("models") or []) else status["model"]
    add_message(portfolio_id, "user", text)
    action = _action_from_message(portfolio_id, text)
    if action:
        yield _event("action", action=action)

    yield _event("status", "Preparando a leitura…")
    snippets: list[dict] = []
    notes = ""
    view = books.positions(portfolio_id)
    tickers = [row["ticker"] for row in view["positions"]]
    if use_news and tickers:
        yield _event("status", "Atualizando notícias da carteira…")
        try:
            refresh_news(tickers)
            embed_name = status.get("embed_model")
            if embed_name:
                yield _event("status", "Indexando notícias…")
                embed_missing(status["host"], embed_name)
            snippets = retrieve(text, tickers, host=status["host"], embed_model=embed_name)
            notes = format_snippets(snippets)
        except Exception:
            notes = format_snippets([])

    history = [{"role": item["role"], "content": item["content"]} for item in list_messages(portfolio_id)]
    context = _context(portfolio_id, view, notes, action)
    messages = build_messages(history, context)
    yield _event("status", f"Respondendo com {chosen}…")
    parts: list[str] = []
    try:
        for kind, piece in iter_chat(status["host"], chosen, messages, think=think):
            if kind == "thinking":
                yield _event("thinking", piece)
            else:
                parts.append(piece)
                yield _event("token", piece)
    except OllamaError as exc:
        partial = "".join(parts).strip()
        text_out = f"{partial}\n\nInterrompido: {exc}".strip() if partial else f"Não consegui consultar o Ollama. {exc}"
        sources = format_sources_markdown(snippets)
        if sources:
            text_out += "\n" + sources
        add_message(portfolio_id, "assistant", text_out)
        yield _event("done", text_out)
        return
    answer = "".join(parts).strip() or "O modelo não devolveu texto."
    sources = format_sources_markdown(snippets)
    if sources:
        answer += "\n" + sources
        yield _event("token", "\n" + sources)
    add_message(portfolio_id, "assistant", answer)
    yield _event("done", answer)


def recent_news(portfolio_id: int, limit: int = 8) -> list[dict]:
    tickers = [row["ticker"] for row in books.positions(portfolio_id)["positions"]]
    return list_recent(tickers, limit=limit)


def refresh_portfolio_news(portfolio_id: int, host: str | None = None) -> dict:
    tickers = [row["ticker"] for row in books.positions(portfolio_id)["positions"]]
    inserted = refresh_news(tickers, force=True) if tickers else 0
    indexed = 0
    status = ollama_status(host)
    if status.get("embed_model"):
        indexed = embed_missing(status["host"], status["embed_model"])
    return {"inserted": inserted, "indexed": indexed, "items": list_recent(tickers, limit=8)}


def _action_from_message(portfolio_id: int, message: str) -> dict | None:
    register = _REGISTER.search(message)
    if register:
        shares, ticker, price = register.group(1), register.group(2), register.group(3)
        return propose_register(portfolio_id, ticker, int(shares), _money(price) if price else None)
    alt = _REGISTER_ALT.search(message)
    if alt:
        ticker, shares, price = alt.group(1), alt.group(2), alt.group(3)
        return propose_register(portfolio_id, ticker, int(shares), _money(price) if price else None)
    suggest = _SUGGEST.search(message)
    if suggest:
        return propose_suggestion(portfolio_id, _money(suggest.group(1)), True)
    return None


def _context(portfolio_id: int, view: dict, notes: str, action: dict | None) -> str:
    frame = books._engine_frame(portfolio_id)
    goal = books.goal(portfolio_id)
    sim = books.last_simulation(portfolio_id)
    summary = None
    buys = None
    last_month = None
    if sim and sim.get("summary"):
        summary = __import__("pandas").DataFrame(sim["summary"])
        last = sim["months"][-1]
        last_month = last["month"]
        buys = __import__("pandas").DataFrame(last["buys"]) if last["buys"] else None
    pending = list_actions(portfolio_id)
    extra = [_action_text(item) for item in pending]
    if action and all(item["id"] != action["id"] for item in pending):
        extra.append(_action_text(action))
    research = notes
    if extra:
        research = (notes + "\n\n" if notes else "") + "Ações pendentes de aprovação (ainda não gravadas na carteira):\n" + "\n".join(extra)
        research += "\nO usuário aprova ou recusa na tela. Não diga que o aporte já foi registrado."
    return build_portfolio_context(
        frame if not frame.empty else None,
        goal_value=goal.get("target_value"),
        goal_date=goal.get("target_date"),
        simulation_summary=summary,
        simulation_last_month=last_month,
        simulation_buys=buys,
        research_notes=research or None,
    )


def _action_text(action: dict) -> str:
    payload = action["payload"]
    if action["kind"] == "suggestion":
        lines = ", ".join(f"{line['ticker']} {line['shares']} cotas" for line in payload.get("lines") or [])
        excluded = ", ".join(payload.get("excluded") or [])
        return f"- Sugestão de R$ {payload.get('total')}: {lines or 'sem compras'}. Fora do automático: {excluded or 'nenhum'}."
    return (
        f"- Registro manual: {payload.get('shares')} cotas de {payload.get('ticker')} "
        f"a R$ {payload.get('price')}."
    )


def _money(raw: str) -> float:
    text = raw.strip().replace("R$", "").strip()
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif text.count(".") == 1 and len(text.split(".")[-1]) == 3:
        text = text.replace(".", "")
    return float(text)


def _event(kind: str, text: str = "", **extra) -> str:
    payload = {"type": kind, "text": text, **extra}
    return json.dumps(payload, ensure_ascii=False) + "\n"
