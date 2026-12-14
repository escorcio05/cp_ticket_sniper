"""Carregamento e validação de configurações do bot monitor CP."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

PLACEHOLDER_NTFY_TOPIC = "substitui-por-um-topico-privado-aleatorio"
TRAIN_SPEC_RE = re.compile(r"^\s*([A-Za-z]{1,3})?\s*[- ]?\s*(\d{1,6})\s*$")


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "sim", "on"}


def _parse_float(value: str | None, default: float, var_name: str) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        return float(value.strip())
    except ValueError as exc:
        raise ValueError(f"Variável {var_name} inválida: '{value}' (esperado número).") from exc


def _parse_int(value: str | None, default: int, var_name: str) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"Variável {var_name} inválida: '{value}' (esperado inteiro).") from exc


def parse_train_spec(spec: str) -> tuple[str | None, str]:
    """Extrai (serviço_opcional, numero_comboio) de strings como 'IC620', 'IC 620' ou '620'."""
    m = TRAIN_SPEC_RE.match(spec or "")
    if not m:
        raise ValueError(
            f"CP_TRAIN_NUMBER inválido: '{spec}'. Usa um número como 'IC620', 'IC 620' ou '620'."
        )
    service = m.group(1).upper() if m.group(1) else None
    number = str(int(m.group(2)))  # normaliza zeros à esquerda
    return service, number


@dataclass(frozen=True)
class Config:
    # Conta CP (opcional se a sessão for criada manualmente em auth.json)
    cp_email: str
    cp_password: str

    # Passe Ferroviário Verde / Passageiro (opcional/informativo)
    cp_card_number: str
    passenger_name: str
    passenger_id: str

    # Comboio alvo (origem + destino + data + número do comboio)
    origin: str
    destination: str
    travel_date: str  # YYYY-MM-DD
    train_number: str  # ex: "IC620" ou "620"
    travel_class: str  # "2" para 2.ª classe / Turística

    # Notificações (ntfy.sh e/ou Telegram)
    ntfy_base_url: str
    ntfy_topic: str
    ntfy_token: str
    telegram_bot_token: str
    telegram_chat_id: str

    # Execução e monitorização
    poll_min_seconds: float
    poll_max_seconds: float
    reload_every_attempts: int
    headless: bool
    dry_run: bool
    auth_state_path: Path
    screenshots_dir: Path

    def with_overrides(self, **kwargs: object) -> Config:
        return replace(self, **kwargs)

    def parsed_train(self) -> tuple[str | None, str]:
        return parse_train_spec(self.train_number)

    def has_ntfy(self) -> bool:
        return bool(self.ntfy_topic and self.ntfy_topic != PLACEHOLDER_NTFY_TOPIC)

    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    def validate_ntfy(self) -> None:
        if not self.has_ntfy() and not self.has_telegram():
            raise ValueError(
                "Configura pelo menos NTFY_TOPIC ou TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID no ficheiro .env."
            )
        if self.has_ntfy() and not self.ntfy_base_url.startswith(("http://", "https://")):
            raise ValueError(f"NTFY_BASE_URL inválido: '{self.ntfy_base_url}'.")

    def validate_monitor(self) -> None:
        missing: list[str] = []
        if not self.origin:
            missing.append("CP_ORIGIN")
        if not self.destination:
            missing.append("CP_DESTINATION")
        if not self.travel_date:
            missing.append("CP_TRAVEL_DATE")
        if not self.train_number:
            missing.append("CP_TRAIN_NUMBER")
        if missing:
            raise ValueError(f"Faltam variáveis obrigatórias no .env: {', '.join(missing)}.")

        try:
            datetime.strptime(self.travel_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"CP_TRAVEL_DATE inválido: '{self.travel_date}' (esperado YYYY-MM-DD, ex: 2026-12-14)."
            ) from exc

        parse_train_spec(self.train_number)

        if self.travel_class not in {"1", "2"}:
            raise ValueError(f"CP_TRAVEL_CLASS inválido: '{self.travel_class}' (esperado '1' ou '2').")
        if self.poll_min_seconds <= 0 or self.poll_max_seconds <= 0:
            raise ValueError("POLL_MIN_SECONDS e POLL_MAX_SECONDS devem ser positivos.")
        if self.poll_min_seconds > self.poll_max_seconds:
            raise ValueError("POLL_MIN_SECONDS não pode ser superior a POLL_MAX_SECONDS.")
        if self.reload_every_attempts < 1:
            raise ValueError("RELOAD_EVERY_ATTEMPTS deve ser >= 1.")

    def target_summary(self) -> str:
        return (
            f"Comboio {self.train_number} | {self.origin} -> {self.destination} | "
            f"{self.travel_date} | Classe {self.travel_class}"
        )


def load_config(env_file: str | Path | None = None) -> Config:
    """Carrega variáveis do .env e devolve uma instância de Config."""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        load_dotenv(override=False)

    return Config(
        cp_email=os.getenv("CP_EMAIL", "").strip(),
        cp_password=os.getenv("CP_PASSWORD", "").strip(),
        cp_card_number=os.getenv("CP_CARD_NUMBER", "").strip(),
        passenger_name=os.getenv("CP_PASSENGER_NAME", "").strip(),
        passenger_id=os.getenv("CP_PASSENGER_ID", "").strip(),
        origin=os.getenv("CP_ORIGIN", "").strip(),
        destination=os.getenv("CP_DESTINATION", "").strip(),
        travel_date=os.getenv("CP_TRAVEL_DATE", "").strip(),
        train_number=os.getenv("CP_TRAIN_NUMBER", "").strip(),
        travel_class=os.getenv("CP_TRAVEL_CLASS", "2").strip() or "2",
        ntfy_base_url=os.getenv("NTFY_BASE_URL", "https://ntfy.sh").strip().rstrip("/"),
        ntfy_topic=os.getenv("NTFY_TOPIC", "").strip(),
        ntfy_token=os.getenv("NTFY_TOKEN", "").strip(),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        poll_min_seconds=_parse_float(os.getenv("POLL_MIN_SECONDS"), 15.0, "POLL_MIN_SECONDS"),
        poll_max_seconds=_parse_float(os.getenv("POLL_MAX_SECONDS"), 30.0, "POLL_MAX_SECONDS"),
        reload_every_attempts=_parse_int(os.getenv("RELOAD_EVERY_ATTEMPTS"), 15, "RELOAD_EVERY_ATTEMPTS"),
        headless=_parse_bool(os.getenv("HEADLESS"), False),
        dry_run=_parse_bool(os.getenv("DRY_RUN"), True),
        auth_state_path=Path(os.getenv("AUTH_STATE_PATH", "auth.json").strip() or "auth.json"),
        screenshots_dir=Path(os.getenv("SCREENSHOTS_DIR", "screenshots").strip() or "screenshots"),
    )


if __name__ == "__main__":
    cfg = load_config()
    print("Configuração carregada:")
    print(f"  Alvo: {cfg.target_summary()}")
    print(f"  Polling: {cfg.poll_min_seconds:.1f}s - {cfg.poll_max_seconds:.1f}s (reload a cada {cfg.reload_every_attempts})")
    print(f"  Headless: {cfg.headless}")
    print(f"  Sessão: {cfg.auth_state_path} | Screenshots: {cfg.screenshots_dir}")
    print(f"  ntfy: {cfg.ntfy_base_url}/{cfg.ntfy_topic or '<vazio>'}")
