"""
Guia Jadson & Andreia - restaurantes e hotéis de Brasília
Versão na nuvem com PostgreSQL (Neon) + busca gratuita (OpenStreetMap + ddgs).
"""
import json
import os
import re
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import date

import psycopg2
from psycopg2.extras import RealDictCursor
import streamlit as st

SEED = [
    ("r", "Dom Francisco", "Contemporânea", "Asa Sul", "$$$"),
    ("r", "Piantella", "Italiana / Brasileira", "Asa Sul", "$$$"),
    ("r", "Beirute", "Bar / Árabe", "Asa Sul", "$$"),
    ("r", "Mangai", "Nordestina (self-service)", "Asa Norte", "$$"),
    ("r", "Bar Brasília", "Bar / Chopp", "Asa Sul", "$$"),
    ("r", "Pobre Juan", "Churrascaria", "Plano Piloto", "$$$"),
    ("h", "Brasília Palace Hotel", "Luxo / Histórico", "Plano Piloto", "$$$$"),
    ("h", "Kubitschek Plaza Hotel", "Executivo", "Setor Hoteleiro Norte", "$$$"),
    ("h", "Meliá Brasil 21", "Executivo", "Setor Hoteleiro Sul", "$$$"),
    ("h", "Windsor Plaza Brasília", "Executivo", "Setor Hoteleiro Sul", "$$$"),
    ("h", "Royal Tulip Brasília Alvorada", "Resort urbano", "Lago Norte", "$$$$"),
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


# ---------------------------------------------------------------- banco na nuvem
def _get_db_url():
    try:
        if "DATABASE_URL" in st.secrets:
            return str(st.secrets["DATABASE_URL"]).strip()
    except Exception:
        pass
    return (os.environ.get("DATABASE_URL") or "").strip()


@contextmanager
def get_cursor():
    url = _get_db_url()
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


def list_places(tipo):
    with get_cursor() as cur:
        cur.execute("SELECT * FROM places WHERE type=%s ORDER BY name", (tipo,))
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


# ---------------------------------------------------------------- utilidades
def average(p):
    vals = [v for v in json.loads(p["ratings"] or "{}").values() if v]
    return sum(vals) / len(vals) if vals else 0


def stars(x):
    n = round(x)
    return "★" * n + "☆" * (5 - n)


def parse_date(iso_str):
    if not iso_str:
        return date.today()
    try:
        return date.fromisoformat(iso_str)
    except ValueError:
        return date.today()


def _buscar_osm(name, tipo):
    """Busca gratuita de endereço, categoria e contato no OpenStreetMap (Nominatim)."""
    params = urllib.parse.urlencode({
        "q": f"{name}, Brasília, DF",
        "format": "jsonv2",
        "addressdetails": 1,
        "extratags": 1,
        "limit": 3,
        "countrycodes": "br",
    })
    req = urllib.request.Request(
        f"https://nominatim.openstreetmap.org/search?{params}",
        headers={"User-Agent": "GuiaJadsonAndreia/1.0 (uso pessoal)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            itens = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}

    if not itens:
        return {}

    alvos = (
        ("hotel", "hostel", "motel", "guest_house", "resort")
        if tipo == "h"
        else ("restaurant", "bar", "pub", "cafe", "fast_food", "food_court")
    )
    item = next((i for i in itens if i.get("type") in alvos), itens[0])

    addr = item.get("address", {})
    tags = item.get("extratags", {})

    partes_end = [
        addr.get("road"),
        addr.get("house_number"),
        addr.get("suburb") or addr.get("neighbourhood") or addr.get("city_district"),
    ]
    endereco = ", ".join(p for p in partes_end if p)

    categoria = (tags.get("cuisine") or "").replace(";", ", ").replace("_", " ").strip()
    if not categoria and item.get("type"):
        traducao = {
            "restaurant": "Restaurante",
            "bar": "Bar",
            "pub": "Pub / Bar",
            "cafe": "Café",
            "fast_food": "Lanchonete",
            "hotel": "Hotel",
            "resort": "Resort",
            "hostel": "Hostel",
        }
        categoria = traducao.get(item["type"], "")

    tel = tags.get("phone") or tags.get("contact:phone") or ""
    site = tags.get("website") or tags.get("contact:website") or ""
    contato = " | ".join(x for x in (tel, site) if x)

    return {"categoria": categoria, "endereco": endereco, "contato": contato}


def lookup_online(name, tipo):
    """Busca gratuita combinando OpenStreetMap (Nominatim) + metabusca web (ddgs)."""
    dados = {"categoria": "", "endereco": "", "preco": "", "contato": "", "resumo": ""}
    dados.update({k: v for k, v in _buscar_osm(name, tipo).items() if v})

    resultados = []
    try:
        from ddgs import DDGS

        what = "hotel" if tipo == "h" else "restaurante"
        query = f"{what} {name} Brasília DF endereço telefone"
        with DDGS() as ddgs:
            resultados = list(ddgs.text(query, region="br-pt", max_results=4))
    except Exception:
        resultados = []

    if resultados:
        texto = " ".join(
            f"{r.get('title', '')} {r.get('body', '')}" for r in resultados
        )

        if not dados["contato"]:
            tel = re.search(r"\(61\)\s*\d{4,5}[-\s]?\d{4}", texto)
            site = next(
                (
                    r.get("href", "")
                    for r in resultados
                    if not any(
                        dom in r.get("href", "")
                        for dom in ("tripadvisor", "yelp", "google.", "facebook", "instagram")
                    )
                ),
                resultados[0].get("href", ""),
            )
            dados["contato"] = " | ".join(
                x for x in (tel.group(0) if tel else "", site) if x
            )

        preco = re.search(r"(?<![A-Za-z0-9\$])(\${1,4})(?!\s*\d|\$)", texto)
        if preco:
            dados["preco"] = preco.group(1)

        resumo = (resultados[0].get("body") or "").strip()
        dados["resumo"] = resumo[:220] + ("..." if len(resumo) > 220 else "")

    if not any(v for k, v in dados.items() if k != "resumo") and not resultados:
        raise ValueError("Nenhum dado encontrado para esse lugar em Brasília.")

    return dados


def clear_lookup_fields(pid, campos):
    for campo in campos:
        st.session_state.pop(f"{campo}_{pid}", None)


# ---------------------------------------------------------------- interface
st.set_page_config(page_title="Guia Jadson & Andreia", page_icon="🍽️", layout="centered")
init_db()

st.title("🍽️ Guia Jadson & Andreia")
st.caption("Restaurantes e hotéis de Brasília: marque, avalie e anote.")

if "msg_global" in st.session_state:
    st.success(st.session_state.pop("msg_global"))

aba = st.radio(
    "Seção",
    ["Restaurantes", "Hotéis"],
    horizontal=True,
    label_visibility="collapsed",
)
tipo = "r" if aba == "Restaurantes" else "h"
rotulo_feito = "Já visitei" if tipo == "r" else "Já pernoitei"

c1, c2 = st.columns([2, 1])
busca = (
    c1.text_input(
        "Buscar",
        placeholder="Nome, região, prato...",
        label_visibility="collapsed",
    )
    .lower()
    .strip()
)
filtro = c2.selectbox(
    "Filtro",
    [
        "Todos",
        "Visitados" if tipo == "r" else "Pernoitados",
        "Não visitados" if tipo == "r" else "Não pernoitados",
    ],
    label_visibility="collapsed",
)

with st.expander("➕ Adicionar " + ("restaurante" if tipo == "r" else "hotel")):
    with st.form(f"form_novo_{tipo}", clear_on_submit=True):
        novo = st.text_input(
            "Nome",
            placeholder="Ex.: Taypá" if tipo == "r" else "Ex.: B Hotel Brasília",
        )
        if st.form_submit_button("Adicionar", type="primary") and novo.strip():
            add_place(tipo, novo.strip())
            st.session_state["msg_global"] = f'"{novo.strip()}" adicionado à lista!'
            st.rerun()

places = list_places(tipo)
if busca:
    places = [
        p
        for p in places
        if busca
        in " ".join(
            str(p[k] or "")
            for k in ("name", "kind", "area", "notes", "dish_chosen", "dish_eaten")
        ).lower()
    ]
if filtro.startswith(("Visitados", "Pernoitados")):
    places = [p for p in places if p["done"]]
elif filtro.startswith("Não"):
    places = [p for p in places if not p["done"]]

if not places:
    st.info("Nada por aqui ainda.")

for p in places:
    pid = p["id"]
    media = average(p)
    titulo = f"{'✅' if p['done'] else '⬜'} {p['name']}"
    if media:
        titulo += f"  ·  {stars(media)}"

    manter_aberto = (
        f"msg_{pid}" in st.session_state
        or f"msg_ok_{pid}" in st.session_state
        or st.session_state.get(f"confirm_{pid}", False)
    )

    with st.expander(titulo, expanded=manter_aberto):
        b1, b2 = st.columns(2)
        buscar_click = b1.button("🔍 Buscar dados grátis", key=f"look_{pid}")
        maps_url = (
            "https://www.google.com/maps/search/?api=1&query="
            + urllib.parse.quote(f"{p['name']} Brasília DF")
        )
        b2.link_button("📍 Abrir no Google Maps", maps_url)

        if buscar_click:
            try:
                with st.spinner("Buscando no OpenStreetMap e na web..."):
                    d = lookup_online(p["name"], tipo)
                mapa = {
                    "kind": d.get("categoria"),
                    "area": d.get("endereco"),
                    "price": d.get("preco"),
                    "contact": d.get("contato"),
                }
                novos = {k: str(v) for k, v in mapa.items() if v and not p[k]}
                if novos:
                    update_place(pid, **novos)
                    clear_lookup_fields(pid, novos.keys())
                resumo = d.get("resumo", "")
                st.session_state[f"msg_{pid}"] = (
                    f"{len(novos)} campo(s) preenchido(s). {resumo} Confira os dados."
                ).strip()
                st.rerun()
            except Exception as e:
                st.error(f"Não consegui buscar agora: {e}")

        if f"msg_{pid}" in st.session_state:
            st.info(st.session_state.pop(f"msg_{pid}"))
        if f"msg_ok_{pid}" in st.session_state:
            st.success(st.session_state.pop(f"msg_ok_{pid}"))

        with st.form(f"form_{pid}"):
            a, b = st.columns(2)
            name = a.text_input("Nome", p["name"] or "", key=f"name_{pid}")
            kind = b.text_input("Tipo / categoria", p["kind"] or "", key=f"kind_{pid}")
            area = a.text_input("Região / endereço", p["area"] or "", key=f"area_{pid}")
            price = b.text_input("Faixa de preço", p["price"] or "", key=f"price_{pid}")
            contact = st.text_input("Telefone / site", p["contact"] or "", key=f"contact_{pid}")

            done = st.checkbox(rotulo_feito, bool(p["done"]), key=f"done_{pid}")
            dia = parse_date(p["done_date"])
            done_date = st.date_input("Data", dia, format="DD/MM/YYYY", key=f"date_{pid}")

            extra = {}
            if tipo == "r":
                extra["dish_chosen"] = st.text_input(
                    "Prato escolhido", p["dish_chosen"] or "", key=f"dc_{pid}"
                )
                extra["dish_eaten"] = st.text_input(
                    "Prato consumido", p["dish_eaten"] or "", key=f"de_{pid}"
                )
                extra["spent"] = st.number_input(
                    "Quanto gastei (R$)",
                    min_value=0.0,
                    step=10.0,
                    value=float(p["spent"] or 0),
                    key=f"spent_{pid}",
                )
            else:
                atual = p["room"] if p["room"] in ROOMS else ""
                extra["room"] = st.selectbox(
                    "Tipo de quarto escolhido",
                    ROOMS,
                    index=ROOMS.index(atual),
                    key=f"room_{pid}",
                )
                x, y = st.columns(2)
                extra["nights"] = x.number_input(
                    "Nº de noites",
                    min_value=0,
                    step=1,
                    value=int(p["nights"] or 0),
                    key=f"nights_{pid}",
                )
                extra["rate"] = y.number_input(
                    "Valor da diária (R$)",
                    min_value=0.0,
                    step=10.0,
                    value=float(p["rate"] or 0),
                    key=f"rate_{pid}",
                )

            st.markdown("**Avaliações** (0 = sem nota)")
            atuais = json.loads(p["ratings"] or "{}")
            notas = {}
            for k, label in RATINGS[tipo]:
                notas[k] = st.slider(
                    label, 0, 5, int(atuais.get(k, 0)), key=f"r_{k}_{pid}"
                )

            notes = st.text_area("Observações", p["notes"] or "", key=f"notes_{pid}")

            if st.form_submit_button("💾 Salvar", type="primary"):
                update_place(
                    pid,
                    name=name,
                    kind=kind,
                    area=area,
                    price=price,
                    contact=contact,
                    done=int(done),
                    done_date=done_date.isoformat() if done else None,
                    notes=notes,
                    ratings=json.dumps(notas),
                    **extra,
                )
                st.session_state[f"msg_ok_{pid}"] = "Alterações salvas!"
                st.rerun()

        if st.button("🗑️ Excluir", key=f"del_{pid}"):
            st.session_state[f"confirm_{pid}"] = True
            st.rerun()

        if st.session_state.get(f"confirm_{pid}"):
            st.warning("Excluir definitivamente?")
            e1, e2 = st.columns(2)
            if e1.button("Sim, excluir", key=f"yes_{pid}"):
                delete_place(pid)
                st.session_state.pop(f"confirm_{pid}", None)
                st.session_state["msg_global"] = f'"{p["name"]}" removido.'
                st.rerun()
            if e2.button("Cancelar", key=f"no_{pid}"):
                st.session_state.pop(f"confirm_{pid}", None)
                st.rerun()

st.caption("Os itens iniciais são sugestões; confira endereços e preços antes de ir.")
