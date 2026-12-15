"""
Guia Jadson & Andreia - restaurantes e hotéis de Brasília
Versão na nuvem com PostgreSQL (Neon) + Google Maps Places API (New).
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

ROOMS = [
    "",
    "Standard",
    "Superior",
    "Luxo",
    "Suíte",
    "Suíte master",
    "Família",
    "Outro",
]

COLUMNS = [
    "name",
    "kind",
    "area",
    "price",
    "contact",
    "done",
    "done_date",
    "dish_chosen",
    "dish_eaten",
    "spent",
    "room",
    "nights",
    "rate",
    "notes",
    "ratings",
]

NOMES_CAMPOS = {
    "kind": "Tipo / categoria",
    "area": "Região / endereço",
    "price": "Faixa de preço",
    "contact": "Telefone / site",
}

PRECO_GOOGLE = {
    "PRICE_LEVEL_FREE": "Grátis",
    "PRICE_LEVEL_INEXPENSIVE": "$",
    "PRICE_LEVEL_MODERATE": "$$",
    "PRICE_LEVEL_EXPENSIVE": "$$$",
    "PRICE_LEVEL_VERY_EXPENSIVE": "$$$$",
}


# ---------------------------------------------------------------- secrets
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
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS places (
                id SERIAL PRIMARY KEY,
                type TEXT NOT NULL,
                name TEXT,
                kind TEXT,
                area TEXT,
                price TEXT,
                contact TEXT,
                done INTEGER DEFAULT 0,
                done_date TEXT,
                dish_chosen TEXT,
                dish_eaten TEXT,
                spent REAL DEFAULT 0,
                room TEXT,
                nights INTEGER DEFAULT 0,
                rate REAL DEFAULT 0,
                notes TEXT,
                ratings TEXT DEFAULT '{}'
            )
            """
        )
        cur.execute("SELECT COUNT(*) AS total FROM places")
        if cur.fetchone()["total"] == 0:
            cur.executemany(
                "INSERT INTO places (type, name, kind, area, price) VALUES (%s, %s, %s, %s, %s)",
                SEED,
            )


def _norm_name(s):
    s = " ".join((s or "").strip().split()).lower()
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch)
    )


def find_duplicate(tipo, name, exclude_id=None):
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
        cur.execute("INSERT INTO places (type, name) VALUES (%s, %s)", (tipo, name))


def update_place(pid, **fields):
    fields = {k: v for k, v in fields.items() if k in COLUMNS}
    if not fields:
        return
    sets = ", ".join(f"{k}=%s" for k in fields)
    with get_cursor() as cur:
        cur.execute(f"UPDATE places SET {sets} WHERE id=%s", (*fields.values(), pid))


def delete_place(pid):
    with get_cursor() as cur:
        cur.execute("DELETE FROM places WHERE id=%s", (pid,))


# ---------------------------------------------------------------- Google Maps
def lookup_google_maps(name, tipo):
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

    field_mask = ",".join(
        [
            "places.displayName",
            "places.formattedAddress",
            "places.primaryTypeDisplayName",
            "places.priceLevel",
            "places.nationalPhoneNumber",
            "places.websiteUri",
        ]
    )

    req = urllib.request.Request(
        "https://places.googleapis.com/v1/places:searchText",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": field_mask,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detalhe = ""
        try:
            err_json = json.loads(e.read().decode("utf-8"))
            detalhe = err_json.get("error", {}).get("message", "")
        except Exception:
            pass
        raise ValueError(f"Erro do Google Maps ({e.code}): {detalhe or e.reason}")

    places_found = data.get("places") or []
    if not places_found:
        raise ValueError("Lugar não encontrado no Google Maps em Brasília.")

    place = places_found[0]
    categoria = (place.get("primaryTypeDisplayName") or {}).get("text", "")
    endereco = (place.get("formattedAddress") or "").replace(", Brasil", "").strip()
    preco = PRECO_GOOGLE.get(place.get("priceLevel", ""), "")
    tel = (place.get("nationalPhoneNumber") or "").strip()
    site = (place.get("websiteUri") or "").strip()
    contato = " | ".join(x for x in (tel, site) if x)

    return {
        "kind": categoria,
        "area": endereco,
        "price": preco,
        "contact": contato,
    }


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


# ---------------------------------------------------------------- seção isolada
def render_secao(tipo):
    rotulo_feito = "Já visitei" if tipo == "r" else "Já pernoitei"
    rotulo_singular = "restaurante" if tipo == "r" else "hotel"

    if f"msg_global_{tipo}" in st.session_state:
        st.success(st.session_state.pop(f"msg_global_{tipo}"))
    if f"msg_warn_{tipo}" in st.session_state:
        st.warning(st.session_state.pop(f"msg_warn_{tipo}"))

    c1, c2 = st.columns([2, 1])
    busca = (
        c1.text_input(
            "Buscar",
            placeholder="Nome, região, prato..." if tipo == "r" else "Nome, região, quarto...",
            label_visibility="collapsed",
            key=f"busca_{tipo}",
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
        key=f"filtro_{tipo}",
    )

    with st.expander(f"➕ Adicionar {rotulo_singular}"):
        with st.form(f"form_novo_{tipo}", clear_on_submit=True):
            novo = st.text_input(
                "Nome",
                placeholder="Ex.: Taypá" if tipo == "r" else "Ex.: B Hotel Brasília",
                key=f"novo_nome_{tipo}",
            )
            if st.form_submit_button("Adicionar", type="primary"):
                nome_limpo = " ".join(novo.split())
                if not nome_limpo:
                    st.session_state[f"msg_warn_{tipo}"] = "Digite um nome antes de adicionar."
                    st.rerun()
                duplicado = find_duplicate(tipo, nome_limpo)
                if duplicado:
                    st.session_state[f"msg_warn_{tipo}"] = f'Já existe um {rotulo_singular} cadastrado com o nome "{duplicado}".'
                    st.rerun()
                add_place(tipo, nome_limpo)
                st.session_state[f"msg_global_{tipo}"] = f'"{nome_limpo}" adicionado à lista!'
                st.rerun()

    places = list_places(tipo)
    if busca:
        places = [
            p
            for p in places
            if busca
            in " ".join(
                str(p[k] or "")
                for k in ("name", "kind", "area", "notes", "dish_chosen", "dish_eaten", "room")
            ).lower()
        ]
    if filtro.startswith(("Visitados", "Pernoitados")):
        places = [p for p in places if p["done"]]
    elif filtro.startswith("Não"):
        places = [p for p in places if not p["done"]]

    if not places:
        st.info("Nada por aqui ainda.")
        return

    for p in places:
        pid = p["id"]
        ver = st.session_state.get(f"ver_{pid}", 0)
        media = average(p)
        titulo = f"{'✅' if p['done'] else '⬜'} {p['name']}"
        if media:
            titulo += f"  ·  {stars(media)}"

        manter_aberto = (
            f"msg_{pid}" in st.session_state
            or f"msg_ok_{pid}" in st.session_state
            or f"msg_warn_{pid}" in st.session_state
            or st.session_state.get(f"confirm_{pid}", False)
        )

        with st.expander(titulo, expanded=manter_aberto):
            b1, b2 = st.columns(2)
            preencher_click = b1.button("✨ Preencher dados", key=f"fill_{tipo}_{pid}")
            maps_url = (
                "https://www.google.com/maps/search/?api=1&query="
                + urllib.parse.quote(f"{p['name']} Brasília DF")
            )
            b2.link_button("📍 Abrir no Google Maps", maps_url)

            if preencher_click:
                try:
                    with st.spinner("Buscando no Google Maps..."):
                        d = lookup_google_maps(p["name"], tipo)
                    novos = {k: v for k, v in d.items() if v}
                    if novos:
                        update_place(pid, **novos)
                        st.session_state[f"ver_{pid}"] = ver + 1
                        lista_campos = ", ".join(NOMES_CAMPOS[k] for k in novos)
                        st.session_state[f"msg_ok_{pid}"] = f"Preenchido pelo Google Maps: {lista_campos}."
                    else:
                        st.session_state[f"msg_warn_{pid}"] = "O Google Maps não retornou dados extras para este lugar."
                    st.rerun()
                except Exception as e:
                    st.error(str(e))

            if f"msg_{pid}" in st.session_state:
                st.info(st.session_state.pop(f"msg_{pid}"))
            if f"msg_ok_{pid}" in st.session_state:
                st.success(st.session_state.pop(f"msg_ok_{pid}"))
            if f"msg_warn_{pid}" in st.session_state:
                st.warning(st.session_state.pop(f"msg_warn_{pid}"))

            with st.form(f"form_{tipo}_{pid}"):
                a, b = st.columns(2)
                name = a.text_input("Nome", p["name"] or "", key=f"name_{tipo}_{pid}_{ver}")
                kind = b.text_input("Tipo / categoria", p["kind"] or "", key=f"kind_{tipo}_{pid}_{ver}")
                area = a.text_input("Região / endereço", p["area"] or "", key=f"area_{tipo}_{pid}_{ver}")
                price = b.text_input("Faixa de preço", p["price"] or "", key=f"price_{tipo}_{pid}_{ver}")
                contact = st.text_input("Telefone / site", p["contact"] or "", key=f"contact_{tipo}_{pid}_{ver}")

                done = st.checkbox(rotulo_feito, bool(p["done"]), key=f"done_{tipo}_{pid}_{ver}")
                dia = parse_date(p["done_date"])
                done_date = st.date_input("Data", dia, format="DD/MM/YYYY", key=f"date_{tipo}_{pid}_{ver}")

                extra = {}
                if tipo == "r":
                    extra["dish_chosen"] = st.text_input(
                        "Prato escolhido", p["dish_chosen"] or "", key=f"dc_{pid}_{ver}"
                    )
                    extra["dish_eaten"] = st.text_input(
                        "Prato consumido", p["dish_eaten"] or "", key=f"de_{pid}_{ver}"
                    )
                    extra["spent"] = st.number_input(
                        "Quanto gastei (R$)",
                        min_value=0.0,
                        step=10.0,
                        value=float(p["spent"] or 0),
                        key=f"spent_{pid}_{ver}",
                    )
                else:
                    atual = p["room"] if p["room"] in ROOMS else ""
                    extra["room"] = st.selectbox(
                        "Tipo de quarto escolhido",
                        ROOMS,
                        index=ROOMS.index(atual),
                        key=f"room_{pid}_{ver}",
                    )
                    x, y = st.columns(2)
                    extra["nights"] = x.number_input(
                        "Nº de noites",
                        min_value=0,
                        step=1,
                        value=int(p["nights"] or 0),
                        key=f"nights_{pid}_{ver}",
                    )
                    extra["rate"] = y.number_input(
                        "Valor da diária (R$)",
                        min_value=0.0,
                        step=10.0,
                        value=float(p["rate"] or 0),
                        key=f"rate_{pid}_{ver}",
                    )

                st.markdown("**Avaliações** (0 = sem nota)")
                atuais = json.loads(p["ratings"] or "{}")
                notas = {}
                for k, label in RATINGS[tipo]:
                    notas[k] = st.slider(
                        label, 0, 5, int(atuais.get(k, 0)), key=f"r_{tipo}_{k}_{pid}_{ver}"
                    )

                notes = st.text_area("Observações", p["notes"] or "", key=f"notes_{tipo}_{pid}_{ver}")

                if st.form_submit_button("💾 Salvar", type="primary"):
                    nome_limpo = " ".join(name.split())
                    if not nome_limpo:
                        st.session_state[f"msg_warn_{pid}"] = "O nome não pode ficar em branco."
                        st.rerun()
                    duplicado = find_duplicate(tipo, nome_limpo, exclude_id=pid)
                    if duplicado:
                        st.session_state[f"msg_warn_{pid}"] = f'Já existe outro cadastro com o nome "{duplicado}". Escolha outro nome.'
                        st.rerun()
                    update_place(
                        pid,
                        name=nome_limpo,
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

            if st.button("🗑️ Excluir", key=f"del_{tipo}_{pid}"):
                st.session_state[f"confirm_{pid}"] = True
                st.rerun()

            if st.session_state.get(f"confirm_{pid}"):
                st.warning("Excluir definitivamente?")
                e1, e2 = st.columns(2)
                if e1.button("Sim, excluir", key=f"yes_{tipo}_{pid}"):
                    delete_place(pid)
                    st.session_state.pop(f"confirm_{pid}", None)
                    st.session_state[f"msg_global_{tipo}"] = f'"{p["name"]}" removido.'
                    st.rerun()
                if e2.button("Cancelar", key=f"no_{tipo}_{pid}"):
                    st.session_state.pop(f"confirm_{pid}", None)
                    st.rerun()


# ---------------------------------------------------------------- interface
st.set_page_config(page_title="Guia Jadson & Andreia", page_icon="🍽️", layout="centered")
init_db()

st.title("🍽️ Guia Jadson & Andreia")
st.caption("Restaurantes e hotéis de Brasília")

tab_restaurantes, tab_hoteis = st.tabs(["🍽️ Restaurantes", "🏨 Hotéis"])

with tab_restaurantes:
    render_secao("r")

with tab_hoteis:
    render_secao("h")
