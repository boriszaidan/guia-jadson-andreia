"""
Guia Jadson & Andreia - restaurantes e hotéis de Brasília
Versão na nuvem com PostgreSQL (Neon) + preenchimento inteligente com dados do Google Maps.
"""
import json
import os
import re
import unicodedata
import urllib.parse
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

NOMES_CAMPOS = {
    "kind": "Tipo / categoria",
    "area": "Região / endereço",
    "price": "Faixa de preço",
    "contact": "Telefone / site",
}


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
        cur.execute("SELECT id, name FROM places WHERE type=%s", (tipo,))
        for r in cur.fetchall():
            if exclude_id is not None and r["id"] == exclude_id:
                continue
            if _norm_name(r["name"]) == alvo:
                return r["name"]
    return None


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


def _limpar_linha(linha):
    """Remove rótulos comuns e ícones no início de linhas copiadas do Google Maps."""
    linha = re.sub(r"^(?:Endereço|Endereco|Localização|Telefone|Site|Website|Preço|Categoria)\s*:\s*", "", linha, flags=re.I)
    linha = re.sub(r"^[\W_]+(?=[A-Za-zÀ-ÿ0-9])", "", linha)
    return " ".join(linha.split()).strip()


def _extrair_categoria_texto(linhas, texto_completo, tipo):
    prefixos = (
        r"^(?:Hotel(?:\s+\d+\s+estrelas)?|Resort|Pousada|Hostel|Flat|Albergue|Apart-hotel)\b"
        if tipo == "h"
        else r"^(?:Restaurante|Churrascaria|Pizzaria|Hamburgueria|Bar|Pub|Bistr[oô]|Cafeteria|Caf[eé]|Padaria|Confeitaria|Lanchonete|Sorveteria|Steakhouse|Buffet|Self-service|Cozinha|Comida|Sushi|Izakaya|Trattoria|Cantina|Osteria|Tapas|Gelateria)\b"
    )
    for raw in linhas:
        l = _limpar_linha(raw)
        if not l or len(l) > 65:
            continue
        if re.search(prefixos, l, re.I) and not re.search(r"https?://|\d{4}-\d{4}|bras[ií]lia\s*[-,]\s*df", l, re.I):
            return l

    t = texto_completo.lower()
    if tipo == "h":
        opcoes = [
            ("hotel 5 estrelas", "Hotel 5 estrelas"),
            ("hotel 4 estrelas", "Hotel 4 estrelas"),
            ("hotel 3 estrelas", "Hotel 3 estrelas"),
            ("resort", "Resort"),
            ("boutique", "Hotel Boutique"),
            ("luxo", "Luxo"),
            ("executivo", "Executivo"),
            ("pousada", "Pousada"),
            ("flat", "Flat / Hotel"),
            ("hotel", "Hotel"),
        ]
    else:
        opcoes = [
            ("churrascaria", "Churrascaria"),
            ("italiana", "Italiana"),
            ("italiano", "Italiana"),
            ("japonesa", "Japonesa"),
            ("japonês", "Japonesa"),
            ("árabe", "Árabe"),
            ("nordestina", "Nordestina"),
            ("pizzaria", "Pizzaria"),
            ("hamburgueria", "Hamburgueria"),
            ("francesa", "Francesa"),
            ("francês", "Francesa"),
            ("peruana", "Peruana"),
            ("peruano", "Peruana"),
            ("mexicana", "Mexicana"),
            ("portuguesa", "Portuguesa"),
            ("mineira", "Mineira"),
            ("frutos do mar", "Frutos do mar"),
            ("contemporânea", "Contemporânea"),
            ("contemporâneo", "Contemporânea"),
            ("brasileira", "Brasileira"),
            ("cafeteria", "Cafeteria"),
            ("bistrô", "Bistrô"),
            ("bar", "Bar"),
        ]
    for palavra, rotulo in opcoes:
        if palavra in t:
            return rotulo
    return ""


def _extrair_endereco_maps(linhas, current_name=""):
    padrao_quadra = (
        r"\b(?:CLS|CLN|SQS|SQN|SHS|SHN|SHTN|SHIN|SHIS|SCLN|SCLS|SCS|SCN|SCES|CRS|CRN|"
        r"QI|QL|SMAS|SIA|SIG|SAAN|STN|EQS|EQN|QNA|QNB|QNC|QND|QNE|QNF|QS|QN)\b"
    )
    padrao_regiao = (
        r"\b(?:Bras[ií]lia\s*[-,]\s*DF|Asa Sul|Asa Norte|Lago Sul|Lago Norte|Sudoeste|"
        r"Noroeste|Plano Piloto|Setor Hoteleiro|Pont[aã]o|Águas Claras|Aguas Claras|"
        r"ParkShopping|Iguatemi|Pier 21|Guará|Taguatinga|Cruzeiro|Octogonal|"
        r"Bloco|Quadra|Conjunto|Trecho|Loja|CEP|7\d{4}-?\d{3})\b"
    )
    nome_norm = _norm_name(current_name)

    melhor = ""
    for raw in linhas:
        l = _limpar_linha(raw)
        if not l or _norm_name(l) == nome_norm:
            continue
        if re.search(r"https?://|maps\.app\.goo\.gl", l, re.I):
            continue
        if re.fullmatch(r"(?:\+?55\s*)?\(?\d{2}\)?[\s.-]*9?\d{4}[-\s.]?\d{4}", l):
            continue
        if re.search(padrao_quadra, l, re.I) or re.search(padrao_regiao, l, re.I):
            if len(l) > len(melhor):
                melhor = l
    return melhor


def parse_google_maps_text(texto, tipo, current_name=""):
    """Extrai categoria, endereço, faixa de preço, telefone e site do texto copiado do Google Maps."""
    linhas = [l.strip() for l in (texto or "").splitlines() if l.strip()]
    completo = "\n".join(linhas)

    # 1) Telefone
    tel_match = re.search(
        r"(?:\+?55\s*)?\(?\d{2}\)?[\s.-]*9?\d{4}[-\s.]?\d{4}|0800[\s.-]?\d{3}[\s.-]?\d{4}",
        completo,
    )
    tel = tel_match.group(0).strip() if tel_match else ""

    # 2) Site (ignora links do próprio Google Maps)
    site = ""
    urls = re.findall(
        r"(?:https?://[^\s]+|\b(?:www\.)?[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:com\.br|com|org\.br|org|net|gov\.br|io|app|me|site|online|restaurant|hotel|br)(?:/[^\s]*)?)",
        completo,
        re.I,
    )
    for u in urls:
        u_limpo = u.rstrip(".,;)")
        if not any(
            ign in u_limpo.lower()
            for ign in ("maps.app.goo.gl", "goo.gl/maps", "google.com/maps", "g.page")
        ):
            site = u_limpo
            break

    contato = " | ".join(x for x in (tel, site) if x)

    # 3) Faixa de preço (aceita "R$ 100–200", "R$ 200+" ou "$$$")
    preco = ""
    faixa_rs = re.search(
        r"R\$\s*\d[\d.,]*(?:\s*[–-]\s*(?:R\$\s*)?\d[\d.,]*|\+)?",
        completo,
        re.I,
    )
    if faixa_rs:
        preco = " ".join(faixa_rs.group(0).split())
    else:
        cifroes = re.search(r"(?<![A-Za-z0-9\$])(\${1,4})(?!\s*\d|\$)", completo)
        if cifroes:
            preco = cifroes.group(1)

    # 4) Endereço e Categoria
    endereco = _extrair_endereco_maps(linhas, current_name)
    categoria = _extrair_categoria_texto(linhas, completo, tipo)

    return {
        "kind": categoria,
        "area": endereco,
        "price": preco,
        "contact": contato,
    }


# ---------------------------------------------------------------- interface
st.set_page_config(page_title="Guia Jadson & Andreia", page_icon="🍽️", layout="centered")
init_db()

st.title("🍽️ Guia Jadson & Andreia")
st.caption("Restaurantes e hotéis de Brasília")

if "msg_global" in st.session_state:
    st.success(st.session_state.pop("msg_global"))
if "msg_warn" in st.session_state:
    st.warning(st.session_state.pop("msg_warn"))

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
        if st.form_submit_button("Adicionar", type="primary"):
            nome_limpo = " ".join(novo.split())
            if not nome_limpo:
                st.session_state["msg_warn"] = "Digite um nome antes de adicionar."
                st.rerun()
            duplicado = find_duplicate(tipo, nome_limpo)
            if duplicado:
                rotulo_tipo = "restaurante" if tipo == "r" else "hotel"
                st.session_state["msg_warn"] = (
                    f'Já existe um {rotulo_tipo} cadastrado com o nome "{duplicado}".'
                )
                st.rerun()
            add_place(tipo, nome_limpo)
            st.session_state["msg_global"] = f'"{nome_limpo}" adicionado à lista!'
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
    ver = st.session_state.get(f"ver_{pid}", 0)
    media = average(p)
    titulo = f"{'✅' if p['done'] else '⬜'} {p['name']}"
    if media:
        titulo += f"  ·  {stars(media)}"

    manter_aberto = (
        f"msg_{pid}" in st.session_state
        or f"msg_ok_{pid}" in st.session_state
        or f"msg_warn_{pid}" in st.session_state
        or st.session_state.get(f"fill_open_{pid}", False)
        or st.session_state.get(f"confirm_{pid}", False)
    )

    with st.expander(titulo, expanded=manter_aberto):
        b1, b2 = st.columns(2)
        if b1.button("✨ Preencher dados", key=f"open_fill_{pid}"):
            st.session_state[f"fill_open_{pid}"] = not st.session_state.get(
                f"fill_open_{pid}", False
            )
            st.rerun()

        maps_url = (
            "https://www.google.com/maps/search/?api=1&query="
            + urllib.parse.quote(f"{p['name']} Brasília DF")
        )
        b2.link_button("📍 Abrir no Google Maps", maps_url)

        if st.session_state.get(f"fill_open_{pid}", False):
            with st.form(f"form_fill_{pid}", clear_on_submit=True):
                texto_maps = st.text_area(
                    "Cole aqui as informações copiadas do Google Maps",
                    placeholder=(
                        "Exemplo:\n"
                        "Restaurante contemporâneo\n"
                        "R$ 100–200\n"
                        "CLS 402 Bloco B - Asa Sul, Brasília - DF\n"
                        "(61) 3224-8429\n"
                        "domfrancisco.com.br"
                    ),
                    height=130,
                )
                f1, f2 = st.columns(2)
                aplicar = f1.form_submit_button("✨ Preencher campos", type="primary")
                cancelar = f2.form_submit_button("Cancelar")

                if cancelar:
                    st.session_state[f"fill_open_{pid}"] = False
                    st.rerun()

                if aplicar:
                    if not texto_maps.strip():
                        st.session_state[f"msg_warn_{pid}"] = (
                            "Cole primeiro o texto copiado do Google Maps."
                        )
                        st.rerun()
                    extraidos = parse_google_maps_text(texto_maps, tipo, p["name"] or "")
                    novos = {k: v for k, v in extraidos.items() if v}
                    if novos:
                        update_place(pid, **novos)
                        st.session_state[f"ver_{pid}"] = ver + 1
                        st.session_state[f"fill_open_{pid}"] = False
                        lista_campos = ", ".join(NOMES_CAMPOS[k] for k in novos)
                        st.session_state[f"msg_ok_{pid}"] = (
                            f"Campos preenchidos: {lista_campos}."
                        )
                    else:
                        st.session_state[f"msg_warn_{pid}"] = (
                            "Não reconheci endereço, preço, tipo ou contato nesse texto. "
                            "Tente copiar a ficha completa do Google Maps."
                        )
                    st.rerun()

        if f"msg_{pid}" in st.session_state:
            st.info(st.session_state.pop(f"msg_{pid}"))
        if f"msg_ok_{pid}" in st.session_state:
            st.success(st.session_state.pop(f"msg_ok_{pid}"))
        if f"msg_warn_{pid}" in st.session_state:
            st.warning(st.session_state.pop(f"msg_warn_{pid}"))

        with st.form(f"form_{pid}"):
            a, b = st.columns(2)
            name = a.text_input("Nome", p["name"] or "", key=f"name_{pid}_{ver}")
            kind = b.text_input("Tipo / categoria", p["kind"] or "", key=f"kind_{pid}_{ver}")
            area = a.text_input("Região / endereço", p["area"] or "", key=f"area_{pid}_{ver}")
            price = b.text_input("Faixa de preço", p["price"] or "", key=f"price_{pid}_{ver}")
            contact = st.text_input("Telefone / site", p["contact"] or "", key=f"contact_{pid}_{ver}")

            done = st.checkbox(rotulo_feito, bool(p["done"]), key=f"done_{pid}_{ver}")
            dia = parse_date(p["done_date"])
            done_date = st.date_input("Data", dia, format="DD/MM/YYYY", key=f"date_{pid}_{ver}")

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
                    label, 0, 5, int(atuais.get(k, 0)), key=f"r_{k}_{pid}_{ver}"
                )

            notes = st.text_area("Observações", p["notes"] or "", key=f"notes_{pid}_{ver}")

            if st.form_submit_button("💾 Salvar", type="primary"):
                nome_limpo = " ".join(name.split())
                if not nome_limpo:
                    st.session_state[f"msg_warn_{pid}"] = "O nome não pode ficar em branco."
                    st.rerun()
                duplicado = find_duplicate(tipo, nome_limpo, exclude_id=pid)
                if duplicado:
                    st.session_state[f"msg_warn_{pid}"] = (
                        f'Já existe outro cadastro com o nome "{duplicado}". Escolha outro nome.'
                    )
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
