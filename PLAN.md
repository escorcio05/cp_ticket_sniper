# Plano do Projeto: Bot Sniper CP (Passe Ferroviário Verde — Bloqueio de 15 Minutos)

Bot modular em Python + Playwright para tentar continuamente entrar na página de compra de um comboio específico esgotado na `cp.pt` (capturando lugares libertados por reembolso) e disparar alertas urgentes via **Telegram**, **ntfy.sh** e **desktop** assim que conseguir entrar e bloquear o lugar durante 15 minutos.

## Fluxo Real Validado na `cp.pt`

1. Resolver automaticamente os códigos das estações (`CP_ORIGIN` e `CP_DESTINATION`, ex: `Aveiro` -> `94-38000`, `Lisboa Oriente` -> `94-31039`, `Pinhal Novo` -> `94-68007`) através do catálogo oficial `/travel-api/stations` e abrir `/pt/resultado-pesquisa` com a sessão `auth.json` em **Chromium visível** (`HEADLESS=false`).
2. Localizar o comboio alvo pelo **número exato do comboio** (`CP_TRAIN_NUMBER`, ex: `IC620` ou `620`) diretamente na resposta `/travel-api/journeys` (totalmente imune a atrasos/alterações de hora).
3. Executar a sequência de 4 passos:
   - **Passo 1**: Clicar em **Selecionar ida** (se ainda não estiver selecionado).
   - **Passo 2**: Clicar em **Comprar** na barra inferior (evitando o ícone verde de chat sobreposto).
   - **Passo 3**: No modal *Preferências de viagem*, marcar a checkbox **Confirmo que:**.
   - **Passo 4**: Clicar em **Avançar para compra**.
4. Avaliar a resposta:
   - **Esgotado (`WS:RES:9XX|116`)**: fecha o alerta vermelho, aguarda intervalo aleatório com jitter (`POLL_MIN_SECONDS`–`POLL_MAX_SECONDS`) e repete infinitamente (com backoff automático caso a API devolva HTTP `429`/`503`).
   - **Entrou na página seguinte (SUCESSO)**: o lugar fica bloqueado por **15 minutos** na sessão do browser! O bot restaura a janela do browser (que corre minimizada em segundo plano sem roubar foco), guarda screenshot, envia notificação **urgente** via Telegram / `ntfy.sh` + alerta sonoro no PC, e **mantém o browser aberto** nessa página para o utilizador concluir manualmente com o Passe Ferroviário Verde.

## Arquitetura do Projeto

```text
bot_bilhete_cp/
├── PLAN.md              # Este plano e estado das fases
├── .gitignore           # Exclui .env, auth.json, .venv, screenshots, logs
├── .env.example         # Template de variáveis de ambiente
├── .env                 # Configuração do comboio alvo e tópico ntfy (não versionado)
├── requirements.txt     # playwright, httpx, python-dotenv
├── auth.json            # Cookies/sessão guardada pelo Playwright (gerado pelo login_setup.py)
├── login_setup.py       # Login manual na conta myCP e gravação de auth.json
├── config.py            # Carrega e valida variáveis do .env
├── notifier.py          # Envia alertas instantâneos via ntfy.sh (Priority: urgent)
├── monitor.py           # Motor Playwright dos 4 cliques + deteção WS:RES:9XX|116 vs entrada
├── main.py              # Orquestrador: loop infinito com jitter, retries, alertas e pausa com browser aberto
└── screenshots/         # Screenshots de sucesso e de erro para depuração
```

## Estado das Fases

- [x] **Fase 1 — Setup e Notificações** (`config.py`, `notifier.py`, `.venv`, Playwright Chromium, teste real `ntfy.sh`).
- [x] **Fase 2 — Sessão Persistente** (`login_setup.py` e `auth.json` autenticado na conta `myCP`).
- [x] **Fase 0 — Mapeamento do Fluxo Real** (URL `/pt/resultado-pesquisa`, 4 botões/passos e erro `WS:RES:9XX|116`).
- [x] **Fase 3/4 — Motor de Monitorização (`monitor.py`)**: resolução automática de estações (`/stations`), matching imune a atrasos pelo número do comboio (`/journeys`), cliques DOM sem roubar foco em janela minimizada, deteção de `WS:RES:9XX|116`, HTTP `429`/`503` e entrada na página seguinte.
- [x] **Fase 5 — Orquestrador Resiliente (`main.py`)**: loop infinito com jitter, backoff automático de rate-limit, argumentos CLI (`--origin`, `--dest`, `--date`, `--train`), alertas via Telegram / `ntfy.sh` / desktop e restauro automático do browser durante os 15 minutos.
