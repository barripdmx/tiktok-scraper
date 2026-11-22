# -*- coding: utf-8 -*-
"""
TikTok Scraper v4 - PERFIL DE USUARIO
=====================================
Extrae todos los videos de un usuario/cuenta específica.
Incluye filtro previo por fecha usando el ID del video.
"""

import os
import re
import csv
import json
import asyncio
import random
import logging
from datetime import datetime
from playwright.async_api import async_playwright

import os
import sys
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'utils')))

from tiktok_utils import (
    get_date_from_id, get_date_from_video_id,
    is_in_date_range, is_likely_in_date_range, id_posible_en_rango, cli_value,
    extract_video_id_from_url, is_valid_video_url, parse_count,
    human_scroll, accept_cookies_banner, handle_verification,
    load_cookies, save_cookies, ensure_context as _ensure_context_base,
    resolve_cookies_path,
    ask_or_arg,
    metadatos_ampliados, COLUMNAS_AMPLIADAS,
    leer_filas_previas, fusionar_filas_video, escribir_atomico,
)

try:
    from dotenv import load_dotenv
    env_path = os.path.join(os.path.dirname(__file__), '..', '..', 'config', '.env')
    load_dotenv(env_path)
except:
    pass

# ------------------- CONFIG -------------------
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

import sys as _sys
_sys.path.insert(0, BASE_DIR)
from config.rutas import dataset_dir

COOKIES_PATH = resolve_cookies_path(BASE_DIR)  # SEC-01: secrets/, no data/
PROFILE_DIR = os.path.join(BASE_DIR, "drivers", "tiktok_profile")

HEADLESS = False
BLOCK_MEDIA = True
MAX_SCROLL = 50  # Más scrolls para perfiles con muchos videos
SCROLL_PAUSE = (1.2, 2.0)
NO_NEW_LIMIT = 5  # Más intentos antes de parar

# ------------------- LOGGING -------------------
_LOG_PATH = os.path.join(DATA_DIR, "scraper_user.log")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(_LOG_PATH, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger(__name__)

# ------------------- WRAPPERS DE CONFIG -------------------
async def ensure_context(pw):
    """Wrapper que inyecta la configuración del scraper en ensure_context de tiktok_utils."""
    return await _ensure_context_base(pw, PROFILE_DIR, COOKIES_PATH, HEADLESS, BLOCK_MEDIA)


# ------------------- RECOLECCIÓN DE VIDEOS DEL USUARIO -------------------
def ya_pasado_inicio(urls_en_orden, start_dt, margen: int = 14, n: int = 20) -> bool:
    """True si los últimos `n` vídeos de la cuadrícula son todos anteriores al inicio (menos el margen).

    La cuadrícula va de más nuevo a más antiguo; los fijados arriba son antiguos pero quedan al principio de la
    lista, así que mirar solo los últimos `n` evita pararse por ellos. Usa la misma regla que el filtro previo.
    """
    if not start_dt or len(urls_en_orden) < n:
        return False
    return all(not id_posible_en_rango(extract_video_id_from_url(u), start_dt, None, margen) for u in urls_en_orden[-n:])


async def collect_user_videos(context, username: str, max_scroll: int = MAX_SCROLL,
                              start_dt=None, margen: int = 14, fechas: dict | None = None):
    """
    Recolecta las URLs de videos de un perfil de usuario.

    Si se da `start_dt`, el scroll se detiene al pasar de esa fecha. Si se da `fechas`, se rellena con
    {video_id: fecha real de publicación (createTime)} leída de las respuestas de la propia página.
    """
    def _parse_unix_dt(raw_ts):
        try:
            if raw_ts in (None, "", 0, "0"):
                return None
            return datetime.fromtimestamp(int(raw_ts))
        except Exception:
            return None

    def _fallback_dt_from_user_id(user_id):
        try:
            uid = int(str(user_id).strip())
            ts = uid >> 32
            if ts <= 0:
                return None
            dt = datetime.fromtimestamp(ts)
            # Los IDs "cortos" legacy no sirven para inferir fecha.
            if dt.year < 2015 or dt > datetime.now():
                return None
            return dt
        except Exception:
            return None

    page = await context.new_page()

    async def _al_responder(r):
        if fechas is None or "api/post/item_list" not in r.url:
            return
        try:
            d = await r.json()
        except Exception:
            return
        for it in d.get("itemList") or []:
            dt = _parse_unix_dt(it.get("createTime"))
            if it.get("id") and dt:
                fechas[str(it["id"])] = dt

    page.on("response", lambda r: asyncio.ensure_future(_al_responder(r)))

    # Limpiar username
    username = username.strip().lstrip("@")
    profile_url = f"https://www.tiktok.com/@{username}"
    
    print(f"🌍 Abriendo perfil: {profile_url}")
    
    try:
        await page.goto(profile_url, timeout=60000)
    except Exception as e:
        print(f"❌ Error al cargar perfil: {e}")
        await page.close()
        return [], {}
    
    await accept_cookies_banner(page)
    await handle_verification(page, 30)
    
    # Verificar si el perfil existe
    await asyncio.sleep(2)
    
    # Intentar obtener info del usuario
    user_info = {}
    try:
        raw = await page.evaluate("""() => {
            const el = document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__');
            return el ? el.textContent : null;
        }""")
        
        if raw:
            data = json.loads(raw)
            scope = data.get("__DEFAULT_SCOPE__", {})
            user_detail = scope.get("webapp.user-detail", {})
            user_data = user_detail.get("userInfo", {}).get("user", {})
            stats_data = user_detail.get("userInfo", {}).get("stats", {})
            user_id = str(user_data.get("id", "") or "")
            account_create_dt = _parse_unix_dt(user_data.get("createTime"))
            account_create_source = "createTime" if account_create_dt else ""

            if not account_create_dt and user_id:
                account_create_dt = _fallback_dt_from_user_id(user_id)
                if account_create_dt:
                    account_create_source = "id>>32"
            
            user_info = {
                "username": user_data.get("uniqueId", username),
                "user_id": user_id,
                "sec_uid": user_data.get("secUid", ""),
                "nickname": user_data.get("nickname", ""),
                "verified": user_data.get("verified", False),
                "followers": stats_data.get("followerCount", 0),
                "following": stats_data.get("followingCount", 0),
                "likes": stats_data.get("heart", 0),
                "video_count": stats_data.get("videoCount", 0),
                "bio": user_data.get("signature", ""),
                "account_created_at": (
                    account_create_dt.strftime("%d-%m-%Y %H:%M:%S")
                    if account_create_dt else ""
                ),
                "account_created_source": account_create_source,
            }
            
            print(f"\n👤 Usuario: @{user_info['username']}")
            print(f"   📛 Nombre: {user_info['nickname']}")
            print(f"   ✅ Verificado: {'Sí' if user_info['verified'] else 'No'}")
            if user_info["account_created_at"]:
                print(f"   🗓️ Creación cuenta: {user_info['account_created_at']}")
            print(f"   👥 Seguidores: {user_info['followers']:,}")
            print(f"   🎬 Videos: {user_info['video_count']}")
            print(f"   ❤️ Likes totales: {user_info['likes']:,}")
    except Exception as e:
        print(f"⚠️ No se pudo obtener info del usuario: {e}")
    
    # Asegurar que estamos en la pestaña de videos
    try:
        # Buscar y clickear la pestaña de videos si existe
        video_tab = await page.query_selector('[data-e2e="videos-tab"]')
        if video_tab:
            await video_tab.click()
            await asyncio.sleep(1)
    except:
        pass

    # La cuadrícula puede cargarse varios segundos después de los datos del perfil.
    # Esperar a sus enlaces evita terminar los scrolls antes de que aparezcan.
    # Si no aparece (a veces no carga a la primera), se recarga y se reintenta una vez antes de rendirse.
    for intento in (1, 2):
        try:
            await page.wait_for_selector(
                f'a[href*="/@{username}/video/" i]', timeout=25000
            )
            break
        except Exception:
            print("⚠️ La cuadrícula no cargó enlaces de vídeo dentro del tiempo de espera")
            if intento == 1 and user_info.get("video_count", 1):
                print("🔄 Recargando el perfil para reintentar...")
                try:
                    await page.reload(timeout=60000)
                    await accept_cookies_banner(page)
                    await handle_verification(page, 30)
                except Exception as e:
                    print(f"⚠️ No se pudo recargar: {str(e)[:60]}")
            else:
                break

    # Recolectar URLs de videos (dict como conjunto ordenado: el orden es el de la cuadrícula)
    video_urls = {}
    prev_count, no_new = 0, 0
    
    print(f"\n📜 Haciendo scroll para recolectar videos...")
    motivo_parada = f"techo de scrolls alcanzado ({max_scroll})"

    for i in range(max_scroll):
        # Buscar enlaces a videos
        selectors = [
            f'a[href*="/@{username}/video/" i]',
            'div[data-e2e="user-post-item"] a',
            'div[class*="DivItemContainer"] a[href*="/video/"]',
            'a[href*="/video/"]',
        ]
        
        for sel in selectors:
            try:
                anchors = await page.query_selector_all(sel)
                for a in anchors:
                    href = await a.get_attribute("href")
                    if href and "/video/" in href:
                        # Asegurar que es del usuario correcto
                        if f"/@{username}/" in href.lower() or f"/@{username.lower()}/" in href.lower():
                            if href.startswith("/"):
                                href = f"https://www.tiktok.com{href}"
                            clean = href.split("?")[0]
                            if is_valid_video_url(clean):
                                video_urls[clean] = None
            except:
                pass
        
        cur = len(video_urls)
        print(f"   Scroll {i+1}/{max_scroll} -> {cur} videos")
        
        if cur == prev_count:
            no_new += 1
            if no_new >= NO_NEW_LIMIT:
                motivo_parada = (f"sin videos nuevos tras {NO_NEW_LIMIT} intentos "
                                 f"(scroll {i+1}/{max_scroll})")
                print("   ✅ No hay más videos")
                break
        else:
            no_new = 0

        if ya_pasado_inicio(list(video_urls), start_dt, margen):
            motivo_parada = f"la cuadrícula ya pasó de la fecha de inicio (scroll {i+1}/{max_scroll})"
            print("   ✅ Ya se superó la fecha de inicio: no hace falta seguir")
            break

        # Scroll
        await human_scroll(page)
        await asyncio.sleep(random.uniform(*SCROLL_PAUSE))
        prev_count = cur
    
    await save_cookies(context, COOKIES_PATH)
    await page.close()

    log.info("Fin recolección URLs | motivo='%s' | videos_url=%d", motivo_parada, len(video_urls))
    print(f"   📋 Motivo de parada: {motivo_parada}")

    return list(video_urls), user_info


# ------------------- EXTRACCIÓN DE METADATOS -------------------
async def extract_metadata(context, url, username):
    page = await context.new_page()
    try:
        await page.goto(url, timeout=60000)
        await accept_cookies_banner(page)
        await asyncio.sleep(1)

        video_id = extract_video_id_from_url(url)

        raw = await page.evaluate("""() => {
            const el = document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__');
            return el ? el.textContent : null;
        }""")

        item = {}
        stats = {}
        video_obj = {}
        author_obj = {}
        music = {}
        video_desc = ""
        create_time = None

        if raw:
            try:
                data = json.loads(raw)
                scope = data.get("__DEFAULT_SCOPE__", {})
                detail = scope.get("webapp.video-detail", {})
                item = detail.get("itemInfo", {}).get("itemStruct", {})
                
                if item:
                    stats = item.get("stats", {})
                    video_obj = item.get("video", {})
                    author_obj = item.get("author", {})
                    music = item.get("music", {})
                    video_desc = item.get("desc", "")
                    
                    ct = item.get("createTime")
                    if ct:
                        try:
                            create_time = datetime.fromtimestamp(int(ct))
                        except:
                            pass
            except:
                pass

        # Hashtags
        hashtags = []
        for te in item.get("textExtra", []) or []:
            if te.get("hashtagName"):
                hashtags.append(te["hashtagName"])
        hashtags.extend(re.findall(r"#(\w+)", video_desc))
        hashtags = list(dict.fromkeys(hashtags))

        # Menciones
        mentions = []
        for te in item.get("textExtra", []) or []:
            if te.get("userUniqueId"):
                mentions.append(te["userUniqueId"])
        mentions.extend(re.findall(r"@([A-Za-z0-9\._]+)", video_desc))
        mentions = list(dict.fromkeys(mentions))

        # ---- PIEZA 1: Fallback HTML cuando el JSON no devuelve métricas ----
        if not stats.get("diggCount") and not stats.get("playCount"):
            async def _html_count(selectors):
                for sel in selectors:
                    try:
                        el = await page.query_selector(sel)
                        if el:
                            val = parse_count(await el.text_content())
                            if val > 0:
                                return val
                    except:
                        pass
                return 0
            html_likes    = await _html_count(['[data-e2e="like-count"]', 'strong[data-e2e="like-count"]', '[data-e2e="browse-like-count"]'])
            html_views    = await _html_count(['strong[data-e2e="video-views"]', '[data-e2e="video-views"]', '[class*="playCount"]'])
            html_comments = await _html_count(['[data-e2e="comment-count"]', '[data-e2e="browse-comment-count"]'])
            html_shares   = await _html_count(['[data-e2e="share-count"]', '[data-e2e="browse-share-count"]'])
            html_saves    = await _html_count(['[data-e2e="collect-count"]', '[data-e2e="favorite-count"]'])
            if html_likes or html_views:
                print(f"   ↩ Fallback HTML: {html_likes}👍 {html_views}👁")
                stats = {"diggCount": html_likes, "playCount": html_views,
                         "commentCount": html_comments, "shareCount": html_shares,
                         "collectCount": html_saves}

        return {
            "video_id": str(video_id),
            "video_url": url,
            "video_desc": video_desc[:500],
            "video_fecha": create_time.strftime("%d-%m-%Y %H:%M:%S") if create_time else "",
            "video_duracion_seg": int(video_obj.get("duration", 0) or 0),
            "video_width": int(video_obj.get("width", 0) or 0),
            "video_height": int(video_obj.get("height", 0) or 0),
            "video_ratio": video_obj.get("ratio", ""),
            "video_likes": int(stats.get("diggCount", 0) or 0),
            "video_vistas": int(stats.get("playCount", 0) or 0),
            "video_compartidos": int(stats.get("shareCount", 0) or 0),
            "video_comentarios": int(stats.get("commentCount", 0) or 0),
            "video_guardados": int(stats.get("collectCount", 0) or 0),
            "username": author_obj.get("uniqueId", username),
            "author_nickname": author_obj.get("nickname", ""),
            "author_verified": "Sí" if author_obj.get("verified") else "No",
            "music_id": str(music.get("id", "")),
            "music_title": music.get("title", ""),
            "music_author": music.get("authorName", ""),
            "cover_url": video_obj.get("cover", ""),
            "hashtags": "|".join(hashtags),
            "mentions": "|".join(mentions),
            **metadatos_ampliados(item),
            "_create_dt": create_time,
        }
    finally:
        await page.close()


# ------------------- GUARDAR -------------------
def save_results(username, rows, user_info):
    proj_dir = dataset_dir(f"user_{username}")
    json_path = os.path.join(proj_dir, f"user_{username}_videos.json")
    csv_path = os.path.join(proj_dir, f"user_{username}_videos.csv")
    
    # Una recaptura SUMA a lo ya capturado (JSON y CSV) en vez de sustituirlo: nunca se pierden vídeos ni datos.
    previas = leer_filas_previas(json_path, csv_path)  # RuntimeError si hay histórico ilegible
    rows = fusionar_filas_video(previas, rows)

    output = {
        "user_info": user_info,
        "videos_count": len(rows),
        "scraped_at": datetime.now().isoformat(),
        "videos": rows
    }
    escribir_atomico(json_path, lambda f: json.dump(output, f, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    fields = ["video_id", "video_url", "video_desc", "video_fecha", "video_duracion_seg",
              "video_width", "video_height", "video_ratio", "video_likes", "video_vistas",
              "video_compartidos", "video_comentarios", "video_guardados", "username",
              "author_nickname", "author_verified", "music_id", "music_title", "music_author",
              "cover_url", "hashtags", "mentions"] + COLUMNAS_AMPLIADAS
    fields = list(dict.fromkeys(fields))  # music_id está en las dos listas: una sola columna

    def _csv(f):
        w = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore', quoting=csv.QUOTE_NONNUMERIC)
        w.writeheader()
        w.writerows(rows)
    escribir_atomico(csv_path, _csv, newline="", encoding="utf-8-sig")

    print(f"\n📁 JSON: {json_path}")
    print(f"📄 CSV:  {csv_path}")


# ------------------- MAIN -------------------
async def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)  # progreso en directo también con la salida redirigida
    except Exception:
        pass
    print("=" * 60)
    print("TikTok Scraper v4 - PERFIL DE USUARIO")
    print("Extrae todos los videos de una cuenta")
    print("=" * 60)
    
    username = ask_or_arg("--user", "\n👤 Usuario (sin @): ").lstrip("@")
    if not username:
        print("❌ Debes introducir un usuario")
        return

    start_str = ask_or_arg("--desde", "📅 Fecha inicio (dd-mm-aaaa) o Enter para todas: ")
    end_str = ask_or_arg("--hasta", "📅 Fecha fin (dd-mm-aaaa) o Enter para todas: ")
    
    def parse_date(s):
        try:
            return datetime.strptime(s.strip(), "%d-%m-%Y") if s.strip() else None
        except:
            return None
    
    start_dt = parse_date(start_str)
    end_dt = parse_date(end_str)
    
    if start_dt or end_dt:
        rango = f"{start_dt.strftime('%d-%m-%Y') if start_dt else 'inicio'} → {end_dt.strftime('%d-%m-%Y') if end_dt else 'fin'}"
        print(f"\n⏱️ Filtro de fechas: {rango}")

    log.info("Inicio scraping user | username=@%s start=%s end=%s", username,
             start_dt.date() if start_dt else None, end_dt.date() if end_dt else None)

    async with async_playwright() as pw:
        context = await ensure_context(pw)
        try:

            # Recolectar videos del usuario
            margen = int(v) if (v := cli_value("--margen-dias")) and v.isdigit() else 14
            fechas = {}  # {video_id: createTime} leído de las respuestas de la propia página
            video_urls, user_info = await collect_user_videos(context, username, start_dt=start_dt, margen=margen, fechas=fechas)

            if not video_urls:
                print(f"\n❌ No se encontraron videos para @{username}")
                print("   Verifica que el usuario existe y tiene videos públicos")
                return

            print(f"\n📊 Videos encontrados: {len(video_urls)}")

            # Pre-filtrar por fecha (aproximado, desde el ID; el filtro exacto es sobre createTime)
            if start_dt or end_dt:
                filtered = []
                skipped = 0

                # La fecha del id es la de creación: un borrador/programado se publica después. Solo se descarta
                # lo claramente fuera; el filtro exacto va luego sobre createTime (la fecha real de publicación).
                por_api = 0
                for url in video_urls:
                    vid = extract_video_id_from_url(url)
                    real = fechas.get(str(vid))
                    if real:  # fecha real de publicación ya conocida: no hace falta abrir el vídeo para saberla
                        dentro = not ((start_dt and real.date() < start_dt.date()) or (end_dt and real.date() > end_dt.date()))
                        por_api += 1
                    else:
                        dentro = id_posible_en_rango(vid, start_dt, end_dt, margen)
                    if dentro:
                        filtered.append(url)
                    else:
                        skipped += 1

                print(f"🗓️ Filtrado previo por fecha: {len(filtered)} a revisar, {skipped} descartados "
                      f"({por_api} con fecha real del listado, el resto por el ID con margen de {margen} días)")
                video_urls = filtered

            if not video_urls:
                print("❌ No hay videos en el rango de fechas especificado")
                return

            # Extraer metadatos
            print(f"\n🔬 Extrayendo metadatos de {len(video_urls)} videos...")
            rows = []

            for i, url in enumerate(video_urls, 1):
                try:
                    meta = await extract_metadata(context, url, username)
                    create_dt = meta.pop("_create_dt", None)

                    # Verificar fecha exacta
                    in_range = True
                    if create_dt:
                        if start_dt and create_dt.date() < start_dt.date():
                            in_range = False
                        if end_dt and create_dt.date() > end_dt.date():
                            in_range = False

                    if in_range:
                        rows.append(meta)
                        likes = meta["video_likes"]
                        views = meta["video_vistas"]
                        fecha = meta["video_fecha"][:10] if meta["video_fecha"] else "?"
                        print(f"   ✅ {i}/{len(video_urls)} | {fecha} | {likes:,}👍 {views:,}👁")
                    else:
                        fecha_str = create_dt.strftime('%d-%m-%Y') if create_dt else '?'
                        print(f"   ⏭️ {i}/{len(video_urls)} | {fecha_str} (fuera de rango)")

                except Exception as e:
                    log.warning("metadata_error url=%s err=%s", url, str(e)[:120])
                    print(f"   ⚠️ {i}/{len(video_urls)} error: {str(e)[:40]}")

                await asyncio.sleep(random.uniform(0.5, 1.0))

        finally:
            await context.close()

    log.info("Fin scraping user | username=@%s saved=%d", username, len(rows))
    if rows:
        save_results(username, rows, user_info)
        
        total_likes = sum(r["video_likes"] for r in rows)
        total_views = sum(r["video_vistas"] for r in rows)
        total_comments = sum(r["video_comentarios"] for r in rows)
        total_shares = sum(r["video_compartidos"] for r in rows)
        
        print(f"\n📈 RESUMEN @{username}:")
        print(f"   Videos: {len(rows)}")
        print(f"   Total Likes: {total_likes:,}")
        print(f"   Total Views: {total_views:,}")
        print(f"   Total Comments: {total_comments:,}")
        print(f"   Total Shares: {total_shares:,}")
        if total_views > 0:
            engagement = (total_likes + total_comments + total_shares) / total_views * 100
            print(f"   Engagement Rate: {engagement:.2f}%")
    else:
        print(f"\n⚠️ No se encontraron videos de @{username} en el rango especificado")


if __name__ == "__main__":
    asyncio.run(main())
