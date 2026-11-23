"""API local. Sobe com: uvicorn backend.main:app --host 127.0.0.1 --port 8000"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from backend import portfolio as books
from backend.assistant import (
    conversation,
    iter_reply,
    ollama_status,
    propose_register,
    propose_suggestion,
    recent_news,
    refresh_portfolio_news,
    reset_conversation,
)
from backend.store import delete_action, get_action, mark_action

app = FastAPI(title="FIIs Rebalancer", version="2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:3000", "http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class NameBody(BaseModel):
    name: str


class AmountBody(BaseModel):
    amount: float = Field(gt=0)
    round_quotes: bool = True
    months: int = Field(default=12, ge=1, le=120)


class ExistingAporte(BaseModel):
    ticker: str
    shares: int = Field(gt=0)
    price: float = Field(gt=0)


class NewAsset(BaseModel):
    ticker: str
    shares: int = Field(gt=0)
    price: float = Field(ge=0)
    sector: str
    risk_level: str = ""
    target_weight_pct: float = Field(default=0, ge=0, le=100)


class GoalBody(BaseModel):
    target_value: float = Field(gt=0)
    target_date: str


class ChatBody(BaseModel):
    portfolio_id: int
    message: str
    use_news: bool = True
    think: bool = False
    host: str | None = None
    model: str | None = None


class RegisterProposal(BaseModel):
    ticker: str
    shares: int = Field(gt=0)
    price: float | None = None
    sector: str = ""
    risk_level: str = ""
    target_weight_pct: float = 0


def _guard(fn):
    try:
        return fn()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/ollama")
def ollama(host: str | None = None):
    return ollama_status(host)


@app.get("/users")
def get_users():
    return books.users()


@app.post("/users")
def post_user(body: NameBody):
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="Informe o nome do usuário.")
    return books.create_user(body.name)


@app.get("/users/{user_id}/portfolios")
def get_portfolios(user_id: int):
    return books.portfolios(user_id)


@app.post("/users/{user_id}/portfolios")
def post_portfolio(user_id: int, body: NameBody):
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="Informe o nome da carteira.")
    return books.create_named_portfolio(user_id, body.name)


@app.get("/portfolios/{portfolio_id}/positions")
def get_positions(portfolio_id: int):
    return books.positions(portfolio_id)


@app.post("/portfolios/{portfolio_id}/import")
async def post_import(portfolio_id: int, file: UploadFile = File(...)):
    raw = await file.read()
    return _guard(lambda: books.import_file(portfolio_id, file.filename or "carteira.csv", raw))


@app.get("/portfolios/{portfolio_id}/export.csv")
def get_export(portfolio_id: int):
    return Response(
        books.export_positions_csv(portfolio_id),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=carteira.csv"},
    )


@app.post("/portfolios/{portfolio_id}/prices/refresh")
def post_prices(portfolio_id: int):
    return books.refresh_prices(portfolio_id)


@app.get("/quotes/{ticker}")
def get_quote(ticker: str):
    return books.quote(ticker)


@app.post("/portfolios/{portfolio_id}/recommendation")
def post_recommendation(portfolio_id: int, body: AmountBody):
    return _guard(lambda: books.recommend(portfolio_id, body.amount, body.round_quotes))


@app.post("/portfolios/{portfolio_id}/simulation")
def post_simulation(portfolio_id: int, body: AmountBody):
    return _guard(lambda: books.simulate(portfolio_id, body.amount, body.months, body.round_quotes))


@app.get("/portfolios/{portfolio_id}/simulation")
def get_simulation(portfolio_id: int):
    payload = books.last_simulation(portfolio_id)
    if not payload:
        raise HTTPException(status_code=404, detail="Nenhuma simulação nesta sessão.")
    return payload


@app.get("/portfolios/{portfolio_id}/simulation.xlsx")
def get_simulation_xlsx(portfolio_id: int):
    try:
        data = books.simulation_workbook(portfolio_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=simulacao.xlsx"},
    )


@app.get("/portfolios/{portfolio_id}/aportes")
def get_aportes(portfolio_id: int):
    return books.aportes(portfolio_id)


@app.post("/portfolios/{portfolio_id}/aportes")
def post_aporte(portfolio_id: int, body: ExistingAporte):
    return _guard(lambda: books.register_existing(portfolio_id, body.ticker, body.shares, body.price))


@app.post("/portfolios/{portfolio_id}/assets")
def post_asset(portfolio_id: int, body: NewAsset):
    return _guard(
        lambda: books.register_new(
            portfolio_id,
            body.ticker,
            body.shares,
            body.price,
            body.sector,
            body.risk_level,
            body.target_weight_pct,
        )
    )


@app.get("/portfolios/{portfolio_id}/evolution")
def get_evolution(portfolio_id: int):
    return books.evolution(portfolio_id)


@app.get("/portfolios/{portfolio_id}/goal")
def get_goal_route(portfolio_id: int):
    return books.goal(portfolio_id)


@app.put("/portfolios/{portfolio_id}/goal")
def put_goal(portfolio_id: int, body: GoalBody):
    return books.save_goal(portfolio_id, body.target_value, body.target_date)


@app.get("/portfolios/{portfolio_id}/dividends")
def get_dividends(portfolio_id: int):
    return books.dividends(portfolio_id)


@app.get("/portfolios/{portfolio_id}/news")
def get_news(portfolio_id: int):
    return recent_news(portfolio_id)


@app.post("/portfolios/{portfolio_id}/news/refresh")
def post_news(portfolio_id: int):
    return refresh_portfolio_news(portfolio_id)


@app.get("/portfolios/{portfolio_id}/assistant")
def get_assistant(portfolio_id: int):
    return conversation(portfolio_id)


@app.delete("/portfolios/{portfolio_id}/assistant")
def delete_assistant(portfolio_id: int):
    reset_conversation(portfolio_id)
    return {"ok": True}


@app.post("/assistant/chat")
def post_chat(body: ChatBody):
    def chunks():
        yield from iter_reply(
            body.portfolio_id,
            body.message,
            use_news=body.use_news,
            think=body.think,
            host=body.host,
            model=body.model,
        )

    return StreamingResponse(chunks(), media_type="application/x-ndjson")


@app.post("/portfolios/{portfolio_id}/actions/suggestion")
def post_suggestion(portfolio_id: int, body: AmountBody):
    return _guard(lambda: propose_suggestion(portfolio_id, body.amount, body.round_quotes))


@app.post("/portfolios/{portfolio_id}/actions/register")
def post_register_action(portfolio_id: int, body: RegisterProposal):
    return _guard(
        lambda: propose_register(
            portfolio_id,
            body.ticker,
            body.shares,
            body.price,
            body.sector,
            body.risk_level,
            body.target_weight_pct,
        )
    )


@app.post("/portfolios/{portfolio_id}/actions/{action_id}/approve")
def approve(portfolio_id: int, action_id: str):
    action = get_action(portfolio_id, action_id)
    if not action or action["status"] != "pending":
        raise HTTPException(status_code=404, detail="Pendência não encontrada.")
    payload = action["payload"]
    try:
        if action["kind"] == "suggestion":
            result = books.apply_lines(portfolio_id, payload.get("lines") or [])
        elif action["kind"] == "register":
            if payload.get("is_new"):
                result = books.register_new(
                    portfolio_id,
                    payload["ticker"],
                    int(payload["shares"]),
                    float(payload["price"]),
                    payload.get("sector") or "Outros",
                    payload.get("risk_level") or "",
                    float(payload.get("target_weight_pct") or 0),
                )
            else:
                result = books.register_existing(
                    portfolio_id,
                    payload["ticker"],
                    int(payload["shares"]),
                    float(payload["price"]),
                )
        else:
            raise HTTPException(status_code=400, detail="Tipo de pendência desconhecido.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mark_action(portfolio_id, action_id, "approved")
    return {"action_id": action_id, "positions": result}


@app.post("/portfolios/{portfolio_id}/actions/{action_id}/reject")
def reject(portfolio_id: int, action_id: str):
    if not delete_action(portfolio_id, action_id):
        raise HTTPException(status_code=404, detail="Pendência não encontrada.")
    return {"ok": True}
