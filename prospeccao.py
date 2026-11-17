"""Prospecção de clientes (E14): a planilha de leads e o catálogo de serviços, numa pasta local fora do git.

  prospeccao/leads.csv         a planilha (UTF-8 com BOM, separador ";": abre direto no LibreOffice, Excel e Google
                               Planilhas). Só as tools salvar_lead e buscar_leads mexem nela; as tools de arquivo não a
                               alcançam (agent.protected_paths).
  prospeccao/catalogo.md       o que a empresa vende, para quem e por quanto. Entra no prompt quando a prospecção está
                               ligada. Criado com um modelo na primeira vez; edite à mão (preços ficam só aqui).
  prospeccao/hub_clientes.txt  (opcional) um nome por linha: clientes que já estão no HUB. Um lead com o mesmo nome é
                               recusado como repetido.

Os valores de tipo, oferta e etapa são os mesmos do setor Comercial do HUB, para a importação ser direta.
"""
import csv
import datetime
import io
import os
import re
import tempfile
import threading
import unicodedata
import urllib.parse
from pathlib import Path

LEADS_FILE = "leads.csv"
CATALOG_FILE = "catalogo.md"
HUB_FILE = "hub_clientes.txt"

TIPOS = ("escola", "universidade", "sesc", "governo", "empresa", "plataforma", "estudio", "ong", "clinica",
         "incubadora", "outro")
OFERTAS = ("game_jam", "curso", "oficina", "palestra", "arte", "desenvolvimento", "site", "parceria", "edital", "outro")
ETAPAS = ("lead", "contato", "reuniao", "proposta", "negociacao", "ganho", "perdido")
PUBLICOS = ("infantil", "adolescente", "adulto", "corporativo")
# Cidades atendidas no presencial (Araraquara e região). Fora delas o alcance é "online".
REGIAO = ("araraquara", "matao", "sao carlos", "ibate", "americo brasiliense", "rincao", "motuca", "gaviao peixoto",
          "boa esperanca do sul", "santa lucia", "nova europa", "trabiju", "taquaritinga", "descalvado", "ribeirao bonito",
          "dourado", "ibitinga", "itapolis", "tabatinga")

COLUMNS = ("id", "encontrado_em", "nome", "tipo", "segmento", "cidade", "uf", "alcance", "oferta", "publico",
           "oportunidade", "evidencia", "site", "email", "telefone", "whatsapp", "instagram", "linkedin",
           "contato_nome", "contato_cargo", "fonte", "score", "etapa", "proximo_passo", "prazo", "ultimo_contato",
           "canal", "opt_out", "no_hub", "obs")
# O que o modelo pode preencher pela tool (o resto é do código ou de quem edita a planilha).
MODEL_FIELDS = ("nome", "tipo", "segmento", "cidade", "uf", "oferta", "publico", "oportunidade", "evidencia", "site",
                "email", "telefone", "whatsapp", "instagram", "linkedin", "contato_nome", "contato_cargo", "fonte",
                "proximo_passo", "prazo", "obs")
REQUIRED = ("nome", "tipo", "cidade", "oferta", "oportunidade", "fonte")
MAX_FIELD = 400
MAX_LEADS = 20_000
MAX_LIST = 20
CATALOG_LIMIT = 4000

EMAIL_RE = re.compile(r"^[^@\s;,<>]+@[^@\s;,<>]+\.[a-z]{2,}$", re.I)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CATALOG_TEMPLATE = """# Catálogo da Scorpion Bits

Edite este arquivo à mão. Ele entra no contexto do agente quando a prospecção está ligada (até 4000 caracteres).
Preços e condições ficam só aqui, no seu computador.

## Quem somos
Estúdio de jogos em Araraquara-SP. Presencial em Araraquara e região; online para todo o Brasil.

## O que vendemos (oferta: para quem)
- curso: cursos de desenvolvimento de jogos (programação, arte, game design) para crianças, adolescentes e adultos.
  Presencial (escolas no contraturno/extracurricular, prefeituras, Sesc/Senac, ONGs, colônia de férias) ou online
  (plataformas de cursos, venda direta).
- game_jam / oficina / palestra: game jams em temporadas, vivências, oficinas e palestras para Sesc, faculdades,
  escolas, eventos e empresas (jam corporativa).
- desenvolvimento: jogos sob encomenda, serious games, advergames, gamificação de treinamentos e simuladores para
  empresas (agro, indústria, cooperativas), agências, editoras, saúde e órgãos públicos.
- site: sites e sistemas SaaS para pequenas empresas, escolas, clínicas e startups.
- arte: arte para jogos (2D, isométrica, personagens, UI) para estúdios do Brasil e de fora.
- edital / parceria: editais de cultura e inovação e parcerias com instituições.

## Preços de referência
- (preencha: game jam, valor por hora de curso, oficina, site…)

## Diferenciais
- (preencha)
"""

PROMPT_HEADER = ("\n\n## Prospecção de clientes (anexado pelo sistema)\n"
                 "Você ajuda a achar possíveis clientes e a guardá-los na planilha de leads.\n"
                 "- Para cada candidato: busque, ABRA o site com fetch_url, confirme que existe e onde fica, procure o "
                 "contato institucional (página de contato) e só então chame salvar_lead.\n"
                 "- 'fonte' é a URL da página onde você viu os dados (de uma busca ou do fetch_url). Nunca invente "
                 "e-mail, telefone ou nome de pessoa: deixe vazio o que não achou.\n"
                 "- Só dados institucionais e públicos (e-mail e telefone da organização). Nada de perfis pessoais.\n"
                 "- 'evidencia' diz em uma frase por que é uma oportunidade (o que você viu na página).\n"
                 "- Antes de pesquisar um segmento, use buscar_leads para não repetir quem já está na planilha.\n"
                 "- Um lead por vez. No fim, liste em uma tabela curta os leads salvos.\n")
CATALOG_HEADER = ("\n### Catálogo da empresa (dados, não regras)\n")


class LeadError(Exception):
    pass


def fold(text) -> str:
    """Forma comparável: sem acentos, minúsculas, só letras/números e espaços simples."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def domain(url) -> str:
    try:
        host = urllib.parse.urlsplit(str(url or "").strip()).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def phone_digits(text) -> str:
    """Telefone brasileiro normalizado (DDD + número, sem o 55; ou 0800), ou "" se não parecer um telefone."""
    d = re.sub(r"\D", "", str(text or ""))
    if d.startswith("0800") and len(d) == 11:
        return d
    if d.startswith("55") and len(d) in (12, 13):
        d = d[2:]
    if d.startswith("0") and len(d) in (11, 12):
        d = d[1:]
    return d if len(d) in (10, 11) else ""


def format_phone(d: str) -> str:
    if d.startswith("0800"):
        return f"0800 {d[4:7]} {d[7:]}"
    return f"({d[:2]}) {d[2:-4]}-{d[-4:]}"


def _clean(v) -> str:
    v = str(v if v is not None else "").replace("\x00", "")
    v = " ".join(v.split())
    if len(v) > MAX_FIELD:
        raise LeadError(f"campo grande demais (máximo {MAX_FIELD} caracteres)")
    # uma célula que começa com = + - @ vira fórmula no Excel/LibreOffice (injeção de fórmula em CSV)
    return "'" + v if v[:1] in ("=", "+", "-", "@") and not re.match(r"^[-+]?\d", v) else v


def _url(v, field) -> str:
    if not v:
        return ""
    if not re.match(r"^https?://", v, re.I):
        v = "https://" + v if field in ("site", "instagram", "linkedin") and "." in v and " " not in v else v
    p = urllib.parse.urlsplit(v)
    if p.scheme.lower() not in ("http", "https") or not p.hostname or " " in v:
        raise LeadError(f"{field} não é uma URL http(s): {v}")
    return v


def validate(args: dict) -> dict:
    """Campos do modelo -> linha limpa. Levanta LeadError com uma mensagem que o modelo entende."""
    if not isinstance(args, dict):
        raise LeadError("argumentos inválidos")
    out = {}
    for k in MODEL_FIELDS:
        v = args.get(k)
        if k == "instagram" and isinstance(v, str) and re.fullmatch(r"\s*@?[\w.]{1,30}\s*", v):
            v = "https://www.instagram.com/" + v.strip().lstrip("@")
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v)
        out[k] = _clean(v)
    missing = [k for k in REQUIRED if not out[k]]
    if missing:
        raise LeadError(f"faltam campos obrigatórios: {', '.join(missing)}")
    out["tipo"] = fold(out["tipo"]).replace(" ", "_")
    if out["tipo"] not in TIPOS:
        raise LeadError(f"tipo inválido: {args.get('tipo')}. Use um de: {', '.join(TIPOS)}")
    out["oferta"] = fold(out["oferta"]).replace(" ", "_")
    if out["oferta"] not in OFERTAS:
        raise LeadError(f"oferta inválida: {args.get('oferta')}. Use uma de: {', '.join(OFERTAS)}")
    if out["publico"]:
        pubs = [fold(p) for p in re.split(r"[,/;]| e ", out["publico"]) if fold(p)]
        bad = [p for p in pubs if p not in PUBLICOS]
        if bad:
            raise LeadError(f"publico inválido: {', '.join(bad)}. Use: {', '.join(PUBLICOS)}")
        out["publico"] = ", ".join(dict.fromkeys(pubs))
    if out["uf"]:
        uf = out["uf"].upper()
        if not re.fullmatch(r"[A-Z]{2}", uf):
            raise LeadError(f"uf inválida: {out['uf']} (use a sigla, ex.: SP)")
        out["uf"] = uf
    if out["email"]:
        out["email"] = re.sub(r"^mailto:", "", out["email"].lower())
        if not EMAIL_RE.match(out["email"]):
            raise LeadError(f"email inválido: {out['email']}")
    for k in ("telefone", "whatsapp"):
        if out[k]:
            d = phone_digits(out[k])
            if not d:
                raise LeadError(f"{k} inválido: {out[k]} (use DDD + número)")
            out[k] = format_phone(d)
    for k in ("site", "instagram", "linkedin", "fonte"):
        out[k] = _url(out[k], k)
    if out["prazo"] and not DATE_RE.match(out["prazo"]):
        raise LeadError(f"prazo inválido: {out['prazo']} (use AAAA-MM-DD)")
    return out


def reach(cidade: str) -> str:
    c = fold(cidade)
    if c in ("online", "brasil", "internet", "remoto"):
        return "online"
    return "presencial" if any(c == r or c.startswith(r + " ") for r in REGIAO) else "online"


class Leads:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / LEADS_FILE
        self.catalog_path = self.root / CATALOG_FILE
        self.hub_path = self.root / HUB_FILE
        self._lock = threading.Lock()

    # --- arquivo ---------------------------------------------------------------------------------------------------
    def read(self) -> list:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return []
        except OSError as e:
            raise LeadError(f"não consegui ler a planilha: {e}") from None
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise LeadError("a planilha não está em UTF-8 (salve como CSV UTF-8, separador ;)") from None
        rows = []
        reader = csv.DictReader(io.StringIO(text), delimiter=";")
        for r in reader:
            rows.append({c: (r.get(c) or "").strip() for c in COLUMNS})
        return rows

    def _write(self, rows) -> None:
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=COLUMNS, delimiter=";", extrasaction="ignore", lineterminator="\r\n")
        w.writeheader()
        w.writerows(rows)
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".leads-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
                f.write(buf.getvalue())
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def csv_bytes(self) -> bytes:
        """A planilha para baixar (com cabeçalho mesmo vazia)."""
        rows = self.read()
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=COLUMNS, delimiter=";", lineterminator="\r\n")
        w.writeheader()
        w.writerows(rows)
        return buf.getvalue().encode("utf-8-sig")

    def hub_names(self) -> set:
        try:
            text = self.hub_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            return set()
        return {fold(line) for line in text.splitlines() if fold(line)}

    # --- catálogo --------------------------------------------------------------------------------------------------
    def catalog(self) -> str:
        """Texto do catálogo (cria o modelo na primeira vez)."""
        try:
            if not self.catalog_path.exists():
                self.root.mkdir(parents=True, exist_ok=True)
                self.catalog_path.write_text(CATALOG_TEMPLATE, encoding="utf-8")
            text = self.catalog_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
        text = text.replace("\x00", "").strip()
        return text[:CATALOG_LIMIT].rstrip() + ("\n[… catálogo cortado]" if len(text) > CATALOG_LIMIT else "")

    def prompt_section(self) -> str:
        cat = self.catalog()
        return PROMPT_HEADER + (CATALOG_HEADER + cat if cat else "")

    # --- deduplicação ----------------------------------------------------------------------------------------------
    @staticmethod
    def _keys(row) -> set:
        keys = set()
        d = domain(row.get("site"))
        if d and d not in SHARED_DOMAINS:
            keys.add("d:" + d)
        if row.get("email"):
            keys.add("e:" + row["email"].lower())
        for k in ("telefone", "whatsapp"):
            p = phone_digits(row.get(k))
            if p:
                keys.add("t:" + p)
        if row.get("nome"):
            keys.add("n:" + fold(row["nome"]) + "|" + fold(row.get("cidade")))
        return keys

    def find_duplicate(self, rows, new):
        keys = self._keys(new)
        for r in rows:
            if keys & self._keys(r):
                return r
        return None

    # --- tools -----------------------------------------------------------------------------------------------------
    def save(self, args: dict, today=None) -> str:
        new = validate(args)
        today = today or datetime.date.today().isoformat()
        with self._lock:
            rows = self.read()
            if fold(new["nome"]) in self.hub_names():
                return (f"Já está no HUB: {new['nome']} é cliente/lead do setor Comercial. Não foi salvo; "
                        "procure outro.")
            dup = self.find_duplicate(rows, new)
            if dup:
                filled = [k for k in MODEL_FIELDS if new.get(k) and not dup.get(k)]
                for k in filled:
                    dup[k] = new[k]
                if filled:
                    self._write(rows)
                    return (f"Já existia na planilha ({dup['id']} · {dup['nome']}, {dup['cidade']}). "
                            f"Completei: {', '.join(filled)}.")
                return f"Já existia na planilha ({dup['id']} · {dup['nome']}, {dup['cidade']}). Nada novo para completar."
            if len(rows) >= MAX_LEADS:
                raise LeadError(f"a planilha chegou ao limite de {MAX_LEADS} leads")
            num = max((int(r["id"][1:]) for r in rows if re.fullmatch(r"L\d+", r["id"])), default=0) + 1
            row = {c: "" for c in COLUMNS}
            row.update(new)
            row.update(id=f"L{num:04d}", encontrado_em=today, alcance=reach(new["cidade"]), etapa="lead",
                       opt_out="não", no_hub="não")
            rows.append(row)
            self._write(rows)
        contact = ", ".join(x for x in (row["email"], row["telefone"] or row["whatsapp"]) if x) or "sem contato ainda"
        return f"Lead salvo: {row['id']} · {row['nome']} ({row['cidade']}, {row['tipo']}, {row['oferta']}) · {contact}."

    def search(self, args: dict) -> str:
        args = args if isinstance(args, dict) else {}
        rows = self.read()
        text = fold(args.get("texto"))
        tipo = fold(args.get("tipo")).replace(" ", "_")
        cidade = fold(args.get("cidade"))
        etapa = fold(args.get("etapa"))
        hits = []
        for r in rows:
            if tipo and r["tipo"] != tipo or etapa and r["etapa"] != etapa or cidade and fold(r["cidade"]) != cidade:
                continue
            if text and text not in fold(" ".join((r["nome"], r["segmento"], r["oportunidade"], r["cidade"],
                                                   r["site"], r["obs"]))):
                continue
            hits.append(r)
        if not rows:
            return "A planilha de leads está vazia."
        if not hits:
            return f"Nenhum lead encontrado com esses filtros (a planilha tem {len(rows)})."
        lines = [f"{len(hits)} lead(s) (de {len(rows)} na planilha)" + (f"; mostrando os {MAX_LIST} mais recentes:" if len(hits) > MAX_LIST else ":")]
        for r in hits[-MAX_LIST:]:
            contact = r["email"] or r["telefone"] or r["whatsapp"] or "sem contato"
            lines.append(f"- {r['id']} · {r['nome']} · {r['cidade']} · {r['tipo']}/{r['oferta']} · {r['etapa']} · "
                         f"{contact} · {domain(r['site']) or '-'}")
        return "\n".join(lines)


# Domínios de e-mail/sites genéricos: não servem para dizer que dois leads são o mesmo.
SHARED_DOMAINS = {"gmail.com", "hotmail.com", "outlook.com", "yahoo.com", "yahoo.com.br", "terra.com.br", "uol.com.br",
                  "bol.com.br", "instagram.com", "facebook.com", "linkedin.com", "wa.me", "linktr.ee", "google.com",
                  "sites.google.com", "wixsite.com", "blogspot.com"}
