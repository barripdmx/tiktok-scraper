# -*- coding: utf-8 -*-
"""
Captura los vídeos que usan una canción o sonido de TikTok.

Abre tiktok.com/music/<título>-<music_id>, hace scroll y recoge lo que la propia página pide a su API
(/api/music/item_list/). Las llamadas directas a esa API devuelven cuerpo vacío (parámetros firmados),
por eso se leen las respuestas de la página en lugar de paginar a mano.

USO:
  python 2_tiktok_scraper_musica_api.py --musica <music_id | URL del sonido> [--desde dd-mm-aaaa] [--hasta dd-mm-aaaa]
                                        [--max-videos N] [--no-prompt]

Guarda en data/musica_<music_id>/ con las mismas columnas que el scraper de hashtag y fusiona con lo ya
capturado (una recaptura solo suma). Fecha exacta por createTime.
"""
import asyncio
import importlib.util
import os
import random
import re
import sys
from datetime import datetime

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(BASE_DIR, "src", "utils"))
from tiktok_utils import ask_or_arg, cli_value, accept_cookies_banner, save_cookies  # noqa: E402

# Reutiliza del scraper de hashtag: contexto del navegador, item→fila y guardado con fusión.
_spec = importlib.util.spec_from_file_location("hashtag_api", os.path.join(os.path.dirname(__file__), "2_tiktok_scraper_hastag_api.py"))
_ht = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ht)

MAX_SCROLLS = 1500     # tope duro de seguridad (~25 vídeos por scroll)
SIN_NUEVOS_LIMITE = 30  # scrolls seguidos sin vídeos nuevos → fin (si la página reinicia el listado, tarda ~50 en recuperarse)
GUARDAR_CADA = 60      # guarda parcial por si se detiene el proceso


def extraer_music_id(texto: str) -> str:
    """music_id desde el número solo o desde una URL tiktok.com/music/<título>-<id>. '' si no hay."""
    t = str(texto or "").strip().split("?")[0].rstrip("/")
    m = re.fullmatch(r"\d{6,}", t) or re.search(r"/music/.*?-(\d{6,})$", t) or re.search(r"(\d{6,})$", t)
    return (m.group(1) if m.re.groups else m.group(0)) if m else ""


def filas_desde_items(items: dict, music_id: str, start_dt=None, end_dt=None) -> tuple:
    """Convierte items de la API a filas del CSV; filtra por fecha exacta (createTime) y por music_id.

    Devuelve (filas, descartados_fecha, descartados_otra_musica, sin_autor).
    """
    filas, fecha, otra, sin = [], 0, 0, 0
    for vid, item in items.items():
        autor = (item.get("author") or {}).get("uniqueId", "")
        if not vid or not autor:
            sin += 1
            continue
        if str((item.get("music") or {}).get("id", music_id)) != music_id:
            otra += 1
            continue
        fila = _ht.item_to_row(item, f"https://www.tiktok.com/@{autor}/video/{vid}")
        creado = fila.pop("_create_dt", None)
        if creado and ((start_dt and creado.date() < start_dt.date()) or (end_dt and creado.date() > end_dt.date())):
            fecha += 1
            continue
        filas.append(fila)
    return filas, fecha, otra, sin


def _fecha(texto: str):
    try:
        return datetime.strptime(texto.strip(), "%d-%m-%Y") if texto and texto.strip() else None
    except ValueError:
        return None


async def capturar(context, music_id: str, max_videos: int, guardar) -> dict:
    items: dict = {}
    pendientes: set = set()
    estado = {"hay_mas": True, "respuestas": 0, "vacias": 0, "ultima": "", "declarados": 0}

    async def al_responder(r):
        if "api/music/item_list" not in r.url:
            return
        estado["respuestas"] += 1
        try:
            d = await r.json()
        except Exception:
            estado["vacias"] += 1  # cuerpo vacío: la página reintenta con su siguiente scroll
            estado["ultima"] = f"HTTP {r.status} sin JSON"
            return
        lista = d.get("itemList") or []
        for it in lista:
            if it.get("id"):
                items[it["id"]] = it
        estado["hay_mas"] = bool(d.get("hasMore"))
        estado["ultima"] = f"HTTP {r.status} +{len(lista)} hasMore={d.get('hasMore')} cursor={d.get('cursor')}"

    page = await context.new_page()
    try:
        def al_llegar(r):
            t = asyncio.ensure_future(al_responder(r))
            pendientes.add(t)
            t.add_done_callback(pendientes.discard)

        page.on("response", al_llegar)
        await page.goto(f"https://www.tiktok.com/music/x-{music_id}", timeout=60000, wait_until="domcontentloaded")
        await accept_cookies_banner(page)
        await asyncio.sleep(3)
        cabecera = (await page.evaluate("document.body.innerText") or "")[:160].replace("\n", " | ")
        print(f"🎵 {cabecera}")
        m = re.search(r"([\d.,]+)\s+v[ií]deos", cabecera, re.I)
        estado["declarados"] = int(re.sub(r"\D", "", m.group(1))) if m else 0

        sin_nuevos = 0
        for n in range(1, MAX_SCROLLS + 1):
            antes = len(items)
            await page.evaluate(
                "(() => { const a = document.querySelectorAll('a[href*=\"/video/\"]');"
                " if (a.length) a[a.length - 1].scrollIntoView(); window.scrollTo(0, document.body.scrollHeight); })()")
            await page.mouse.wheel(0, 3000)
            await asyncio.sleep(random.uniform(1.8, 2.6))
            await asyncio.gather(*list(pendientes), return_exceptions=True)
            sin_nuevos = sin_nuevos + 1 if len(items) == antes else 0
            if n % 10 == 0:
                print(f"      scroll {n:4d} | vídeos={len(items)} | respuestas={estado['respuestas']} "
                      f"(sin JSON {estado['vacias']}) | última: {estado['ultima']}", flush=True)
            if n % GUARDAR_CADA == 0:
                guardar(items)
            if max_videos and len(items) >= max_videos:
                break
            if sin_nuevos >= SIN_NUEVOS_LIMITE or (not estado["hay_mas"] and sin_nuevos >= 2):
                print(f"      ⏹ Fin en el scroll {n}: {sin_nuevos} scrolls sin vídeos nuevos | última respuesta: {estado['ultima']}")
                break
        await asyncio.sleep(1.5)  # respuestas que lleguen justo al terminar
        await asyncio.gather(*list(pendientes), return_exceptions=True)
    finally:
        await page.close()
    if estado["declarados"] and len(items) < 0.9 * estado["declarados"] and not max_videos:
        miles = lambda n: f"{n:,}".replace(",", ".")  # noqa: E731
        print(f"\nℹ️ TikTok declara {miles(estado['declarados'])} vídeos para este sonido, pero su listado público solo sirvió "
              f"{miles(len(items))}. Lo más probable es un límite de TikTok: el listado va "
              "ordenado por popularidad, se agota hacia los 2.000-2.900 puestos y repetir la captura apenas añade vídeos.")
    return items


async def main():
    print("=" * 60)
    print("TikTok — vídeos por canción o sonido")
    print("=" * 60)
    music_id = extraer_music_id(ask_or_arg("--musica", "\n🎵 music_id o URL del sonido: "))
    if not music_id:
        print("❌ Indica el music_id (solo números) o la URL tiktok.com/music/<título>-<id>")
        sys.exit(1)
    start_dt = _fecha(ask_or_arg("--desde", "📅 Fecha inicio (dd-mm-aaaa) o Enter: "))
    end_dt = _fecha(ask_or_arg("--hasta", "📅 Fecha fin (dd-mm-aaaa) o Enter: "))
    mv = cli_value("--max-videos")
    max_videos = int(mv) if mv and mv.isdigit() else 0
    label = f"musica_{music_id}"

    def guardar(items):
        filas = filas_desde_items(items, music_id, start_dt, end_dt)[0]
        if filas:
            _ht.save_results(label, filas)

    async with _ht.async_playwright() as pw:
        context = await _ht.ensure_context(pw)
        try:
            items = await capturar(context, music_id, max_videos, guardar)
        finally:
            await save_cookies(context, _ht.COOKIES_PATH)
            await context.close()

    filas, fecha, otra, sin = filas_desde_items(items, music_id, start_dt, end_dt)
    print(f"\n📊 Vídeos recibidos: {len(items)} | fuera de fechas: {fecha} | otra música: {otra} | sin autor: {sin}")
    if not filas:
        print("⚠️ No se encontraron vídeos válidos")
        return
    _ht.save_results(label, filas)
    print(f"📈 Vídeos: {len(filas)} | Likes: {sum(f['video_likes'] for f in filas):,} | Vistas: {sum(f['video_vistas'] for f in filas):,}")


if __name__ == "__main__":
    asyncio.run(main())
