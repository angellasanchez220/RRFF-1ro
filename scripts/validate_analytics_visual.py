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

        for name, width, height in (("desktop", 1440, 900), ("notebook", 1280, 720), ("mobile", 390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            target = output / f"analytics_{name}.png"
            page.screenshot(path=str(target), full_page=True)
            artifacts[name] = {"file": str(target), "bytes": target.stat().st_size,
                               "overflow": page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")}

        page.set_viewport_size({"width": 1440, "height": 900})
        page.get_by_role("button", name="Edición", exact=True).click()
        page.get_by_role("button", name="+ Agregar tarjeta", exact=True).wait_for()
        edit = output / "analytics_edit.png"
        page.screenshot(path=str(edit), full_page=True)
        artifacts["edit"] = {"file": str(edit), "bytes": edit.stat().st_size}
        page.get_by_role("button", name="Cancelar", exact=True).click()

        page.get_by_role("button", name="Presentación", exact=True).click()
        page.locator(".presentation-context").wait_for()
        presentation = output / "analytics_presentation.png"
        page.screenshot(path=str(presentation), full_page=True)
        artifacts["presentation"] = {"file": str(presentation), "bytes": presentation.stat().st_size}
        page.keyboard.press("Escape")

        graph_tile = page.locator(".dashboard-tile").filter(has=page.locator("svg")).first
        with page.expect_download() as download_info:
            graph_tile.get_by_role("button", name="PNG", exact=True).click()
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
