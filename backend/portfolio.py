"""Leituras e registros da carteira. Os números de compra saem do engine."""

from __future__ import annotations

import io
from datetime import date, datetime

import pandas as pd

from engine.rebalance import run_simulation
from integrations.prices import (
    fetch_benchmark_series,
    fetch_dividend_data_batch,
    fetch_historical_closes,
    fetch_prices,
)
from storage.db import (
    add_aporte,
    clear_aportes,
    create_portfolio,
    get_aportes,
    get_goal,
    get_or_create_user,
    list_portfolios,
    list_users,
    load_portfolio,
    register_aport,
    save_portfolio,
    set_goal,
    update_asset_price,
)

_LAST_SIM: dict[int, dict] = {}


def users() -> list[dict]:
    return [{"id": user_id, "name": name} for user_id, name in list_users()]


def create_user(name: str) -> dict:
    user_id = get_or_create_user(name.strip())
    return {"id": user_id, "name": name.strip()}


def portfolios(user_id: int) -> list[dict]:
    return [{"id": portfolio_id, "name": name} for portfolio_id, name in list_portfolios(user_id)]


def create_named_portfolio(user_id: int, name: str) -> dict:
    portfolio_id = create_portfolio(user_id, name.strip())
    return {"id": portfolio_id, "name": name.strip()}


def positions(portfolio_id: int) -> dict:
    df = _clean(load_portfolio(portfolio_id))
    if df.empty:
        return {
            "positions": [],
            "total": 0.0,
            "count": 0,
            "desvio": 0.0,
            "hhi": 0.0,
            "top3_pct": 0.0,
            "sectors": [],
            "risks": [],
            "low_priority": [],
            "sector_hint": None,
        }
    df["current_value"] = (df["price"] * df["shares"]).round(2)
    total = float(df["current_value"].sum())
    df["weight_pct"] = (df["current_value"] / total * 100).round(2) if total else 0.0
    df["target_weight_pct"] = pd.to_numeric(df["target_weight_pct"], errors="coerce").fillna(0).round(2)
    df["delta_pct"] = (df["weight_pct"] - df["target_weight_pct"]).round(2)
    df["average_price"] = pd.to_numeric(df.get("average_price", df["price"]), errors="coerce").fillna(df["price"]).round(2)
    weights = (df["current_value"] / total).tolist() if total else []
    hhi = round(sum(w * w for w in weights), 4)
    top3 = round(float(df["current_value"].nlargest(min(3, len(df))).sum() / total * 100), 1) if total else 0.0
    desvio = round(float(df["delta_pct"].abs().mean()), 2)
    low = df.loc[df["risk_level"].map(_is_alto), "ticker"].astype(str).tolist()
    sectors = _sector_rows(df)
    labeled = df.copy()
    labeled["risk"] = labeled["risk_level"].replace("", "Sem classificação")
    risks = labeled.groupby("risk", as_index=False)["current_value"].sum().rename(columns={"current_value": "value"})
    hint = _sector_hint(df)
    rows = []
    for _, row in df.sort_values("delta_pct").iterrows():
        rows.append(
            {
                "ticker": str(row["ticker"]),
                "sector": str(row["sector"] or ""),
                "risk_level": str(row["risk_level"] or ""),
                "price": round(float(row["price"]), 2),
                "average_price": round(float(row["average_price"]), 2),
                "shares": int(row["shares"]),
                "current_value": round(float(row["current_value"]), 2),
                "weight_pct": round(float(row["weight_pct"]), 2),
                "target_weight_pct": round(float(row["target_weight_pct"]), 2),
                "delta_pct": round(float(row["delta_pct"]), 2),
                "low_priority": _is_alto(row["risk_level"]),
            }
        )
    return {
        "positions": rows,
        "total": round(total, 2),
        "count": len(rows),
        "desvio": desvio,
        "hhi": hhi,
        "top3_pct": top3,
        "sectors": sectors,
        "risks": [{"risk": str(r["risk"]), "value": round(float(r["value"]), 2)} for _, r in risks.iterrows()],
        "low_priority": low,
        "sector_hint": hint,
    }


def quote(ticker: str) -> dict:
    symbol = ticker.strip().upper()
    prices = fetch_prices([symbol])
    price = prices.get(symbol)
    return {"ticker": symbol, "price": round(float(price), 2) if price else None}


def refresh_prices(portfolio_id: int) -> dict:
    df = _clean(load_portfolio(portfolio_id))
    if df.empty:
        return {"updated": 0, "failed": []}
    tickers = df["ticker"].astype(str).str.strip().str.upper().tolist()
    prices = fetch_prices(tickers)
    updated = 0
    failed = []
    for ticker in df["ticker"].astype(str):
        price = prices.get(ticker.strip().upper())
        if price and price > 0 and update_asset_price(portfolio_id, ticker.strip(), float(price)):
            updated += 1
        else:
            failed.append(ticker.strip())
    return {"updated": updated, "failed": failed}


def import_file(portfolio_id: int, filename: str, raw: bytes) -> dict:
    frame = pd.read_excel(io.BytesIO(raw)) if filename.lower().endswith(".xlsx") else pd.read_csv(io.BytesIO(raw))
    required = ["ticker", "price", "shares", "target_weight_pct"]
    missing = [col for col in required if col not in frame.columns]
    if missing:
        raise ValueError("O arquivo deve conter: ticker, price, shares, target_weight_pct.")
    for col in ("sector", "risk_level"):
        if col not in frame.columns:
            frame[col] = ""
        frame[col] = frame[col].astype("object").where(frame[col].notna(), "").astype(str).replace("nan", "")
    if "preco_medio" not in frame.columns and "average_price" not in frame.columns:
        frame["preco_medio"] = frame["price"]
    save_portfolio(portfolio_id, frame, source_type="CSV")
    clear_aportes(portfolio_id)
    today = date.today().isoformat()
    assets = frame[~frame["ticker"].astype(str).str.contains("TOTAL", na=False)]
    for _, row in assets.iterrows():
        paid = row["preco_medio"] if "preco_medio" in row.index and pd.notna(row["preco_medio"]) else row["price"]
        add_aporte(portfolio_id, str(row["ticker"]).strip(), today, int(row["shares"]), float(paid))
    return positions(portfolio_id)


def export_positions_csv(portfolio_id: int) -> str:
    df = _clean(load_portfolio(portfolio_id))
    columns = [col for col in ("ticker", "sector", "risk_level", "price", "shares", "target_weight_pct", "average_price") if col in df.columns]
    return df[columns].to_csv(index=False) if not df.empty else "ticker,sector,risk_level,price,shares,target_weight_pct\n"


def recommend(portfolio_id: int, amount: float, round_quotes: bool = True) -> dict:
    df = _engine_frame(portfolio_id)
    if df.empty:
        raise ValueError("A carteira não tem ativos.")
    snapshots, _resumo = run_simulation(df, float(amount), 1, round_quotes)
    month = snapshots["Mes_1"]
    return _recommendation_from_month(month, float(amount))


def simulate(portfolio_id: int, amount: float, months: int, round_quotes: bool = True) -> dict:
    df = _engine_frame(portfolio_id)
    if df.empty:
        raise ValueError("A carteira não tem ativos.")
    snapshots, resumo = run_simulation(df, float(amount), int(months), round_quotes)
    payload = _simulation_payload(snapshots, resumo, float(amount), int(months))
    _LAST_SIM[portfolio_id] = payload
    return payload


def last_simulation(portfolio_id: int) -> dict | None:
    return _LAST_SIM.get(portfolio_id)


def simulation_workbook(portfolio_id: int) -> bytes:
    payload = _LAST_SIM.get(portfolio_id)
    if not payload:
        raise ValueError("Execute a simulação antes de exportar.")
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for month in payload["months"]:
            rows = list(month["positions"])
            rows.append({"ticker": "TOTAL", "value_to_invest": month["total_invested"]})
            pd.DataFrame(rows).to_excel(writer, sheet_name=month["month"][:31], index=False)
    return buffer.getvalue()


def register_existing(portfolio_id: int, ticker: str, shares: int, price: float) -> dict:
    symbol = ticker.strip().upper()
    if shares <= 0 or price <= 0:
        raise ValueError("Cotas e preço precisam ser maiores que zero.")
    if not register_aport(portfolio_id, symbol, int(shares), float(price)):
        raise ValueError("Ticker não encontrado nesta carteira.")
    return positions(portfolio_id)


def register_new(
    portfolio_id: int,
    ticker: str,
    shares: int,
    price: float,
    sector: str,
    risk_level: str,
    target_weight_pct: float,
) -> dict:
    symbol = ticker.strip().upper()
    if shares <= 0 or price < 0 or not symbol:
        raise ValueError("Informe ticker, cotas e preço.")
    current = _clean(load_portfolio(portfolio_id))
    exists = symbol in set(current["ticker"].astype(str).str.upper()) if not current.empty else False
    if exists:
        return register_existing(portfolio_id, symbol, shares, price)
    if not sector.strip():
        raise ValueError("Informe o setor do ativo novo.")
    frame = pd.DataFrame(
        [
            {
                "ticker": symbol,
                "sector": sector.strip(),
                "risk_level": risk_level.strip(),
                "price": float(price),
                "shares": int(shares),
                "target_weight_pct": float(target_weight_pct),
                "average_price": float(price),
            }
        ]
    )
    save_portfolio(portfolio_id, frame)
    add_aporte(portfolio_id, symbol, date.today().isoformat(), int(shares), float(price))
    return positions(portfolio_id)


def apply_lines(portfolio_id: int, lines: list[dict]) -> dict:
    for line in lines:
        shares = int(line["shares"])
        if shares <= 0:
            continue
        register_existing(portfolio_id, str(line["ticker"]), shares, float(line["price"]))
    return positions(portfolio_id)


def aportes(portfolio_id: int) -> list[dict]:
    frame = get_aportes(portfolio_id)
    if frame is None or frame.empty:
        return []
    return [
        {
            "date": str(row["aporte_date"])[:10],
            "ticker": str(row["ticker"]),
            "shares": int(row["shares_added"]),
            "price": round(float(row["price_paid"]), 2),
            "value": round(float(row["shares_added"]) * float(row["price_paid"]), 2),
        }
        for _, row in frame.iterrows()
    ]


def evolution(portfolio_id: int) -> dict:
    frame = get_aportes(portfolio_id)
    real = _clean(load_portfolio(portfolio_id))
    if (frame is None or frame.empty) and not real.empty:
        today = date.today().isoformat()
        frame = pd.DataFrame(
            [
                {
                    "aporte_date": today,
                    "ticker": str(row["ticker"]).strip().upper(),
                    "shares_added": int(row["shares"]),
                    "price_paid": float(row["price"]),
                }
                for _, row in real.iterrows()
            ]
        )
    if frame is None or frame.empty:
        return {"points": [], "ifix": [], "summary": None, "note": "Sem aportes para montar a evolução."}
    frame = frame.copy()
    frame["ticker"] = frame["ticker"].astype(str).str.strip().str.upper()
    frame["aporte_date"] = pd.to_datetime(frame["aporte_date"], errors="coerce").dt.normalize()
    frame = frame.dropna(subset=["aporte_date"])
    frame["valor_aporte"] = frame["shares_added"] * frame["price_paid"]
    tickers = frame["ticker"].unique().tolist()
    dates = sorted(frame["aporte_date"].unique().tolist())
    today = pd.Timestamp(date.today())
    if today not in dates:
        dates.append(today)
        dates.sort()
    try:
        history = fetch_historical_closes(tickers, period="max")
    except Exception:
        history = {}
    today_price = {str(row["ticker"]).strip().upper(): float(row["price"]) for _, row in real.iterrows()} if not real.empty else {}
    points = []
    for stamp in dates:
        stamp = pd.Timestamp(stamp)
        market = 0.0
        for ticker in tickers:
            held = frame.loc[(frame["ticker"] == ticker) & (frame["aporte_date"] <= stamp), "shares_added"].sum()
            if held <= 0:
                continue
            price = _price_on(history.get(ticker), stamp, today_price.get(ticker), frame, ticker)
            if price:
                market += float(held) * price
        contributed = float(frame.loc[frame["aporte_date"] <= stamp, "valor_aporte"].sum())
        points.append(
            {
                "date": stamp.strftime("%Y-%m-%d"),
                "market": round(market, 2),
                "contributed": round(contributed, 2),
                "gain": round(market - contributed, 2),
            }
        )
    ifix = _ifix_base(points)
    summary = None
    if points:
        last = points[-1]
        base = last["contributed"] or 0
        summary = {
            "market": last["market"],
            "contributed": last["contributed"],
            "gain": last["gain"],
            "gain_pct": round(100 * last["gain"] / base, 1) if base else 0.0,
        }
    return {"points": points, "ifix": ifix, "summary": summary, "note": None}


def goal(portfolio_id: int) -> dict:
    value, target_date = get_goal(portfolio_id)
    hint = None
    if value and target_date:
        months = max(1, (datetime.fromisoformat(str(target_date)[:10]).date() - date.today()).days // 30)
        current = positions(portfolio_id)["total"]
        annual = 0.06
        monthly = (1 + annual) ** (1 / 12) - 1
        factor = (1 + monthly) ** months
        if factor != 1 and monthly:
            payment = (float(value) - current * factor) / ((factor - 1) / monthly)
        else:
            payment = (float(value) - current) / months
        hint = {
            "months": months,
            "suggested_monthly": round(max(0.0, payment), 2),
            "current": round(current, 2),
            "annual_return": annual,
        }
    return {"target_value": value, "target_date": target_date, "hint": hint}


def save_goal(portfolio_id: int, target_value: float, target_date: str) -> dict:
    set_goal(portfolio_id, float(target_value), target_date[:10])
    return goal(portfolio_id)


def dividends(portfolio_id: int) -> dict:
    df = _clean(load_portfolio(portfolio_id))
    if df.empty:
        return {"annual": 0, "monthly": 0, "yield_pct": 0, "rows": [], "calendar": [], "history": []}
    tickers = df["ticker"].astype(str).str.strip().str.upper().unique().tolist()
    yields, histories = fetch_dividend_data_batch(tickers, max_workers=6)
    rows = []
    annual = 0.0
    invested = 0.0
    shares = {}
    for _, row in df.iterrows():
        ticker = str(row["ticker"]).strip().upper()
        qty = int(row["shares"])
        shares[ticker] = qty
        value = float(row["price"]) * qty
        invested += value
        yld = yields.get(ticker)
        proj = value * yld if yld and yld > 0 else 0.0
        annual += proj
        rows.append(
            {
                "ticker": ticker,
                "shares": qty,
                "price": round(float(row["price"]), 2),
                "value": round(value, 2),
                "yield_pct": round(yld * 100, 2) if yld and yld > 0 else None,
                "annual": round(proj, 2) if proj else 0.0,
                "monthly": round(proj / 12, 2) if proj else 0.0,
            }
        )
    calendar = _dividend_calendar(tickers, histories, shares)
    history = _dividend_history(histories, shares)
    return {
        "annual": round(annual, 2),
        "monthly": round(annual / 12, 2) if annual else 0.0,
        "yield_pct": round(annual / invested * 100, 2) if invested else 0.0,
        "rows": rows,
        "calendar": calendar,
        "history": history[:60],
    }


def _recommendation_from_month(month: pd.DataFrame, amount: float) -> dict:
    work = month[~month["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
    excluded = work.loc[work["risk_level"].map(_is_alto), "ticker"].astype(str).tolist() if "risk_level" in work.columns else []
    buys = work[work["buy_shares"] > 0].sort_values("value_to_invest", ascending=False)
    lines = [
        {
            "ticker": str(row["ticker"]),
            "shares": int(row["buy_shares"]),
            "price": round(float(row["price"]), 2),
            "value": round(float(row["value_to_invest"]), 2),
            "weight_before_pct": round(float(row.get("weight_before_pct") or 0), 2),
            "target_weight_pct": round(float(row.get("target_weight_pct") or 0), 2),
            "weight_after_pct": round(float(row.get("weight_after_pct") or 0), 2),
        }
        for _, row in buys.iterrows()
    ]
    total = round(sum(line["value"] for line in lines), 2)
    return {"amount": round(amount, 2), "total": total, "lines": lines, "excluded": excluded}


def _simulation_payload(snapshots: dict, resumo: pd.DataFrame, amount: float, months: int) -> dict:
    month_rows = []
    for name in sorted(snapshots, key=lambda item: int(str(item).split("_")[1])):
        frame = snapshots[name]
        work = frame[~frame["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
        buys = work[work["buy_shares"] > 0]
        positions_rows = []
        for _, row in work.iterrows():
            positions_rows.append(
                {
                    "ticker": str(row["ticker"]),
                    "sector": str(row.get("sector") or ""),
                    "risk_level": str(row.get("risk_level") or ""),
                    "price": round(float(row["price"]), 2),
                    "shares": int(row["shares"]),
                    "buy_shares": int(row["buy_shares"]),
                    "value_to_invest": round(float(row["value_to_invest"]), 2),
                    "weight_after_pct": round(float(row.get("weight_after_pct") or 0), 2),
                    "target_weight_pct": round(float(row.get("target_weight_pct") or 0), 2),
                }
            )
        month_rows.append(
            {
                "month": name,
                "total_invested": round(float(buys["value_to_invest"].sum()), 2),
                "buys": [row for row in positions_rows if row["buy_shares"] > 0],
                "positions": positions_rows,
            }
        )
    summary = [
        {"month": str(row["month"]), "total_invested": round(float(row["total_invested"]), 2)}
        for _, row in resumo.iterrows()
    ]
    return {"amount": amount, "month_count": months, "summary": summary, "months": month_rows}


def _engine_frame(portfolio_id: int) -> pd.DataFrame:
    df = _clean(load_portfolio(portfolio_id))
    if df.empty:
        return df
    keep = ["ticker", "price", "shares", "target_weight_pct", "sector", "risk_level"]
    return df[keep].copy()


def _clean(df: pd.DataFrame | None) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["ticker", "sector", "risk_level", "price", "shares", "target_weight_pct", "average_price"])
    work = df[~df["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
    for col in ("sector", "risk_level"):
        if col not in work.columns:
            work[col] = ""
        work[col] = work[col].fillna("").astype(str)
    if "average_price" not in work.columns:
        work["average_price"] = work["price"]
    return work


def _is_alto(value) -> bool:
    return str(value or "").strip().lower() == "alto"


def _sector_rows(df: pd.DataFrame) -> list[dict]:
    grouped = df.groupby("sector", as_index=False).agg(value=("current_value", "sum"), target=("target_weight_pct", "sum"))
    total = float(grouped["value"].sum()) or 1.0
    rows = []
    for _, row in grouped.iterrows():
        current = float(row["value"]) / total * 100
        rows.append(
            {
                "sector": str(row["sector"] or "Sem setor"),
                "value": round(float(row["value"]), 2),
                "weight_pct": round(current, 2),
                "target_pct": round(float(row["target"]), 2),
                "gap_pct": round(current - float(row["target"]), 2),
            }
        )
    return sorted(rows, key=lambda item: item["gap_pct"])


def _sector_hint(df: pd.DataFrame) -> dict | None:
    preferred = df.loc[~df["risk_level"].map(_is_alto)]
    if preferred.empty:
        preferred = df
    grouped = preferred.groupby("sector", as_index=False).agg(value=("current_value", "sum"), target=("target_weight_pct", "sum"))
    total = float(grouped["value"].sum()) or 1.0
    grouped["gap"] = grouped["value"] / total * 100 - grouped["target"]
    row = grouped.sort_values("gap").iloc[0]
    if float(row["gap"]) >= 0:
        return {"sector": str(row["sector"]), "gap_pct": round(float(row["gap"]), 2), "balanced": True}
    return {"sector": str(row["sector"]), "gap_pct": round(float(row["gap"]), 2), "balanced": False}


def _price_on(series, stamp, today_price, frame, ticker) -> float | None:
    if series is not None and not getattr(series, "empty", True):
        try:
            value = series.asof(stamp)
            if pd.notna(value) and float(value) > 0:
                return float(value)
        except Exception:
            pass
    if stamp.date() == date.today() and today_price and today_price > 0:
        return today_price
    paid = frame.loc[(frame["ticker"] == ticker) & (frame["aporte_date"] <= stamp)].sort_values("aporte_date", ascending=False)
    if not paid.empty:
        return float(paid.iloc[0]["price_paid"])
    return None


def _ifix_base(points: list[dict]) -> list[dict]:
    if not points:
        return []
    try:
        series = fetch_benchmark_series("^IFIX", period="max")
    except Exception:
        return []
    if series is None or series.empty:
        return []
    values = []
    for point in points:
        try:
            value = series.asof(pd.Timestamp(point["date"]))
        except Exception:
            value = None
        values.append(None if value is None or pd.isna(value) else float(value))
    base = next((value for value in values if value), None)
    if not base:
        return []
    return [
        {"date": point["date"], "value": round(100 * value / base, 2) if value else None}
        for point, value in zip(points, values)
    ]


def _dividend_calendar(tickers, histories, shares) -> list[dict]:
    today = date.today()
    cutoff = pd.Timestamp(today.replace(year=today.year - 1))
    monthly = {}
    for ticker in tickers:
        series = histories.get(ticker)
        if series is None or getattr(series, "empty", True):
            continue
        work = series.copy()
        if getattr(work.index, "tz", None) is not None:
            work.index = work.index.tz_localize(None)
        work = work[work.index >= cutoff]
        for month in range(1, 13):
            monthly[(ticker, month)] = float(work[work.index.month == month].sum())
    rows = []
    for offset in range(12):
        cursor = (today.year * 12 + today.month - 1) + offset
        year, month = divmod(cursor, 12)
        month += 1
        total = 0.0
        names = []
        for ticker in tickers:
            value = monthly.get((ticker, month), 0) * int(shares.get(ticker, 0))
            if value > 0:
                total += value
                names.append(ticker)
        rows.append({"month": f"{month:02d}/{year}", "value": round(total, 2), "tickers": sorted(names)})
    return rows


def _dividend_history(histories, shares) -> list[dict]:
    rows = []
    for ticker, series in histories.items():
        if series is None or getattr(series, "empty", True):
            continue
        work = series.copy()
        if getattr(work.index, "tz", None) is not None:
            work.index = work.index.tz_localize(None)
        qty = int(shares.get(ticker, 0))
        for stamp, value in work.items():
            per_share = float(value)
            rows.append(
                {
                    "date": pd.Timestamp(stamp).strftime("%Y-%m-%d"),
                    "ticker": ticker,
                    "per_share": round(per_share, 4),
                    "total": round(per_share * qty, 2),
                }
            )
    rows.sort(key=lambda item: item["date"], reverse=True)
    return rows
