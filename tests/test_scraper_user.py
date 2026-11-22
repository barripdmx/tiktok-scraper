import importlib.util
from datetime import datetime

spec = importlib.util.spec_from_file_location("su_parada", "src/scrapers/1_tiktok_scraper_user.py")
su = importlib.util.module_from_spec(spec)
spec.loader.exec_module(su)


def _url(fecha: datetime) -> str:
    """URL con un id cuya fecha (id >> 32) es `fecha`."""
    return f"https://www.tiktok.com/@x/video/{int(fecha.timestamp()) << 32}"


def test_ya_pasado_inicio_para_al_superar_la_fecha():
    inicio = datetime(2026, 11, 13)
    antiguos = [_url(datetime(2026, 10, d)) for d in range(1, 26)]
    assert su.ya_pasado_inicio(antiguos, inicio, margen=14)


def test_ya_pasado_inicio_no_para_con_pocos_o_recientes():
    inicio = datetime(2026, 11, 13)
    assert not su.ya_pasado_inicio([_url(datetime(2026, 10, 1))] * 5, inicio)           # menos de 20 vídeos
    recientes = [_url(datetime(2026, 10, 1))] * 19 + [_url(datetime(2026, 11, 14))]   # el último aún está en rango
    assert not su.ya_pasado_inicio(recientes, inicio)
    assert not su.ya_pasado_inicio([_url(datetime(2026, 10, 1))] * 30, None)           # sin fecha de inicio


def test_ya_pasado_inicio_ignora_fijados_antiguos_al_principio():
    inicio = datetime(2026, 11, 13)
    lista = [_url(datetime(2025, 1, 1))] * 3 + [_url(datetime(2026, 11, d)) for d in range(13, 23)] * 2
    assert not su.ya_pasado_inicio(lista, inicio)  # los fijados viejos no cuentan: los últimos 20 sí están en rango
