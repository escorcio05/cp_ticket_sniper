"""Fase 2: Abre o Chromium em modo visível para login manual na CP e guarda auth.json."""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from config import load_config

CP_HOME_URL = "https://www.cp.pt/passageiros/pt"


def run_login_setup(start_url: str = CP_HOME_URL) -> Path:
    config = load_config()
    auth_path = config.auth_state_path

    print("=== Configuração de Sessão CP (Fase 2) ===")
    print(f"A abrir {start_url} no Chromium...")
    print("1. Aceita os cookies se aparecer o banner.")
    print("2. Faz login manualmente na tua conta myCP.")
    print("3. Confirma que ficaste com a sessão iniciada.")
    print("4. Volta a este terminal e carrega em ENTER para guardar a sessão.\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context_kwargs: dict[str, object] = {
            "locale": "pt-PT",
            "timezone_id": "Europe/Lisbon",
            "viewport": {"width": 1366, "height": 900},
        }
        if auth_path.exists():
            print(f"[Info] A carregar sessão existente de {auth_path} para renovação...")
            context_kwargs["storage_state"] = str(auth_path)

        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)

        try:
            input(">> Quando tiveres concluído o login no browser, carrega em ENTER aqui... ")
        except KeyboardInterrupt:
            print("\nCancelado pelo utilizador. Sessão não guardada.")
            browser.close()
            raise SystemExit(1)

        active_pages = context.pages
        current_url = active_pages[-1].url if active_pages else page.url
        auth_path.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(auth_path))
        browser.close()

    print(f"\nSessão guardada com sucesso em: {auth_path.resolve()}")
    print(f"URL final no momento da gravação: {current_url}")
    return auth_path


if __name__ == "__main__":
    url_arg = sys.argv[1] if len(sys.argv) > 1 else CP_HOME_URL
    run_login_setup(url_arg)
