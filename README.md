# Rebalanceador de Carteira de FIIs

Aplicativo **Streamlit** para rebalanceamento de carteira de FIIs (Fundos Imobiliários), com foco em distribuição por peso alvo, **sem vendas** — apenas compras e acompanhamento.

---

## O que o app faz

- **Múltiplos usuários e carteiras** (SQLite)
- **Upload de CSV** no formato do modelo (ticker, setor, risco, preço, cotas, peso alvo, preço médio)
- **Recomendação de aporte:** informe o valor e veja como distribuir entre os ativos para se aproximar dos pesos alvo
- **Simulação multi-mês** de aportes (plano de compras e evolução dos pesos)
- **Registro de aportes** (ativo existente ou novo), com atualização automática do **preço médio**
- **Evolução patrimonial** com histórico de cotações: valor da carteira vs total aportado vs ganho/perda de capital
- **Benchmark IFIX** no gráfico de evolução (base 100)
- **Meta de patrimônio:** defina valor e data alvo e veja o aporte mensal sugerido (projeção com 6% a.a.)
- **Dividendos:** projeção anual/mensal (DY), calendário dos próximos 12 meses e histórico por data de pagamento
- **Saúde da carteira:** indicadores de concentração (HHI), desvio do alvo e diversificação setorial
- **Atualização de preços** via Yahoo Finance (B3, sufixo .SA)
- **Exportação** da simulação (Excel/CSV)
- **Assistente local (Ollama):** comentários sobre a carteira, a recomendação e a simulação, sem sair da máquina

---

## Como rodar

### 1. Clone o repositório (ou use a pasta do projeto)

```bash
git clone <url-do-repo>
cd invest_script
```

### 2. Crie e ative um ambiente virtual

```bash
python -m venv venv
# Windows (PowerShell):
.\venv\Scripts\Activate.ps1
# Windows (CMD):
.\venv\Scripts\activate.bat
# Linux/macOS:
source venv/bin/activate
```

### 3. Instale as dependências

```bash
pip install -r requirements.txt
```

### 4. Inicie o app

```bash
streamlit run app/streamlit_app.py
```

O navegador deve abrir em **http://localhost:8501**.

---

## Estrutura do projeto

```
invest_script/
├── app/
│   └── streamlit_app.py    # Interface Streamlit
├── engine/
│   └── rebalance.py        # Lógica de rebalanceamento (simulação por mês)
├── storage/
│   └── db.py               # Persistência SQLite (carteiras, aportes, metas)
├── integrations/
│   ├── prices.py           # Cotações e dividendos (Yahoo Finance)
│   ├── ollama.py           # Cliente do Ollama local (assistente)
│   └── research.py         # Notícias em cache para o assistente
├── assets/
│   └── portfolio_template.csv   # Modelo de CSV para upload
├── data/                    # Criado automaticamente; banco portfolio.db
├── requirements.txt
└── README.md
```

A pasta **data/** (banco SQLite) é criada na primeira execução. Não versionamos **data/**, **venv/** nem **legacy/** (veja `.gitignore`).

---

## CSV da carteira

O CSV deve ter pelo menos: `ticker`, `price`, `shares`, `target_weight_pct`. Opcionais: `sector`, `risk_level`, `preco_medio` (se não informado, usa `price`).

Exemplo (veja `assets/portfolio_template.csv`):

| ticker   | sector   | risk_level | price | shares | target_weight_pct | preco_medio |
|----------|----------|------------|-------|--------|-------------------|-------------|
| HGLG11   | Logística| Medio      | 12.50 | 100    | 10.0              | 12.50       |
| KNRI11   | Híbrido  | Baixo      | 15.20 | 80     | 10.0              | 15.20       |

---

## Requisitos

- Python 3.10+
- Dependências: `pandas`, `plotly`, `streamlit`, `openpyxl`, `yfinance` (ver `requirements.txt`)

Cotações e dividendos vêm do **Yahoo Finance** (símbolos B3 com sufixo .SA). O app não grava dados na nuvem; tudo fica local (SQLite em **data/**).

---

## Assistente com Ollama local

A aba **Assistente** fala com o [Ollama](https://ollama.com) na sua máquina (`http://127.0.0.1:11434`). O app usa a API HTTP, sem pacote extra. A sidebar mostra **Ollama conectado** ou **indisponível**. Sem o Ollama, carteira, aporte, simulação e patrimônio seguem iguais.

Com ele aberto, o modelo comenta os números da carteira selecionada (pesos, desvios, meta, última recomendação e simulação da sessão). Em **Início** e **Recomendação de aporte** dá para pedir essa leitura; o texto aparece na aba Assistente.

Notícias da carteira ficam em cache no SQLite. O botão **Atualizar notícias** busca manchetes no Google Notícias e no Yahoo Finance e funciona com o Ollama fechado. Com `nomic-embed-text` instalado, a pergunta escolhe os trechos por similaridade; sem esse modelo, a escolha é por ticker e palavras. A opção **Incluir notícias da carteira** vem ligada. O modelo só cita o que foi recuperado, com a data, e isso não muda a lista de compras. Ativos de risco Alto continuam fora do aporte automático.

Se o Ollama estiver em outro endereço, defina `OLLAMA_HOST` antes de abrir o app, ou altere o host no expander **Conexão**.

O modelo padrão de conversa é **qwen3:14b**, quando ele está instalado. Modelos só de embedding não entram no seletor de chat. Modelos de código continuam selecionáveis.
