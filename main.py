"""Orquestrador principal: monitoriza continuamente um comboio na CP até conseguir entrar
na página seguinte a 'Avançar para compra' (bloqueio de 15 min) e envia alerta urgente via ntfy.sh.
"""

from __future__ import annotations

import argparse
import logging
import random
import sys
import time

from config import Config, load_config
from monitor import AttemptStatus, CPMonitor
from notifier import Notifier

logger = logging.getLogger("cp_bot")


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _sleep_responsive(monitor: CPMonitor, seconds: float) -> None:
    """Espera mantendo o browser Playwright responsivo e permitindo Ctrl+C imediato."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        remaining_ms = int(min(0.25, max(0.05, end - time.monotonic())) * 1000)
        try:
            monitor.page.wait_for_timeout(remaining_ms)
        except Exception:
            time.sleep(remaining_ms / 1000.0)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Monitoriza um comboio esgotado na CP repetindo: "
            "Selecionar ida -> Comprar -> Confirmo -> Avançar para compra, "
            "até conseguir entrar e prender o lugar por 15 minutos."
        )
    )
    parser.add_argument("--origin", help="Estação de origem (ex: Aveiro).")
    parser.add_argument("--dest", "--destination", dest="destination", help="Estação de destino (ex: Lisboa Oriente).")
    parser.add_argument("--date", dest="travel_date", help="Data da viagem YYYY-MM-DD (ex: 2026-12-14).")
    parser.add_argument("--train", dest="train_number", help="Número do comboio (ex: IC620 ou 620).")
    parser.add_argument("--class", dest="travel_class", help="Classe: 1 ou 2 (padrão: 2).")
    parser.add_argument("--min-wait", type=float, help="Intervalo mínimo em segundos entre tentativas.")
    parser.add_argument("--max-wait", type=float, help="Intervalo máximo em segundos entre tentativas.")
    parser.add_argument("--once", action="store_true", help="Executa apenas 1 tentativa e termina (para testes).")
    parser.add_argument("--no-notify", action="store_true", help="Desativa envio de notificações ntfy.")
    return parser.parse_args()


def _build_runtime_config(args: argparse.Namespace) -> Config:
    cfg = load_config()
    overrides: dict[str, object] = {}
    if args.origin is not None:
        overrides["origin"] = args.origin.strip()
    if args.destination is not None:
        overrides["destination"] = args.destination.strip()
    if args.travel_date is not None:
        overrides["travel_date"] = args.travel_date.strip()
    if args.train_number is not None:
        overrides["train_number"] = args.train_number.strip()
    if args.travel_class is not None:
        overrides["travel_class"] = args.travel_class.strip()
    if args.min_wait is not None:
        overrides["poll_min_seconds"] = args.min_wait
    if args.max_wait is not None:
        overrides["poll_max_seconds"] = args.max_wait
    if overrides:
        cfg = cfg.with_overrides(**overrides)
    return cfg


def run() -> int:
    _setup_logging()
    args = _parse_args()

    try:
        config = _build_runtime_config(args)
        config.validate_monitor()
    except ValueError as exc:
        logger.error("Configuração inválida: %s", exc)
        return 1

    notifier: Notifier | None = None
    if not args.no_notify:
        try:
            notifier = Notifier.from_config(config)
        except ValueError as exc:
            logger.error("Erro na configuração do ntfy: %s (ou usa --no-notify para testar).", exc)
            return 1

    if config.headless:
        logger.warning(
            "HEADLESS=true está ativo! Recomenda-se HEADLESS=false para o browser ficar visível "
            "no ecrã quando o lugar ficar retido durante 15 minutos."
        )

    logger.info("=== Bot Monitor CP iniciado ===")
    logger.info("Alvo: %s", config.target_summary())
    logger.info(
        "Intervalo aleatório: %.1fs–%.1fs | Reload a cada %d tentativas | Notificações: %s",
        config.poll_min_seconds,
        config.poll_max_seconds,
        config.reload_every_attempts,
        "ativas" if notifier else "desativadas",
    )

    monitor = CPMonitor(config)
    attempt = 0
    consecutive_errors = 0
    rate_limit_streak = 0
    force_reload_next = False
    keep_open_for_user = False

    try:
        monitor.start()

        while True:
            attempt += 1
            should_reload = force_reload_next or (
                attempt > 1 and (attempt - 1) % config.reload_every_attempts == 0
            )
            force_reload_next = False

            result = monitor.attempt_enter(force_reload=should_reload)

            if result.status == AttemptStatus.ENTERED_CHECKOUT:
                monitor.restore_window()
                print("\a", end="", flush=True)
                logger.info("=" * 68)
                logger.info("SUCESSO na tentativa #%d! %s", attempt, result.message)
                logger.info("URL atual: %s", result.url)
                if result.screenshot_path:
                    logger.info("Screenshot: %s", result.screenshot_path)
                logger.info("=" * 68)

                if notifier:
                    notifier.send_urgent(
                        (
                            f"LUGAR RETIDO POR 15 MINUTOS!\n"
                            f"Comboio {config.train_number} ({config.origin} -> {config.destination}, {config.travel_date}) "
                            f"entrou na página de compra.\n"
                            f"Vai já ao browser concluir com o Passe Ferroviário Verde!\n"
                            f"URL: {result.url}"
                        ),
                        title=f"CP: Lugar disponível ({config.train_number})!",
                        tags=("train", "rotating_light", "tada"),
                    )

                keep_open_for_user = True
                monitor.wait_until_user_finishes()
                return 0

            if result.status == AttemptStatus.SOLD_OUT:
                consecutive_errors = 0
                rate_limit_streak = 0
                if args.once:
                    logger.info("Tentativa #%d | Sem lugares: %s (--once ativo, a terminar).", attempt, result.message)
                    return 0
                wait_s = random.uniform(config.poll_min_seconds, config.poll_max_seconds)
                logger.info(
                    "Tentativa #%d | Sem lugares (%s). Nova tentativa em %.1fs...",
                    attempt,
                    result.message,
                    wait_s,
                )
                _sleep_responsive(monitor, wait_s)
                continue

            if result.status == AttemptStatus.RATE_LIMITED:
                rate_limit_streak += 1
                force_reload_next = True
                backoff_s = min(300.0, 60.0 * rate_limit_streak)
                logger.warning(
                    "Tentativa #%d | %s Pausa automática de %.0fs para deixar o limite da CP aliviar...",
                    attempt,
                    result.message,
                    backoff_s,
                )
                if notifier and rate_limit_streak == 1:
                    notifier.send_error(
                        f"A CP limitou temporariamente os pedidos ({result.message}). "
                        f"O bot vai pausar {int(backoff_s)}s e retomar automaticamente.",
                        title="Bot CP: Pausa por limite de pedidos",
                    )
                if args.once:
                    return 1
                _sleep_responsive(monitor, backoff_s)
                continue

            if result.status == AttemptStatus.SESSION_EXPIRED:
                logger.error("Tentativa #%d | %s", attempt, result.message)
                if notifier:
                    notifier.send_error(
                        f"A sessão myCP expirou na tentativa #{attempt}. Corre login_setup.py para renovar.",
                        title="Bot CP: Sessão expirada",
                    )
                return 2

            # TRAIN_NOT_FOUND ou ERROR (também pode indicar bloqueio temporário silencioso)
            consecutive_errors += 1
            force_reload_next = True
            logger.warning(
                "Tentativa #%d | %s (%s)%s",
                attempt,
                result.status.value,
                result.message,
                f" [screenshot: {result.screenshot_path}]" if result.screenshot_path else "",
            )

            if notifier and consecutive_errors == 3:
                notifier.send_error(
                    f"3 erros consecutivos (tentativa #{attempt}): {result.message}",
                    title="Bot CP: Atenção (erros repetidos)",
                )

            if args.once:
                return 1

            # Se falhar 2+ vezes seguidas, faz uma pausa mais longa (30s..120s) para não agravar rate-limit
            if consecutive_errors >= 2:
                wait_s = min(120.0, 30.0 * consecutive_errors)
                logger.warning("Erros consecutivos (%d): pausa de segurança de %.0fs antes do reload...", consecutive_errors, wait_s)
            else:
                wait_s = random.uniform(config.poll_min_seconds, config.poll_max_seconds)
                logger.info("A tentar novamente após reload em %.1fs...", wait_s)
            _sleep_responsive(monitor, wait_s)

    except KeyboardInterrupt:
        logger.info("Interrompido pelo utilizador (Ctrl+C). A terminar de forma limpa...")
        return 0
    finally:
        if not keep_open_for_user:
            monitor.close()
        else:
            monitor.close()


if __name__ == "__main__":
    sys.exit(run())
