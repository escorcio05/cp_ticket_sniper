"""Motor Playwright para verificar disponibilidade na página de resultados da CP.

Executa os 4 passos na página `/resultado-pesquisa`:
  1. Selecionar ida (no comboio alvo, identificado por hora programada e serviço)
  2. Comprar (na barra inferior)
  3. Marcar checkbox 'Confirmo que' no modal de preferências
  4. Avançar para compra

Classifica o resultado em:
  - ENTERED_CHECKOUT: entrou na página seguinte (lugar retido 15 min no browser aberto)
  - SOLD_OUT: apareceu alerta de falta de lugares (ex: WS:RES:9XX|116)
  - SESSION_EXPIRED: redirecionamento para login
  - TRAIN_NOT_FOUND: comboio alvo não encontrado na lista
  - ERROR: erro inesperado (guarda screenshot)
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from playwright.sync_api import Browser, BrowserContext, Locator, Page, Playwright, Response, sync_playwright

from config import Config

logger = logging.getLogger(__name__)

CP_HOME_URL = "https://www.cp.pt/pt"
CP_RESULTS_BASE = "https://www.cp.pt/pt/resultado-pesquisa"


def _normalize_station(name: str) -> str:
    decomposed = unicodedata.normalize("NFD", name.lower())
    no_accents = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", no_accents).strip()

SELECT_BTN_RE = re.compile(r"^(Selecionar ida|Select outbound)$", re.IGNORECASE)
SELECTED_BTN_RE = re.compile(r"^(Remover seleção|Remove selection)$", re.IGNORECASE)
BUY_BTN_RE = re.compile(r"^(Comprar|Buy)$", re.IGNORECASE)
PROCEED_BTN_RE = re.compile(
    r"^(Avançar para compra|Proceed to purchase|Continue to purchase|Avançar)$",
    re.IGNORECASE,
)
COOKIE_ACCEPT_RE = re.compile(
    r"^(Aceitar(\s+todos|\s+cookies)?|Accept(\s+all|\s+cookies)?|Permitir todos)$",
    re.IGNORECASE,
)
SOLD_OUT_PATTERNS = (
    "ws:res:9xx|116",
    "ws:res:",
    "not enough seats",
    "não existem lugares",
    "nao existem lugares",
    "sem lugares",
    "esgotado",
    "sold out",
    "lugares suficientes",
)
LOGIN_URL_HINTS = ("/login", "/autenticacao", "b2clogin", "/signin", "keycloak", "/oauth")


class AttemptStatus(str, Enum):
    ENTERED_CHECKOUT = "entered_checkout"
    SOLD_OUT = "sold_out"
    RATE_LIMITED = "rate_limited"
    SESSION_EXPIRED = "session_expired"
    TRAIN_NOT_FOUND = "train_not_found"
    ERROR = "error"


@dataclass
class AttemptResult:
    status: AttemptStatus
    message: str
    url: str
    screenshot_path: Path | None = None


class CPMonitor:
    """Mantém uma instância Playwright aberta e executa tentativas de entrada no checkout."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._cookies_handled = False
        self._stations: list[dict[str, Any]] = []
        self._resolved_search_url: str | None = None
        self._latest_journeys: list[dict[str, Any]] = []
        self._journeys_received = False
        self._last_rate_limit_status: int | None = None

    @property
    def page(self) -> Page:
        if self._page is None:
            raise RuntimeError("CPMonitor não foi iniciado. Chama start() primeiro.")
        return self._page

    def start(self) -> None:
        self._pw = sync_playwright().start()
        launch_args = [
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
        ]
        self._browser = self._pw.chromium.launch(
            headless=self.config.headless,
            args=launch_args,
        )
        context_kwargs: dict[str, Any] = {
            "locale": "pt-PT",
            "timezone_id": "Europe/Lisbon",
            "viewport": {"width": 1366, "height": 900},
        }
        if self.config.auth_state_path.exists():
            context_kwargs["storage_state"] = str(self.config.auth_state_path)
            logger.info("Sessão carregada de %s.", self.config.auth_state_path)
        else:
            logger.warning(
                "Ficheiro %s não encontrado. Corre login_setup.py primeiro para usar a conta myCP.",
                self.config.auth_state_path,
            )

        self._context = self._browser.new_context(**context_kwargs)
        self._page = self._context.new_page()
        self._page.set_default_timeout(15_000)
        self._page.on("response", self._on_api_response)

        if not self.config.headless:
            self.minimize_window()

    def _set_window_state(self, state: str) -> None:
        """Minimiza ou restaura a janela do Chromium via CDP sem fechar a sessão."""
        if self._context is None or self._page is None or self.config.headless:
            return
        try:
            cdp = self._context.new_cdp_session(self._page)
            win = cdp.send("Browser.getWindowForTarget")
            cdp.send(
                "Browser.setWindowBounds",
                {"windowId": win["windowId"], "bounds": {"windowState": state}},
            )
            cdp.detach()
        except Exception as exc:
            logger.debug("Não foi possível alterar estado da janela para '%s': %s", state, exc)

    def minimize_window(self) -> None:
        self._set_window_state("minimized")
        logger.info("Janela do browser minimizada em segundo plano (sem roubar foco).")

    def restore_window(self) -> None:
        self._set_window_state("normal")
        try:
            self.page.bring_to_front()
        except Exception:
            pass

    def _on_api_response(self, response: Response) -> None:
        url = response.url
        if "api-gateway.cp.pt" not in url:
            return
        if response.status in (429, 503):
            self._last_rate_limit_status = response.status
            logger.warning("API da CP devolveu HTTP %d em %s", response.status, url)
            return
        if url.endswith("/stations") and response.status == 200:
            try:
                data = response.json()
                if isinstance(data, list) and data:
                    self._stations = data
            except Exception:
                pass
        elif "/journeys" in url and response.request.method == "POST" and response.status == 200:
            try:
                data = response.json()
                if isinstance(data, dict) and "outwardTrip" in data:
                    self._latest_journeys = list(data.get("outwardTrip") or [])
                    self._journeys_received = True
            except Exception:
                pass

    def _find_station(self, query: str) -> tuple[str, str]:
        target_norm = _normalize_station(query)
        exact = [s for s in self._stations if _normalize_station(s.get("designation", "")) == target_norm]
        if exact:
            return exact[0]["code"], exact[0]["designation"]

        starts = [s for s in self._stations if _normalize_station(s.get("designation", "")).startswith(target_norm)]
        if len(starts) == 1:
            return starts[0]["code"], starts[0]["designation"]

        contains = [s for s in self._stations if target_norm in _normalize_station(s.get("designation", ""))]
        if len(contains) == 1:
            return contains[0]["code"], contains[0]["designation"]

        suggestions = [s.get("designation", "") for s in (starts or contains)[:8]]
        hint = f" Sugestões parecidas: {', '.join(suggestions)}" if suggestions else ""
        raise ValueError(f"Estação '{query}' não encontrada na CP.{hint}")

    def resolve_search_url(self) -> str:
        """Resolve os códigos das estações via API da CP e constrói o URL de resultados."""
        if self._resolved_search_url:
            return self._resolved_search_url

        if not self._stations:
            logger.info("A obter catálogo oficial de estações em %s...", CP_HOME_URL)
            self.page.goto(CP_HOME_URL, wait_until="domcontentloaded", timeout=45_000)
            deadline = time.monotonic() + 20.0
            while not self._stations and time.monotonic() < deadline:
                self.page.wait_for_timeout(200)
            self._dismiss_cookies_if_present()

        if not self._stations:
            raise RuntimeError("Não foi possível carregar a lista de estações da CP.")

        orig_code, orig_name = self._find_station(self.config.origin)
        dest_code, dest_name = self._find_station(self.config.destination)
        query = urlencode(
            {
                "passageiros": "1",
                "selectedClass": self.config.travel_class,
                "startDate": self.config.travel_date,
                "departureStation": orig_code,
                "arrivalStation": dest_code,
            }
        )
        self._resolved_search_url = f"{CP_RESULTS_BASE}?{query}"
        logger.info(
            "Trajeto resolvido: %s (%s) -> %s (%s) | %s",
            orig_name,
            orig_code,
            dest_name,
            dest_code,
            self.config.travel_date,
        )
        return self._resolved_search_url

    def close(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None
        self._context = None
        self._page = None

    def save_screenshot(self, prefix: str) -> Path:
        self.config.screenshots_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self.config.screenshots_dir / f"{prefix}_{stamp}.png"
        try:
            self.page.screenshot(path=str(path), full_page=False)
            logger.info("Screenshot guardado em %s.", path)
        except Exception as exc:
            logger.warning("Não foi possível guardar screenshot: %s", exc)
        return path

    def open_search_page(self, force_reload: bool = False) -> None:
        page = self.page
        target = self.resolve_search_url()
        on_results = "resultado-pesquisa" in page.url.lower()

        if not on_results:
            self._journeys_received = False
            self._latest_journeys = []
            logger.info("A abrir página de resultados...")
            page.goto(target, wait_until="domcontentloaded", timeout=45_000)
        elif force_reload:
            self._journeys_received = False
            self._latest_journeys = []
            logger.info("A recarregar página de resultados...")
            page.reload(wait_until="domcontentloaded", timeout=45_000)

        self._dismiss_cookies_if_present()
        self._wait_for_results_loaded()

    def _dismiss_cookies_if_present(self) -> None:
        if self._cookies_handled:
            return
        try:
            btn = self.page.get_by_role("button", name=COOKIE_ACCEPT_RE).first
            if btn.is_visible(timeout=1_500):
                btn.evaluate("el => el.click()")
                logger.info("Banner de cookies aceite.")
        except Exception:
            pass
        finally:
            # Só verifica uma vez para não desperdiçar segundos em cada tentativa do loop
            self._cookies_handled = True

    def _wait_for_results_loaded(self) -> None:
        page = self.page
        deadline = time.monotonic() + 20.0
        while not self._journeys_received and time.monotonic() < deadline:
            page.wait_for_timeout(200)

        combined = re.compile(
            r"^\s*(Selecionar ida|Remover seleção|Select outbound|Remove selection)\s*$",
            re.IGNORECASE,
        )
        try:
            page.locator("button").filter(has_text=combined).first.wait_for(state="visible", timeout=8_000)
        except Exception:
            # Pode não haver comboios vendáveis ou ter havido redirecionamento
            pass

    def _is_login_page(self, url: str) -> bool:
        low = url.lower()
        return any(hint in low for hint in LOGIN_URL_HINTS)

    def _read_and_dismiss_existing_alert(self) -> str | None:
        """Lê o texto de um alerta de falta de lugares visível e tenta fechá-lo."""
        page = self.page
        try:
            alert_text = page.evaluate(
                """(patterns) => {
                    const candidates = Array.from(document.querySelectorAll('[role="alert"], div, section, aside'));
                    let best = null;
                    let bestLen = Infinity;
                    for (const el of candidates) {
                        const style = window.getComputedStyle(el);
                        if (style.display === 'none' || style.visibility === 'hidden') continue;
                        const rect = el.getBoundingClientRect();
                        if (rect.width === 0 || rect.height === 0) continue;
                        const txt = (el.innerText || '').trim();
                        if (!txt || txt.length > 600) continue;
                        const low = txt.toLowerCase();
                        if (patterns.some(p => low.includes(p))) {
                            if (txt.length < bestLen) {
                                best = el;
                                bestLen = txt.length;
                            }
                        }
                    }
                    if (!best) return null;
                    const text = (best.innerText || '').replace(/\\s+/g, ' ').trim();
                    const closeBtn = best.querySelector('button, [role="button"], svg');
                    if (closeBtn) {
                        const clickable = closeBtn.closest('button, [role="button"]') || closeBtn;
                        clickable.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
                    }
                    return text;
                }""",
                list(SOLD_OUT_PATTERNS),
            )
            return alert_text
        except Exception:
            # Se a página navegou durante o evaluate (ex: entrou no checkout!), devolve None
            return None

    def _match_trip_by_train_number(self) -> tuple[int | None, str | None, str | None, list[str]]:
        """Procura o comboio alvo pelo número exato na resposta JSON /journeys (imune a atrasos)."""
        target_svc, target_num = self.config.parsed_train()
        saleable_trips = [t for t in self._latest_journeys if t.get("saleableOnline", True)]

        summary: list[str] = []
        matches: list[tuple[int, int, str, str]] = []  # (transferCount, saleable_idx, dep, arr)

        for idx, trip in enumerate(saleable_trips):
            sections = trip.get("travelSections") or []
            train_labels: list[str] = []
            matched = False
            for sec in sections:
                sec_num = str(sec.get("trainNumber", "")).strip()
                sec_svc = str((sec.get("serviceCode") or {}).get("code", "")).strip().upper()
                train_labels.append(f"{sec_svc}{sec_num}")
                if sec_num == target_num and (target_svc is None or sec_svc == target_svc):
                    matched = True

            dep = str(trip.get("departureTime", ""))
            arr = str(trip.get("arrivalTime", ""))
            summary.append(f"{'+'.join(train_labels)} ({dep}->{arr})")

            if matched:
                transfers = int(trip.get("transferCount") or 0)
                matches.append((transfers, idx, dep, arr))

        if not matches:
            return None, None, None, summary

        # Prefere viagem direta (menos transbordos) se o comboio aparecer em várias opções
        matches.sort(key=lambda item: (item[0], item[1]))
        _, best_idx, best_dep, best_arr = matches[0]
        return best_idx, best_dep, best_arr, summary

    def _find_target_train(self) -> tuple[str | None, int, list[str]]:
        """Localiza o botão do card correspondente ao número de comboio alvo."""
        saleable_idx, dep_time, arr_time, api_summary = self._match_trip_by_train_number()
        if saleable_idx is None:
            return None, -1, api_summary

        result = self.page.evaluate(
            """({ expectedIdx, depTime, arrTime }) => {
                const selectRe = /^(selecionar ida|select outbound)$/i;
                const selectedRe = /^(remover seleção|remove selection)$/i;
                const allButtons = Array.from(document.querySelectorAll('button')).filter(btn => {
                    const txt = (btn.innerText || '').trim();
                    return selectRe.test(txt) || selectedRe.test(txt);
                });

                const cards = allButtons.map((btn, idx) => {
                    const txt = (btn.innerText || '').trim();
                    const state = selectedRe.test(txt) ? 'selected' : 'select';
                    let card = btn.parentElement;
                    let bestCard = card;
                    for (let depth = 0; depth < 7 && card; depth++) {
                        const cardButtons = Array.from(card.querySelectorAll('button')).filter(b => {
                            const t = (b.innerText || '').trim();
                            return selectRe.test(t) || selectedRe.test(t);
                        });
                        if (cardButtons.length > 1) break;
                        if (/\\b\\d{2}:\\d{2}\\b/.test(card.innerText || '')) bestCard = card;
                        card = card.parentElement;
                    }
                    return { idx, state, text: (bestCard ? bestCard.innerText : '').replace(/\\s+/g, ' ').trim() };
                });

                // 1. Verifica correspondência exata por hora programada de partida + chegada
                if (depTime && arrTime) {
                    const exact = cards.find(c => c.text.includes(depTime) && c.text.includes(arrTime));
                    if (exact) return { state: exact.state, index: exact.idx };
                }
                // 2. Fallback pelo índice 1-para-1 dos comboios vendáveis na API
                if (expectedIdx >= 0 && expectedIdx < cards.length) {
                    return { state: cards[expectedIdx].state, index: cards[expectedIdx].idx };
                }
                return { state: null, index: -1 };
            }""",
            {
                "expectedIdx": saleable_idx,
                "depTime": dep_time or "",
                "arrTime": arr_time or "",
            },
        )
        return result["state"], int(result["index"]), api_summary

    def _click_train_select_button(self, index: int) -> None:
        """Clica em 'Selecionar ida' via DOM para não roubar o foco da janela minimizada."""
        self.page.evaluate(
            """(idx) => {
                const re = /^(selecionar ida|remover seleção|select outbound|remove selection)$/i;
                const btns = Array.from(document.querySelectorAll('button')).filter(b => re.test((b.innerText || '').trim()));
                const target = btns[idx];
                if (!target) throw new Error(`Botão de seleção índice ${idx} não encontrado (total=${btns.length}).`);
                target.click();
            }""",
            index,
        )

    def _click_buy_button(self) -> None:
        """Clica em 'Comprar' via DOM (não rouba foco e evita o ícone flutuante de chat)."""
        buy_btn = self.page.locator("button").filter(has_text=BUY_BTN_RE).first
        buy_btn.wait_for(state="visible", timeout=10_000)
        buy_btn.evaluate("el => el.click()")

    def _confirm_and_proceed_modal(self) -> None:
        """No modal 'Preferências de viagem', marca 'Confirmo que' e clica 'Avançar para compra' sem roubar foco."""
        page = self.page
        proceed_btn = page.locator("button").filter(has_text=PROCEED_BTN_RE).first
        proceed_btn.wait_for(state="visible", timeout=10_000)

        checkbox = self._find_confirm_checkbox(proceed_btn)
        if checkbox is not None:
            if not checkbox.is_checked():
                checkbox.evaluate("el => el.click()")
                if not checkbox.is_checked():
                    custom_box = page.locator("span.custom-checkbox").last
                    if custom_box.count() > 0:
                        custom_box.evaluate("el => el.click()")
        else:
            confirm_label = page.get_by_text(re.compile(r"(Confirmo que|I confirm that)", re.IGNORECASE)).first
            confirm_label.evaluate("el => el.click()")

        # Garante que o botão ficou ativo após marcar a checkbox
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and proceed_btn.is_disabled():
            page.wait_for_timeout(100)

        proceed_btn.evaluate("el => el.click()")

    def _find_confirm_checkbox(self, proceed_btn: Locator) -> Locator | None:
        page = self.page
        # Seletores validados na CP: evita switches (Bicicleta/Cadeira de rodas) e checkboxes ocultas de cookies
        candidates = [
            page.locator("input[type='checkbox'][aria-label*='termos' i]").first,
            page.locator("input[type='checkbox'][aria-label*='terms' i]").first,
            page.locator("input[type='checkbox'][id^='checkbox-']").first,
            page.locator("input[type='checkbox']:not([role='switch']):visible").first,
            page.locator(
                "xpath=//*[contains(text(), 'Confirmo que') or contains(text(), 'I confirm')]"
                "/ancestor::div[2]//input[@type='checkbox']"
            ).first,
        ]
        for loc in candidates:
            try:
                if loc.count() > 0 and loc.is_visible(timeout=1_000):
                    return loc
            except Exception:
                continue
        return None

    def _wait_for_proceed_outcome(self, timeout_seconds: float = 18.0) -> AttemptResult:
        """Aguarda resposta após clicar em 'Avançar para compra'."""
        page = self.page
        proceed_btn = page.locator("button").filter(has_text=PROCEED_BTN_RE).first
        select_btns = page.locator("button").filter(
            has_text=re.compile(
                r"^\s*(Selecionar ida|Remover seleção|Select outbound|Remove selection)\s*$",
                re.IGNORECASE,
            )
        )
        deadline = time.monotonic() + timeout_seconds

        while time.monotonic() < deadline:
            current_url = page.url

            # 1. Redirecionou para login
            if self._is_login_page(current_url):
                shot = self.save_screenshot("sessao_expirada")
                return AttemptResult(
                    status=AttemptStatus.SESSION_EXPIRED,
                    message="Sessão expirada (redirecionado para login). Corre login_setup.py novamente.",
                    url=current_url,
                    screenshot_path=shot,
                )

            # 2. Mudou de página (saiu de /resultado-pesquisa) -> SUCESSO!
            if "resultado-pesquisa" not in current_url.lower():
                page.wait_for_timeout(800)
                shot = self.save_screenshot("sucesso_lugar_reservado")
                return AttemptResult(
                    status=AttemptStatus.ENTERED_CHECKOUT,
                    message="Entrou na página seguinte! Lugar retido por 15 minutos no browser.",
                    url=page.url,
                    screenshot_path=shot,
                )

            # 3. Rate-limit da API da CP (HTTP 429 / 503)
            if self._last_rate_limit_status is not None:
                code = self._last_rate_limit_status
                self._last_rate_limit_status = None
                return AttemptResult(
                    status=AttemptStatus.RATE_LIMITED,
                    message=f"Rate-limit / indisponibilidade temporária da CP (HTTP {code}).",
                    url=current_url,
                )

            # 4. Alerta vermelho de falta de lugares (ex: WS:RES:9XX|116)
            alert_text = self._read_and_dismiss_existing_alert()
            if alert_text:
                return AttemptResult(
                    status=AttemptStatus.SOLD_OUT,
                    message=alert_text,
                    url=current_url,
                )

            # 4. Verifica se o fluxo avançou na mesma SPA (sem mudar URL)
            modal_visible = False
            try:
                modal_visible = proceed_btn.is_visible(timeout=100)
            except Exception:
                modal_visible = False

            if not modal_visible:
                if select_btns.count() == 0:
                    page.wait_for_timeout(1_000)
                    if select_btns.count() == 0:
                        shot = self.save_screenshot("sucesso_lugar_reservado")
                        return AttemptResult(
                            status=AttemptStatus.ENTERED_CHECKOUT,
                            message="Saiu da lista de resultados e entrou no passo seguinte!",
                            url=page.url,
                            screenshot_path=shot,
                        )

            page.wait_for_timeout(150)

        shot = self.save_screenshot("timeout_avancar")
        return AttemptResult(
            status=AttemptStatus.ERROR,
            message="Timeout à espera de resposta depois de clicar em 'Avançar para compra'.",
            url=page.url,
            screenshot_path=shot,
        )

    def attempt_enter(self, force_reload: bool = False) -> AttemptResult:
        """Executa uma tentativa completa: Selecionar ida -> Comprar -> Confirmo -> Avançar."""
        try:
            self._last_rate_limit_status = None
            self.open_search_page(force_reload=force_reload)

            if self._last_rate_limit_status is not None:
                code = self._last_rate_limit_status
                self._last_rate_limit_status = None
                return AttemptResult(
                    status=AttemptStatus.RATE_LIMITED,
                    message=f"Rate-limit da CP ao carregar resultados (HTTP {code}).",
                    url=self.page.url,
                )

            if self._is_login_page(self.page.url):
                shot = self.save_screenshot("sessao_expirada")
                return AttemptResult(
                    status=AttemptStatus.SESSION_EXPIRED,
                    message="Sessão expirada ao abrir os resultados. Corre login_setup.py.",
                    url=self.page.url,
                    screenshot_path=shot,
                )

            # Fecha qualquer alerta antigo antes de tentar para não ler um erro da tentativa anterior
            self._read_and_dismiss_existing_alert()

            state, idx, summary = self._find_target_train()
            if state is None or idx < 0:
                shot = self.save_screenshot("comboio_nao_encontrado")
                found_str = ", ".join(summary) if summary else "nenhum"
                return AttemptResult(
                    status=AttemptStatus.TRAIN_NOT_FOUND,
                    message=(
                        f"Comboio {self.config.train_number} não encontrado em "
                        f"{self.config.origin} -> {self.config.destination} ({self.config.travel_date}). "
                        f"Encontrados na página: {found_str}"
                    ),
                    url=self.page.url,
                    screenshot_path=shot,
                )

            # Passo 1: Selecionar ida (se ainda não estiver selecionado)
            if state == "select":
                self._click_train_select_button(idx)
                self.page.wait_for_timeout(400)

            # Passo 2: Comprar
            self._click_buy_button()

            # Passos 3 e 4: Confirmo que -> Avançar para compra
            self._confirm_and_proceed_modal()

            # Aguarda resultado (esgotado vs entrou na página seguinte)
            return self._wait_for_proceed_outcome()

        except Exception as exc:
            shot = self.save_screenshot("erro_tentativa")
            return AttemptResult(
                status=AttemptStatus.ERROR,
                message=f"Erro durante a tentativa: {exc}",
                url=self.page.url if self._page else (self._resolved_search_url or CP_HOME_URL),
                screenshot_path=shot,
            )

    def wait_until_user_finishes(self) -> None:
        """Mantém o browser aberto para o utilizador concluir a compra nos 15 minutos."""
        import threading

        stop_event = threading.Event()

        def _wait_enter() -> None:
            try:
                input("\n>> Browser mantido aberto! Quando acabares a compra, carrega em ENTER para fechar... ")
            except EOFError:
                pass
            finally:
                stop_event.set()

        thread = threading.Thread(target=_wait_enter, daemon=True)
        thread.start()

        while not stop_event.is_set():
            if self._context is None or not self._context.pages:
                break
            try:
                self._context.pages[-1].wait_for_timeout(500)
            except Exception:
                break
