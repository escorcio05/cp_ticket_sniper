# CP Ticket Sniper (Monitor de Lugares CP — Passe Ferroviário Verde)

Bot em **Python + Playwright** que monitoriza continuamente a disponibilidade de lugares num comboio específico da **CP – Comboios de Portugal** (identificado pelo **número do comboio**, imune a atrasos).

Quando alguém reembolsa um bilhete ou abre vaga, o bot avança automaticamente até ao passo seguinte a **Avançar para compra** — **retendo o lugar durante 15 minutos** na tua sessão `myCP` — restaura a janela do browser para a frente e dispara alertas instantâneos para o telemóvel (**Telegram** e/ou **ntfy.sh**) e para o desktop, para concluíres a reserva com o **Passe Ferroviário Verde**.

## Funcionalidades

- **Seleção pelo número do comboio** (ex.: `IC620`, `AP180`): lê a resposta oficial `/travel-api/journeys`, mantendo-se imune a alterações de horário por atrasos.
- **Resolução automática de estações**: converte nomes como `Aveiro`, `Lisboa Oriente` ou `Pinhal Novo` nos códigos oficiais da CP (`/travel-api/stations`) sem precisares de copiar URLs.
- **Execução em segundo plano sem roubar foco**: minimiza o Chromium automaticamente via CDP e executa os cliques diretamente no DOM, restaurando a janela apenas quando o lugar fica retido.
- **Proteção contra rate-limit**: deteta respostas HTTP `429`/`503` ou erros repetidos e aplica pausas automáticas de backoff.
- **Alertas multi-canal**: suporte simultâneo a **Telegram Bot** (recomendado para iOS/Android), **ntfy.sh** e **notificação + som no desktop Linux**.
- **Sessão persistente (`auth.json`)**: login manual único na conta `myCP` reutilizado em todas as execuções.

## Estrutura do Projeto

```text
.
├── .env.example         # Template de configuração
├── .gitignore           # Protege .env, auth.json, screenshots e .venv
├── requirements.txt     # Dependências Python
├── config.py            # Carregamento e validação de variáveis de ambiente
├── notifier.py          # Alertas via Telegram, ntfy.sh e desktop Linux
├── login_setup.py       # Login manual na conta myCP e gravação de auth.json
├── monitor.py           # Motor Playwright de pesquisa, seleção e deteção de vagas
├── main.py              # Orquestrador principal (loop com jitter, retries e CLI)
└── record_phase0.py     # Utilitário auxiliar de inspeção de endpoints/seletores
```

## Instalação

Requisitos: **Python 3.10+**

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
```

Copia o ficheiro de configuração de exemplo:

```bash
cp .env.example .env
```

## Configuração

### 1. Configurar comboio alvo no `.env`

Edita [.env](.env) com o trajeto, data e número do comboio:

```env
CP_ORIGIN=Aveiro
CP_DESTINATION=Lisboa Oriente
CP_TRAVEL_DATE=2026-12-14
CP_TRAIN_NUMBER=IC620
CP_TRAVEL_CLASS=2

POLL_MIN_SECONDS=6
POLL_MAX_SECONDS=10
HEADLESS=false
```

### 2. Configurar alertas no telemóvel

#### Telegram (recomendado para iPhone e Android)
1. No Telegram, fala com `@BotFather`, envia `/newbot` e copia o token para `TELEGRAM_BOT_TOKEN` no `.env`.
2. Abre o teu bot novo no Telegram e envia `/start`.
3. Corre o assistente automático (deteta o `TELEGRAM_CHAT_ID`, guarda-o no `.env` e envia um teste):
   ```bash
   .venv/bin/python notifier.py --telegram-setup
   ```

#### ntfy.sh (opcional / em paralelo)
1. Instala a app **ntfy** no telemóvel e subscreve um tópico privado aleatório.
2. Coloca esse nome em `NTFY_TOPIC` no `.env` e testa:
   ```bash
   .venv/bin/python notifier.py --test
   ```

### 3. Guardar sessão `myCP` (`auth.json`)

Corre uma vez para iniciar sessão manualmente na tua conta CP:

```bash
.venv/bin/python login_setup.py
```

Faz login no browser que abrir, regressa ao terminal e carrega em **ENTER**.

## Utilização

### Arrancar com os valores do `.env`

```bash
.venv/bin/python main.py
```

### Especificar outro comboio diretamente no terminal

```bash
.venv/bin/python main.py \
  --origin "Aveiro" \
  --dest "Pinhal Novo" \
  --date "2026-12-15" \
  --train "IC730"
```

### Opções CLI disponíveis

| Opção | Descrição |
| --- | --- |
| `--origin` | Estação de origem (ex.: `Aveiro`) |
| `--dest` / `--destination` | Estação de destino (ex.: `Lisboa Oriente`) |
| `--date` | Data da viagem no formato `YYYY-MM-DD` |
| `--train` | Número do comboio (ex.: `IC620` ou `620`) |
| `--class` | Classe (`1` ou `2`, padrão `2`) |
| `--min-wait` / `--max-wait` | Intervalo aleatório em segundos entre tentativas |
| `--once` | Executa apenas 1 tentativa e termina |
| `--no-notify` | Desativa notificações remotas |

Quando o bot conseguir entrar na página de compra, o lugar fica retido durante **15 minutos**, a janela do browser é restaurada automaticamente e recebes um alerta urgente no telemóvel. Conclui a reserva no browser e carrega em **ENTER** no terminal para encerrar o bot.

## Aviso

Este projeto foi criado para uso pessoal e educativo. Mantém intervalos razoáveis entre pedidos (`6–10s` ou mais) para evitar sobrecarga ou limitações temporárias nos servidores da CP, e **nunca faças commit** dos ficheiros `.env` ou `auth.json`.
