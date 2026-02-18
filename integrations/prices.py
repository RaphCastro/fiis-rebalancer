"""
Busca de cotações atuais para ativos B3 via Yahoo Finance (yfinance).
Tickers B3 usam sufixo .SA (ex.: HGLG11 -> HGLG11.SA).
"""

import pandas as pd
from concurrent.futures import ThreadPoolExecutor, as_completed

__all__ = [
    "fetch_prices",
    "fetch_historical_closes",
    "fetch_benchmark_series",
    "get_dividend_yield",
    "get_dividend_history",
    "fetch_dividend_data_batch",
]


def fetch_benchmark_series(symbol: str = "^IFIX", period: str = "max") -> pd.Series:
    """Busca série histórica de um índice/benchmark (ex.: ^IFIX para FIIs). Retorna Series com DatetimeIndex (Close)."""
    if yf is None:
        return pd.Series(dtype=float)
    try:
        obj = yf.Ticker(symbol)
        hist = obj.history(period=period, interval="1d", auto_adjust=True)
        if hist is not None and not hist.empty:
            for c in hist.columns:
                name = c if isinstance(c, str) else (c[-1] if hasattr(c, "__len__") and len(c) else str(c))
                if str(name).lower() == "close":
                    return hist[c].dropna()
    except Exception:
        pass
    return pd.Series(dtype=float)

# yfinance opcional para não quebrar se não estiver instalado
try:
    import yfinance as yf
except ImportError:
    yf = None


def _ticker_b3(symbol: str) -> str:
    """Retorna símbolo com sufixo .SA se ainda não tiver (B3)."""
    s = str(symbol).strip().upper()
    if not s.endswith(".SA"):
        s = f"{s}.SA"
    return s


def _get_price_from_history(hist) -> float | None:
    """Extrai último preço de fechamento do DataFrame de histórico."""
    if hist is None or hist.empty:
        return None
    # hist.columns pode ser Index(['Open','High','Low','Close','Volume']) ou MultiIndex
    close_col = None
    for c in hist.columns:
        name = c if isinstance(c, str) else (c[-1] if hasattr(c, "__len__") and len(c) else str(c))
        if str(name).lower() == "close":
            close_col = c
            break
    if close_col is not None:
        try:
            val = hist[close_col].dropna()
            if not val.empty:
                return float(val.iloc[-1])
        except (IndexError, TypeError, ValueError, KeyError):
            pass
    return None


def fetch_prices(tickers: list[str]) -> dict[str, float | None]:
    """
    Busca preço de fechamento mais recente para cada ticker (B3).
    Usa history(period) e, se vazio, fast_info['lastPrice'].
    Retorna dicionário {ticker_original: preço ou None se falha}.
    """
    if yf is None:
        return {str(t).strip().upper(): None for t in tickers}

    result: dict[str, float | None] = {}
    for ticker in tickers:
        t_clean = str(ticker).strip().upper()
        sym = _ticker_b3(ticker)
        price = None
        try:
            obj = yf.Ticker(sym)
            hist = obj.history(period="1mo", interval="1d", auto_adjust=True)
            price = _get_price_from_history(hist)
            if price is None:
                try:
                    fi = getattr(obj, "fast_info", None)
                    if fi is not None:
                        price = fi.get("lastPrice") if hasattr(fi, "get") else getattr(fi, "lastPrice", None)
                except Exception:
                    pass
            if price is None:
                try:
                    info = getattr(obj, "info", None)
                    if isinstance(info, dict):
                        price = info.get("regularMarketPrice") or info.get("currentPrice")
                except Exception:
                    pass
            if price is not None:
                price = float(price)
        except Exception:
            price = None
        result[t_clean] = price if (price is not None and price > 0) else None
    return result


def fetch_historical_closes(tickers: list[str], period: str = "1y") -> dict[str, pd.Series]:
    """
    Busca série histórica de preço de fechamento para cada ticker (B3).
    Retorna {ticker: Series com index DatetimeIndex e valores de Close}.
    """
    if yf is None:
        return {str(t).strip().upper(): pd.Series(dtype=float) for t in tickers}
    result: dict[str, pd.Series] = {}
    for ticker in tickers:
        t_clean = str(ticker).strip().upper()
        sym = _ticker_b3(ticker)
        try:
            obj = yf.Ticker(sym)
            hist = obj.history(period=period, interval="1d", auto_adjust=True)
            if hist is not None and not hist.empty:
                close_col = None
                for c in hist.columns:
                    name = c if isinstance(c, str) else (c[-1] if hasattr(c, "__len__") and len(c) else str(c))
                    if str(name).lower() == "close":
                        close_col = c
                        break
                if close_col is not None:
                    result[t_clean] = hist[close_col].dropna()
                else:
                    result[t_clean] = pd.Series(dtype=float)
            else:
                result[t_clean] = pd.Series(dtype=float)
        except Exception:
            result[t_clean] = pd.Series(dtype=float)
    return result


def get_dividend_yield(ticker: str) -> float | None:
    """Retorna dividend yield anual (0–1) do ticker, se disponível no Yahoo (ex.: 0.06 = 6%)."""
    if yf is None:
        return None
    try:
        sym = _ticker_b3(ticker)
        obj = yf.Ticker(sym)
        info = getattr(obj, "info", None)
        if isinstance(info, dict):
            y = info.get("trailingAnnualDividendYield") or info.get("yield") or info.get("dividendYield")
            if y is not None:
                y = float(y)
                if y > 1:
                    y = y / 100.0
                return y
    except Exception:
        pass
    return None


def get_dividend_history(ticker: str, period: str = "max") -> pd.Series:
    """Retorna série de dividendos pagos (index = data, valor = valor pago)."""
    if yf is None:
        return pd.Series(dtype=float)
    try:
        sym = _ticker_b3(ticker)
        obj = yf.Ticker(sym)
        div = getattr(obj, "dividends", None)
        if div is not None and hasattr(div, "dropna"):
            s = div.dropna()
            if isinstance(s, pd.Series) and not s.empty:
                return s
    except Exception:
        pass
    return pd.Series(dtype=float)


def _fetch_one_ticker_dividend_data(ticker: str) -> tuple[str, float | None, pd.Series]:
    """Busca yield e histórico de um ticker; retorna (ticker, yield, series)."""
    t_clean = str(ticker).strip().upper()
    yield_val = get_dividend_yield(ticker)
    hist = get_dividend_history(ticker)
    return (t_clean, yield_val, hist)


def fetch_dividend_data_batch(
    tickers: list[str],
    max_workers: int = 4,
) -> tuple[dict[str, float | None], dict[str, pd.Series]]:
    """Busca dividend yield e histórico para vários tickers em paralelo. Retorna (yields, histories)."""
    if not tickers or yf is None:
        return {}, {}
    yields_out: dict[str, float | None] = {}
    histories_out: dict[str, pd.Series] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_fetch_one_ticker_dividend_data, t): t for t in tickers}
        for fut in as_completed(futures):
            try:
                t_clean, y, ser = fut.result()
                yields_out[t_clean] = y
                if ser is not None and not ser.empty:
                    histories_out[t_clean] = ser
            except Exception:
                pass
    return yields_out, histories_out
