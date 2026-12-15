"""
Guia Jadson & Andreia - restaurantes e hotéis de Brasília
Versão na nuvem com PostgreSQL (Neon) + preenchimento automático via Google Maps (Places API New).
"""
import json
import os
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import date

import psycopg2
from psycopg2.extras import RealDictCursor
import streamlit as st

SEED = [
    ("r", "Dom Francisco", "Contemporânea", "Asa Sul", "$$$"), ("r", "Piantella", "Italiana / Brasileira", "Asa Sul", "$$$"), ("r", "Beirute", "Bar / Árabe", "Asa Sul", "$$"), ("r", "Mangai", "Nordestina (self-service)", "Asa Norte", "$$"), ("r", "Bar Brasília", "Bar / Chopp", "Asa Sul", "$$"), ("r", "Pobre Juan", "Churrascaria", "Plano Piloto", "$$$"), ("h", "Brasília Palace Hotel", "Luxo / Histórico", "Plano Piloto", "$$$$"), ("h", "Kubitschek Plaza Hotel", "Executivo", "Setor Hoteleiro Norte", "$$$"), ("h", "Meliá Brasil 21", "Executivo", "Setor Hoteleiro Sul", "$$$"), ("h", "Windsor Plaza Brasília", "Executivo", "Setor Hoteleiro Sul", "$$$"), ("h", "Royal Tulip Brasília Alvorada", "Resort urbano", "Lago Norte", "$$$$"),
]

RATINGS = {
    "r": [
        ("comida", "Comida"),
        ("atend", "Atendimento"),
        ("amb", "Ambiente"),
        ("custo", "Custo-benefício"),
    ],
    "h": [
        ("quarto", "Quarto"),
        ("atend", "Atendimento"),
        ("local", "Localização"),
        ("cafe", "Café da manhã"),
        ("custo", "Custo-benefício"),
    ],
}
ROOMS = ["", "Standard", "Superior", "Luxo", "Suíte", "Suíte master", "Família", "Outro"]

COLUMNS = [
    "name", "kind", "area", "price", "contact", "done", "done_date",
    "dish_chosen", "dish_eaten", "spent", "room", "nights", "rate",
    "notes", "ratings",
]

NOMES_CAMPOS = {
    "kind": "Tipo / categoria",
    "area": "Região / endereço",
    "price": "Faixa de preço",
    "contact": "Telefone / site",
}

PRECO_GOOGLE = {
    "PRICE_LEVEL_FREE": "Grátis",
    "PRICE_LEVEL_INEXPENSIVE": "$", "PRICE_LEVEL_MODERATE": "$$", "PRICE_LEVEL_EXPENSIVE": "$$$", "PRICE_LEVEL_VERY_EXPENSIVE": "$$$$",
}


# ---------------------------------------------------------------- configurações / secrets
def _get_secret(chave):
    try:
        if chave in st.secrets:
            return str(st.secrets[chave]).strip()
    except Exception:
        pass
    return (os.environ.get(chave) or "").strip()


# ---------------------------------------------------------------- banco na nuvem
@contextmanager
def get_cursor():
    url = _get_secret("DATABASE_URL")
    if not url:
        st.error("Falta configurar DATABASE_URL nos Secrets do Streamlit.")
        st.stop()
    c = psycopg2.connect(url, cursor_factory=RealDictCursor)
    try:
        with c:
            with c.cursor() as cur:
                yield cur
    finally:
        c.close()


@st.cache_resource
def init_db():
    with get_cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS places (
                id SERIAL PRIMARY KEY,
                type TEXT NOT NULL,
                name TEXT, kind TEXT, area TEXT, price TEXT, contact TEXT,
                done INTEGER DEFAULT 0, done_date TEXT,
                dish_chosen TEXT, dish_eaten TEXT, spent REAL DEFAULT 0,
                room TEXT, nights INTEGER DEFAULT 0, rate REAL DEFAULT 0,
                notes TEXT, ratings TEXT DEFAULT '{}'
            )""")
        cur.execute("SELECT COUNT(*) AS total FROM places")
        if cur.fetchone()["total"] == 0:
            cur.executemany(
                "INSERT INTO places (type, name, kind, area, price) VALUES (%s,%s,%s,%s,%s)",
                SEED,
            )


def _norm_name(s):
    """Normaliza nome removendo acentos, espaços extras e diferença de maiúsculas."""
    s = " ".join((s or "").strip().split()).lower()
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch)
    )


def find_duplicate(tipo, name, exclude_id=None):
    """Retorna o nome já cadastrado se houver duplicidade na mesma categoria."""
    alvo = _norm_name(name)
    if not alvo:
        return None
    with get_cursor() as cur:
        cur.execute("SELECT id, name FROM places WHERE LOWER(TRIM(type))=%s", (tipo,))
        for r in cur.fetchall():
            if exclude_id is not None and r["id"] == exclude_id:
                continue
            if _norm_name(r["name"]) == alvo:
                return r["name"]
    return None


def list_places(tipo):
    with get_cursor() as cur:
        cur.execute(
            "SELECT * FROM places WHERE LOWER(TRIM(type))=%s ORDER BY name",
            (tipo,),
        )
        return [dict(r) for r in cur.fetchall()]


def add_place(tipo, name):
    with get_cursor() as cur:
        cur.execute("INSERT INTO places (type, name) VALUES (%s,%s)", (tipo, name))


def update_place(pid, **fields):
    fields = {k: v for k, v in fields.items() if k in COLUMNS}
    if not fields:
        return
    sets = ", ".join(f"{k}=%s" for k in fields)
    with get_cursor() as cur:
        cur.execute(
            f"UPDATE places SET {sets} WHERE id=%s",
            (*fields.values(), pid),
        )


def delete_place(pid):
    with get_cursor() as cur:
        cur.execute("DELETE FROM places WHERE id=%s", (pid,))


# ---------------------------------------------------------------- Google Maps (Places API New)
def lookup_google_maps(name, tipo):
    """Busca os dados oficiais do local no Google Maps usando Places API (New)."""
    api_key = _get_secret("GOOGLE_MAPS_API_KEY")
    if not api_key:
        raise ValueError("Falta configurar GOOGLE_MAPS_API_KEY nos Secrets do Streamlit.")

    what = "hotel" if tipo == "h" else "restaurante"
    payload = {
        "textQuery": f"{what} {name} Brasília DF",
        "languageCode": "pt-BR",
        "regionCode": "BR",
        "pageSize": 1,
        "locationBias": {
            "circle": {
                "center": {"latitude": -15.7939, "longitude": -47.8828},
                "radius": 35000.0,
            }
        },
    }

    field_mask = ",".join([
        "places.displayName",
        "places.formattedAddress",
        "places.primaryTypeDisplayName",
        "places.priceLevel",
        "places.nationalPhoneNumber",
        "places.websiteUri",
    ])
