"""Valida visualmente Analítica contra el fixture local aislado."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def run(base_url: str, output: Path, executable: str) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    errors = []
    artifacts = {}
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, executable_path=executable)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
        page = context.new_page()
        page.on("console", lambda message: errors.append(f"console:{message.type}:{message.text}") if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(f"page:{error}"))
        page.goto(base_url, wait_until="domcontentloaded", timeout=15_000)
        page.evaluate("""
          localStorage.setItem('rrff_token','fixture-token');
          localStorage.setItem('rrff_role','admin');
          localStorage.setItem('rrff_user','fixture-user');
          localStorage.setItem('rrff_permisos','{}');
          localStorage.setItem('rrff_api_url',window.location.origin);
          sessionStorage.setItem('femacoSessionAuthenticated','true');
        """)
        page.goto(f"{base_url}/?fixture=phase5", wait_until="domcontentloaded", timeout=15_000)
        page.get_by_role("button", name="Analítica").click(timeout=15_000)
        try:
            page.locator(".analytics-page").wait_for(timeout=15_000)
            page.locator(".dashboard-tile").first.wait_for(timeout=15_000)
            page.wait_for_timeout(1_000)
        except Exception as error:
            body = (page.locator("body").inner_text() or "")[:1_000]
            raise RuntimeError(f"Analítica no se montó en {page.url}. Contenido: {body}") from error

        view_select = page.locator(".workspace-toolbar select").first

        def capture_view(key: str, name: str):
            view_select.select_option(f"system:{key}")
            page.wait_for_timeout(700)
            target = output / f"analytics_{name}.png"
            page.screenshot(path=str(target), full_page=True)
            artifacts[name] = {
                "file": str(target), "bytes": target.stat().st_size,
                "overflow": page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth"),
            }

        for name, width, height in (("desktop", 1440, 900), ("notebook", 1280, 720), ("mobile", 390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            target = output / f"analytics_{name}.png"
            page.screenshot(path=str(target), full_page=True)
            artifacts[name] = {"file": str(target), "bytes": target.stat().st_size,
                               "overflow": page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")}

        page.set_viewport_size({"width": 1440, "height": 900})
        capture_view("gerencia", "gerencia")
        capture_view("controller", "controller")
        capture_view("comercial", "comercial")

        view_select.select_option("system:gerencia")
        page.wait_for_timeout(500)
        ranking_tile = page.locator(".dashboard-tile").filter(has=page.get_by_role("heading", name="Top 10 · Producto")).first
        ranking_path = output / "analytics_ranking_productos.png"
        ranking_tile.screenshot(path=str(ranking_path))
        artifacts["ranking_productos"] = {"file": str(ranking_path), "bytes": ranking_path.stat().st_size}
        ranking_tile.locator(".ranking-axis-link").first.click()
        page.get_by_role("dialog").get_by_role("heading", name="Ficha 360° de producto").wait_for()
        page.get_by_role("button", name="← Volver al dashboard").click()
        filters_path = output / "analytics_filtros_individuales.png"
        ranking_tile.locator(".card-controls").screenshot(path=str(filters_path))
        artifacts["filtros_individuales"] = {"file": str(filters_path), "bytes": filters_path.stat().st_size}
        pareto_tile = page.locator(".dashboard-tile").filter(has=page.get_by_role("heading", name="Pareto de contribución")).first
        pareto_path = output / "analytics_pareto.png"
        pareto_tile.screenshot(path=str(pareto_path))
        artifacts["pareto"] = {"file": str(pareto_path), "bytes": pareto_path.stat().st_size}

        page.get_by_role("button", name="Edición", exact=True).click()
        page.get_by_role("button", name="+ Agregar tarjeta", exact=True).wait_for()
        page.evaluate("document.querySelector('.analytics-page').scrollTop=0")
        edit = output / "analytics_edit.png"
        page.screenshot(path=str(edit), full_page=True)
        artifacts["edit"] = {"file": str(edit), "bytes": edit.stat().st_size}
        page.get_by_role("button", name="Cancelar", exact=True).click()

        page.get_by_role("button", name="Presentación", exact=True).click()
        page.locator(".presentation-context").wait_for()
        page.evaluate("document.querySelector('.analytics-page').scrollTop=0")
        presentation = output / "analytics_presentation.png"
        page.screenshot(path=str(presentation), full_page=True)
        artifacts["presentation"] = {"file": str(presentation), "bytes": presentation.stat().st_size}
        page.keyboard.press("Escape")

        page.get_by_role("button", name="Exploración", exact=True).click()
        graph_tile = page.locator(".dashboard-tile").filter(has=page.locator("svg")).first
        graph_tile.locator(".more-actions").click()
        with page.expect_download() as download_info:
            graph_tile.get_by_role("button", name="Descargar PNG", exact=False).click()
        png_path = output / "analytics_card_export.png"
        download_info.value.save_as(str(png_path))
        artifacts["card_png"] = {"file": str(png_path), "bytes": png_path.stat().st_size}

        page.evaluate("document.body.dataset.analyticsPrint='dashboard'; const w=document.querySelector('.analytics-workspace'); w.dataset.generated=new Date().toLocaleString('es-CL'); const c=document.createElement('div'); c.className='print-context'; c.textContent='Vista: Gerencia · Sin filtros globales'; w.prepend(c)")
        page.emulate_media(media="print")
        pdf_path = output / "analytics_dashboard.pdf"
        page.pdf(path=str(pdf_path), format="A4", print_background=True,
                 margin={"top": "12mm", "right": "10mm", "bottom": "14mm", "left": "10mm"},
                 display_header_footer=True, header_template="<span></span>",
                 footer_template='<div style="font-size:8px;width:100%;text-align:center"><span class="pageNumber"></span> / <span class="totalPages"></span></div>')
        artifacts["pdf"] = {"file": str(pdf_path), "bytes": pdf_path.stat().st_size}
        browser.close()
    ok = not errors and all(item["bytes"] > 1_000 for item in artifacts.values()) and not artifacts["desktop"]["overflow"]
    return {"ok": ok, "errors": errors, "artifacts": artifacts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:5187")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--executable", default=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    args = parser.parse_args()
    report = run(args.base_url, args.output, args.executable)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ok"] else 1)
