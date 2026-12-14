"""Fase 0: Captura automática de endpoints API (XHR/Fetch) e seletores DOM reais no cp.pt.

Abre o Chromium em modo visível (reutilizando auth.json se existir), regista em tempo real
todas as chamadas JSON à API da CP e os seletores CSS dos elementos clicados enquanto fazes:
  1) uma pesquisa de comboios (com lugares disponíveis e/ou esgotados), e
  2) uma simulação de reserva com Passe Ferroviário Verde ATÉ ao botão final (SEM confirmar!).

No fim guarda um relatório limpo (sem cookies/tokens/passwords) em phase0_capture.json.
"""

from __future__ import annotations

import json
import re
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Response, sync_playwright

from config import load_config

CP_HOME_URL = "https://www.cp.pt/pt"
OUTPUT_PATH = Path("phase0_capture.json")

SENSITIVE_KEY_PATTERN = re.compile(
    r"(password|passwd|pwd|token|secret|authorization|cookie|email|e-mail|nif|taxid|iban|phone|telemovel|mobile|birthdate|dateofbirth|cardnumber|numerocartao|cartao_cp|documentnumber|passport|morada|address)",
    re.IGNORECASE,
)

IGNORED_URL_SUBSTRINGS = (
    "/bei/getLogoImage",
    "/bei/getNavigationMenu",
    "/bei/getFooterMenu",
    "/locales/",
    "/fe-config.json",
    "/fe-redirects.json",
    "/assets/",
)

INTERACTION_RECORDER_JS = r"""
(() => {
  if (window.__cpPhase0Hooked) return;
  window.__cpPhase0Hooked = true;

  function buildCssPath(el) {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return '#' + CSS.escape(el.id);
    const parts = [];
    let cur = el;
    let depth = 0;
    while (cur && cur.nodeType === 1 && depth < 5) {
      let part = cur.tagName.toLowerCase();
      if (cur.id) {
        parts.unshift('#' + CSS.escape(cur.id));
        break;
      }
      const dt = cur.getAttribute('data-testid') || cur.getAttribute('data-test') || cur.getAttribute('data-cy');
      if (dt) {
        parts.unshift(`${part}[data-testid="${dt}"]`);
        break;
      }
      const cls = Array.from(cur.classList || []).slice(0, 2);
      if (cls.length) {
        part += '.' + cls.map(c => CSS.escape(c)).join('.');
      }
      parts.unshift(part);
      cur = cur.parentElement;
      depth++;
    }
    return parts.join(' > ');
  }

  function snapshotElement(target, eventType) {
    const el = target.closest('button, a, input, select, textarea, [role="button"], [role="option"], [role="combobox"], label') || target;
    if (!el || el.nodeType !== 1) return;
    const tag = el.tagName.toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    const isSensitiveInput = inputType === 'password';
    const dataAttrs = {};
    for (const attr of Array.from(el.attributes || [])) {
      if (attr.name.startsWith('data-') || attr.name.startsWith('aria-')) {
        dataAttrs[attr.name] = attr.value.slice(0, 120);
      }
    }
    const payload = {
      event: eventType,
      url: location.href,
      tag,
      id: el.id || null,
      name: el.getAttribute('name') || null,
      type: inputType || null,
      role: el.getAttribute('role') || null,
      placeholder: el.getAttribute('placeholder') || null,
      classes: Array.from(el.classList || []),
      text: isSensitiveInput ? '<redacted>' : (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 140),
      cssPath: buildCssPath(el),
      attrs: dataAttrs,
    };
    if (window.__recordCpInteraction) {
      window.__recordCpInteraction(payload);
    }
  }

  document.addEventListener('click', (e) => snapshotElement(e.target, 'click'), true);
  document.addEventListener('change', (e) => snapshotElement(e.target, 'change'), true);
})();
"""


def _sanitize_value(data: Any, depth: int = 0) -> Any:
    """Remove dados sensíveis e limita profundidade/tamanho de listas grandes."""
    if depth > 7:
        return "<max_depth>"
    if isinstance(data, dict):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            if SENSITIVE_KEY_PATTERN.search(str(k)):
                cleaned[k] = "<redacted>"
            else:
                cleaned[k] = _sanitize_value(v, depth + 1)
        return cleaned
    if isinstance(data, list):
        limit = 15 if depth <= 2 else 6
        sample = [_sanitize_value(item, depth + 1) for item in data[:limit]]
        if len(data) > limit:
            sample.append(f"... (+{len(data) - limit} itens omitidos)")
        return sample
    if isinstance(data, str) and len(data) > 400:
        return data[:400] + "...<truncated>"
    return data


def _is_relevant_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not (host.endswith("cp.pt") or "cp-" in host or "comboios" in host):
        return False
    return not any(ignored in url for ignored in IGNORED_URL_SUBSTRINGS)


def _try_parse_json(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return raw[:400]


def _wait_for_enter_in_thread(stop_event: threading.Event) -> None:
    try:
        input("\n>> Quando terminares a simulação (ANTES de confirmar a reserva), carrega em ENTER aqui... ")
    except EOFError:
        pass
    finally:
        stop_event.set()


def run_capture(start_url: str = CP_HOME_URL) -> Path:
    config = load_config()
    auth_path = config.auth_state_path

    captured_api_calls: list[dict[str, Any]] = []
    captured_interactions: list[dict[str, Any]] = []
    visited_urls: list[str] = []

    print("=== Fase 0: Reconhecimento do cp.pt ===")
    print(f"A abrir {start_url} no Chromium...")
    print("Faz o seguinte no browser (vais ver os logs [API] e [UI] a aparecer aqui em tempo real):")
    print("  1. Pesquisa um trajeto Intercidades (ex: hoje/amanhã, dentro das 24h do PFV).")
    print("  2. Se houver um comboio esgotado, tenta selecioná-lo e clicar em Comprar (para registar o erro).")
    print("  3. Depois seleciona um comboio DISPONÍVEL e avança com Passe Ferroviário Verde")
    print("     ATÉ ao ecrã final de confirmação (NÃO cliques no botão final de emitir!).")
    print("  4. Volta a este terminal e carrega em ENTER (ou fecha a janela do browser) para gravar.\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context_kwargs: dict[str, object] = {
            "locale": "pt-PT",
            "timezone_id": "Europe/Lisbon",
            "viewport": {"width": 1366, "height": 900},
        }
        if auth_path.exists():
            print(f"[Info] A reutilizar sessão autenticada de {auth_path}.")
            context_kwargs["storage_state"] = str(auth_path)
        else:
            print("[Aviso] auth.json não encontrado. Podes fazer login durante a sessão ou correr login_setup.py primeiro.")

        context = browser.new_context(**context_kwargs)

        def on_interaction(payload: dict[str, Any]) -> None:
            payload["ts"] = datetime.now(timezone.utc).isoformat()
            captured_interactions.append(payload)
            label = payload.get("text") or payload.get("placeholder") or payload.get("id") or payload.get("cssPath")
            print(f"  [UI {payload['event']}] <{payload['tag']}> {label}  ({payload['cssPath']})", flush=True)

        context.expose_function("__recordCpInteraction", on_interaction)
        context.add_init_script(INTERACTION_RECORDER_JS)

        def on_response(response: Response) -> None:
            req = response.request
            if req.resource_type not in {"xhr", "fetch"}:
                return
            url = response.url
            if not _is_relevant_url(url):
                return
            content_type = response.headers.get("content-type", "")
            body_preview: Any = None
            if "json" in content_type.lower():
                try:
                    body_preview = _sanitize_value(response.json())
                except Exception as exc:
                    body_preview = f"<json_parse_error: {exc}>"
            else:
                try:
                    txt = response.text()
                    body_preview = _sanitize_value(_try_parse_json(txt))
                except Exception:
                    body_preview = f"<non-json: {content_type}>"

            req_body = _sanitize_value(_try_parse_json(req.post_data))
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "method": req.method,
                "url": url,
                "status": response.status,
                "content_type": content_type,
                "request_body": req_body,
                "response_sample": body_preview,
            }
            captured_api_calls.append(entry)
            print(f"  [API {req.method} {response.status}] {url}", flush=True)

        def attach_page(p_obj: Any) -> None:
            p_obj.on("response", on_response)
            p_obj.on(
                "framenavigated",
                lambda frame: visited_urls.append(frame.url)
                if frame == p_obj.main_frame and (not visited_urls or visited_urls[-1] != frame.url)
                else None,
            )

        context.on("page", attach_page)
        page = context.new_page()
        attach_page(page)
        page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)

        stop_event = threading.Event()
        input_thread = threading.Thread(target=_wait_for_enter_in_thread, args=(stop_event,), daemon=True)
        input_thread.start()

        # Mantém o event loop síncrono do Playwright ativo para processar responses e clicks em tempo real!
        try:
            while not stop_event.is_set():
                if not context.pages:
                    break
                try:
                    context.pages[-1].wait_for_timeout(250)
                except Exception:
                    break
        except KeyboardInterrupt:
            print("\nInterrompido pelo utilizador; a guardar captura...")

        active_pages = context.pages
        final_url = active_pages[-1].url if active_pages else (visited_urls[-1] if visited_urls else start_url)
        try:
            browser.close()
        except Exception:
            pass

    report = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "final_url": final_url,
        "visited_urls": visited_urls,
        "api_calls_count": len(captured_api_calls),
        "interactions_count": len(captured_interactions),
        "api_calls": captured_api_calls,
        "interactions": captured_interactions,
    }
    OUTPUT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nCaptura guardada em: {OUTPUT_PATH.resolve()}")
    print(f"  - URLs visitados: {len(visited_urls)}")
    print(f"  - Chamadas API (XHR/Fetch): {len(captured_api_calls)}")
    print(f"  - Interações UI capturadas: {len(captured_interactions)}")
    return OUTPUT_PATH


if __name__ == "__main__":
    url_arg = sys.argv[1] if len(sys.argv) > 1 else CP_HOME_URL
    run_capture(url_arg)
