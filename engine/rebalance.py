"""
Engine de rebalanceamento de carteira de FIIs.
Sem dependências de Streamlit ou SQLite. Recebe DataFrame, retorna dicionários.
Nunca gera vendas: apenas compras (cotas nunca diminuem).
"""

from math import ceil, floor
from typing import Any

import pandas as pd


# -----------------------------------------------------------------------------
# Utilitários monetários e de cotas
# -----------------------------------------------------------------------------

def round_to_multiple_of_5(value: int) -> int:
    """Arredonda cotas para múltiplo de 5 (acima de zero)."""
    if value <= 0:
        return 0
    return ((value - 1) // 5 + 1) * 5


def money_ceil(value: float) -> float:
    """Valores monetários: 2 casas decimais, arredondamento para cima."""
    return ceil(value * 100) / 100


def _is_low_priority(risk_level: object) -> bool:
    """Risco Alto entra por último no aporte."""
    return str(risk_level or "").strip().lower() == "alto"


def _low_priority_mask(df: pd.DataFrame) -> pd.Series:
    if "risk_level" not in df.columns:
        return pd.Series(False, index=df.index)
    return df["risk_level"].map(_is_low_priority)


def _shares_to_buy(gap: float, price: float, remaining: float, round_quotes: bool) -> int:
    """Cotas compráveis com o caixa restante, sem passar do gap e sem vender."""
    if price <= 0 or remaining <= 0 or gap <= 0:
        return 0
    raw_shares = floor(min(gap, remaining) / price)
    if not round_quotes:
        return int(raw_shares)
    rounded = round_to_multiple_of_5(int(raw_shares))
    while rounded * price > remaining and rounded >= 0:
        rounded -= 5
    return max(rounded, 0)


# -----------------------------------------------------------------------------
# Um único mês de rebalanceamento
# -----------------------------------------------------------------------------

def _rebalance_one_month(
    df: pd.DataFrame,
    aporte_mensal: float,
    round_quotes: bool,
) -> tuple[pd.DataFrame, float]:
    """
    Aplica um mês de aporte sobre a carteira df (in-place safe: não altera df original
    se chamador passar cópia). Retorna (DataFrame estado final do mês, total investido).
    """
    df = df.copy()

    # Pesos alvo: aceita target_weight_pct ou target_weight
    if "target_weight_pct" in df.columns:
        df["target_weight"] = (df["target_weight_pct"] / 100.0).astype(float)
    elif "target_weight" in df.columns:
        df["target_weight"] = df["target_weight"].astype(float)
    else:
        raise ValueError(
            "DataFrame deve conter 'target_weight_pct' ou 'target_weight'"
        )
    df["target_weight"] = df["target_weight"] / df["target_weight"].sum()

    # Valores atuais
    df["current_value"] = (df["price"] * df["shares"]).apply(money_ceil)
    total_current = money_ceil(df["current_value"].sum())

    # Pesos antes
    df["weight_before_pct"] = (df["current_value"] / total_current * 100).round(2)

    # Alvos e gap (apenas positivo: nunca vender)
    df["target_value"] = (total_current * df["target_weight"]).apply(money_ceil)
    df["investment_gap"] = (
        (df["target_value"] - df["current_value"]).clip(lower=0).apply(money_ceil)
    )

    # Maior desvio primeiro. Risco Alto fica fora do aporte automático.
    df["gap_ratio"] = df["investment_gap"] / df["target_value"].replace(0, 1)
    df["_low_priority"] = _low_priority_mask(df)
    df = df.sort_values(
        ["_low_priority", "gap_ratio"], ascending=[True, False]
    ).reset_index(drop=True)

    # Distribuição do aporte (aporte_mensal = valor MÍNIMO a investir no mês).
    # Risco Alto fica de fora: o dinheiro vai para os demais, mesmo que isso passe do alvo deles.
    remaining = float(aporte_mensal)
    buy_shares = []
    for _, row in df.iterrows():
        if row["_low_priority"]:
            buy_shares.append(0)
            continue
        buy_qty = _shares_to_buy(row["investment_gap"], row["price"], remaining, round_quotes)
        buy_shares.append(buy_qty)
        remaining -= buy_qty * row["price"]

    df["buy_shares"] = buy_shares
    df["value_to_invest"] = (df["buy_shares"] * df["price"]).apply(money_ceil)
    total_invested = money_ceil(df["value_to_invest"].sum())

    # Garantir mínimo: aporte_mensal é SEMPRE o valor mínimo investido no mês (ou mais).
    # O complemento fica nos ativos de prioridade normal.
    while total_invested < aporte_mensal:
        df["_remaining_gap"] = (df["investment_gap"] - df["value_to_invest"]).clip(lower=0)
        pool = df.loc[~df["_low_priority"]] if (~df["_low_priority"]).any() else df
        if pool["_remaining_gap"].max() > 0:
            idx = pool["_remaining_gap"].idxmax()
        else:
            idx = pool["target_weight"].idxmax()
        price = df.loc[idx, "price"]
        shortfall = aporte_mensal - total_invested
        add_qty = max(1, int(ceil(shortfall / price)))
        if round_quotes:
            add_qty = round_to_multiple_of_5(add_qty)
            if add_qty <= 0:
                add_qty = 5
        df.loc[idx, "buy_shares"] += add_qty
        df.loc[idx, "value_to_invest"] = money_ceil(df.loc[idx, "buy_shares"] * price)
        total_invested = money_ceil(df["value_to_invest"].sum())
    df.drop(columns=["_remaining_gap", "_low_priority"], inplace=True, errors="ignore")

    # Estado final do mês (cotas nunca diminuem)
    df["shares"] = df["shares"] + df["buy_shares"]
    df["final_value"] = (df["shares"] * df["price"]).apply(money_ceil)
    total_final = money_ceil(df["final_value"].sum())

    df["weight_after_pct"] = (df["final_value"] / total_final * 100).round(2)
    df["target_weight_pct"] = (df["target_weight"] * 100).round(2)
    df["delta_after_pct"] = (df["weight_after_pct"] - df["target_weight_pct"]).round(2)

    return df, total_invested


# -----------------------------------------------------------------------------
# API pública: simulação multi-mês
# -----------------------------------------------------------------------------

def run_simulation(
    portfolio_df: pd.DataFrame,
    aporte_mensal: float,
    numero_meses: int,
    round_quotes: bool = True,
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    """
    Executa simulação de aportes mensais sem vendas.

    Args:
        portfolio_df: DataFrame com colunas ticker, price, shares,
            target_weight_pct (ou target_weight). Opcional: sector, risk_level.
        aporte_mensal: valor a aportar por mês.
        numero_meses: quantidade de meses.
        round_quotes: se True, arredonda cotas compradas para múltiplos de 5.

    Returns:
        - snapshots: dicionário { "Mes_1", "Mes_2", ... } -> DataFrame estado fim do mês
          (inclui buy_shares, value_to_invest, weight_after_pct, etc.).
        - resumo_mensal: DataFrame com colunas [month, total_invested].
    """
    if numero_meses < 1:
        return {}, pd.DataFrame(columns=["month", "total_invested"])

    # Garantir cópia para não alterar entrada
    df = portfolio_df.copy()
    # Normalizar nome de colunas se vier em outro case
    required = {"ticker", "price", "shares"}
    for c in required:
        if c not in df.columns:
            raise ValueError(f"DataFrame deve conter a coluna '{c}'")

    snapshots: dict[str, pd.DataFrame] = {}
    resumo_rows: list[dict[str, Any]] = []

    for month in range(1, numero_meses + 1):
        df, total_invested = _rebalance_one_month(df, aporte_mensal, round_quotes)
        snapshots[f"Mes_{month}"] = df.copy()
        resumo_rows.append({"month": f"Mes_{month}", "total_invested": total_invested})
        # Próximo mês: estado final com colunas mínimas (sector/risk_level se existirem)
        base_cols = ["ticker", "price", "shares", "target_weight_pct"]
        optional = [c for c in ["sector", "risk_level"] if c in df.columns]
        df = df[base_cols + optional].copy()
        for col in ["sector", "risk_level"]:
            if col not in df.columns:
                df[col] = ""

    resumo_mensal = pd.DataFrame(resumo_rows)
    return snapshots, resumo_mensal
