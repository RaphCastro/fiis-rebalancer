"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  api,
  brl,
  num,
  streamChat,
  type ChatMessage,
  type Dividends,
  type Evolution,
  type NewsItem,
  type PendingAction,
  type Portfolio,
  type PositionsView,
  type Recommendation,
  type Simulation,
  type User,
} from "@/lib/api";

const TABS = [
  ["inicio", "Início"],
  ["carteira", "Carteira"],
  ["recomendacao", "Recomendação"],
  ["registrar", "Registrar aporte"],
  ["simulacao", "Simulação"],
  ["patrimonio", "Patrimônio"],
  ["assistente", "Assistente"],
  ["config", "Configuração"],
] as const;

type Tab = (typeof TABS)[number][0];
const COLORS = ["#1d6b48", "#c4a15a", "#8d3a32", "#3d5a80", "#6b4c7a", "#b36a3a", "#4d7c6a"];

export function Desk() {
  const [users, setUsers] = useState<User[]>([]);
  const [portfolios, setPortfolios] = useState<Portfolio[]>([]);
  const [userId, setUserId] = useState<number | null>(null);
  const [portfolioId, setPortfolioId] = useState<number | null>(null);
  const [tab, setTab] = useState<Tab>("inicio");
  const [ollama, setOllama] = useState("Consultando o Ollama…");
  const [view, setView] = useState<PositionsView | null>(null);
  const [error, setError] = useState("");
  const [prompt, setPrompt] = useState("");
  const [stamp, setStamp] = useState(0);

  const reload = useCallback(async (id: number) => {
    setView(await api.positions(id));
  }, []);

  useEffect(() => {
    api.users().then((rows) => {
      setUsers(rows);
      if (rows[0]) setUserId(rows[0].id);
    }).catch((exc) => setError(String(exc.message || exc)));
    api.ollama().then((status) => {
      setOllama(status.ok ? `Ollama conectado · ${status.model}` : "Ollama indisponível. Carteira e aporte seguem neste computador.");
    }).catch(() => setOllama("Ollama indisponível. Carteira e aporte seguem neste computador."));
  }, []);

  useEffect(() => {
    if (userId == null) return;
    api.portfolios(userId).then((rows) => {
      setPortfolios(rows);
      setPortfolioId(rows[0]?.id ?? null);
    }).catch((exc) => setError(String(exc.message || exc)));
  }, [userId, stamp]);

  useEffect(() => {
    if (portfolioId == null) return;
    reload(portfolioId).catch((exc) => setError(String(exc.message || exc)));
  }, [portfolioId, stamp, reload]);

  function changed() {
    setStamp((value) => value + 1);
  }

  return (
    <div className="shell">
      <aside className="side">
        <h1 className="brand">Rebalanceador <span>FIIs</span></h1>
        <p>O aporte é calculado aqui. O modelo só comenta e propõe, e nada entra na carteira sem aprovação.</p>
        <label>Usuário</label>
        <select value={userId ?? ""} onChange={(event) => setUserId(Number(event.target.value))}>
          {users.map((user) => <option key={user.id} value={user.id}>{user.name}</option>)}
        </select>
        <label>Carteira</label>
        <select value={portfolioId ?? ""} onChange={(event) => setPortfolioId(Number(event.target.value))}>
          {portfolios.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
        <p style={{ marginTop: 22 }}>{ollama}</p>
      </aside>
      <main className="main">
        <nav className="tabs">
          {TABS.map(([id, label]) => (
            <button key={id} className={tab === id ? "active" : ""} onClick={() => setTab(id)}>{label}</button>
          ))}
        </nav>
        {error && <p className="warn">{error}</p>}
        {portfolioId == null || !view ? <p>Selecione uma carteira.</p> : (
          <>
            {tab === "inicio" && <Inicio view={view} onAsk={() => { setPrompt("Analise a saúde desta carteira: concentração, desvio dos pesos alvo e o que priorizar no próximo aporte. Não sugira vendas."); setTab("assistente"); }} />}
            {tab === "carteira" && <Carteira view={view} />}
            {tab === "recomendacao" && <Recomendacao portfolioId={portfolioId} onChanged={changed} onAsk={() => { setPrompt("Comente a recomendação de aporte que está no contexto. Diga se ela ataca os maiores desvios e o que ficou de fora."); setTab("assistente"); }} />}
            {tab === "registrar" && <Registrar portfolioId={portfolioId} view={view} onChanged={changed} />}
            {tab === "simulacao" && <Simulacao portfolioId={portfolioId} />}
            {tab === "patrimonio" && <Patrimonio portfolioId={portfolioId} />}
            {tab === "assistente" && <Assistente portfolioId={portfolioId} prompt={prompt} onPrompt={setPrompt} onChanged={changed} />}
            {tab === "config" && <Config userId={userId} portfolioId={portfolioId} onChanged={changed} />}
          </>
        )}
      </main>
    </div>
  );
}

function Inicio({ view, onAsk }: { view: PositionsView; onAsk: () => void }) {
  return (
    <>
      <div className="metrics">
        <div className="metric"><span>Total investido</span><strong>{brl(view.total)}</strong></div>
        <div className="metric"><span>FIIs</span><strong>{view.count}</strong></div>
        <div className="metric"><span>Desvio médio</span><strong>{num(view.desvio)}%</strong></div>
      </div>
      <div className="grid-2">
        <section className="panel">
          <h2>Setores</h2>
          <div style={{ height: 260 }}>
            <ResponsiveContainer>
              <PieChart>
                <Pie data={view.sectors} dataKey="value" nameKey="sector" innerRadius={58} outerRadius={90}>
                  {view.sectors.map((row, index) => <Cell key={row.sector} fill={COLORS[index % COLORS.length]} />)}
                </Pie>
                <Tooltip formatter={(value) => brl(Number(value))} />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </section>
        <section className="panel">
          <h2>Risco</h2>
          <div style={{ height: 260 }}>
            <ResponsiveContainer>
              <BarChart data={view.risks}>
                <CartesianGrid stroke="#e2d9cc" vertical={false} />
                <XAxis dataKey="risk" />
                <YAxis />
                <Tooltip formatter={(value) => brl(Number(value))} />
                <Bar dataKey="value" fill="#1d6b48" radius={6} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>
      </div>
      <section className="panel">
        {view.sector_hint && !view.sector_hint.balanced ? (
          <p className="ok">Priorize o setor {view.sector_hint.sector} no próximo aporte (desvio {num(view.sector_hint.gap_pct)}%).</p>
        ) : <p className="ok">Carteira equilibrada por setor no momento.</p>}
        {view.low_priority.length > 0 && <p className="note">Baixa prioridade, fora do aporte automático: {view.low_priority.join(", ")}.</p>}
        <button className="btn primary" onClick={onAsk}>Ler a carteira com o assistente</button>
      </section>
    </>
  );
}

function Carteira({ view }: { view: PositionsView }) {
  const concentration = view.hhi >= 0.25 ? "Alto" : view.hhi <= 0.15 ? "Ok" : "Atenção";
  const deviation = view.desvio >= 5 ? "Alto" : view.desvio <= 2 ? "Ok" : "Atenção";
  return (
    <section className="panel">
      <h2>Carteira</h2>
      <p>Concentração {concentration} · Desvio do alvo {deviation} · HHI {num(view.hhi, 4)} · 3 maiores {num(view.top3_pct, 1)}%</p>
      <table>
        <thead>
          <tr>
            <th>Ticker</th><th>Setor</th><th>Risco</th>
            <th className="num">Preço médio</th><th className="num">Peso</th><th className="num">Alvo</th><th className="num">Delta</th>
          </tr>
        </thead>
        <tbody>
          {view.positions.map((row) => (
            <tr key={row.ticker}>
              <td>{row.ticker} {row.low_priority && <span className="pill">Alto</span>}</td>
              <td>{row.sector}</td>
              <td>{row.risk_level || "—"}</td>
              <td className="num">{brl(row.average_price)}</td>
              <td className="num">{num(row.weight_pct)}%</td>
              <td className="num">{num(row.target_weight_pct)}%</td>
              <td className={`num ${row.delta_pct < 0 ? "neg" : "pos"}`}>{num(row.delta_pct)}%</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Recomendacao({ portfolioId, onChanged, onAsk }: { portfolioId: number; onChanged: () => void; onAsk: () => void }) {
  const [amount, setAmount] = useState(5000);
  const [roundQuotes, setRoundQuotes] = useState(true);
  const [result, setResult] = useState<Recommendation | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  async function calculate() {
    setBusy(true);
    setMessage("");
    try {
      setResult(await api.recommend(portfolioId, amount, roundQuotes));
    } catch (exc) {
      setMessage(String((exc as Error).message));
    } finally {
      setBusy(false);
    }
  }

  async function propose() {
    setBusy(true);
    try {
      const action = await api.suggestAction(portfolioId, amount, roundQuotes);
      setMessage(action.summary + " Abra o Assistente para aprovar.");
      onChanged();
    } catch (exc) {
      setMessage(String((exc as Error).message));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel">
      <h2>Recomendação de aporte</h2>
      <p className="note">Ativos de risco Alto ficam fora desta lista. O registro só acontece se você aprovar.</p>
      <div className="row">
        <label>Valor do aporte (R$)
          <input type="number" value={amount} min={1} step={500} onChange={(event) => setAmount(Number(event.target.value))} />
        </label>
        <label><input type="checkbox" checked={roundQuotes} onChange={(event) => setRoundQuotes(event.target.checked)} /> Arredondar cotas (múltiplos de 5)</label>
      </div>
      <div className="actions">
        <button className="btn primary" disabled={busy} onClick={calculate}>Calcular</button>
        <button className="btn ghost" disabled={busy} onClick={propose}>Mandar para aprovação</button>
        <button className="btn ghost" onClick={onAsk}>Comentar com o assistente</button>
      </div>
      {message && <p className="ok">{message}</p>}
      {result && (
        <>
          <p>Pedido de {brl(result.amount)}. Total alocado: {brl(result.total)}.</p>
          {result.excluded.length > 0 && <p className="note">Fora do aporte automático: {result.excluded.join(", ")}.</p>}
          <table>
            <thead><tr><th>Ticker</th><th className="num">Cotas</th><th className="num">Valor</th><th className="num">Antes</th><th className="num">Alvo</th><th className="num">Depois</th></tr></thead>
            <tbody>
              {result.lines.map((line) => (
                <tr key={line.ticker}>
                  <td>{line.ticker}</td>
                  <td className="num">{line.shares}</td>
                  <td className="num">{brl(line.value)}</td>
                  <td className="num">{num(line.weight_before_pct)}%</td>
                  <td className="num">{num(line.target_weight_pct)}%</td>
                  <td className="num">{num(line.weight_after_pct)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div style={{ height: 240 }}>
            <ResponsiveContainer>
              <BarChart data={result.lines}>
                <XAxis dataKey="ticker" /><YAxis /><Tooltip formatter={(value) => brl(Number(value))} />
                <Bar dataKey="value" fill="#1d6b48" radius={6} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
    </section>
  );
}

function Registrar({ portfolioId, view, onChanged }: { portfolioId: number; view: PositionsView; onChanged: () => void }) {
  const [mode, setMode] = useState<"existente" | "novo">("existente");
  const [ticker, setTicker] = useState(view.positions[0]?.ticker || "");
  const [shares, setShares] = useState(1);
  const [price, setPrice] = useState(view.positions[0]?.price || 0);
  const [sector, setSector] = useState("");
  const [risk, setRisk] = useState("Medio");
  const [target, setTarget] = useState(8);
  const [message, setMessage] = useState("");

  async function lookup(symbol: string) {
    const quote = await api.quote(symbol);
    if (quote.price) setPrice(quote.price);
  }

  async function save() {
    setMessage("");
    try {
      if (mode === "existente") await api.registerExisting(portfolioId, { ticker, shares, price });
      else await api.registerNew(portfolioId, { ticker, shares, price, sector, risk_level: risk, target_weight_pct: target });
      setMessage("Aporte registrado.");
      onChanged();
    } catch (exc) {
      setMessage(String((exc as Error).message));
    }
  }

  return (
    <section className="panel">
      <h2>Registrar aporte</h2>
      <div className="actions">
        <button className={mode === "existente" ? "btn primary" : "btn ghost"} onClick={() => setMode("existente")}>Ativo existente</button>
        <button className={mode === "novo" ? "btn primary" : "btn ghost"} onClick={() => setMode("novo")}>Ativo novo</button>
      </div>
      <div className="row">
        {mode === "existente" ? (
          <label>Ticker
            <select value={ticker} onChange={(event) => { setTicker(event.target.value); const row = view.positions.find((item) => item.ticker === event.target.value); if (row) setPrice(row.price); }}>
              {view.positions.map((row) => <option key={row.ticker}>{row.ticker}</option>)}
            </select>
          </label>
        ) : (
          <label>Ticker
            <input value={ticker} onChange={(event) => setTicker(event.target.value.toUpperCase())} onBlur={() => ticker && lookup(ticker)} />
          </label>
        )}
        <label>Cotas<input type="number" min={1} value={shares} onChange={(event) => setShares(Number(event.target.value))} /></label>
        <label>Preço pago<input type="number" min={0} step={0.01} value={price} onChange={(event) => setPrice(Number(event.target.value))} /></label>
      </div>
      {mode === "novo" && (
        <div className="row">
          <label>Setor<input value={sector} onChange={(event) => setSector(event.target.value)} /></label>
          <label>Risco
            <select value={risk} onChange={(event) => setRisk(event.target.value)}>
              <option>Baixo</option><option>Medio</option><option>Alto</option>
            </select>
          </label>
          <label>Peso alvo (%)<input type="number" min={0} step={0.5} value={target} onChange={(event) => setTarget(Number(event.target.value))} /></label>
        </div>
      )}
      <div className="actions"><button className="btn primary" onClick={save}>Registrar</button></div>
      {message && <p className={message.startsWith("Aporte") ? "ok" : "warn"}>{message}</p>}
    </section>
  );
}

function Simulacao({ portfolioId }: { portfolioId: number }) {
  const [amount, setAmount] = useState(5000);
  const [months, setMonths] = useState(12);
  const [roundQuotes, setRoundQuotes] = useState(true);
  const [result, setResult] = useState<Simulation | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run() {
    setBusy(true);
    setError("");
    try {
      setResult(await api.simulate(portfolioId, amount, months, roundQuotes));
    } catch (exc) {
      setError(String((exc as Error).message));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel">
      <h2>Simulação</h2>
      <p className="note">Só visualização. Não grava compras na carteira.</p>
      <div className="row">
        <label>Aporte mensal<input type="number" value={amount} min={1} onChange={(event) => setAmount(Number(event.target.value))} /></label>
        <label>Meses<input type="number" value={months} min={1} max={120} onChange={(event) => setMonths(Number(event.target.value))} /></label>
        <label><input type="checkbox" checked={roundQuotes} onChange={(event) => setRoundQuotes(event.target.checked)} /> Múltiplos de 5</label>
      </div>
      <div className="actions">
        <button className="btn primary" disabled={busy} onClick={run}>Executar</button>
      </div>
      {error && <p className="warn">{error}</p>}
      {result && (
        <>
          <a className="btn ghost" href={`/backend/portfolios/${portfolioId}/simulation.xlsx`}>Baixar Excel</a>
          <div style={{ height: 260 }}>
            <ResponsiveContainer>
              <BarChart data={result.summary}>
                <CartesianGrid stroke="#e2d9cc" vertical={false} />
                <XAxis dataKey="month" /><YAxis /><Tooltip formatter={(value) => brl(Number(value))} />
                <Bar dataKey="total_invested" fill="#c4a15a" radius={6} />
              </BarChart>
            </ResponsiveContainer>
          </div>
          {result.months.map((month) => (
            <details key={month.month}>
              <summary>{month.month} · {brl(month.total_invested)}</summary>
              <table>
                <thead><tr><th>Ticker</th><th className="num">Cotas</th><th className="num">Valor</th></tr></thead>
                <tbody>
                  {month.buys.map((buy) => (
                    <tr key={buy.ticker}><td>{buy.ticker}</td><td className="num">{buy.buy_shares}</td><td className="num">{brl(buy.value_to_invest)}</td></tr>
                  ))}
                </tbody>
              </table>
            </details>
          ))}
        </>
      )}
    </section>
  );
}

function Patrimonio({ portfolioId }: { portfolioId: number }) {
  const [evolution, setEvolution] = useState<Evolution | null>(null);
  const [dividends, setDividends] = useState<Dividends | null>(null);
  const [target, setTarget] = useState(100000);
  const [when, setWhen] = useState("");
  const [hint, setHint] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    setError("");
    api.evolution(portfolioId).then(setEvolution).catch((exc) => setError(String(exc.message)));
    api.dividends(portfolioId).then(setDividends).catch((exc) => setError(String(exc.message)));
    api.goal(portfolioId).then((goal) => {
      if (goal.target_value) setTarget(goal.target_value);
      if (goal.target_date) setWhen(goal.target_date);
      if (goal.hint) setHint(`Para a meta em ~${goal.hint.months} meses, aporte mensal sugerido: ${brl(goal.hint.suggested_monthly)}.`);
    }).catch(() => undefined);
  }, [portfolioId]);

  const chart = (evolution?.points || []).map((point) => ({
    ...point,
    ifix: evolution?.ifix.find((item) => item.date === point.date)?.value ?? null,
  }));

  return (
    <>
      <section className="panel">
        <h2>Evolução patrimonial</h2>
        {error && <p className="warn">{error}</p>}
        {evolution?.summary && (
          <p>Valor atual {brl(evolution.summary.market)} · Aportado {brl(evolution.summary.contributed)} · Ganho {brl(evolution.summary.gain)} ({num(evolution.summary.gain_pct, 1)}%).</p>
        )}
        {evolution?.note && <p className="note">{evolution.note}</p>}
        <div style={{ height: 300 }}>
          <ResponsiveContainer>
            <LineChart data={chart}>
              <CartesianGrid stroke="#e2d9cc" />
              <XAxis dataKey="date" /><YAxis /><Tooltip /><Legend />
              <Line dataKey="market" name="Carteira" stroke="#1d6b48" dot={false} />
              <Line dataKey="contributed" name="Aportado" stroke="#c4a15a" dot={false} />
              <Line dataKey="gain" name="Ganho" stroke="#8d3a32" dot={false} />
              <Line dataKey="ifix" name="IFIX base 100" stroke="#3d5a80" dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
        <div className="row">
          <label>Meta (R$)<input type="number" value={target} onChange={(event) => setTarget(Number(event.target.value))} /></label>
          <label>Data<input type="date" value={when} onChange={(event) => setWhen(event.target.value)} /></label>
        </div>
        <button className="btn primary" onClick={() => api.saveGoal(portfolioId, target, when).then((goal) => {
          const saved = goal as { hint?: { months: number; suggested_monthly: number } };
          if (saved.hint) setHint(`Para a meta em ~${saved.hint.months} meses, aporte mensal sugerido: ${brl(saved.hint.suggested_monthly)}.`);
        })}>Salvar meta</button>
        {hint && <p className="note">{hint}</p>}
      </section>
      {dividends && (
        <section className="panel">
          <h2>Dividendos</h2>
          <div className="metrics">
            <div className="metric"><span>Projeção anual</span><strong>{brl(dividends.annual)}</strong></div>
            <div className="metric"><span>Média mensal</span><strong>{brl(dividends.monthly)}</strong></div>
            <div className="metric"><span>Yield</span><strong>{num(dividends.yield_pct)}%</strong></div>
          </div>
          <table>
            <thead><tr><th>Mês</th><th className="num">Estimado</th><th>Ativos</th></tr></thead>
            <tbody>
              {dividends.calendar.map((row) => (
                <tr key={row.month}><td>{row.month}</td><td className="num">{brl(row.value)}</td><td>{row.tickers.join(", ") || "—"}</td></tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  );
}

function Assistente({ portfolioId, prompt, onPrompt, onChanged }: { portfolioId: number; prompt: string; onPrompt: (value: string) => void; onChanged: () => void }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [actions, setActions] = useState<PendingAction[]>([]);
  const [news, setNews] = useState<NewsItem[]>([]);
  const [useNews, setUseNews] = useState(true);
  const [draft, setDraft] = useState("");
  const [live, setLive] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.assistant(portfolioId).then((data) => {
      setMessages(data.messages);
      setActions(data.actions);
    }).catch(() => undefined);
    api.news(portfolioId).then(setNews).catch(() => undefined);
  }, [portfolioId]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (prompt) setDraft(prompt); }, [prompt]);

  async function ask(text: string) {
    const message = text.trim();
    if (!message || busy) return;
    setBusy(true);
    setLive("");
    setStatus("Enviando…");
    setMessages((rows) => [...rows, { role: "user", content: message }]);
    setDraft("");
    onPrompt("");
    try {
      await streamChat({ portfolio_id: portfolioId, message, use_news: useNews }, (event) => {
        if (event.type === "status") setStatus(event.text || "");
        if (event.type === "token") setLive((value) => value + (event.text || ""));
        if (event.type === "error") setStatus(event.text || "Falha");
        if (event.type === "action") load();
        if (event.type === "done") {
          setLive("");
          setStatus("");
          load();
        }
      });
    } catch (exc) {
      setStatus(String((exc as Error).message));
    } finally {
      setBusy(false);
    }
  }

  async function decide(action: PendingAction, accept: boolean) {
    if (accept) await api.approve(portfolioId, action.id);
    else await api.reject(portfolioId, action.id);
    load();
    if (accept) onChanged();
  }

  return (
    <section className="panel">
      <h2>Assistente</h2>
      <p className="note">Os números da carteira ficam neste computador. Notícias, se ligadas, vêm do Google Notícias e do Yahoo e ficam no banco local. A compra só entra depois da aprovação.</p>
      <label><input type="checkbox" checked={useNews} onChange={(event) => setUseNews(event.target.checked)} /> Incluir notícias da carteira</label>
      <div className="actions">
        <button className="btn ghost" onClick={() => ask("Analise a saúde desta carteira e diga o que priorizar no próximo aporte. Não sugira vendas.")}>Saúde da carteira</button>
        <button className="btn ghost" onClick={() => ask("Liste os ativos mais abaixo e mais acima do peso alvo.")}>Maiores desvios</button>
        <button className="btn ghost" disabled={busy} onClick={async () => {
          const refreshed = await api.refreshNews(portfolioId);
          setNews(refreshed.items);
          setStatus(`${refreshed.inserted} manchetes atualizadas. ${refreshed.indexed} trechos indexados.`);
        }}>Atualizar notícias</button>
        <button className="btn ghost" onClick={() => api.clearAssistant(portfolioId).then(load)}>Limpar conversa</button>
      </div>
      {news.length > 0 && (
        <details>
          <summary>Notícias em cache</summary>
          <table>
            <thead><tr><th>Ticker</th><th>Data</th><th>Título</th></tr></thead>
            <tbody>
              {news.map((item) => (
                <tr key={item.url || item.title}>
                  <td>{item.ticker}</td>
                  <td>{(item.published_at || "").slice(0, 10)}</td>
                  <td>{item.url ? <a href={item.url} target="_blank" rel="noreferrer">{item.title}</a> : item.title}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
      {actions.map((action) => (
        <article key={action.id} className="card" style={{ padding: 14, marginTop: 12 }}>
          <strong>{action.summary}</strong>
          {action.kind === "suggestion" && (
            <ul>
              {(action.payload.lines || []).map((line) => <li key={line.ticker}>{line.ticker}: {line.shares} cotas · {brl(line.value)}</li>)}
            </ul>
          )}
          {action.kind === "register" && <p>{action.payload.shares} cotas de {action.payload.ticker} a {brl(action.payload.price)} {action.payload.is_new ? "(ativo novo)" : ""} {action.payload.low_priority ? "· risco Alto, registro explícito" : ""}</p>}
          <div className="actions">
            <button className="btn primary" onClick={() => decide(action, true)}>Aprovar</button>
            <button className="btn danger" onClick={() => decide(action, false)}>Recusar</button>
          </div>
        </article>
      ))}
      <div className="chat">
        {messages.map((message, index) => <div key={index} className={`bubble ${message.role}`}>{message.content}</div>)}
        {live && <div className="bubble assistant">{live}</div>}
      </div>
      {status && <p className="status">{status}</p>}
      <form onSubmit={(event) => { event.preventDefault(); ask(draft); }}>
        <label>Pergunta
          <input value={draft} placeholder="Ex.: sugira um aporte de R$ 5.000" onChange={(event) => setDraft(event.target.value)} />
        </label>
        <button className="btn primary" disabled={busy} type="submit">Enviar</button>
      </form>
    </section>
  );
}

function Config({ userId, portfolioId, onChanged }: { userId: number | null; portfolioId: number; onChanged: () => void }) {
  const [userName, setUserName] = useState("");
  const [portfolioName, setPortfolioName] = useState("");
  const [message, setMessage] = useState("");

  return (
    <section className="panel">
      <h2>Configuração</h2>
      <div className="row">
        <label>Novo usuário<input value={userName} onChange={(event) => setUserName(event.target.value)} /></label>
        <button className="btn ghost" onClick={() => api.createUser(userName).then(() => { setMessage("Usuário salvo."); onChanged(); })}>Criar usuário</button>
      </div>
      <div className="row">
        <label>Nova carteira<input value={portfolioName} onChange={(event) => setPortfolioName(event.target.value)} /></label>
        <button className="btn ghost" disabled={userId == null} onClick={() => userId != null && api.createPortfolio(userId, portfolioName).then(() => { setMessage("Carteira criada."); onChanged(); })}>Criar carteira</button>
      </div>
      <div className="actions">
        <button className="btn primary" onClick={() => api.refreshPrices(portfolioId).then((result) => { setMessage(`${result.updated} cotações atualizadas.`); onChanged(); })}>Atualizar cotações</button>
        <a className="btn ghost" href={`/backend/portfolios/${portfolioId}/export.csv`}>Baixar CSV</a>
      </div>
      <label>Importar CSV ou Excel
        <input type="file" accept=".csv,.xlsx" onChange={(event) => {
          const file = event.target.files?.[0];
          if (!file) return;
          api.importFile(portfolioId, file).then(() => { setMessage("Carteira importada."); onChanged(); }).catch((exc) => setMessage(String(exc.message)));
        }} />
      </label>
      {message && <p className="ok">{message}</p>}
    </section>
  );
}
