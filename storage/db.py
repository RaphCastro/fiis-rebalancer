"""
Persistência SQLite para carteira de FIIs.
Suporta múltiplos usuários e múltiplas carteiras por usuário.
"""

from pathlib import Path
from datetime import datetime
from typing import Any

import pandas as pd
import sqlite3


# -----------------------------------------------------------------------------
# Caminho padrão do banco
# -----------------------------------------------------------------------------

def _default_db_path() -> Path:
    base = Path(__file__).resolve().parent.parent
    data_dir = base / "data"
    data_dir.mkdir(exist_ok=True)
    return data_dir / "portfolio.db"


# -----------------------------------------------------------------------------
# Schema: usuários e carteiras
# -----------------------------------------------------------------------------

_SCHEMA_CORE = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS portfolios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    created_at TEXT,
    UNIQUE(user_id, name)
);

CREATE TABLE IF NOT EXISTS portfolio_assets (
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    ticker TEXT NOT NULL,
    sector TEXT,
    risk_level TEXT,
    price REAL,
    shares INTEGER,
    target_weight_pct REAL,
    average_price REAL,
    updated_at TEXT,
    source_type TEXT,
    PRIMARY KEY (portfolio_id, ticker)
);

CREATE TABLE IF NOT EXISTS portfolio_goals (
    portfolio_id INTEGER PRIMARY KEY REFERENCES portfolios(id) ON DELETE CASCADE,
    target_value REAL NOT NULL,
    target_date TEXT NOT NULL,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS monthly_snapshots (
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    ticker TEXT NOT NULL,
    shares INTEGER,
    value REAL,
    weight_pct REAL,
    PRIMARY KEY (portfolio_id, month, ticker)
);

CREATE TABLE IF NOT EXISTS investments (
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    ticker TEXT NOT NULL,
    shares_bought INTEGER,
    invested_value REAL,
    PRIMARY KEY (portfolio_id, month, ticker)
);

CREATE TABLE IF NOT EXISTS portfolio_aportes (
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    aporte_date TEXT NOT NULL,
    ticker TEXT NOT NULL,
    shares_added INTEGER NOT NULL,
    price_paid REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_aportes_portfolio_date ON portfolio_aportes(portfolio_id, aporte_date);
"""


def _table_has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    cur = conn.execute(f"PRAGMA table_info({table})")
    return column in [row[1] for row in cur.fetchall()]


def _migrate_from_legacy(conn: sqlite3.Connection) -> None:
    """Migra banco antigo (sem users/portfolios) para novo schema."""
    cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='portfolio_assets'")
    if cur.fetchone() is None:
        conn.executescript(_SCHEMA_CORE)
        cur = conn.execute("SELECT id FROM users LIMIT 1")
        if cur.fetchone() is None:
            conn.execute(
                "INSERT INTO users (name, created_at) VALUES (?, ?)",
                ("Default", datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")),
            )
            conn.execute(
                "INSERT INTO portfolios (user_id, name, created_at) VALUES (1, ?, ?)",
                ("Principal", datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")),
            )
        return

    if _table_has_column(conn, "portfolio_assets", "portfolio_id"):
        return

    # Schema antigo: portfolio_assets sem portfolio_id
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("INSERT OR IGNORE INTO users (id, name, created_at) VALUES (1, ?, ?)", ("Default", now))
    conn.execute(
        "INSERT OR IGNORE INTO portfolios (id, user_id, name, created_at) VALUES (1, 1, ?, ?)",
        ("Principal", now),
    )

    conn.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_assets_new (
            portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
            ticker TEXT NOT NULL,
            sector TEXT,
            risk_level TEXT,
            price REAL,
            shares INTEGER,
            target_weight_pct REAL,
            updated_at TEXT,
            PRIMARY KEY (portfolio_id, ticker)
        )
    """)
    conn.execute(
        "INSERT INTO portfolio_assets_new (portfolio_id, ticker, sector, risk_level, price, shares, target_weight_pct, updated_at) "
        "SELECT 1, ticker, sector, risk_level, price, shares, target_weight_pct, updated_at FROM portfolio_assets"
    )
    conn.execute("DROP TABLE portfolio_assets")
    conn.execute("ALTER TABLE portfolio_assets_new RENAME TO portfolio_assets")

    if _table_has_column(conn, "monthly_snapshots", "portfolio_id"):
        pass
    else:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS monthly_snapshots_new (
                portfolio_id INTEGER NOT NULL,
                month TEXT NOT NULL,
                ticker TEXT NOT NULL,
                shares INTEGER,
                value REAL,
                weight_pct REAL,
                PRIMARY KEY (portfolio_id, month, ticker)
            )
        """)
        conn.execute(
            "INSERT INTO monthly_snapshots_new (portfolio_id, month, ticker, shares, value, weight_pct) "
            "SELECT 1, month, ticker, shares, value, weight_pct FROM monthly_snapshots"
        )
        conn.execute("DROP TABLE monthly_snapshots")
        conn.execute("ALTER TABLE monthly_snapshots_new RENAME TO monthly_snapshots")

    if _table_has_column(conn, "investments", "portfolio_id"):
        pass
    else:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS investments_new (
                portfolio_id INTEGER NOT NULL,
                month TEXT NOT NULL,
                ticker TEXT NOT NULL,
                shares_bought INTEGER,
                invested_value REAL,
                PRIMARY KEY (portfolio_id, month, ticker)
            )
        """)
        conn.execute(
            "INSERT INTO investments_new (portfolio_id, month, ticker, shares_bought, invested_value) "
            "SELECT 1, month, ticker, shares_bought, invested_value FROM investments"
        )
        conn.execute("DROP TABLE investments")
        conn.execute("ALTER TABLE investments_new RENAME TO investments")

    conn.commit()


def _ensure_default_user_and_portfolio(conn: sqlite3.Connection) -> None:
    """Garante que existe ao menos um usuário e uma carteira (instalação nova)."""
    cur = conn.execute("SELECT id FROM users LIMIT 1")
    if cur.fetchone() is not None:
        return
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("INSERT INTO users (name, created_at) VALUES (?, ?)", ("Default", now))
    conn.execute("INSERT INTO portfolios (user_id, name, created_at) VALUES (1, ?, ?)", ("Principal", now))
    conn.commit()


def _ensure_source_type_column(conn: sqlite3.Connection) -> None:
    """Garante que portfolio_assets tem a coluna source_type (migração)."""
    if not _table_has_column(conn, "portfolio_assets", "source_type"):
        conn.execute("ALTER TABLE portfolio_assets ADD COLUMN source_type TEXT")
        conn.commit()


def _ensure_average_price_column(conn: sqlite3.Connection) -> None:
    """Garante que portfolio_assets tem a coluna average_price (migração)."""
    if not _table_has_column(conn, "portfolio_assets", "average_price"):
        conn.execute("ALTER TABLE portfolio_assets ADD COLUMN average_price REAL")
        conn.commit()


def _ensure_portfolio_goals_table(conn: sqlite3.Connection) -> None:
    """Garante que a tabela portfolio_goals existe."""
    cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='portfolio_goals'")
    if cur.fetchone() is None:
        conn.execute("""
            CREATE TABLE portfolio_goals (
                portfolio_id INTEGER PRIMARY KEY REFERENCES portfolios(id) ON DELETE CASCADE,
                target_value REAL NOT NULL,
                target_date TEXT NOT NULL,
                created_at TEXT
            )
        """)
        conn.commit()


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Retorna conexão com o banco; cria diretório, schema e migra se necessário."""
    path = Path(db_path) if db_path else _default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.executescript(_SCHEMA_CORE)
    _migrate_from_legacy(conn)
    _ensure_source_type_column(conn)
    _ensure_average_price_column(conn)
    _ensure_portfolio_goals_table(conn)
    _ensure_default_user_and_portfolio(conn)
    return conn


# -----------------------------------------------------------------------------
# Usuários
# -----------------------------------------------------------------------------

def list_users(db_path: str | Path | None = None) -> list[tuple[int, str]]:
    """Retorna lista de (id, name)."""
    conn = get_connection(db_path)
    try:
        cur = conn.execute("SELECT id, name FROM users ORDER BY name")
        return cur.fetchall()
    finally:
        conn.close()


def get_or_create_user(name: str, db_path: str | Path | None = None) -> int:
    """Retorna id do usuário; cria se não existir."""
    name = str(name).strip()
    if not name:
        raise ValueError("Nome do usuário não pode ser vazio")
    conn = get_connection(db_path)
    try:
        cur = conn.execute("SELECT id FROM users WHERE name = ?", (name,))
        row = cur.fetchone()
        if row:
            return row[0]
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute("INSERT INTO users (name, created_at) VALUES (?, ?)", (name, now))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


# -----------------------------------------------------------------------------
# Carteiras (portfolios)
# -----------------------------------------------------------------------------

def list_portfolios(user_id: int, db_path: str | Path | None = None) -> list[tuple[int, str]]:
    """Retorna lista de (id, name) das carteiras do usuário."""
    conn = get_connection(db_path)
    try:
        cur = conn.execute("SELECT id, name FROM portfolios WHERE user_id = ? ORDER BY name", (user_id,))
        return cur.fetchall()
    finally:
        conn.close()


def create_portfolio(user_id: int, name: str, db_path: str | Path | None = None) -> int:
    """Cria uma carteira para o usuário. Retorna id."""
    name = str(name).strip()
    if not name:
        raise ValueError("Nome da carteira não pode ser vazio")
    conn = get_connection(db_path)
    try:
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            "INSERT INTO portfolios (user_id, name, created_at) VALUES (?, ?, ?)",
            (user_id, name, now),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def get_or_create_default_portfolio(user_id: int, db_path: str | Path | None = None) -> int:
    """Retorna id da primeira carteira do usuário; cria 'Principal' se não houver nenhuma."""
    portfolios = list_portfolios(user_id, db_path)
    if portfolios:
        return portfolios[0][0]
    return create_portfolio(user_id, "Principal", db_path)


# -----------------------------------------------------------------------------
# portfolio_assets (por carteira)
# -----------------------------------------------------------------------------

def save_portfolio(
    portfolio_id: int,
    df: pd.DataFrame,
    db_path: str | Path | None = None,
    source_type: str = "MANUAL_INPUT",
) -> None:
    """Insere ou atualiza ativos da carteira. source_type: 'CSV' ou 'MANUAL_INPUT'. average_price: usa coluna preco_medio ou average_price; se ausente, usa price."""
    required = ["ticker", "sector", "risk_level", "price", "shares", "target_weight_pct"]
    for c in required:
        if c not in df.columns:
            raise ValueError(f"DataFrame deve conter a coluna '{c}'")
    src = "CSV" if source_type == "CSV" else "MANUAL_INPUT"
    avg_col = "average_price" if "average_price" in df.columns else ("preco_medio" if "preco_medio" in df.columns else None)

    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection(db_path)
    try:
        for _, row in df.iterrows():
            price_val = float(row["price"])
            try:
                avg_val = float(row[avg_col]) if avg_col and avg_col in row.index and pd.notna(row.get(avg_col)) else price_val
            except (TypeError, ValueError):
                avg_val = price_val
            conn.execute(
                """
                INSERT INTO portfolio_assets
                (portfolio_id, ticker, sector, risk_level, price, shares, target_weight_pct, average_price, updated_at, source_type)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(portfolio_id, ticker) DO UPDATE SET
                    sector = excluded.sector,
                    risk_level = excluded.risk_level,
                    price = excluded.price,
                    shares = excluded.shares,
                    target_weight_pct = excluded.target_weight_pct,
                    average_price = excluded.average_price,
                    updated_at = excluded.updated_at,
                    source_type = excluded.source_type
                """,
                (
                    portfolio_id,
                    str(row["ticker"]).strip(),
                    str(row["sector"]).strip(),
                    str(row["risk_level"]).strip(),
                    price_val,
                    int(row["shares"]),
                    float(row["target_weight_pct"]),
                    avg_val,
                    now,
                    src,
                ),
            )
        conn.commit()
    finally:
        conn.close()


def load_portfolio(
    portfolio_id: int,
    db_path: str | Path | None = None,
) -> pd.DataFrame:
    """Carrega ativos da carteira como DataFrame (inclui source_type e average_price se existirem)."""
    conn = get_connection(db_path)
    try:
        cols = "ticker, sector, risk_level, price, shares, target_weight_pct"
        if _table_has_column(conn, "portfolio_assets", "source_type"):
            cols += ", source_type"
        if _table_has_column(conn, "portfolio_assets", "average_price"):
            cols += ", average_price"
        return pd.read_sql_query(
            f"SELECT {cols} FROM portfolio_assets WHERE portfolio_id = ? ORDER BY ticker",
            conn,
            params=(portfolio_id,),
        )
    finally:
        conn.close()


def add_aporte(
    portfolio_id: int,
    ticker: str,
    aporte_date: str,
    shares_added: int,
    price_paid: float,
    db_path: str | Path | None = None,
) -> None:
    """Registra um aporte no histórico (data, ticker, cotas, preço). Usado para evolução patrimonial."""
    if shares_added <= 0:
        return
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO portfolio_aportes (portfolio_id, aporte_date, ticker, shares_added, price_paid)
            VALUES (?, ?, ?, ?, ?)
            """,
            (portfolio_id, str(aporte_date)[:10], str(ticker).strip(), int(shares_added), float(price_paid)),
        )
        conn.commit()
    finally:
        conn.close()


def clear_aportes(
    portfolio_id: int,
    db_path: str | Path | None = None,
) -> None:
    """Remove todos os registros de aportes da carteira (ex.: antes de carregar CSV como 'data de hoje')."""
    conn = get_connection(db_path)
    try:
        conn.execute("DELETE FROM portfolio_aportes WHERE portfolio_id = ?", (portfolio_id,))
        conn.commit()
    finally:
        conn.close()


def get_aportes(
    portfolio_id: int,
    db_path: str | Path | None = None,
) -> pd.DataFrame:
    """Retorna todos os aportes da carteira: colunas aporte_date, ticker, shares_added, price_paid, ordenado por data."""
    conn = get_connection(db_path)
    try:
        return pd.read_sql_query(
            """SELECT aporte_date, ticker, shares_added, price_paid
               FROM portfolio_aportes WHERE portfolio_id = ? ORDER BY aporte_date, ticker""",
            conn,
            params=(portfolio_id,),
        )
    finally:
        conn.close()


def register_aport(
    portfolio_id: int,
    ticker: str,
    shares_bought: int,
    price_paid: float,
    db_path: str | Path | None = None,
) -> bool:
    """Registra aporte na carteira e atualiza preço médio: new_avg = (old_shares*old_avg + qty*price_paid)/(old_shares+qty). Retorna True se o ticker existir."""
    if shares_bought <= 0:
        return False
    ticker = str(ticker).strip()
    price_paid = float(price_paid)
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT shares, COALESCE(average_price, price) AS avg_price FROM portfolio_assets WHERE portfolio_id = ? AND ticker = ?",
            (portfolio_id, ticker),
        ).fetchone()
        if not row:
            return False
        old_shares, old_avg = int(row[0]), float(row[1])
        new_shares = old_shares + shares_bought
        new_avg = (old_shares * old_avg + shares_bought * price_paid) / new_shares if new_shares > 0 else price_paid
        cur = conn.execute(
            """
            UPDATE portfolio_assets
            SET shares = ?, price = ?, average_price = ?, updated_at = ?, source_type = 'MANUAL_INPUT'
            WHERE portfolio_id = ? AND ticker = ?
            """,
            (new_shares, price_paid, new_avg, now, portfolio_id, ticker),
        )
        conn.commit()
        if cur.rowcount > 0:
            add_aporte(portfolio_id, ticker, now[:10], shares_bought, price_paid, db_path)
        return cur.rowcount > 0
    finally:
        conn.close()


def update_asset_price(
    portfolio_id: int,
    ticker: str,
    new_price: float,
    db_path: str | Path | None = None,
) -> bool:
    """Atualiza preço do ativo na carteira (não altera preço médio)."""
    ticker = str(ticker).strip()
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "UPDATE portfolio_assets SET price = ?, updated_at = ? WHERE portfolio_id = ? AND ticker = ?",
            (float(new_price), now, portfolio_id, ticker),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def get_goal(portfolio_id: int, db_path: str | Path | None = None) -> tuple[float | None, str | None]:
    """Retorna (target_value, target_date) da meta da carteira, ou (None, None) se não houver."""
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT target_value, target_date FROM portfolio_goals WHERE portfolio_id = ?",
            (portfolio_id,),
        ).fetchone()
        return (float(row[0]), row[1]) if row else (None, None)
    finally:
        conn.close()


def set_goal(
    portfolio_id: int,
    target_value: float,
    target_date: str,
    db_path: str | Path | None = None,
) -> None:
    """Define ou atualiza a meta de patrimônio da carteira (target_date no formato YYYY-MM-DD)."""
    target_date = str(target_date)[:10]
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO portfolio_goals (portfolio_id, target_value, target_date, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(portfolio_id) DO UPDATE SET
                target_value = excluded.target_value,
                target_date = excluded.target_date
            """,
            (portfolio_id, float(target_value), target_date, now),
        )
        conn.commit()
    finally:
        conn.close()


# -----------------------------------------------------------------------------
# monthly_snapshots e investments (por carteira)
# -----------------------------------------------------------------------------

def save_simulation(
    portfolio_id: int,
    snapshots: dict[str, pd.DataFrame],
    db_path: str | Path | None = None,
) -> None:
    """Grava simulação na carteira: preenche monthly_snapshots e investments."""
    conn = get_connection(db_path)
    try:
        conn.execute("DELETE FROM monthly_snapshots WHERE portfolio_id = ?", (portfolio_id,))
        conn.execute("DELETE FROM investments WHERE portfolio_id = ?", (portfolio_id,))
        for month, df in snapshots.items():
            for _, row in df.iterrows():
                ticker = str(row["ticker"]).strip()
                if ticker == "TOTAL":
                    continue
                shares = int(row["shares"])
                value = float(row.get("final_value", row["price"] * row["shares"]))
                weight = float(row.get("weight_after_pct", 0.0))
                conn.execute(
                    "INSERT INTO monthly_snapshots (portfolio_id, month, ticker, shares, value, weight_pct) VALUES (?, ?, ?, ?, ?, ?)",
                    (portfolio_id, month, ticker, shares, value, weight),
                )
                bought = int(row.get("buy_shares", 0))
                inv_val = float(row.get("value_to_invest", 0.0))
                if bought > 0 or inv_val > 0:
                    conn.execute(
                        "INSERT INTO investments (portfolio_id, month, ticker, shares_bought, invested_value) VALUES (?, ?, ?, ?, ?)",
                        (portfolio_id, month, ticker, bought, inv_val),
                    )
        conn.commit()
    finally:
        conn.close()


def get_monthly_snapshots(portfolio_id: int, db_path: str | Path | None = None) -> pd.DataFrame:
    conn = get_connection(db_path)
    try:
        return pd.read_sql_query(
            "SELECT * FROM monthly_snapshots WHERE portfolio_id = ? ORDER BY month, ticker",
            conn,
            params=(portfolio_id,),
        )
    finally:
        conn.close()


def get_investments(portfolio_id: int, db_path: str | Path | None = None) -> pd.DataFrame:
    conn = get_connection(db_path)
    try:
        return pd.read_sql_query(
            "SELECT * FROM investments WHERE portfolio_id = ? ORDER BY month, ticker",
            conn,
            params=(portfolio_id,),
        )
    finally:
        conn.close()


def get_snapshot_by_month(portfolio_id: int, month: str, db_path: str | Path | None = None) -> pd.DataFrame:
    conn = get_connection(db_path)
    try:
        return pd.read_sql_query(
            "SELECT * FROM monthly_snapshots WHERE portfolio_id = ? AND month = ? ORDER BY ticker",
            conn,
            params=(portfolio_id, month),
        )
    finally:
        conn.close()


def get_investments_by_month(portfolio_id: int, month: str, db_path: str | Path | None = None) -> pd.DataFrame:
    conn = get_connection(db_path)
    try:
        return pd.read_sql_query(
            "SELECT * FROM investments WHERE portfolio_id = ? AND month = ? AND (shares_bought > 0 OR invested_value > 0) ORDER BY invested_value DESC",
            conn,
            params=(portfolio_id, month),
        )
    finally:
        conn.close()
