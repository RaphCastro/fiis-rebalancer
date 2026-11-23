export type User = { id: number; name: string };
export type Portfolio = { id: number; name: string };

export type Position = {
  ticker: string;
  sector: string;
  risk_level: string;
  price: number;
  average_price: number;
  shares: number;
  current_value: number;
  weight_pct: number;
  target_weight_pct: number;
  delta_pct: number;
  low_priority: boolean;
};

export type PositionsView = {
  positions: Position[];
  total: number;
  count: number;
  desvio: number;
  hhi: number;
  top3_pct: number;
  sectors: { sector: string; value: number; weight_pct: number; target_pct: number; gap_pct: number }[];
  risks: { risk: string; value: number }[];
  low_priority: string[];
  sector_hint: { sector: string; gap_pct: number; balanced: boolean } | null;
};

export type BuyLine = {
  ticker: string;
  shares: number;
  price: number;
  value: number;
  weight_before_pct?: number;
  target_weight_pct?: number;
  weight_after_pct?: number;
};

export type Recommendation = {
  amount: number;
  total: number;
  lines: BuyLine[];
  excluded: string[];
};

export type PendingAction = {
  id: string;
  kind: "suggestion" | "register";
  summary: string;
  payload: Recommendation & {
    ticker?: string;
    shares?: number;
    price?: number;
    value?: number;
    is_new?: boolean;
    low_priority?: boolean;
    lines?: BuyLine[];
    excluded?: string[];
  };
  status: string;
};

export type ChatMessage = { role: "user" | "assistant"; content: string; created_at?: string };

export type NewsItem = { ticker: string; title: string; url: string; publisher: string; published_at: string };

export type Simulation = {
  amount: number;
  month_count: number;
  summary: { month: string; total_invested: number }[];
  months: {
    month: string;
    total_invested: number;
    buys: { ticker: string; buy_shares: number; value_to_invest: number; price: number }[];
  }[];
};

export type Evolution = {
  points: { date: string; market: number; contributed: number; gain: number }[];
  ifix: { date: string; value: number | null }[];
  summary: { market: number; contributed: number; gain: number; gain_pct: number } | null;
  note: string | null;
};

export type Dividends = {
  annual: number;
  monthly: number;
  yield_pct: number;
  rows: { ticker: string; shares: number; value: number; yield_pct: number | null; annual: number; monthly: number }[];
  calendar: { month: string; value: number; tickers: string[] }[];
  history: { date: string; ticker: string; total: number }[];
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = body.detail || detail;
    } catch {
      detail = (await res.text()) || detail;
    }
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  if (res.status === 204) return undefined as T;
  const type = res.headers.get("content-type") || "";
  if (!type.includes("json")) return (await res.text()) as T;
  return res.json();
}

function json(body: unknown): RequestInit {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

export const api = {
  health: () => request<{ ok: boolean }>("/backend/health"),
  ollama: () => request<{ ok: boolean; model: string | null; error: string | null }>("/backend/ollama"),
  users: () => request<User[]>("/backend/users"),
  createUser: (name: string) => request<User>("/backend/users", json({ name })),
  portfolios: (userId: number) => request<Portfolio[]>(`/backend/users/${userId}/portfolios`),
  createPortfolio: (userId: number, name: string) =>
    request<Portfolio>(`/backend/users/${userId}/portfolios`, json({ name })),
  positions: (id: number) => request<PositionsView>(`/backend/portfolios/${id}/positions`),
  refreshPrices: (id: number) => request<{ updated: number; failed: string[] }>(`/backend/portfolios/${id}/prices/refresh`, { method: "POST" }),
  quote: (ticker: string) => request<{ ticker: string; price: number | null }>(`/backend/quotes/${ticker}`),
  recommend: (id: number, amount: number, round_quotes: boolean) =>
    request<Recommendation>(`/backend/portfolios/${id}/recommendation`, json({ amount, round_quotes })),
  simulate: (id: number, amount: number, months: number, round_quotes: boolean) =>
    request<Simulation>(`/backend/portfolios/${id}/simulation`, json({ amount, months, round_quotes })),
  aportes: (id: number) => request<{ date: string; ticker: string; shares: number; price: number; value: number }[]>(`/backend/portfolios/${id}/aportes`),
  registerExisting: (id: number, body: { ticker: string; shares: number; price: number }) =>
    request<PositionsView>(`/backend/portfolios/${id}/aportes`, json(body)),
  registerNew: (id: number, body: { ticker: string; shares: number; price: number; sector: string; risk_level: string; target_weight_pct: number }) =>
    request<PositionsView>(`/backend/portfolios/${id}/assets`, json(body)),
  evolution: (id: number) => request<Evolution>(`/backend/portfolios/${id}/evolution`),
  goal: (id: number) => request<{ target_value: number | null; target_date: string | null; hint: { months: number; suggested_monthly: number; current: number } | null }>(`/backend/portfolios/${id}/goal`),
  saveGoal: (id: number, target_value: number, target_date: string) =>
    request(`/backend/portfolios/${id}/goal`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ target_value, target_date }) }),
  dividends: (id: number) => request<Dividends>(`/backend/portfolios/${id}/dividends`),
  news: (id: number) => request<NewsItem[]>(`/backend/portfolios/${id}/news`),
  refreshNews: (id: number) => request<{ inserted: number; indexed: number; items: NewsItem[] }>(`/backend/portfolios/${id}/news/refresh`, { method: "POST" }),
  assistant: (id: number) => request<{ messages: ChatMessage[]; actions: PendingAction[] }>(`/backend/portfolios/${id}/assistant`),
  clearAssistant: (id: number) => request(`/backend/portfolios/${id}/assistant`, { method: "DELETE" }),
  suggestAction: (id: number, amount: number, round_quotes: boolean) =>
    request<PendingAction>(`/backend/portfolios/${id}/actions/suggestion`, json({ amount, round_quotes })),
  approve: (id: number, actionId: string) =>
    request<{ positions: PositionsView }>(`/backend/portfolios/${id}/actions/${actionId}/approve`, { method: "POST" }),
  reject: (id: number, actionId: string) =>
    request(`/backend/portfolios/${id}/actions/${actionId}/reject`, { method: "POST" }),
  importFile: async (id: number, file: File) => {
    const data = new FormData();
    data.append("file", file);
    return request<PositionsView>(`/backend/portfolios/${id}/import`, { method: "POST", body: data });
  },
};

export async function streamChat(
  body: { portfolio_id: number; message: string; use_news: boolean },
  onEvent: (event: { type: string; text?: string; action?: PendingAction }) => void,
) {
  const res = await fetch("/backend/assistant/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) throw new Error(await res.text());
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    for (const line of lines) {
      if (line.trim()) onEvent(JSON.parse(line));
    }
  }
}

export function brl(value: number | null | undefined) {
  if (value == null || Number.isNaN(value)) return "—";
  return value.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
}

export function num(value: number | null | undefined, digits = 2) {
  if (value == null || Number.isNaN(value)) return "—";
  return value.toLocaleString("pt-BR", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
