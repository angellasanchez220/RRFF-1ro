import os
import sys
import types

os.environ.setdefault("DB_PASS", "test-only")

import pytest

# Las pruebas unitarias no levantan Chromium. Se reemplaza únicamente la capa de
# importación porque el runtime local de Python 3.14 no puede cargar greenlet;
# producción utiliza la imagen Python 3.11 declarada por el proyecto.
playwright = types.ModuleType("playwright")
sync_api = types.ModuleType("playwright.sync_api")
sync_api.sync_playwright = lambda: None
sync_api.TimeoutError = TimeoutError
sys.modules["playwright"] = playwright
sys.modules["playwright.sync_api"] = sync_api

from src.extractor import _open_module, _safe_url, _select_radio


class FakeFrame:
    def __init__(self, result):
        self.result = result

    def evaluate(self, _script, _payload):
        return self.result


class FakeLocator:
    def __init__(self, callback):
        self.callback = callback

    def click(self, timeout=None):
        self.callback()


class FakePage:
    def __init__(self, url="https://matrix.test/dashboard", frames=None, click=None):
        self.url = url
        self.frames = frames or []
        self._click = click or (lambda: None)

    def locator(self, _selector):
        return FakeLocator(self._click)

    def wait_for_timeout(self, _milliseconds):
        return None

    def wait_for_selector(self, _selector, state=None, timeout=None):
        raise TimeoutError


class FakeContext:
    def __init__(self, pages):
        self.pages = pages


def test_select_units_accepts_hidden_or_alternative_shiny_control():
    page = FakePage(frames=[FakeFrame({"method": "compatible-input", "id": "ns-modo", "value": "Unidades"})])

    _select_radio(page, 'input[name="modo"][value="Unidades"]', "Unidades", timeout=0)


def test_select_units_reports_all_supported_control_types_when_missing():
    page = FakePage(frames=[FakeFrame(None)])

    with pytest.raises(RuntimeError, match="radio, boton, select ni entrada Shiny"):
        _select_radio(page, 'input[name="modo"][value="Unidades"]', "Unidades", timeout=0)


def test_open_module_accepts_popup_navigation():
    dashboard = FakePage()
    context = FakeContext([dashboard])
    popup = FakePage("https://posit.test/app")
    dashboard._click = lambda: context.pages.append(popup)

    page, opened_popup = _open_module(context, dashboard, "#btn_Modulo_3", "Ventas", timeout=0)

    assert page is popup
    assert opened_popup is True


def test_open_module_accepts_same_tab_navigation():
    dashboard = FakePage()
    context = FakeContext([dashboard])
    dashboard._click = lambda: setattr(dashboard, "url", "https://posit.test/app")

    page, opened_popup = _open_module(context, dashboard, "#btn_Modulo_3", "Ventas", timeout=0)

    assert page is dashboard
    assert opened_popup is False


def test_matrix_token_is_redacted_from_logs():
    safe = _safe_url("https://posit.test/app?token=secret-value&other=1")

    assert "secret-value" not in safe
    assert "token=<redacted>" in safe
