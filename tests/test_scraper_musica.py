# -*- coding: utf-8 -*-
"""Scraper por canción: id desde URL, filtros por fecha y música, y que el menú lo registra."""
import importlib.util
import os
import sys
from datetime import datetime

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.join(RAIZ, "src", "utils"))
_spec = importlib.util.spec_from_file_location("musica_api", os.path.join(RAIZ, "src", "scrapers", "2_tiktok_scraper_musica_api.py"))
mus = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mus)


def test_extraer_music_id():
    for entrada in ("7027380667436517377", " 7027380667436517377 ",
                    "https://www.tiktok.com/music/Ay-Carmela-7027380667436517377",
                    "https://www.tiktok.com/music/Ay-Carmela-7027380667436517377?lang=es&x=1",
                    "https://www.tiktok.com/music/x-7027380667436517377/"):
        assert mus.extraer_music_id(entrada) == "7027380667436517377", entrada
    assert mus.extraer_music_id("") == ""
    assert mus.extraer_music_id("hola") == ""


def _item(vid, ts, musica="111111", autor="u"):
    return {"id": vid, "createTime": ts, "author": {"uniqueId": autor}, "music": {"id": musica, "title": "T"},
            "stats": {}, "video": {}, "desc": "d"}


def test_filas_filtra_fecha_musica_y_autor():
    t = lambda d: int(datetime(2026, 11, d, 12).timestamp())  # noqa: E731
    items = {"1": _item("1", t(1)), "2": _item("2", t(10)), "3": _item("3", t(20)),
             "4": _item("4", t(10), musica="999999"), "5": _item("5", t(10), autor="")}
    filas, fecha, otra, sin = mus.filas_desde_items(items, "111111", datetime(2026, 11, 5), datetime(2026, 11, 15))
    assert [f["video_id"] for f in filas] == ["2"]
    assert (fecha, otra, sin) == (2, 1, 1)
    assert filas[0]["video_url"] == "https://www.tiktok.com/@u/video/2"
    todas, *_ = mus.filas_desde_items({"1": _item("1", t(1)), "3": _item("3", t(20))}, "111111")
    assert len(todas) == 2


def test_menu_registra_la_opcion():
    import menu
    act = next(a for a in menu.ACTIONS if a["id"] == "musica")
    assert act["group"] == "captura" and act["produces"] == "videos"
    assert os.path.isfile(os.path.join(RAIZ, act["script"]))
    assert [i["flag"] for i in act["inputs"]] == ["--musica", "--desde", "--hasta", "--max-videos"]
