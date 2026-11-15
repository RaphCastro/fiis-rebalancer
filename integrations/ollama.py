"""
Cliente do Ollama local (API HTTP em /api/tags e /api/chat).

Não envia dados para fora da máquina: o host padrão é 127.0.0.1:11434.
Override com a variável de ambiente OLLAMA_HOST (com ou sem esquema).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Iterator

import pandas as pd


DEFAULT_HOST = "http://127.0.0.1:11434"
EMBED_MODEL = "nomic-embed-text"
# Preferência para comentário de carteira em português. Modelos de código ficam por último.
_PREFERRED_MODELS = ("qwen3:14b", "qwen3:8b", "llama3.1", "llama3.2", "mistral")

SYSTEM_PROMPT = """Você é o assistente do rebalanceador de carteira de FIIs.
Responda em português, de forma direta e concreta.

Regras:
- Use somente os números e fatos do contexto. Se um dado não estiver no contexto, diga que não está disponível.
- O aplicativo nunca vende cotas. Fale apenas de compras e de como direcionar aportes futuros.
- Não invente cotações, dividendos, notícias, vacância, gestores ou características dos fundos.
- Notícia só pode ser citada se estiver na seção "Notícias recuperadas", com a data. Notícia não altera a lista de compras do motor.
- Isto é uma leitura dos números da carteira, não uma recomendação de investimento personalizada.
- Quando houver desvio de peso, diga quem está abaixo e quem está acima do alvo e o que o próximo aporte deveria priorizar.
- Seja conciso: parágrafos curtos ou uma lista.
"""


class OllamaError(Exception):
    """Falha de conexão ou resposta da API local do Ollama."""


def default_host() -> str:
    return normalize_host(os.environ.get("OLLAMA_HOST") or DEFAULT_HOST)


def normalize_host(host: str | None) -> str:
    value = (host or "").strip().rstrip("/")
    if not value:
        value = DEFAULT_HOST
    if not value.startswith(("http://", "https://")):
        value = "http://" + value
    return value


def list_models(host: str | None = None, timeout: float = 2.0) -> list[dict]:
    """Lista modelos instalados. Cada item tem name, size e capabilities."""
    base = normalize_host(host or default_host())
    payload = _request_json(f"{base}/api/tags", method="GET", timeout=timeout)
    models = []
    for item in payload.get("models") or []:
        name = item.get("name") or item.get("model")
        if not name:
            continue
        models.append(
            {
                "name": name,
                "size": int(item.get("size") or 0),
                "capabilities": list(item.get("capabilities") or []),
            }
        )
    return models


def chat_models(models: list[dict]) -> list[dict]:
    """Remove modelos só de embedding (não servem para o chat)."""
    usable = []
    for model in models:
        caps = set(model.get("capabilities") or [])
        name = str(model.get("name") or "")
        if caps and "completion" not in caps:
            continue
        if not caps and "embed" in name.lower():
            continue
        usable.append(model)
    return usable


def default_model(models: list[dict]) -> str | None:
    """Escolhe um modelo de chat geral. Evita coder/devstral quando há alternativa."""
    names = [m["name"] for m in chat_models(models)]
    if not names:
        return None
    for preferred in _PREFERRED_MODELS:
        for name in names:
            if name == preferred or name.startswith(preferred + ":"):
                return name
    for name in names:
        lowered = name.lower()
        if "coder" not in lowered and "devstral" not in lowered:
            return name
    return names[0]


def embedding_model(models: list[dict]) -> str | None:
    """Prefere nomic-embed-text. Devolve None se não houver modelo de embedding."""
    names = []
    for model in models:
        caps = set(model.get("capabilities") or [])
        name = str(model.get("name") or "")
        if "embedding" in caps or "embed" in name.lower():
            names.append(name)
    for name in names:
        if name == EMBED_MODEL or name.startswith(EMBED_MODEL + ":"):
            return name
    return names[0] if names else None


def embed_texts(
    host: str,
    texts: list[str],
    model: str,
    *,
    timeout: float = 60,
) -> list[list[float]] | None:
    """Gera embeddings locais. None se o Ollama não responder — o app segue sem busca semântica."""
    if not texts:
        return []
    base = normalize_host(host)
    payload = json.dumps({"model": model, "input": texts}).encode("utf-8")
    request = urllib.request.Request(
        f"{base}/api/embed",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    vectors = body.get("embeddings")
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        single = body.get("embedding")
        if isinstance(single, list) and len(texts) == 1:
            return [single]
        return None
    return vectors


def build_messages(history: list[dict], context: str) -> list[dict]:
    """Monta o payload: instrução + contexto atual + histórico user/assistant."""
    system = SYSTEM_PROMPT.strip() + "\n\n" + (context or "").strip()
    messages = [{"role": "system", "content": system}]
    for item in history:
        role = item.get("role")
        content = (item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    return messages


def iter_chat(
    host: str,
    model: str,
    messages: list[dict],
    *,
    think: bool = False,
    temperature: float = 0.3,
    num_predict: int = 900,
    timeout: float = 300,
) -> Iterator[tuple[str, str]]:
    """
    Gera pares ('thinking'|'content', trecho) a partir do stream NDJSON do /api/chat.
    """
    base = normalize_host(host)
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "think": bool(think),
        "options": {"temperature": temperature, "num_predict": num_predict},
    }
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{base}/api/chat",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise OllamaError(_http_message(exc.code, body, model)) from exc
    except urllib.error.URLError as exc:
        raise OllamaError(
            f"Não foi possível conectar ao Ollama em {base}. Confira se o aplicativo está aberto."
        ) from exc
    except TimeoutError as exc:
        raise OllamaError("O Ollama demorou demais para começar a responder.") from exc

    with response:
        for raw in response:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            for kind, piece in parse_chat_line(line):
                yield kind, piece


def parse_chat_line(line: str) -> list[tuple[str, str]]:
    """Interpreta uma linha do stream. Levanta OllamaError se a API devolver error."""
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return []
    if not isinstance(obj, dict):
        return []
    if obj.get("error"):
        raise OllamaError(str(obj["error"]))
    message = obj.get("message") or {}
    pieces: list[tuple[str, str]] = []
    thinking = message.get("thinking") or ""
    content = message.get("content") or ""
    if thinking:
        pieces.append(("thinking", thinking))
    if content:
        pieces.append(("content", content))
    return pieces


def build_portfolio_context(
    df: pd.DataFrame | None,
    *,
    recommendation: pd.DataFrame | None = None,
    recommendation_budget: float | None = None,
    recommendation_total: float | None = None,
    simulation_summary: pd.DataFrame | None = None,
    simulation_last_month: str | None = None,
    simulation_buys: pd.DataFrame | None = None,
    goal_value: float | None = None,
    goal_date: str | None = None,
    aporte_mensal: float | None = None,
    numero_meses: int | None = None,
    research_notes: str | None = None,
) -> str:
    """Texto com os números que o modelo pode citar. Sem isso, o modelo não deve inventar."""
    lines = [
        "Contexto da carteira selecionada. Valores em reais; ponto é o separador decimal.",
    ]
    if aporte_mensal is not None and numero_meses is not None:
        lines.append(
            f"Simulação configurada na barra lateral: aporte de R$ {aporte_mensal:.2f} "
            f"por {int(numero_meses)} mês(es)."
        )

    work = _positions(df)
    if work is None:
        lines.append("Carteira vazia: não há ativos carregados.")
    else:
        total = float(work["current_value"].sum())
        weights = work["current_value"] / total if total else 0
        hhi = float((weights ** 2).sum()) if total else 0.0
        desvio = float((work["weight_before_pct"] - work["target_weight_pct"]).abs().mean())
        setores_preenchidos = work["sector"].fillna("").astype(str).str.strip()
        n_setores = int(setores_preenchidos[setores_preenchidos.ne("")].nunique())
        lines.append(
            f"Total investido: R$ {total:.2f}. Ativos: {len(work)}. "
            f"HHI: {hhi:.4f} ({_hhi_label(hhi)}). "
            f"Desvio médio absoluto do alvo: {desvio:.2f} p.p. ({_desvio_label(desvio)}). "
            f"Setores distintos: {n_setores}."
        )
        if work["risk_level"].astype(str).str.strip().str.lower().eq("alto").any():
            lines.append(
                "Ativos com risco Alto são baixa prioridade e não recebem o aporte automático."
            )
        lines.append(
            "Ativos (mais abaixo do alvo primeiro): ticker | setor | risco | cotas | preço | "
            "preço médio | valor | peso atual % | peso alvo % | desvio p.p."
        )
        ordered = work.sort_values("delta_pp", ascending=True)
        for _, row in ordered.iterrows():
            lines.append(
                " | ".join(
                    [
                        str(row["ticker"]),
                        _text(row.get("sector")),
                        _text(row.get("risk_level")),
                        str(int(row["shares"])),
                        f"{float(row['price']):.2f}",
                        f"{float(row['average_price']):.2f}",
                        f"{float(row['current_value']):.2f}",
                        f"{float(row['weight_before_pct']):.2f}",
                        f"{float(row['target_weight_pct']):.2f}",
                        f"{float(row['delta_pp']):.2f}",
                    ]
                )
            )
        labels = work["sector"].fillna("").astype(str).str.strip().replace("", "Sem setor")
        if labels.ne("Sem setor").any():
            lines.append("Setores: setor | valor | peso atual % | soma dos alvos % | desvio p.p.")
            sector = (
                work.assign(_setor=labels)
                .groupby("_setor", as_index=False)
                .agg(valor=("current_value", "sum"), alvo=("target_weight_pct", "sum"))
            )
            sector_total = float(sector["valor"].sum()) or 1.0
            sector["peso"] = sector["valor"] / sector_total * 100
            sector["desvio"] = sector["peso"] - sector["alvo"]
            for _, row in sector.sort_values("desvio").iterrows():
                lines.append(
                    f"{row['_setor']} | {row['valor']:.2f} | {row['peso']:.2f} | "
                    f"{row['alvo']:.2f} | {row['desvio']:.2f}"
                )

    if goal_value and goal_date:
        lines.append(f"Meta de patrimônio: R$ {float(goal_value):.2f} até {goal_date}.")
    else:
        lines.append("Meta de patrimônio: não definida.")

    if recommendation is not None and not recommendation.empty:
        budget = f"{recommendation_budget:.2f}" if recommendation_budget is not None else "não informado"
        allocated = f"{recommendation_total:.2f}" if recommendation_total is not None else "não informado"
        lines.append(
            f"Última recomendação de aporte (orçamento R$ {budget}, alocado R$ {allocated}). "
            "Colunas: ticker | cotas | valor | peso antes % | alvo % | peso após %."
        )
        rec = recommendation.copy()
        for _, row in rec.iterrows():
            lines.append(
                f"{row.get('ticker')} | {int(row.get('buy_shares') or 0)} | "
                f"{float(row.get('value_to_invest') or 0):.2f} | "
                f"{float(row.get('weight_before_pct') or 0):.2f} | "
                f"{float(row.get('target_weight_pct') or 0):.2f} | "
                f"{float(row.get('weight_after_pct') or 0):.2f}"
            )
    else:
        lines.append("Última recomendação de aporte: não calculada nesta sessão.")

    if simulation_summary is not None and not simulation_summary.empty:
        lines.append("Simulação já executada nesta sessão (totais por mês):")
        for _, row in simulation_summary.iterrows():
            lines.append(f"{row.get('month')}: R$ {float(row.get('total_invested') or 0):.2f}")
        if simulation_last_month and simulation_buys is not None and not simulation_buys.empty:
            lines.append(f"Compras do último mês simulado ({simulation_last_month}): ticker | cotas | valor.")
            for _, row in simulation_buys.iterrows():
                lines.append(
                    f"{row.get('ticker')} | {int(row.get('buy_shares') or 0)} | "
                    f"{float(row.get('value_to_invest') or 0):.2f}"
                )
    else:
        lines.append("Simulação: ainda não executada nesta sessão.")

    if research_notes:
        lines.append(research_notes.strip())

    return "\n".join(lines)


def _positions(df: pd.DataFrame | None) -> pd.DataFrame | None:
    if df is None or df.empty or "ticker" not in df.columns:
        return None
    work = df[~df["ticker"].astype(str).str.contains("TOTAL", na=False)].copy()
    if work.empty:
        return None
    for col in ("price", "shares", "target_weight_pct"):
        if col not in work.columns:
            return None
    work["price"] = pd.to_numeric(work["price"], errors="coerce").fillna(0.0)
    work["shares"] = pd.to_numeric(work["shares"], errors="coerce").fillna(0).astype(int)
    work["target_weight_pct"] = pd.to_numeric(work["target_weight_pct"], errors="coerce").fillna(0.0)
    if "average_price" in work.columns:
        work["average_price"] = pd.to_numeric(work["average_price"], errors="coerce").fillna(work["price"])
    else:
        work["average_price"] = work["price"]
    if "current_value" not in work.columns:
        work["current_value"] = work["price"] * work["shares"]
    else:
        work["current_value"] = pd.to_numeric(work["current_value"], errors="coerce").fillna(0.0)
    total = float(work["current_value"].sum())
    if "weight_before_pct" not in work.columns:
        work["weight_before_pct"] = (work["current_value"] / total * 100) if total else 0.0
    else:
        work["weight_before_pct"] = pd.to_numeric(work["weight_before_pct"], errors="coerce").fillna(0.0)
    work["delta_pp"] = work["weight_before_pct"] - work["target_weight_pct"]
    if "sector" not in work.columns:
        work["sector"] = ""
    if "risk_level" not in work.columns:
        work["risk_level"] = ""
    return work


def _text(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    text = str(value).strip()
    return text or "—"


def _hhi_label(hhi: float) -> str:
    if hhi >= 0.25:
        return "concentração alta"
    if hhi <= 0.15:
        return "concentração ok"
    return "concentração em atenção"


def _desvio_label(desvio: float) -> str:
    if desvio >= 5:
        return "desvio alto"
    if desvio <= 2:
        return "desvio ok"
    return "desvio em atenção"


def _request_json(url: str, method: str = "GET", timeout: float = 2.0) -> dict:
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise OllamaError(_http_message(exc.code, body, "")) from exc
    except urllib.error.URLError as exc:
        raise OllamaError(
            f"Não foi possível conectar ao Ollama em {url.split('/api')[0]}. "
            "Confira se o aplicativo está aberto."
        ) from exc
    except TimeoutError as exc:
        raise OllamaError("O Ollama não respondeu a tempo.") from exc
    except json.JSONDecodeError as exc:
        raise OllamaError("Resposta inválida do Ollama.") from exc


def _http_message(code: int, body: str, model: str) -> str:
    detail = ""
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict) and parsed.get("error"):
            detail = str(parsed["error"])
    except json.JSONDecodeError:
        detail = body.strip()[:240]
    if code == 404 and model:
        return f"Modelo '{model}' não encontrado no Ollama. {detail}".strip()
    if detail:
        return f"Ollama respondeu com erro {code}: {detail}"
    return f"Ollama respondeu com erro {code}."
