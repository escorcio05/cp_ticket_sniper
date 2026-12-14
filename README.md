# CP Ticket Sniper

Bot em **Python + Playwright** para monitorizar a disponibilidade de lugares num comboio específico da **CP – Comboios de Portugal** (identificado pelo **número do comboio**, imune a atrasos).

Pensado especialmente para quem usa o **Passe Ferroviário Verde** (onde as reservas de Intercidades só abrem com 24h de antecedência e esgotam rapidamente), mas funciona com qualquer comboio vendável online na `cp.pt` (Intercidades, Alfa Pendular, etc.).

Assim que alguém reembolsa um bilhete ou abre vaga, o bot avança automaticamente até à página seguinte a **Avançar para compra** — **retendo o lugar durante 15 minutos** na tua sessão `myCP` — restaura a janela do browser e envia um alerta instantâneo para o teu telemóvel (**Telegram** e/ou **ntfy.sh**) para concluíres a reserva.

---

## Como funciona

1. **Pesquisa automática**: resolve os códigos oficiais das estações da CP a partir do nome (ex.: `Aveiro`, `Lisboa Oriente`, `Porto Campanhã`, `Pinhal Novo`).
2. **Matching pelo número do comboio**: identifica o comboio exato na API `/travel-api/journeys` (ex.: `IC620` ou `620`), mesmo quando o horário está atrasado.
3. **Execução silenciosa em segundo plano**: o Chromium fica minimizado e faz os cliques diretamente no DOM, sem interromper o que estás a fazer no computador.
4. **Retenção de 15 minutos + alerta urgente**: mal consegue passar do botão **Avançar para compra**, o bot para o loop, restaura a janela do browser com o lugar preso por 15 minutos e toca no teu telemóvel.
5. **Proteção contra bloqueios**: respeita intervalos aleatórios configuráveis e aplica pausas automáticas caso a API da CP devolva `HTTP 429`/`503`.

---

## Guia Passo a Passo (para qualquer utilizador)

### Pré-requisitos
- **Python 3.10 ou superior** ([python.org](https://www.python.org/downloads/))
- **Git**
- Uma conta **myCP** ativa em [cp.pt](https://www.cp.pt)

---

### Passo 1 — Clonar o projeto

```bash
git clone https://github.com/escorcio05/cp_ticket_sniper.git
cd cp_ticket_sniper
```

---

### Passo 2 — Criar ambiente virtual e instalar dependências

#### Linux / macOS
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
```

#### Windows (PowerShell)
```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\playwright install chromium
```

---

### Passo 3 — Criar o teu ficheiro `.env`

Copia o ficheiro de exemplo [.env.example](.env.example) para um ficheiro `.env` na raiz do projeto:

- **Linux / macOS:** `cp .env.example .env`
- **Windows:** `copy .env.example .env`

Abre o `.env` num editor de texto e preenche o comboio que queres monitorizar:

```env
CP_ORIGIN=Aveiro
CP_DESTINATION=Lisboa Oriente
CP_TRAVEL_DATE=2026-12-14
CP_TRAIN_NUMBER=IC620
CP_TRAVEL_CLASS=2

POLL_MIN_SECONDS=6
POLL_MAX_SECONDS=10
RELOAD_EVERY_ATTEMPTS=100
HEADLESS=false
```

> **Como saber o número do comboio?**  
> Faz uma pesquisa normal em [cp.pt](https://www.cp.pt) e clica em **Ver detalhe** no comboio que pretendes (ou consulta os horários da CP) — vais ver o código do comboio (ex.: `IC 620`, `IC 523`, `AP 180`). Podes escrever `IC620` ou apenas `620` em `CP_TRAIN_NUMBER`.

---

### Passo 4 — Configurar alertas no telemóvel

Podes usar **Telegram** (recomendado, especialmente para iPhone), **ntfy.sh**, ou **ambos em simultâneo**.

#### Opção A: Telegram (recomendado — ~1 minuto)
1. Abre o Telegram e procura **`@BotFather`**.
2. Envia `/newbot`, escolhe um nome e um username terminado em `bot`.
3. Copia o **token** que o `@BotFather` te der e cola no `.env`:
   ```env
   TELEGRAM_BOT_TOKEN=o-teu-token-aqui
   ```
4. Abre a conversa com o teu novo bot no Telegram e carrega em **Iniciar** (`/start`).
5. Corre o assistente automático para detetar e guardar o teu `TELEGRAM_CHAT_ID` e enviar uma mensagem de teste:
   - **Linux / macOS:** `.venv/bin/python notifier.py --telegram-setup`
   - **Windows:** `.venv\Scripts\python notifier.py --telegram-setup`

#### Opção B: ntfy.sh (sem criar conta)
1. Instala a app **ntfy** (Android / iOS) e subscreve um tópico privado com um nome único e aleatório (ex.: `cp-monitor-9f4a2c8e`).
2. Coloca esse nome em `NTFY_TOPIC` no `.env`:
   ```env
   NTFY_TOPIC=o-teu-topico-privado-aleatorio
   ```
3. Envia um alerta de teste:
   - **Linux / macOS:** `.venv/bin/python notifier.py --test`
   - **Windows:** `.venv\Scripts\python notifier.py --test`

---

### Passo 5 — Iniciar sessão na conta `myCP` (uma única vez)

Para que o bot já esteja autenticado quando abrir uma vaga, guarda a tua sessão localmente em `auth.json`:

- **Linux / macOS:** `.venv/bin/python login_setup.py`
- **Windows:** `.venv\Scripts\python login_setup.py`

1. Vai abrir uma janela do Chromium em [cp.pt](https://www.cp.pt).
2. Aceita os cookies e faz login normalmente na tua conta **myCP**.
3. Volta ao terminal e carrega em **ENTER** para gravar a sessão.

---

### Passo 6 — Correr o bot

#### Usar o comboio configurado no `.env`
```bash
# Linux / macOS
.venv/bin/python main.py

# Windows
.venv\Scripts\python main.py
```

#### Escolher outro trajeto/comboio direto no terminal (sem editar o `.env`)
```bash
.venv/bin/python main.py \
  --origin "Aveiro" \
  --dest "Pinhal Novo" \
  --date "2026-12-15" \
  --train "IC730"
```

#### Fazer apenas 1 tentativa de teste
```bash
.venv/bin/python main.py --once
```

---

## O que acontece quando abre um lugar?

1. O bot entra automaticamente na página seguinte a **Avançar para compra** (a CP bloqueia o lugar durante **15 minutos**).
2. A janela do browser volta automaticamente para a frente do ecrã.
3. Recebes um **alerta urgente** no Telegram / ntfy (e notificação + som no PC em Linux).
4. O bot fica em pausa sem fechar o browser — basta concluíres a reserva normalmente no browser (selecionando o **Passe Ferroviário Verde** ou o método de pagamento que quiseres).
5. Quando terminares, carrega em **ENTER** no terminal para fechar o bot.

---

## Opções CLI disponíveis

| Opção | Descrição | Exemplo |
| --- | --- | --- |
| `--origin` | Estação de origem | `--origin "Aveiro"` |
| `--dest` / `--destination` | Estação de destino | `--dest "Lisboa Oriente"` |
| `--date` | Data da viagem (`YYYY-MM-DD`) | `--date "2026-12-15"` |
| `--train` | Número do comboio | `--train "IC620"` ou `--train "620"` |
| `--class` | Classe (`1` ou `2`, padrão `2`) | `--class "2"` |
| `--min-wait` | Espera mínima entre tentativas (segundos) | `--min-wait 6` |
| `--max-wait` | Espera máxima entre tentativas (segundos) | `--max-wait 10` |
| `--once` | Faz apenas 1 tentativa e termina | `--once` |
| `--no-notify` | Não envia alertas para Telegram/ntfy | `--no-notify` |

---

## Resolução de problemas comuns

- **"Sessão expirada"**: volta a correr `login_setup.py` para atualizar o ficheiro `auth.json`.
- **"Comboio não encontrado"**: verifica no log do terminal a lista de comboios devolvida pela CP para essa rota e data — confirma se o comboio circula nesse dia e se o trajeto direto existe.
- **"Rate-limit / HTTP 429"**: a CP limita pedidos muito rápidos. O bot faz pausa automática (backoff), mas se fores monitorizar durante várias horas usa intervalos mais calmos (ex.: `--min-wait 10 --max-wait 15`).
- **Notificações atrasadas no iPhone com `ntfy`**: a app `ntfy` no iOS pode atrasar alertas push; usa a integração de **Telegram** (Passo 4 — Opção A) para entrega instantânea garantida.

---

## Estrutura do Projeto

```text
.
├── .env.example         # Template de configuração
├── .gitignore           # Exclui .env, auth.json, screenshots e .venv do Git
├── requirements.txt     # Dependências Python
├── config.py            # Carregamento e validação de configurações
├── notifier.py          # Alertas via Telegram, ntfy.sh e desktop Linux
├── login_setup.py       # Login manual na conta myCP -> auth.json
├── monitor.py           # Motor Playwright de pesquisa e monitorização
├── main.py              # Orquestrador com loop, backoff e argumentos CLI
└── record_phase0.py     # Utilitário auxiliar para inspecionar endpoints/seletores
```

## Aviso

Projeto desenvolvido para uso pessoal e educativo. Respeita os servidores da CP utilizando intervalos razoáveis entre verificações e **nunca partilhes nem faças commit** dos teus ficheiros `.env` ou `auth.json`.
