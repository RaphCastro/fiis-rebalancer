"""
Aplicativo Streamlit para rebalanceamento de carteira de FIIs.
Interface apenas: lógica em engine, persistência em storage.
"""

from pathlib import Path
import io
import time

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# Imports do projeto (engine e storage isolados)
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from engine.rebalance import run_simulation
from integrations.ollama import (
    OllamaError,
    build_messages,
    build_portfolio_context,
    chat_models,
    default_model,
    default_host,
    embedding_model,
    iter_chat,
    list_models,
)
from integrations.research import (
    embed_missing,
    format_snippets,
    format_sources_markdown,
    list_recent,
    refresh_news,
    retrieve,
)
from datetime import date
from storage.db import (
    save_portfolio,
    load_portfolio,
    save_simulation,
    register_aport,
    update_asset_price,
    list_users,
    get_or_create_user,
    list_portfolios,
    create_portfolio,
    get_or_create_default_portfolio,
    get_goal,
    set_goal,
)
try:
    from storage.db import add_aporte, get_aportes, clear_aportes
except ImportError:
    def add_aporte(*args, **kwargs): pass
    def get_aportes(portfolio_id, db_path=None): return __import__("pandas").DataFrame()
    def clear_aportes(*args, **kwargs): pass


# -----------------------------------------------------------------------------
# Configuração da página
# -----------------------------------------------------------------------------

st.set_page_config(
    page_title="Rebalanceador FIIs",
    page_icon="📊",
    layout="wide",
)

# Diretórios
PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_CSV = PROJECT_ROOT / "assets" / "portfolio_template.csv"
DB_PATH = PROJECT_ROOT / "data" / "portfolio.db"


def info_icon(tooltip_text: str) -> None:
    """Reservado para uso futuro (tooltips)."""
    pass


def section_title(title: str, tooltip: str) -> None:
    """Subheader sem expander."""
    st.subheader(title)


# -----------------------------------------------------------------------------
# Estado da sessão
# -----------------------------------------------------------------------------

# Intervalo para refresh automático de cotações (segundos)
PRICES_REFRESH_INTERVAL = 900  # 15 min
SINGLE_TICKER_CACHE_TTL = 120  # 2 min para cotação de um ticker (ex.: no form)


def init_session_state():
    if "portfolio_df" not in st.session_state:
        st.session_state.portfolio_df = None  # CSV em memória (antes de salvar no banco)
    if "snapshots" not in st.session_state:
        st.session_state.snapshots = {}  # Simulação: só em sessão, não grava no DB
    if "resumo_mensal" not in st.session_state:
        st.session_state.resumo_mensal = None
    if "_prices_last_refresh" not in st.session_state:
        st.session_state._prices_last_refresh = None
    if "_price_cache" not in st.session_state:
        st.session_state._price_cache = {}  # {ticker_upper: (price, timestamp)}
    if "current_user_id" not in st.session_state:
        st.session_state.current_user_id = None
    if "current_portfolio_id" not in st.session_state:
        st.session_state.current_portfolio_id = None
    if "ollama_messages" not in st.session_state:
        st.session_state.ollama_messages = []
    if "ollama_host" not in st.session_state:
        st.session_state.ollama_host = default_host()
    if "ollama_use_news" not in st.session_state:
        st.session_state.ollama_use_news = True


init_session_state()


def get_current_portfolio_id() -> int | None:
    """Retorna a carteira selecionada ou a primeira disponível."""
    pid = st.session_state.get("current_portfolio_id")
    if pid is not None:
        return pid
    uid = st.session_state.get("current_user_id")
    if uid is None:
        users = list_users(DB_PATH)
        if not users:
            return None
        st.session_state.current_user_id = users[0][0]
        uid = st.session_state.current_user_id
    portfolios = list_portfolios(uid, DB_PATH)
    if not portfolios:
        return None
    st.session_state.current_portfolio_id = portfolios[0][0]
    return st.session_state.current_portfolio_id


# -----------------------------------------------------------------------------
# Helpers: Carteira real vs simulação
# -----------------------------------------------------------------------------

def get_real_portfolio_df(portfolio_id: int | None = None) -> pd.DataFrame | None:
    """Carteira real (banco) da carteira selecionada. None se vazia."""
    pid = portfolio_id if portfolio_id is not None else get_current_portfolio_id()
    if pid is None:
        return None
    try:
        df = load_portfolio(pid, DB_PATH)
        if df is None or df.empty:
            return None
        return df
    except Exception:
        return None


def get_real_display_df():
    """Carteira real com pesos e deltas para exibição. Garante coluna average_price (fallback = price)."""
    df = get_real_portfolio_df()
    if df is None or df.empty:
        return None
    df = df.copy()
    if "average_price" not in df.columns or df["average_price"].isna().all():
        df["average_price"] = df["price"]
    df["current_value"] = (df["price"] * df["shares"]).round(2)
    total = df["current_value"].sum()
    df["weight_before_pct"] = (df["current_value"] / total * 100).round(2)
    df["target_weight_pct"] = df["target_weight_pct"].round(2)
    df["delta_after_pct"] = (df["weight_before_pct"] - df["target_weight_pct"]).round(2)
    return df


def get_simulated_display_df():
    """Último mês da simulação (aporte simulado); não afeta valor total real."""
    if not st.session_state.snapshots:
        return None
    last_key = max(st.session_state.snapshots.keys(), key=lambda x: int(x.split("_")[1]))
    return st.session_state.snapshots[last_key].copy()


def refresh_portfolio_prices(force: bool = False, portfolio_id: int | None = None) -> bool:
    """
    Atualiza cotações no banco da carteira selecionada.
    Retorna True se atualizou, False caso contrário.
    """
    pid = portfolio_id if portfolio_id is not None else get_current_portfolio_id()
    if pid is None:
        return False
    now = time.time()
    last = st.session_state.get("_prices_last_refresh")
    if not force and last is not None and (now - last) < PRICES_REFRESH_INTERVAL:
        return False
    df = get_real_portfolio_df(pid)
    if df is None or df.empty:
        return False
    try:
        from integrations.prices import fetch_prices
    except ImportError:
        return False
    tickers = df["ticker"].astype(str).str.strip().str.upper().tolist()
    tickers = [t for t in tickers if t]
    prices = fetch_prices(tickers)
    updated = 0
    for _, row in df.iterrows():
        t_db = str(row["ticker"]).strip()
        p = prices.get(t_db.upper())
        if p is not None and p > 0:
            if update_asset_price(pid, t_db, p, DB_PATH):
                updated += 1
    st.session_state._prices_last_refresh = time.time()
    return updated > 0


def get_current_price_for_ticker(ticker: str) -> float | None:
    """Retorna cotação atual do ticker (cache TTL SINGLE_TICKER_CACHE_TTL)."""
    if not ticker or not str(ticker).strip():
        return None
    t = str(ticker).strip().upper()
    cache = st.session_state.get("_price_cache", {})
    if t in cache:
        price, ts = cache[t]
        if (time.time() - ts) < SINGLE_TICKER_CACHE_TTL:
            return float(price)
    try:
        from integrations.prices import fetch_prices
        prices = fetch_prices([t])
        p = prices.get(t)
        if p is not None and p > 0:
            st.session_state.setdefault("_price_cache", {})[t] = (p, time.time())
            return float(p)
    except Exception:
        pass
    return None


@st.cache_data(ttl=20, show_spinner=False)
def cached_ollama_models(host: str):
    """Lista modelos locais. Erro fica em cache curto para não travar o app se o Ollama estiver fechado."""
    try:
        return None, list_models(host)
    except OllamaError as exc:
        return str(exc), []


def compute_desvio_medio(df: pd.DataFrame) -> float:
    """Desvio médio da carteira: média dos |peso_atual - peso_alvo|."""
    if df is None or df.empty:
        return 0.0
    w_actual = (
        df["weight_after_pct"]
        if "weight_after_pct" in df.columns
        else (df["weight_before_pct"] if "weight_before_pct" in df.columns else None)
    )
    if w_actual is None:
        return 0.0
    target = df["target_weight_pct"]
    return (w_actual - target).abs().mean().round(2)


PROMPT_SAUDE = (
    "Analise a saúde desta carteira: concentração (HHI), desvio dos pesos alvo e diversificação por setor. "
    "Diga, em ordem, o que priorizar no próximo aporte. Não sugira vendas."
)
PROMPT_DESVIOS = (
    "Liste os ativos mais abaixo e mais acima do peso alvo e explique o efeito disso no próximo aporte."
)
PROMPT_REC = (
    "Comente a recomendação de aporte que está no contexto. "
    "Diga se ela ataca os maiores desvios e o que ficou de fora."
)
PROMPT_SIM = (
    "Resuma a simulação de aportes do contexto: quanto seria investido e como isso aproxima a carteira do alvo."
)


def _portfolio_tickers(portfolio_df) -> list[str]:
    if portfolio_df is None or getattr(portfolio_df, "empty", True) or "ticker" not in portfolio_df.columns:
        return []
    tickers = []
    for ticker in portfolio_df["ticker"].astype(str):
        clean = ticker.strip().upper().removesuffix(".SA")
        if clean and "TOTAL" not in clean and clean not in tickers:
            tickers.append(clean)
    return tickers


# -----------------------------------------------------------------------------
# Sidebar
# -----------------------------------------------------------------------------

with st.sidebar:
    st.header("Contexto")
    users = list_users(DB_PATH)
    if not users:
        st.info("Nenhum usuário. Crie na aba **Usuários e carteiras**.")
    else:
        user_names = [u[1] for u in users]
        user_ids = [u[0] for u in users]
        current_uid = st.session_state.get("current_user_id")
        user_idx = next((i for i, uid in enumerate(user_ids) if uid == current_uid), 0)
        sel_user_name = st.selectbox("Usuário", user_names, index=user_idx, key="sel_user")
        if sel_user_name is not None:
            new_uid = user_ids[user_names.index(sel_user_name)]
            if st.session_state.get("current_user_id") != new_uid:
                st.session_state.current_user_id = new_uid
                plist = list_portfolios(new_uid, DB_PATH)
                st.session_state.current_portfolio_id = plist[0][0] if plist else None
            else:
                st.session_state.current_user_id = new_uid

    _uid = st.session_state.get("current_user_id")
    if _uid is not None:
        portfolios = list_portfolios(_uid, DB_PATH)
        if not portfolios:
            get_or_create_default_portfolio(_uid, DB_PATH)
            portfolios = list_portfolios(_uid, DB_PATH)
        if portfolios:
            port_names = [p[1] for p in portfolios]
            port_ids = [p[0] for p in portfolios]
            current_pid = st.session_state.get("current_portfolio_id")
            port_idx = next((i for i, pid in enumerate(port_ids) if pid == current_pid), 0)
            sel_port_name = st.selectbox("Carteira", port_names, index=port_idx, key="sel_port")
            if sel_port_name is not None:
                st.session_state.current_portfolio_id = port_ids[port_names.index(sel_port_name)]

    st.caption("Criar usuário ou carteira: aba **Usuários e carteiras**.")
    st.divider()
    st.header("Carteira e simulação")
    info_icon("Carregue um CSV no formato do modelo, ajuste aporte e meses, salve no banco ou execute a simulação (apenas visual).")

    # Upload CSV
    uploaded = st.file_uploader(
        "Upload da carteira (CSV ou Excel)",
        type=["csv", "xlsx"],
        help="Colunas: ticker, price, shares, target_weight_pct. Opcionais: sector, risk_level, preco_medio.",
    )
    if uploaded is not None:
        try:
            name = (uploaded.name or "").lower()
            raw = pd.read_excel(uploaded) if name.endswith(".xlsx") else pd.read_csv(uploaded)
            required = ["ticker", "price", "shares", "target_weight_pct"]
            if all(c in raw.columns for c in required):
                if "sector" not in raw.columns:
                    raw["sector"] = ""
                if "risk_level" not in raw.columns:
                    raw["risk_level"] = ""
                for col in ("sector", "risk_level"):
                    raw[col] = raw[col].astype("object").where(raw[col].notna(), "").astype(str).replace("nan", "")
                if "preco_medio" not in raw.columns and "average_price" not in raw.columns:
                    raw["preco_medio"] = raw["price"]
                st.session_state.portfolio_df = raw
                st.success("Arquivo carregado.")
            else:
                st.error("O arquivo deve conter: ticker, price, shares, target_weight_pct (e opcional: preco_medio)")
        except Exception as e:
            st.error(f"Erro ao ler o arquivo: {e}")

    # Download modelo
    if TEMPLATE_CSV.exists():
        template_bytes = TEMPLATE_CSV.read_text(encoding="utf-8")
        st.download_button(
            "Baixar CSV modelo",
            data=template_bytes,
            file_name="portfolio_template.csv",
            mime="text/csv",
        )

    st.divider()
    aporte_mensal = st.number_input(
        "Aporte mensal (R$)", min_value=0.0, value=5000.0, step=500.0,
        help="Valor mínimo a investir por mês na simulação. Pode ser ultrapassado para fechar cotas em múltiplos de 5.",
    )
    numero_meses = st.number_input(
        "Número de meses", min_value=1, value=12, step=1,
        help="Quantidade de meses da simulação (apenas visual; não grava no banco).",
    )
    round_quotes = st.checkbox(
        "Arredondar cotas (múltiplos de 5)", value=True,
        help="Se ativo, as cotas compradas na simulação são arredondadas para múltiplos de 5 (ex.: 15, 20).",
    )

    if st.button("Salvar carteira no banco"):
        pid = get_current_portfolio_id()
        if pid is None:
            st.warning("Selecione um usuário e uma carteira.")
        else:
            df = st.session_state.portfolio_df
            if df is not None and not df.empty:
                try:
                    df = df.copy()
                    if "sector" not in df.columns:
                        df["sector"] = ""
                    if "risk_level" not in df.columns:
                        df["risk_level"] = ""
                    if "preco_medio" not in df.columns and "average_price" not in df.columns:
                        df["preco_medio"] = df["price"]
                    save_portfolio(pid, df, DB_PATH, source_type="CSV")
                    clear_aportes(pid, DB_PATH)
                    hoje_iso = date.today().isoformat()
                    df_ativos = df[~df["ticker"].astype(str).str.contains("TOTAL", na=False)]
                    for _, r in df_ativos.iterrows():
                        t = str(r["ticker"]).strip()
                        add_aporte(pid, t, hoje_iso, int(r["shares"]), float(r["price"]), DB_PATH)
                    st.success("Carteira salva. Histórico de evolução definido como data de hoje (todos os ativos).")
                except Exception as e:
                    st.error(str(e))
            else:
                st.warning("Carregue um CSV primeiro.")

    st.caption("Simulação: usa cotações atuais e não altera o valor total investido (apenas visualização).")
    if st.button("Executar simulação"):
        df = get_real_portfolio_df()
        if df is not None and not df.empty:
            with st.spinner("Atualizando cotações e simulando..."):
                refresh_portfolio_prices(force=True)
                df = get_real_portfolio_df()
            if df is not None and not df.empty:
                try:
                    snapshots, resumo = run_simulation(df, aporte_mensal, numero_meses, round_quotes)
                    st.session_state.snapshots = snapshots
                    st.session_state.resumo_mensal = resumo
                    st.success("Simulação executada com cotações atuais (somente visualização; não grava no banco).")
                except Exception as e:
                    st.error(str(e))
        else:
            df = st.session_state.portfolio_df
            if df is not None and not df.empty:
                try:
                    snapshots, resumo = run_simulation(df, aporte_mensal, numero_meses, round_quotes)
                    st.session_state.snapshots = snapshots
                    st.session_state.resumo_mensal = resumo
                    st.success("Simulação executada (somente visualização).")
                except Exception as e:
                    st.error(str(e))
            else:
                st.warning("Salve a carteira no banco ou carregue um CSV primeiro.")

    st.divider()
    last_refresh = st.session_state.get("_prices_last_refresh")
    if last_refresh is not None:
        mins = int((time.time() - last_refresh) / 60)
        st.caption(f"Cotações: última atualização há **{mins}** min. Use a aba **Atualizar preços** para forçar.")
    else:
        st.caption("Cotações: use a aba **Atualizar preços** para buscar preços (Yahoo Finance).")
    if st.button("Atualizar cotações agora (sidebar)"):
        with st.spinner("Atualizando..."):
            refresh_portfolio_prices(force=True)
        st.rerun()

    st.divider()
    _side_host = (st.session_state.get("ollama_host") or default_host()).strip()
    _side_error, _side_installed = cached_ollama_models(_side_host)
    _side_chat = chat_models(_side_installed)
    if _side_error or not _side_chat:
        st.caption("Ollama indisponível. Carteira, aporte e simulação seguem neste computador.")
    else:
        st.caption(f"Ollama conectado · {default_model(_side_chat)}")


# -----------------------------------------------------------------------------
# Auto-refresh de cotações (se passou do intervalo)
# -----------------------------------------------------------------------------

_df_for_refresh = get_real_portfolio_df()
if _df_for_refresh is not None and not _df_for_refresh.empty:
    _last = st.session_state.get("_prices_last_refresh")
    _should = _last is None or (time.time() - _last) > PRICES_REFRESH_INTERVAL
    if _should:
        with st.spinner("Atualizando cotações da carteira..."):
            refresh_portfolio_prices(force=True)


if st.session_state.get("ollama_pending"):
    _banner_host = (st.session_state.get("ollama_host") or default_host()).strip()
    _banner_error, _banner_installed = cached_ollama_models(_banner_host)
    if _banner_error is None and chat_models(_banner_installed):
        st.info("A leitura está sendo gerada na aba Assistente.")


# -----------------------------------------------------------------------------
# Tabs principais
# -----------------------------------------------------------------------------

tab_inicio, tab_carteira, tab_recomendacao, tab_registrar, tab_simulacao, tab_patrimonio, tab_assistente, tab_config = st.tabs([
    "Início",
    "Carteira",
    "Recomendação de aporte",
    "Registrar aporte",
    "Simulação",
    "Patrimônio",
    "Assistente",
    "Configuração",
])

# ----- Tab: Início (Visão Geral + Setores) -----
with tab_inicio:
    section_title("Início", "Resumo da carteira, gráficos por setor e risco, e sugestão de setor para o próximo aporte.")
    # Onboarding: orientar quem ainda não tem usuário/carteira ou carteira vazia
    users = list_users(DB_PATH)
    pid = get_current_portfolio_id()
    if not users:
        st.info("👋 **Bem-vindo!** Crie seu primeiro usuário na aba **Configuração** (no final das abas). Depois crie uma carteira e carregue um CSV pela sidebar ou registre seu primeiro aporte em **Registrar aporte**.")
    elif pid is None or get_real_portfolio_df() is None or get_real_portfolio_df().empty:
        st.info("👋 Crie uma carteira em **Configuração** ou selecione uma carteira na sidebar. Depois **carregue um CSV** (sidebar) ou use **Registrar aporte** para adicionar ativos.")
    df_real = get_real_display_df()
    if df_real is not None and not df_real.empty:
        total_investido = (df_real["price"] * df_real["shares"]).sum()
        n_fiis = len(df_real[~df_real["ticker"].astype(str).str.contains("TOTAL", na=False)])
        desvio = compute_desvio_medio(df_real)
        st.caption("Carteira real (valor total investido)")
        col1, col2, col3 = st.columns(3)
        col1.metric("Total investido (R$)", f"{total_investido:,.2f}".replace(",", " "), help="Soma do valor de todos os ativos (preço × cotas) na carteira selecionada.")
        col2.metric("Número de FIIs", n_fiis, help="Quantidade de ativos (FIIs) na carteira.")
        col3.metric("Desvio médio (%)", f"{desvio}%", help="Média do desvio absoluto entre peso atual e peso alvo de cada ativo. Quanto menor, mais próxima da distribuição desejada.")

        df_plot = df_real[~df_real["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
        df_plot["_value"] = df_plot["current_value"]
        if not df_plot.empty and "sector" in df_plot.columns:
            fig_donut = px.pie(
                df_plot, values="_value", names="sector", title="Distribuição por setor (real)", hole=0.5,
                labels={"_value": "Valor (R$)", "sector": "Setor"},
            )
            fig_donut.update_traces(hovertemplate="Setor: %{label}<br>Valor: R$ %{value:,.2f}<br>Participação: %{percent}")
            st.plotly_chart(fig_donut, width="stretch")
        if not df_plot.empty and "risk_level" in df_plot.columns:
            by_risk = df_plot.groupby("risk_level", as_index=False)["_value"].sum()
            fig_bar = px.bar(by_risk, x="risk_level", y="_value", title="Valor por nível de risco (real)",
                             labels={"_value": "Valor (R$)", "risk_level": "Nível de risco"})
            fig_bar.update_traces(hovertemplate="Nível de risco: %{x}<br>Valor: R$ %{y:,.2f}")
            st.plotly_chart(fig_bar, width="stretch")

        if st.session_state.snapshots and st.session_state.resumo_mensal is not None:
            st.divider()
            st.caption("Simulação (apenas visualização; não altera o total investido)")
            resumo = st.session_state.resumo_mensal
            total_sim = resumo["total_invested"].sum()
            st.metric("Total simulado nos N meses (R$)", f"{total_sim:,.2f}".replace(",", " "))

        with st.expander("Setores e próximo aporte"):
            df_sec = df_real[~df_real["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
            df_sec["_value"] = df_sec["current_value"]
            by_sector = df_sec.groupby("sector", as_index=False).agg({"_value": "sum", "target_weight_pct": "sum"})
            by_sector = by_sector.rename(columns={"_value": "valor"})
            total_val = by_sector["valor"].sum()
            by_sector["peso_atual_pct"] = (by_sector["valor"] / total_val * 100).round(2)
            by_sector["peso_alvo_pct"] = by_sector["target_weight_pct"]
            by_sector["gap_pct"] = (by_sector["peso_atual_pct"] - by_sector["peso_alvo_pct"]).round(2)
            by_sector = by_sector.sort_values("gap_pct", ascending=True)
            col_a, col_b = st.columns(2)
            with col_a:
                fig_pref = px.pie(by_sector, values="valor", names="sector", title="Distribuição por setor", hole=0.5,
                                 labels={"valor": "Valor (R$)", "sector": "Setor"})
                fig_pref.update_traces(hovertemplate="Setor: %{label}<br>Valor: R$ %{value:,.2f}<br>Participação: %{percent}")
                st.plotly_chart(fig_pref, width="stretch")
            with col_b:
                fig_atencao = px.bar(by_sector, x="sector", y="gap_pct",
                    title="Desvio do alvo por setor (negativo = abaixo do alvo)",
                    labels={"gap_pct": "Desvio (%)", "sector": "Setor"},
                    color="gap_pct", color_continuous_scale="RdYlGn", color_continuous_midpoint=0)
                fig_atencao.update_traces(hovertemplate="Setor: %{x}<br>Desvio: %{y:.2f}%")
                st.plotly_chart(fig_atencao, width="stretch")
            preferidos = df_sec[
                ~df_sec["risk_level"].astype(str).str.strip().str.lower().eq("alto")
            ] if "risk_level" in df_sec.columns else df_sec
            if preferidos.empty:
                preferidos = df_sec
            by_pref = preferidos.groupby("sector", as_index=False).agg({"_value": "sum", "target_weight_pct": "sum"})
            pref_total = by_pref["_value"].sum()
            by_pref["gap_pct"] = (by_pref["_value"] / pref_total * 100 - by_pref["target_weight_pct"]).round(2)
            by_pref = by_pref.sort_values("gap_pct", ascending=True)
            setor_mais_abaixo = by_pref.iloc[0]
            if setor_mais_abaixo["gap_pct"] < 0:
                st.success(f"**Priorize o setor {setor_mais_abaixo['sector']}** no próximo aporte (desvio {setor_mais_abaixo['gap_pct']:.2f}%).")
            else:
                st.info("Carteira equilibrada por setor no momento.")
            if "risk_level" in df_sec.columns and df_sec["risk_level"].astype(str).str.strip().str.lower().eq("alto").any():
                baixos = df_sec.loc[
                    df_sec["risk_level"].astype(str).str.strip().str.lower().eq("alto"), "ticker"
                ].astype(str).tolist()
                st.caption("Baixa prioridade (risco Alto, fora do aporte automático): " + ", ".join(baixos) + ".")
        _inicio_host = (st.session_state.get("ollama_host") or default_host()).strip()
        _inicio_error, _inicio_installed = cached_ollama_models(_inicio_host)
        if _inicio_error is None and chat_models(_inicio_installed):
            if st.button("Ler a carteira com o assistente", key="inicio_ler_assistente"):
                st.session_state.ollama_pending = PROMPT_SAUDE
                st.rerun()
    else:
        st.info("**Próximo passo:** Carregue um CSV pela sidebar (botão \"Baixar CSV modelo\" para o formato) e clique em **Salvar carteira no banco**, ou vá em **Registrar aporte** para cadastrar ativos um a um.")


# ----- Tab: Carteira -----
with tab_carteira:
    section_title("Carteira", "Posições atuais: ativos, peso atual, peso alvo e diferença. Balanceamento (HHI e setores) em detalhes.")
    st.caption("Dados do banco; alterados por Registrar aporte.")
    df_display = get_real_display_df()
    if df_display is not None and not df_display.empty:
        df_tab = df_display[~df_display["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
        df_tab["peso_atual"] = df_tab["weight_before_pct"]
        df_tab["peso_alvo"] = df_tab["target_weight_pct"]
        df_tab["delta"] = df_tab["delta_after_pct"]
        df_tab["preco_medio"] = df_tab["average_price"].round(2)
        # Saúde da carteira (resumo)
        total_val = df_tab["current_value"].sum()
        weights_dec = (df_tab["current_value"] / total_val).values
        hhi = (weights_dec ** 2).sum()
        desvio_medio = (df_tab["peso_atual"] - df_tab["peso_alvo"]).abs().mean()
        n_setores = df_tab["sector"].nunique() if "sector" in df_tab.columns and df_tab["sector"].notna().any() else 0
        status_conc = "🔴 Alto" if hhi >= 0.25 else ("🟢 Ok" if hhi <= 0.15 else "🟡 Atenção")
        status_desvio = "🔴 Alto" if desvio_medio >= 5 else ("🟢 Ok" if desvio_medio <= 2 else "🟡 Atenção")
        status_set = "🟢 Ok" if n_setores >= 3 else ("🟡 Atenção" if n_setores >= 2 else "🔴 Poucos")
        st.markdown("**Saúde da carteira:** Concentração " + status_conc + " · Desvio do alvo " + status_desvio + " · Diversificação setorial " + status_set)
        df_tab = df_tab.sort_values("delta", ascending=True)
        st.dataframe(
            df_tab[["ticker", "sector", "risk_level", "preco_medio", "peso_atual", "peso_alvo", "delta"]].rename(
                columns={"sector": "setor", "risk_level": "risco", "preco_medio": "preço médio (R$)"}
            ),
            width="stretch",
            hide_index=True,
        )
        with st.expander("Balanceamento (concentração e setores)"):
            df_plot = df_display[~df_display["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
            df_plot["_value"] = df_plot["current_value"]
            total_val = df_plot["_value"].sum()
            df_plot["weight_pct"] = (df_plot["_value"] / total_val * 100).round(2)
            df_plot = df_plot.sort_values("_value", ascending=False).reset_index(drop=True)
            n_ativos = len(df_plot)
            weights_dec = (df_plot["_value"] / total_val).values
            hhi = (weights_dec ** 2).sum()
            pct_top3 = df_plot.head(3)["_value"].sum() / total_val * 100 if n_ativos >= 3 else 100.0
            c1, c2, c3 = st.columns(3)
            c1.metric("Número de ativos", n_ativos)
            c2.metric("Índice HHI (concentração)", f"{hhi:.4f}")
            c3.metric("% nos 3 maiores", f"{pct_top3:.1f}%")
            if hhi >= 0.25:
                st.warning("Concentração elevada; considere diversificar.")
            elif hhi <= 0.10:
                st.info("Carteira pulverizada.")
            else:
                st.success("Carteira equilibrada em quantidade de ativos.")
            if "sector" in df_plot.columns and df_plot["sector"].notna().any():
                by_sec = df_plot.groupby("sector", as_index=False).agg({"_value": "sum", "target_weight_pct": "sum"})
                by_sec["peso_atual_pct"] = (by_sec["_value"] / by_sec["_value"].sum() * 100).round(2)
                by_sec["peso_alvo_pct"] = by_sec["target_weight_pct"]
                by_sec["gap_pct"] = (by_sec["peso_atual_pct"] - by_sec["peso_alvo_pct"]).round(2)
                by_sec_sorted = by_sec.sort_values("peso_atual_pct", ascending=False)
                fig_sec = go.Figure()
                fig_sec.add_trace(go.Bar(name="Peso atual (%)", x=by_sec_sorted["sector"], y=by_sec_sorted["peso_atual_pct"]))
                fig_sec.add_trace(go.Bar(name="Peso alvo (%)", x=by_sec_sorted["sector"], y=by_sec_sorted["peso_alvo_pct"]))
                fig_sec.update_layout(barmode="group", title="Peso atual vs alvo por setor (%)")
                st.plotly_chart(fig_sec, width="stretch")
    else:
        st.info("**Carteira vazia.** Carregue um CSV na sidebar e clique em **Salvar carteira no banco**, ou adicione ativos em **Registrar aporte**.")


# ----- Tab: Simulação (Plano + Evolução) -----
with tab_simulacao:
    section_title("Simulação", "Plano de aporte por mês e evolução dos pesos ao longo do tempo. Não altera a carteira real.")
    st.caption("Execute a simulação na sidebar. Aqui você vê o plano de compras e os gráficos de evolução.")
    snapshots = st.session_state.snapshots
    resumo = st.session_state.resumo_mensal
    if snapshots and resumo is not None:
        st.subheader("Plano de Aporte (simulado)")
        meses = list(snapshots.keys())
        mes_sel = st.selectbox("Mês", meses, help="Escolha o mês para ver as compras sugeridas.", key="sim_mes")
        df_mes = snapshots[mes_sel]
        df_buys = df_mes[["ticker", "buy_shares", "value_to_invest"]].copy()
        df_buys = df_buys[~(df_buys["ticker"].astype(str).str.contains("TOTAL", na=False))]
        df_buys = df_buys[df_buys["buy_shares"] > 0].sort_values("value_to_invest", ascending=False)
        total_mes = resumo[resumo["month"] == mes_sel]["total_invested"].iloc[0] if not resumo.empty else 0
        st.metric("Total investido no mês (R$)", f"{total_mes:,.2f}".replace(",", " "))
        st.dataframe(
            df_buys.rename(columns={"buy_shares": "cotas_compradas", "value_to_invest": "valor_investido"}),
            width="stretch", hide_index=True,
        )
        if not df_buys.empty:
            fig = px.bar(df_buys, x="ticker", y="value_to_invest", title="Valor investido por ativo",
                        labels={"ticker": "Ticker", "value_to_invest": "Valor investido (R$)"})
            fig.update_traces(hovertemplate="Ticker: %{x}<br>Valor investido: R$ %{y:,.2f}")
            st.plotly_chart(fig, width="stretch")
        st.divider()
        st.subheader("Evolução (simulada)")
        meses_ord = sorted(snapshots.keys(), key=lambda x: int(x.split("_")[1]))
        rows_fii = []
        for mes in meses_ord:
            df = snapshots[mes]
            df = df[~df["ticker"].astype(str).str.contains("TOTAL", na=False)]
            for _, r in df.iterrows():
                rows_fii.append({"month": mes, "ticker": r["ticker"], "weight_pct": r.get("weight_after_pct", 0)})
        df_evol_fii = pd.DataFrame(rows_fii)
        if not df_evol_fii.empty:
            fig_fii = px.line(df_evol_fii, x="month", y="weight_pct", color="ticker", title="Peso por FII ao longo do tempo",
                             labels={"month": "Mês", "weight_pct": "Peso (%)", "ticker": "Ticker"})
            st.plotly_chart(fig_fii, width="stretch")
        if "sector" in snapshots[meses_ord[0]].columns:
            rows_sec = []
            for mes in meses_ord:
                df = snapshots[mes]
                df = df[~df["ticker"].astype(str).str.contains("TOTAL", na=False)]
                df["value"] = df["final_value"] if "final_value" in df.columns else (df["price"] * df["shares"])
                total = df["value"].sum()
                for sec, g in df.groupby("sector"):
                    rows_sec.append({"month": mes, "sector": sec, "weight_pct": (g["value"].sum() / total * 100)})
            df_evol_sec = pd.DataFrame(rows_sec)
            if not df_evol_sec.empty:
                fig_sec = px.line(df_evol_sec, x="month", y="weight_pct", color="sector", title="Peso por setor ao longo do tempo")
                st.plotly_chart(fig_sec, width="stretch")
        desvios = []
        for mes in meses_ord:
            d = compute_desvio_medio(snapshots[mes])
            desvios.append({"month": mes, "desvio_medio": d})
        df_desvio = pd.DataFrame(desvios)
        fig_desvio = px.line(df_desvio, x="month", y="desvio_medio", title="Evolução do desvio médio (%)")
        st.plotly_chart(fig_desvio, width="stretch")
    else:
        st.info("Execute uma simulação na sidebar para ver o plano de aporte e a evolução.")


# ----- Tab: Registrar aporte -----
with tab_registrar:
    section_title(
        "Registrar aporte",
        "Registre uma compra real: escolha um ativo já na carteira (existente) ou cadastre um ativo novo. O valor total investido da carteira será atualizado.",
    )
    st.caption("Registra compra real: altera a carteira e o valor total investido. Ativo existente ou novo.")
    df_real = get_real_portfolio_df()
    tipo_registro = st.radio(
        "Tipo de registro",
        ["Ativo existente", "Ativo novo"],
        horizontal=True,
        key="reg_tipo",
        help="Existente: soma cotas a um ativo que já está na carteira. Novo: adiciona um ativo que ainda não existia.",
    )

    if tipo_registro == "Ativo existente":
        if df_real is not None and not df_real.empty:
            tickers = df_real["ticker"].astype(str).tolist()
            ticker_sel = st.selectbox("Ticker", tickers, key="reg_ticker", help="Ativo da carteira que receberá as cotas.")
            db_price = float(df_real.loc[df_real["ticker"].astype(str) == ticker_sel, "price"].iloc[0]) if ticker_sel else 100.0
            current_quote = get_current_price_for_ticker(ticker_sel) if ticker_sel else None
            default_price = (current_quote if current_quote is not None and current_quote > 0 else db_price)
            qty = st.number_input("Quantidade de cotas", min_value=1, value=1, step=1, key="reg_qty", help="Número de cotas compradas.")
            price = st.number_input("Preço pago (R$)", min_value=0.01, value=default_price, step=1.0, format="%.2f", key="reg_price", help="Preço unitário pago (cotação sugerida ou manual).")
            if current_quote is not None:
                st.caption(f"Cotação atual sugerida: R$ {current_quote:.2f}")
            if st.button("Registrar aporte (existente)"):
                pid = get_current_portfolio_id()
                if pid is None:
                    st.error("Selecione uma carteira na sidebar.")
                else:
                    ok = register_aport(pid, ticker_sel, int(qty), price, DB_PATH)
                    if ok:
                        st.success(f"Aporte registrado: {qty} cota(s) de {ticker_sel} a R$ {price:.2f}. Carteira atualizada.")
                        st.rerun()
                    else:
                        st.error("Ticker não encontrado nesta carteira.")
        else:
            st.info("Salve a carteira no banco antes de registrar aportes em ativos existentes.")

    else:
        # Ativo novo: todos os campos obrigatórios
        st.caption("Preencha os dados do novo ativo (primeira entrada na carteira).")
        _success_msg = st.session_state.pop("_new_asset_success_msg", None)
        if _success_msg:
            st.success(_success_msg)

        def _sync_price_to_ticker(raw: str) -> None:
            """Busca cotação para o ticker e atualiza _new_asset_price (ou 0 se não achar). Limpa estado se raw vazio."""
            if not raw:
                st.session_state.pop("_new_asset_price", None)
                st.session_state.pop("_auto_fill_ticker", None)
                st.session_state.pop("_price_not_found_warning", None)
                st.session_state.pop("new_price", None)
                return
            if raw == st.session_state.get("_auto_fill_ticker"):
                return
            _p = get_current_price_for_ticker(raw)
            st.session_state["_auto_fill_ticker"] = raw
            st.session_state.pop("new_price", None)
            if _p is not None and _p > 0:
                st.session_state["_new_asset_price"] = _p
                st.session_state.pop("_price_not_found_warning", None)
            else:
                st.session_state["_new_asset_price"] = 0.0
                st.session_state["_price_not_found_warning"] = True

        def _on_ticker_change():
            raw = (st.session_state.get("new_ticker") or "").strip().upper()
            _sync_price_to_ticker(raw)

        new_ticker = st.text_input(
            "Ticker",
            placeholder="Ex: HGLG11",
            key="new_ticker",
            help="Código do FII na B3. Ao digitar ou mudar, o preço é preenchido com a cotação atual (ou 0 se não encontrar).",
            on_change=_on_ticker_change,
        )
        new_ticker = (new_ticker or "").strip().upper()

        if not new_ticker:
            st.session_state.pop("_new_asset_price", None)
            st.session_state.pop("_auto_fill_ticker", None)
            st.session_state.pop("_price_not_found_warning", None)
        else:
            # Sempre sincronizar quando ticker != último usado (garante atualização)
            if st.session_state.get("_auto_fill_ticker") != new_ticker:
                _sync_price_to_ticker(new_ticker)
                st.rerun()

        new_sector = st.text_input("Setor", placeholder="Ex: Logística", key="new_sector", help="Setor de atuação do FII.").strip()
        new_risk = st.selectbox("Nível de risco", ["Baixo", "Medio", "Alto"], key="new_risk", help="Classificação de risco.")

        # Key dinâmica por ticker: ao mudar o ticker o widget é recriado e mostra o preço certo (evita valor “travado” do Streamlit)
        _price_key = f"new_price_{new_ticker or '_vazio'}"
        _default_new_price = st.session_state.get("_new_asset_price", 100.0) if new_ticker else 100.0
        new_price = st.number_input("Preço pago (R$)", min_value=0.0, value=_default_new_price, step=0.01, format="%.2f", key=_price_key, help="Preenchido automaticamente com a cotação atual ao informar o ticker. Fica 0 se a cotação não for encontrada.")
        if st.session_state.pop("_price_not_found_warning", False):
            st.warning("Não foi possível obter cotação para esse ticker. Preço definido como R$ 0,00 — ajuste manualmente se necessário.")
        elif new_ticker and st.session_state.get("_auto_fill_ticker") == new_ticker and st.session_state.get("_new_asset_price", 0) > 0:
            st.caption("Preço sugerido pela cotação atual (Yahoo Finance). Ajuste se necessário.")
        new_shares = st.number_input("Quantidade de cotas", min_value=1, value=1, step=1, key="new_shares", help="Quantidade de cotas compradas nesta entrada.")
        new_target_pct = st.number_input("Peso alvo (%)", min_value=0.01, max_value=100.0, value=10.0, step=0.5, format="%.2f", key="new_target_pct", help="Percentual alvo deste ativo na carteira (a soma de todos deve ser 100%).")
        if new_ticker:
            _df_cart = get_real_portfolio_df()
            _tickers_cart = set() if _df_cart is None or _df_cart.empty else set(_df_cart["ticker"].astype(str).str.strip().str.upper())
            if new_ticker in _tickers_cart:
                st.info("Este ativo **já existe** na carteira. Ao registrar, as cotas serão **somadas** ao ativo existente (igual a usar \"Ativo existente\").")
        _block_register = st.session_state.get("_register_clicked", False)
        if st.button("Registrar aporte (ativo novo)", key="btn_register_new_asset", disabled=_block_register):
            st.session_state["_register_clicked"] = True  # evita duplo clique
            if not new_ticker:
                st.session_state.pop("_register_clicked", None)
                st.error("Informe o ticker.")
            elif not new_sector:
                st.session_state.pop("_register_clicked", None)
                st.error("Informe o setor.")
            else:
                try:
                    pid = get_current_portfolio_id()
                    if pid is None:
                        st.session_state.pop("_register_clicked", None)
                        st.error("Selecione uma carteira na sidebar.")
                    else:
                        df_carteira = get_real_portfolio_df()
                        tickers_atuais = set() if df_carteira is None or df_carteira.empty else set(df_carteira["ticker"].astype(str).str.strip().str.upper())
                        ja_existe = new_ticker in tickers_atuais
                        if ja_existe:
                            ok = register_aport(pid, new_ticker, int(new_shares), float(new_price), DB_PATH)
                            if ok:
                                add_aporte(pid, new_ticker, date.today().isoformat(), int(new_shares), float(new_price), DB_PATH)
                                st.session_state["_new_asset_success_msg"] = f"Cotas somadas ao ativo existente **{new_ticker}**: +{new_shares} cota(s) a R$ {new_price:.2f}. Carteira atualizada."
                            else:
                                st.session_state.pop("_register_clicked", None)
                                st.error("Erro ao somar cotas ao ativo existente.")
                        else:
                            df_new = pd.DataFrame([{
                                "ticker": new_ticker,
                                "sector": new_sector,
                                "risk_level": new_risk,
                                "price": new_price,
                                "shares": int(new_shares),
                                "target_weight_pct": float(new_target_pct),
                                "average_price": float(new_price),
                            }])
                            save_portfolio(pid, df_new, DB_PATH)
                            add_aporte(pid, new_ticker, date.today().isoformat(), int(new_shares), float(new_price), DB_PATH)
                            st.session_state["_new_asset_success_msg"] = f"Ativo novo registrado: **{new_ticker}** — {new_shares} cota(s) a R$ {new_price:.2f}. Carteira atualizada."
                        if st.session_state.get("_new_asset_success_msg"):
                            for key in list(st.session_state.keys()):
                                if key.startswith("new_price_"):
                                    st.session_state.pop(key, None)
                            st.session_state.pop("new_ticker", None)
                            st.session_state.pop("new_sector", None)
                            st.session_state.pop("new_risk", None)
                            st.session_state.pop("new_shares", None)
                            st.session_state.pop("new_target_pct", None)
                            st.session_state.pop("_new_asset_price", None)
                            st.session_state.pop("_auto_fill_ticker", None)
                            st.session_state.pop("_register_clicked", None)
                            st.rerun()
                except Exception as e:
                    st.session_state.pop("_register_clicked", None)
                    st.error(str(e))


# ----- Tab: Configuração (Usuários, Preços, Exportação) -----
with tab_config:
    st.subheader("Usuários e carteiras")
    st.caption("Crie e gerencie usuários e carteiras. Selecione na sidebar para usar no app.")
    users = list_users(DB_PATH)
    col_usu, col_cart = st.columns(2)
    with col_usu:
        if users:
            st.dataframe(pd.DataFrame([{"Nome": u[1]} for u in users]), use_container_width=True, hide_index=True)
        else:
            st.info("Nenhum usuário cadastrado.")
        new_user_name = st.text_input("Nome do usuário", placeholder="Ex: Maria", key="new_user_input")
        if st.button("Criar usuário", key="btn_create_user"):
            name = (new_user_name or "").strip()
            if not name:
                st.error("Informe o nome do usuário.")
            else:
                try:
                    uid = get_or_create_user(name, DB_PATH)
                    st.session_state.current_user_id = uid
                    st.success(f"Usuário **{name}** criado ou já existente.")
                    st.rerun()
                except Exception as e:
                    st.error(str(e))
    with col_cart:
        _uid = st.session_state.get("current_user_id")
        if _uid is not None:
            portfolios = list_portfolios(_uid, DB_PATH)
            if portfolios:
                st.dataframe(pd.DataFrame([{"Nome": p[1]} for p in portfolios]), use_container_width=True, hide_index=True)
            else:
                st.info("Este usuário ainda não tem carteiras.")
            new_port_name = st.text_input("Nome da carteira", placeholder="Ex: FIIs 2025", key="new_port_input")
            if st.button("Criar carteira", key="btn_create_portfolio"):
                name = (new_port_name or "").strip()
                if not name:
                    st.error("Informe o nome da carteira.")
                else:
                    try:
                        pid = create_portfolio(_uid, name, DB_PATH)
                        st.session_state.current_portfolio_id = pid
                        st.success(f"Carteira **{name}** criada.")
                        st.rerun()
                    except Exception as e:
                        st.error(str(e))
        else:
            st.info("Selecione um usuário na sidebar.")
    st.divider()
    st.subheader("Atualizar preços")
    df_real = get_real_portfolio_df()
    if df_real is not None and not df_real.empty:
        try:
            from integrations.prices import fetch_prices
            if st.button("Atualizar cotações agora"):
                tickers_for_fetch = df_real["ticker"].astype(str).str.strip().str.upper().tolist()
                tickers_for_fetch = [t for t in tickers_for_fetch if t]
                with st.spinner("Buscando preços no Yahoo Finance (B3, .SA)..."):
                    prices = fetch_prices(tickers_for_fetch)
                updated = 0
                failed = []
                pid = get_current_portfolio_id()
                for _, row in df_real.iterrows():
                    t_db = str(row["ticker"]).strip()
                    t_key = t_db.upper()
                    p = prices.get(t_key)
                    if p is not None and p > 0 and pid is not None:
                        ok = update_asset_price(pid, t_db, p, DB_PATH)
                        if ok:
                            updated += 1
                        else:
                            failed.append(t_db)
                    else:
                        if p is None or p <= 0:
                            failed.append(t_db)
                if updated:
                    st.session_state["_last_prices_updated"] = updated
                    st.session_state["_last_prices_failed"] = failed
                    st.success(f"Preços atualizados para **{updated}** ativo(s).")
                    st.rerun()
                elif failed:
                    st.error("Nenhuma cotação obtida. Verifique tickers B3, conexão e Yahoo Finance.")
                    st.caption(f"Tickers tentados: {', '.join(failed)}.")
            if st.session_state.get("_last_prices_updated"):
                st.success(f"Última atualização: **{st.session_state['_last_prices_updated']}** ativo(s).")
                if st.session_state.get("_last_prices_failed"):
                    st.caption(f"Sem cotação: {', '.join(st.session_state['_last_prices_failed'])}.")
                if st.button("Limpar mensagem", key="clear_prices_msg"):
                    st.session_state.pop("_last_prices_updated", None)
                    st.session_state.pop("_last_prices_failed", None)
                    st.rerun()
        except ImportError:
            st.info("Instale **yfinance** para atualizar cotações.")
        st.dataframe(df_real[["ticker", "sector", "price", "shares"]].rename(columns={"sector": "setor"}), width="stretch", hide_index=True)
    else:
        st.info("Carregue a carteira real para atualizar preços.")
    st.divider()
    st.subheader("Exportação")
    snapshots = st.session_state.snapshots
    if snapshots:
        buffer_xlsx = io.BytesIO()
        with pd.ExcelWriter(buffer_xlsx, engine="openpyxl") as writer:
            for mes, df in snapshots.items():
                df_export = df[~df["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
                total_inv = df_export["value_to_invest"].sum()
                df_export = pd.concat([df_export, pd.DataFrame([{"ticker": "TOTAL", "value_to_invest": total_inv}])], ignore_index=True)
                df_export.to_excel(writer, sheet_name=mes, index=False)
        buffer_xlsx.seek(0)
        st.download_button("Download Excel (simulação)", data=buffer_xlsx, file_name="rebalance_fiis.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        last_key = max(snapshots.keys(), key=lambda x: int(x.split("_")[1]))
        df_last = snapshots[last_key]
        df_csv = df_last[["ticker", "sector", "risk_level", "price", "shares", "target_weight_pct"]].copy()
        df_csv = df_csv[~df_csv["ticker"].astype(str).str.contains("TOTAL", na=False)]
        st.download_button("Download CSV (último mês)", data=df_csv.to_csv(index=False).encode("utf-8"), file_name="portfolio_atualizado.csv", mime="text/csv")
    else:
        st.info("Execute uma simulação para exportar.")


# ----- Tab: Patrimônio (Evolução + Dividendos) -----
with tab_patrimonio:
    st.subheader("Evolução patrimonial")
    st.caption("Valor da carteira ao longo do tempo: aportes (o que você investiu) vs valor de mercado (histórico de cotações). Ganho de capital = valor de mercado − total aportado.")
    pid = get_current_portfolio_id()
    if pid is None:
        st.info("Selecione uma carteira na sidebar.")
    else:
        df_aportes = get_aportes(pid, DB_PATH)
        df_real = get_real_portfolio_df()

        if df_real is not None and not df_real.empty:
            df_ativos = df_real[~df_real["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
            if df_aportes is None or df_aportes.empty:
                hoje_str = date.today().isoformat()
                linhas = []
                for _, r in df_ativos.iterrows():
                    t = str(r["ticker"]).strip().upper()
                    linhas.append({"aporte_date": hoje_str, "ticker": t, "shares_added": int(r["shares"]), "price_paid": float(r["price"])})
                df_aportes = pd.DataFrame(linhas)
                st.caption("Carteira sem histórico de aportes (ex.: carregada por CSV). Valor referente a **hoje**; ao registrar novos aportes, a evolução ganhará novas datas.")

        if df_aportes is not None and not df_aportes.empty:
            df_aportes = df_aportes.copy()
            df_aportes["ticker"] = df_aportes["ticker"].astype(str).str.strip().str.upper()
            df_aportes["aporte_date"] = pd.to_datetime(df_aportes["aporte_date"], errors="coerce").dt.normalize()
            df_aportes = df_aportes.dropna(subset=["aporte_date"])
            if df_aportes.empty:
                st.warning("Nenhum aporte com data válida.")
            else:
                tickers_evol = df_aportes["ticker"].unique().tolist()
                datas_unicas = sorted(df_aportes["aporte_date"].unique().tolist())
                hoje = pd.Timestamp(date.today())
                if hoje not in datas_unicas:
                    datas_unicas.append(hoje)
                    datas_unicas.sort()
                # Histórico de cotações: valor da carteira em cada data usa preço de mercado (fechamento), não preço pago
                historico_cotacoes = {}
                try:
                    from integrations.prices import fetch_historical_closes
                    with st.spinner("Buscando histórico de cotações (Yahoo Finance) para valorar a carteira..."):
                        historico_cotacoes = fetch_historical_closes(tickers_evol, period="max")
                except Exception:
                    pass
                # Fallback: preço atual da carteira (para hoje) quando não houver histórico
                preco_hoje_por_ticker = {}
                if df_real is not None and not df_real.empty:
                    df_ativos = df_real[~df_real["ticker"].astype(str).str.contains("TOTAL", na=False)]
                    for _, r in df_ativos.iterrows():
                        t = str(r["ticker"]).strip().upper()
                        preco_hoje_por_ticker[t] = float(r.get("price", 0) or 0)

                df_aportes["valor_aporte"] = df_aportes["shares_added"] * df_aportes["price_paid"]
                valor_por_data = []
                for d in datas_unicas:
                    if pd.isna(d):
                        continue
                    d_ts = pd.Timestamp(d)
                    # Valor da carteira na data d = cotas acumuladas × cotação na data (histórico)
                    total = 0.0
                    for t in tickers_evol:
                        mask_t = (df_aportes["ticker"] == t) & (df_aportes["aporte_date"] <= d_ts)
                        cum = df_aportes.loc[mask_t, "shares_added"].sum()
                        if cum <= 0:
                            continue
                        preco = None
                        series = historico_cotacoes.get(t)
                        if series is not None and not series.empty:
                            try:
                                p = series.asof(d_ts)
                                if pd.notna(p) and float(p) > 0:
                                    preco = float(p)
                            except Exception:
                                pass
                        if preco is None and d_ts.date() == date.today() and t in preco_hoje_por_ticker and preco_hoje_por_ticker[t] > 0:
                            preco = preco_hoje_por_ticker[t]
                        if preco is None:
                            ultimo_aporte_t = df_aportes[(df_aportes["ticker"] == t) & (df_aportes["aporte_date"] <= d_ts)].sort_values("aporte_date", ascending=False)
                            if not ultimo_aporte_t.empty:
                                preco = float(ultimo_aporte_t.iloc[0]["price_paid"])
                        if preco is not None and preco > 0:
                            total += cum * preco
                    total_aportado = float(df_aportes[df_aportes["aporte_date"] <= d_ts]["valor_aporte"].sum())
                    ganho_capital = total - total_aportado
                    valor_por_data.append({
                        "data": d,
                        "valor_carteira": total,
                        "total_aportado": total_aportado,
                        "ganho_capital": ganho_capital,
                    })

                if valor_por_data:
                    df_evol = pd.DataFrame(valor_por_data)
                    fig = go.Figure()
                    fig.add_trace(go.Scatter(x=df_evol["data"], y=df_evol["valor_carteira"], name="Valor da carteira", line=dict(width=2)))
                    fig.add_trace(go.Scatter(x=df_evol["data"], y=df_evol["total_aportado"], name="Total aportado", line=dict(width=2, dash="dash")))
                    fig.add_trace(go.Scatter(x=df_evol["data"], y=df_evol["ganho_capital"], name="Ganho / perda de capital", line=dict(width=1.5)))
                    # Benchmark IFIX (normalizado em base 100 na primeira data)
                    try:
                        from integrations.prices import fetch_benchmark_series
                        ifix = fetch_benchmark_series("^IFIX", period="max")
                        if ifix is not None and not ifix.empty:
                            first_date = pd.Timestamp(df_evol["data"].iloc[0])
                            ifix_vals = []
                            for d in df_evol["data"]:
                                p = ifix.asof(pd.Timestamp(d))
                                ifix_vals.append(p)
                            ifix_vals = pd.Series(ifix_vals)
                            if ifix_vals.notna().any():
                                base = ifix_vals.dropna().iloc[0]
                                if base and base > 0:
                                    ifix_norm = 100 * ifix_vals / base
                                    fig.add_trace(go.Scatter(x=df_evol["data"], y=ifix_norm, name="IFIX (base 100)", line=dict(width=1.5, dash="dot")))
                    except Exception:
                        pass
                    fig.update_layout(
                        title="Evolução: valor da carteira vs total aportado (e IFIX em base 100)",
                        yaxis_tickformat=",.0f",
                        xaxis_title="Data",
                        yaxis_title="Valor (R$) / Índice base 100",
                        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
                    )
                    st.plotly_chart(fig, use_container_width=True)
                    ultimo = df_evol["valor_carteira"].iloc[-1]
                    aportado_ultimo = df_evol["total_aportado"].iloc[-1]
                    ganho_ultimo = df_evol["ganho_capital"].iloc[-1]
                    st.caption(
                        f"**Valor atual:** R$ {ultimo:,.2f} · **Total aportado:** R$ {aportado_ultimo:,.2f} · "
                        f"**Ganho/perda de capital:** R$ {ganho_ultimo:,.2f} ({100 * (ganho_ultimo / aportado_ultimo) if aportado_ultimo else 0:.1f}%). "
                        "Valor da carteira com base em **histórico de cotações** (Yahoo); linha IFIX em base 100 para comparação."
                    )
                else:
                    st.warning("Não foi possível calcular o valor.")
        else:
            if df_real is None or df_real.empty:
                st.info("Adicione ativos à carteira (ou carregue um CSV) para ver a evolução patrimonial.")
            else:
                st.warning("Carteira sem ativos válidos para exibir evolução.")

        # Meta de patrimônio e projeção (sempre visível quando há carteira)
        st.divider()
        st.markdown("**Meta de patrimônio**")
        goal_val, goal_date = get_goal(pid, DB_PATH)
        col_g1, col_g2, col_g3 = st.columns([1, 1, 1])
        with col_g1:
            new_target_val = st.number_input("Meta (R$)", min_value=0.0, value=float(goal_val) if goal_val else 100000.0, step=5000.0, key="goal_val")
        with col_g2:
            default_date = goal_date if goal_date else (date.today().replace(year=date.today().year + 5).isoformat())
            new_target_date = st.date_input("Data alvo", value=pd.to_datetime(default_date).date() if default_date else date.today().replace(year=date.today().year + 5), key="goal_date")
        with col_g3:
            st.write("")
            if st.button("Salvar meta", key="btn_goal"):
                set_goal(pid, new_target_val, new_target_date.isoformat(), DB_PATH)
                st.success("Meta salva.")
                st.rerun()
        if goal_val and goal_date:
            try:
                d_goal = pd.to_datetime(goal_date).date()
                meses_rest = max(1, (d_goal - date.today()).days // 30)
                _df = get_real_display_df()
                valor_hoje = float(_df["current_value"].sum()) if _df is not None and not _df.empty else 0.0
                retorno_aa = 0.06
                r_mensal = (1 + retorno_aa) ** (1 / 12) - 1
                fator = (1 + r_mensal) ** meses_rest
                pmt = (float(goal_val) - valor_hoje * fator) / ((fator - 1) / r_mensal) if fator != 1 and r_mensal else (float(goal_val) - valor_hoje) / meses_rest
                st.caption(f"Para chegar em **R$ {float(goal_val):,.0f}** em {goal_date} (~{meses_rest} meses), com retorno de {retorno_aa*100:.0f}% a.a., aporte mensal sugerido: **R$ {max(0, pmt):,.0f}** (valor hoje: R$ {valor_hoje:,.0f}).")
            except Exception:
                pass
    st.divider()
    st.subheader("Dividendos")
    st.caption("Projeção anual e mensal (DY atual) e histórico por data de pagamento.")
    df_real = get_real_portfolio_df()
    if df_real is not None and not df_real.empty:
        df_ativos = df_real[~df_real["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
        if not df_ativos.empty:
            try:
                from integrations.prices import fetch_prices, fetch_dividend_data_batch
                tickers_div = df_ativos["ticker"].astype(str).str.strip().str.upper().unique().tolist()
                cache_ttl = 300
                cache_key = tuple(sorted(tickers_div))
                now_ts = time.time()
                cached = (
                    st.session_state.get("_div_cache_key") == cache_key
                    and (now_ts - (st.session_state.get("_div_cache_ts") or 0)) < cache_ttl
                )
                if cached and st.session_state.get("_div_cache_yields") is not None:
                    yields = st.session_state["_div_cache_yields"]
                    histories_cache = st.session_state.get("_div_cache_histories") or {}
                else:
                    with st.spinner("Buscando dividend yield e histórico (paralelo)..."):
                        prices_now = fetch_prices(tickers_div)
                        yields, histories_cache = fetch_dividend_data_batch(tickers_div, max_workers=6)
                    st.session_state["_div_cache_key"] = cache_key
                    st.session_state["_div_cache_ts"] = now_ts
                    st.session_state["_div_cache_yields"] = yields
                    st.session_state["_div_cache_histories"] = histories_cache
                shares_by_ticker = {}
                rows = []
                for _, row in df_ativos.iterrows():
                    t = str(row["ticker"]).strip().upper()
                    shares = int(row.get("shares", 0))
                    shares_by_ticker[t] = shares
                    price = float(row.get("price", 0)) or (prices_now.get(t) or 0) or 0
                    valor = price * shares
                    yield_pct = yields.get(t)
                    proj_anual = (valor * yield_pct) if (yield_pct is not None and yield_pct > 0) else None
                    proj_mensal_ativo = (proj_anual / 12.0) if proj_anual and proj_anual > 0 else None
                    rows.append({
                        "ticker": t,
                        "cotas": shares,
                        "preco": price,
                        "valor (R$)": valor,
                        "dividend yield": f"{yield_pct * 100:.2f}%" if yield_pct and yield_pct > 0 else "—",
                        "projeção anual (R$)": proj_anual,
                        "projeção mensal (R$)": proj_mensal_ativo,
                    })
                df_proj = pd.DataFrame(rows)
                total_proj = df_proj["projeção anual (R$)"].sum()
                ano_atual = date.today().year
                proj_mensal = (total_proj / 12.0) if total_proj and total_proj > 0 else 0.0

                # ---- Resumo: projetivo anual + mensal ----
                st.subheader("Projetivo da carteira (DY atual)")
                col_anual, col_mensal = st.columns(2)
                with col_anual:
                    st.metric(f"Projetivo {ano_atual} (anual)", f"R$ {total_proj:,.2f}".replace(",", " ") if total_proj else "—")
                with col_mensal:
                    st.metric("Projetivo mensal (média)", f"R$ {proj_mensal:,.2f}".replace(",", " ") if proj_mensal else "—")
                if total_proj and total_proj > 0:
                    total_inv = df_proj["valor (R$)"].sum()
                    if total_inv and total_inv > 0:
                        st.caption(f"Yield médio ponderado da carteira: {(total_proj / total_inv) * 100:.2f}%. Base: Yahoo Finance.")

                # ---- Detalhe por ativo (expansível ou em tabela compacta) ----
                with st.expander("Projeção por ativo (valor × DY)"):
                    df_proj_display = df_proj.copy()
                    df_proj_display["valor (R$)"] = df_proj_display["valor (R$)"].apply(lambda x: f"{x:,.2f}" if pd.notna(x) else "—")
                    df_proj_display["projeção anual (R$)"] = df_proj_display["projeção anual (R$)"].apply(
                        lambda x: f"{x:,.2f}" if pd.notna(x) and x else "—"
                    )
                    df_proj_display["projeção mensal (R$)"] = df_proj_display["projeção mensal (R$)"].apply(
                        lambda x: f"{x:,.2f}" if pd.notna(x) and x else "—"
                    )
                    st.dataframe(df_proj_display, use_container_width=True, hide_index=True)

                # ---- Calendário: próximos 12 meses (baseado no padrão do último ano) ----
                st.subheader("Calendário de dividendos (próximos 12 meses)")
                st.caption("Estimativa com base no padrão de pagamentos do último ano (Yahoo Finance). Valores = dividendos × suas cotas.")
                hoje = date.today()
                calendario_rows = []
                media_por_ticker_mes = {}
                for t in tickers_div:
                    hist = histories_cache.get(t)
                    if hist is not None and not hist.empty:
                        ser = pd.Series(hist) if not isinstance(hist, pd.Series) else hist.copy()
                        if hasattr(ser.index, "tz") and ser.index.tz is not None:
                            ser.index = ser.index.tz_localize(None)
                        cutoff = pd.Timestamp(hoje.replace(year=hoje.year - 1))
                        ser = ser[ser.index >= cutoff]
                        for mes in range(1, 13):
                            key = (t, mes)
                            media_por_ticker_mes[key] = ser[ser.index.month == mes].sum()
                for i in range(12):
                    total_meses = (hoje.year * 12 + hoje.month - 1) + i
                    y = total_meses // 12
                    m = (total_meses % 12) + 1
                    try:
                        d = date(y, m, 1)
                    except ValueError:
                        break
                    total_est = 0.0
                    ativos_que_pagam = []
                    for t in tickers_div:
                        v = media_por_ticker_mes.get((t, m), 0) * int(shares_by_ticker.get(t, 0))
                        if v > 0:
                            total_est += v
                            ativos_que_pagam.append(t)
                    calendario_rows.append({
                        "mês/ano": d.strftime("%m/%Y"),
                        "valor est. (R$)": round(total_est, 2),
                        "ativos": ", ".join(sorted(ativos_que_pagam)) if ativos_que_pagam else "—",
                    })
                if calendario_rows:
                    df_cal = pd.DataFrame(calendario_rows)
                    df_cal["valor est. (R$)"] = df_cal["valor est. (R$)"].apply(lambda x: f"{x:,.2f}")
                    st.dataframe(df_cal, use_container_width=True, hide_index=True)
                else:
                    st.info("Não há histórico suficiente para estimar os próximos 12 meses.")

                # ---- Histórico por DATA de pagamento (agrupado) ----
                st.subheader("Histórico por data de pagamento")
                st.caption("Pagamentos agrupados por data (valor = dividendos × cotas da carteira). Ativos que pagaram em cada dia.")
                anos_disponiveis = [ano_atual] + list(range(ano_atual - 1, ano_atual - 6, -1))
                meses_opcoes = ["Todos", "01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12"]
                col_ano, col_mes = st.columns(2)
                with col_ano:
                    ano_filtro = st.selectbox("Filtrar por ano", ["Todos"] + [str(a) for a in anos_disponiveis], key="div_ano_filtro")
                with col_mes:
                    mes_filtro = st.selectbox("Filtrar por mês", meses_opcoes, key="div_mes_filtro", help="Mês (01–12). Combinado com o ano.")
                listas_hist = []
                for t in tickers_div:
                    hist = histories_cache.get(t)
                    if hist is not None and not hist.empty:
                        cotas = int(shares_by_ticker.get(t, 0))
                        for dt, val in hist.items():
                            valor_total = float(val) * cotas
                            listas_hist.append({"data": pd.Timestamp(dt).normalize(), "ticker": t, "valor": valor_total})
                if listas_hist:
                    df_todos = pd.DataFrame(listas_hist)
                    df_todos["ano"] = df_todos["data"].dt.year.astype(str)
                    df_todos["mes"] = df_todos["data"].dt.month.apply(lambda x: f"{x:02d}")
                    if ano_filtro != "Todos":
                        df_todos = df_todos[df_todos["ano"] == ano_filtro]
                    if mes_filtro != "Todos":
                        df_todos = df_todos[df_todos["mes"] == mes_filtro]
                    if not df_todos.empty:
                        df_todos = df_todos.sort_values("data", ascending=False)
                        agrupado = df_todos.groupby("data", as_index=False).agg(
                            total=("valor", "sum"),
                            ativos=("ticker", lambda s: ", ".join(sorted(s.unique()))),
                        )
                        agrupado["data_fmt"] = agrupado["data"].dt.strftime("%d/%m/%Y")
                        df_hist_display = agrupado[["data_fmt", "ativos", "total"]].rename(
                            columns={"data_fmt": "data", "ativos": "ativos que pagaram", "total": "total (R$)"}
                        )
                        df_hist_display["total (R$)"] = df_hist_display["total (R$)"].apply(lambda x: f"{x:,.2f}")
                        st.dataframe(df_hist_display.head(60), use_container_width=True, hide_index=True)
                    else:
                        filtro_msg = ano_filtro if ano_filtro != "Todos" else ""
                        if mes_filtro != "Todos":
                            filtro_msg = f"{filtro_msg}/{mes_filtro}" if filtro_msg else f"mês {mes_filtro}"
                        st.info(f"Nenhum pagamento em {filtro_msg or 'período selecionado'}.")
                else:
                    st.info("Nenhum histórico de dividendos disponível para os ativos da carteira (Yahoo Finance).")
            except Exception as e:
                st.error(f"Erro ao buscar dividendos: {e}")
        else:
            st.info("Adicione ativos à carteira para ver dividendos.")
    else:
        st.info("Selecione uma carteira com ativos para ver dividendos.")


# ----- Tab: Recomendação de aporte -----
with tab_recomendacao:
    section_title(
        "Recomendação de aporte",
        "Informe o valor que pretende aportar e veja como distribuir entre os ativos da carteira para se aproximar dos pesos alvo.",
    )
    st.caption("Com base na carteira real e nos pesos alvo, a recomendação prioriza ativos que estão mais abaixo do peso desejado.")
    df_real = get_real_portfolio_df()
    if df_real is not None and not df_real.empty and "risk_level" in df_real.columns:
        baixos = df_real.loc[
            df_real["risk_level"].astype(str).str.strip().str.lower().eq("alto"), "ticker"
        ].astype(str).tolist()
        if baixos:
            st.caption("Fora do aporte automático (risco Alto): " + ", ".join(baixos) + ".")
    if df_real is None or df_real.empty:
        st.info("Carregue e salve a carteira no banco (ou selecione uma carteira com ativos) para usar a recomendação de aporte.")
    else:
        col_valor, col_round = st.columns([2, 1])
        with col_valor:
            valor_aporte = st.number_input(
                "Valor do aporte (R$)",
                min_value=0.0,
                value=5000.0,
                step=500.0,
                key="rec_aporte_valor",
                help="Quanto você pretende investir neste aporte. A recomendação distribui esse valor entre os ativos conforme o peso alvo.",
            )
        with col_round:
            round_quotes_rec = st.checkbox(
                "Arredondar cotas (múltiplos de 5)",
                value=True,
                key="rec_round_quotes",
                help="Se ativo, as cotas sugeridas são múltiplas de 5 (ex.: 10, 15, 20).",
            )

        if st.button("Calcular recomendação", key="btn_rec_aporte"):
            with st.spinner("Atualizando cotações e calculando..."):
                refresh_portfolio_prices(force=True)
                df = get_real_portfolio_df()
            if df is None or df.empty:
                st.error("Carteira não disponível.")
            else:
                try:
                    snapshots, resumo = run_simulation(df, float(valor_aporte), 1, round_quotes_rec)
                    if not snapshots:
                        st.warning("Nenhum resultado gerado.")
                    else:
                        df_mes = snapshots["Mes_1"]
                        df_rec = df_mes[["ticker", "buy_shares", "value_to_invest", "weight_before_pct", "target_weight_pct", "weight_after_pct"]].copy()
                        df_rec = df_rec[~(df_rec["ticker"].astype(str).str.contains("TOTAL", na=False))]
                        df_rec = df_rec[df_rec["buy_shares"] > 0].sort_values("value_to_invest", ascending=False)
                        total_rec = float(df_rec["value_to_invest"].sum())
                        st.session_state["_rec_aporte_df"] = df_rec
                        st.session_state["_rec_aporte_total"] = total_rec
                        st.session_state["_rec_aporte_valor"] = float(valor_aporte)
                        st.rerun()
                except Exception as e:
                    st.error(str(e))

        # Exibir última recomendação (persistida na sessão)
        df_rec = st.session_state.get("_rec_aporte_df")
        if df_rec is not None and not df_rec.empty:
            total_rec = st.session_state.get("_rec_aporte_total", 0)
            valor_exib = st.session_state.get("_rec_aporte_valor", 0)
            st.divider()
            st.success(f"Recomendação para aporte de **R$ {valor_exib:,.2f}**. Total alocado: **R$ {total_rec:,.2f}**.")
            st.dataframe(
                df_rec.rename(columns={
                    "ticker": "Ticker",
                    "buy_shares": "Cotas a comprar",
                    "value_to_invest": "Valor (R$)",
                    "weight_before_pct": "Peso antes (%)",
                    "target_weight_pct": "Peso alvo (%)",
                    "weight_after_pct": "Peso após (%)",
                }),
                use_container_width=True,
                hide_index=True,
            )
            fig_rec = px.bar(
                df_rec, x="ticker", y="value_to_invest",
                title="Valor recomendado por ativo",
                labels={"ticker": "Ticker", "value_to_invest": "Valor (R$)"},
            )
            fig_rec.update_traces(hovertemplate="Ticker: %{x}<br>Valor: R$ %{y:,.2f}")
            st.plotly_chart(fig_rec, use_container_width=True)
            _rec_host = (st.session_state.get("ollama_host") or default_host()).strip()
            _rec_error, _rec_installed = cached_ollama_models(_rec_host)
            if _rec_error is None and chat_models(_rec_installed):
                if st.button("Comentar com o assistente", key="rec_comentar_assistente"):
                    st.session_state.ollama_pending = PROMPT_REC
                    st.rerun()


def _ollama_model_label(name: str, models: list[dict]) -> str:
    for model in models:
        if model.get("name") == name and model.get("size"):
            return f"{name} ({model['size'] / (1024 ** 3):.1f} GB)"
    return name


def _stream_ollama_reply(
    host: str,
    model: str,
    history: list[dict],
    think: bool,
    portfolio_df,
    aporte_mensal: float,
    numero_meses: int,
    query: str,
    use_news: bool,
) -> str:
    """Mostra a resposta em streaming e devolve o texto final."""
    pid = get_current_portfolio_id()
    goal_value, goal_date = (None, None)
    if pid is not None:
        goal_value, goal_date = get_goal(pid, DB_PATH)
    buys = None
    last_month = None
    snapshots = st.session_state.snapshots or {}
    if snapshots:
        last_month = max(snapshots.keys(), key=lambda x: int(str(x).split("_")[1]))
        month_df = snapshots[last_month]
        if "buy_shares" in month_df.columns:
            buys = month_df.loc[month_df["buy_shares"] > 0, ["ticker", "buy_shares", "value_to_invest"]].copy()
            buys = buys[~buys["ticker"].astype(str).str.contains("TOTAL", na=False)]
    snippets: list[dict] = []
    research_notes = ""
    with st.chat_message("assistant"):
        status = st.status("Preparando a leitura…", expanded=False)
        if use_news:
            tickers = _portfolio_tickers(portfolio_df)
            status.update(label="Atualizando notícias da carteira…", state="running")
            try:
                refresh_news(tickers)
                error, installed = cached_ollama_models(host)
                embed_name = None if error else embedding_model(installed)
                if embed_name:
                    status.update(label="Indexando notícias…", state="running")
                    embed_missing(host, embed_name)
                snippets = retrieve(query, tickers, host=host, embed_model=embed_name)
                research_notes = format_snippets(snippets)
            except Exception:
                snippets = []
                research_notes = format_snippets([])
        context = build_portfolio_context(
            portfolio_df,
            recommendation=st.session_state.get("_rec_aporte_df"),
            recommendation_budget=st.session_state.get("_rec_aporte_valor"),
            recommendation_total=st.session_state.get("_rec_aporte_total"),
            simulation_summary=st.session_state.resumo_mensal,
            simulation_last_month=last_month,
            simulation_buys=buys,
            goal_value=goal_value,
            goal_date=goal_date,
            aporte_mensal=aporte_mensal,
            numero_meses=numero_meses,
            research_notes=research_notes or None,
        )
        messages = build_messages(history, context)
        thinking_parts: list[str] = []
        answer_parts: list[str] = []
        status.update(label="Consultando o Ollama…", state="running")
        think_slot = st.empty()
        answer_slot = st.empty()
        try:
            for kind, piece in iter_chat(host, model, messages, think=think):
                if kind == "thinking":
                    thinking_parts.append(piece)
                    status.update(label="Raciocinando…", state="running")
                    with think_slot.container():
                        with st.expander("Raciocínio", expanded=False):
                            st.markdown("".join(thinking_parts))
                else:
                    answer_parts.append(piece)
                    status.update(label=f"Respondendo com {model}…", state="running")
                    answer_slot.markdown("".join(answer_parts))
            text = "".join(answer_parts).strip()
            if not text:
                text = "O modelo não devolveu texto."
            sources = format_sources_markdown(snippets)
            if sources:
                text = text + "\n" + sources
            if not answer_parts and not sources:
                answer_slot.warning(text)
            else:
                answer_slot.markdown(text)
            status.update(label="Resposta pronta", state="complete", expanded=False)
            return text
        except OllamaError as exc:
            status.update(label="Falha ao consultar o Ollama", state="error")
            partial = "".join(answer_parts).strip()
            text = f"{partial}\n\nInterrompido: {exc}".strip() if partial else f"Não consegui consultar o Ollama. {exc}"
            sources = format_sources_markdown(snippets)
            if sources:
                text = text + "\n" + sources
            answer_slot.markdown(text)
            return text


# ----- Tab: Assistente (Ollama local) -----
with tab_assistente:
    section_title(
        "Assistente",
        "Comentários sobre a carteira usando um modelo do Ollama na sua máquina.",
    )
    st.caption(
        "Os números da carteira ficam neste computador. Com o Ollama aberto, o modelo comenta pesos, desvios, "
        "recomendação e simulação. Notícias, se ligadas, vêm do Google Notícias e do Yahoo e ficam no banco local. "
        "A leitura não é recomendação de investimento."
    )

    with st.expander("Conexão", expanded=False):
        st.text_input(
            "Host do Ollama",
            key="ollama_host",
            help="Padrão: http://127.0.0.1:11434. Também vale a variável de ambiente OLLAMA_HOST.",
        )
        st.checkbox(
            "Mostrar raciocínio do modelo",
            key="ollama_think",
            help="Mais lento. Útil em modelos como qwen3, que separam o raciocínio da resposta.",
        )
        st.checkbox(
            "Incluir notícias da carteira",
            key="ollama_use_news",
            help="Busca no Yahoo e no cache local. Sem modelo de embedding, usa ticker e as palavras da pergunta.",
        )
        if st.button("Atualizar lista de modelos", key="ollama_refresh"):
            cached_ollama_models.clear()
            st.rerun()

    ollama_host = (st.session_state.get("ollama_host") or default_host()).strip()
    ollama_error, ollama_installed = cached_ollama_models(ollama_host)
    ollama_chat = chat_models(ollama_installed)
    ollama_names = [m["name"] for m in ollama_chat]
    ready = ollama_error is None and bool(ollama_names)

    if ollama_error:
        st.error(ollama_error)
    elif not ollama_names:
        st.warning("Ollama respondeu, mas não há modelo de chat instalado. Modelos só de embedding ficam de fora.")
    else:
        if st.session_state.get("ollama_model") not in ollama_names:
            st.session_state.ollama_model = default_model(ollama_chat)
        # index 0 só entra se a sessão ainda não tiver modelo; o valor real vem de ollama_model.
        st.selectbox(
            "Modelo",
            ollama_names,
            index=0,
            key="ollama_model",
            format_func=lambda name: _ollama_model_label(name, ollama_chat),
            help="qwen3:14b é o padrão para comentário da carteira em português. Modelos coder continuam disponíveis.",
        )

    df_assistente = get_real_display_df()
    has_portfolio = df_assistente is not None and not df_assistente.empty
    has_rec = st.session_state.get("_rec_aporte_df") is not None and not st.session_state.get("_rec_aporte_df").empty
    has_sim = bool(st.session_state.snapshots) and st.session_state.resumo_mensal is not None
    if not has_portfolio:
        st.info("Carteira vazia. O assistente responde, mas não tem números para analisar até você carregar ativos.")

    news_tickers = _portfolio_tickers(df_assistente)
    with st.expander("Notícias em cache", expanded=False):
        st.caption("Manchetes do Google Notícias e do Yahoo, guardadas no banco local. O modelo só as usa com o Ollama aberto e a opção ligada.")
        if st.button("Atualizar notícias", key="news_refresh", disabled=not news_tickers):
            with st.spinner("Buscando notícias no Yahoo…"):
                inserted = refresh_news(news_tickers, force=True)
                indexed = 0
                if ready:
                    embed_name = embedding_model(ollama_installed)
                    if embed_name:
                        indexed = embed_missing(ollama_host, embed_name)
            st.success(f"{inserted} manchetes atualizadas no cache." + (f" {indexed} trechos indexados." if indexed else ""))
        recent = list_recent(news_tickers)
        if recent:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "ticker": item["ticker"],
                            "data": (item["published_at"] or "")[:10],
                            "título": item["title"],
                            "fonte": item["publisher"],
                        }
                        for item in recent
                    ]
                ),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("Nenhuma notícia em cache. Atualizar notícias funciona mesmo com o Ollama fechado.")

    c1, c2, c3, c4 = st.columns(4)
    if c1.button("Saúde da carteira", disabled=not ready or not has_portfolio, key="ollama_q_saude"):
        st.session_state.ollama_pending = PROMPT_SAUDE
        st.rerun()
    if c2.button("Maiores desvios", disabled=not ready or not has_portfolio, key="ollama_q_desvios"):
        st.session_state.ollama_pending = PROMPT_DESVIOS
        st.rerun()
    if c3.button("Comentar recomendação", disabled=not ready or not has_rec, key="ollama_q_rec"):
        st.session_state.ollama_pending = PROMPT_REC
        st.rerun()
    if c4.button("Comentar simulação", disabled=not ready or not has_sim, key="ollama_q_sim"):
        st.session_state.ollama_pending = PROMPT_SIM
        st.rerun()

    with st.form("ollama_ask", clear_on_submit=True):
        draft = st.text_input(
            "Pergunta",
            placeholder="Ex.: qual setor está mais abaixo do alvo?",
            disabled=not ready,
        )
        submitted = st.form_submit_button("Enviar", disabled=not ready)
    if submitted:
        text = (draft or "").strip()
        if not text:
            st.warning("Escreva uma pergunta.")
        else:
            st.session_state.ollama_pending = text
            st.rerun()
    if st.button("Limpar conversa", key="ollama_clear"):
        st.session_state.ollama_messages = []
        st.session_state.pop("ollama_pending", None)
        st.rerun()

    pending = st.session_state.get("ollama_pending")
    if pending and ready:
        st.session_state.pop("ollama_pending", None)
    elif pending and not ready:
        st.warning("Ollama indisponível. A pergunta fica guardada até ele voltar.")
    for message in st.session_state.ollama_messages:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])

    if pending and ready:
        st.session_state.ollama_messages.append({"role": "user", "content": pending})
        with st.chat_message("user"):
            st.markdown(pending)
        answer = _stream_ollama_reply(
            host=ollama_host,
            model=st.session_state.ollama_model,
            history=st.session_state.ollama_messages,
            think=bool(st.session_state.get("ollama_think")),
            portfolio_df=df_assistente,
            aporte_mensal=aporte_mensal,
            numero_meses=int(numero_meses),
            query=pending,
            use_news=bool(st.session_state.get("ollama_use_news")),
        )
        if answer:
            st.session_state.ollama_messages.append({"role": "assistant", "content": answer})
        if len(st.session_state.ollama_messages) > 16:
            st.session_state.ollama_messages = st.session_state.ollama_messages[-16:]
