# Rebalanceador de Carteira de FIIs

Aplicativo local para rebalancear uma carteira de FIIs. O motor só compra: cotas nunca diminuem. A interface é Next.js e a API é FastAPI. O banco continua no SQLite da máquina.

---

## O que o app faz

- Vários usuários e carteiras
- Upload de CSV ou Excel (ticker, setor, risco, preço, cotas, peso alvo, preço médio)
- Recomendação de um aporte e simulação de vários meses
- Registro de aporte em ativo existente ou novo, com preço médio atualizado
- Evolução patrimonial, meta e dividendos
- Saúde da carteira: HHI, desvio do alvo e setores
- Cotações pelo Yahoo Finance (B3, sufixo .SA)
- Assistente local com Ollama. Ele comenta a carteira e pode propor um aporte ou um registro. A compra só entra na carteira depois de **Aprovar**

Ativos com risco **Alto** ficam fora do aporte automático. Um registro explícito que você aprovar pode incluí-los.

---

## Como rodar

Na raiz do projeto, com o ambiente virtual ativo e as dependências instaladas:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Em outro terminal:

```bash
cd frontend
npm install
npm run dev
```

Abra **http://localhost:3000**. A API fica em **http://127.0.0.1:8000**.

Ollama, se estiver aberto, é usado em `http://127.0.0.1:11434`. Sem ele, carteira, aporte, simulação e patrimônio seguem iguais. Outro endereço: variável `OLLAMA_HOST`.

---

## Estrutura

```
fiis-rebalancer/
├── frontend/            # Next.js
├── backend/             # FastAPI
├── engine/
│   └── rebalance.py     # Compras mensais, sem vendas
├── storage/
│   └── db.py            # SQLite
├── integrations/
│   ├── prices.py        # Cotações e dividendos
│   ├── ollama.py        # Chat e embeddings locais
│   └── research.py      # Notícias em cache
├── assets/
│   └── portfolio_template.csv
├── data/                # portfolio.db, criado na primeira execução
└── requirements.txt
```

`data/`, `.venv/` e `frontend/node_modules/` ficam fora do git.

---

## CSV da carteira

Colunas obrigatórias: `ticker`, `price`, `shares`, `target_weight_pct`. Opcionais: `sector`, `risk_level`, `preco_medio` (se faltar, usa `price`).

| ticker | sector    | risk_level | price | shares | target_weight_pct | preco_medio |
|--------|-----------|------------|-------|--------|-------------------|-------------|
| HGLG11 | Logística | Medio      | 12.50 | 100    | 10.0              | 12.50       |
| KNRI11 | Híbrido   | Baixo      | 15.20 | 80     | 10.0              | 15.20       |

---

## Assistente

O modelo padrão é **qwen3:14b**. `nomic-embed-text` escolhe as notícias mais próximas da pergunta. Sem esse modelo, a escolha é por ticker e palavras.

Manchetes vêm do Google Notícias e do Yahoo e ficam no SQLite. **Atualizar notícias** funciona com o Ollama fechado. O modelo só cita o que foi recuperado, com a data.

Pedir "sugira um aporte de R$ 5.000" ou "registra 10 cotas de HGLG11 a R$ 146" cria um card. **Aprovar** grava. **Recusar** apaga a pendência. O modelo não escreve no banco.
