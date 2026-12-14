"""Envio de alertas instantâneos via Telegram, ntfy.sh e alerta local no PC."""

from __future__ import annotations

import argparse
import logging
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterable

import httpx

from config import Config, load_config

logger = logging.getLogger(__name__)

PRIORITY_MAP: dict[str, int] = {
    "min": 1,
    "low": 2,
    "default": 3,
    "high": 4,
    "urgent": 5,
    "max": 5,
}


def notify_desktop(title: str, message: str, *, urgent: bool = False) -> None:
    """Mostra uma notificação no desktop Linux e toca um som de alerta."""
    notify_bin = shutil.which("notify-send")
    if notify_bin:
        urgency = "critical" if urgent else "normal"
        try:
            subprocess.Popen(
                [notify_bin, "-u", urgency, "-a", "Bot CP", title, message],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    if urgent:
        canberra = shutil.which("canberra-gtk-play")
        if canberra:
            try:
                subprocess.Popen(
                    [
                        "bash",
                        "-c",
                        "for i in 1 2 3; do canberra-gtk-play -i alarm-clock-elapsed 2>/dev/null || "
                        "canberra-gtk-play -i complete 2>/dev/null; sleep 0.4; done",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass


class Notifier:
    """Envia alertas por Telegram (recomendado para iOS), ntfy.sh e/ou alerta local no PC."""

    def __init__(
        self,
        topic: str = "",
        base_url: str = "https://ntfy.sh",
        token: str = "",
        telegram_bot_token: str = "",
        telegram_chat_id: str = "",
        timeout: float = 10.0,
    ) -> None:
        self.topic = topic.strip()
        self.base_url = base_url.strip().rstrip("/")
        self.token = token.strip()
        self.telegram_bot_token = telegram_bot_token.strip()
        self.telegram_chat_id = telegram_chat_id.strip()
        self.timeout = timeout

    @classmethod
    def from_config(cls, config: Config) -> Notifier:
        config.validate_ntfy()
        return cls(
            topic=config.ntfy_topic if config.has_ntfy() else "",
            base_url=config.ntfy_base_url,
            token=config.ntfy_token,
            telegram_bot_token=config.telegram_bot_token if config.has_telegram() else "",
            telegram_chat_id=config.telegram_chat_id if config.has_telegram() else "",
        )

    def _send_ntfy(
        self,
        message: str,
        *,
        title: str,
        prio_key: str,
        tags: Iterable[str] | None,
        click_url: str | None,
    ) -> bool:
        if not self.topic:
            return False

        payload: dict[str, object] = {
            "topic": self.topic,
            "title": title,
            "message": message,
            "priority": PRIORITY_MAP[prio_key],
        }
        if tags:
            payload["tags"] = list(tags)
        if click_url:
            payload["click"] = click_url

        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        try:
            response = httpx.post(
                self.base_url,
                json=payload,
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            logger.info("Notificação enviada via ntfy (prioridade=%s, título=%s).", prio_key, title)
            return True
        except httpx.HTTPError as exc:
            logger.error("Falha ao enviar notificação ntfy: %s", exc)
            return False

    def _send_telegram(self, message: str, *, title: str, urgent: bool) -> bool:
        if not (self.telegram_bot_token and self.telegram_chat_id):
            return False

        prefix = "🚨 " if urgent else "🚆 "
        text = f"{prefix}{title}\n\n{message}"
        url = f"https://api.telegram.org/bot{self.telegram_bot_token}/sendMessage"
        payload = {
            "chat_id": self.telegram_chat_id,
            "text": text,
            "disable_notification": False,
        }
        try:
            response = httpx.post(url, json=payload, timeout=self.timeout)
            response.raise_for_status()
            logger.info("Notificação enviada via Telegram (chat_id=%s).", self.telegram_chat_id)
            return True
        except httpx.HTTPError as exc:
            logger.error("Falha ao enviar notificação Telegram: %s", exc)
            return False

    def send(
        self,
        message: str,
        *,
        title: str = "Bot CP",
        priority: str = "default",
        tags: Iterable[str] | None = None,
        click_url: str | None = None,
        desktop: bool = False,
    ) -> bool:
        prio_key = priority.strip().lower()
        if prio_key not in PRIORITY_MAP:
            raise ValueError(
                f"Prioridade inválida: '{priority}'. Usa uma de: {', '.join(PRIORITY_MAP)}."
            )

        urgent = prio_key in {"urgent", "max"}
        if desktop or urgent:
            notify_desktop(title, message, urgent=urgent)

        results: list[bool] = []
        if self.telegram_bot_token and self.telegram_chat_id:
            results.append(self._send_telegram(message, title=title, urgent=urgent))
        if self.topic:
            results.append(
                self._send_ntfy(
                    message,
                    title=title,
                    prio_key=prio_key,
                    tags=tags,
                    click_url=click_url,
                )
            )
        return any(results)

    def send_urgent(
        self,
        message: str,
        *,
        title: str = "CP: Ação Urgente!",
        tags: Iterable[str] | None = ("train", "rotating_light"),
        click_url: str | None = None,
    ) -> bool:
        return self.send(
            message,
            title=title,
            priority="urgent",
            tags=tags,
            click_url=click_url,
            desktop=True,
        )

    def send_info(
        self,
        message: str,
        *,
        title: str = "Bot CP",
        tags: Iterable[str] | None = ("train",),
    ) -> bool:
        return self.send(message, title=title, priority="default", tags=tags)

    def send_error(
        self,
        message: str,
        *,
        title: str = "Bot CP: Erro",
        tags: Iterable[str] | None = ("warning",),
    ) -> bool:
        return self.send(message, title=title, priority="high", tags=tags)


def _save_telegram_chat_id_to_env(chat_id: str, env_path: Path = Path(".env")) -> None:
    if not env_path.exists():
        return
    content = env_path.read_text(encoding="utf-8")
    if re.search(r"^TELEGRAM_CHAT_ID=.*$", content, flags=re.MULTILINE):
        updated = re.sub(
            r"^TELEGRAM_CHAT_ID=.*$",
            f"TELEGRAM_CHAT_ID={chat_id}",
            content,
            flags=re.MULTILINE,
        )
    else:
        updated = content.rstrip() + f"\nTELEGRAM_CHAT_ID={chat_id}\n"
    env_path.write_text(updated, encoding="utf-8")


def setup_telegram() -> int:
    """Descobre automaticamente o TELEGRAM_CHAT_ID após enviares /start ao teu bot."""
    config = load_config()
    token = config.telegram_bot_token
    if not token:
        logger.error(
            "Define primeiro TELEGRAM_BOT_TOKEN no ficheiro .env (cria o bot no @BotFather no Telegram)."
        )
        return 1

    url = f"https://api.telegram.org/bot{token}/getUpdates"
    try:
        resp = httpx.get(url, timeout=10.0)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.error("Erro ao contactar a API do Telegram: %s", exc)
        return 1

    updates = data.get("result") or []
    chat_id = None
    for upd in reversed(updates):
        msg = upd.get("message") or upd.get("edited_message") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            chat_id = str(chat["id"])
            break

    if not chat_id:
        logger.error(
            "Nenhuma mensagem encontrada! Abre o teu bot no Telegram, envia '/start' (ou 'ola') "
            "e volta a correr: .venv/bin/python notifier.py --telegram-setup"
        )
        return 1

    _save_telegram_chat_id_to_env(chat_id)
    print(f"TELEGRAM_CHAT_ID={chat_id} detetado e guardado automaticamente no .env!")

    notifier = Notifier(telegram_bot_token=token, telegram_chat_id=chat_id)
    ok = notifier.send_urgent(
        "Telegram configurado com sucesso! Da próxima vez que abrir lugar na CP, vais receber aqui na hora.",
        title="Teste Bot CP (Telegram)",
    )
    if not ok:
        return 1
    print("Mensagem de teste enviada para o teu Telegram!")
    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(description="Testa e configura alertas via Telegram / ntfy.sh / PC.")
    parser.add_argument(
        "--test",
        action="store_true",
        help="Envia uma notificação de teste com prioridade máxima (urgent).",
    )
    parser.add_argument(
        "--telegram-setup",
        action="store_true",
        help="Deteta automaticamente o teu TELEGRAM_CHAT_ID após enviares /start ao bot e envia um teste.",
    )
    parser.add_argument(
        "--message",
        default="Teste do Bot CP! Se tocou no telemóvel e no PC, os alertas estão prontos.",
        help="Mensagem personalizada para o teste.",
    )
    parser.add_argument(
        "--priority",
        default="urgent",
        choices=sorted(PRIORITY_MAP.keys()),
        help="Prioridade da notificação (padrão: urgent).",
    )
    args = parser.parse_args()

    if args.telegram_setup:
        return setup_telegram()

    if not args.test:
        parser.print_help()
        return 0

    try:
        config = load_config()
        notifier = Notifier.from_config(config)
    except ValueError as exc:
        logger.error("Erro de configuração: %s", exc)
        return 1

    ok = notifier.send(
        args.message,
        title="Teste Bot CP (PFV)",
        priority=args.priority,
        tags=("train", "bell"),
        desktop=True,
    )
    if not ok:
        return 1

    channels = []
    if config.has_telegram():
        channels.append("Telegram")
    if config.has_ntfy():
        channels.append(f"ntfy ({config.ntfy_topic})")
    print(f"Notificação enviada com sucesso via: {', '.join(channels)} + alerta no PC!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
