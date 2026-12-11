#!/usr/bin/env python3
"""Inscrição automática na Fila Virtual de imóveis da UnB (SPI).

Fica rodando por LOOP_MIN minutos: lê a página da fila, acha o formulário
Microsoft Forms de cada imóvel e, assim que o formulário abre (StartTime),
envia os dados da interessada. Avisa por push (ntfy.sh) cada envio/falha.

Variáveis (GitHub Secrets/Variables):
  NOME, SOBRENOME, CPF, EMAIL, DDD, TELEFONE   dados da interessada (secrets)
  NTFY_TOPICO                                  tópico do ntfy (secret)
  MODO        "simular" (padrão) só mostra o que faria; "enviar" envia de verdade
  ALVOS       regex dos imóveis aceitos (padrão: todos)
  EXCLUIR     slugs separados por vírgula que nunca devem receber inscrição
  LOOP_MIN    minutos rodando (padrão 340, cabe no limite de 6h do Actions)
  POLL_S      segundos entre verificações (padrão 15; segunda 13h–16h: 3s, e 1s entre 14h55 e 15h15)
"""
import http.cookiejar, json, os, re, sys, time, urllib.request, uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

FILA = "https://imoveisunb.unb.br/fila-virtual/"
ESTADO = Path(__file__).with_name("enviados.json")
ENV = os.environ.get
MODO = ENV("MODO", "simular")
ALVOS = re.compile(ENV("ALVOS") or r".")  # todos os imóveis
EXCLUIR = {s.strip() for s in (ENV("EXCLUIR") or "").split(",") if s.strip()}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

RE_IMOVEL = re.compile(r'href="(https://imoveisunb\.unb\.br/((?:sq|sh|cl|cr|cc|qr|lake)[a-z0-9-]*)/)"', re.I)
RE_FORM = re.compile(r'href="(https://forms\.(?:cloud\.microsoft|office\.com)/[^"]+)"', re.I)
# título da pergunta (maiúsculas) -> campo; o 1º que bater vence
CAMPOS = [("PRIMEIRO NOME", "NOME"), ("SOBRENOME", "SOBRENOME"), ("CPF", "CPF"),
          ("MAIL", "EMAIL"), ("DDD", "DDD"), ("TELEFONE", "TELEFONE")]


def cpf_ok(c):
    d = [int(x) for x in c]
    if len(d) != 11 or len(set(d)) == 1:
        return False
    for n in (9, 10):
        if (sum(a * b for a, b in zip(d[:n], range(n + 1, 1, -1))) * 10 % 11) % 10 != d[n]:
            return False
    return True


def ler_bloco(txt):
    """Extrai os 6 campos de um texto livre (secret CAMILA): 'Nome: ...' por linha ou dados soltos."""
    out, livres = {}, []
    for linha in txt.splitlines():
        linha = linha.strip(" \t-•*")
        if not linha:
            continue
        partes = re.split(r"\s*(?:→|->|=>|:|=|\t)\s*", linha, maxsplit=1)
        k, sep, v = (partes[0], True, partes[1]) if len(partes) == 2 else (linha, False, "")
        k, v = k.lower(), v.strip()
        if not sep or not v:
            livres.append(linha)
        elif "sobrenome" in k:
            out["SOBRENOME"] = v
        elif "nome" in k:
            out["NOME"] = v
        elif "cpf" in k:
            out["CPF"] = v
        elif "mail" in k:
            out["EMAIL"] = v
        elif "ddd" in k:
            out["DDD"] = v
        elif re.search(r"tel|cel|fone|whats|contato", k):
            out["TELEFONE"] = v
        else:
            livres.append(v)
    resto = "\n".join(livres)
    if "EMAIL" not in out and (m := re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", resto)):
        out["EMAIL"] = m.group(0)
    if "CPF" not in out and (m := re.search(r"\d{3}\.?\d{3}\.?\d{3}-?\d{2}", resto)):
        out["CPF"] = m.group(0)
    if "TELEFONE" not in out and (m := re.search(r"(?:\+?55[\s.-]*)?\(?\d{2}\)?[\s.-]*9?[\s.-]?\d{4}[\s.-]?\d{4}", resto.replace(out.get("CPF", "#"), ""))):
        out["TELEFONE"] = m.group(0)
    if "NOME" not in out:
        nomes = [l for l in livres if re.fullmatch(r"[^\d@:]+", l)]
        if nomes:
            out["NOME"] = nomes[0]
    # nome completo numa linha só -> primeiro e último
    if "SOBRENOME" not in out and len(out.get("NOME", "").split()) > 1:
        partes = out["NOME"].split()
        out["NOME"], out["SOBRENOME"] = partes[0], partes[-1]
    # telefone com DDD junto (10-11 dígitos) -> separa
    tel = re.sub(r"\D", "", out.get("TELEFONE", ""))
    if len(tel) in (12, 13) and tel.startswith("55"):  # +55
        tel = tel[2:]
        out["TELEFONE"] = tel
    if len(tel) in (10, 11) and not out.get("DDD"):
        out["DDD"], out["TELEFONE"] = tel[:2], tel[2:]
    elif len(tel) in (10, 11) and tel[:2] == re.sub(r"\D", "", out["DDD"]):
        out["TELEFONE"] = tel[2:]
    return out


def checar_dados():
    """Junta secrets separados e o bloco CAMILA; devolve lista de problemas (sem expor valores)."""
    if ENV("CAMILA"):
        for k, v in ler_bloco(ENV("CAMILA")).items():
            if not ENV(k, "").strip():  # o workflow passa "" para secrets inexistentes
                os.environ[k] = v
    prob = [k for k in ("NOME", "SOBRENOME", "CPF", "EMAIL", "DDD", "TELEFONE") if not ENV(k, "").strip()]
    cpf = re.sub(r"\D", "", ENV("CPF", ""))
    if cpf and not cpf_ok(cpf):
        prob.append("CPF inválido (dígito verificador)")
    if ENV("EMAIL") and "@" not in ENV("EMAIL"):
        prob.append("EMAIL sem @")
    if ENV("DDD") and len(re.sub(r"\D", "", ENV("DDD"))) != 2:
        prob.append("DDD não tem 2 dígitos")
    if ENV("TELEFONE") and len(re.sub(r"\D", "", ENV("TELEFONE"))) not in (8, 9):
        prob.append("TELEFONE sem DDD deve ter 8 ou 9 dígitos")
    return prob


def abrir(url, data=None, headers=None, jar=None):
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar or http.cookiejar.CookieJar()))
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with op.open(req, timeout=30) as r:
        return r.status, r.read().decode("utf-8", "replace")


def avisar(titulo, texto, link=None):
    print(f"[aviso] {titulo} — {texto}")
    if ENV("NTFY_TOPICO"):
        h = {"Title": titulo.encode(), "Priority": "urgent", "Tags": "house"}
        if link:
            h["Click"] = link
        try:
            urllib.request.urlopen(urllib.request.Request(f"https://ntfy.sh/{ENV('NTFY_TOPICO')}", texto.encode(), h), timeout=20)
        except Exception as e:
            print("ntfy falhou:", e)


def respostas(perguntas):
    """Monta a lista de respostas casando título da pergunta com os dados."""
    out = []
    for q in perguntas:
        t = q["title"].upper()
        campo = next((c for chave, c in CAMPOS if chave in t), None)
        if not campo:
            raise ValueError(f"pergunta desconhecida: {q['title']!r}")
        v = ENV(campo, "").strip()
        if campo in ("CPF", "DDD", "TELEFONE"):
            v = re.sub(r"\D", "", v)
        if not v:
            raise ValueError(f"dado vazio: {campo}")
        out.append({"questionId": q["id"], "answer1": v})
    return out


def ler_form(url_form):
    """Abre o formulário e devolve (jar, token, url da API, json do form)."""
    jar = http.cookiejar.CookieJar()
    _, html = abrir(url_form, jar=jar)
    pf = json.loads('"%s"' % re.search(r'"prefetchFormUrl":"([^"]+)"', html).group(1))
    token = re.search(r'"antiForgeryToken":"([^"]+)"', html).group(1)
    _, js = abrir(pf, jar=jar)
    return jar, token, pf, json.loads(js)


def enviar(slug, url_form):
    jar, token, pf, form = ler_form(url_form)
    cfg = json.loads(form.get("settings") or "{}")
    if form.get("status") != "Active" or cfg.get("FormClosed"):
        return "fechado"
    inicio = cfg.get("StartTime")
    if inicio:
        falta = (datetime.fromisoformat(inicio.replace("Z", "+00:00")) - datetime.now(timezone.utc)).total_seconds()
        if falta > 0:
            return falta  # ainda não abriu: segundos que faltam
    ans = respostas(form["questions"])
    if MODO != "enviar":
        mascarado = [a["answer1"][:2] + "***" for a in ans]
        avisar(f"[SIMULAÇÃO] {slug}", f"enviaria {mascarado} (inscritos: {form.get('rowCount')})", url_form)
        return "simulado"
    # ponytail: endpoint de envio do MS Forms não é documentado; se mudar, cai no aviso de falha e ela usa o ⚡.
    url = re.sub(r"/light/runtimeForms\('([^']+)'\).*", r"/forms('\1')/responses", pf)
    agora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    corpo = json.dumps({"startDate": agora, "submitDate": agora, "answers": json.dumps(ans)}).encode()
    st, txt = abrir(url, corpo, jar=jar, headers={
        "Content-Type": "application/json", "__RequestVerificationToken": token,
        "x-ms-form-request-ring": "business", "x-ms-form-request-source": "ms-formweb",
        "X-UserSessionId": str(uuid.uuid4()), "x-correlationid": str(uuid.uuid4())})
    if st not in (200, 201):
        raise RuntimeError(f"HTTP {st}: {txt[:200]}")
    avisar(f"✅ Inscrita: {slug}", f"Enviado {agora} UTC. Antes dela havia {form.get('rowCount')} inscritos.", url_form)
    return "enviado"


def ritmo(agora=None):
    """Segundos entre verificações na segunda (UTC-3): a UnB publica em regra às 15h e a fila enche em segundos.
    1s só no pico, 3s no resto da tarde: menos consultas = menos risco de o site bloquear o robô bem na hora."""
    t = (agora or datetime.now(timezone.utc)) - timedelta(hours=3)
    if t.weekday() != 0 or not 13 <= t.hour < 16:
        return None
    return 1 if (14, 55) <= (t.hour, t.minute) < (15, 15) else 3


def imoveis():
    # fura cache do site/CDN: página velha = imóvel novo visto atrasado
    _, html = abrir(f"{FILA}?t={time.time():.0f}", headers={"Cache-Control": "no-cache", "Pragma": "no-cache"})
    return {slug: url for url, slug in RE_IMOVEL.findall(html)}


def main():
    prob = checar_dados()
    if prob:
        # só o formato das linhas (dígito->9, letra->a), nunca os valores
        forma = [re.sub(r"[^\W\d_]", "a", re.sub(r"\d", "9", l.strip())) for l in ENV("CAMILA", "").splitlines() if l.strip()]
        print("Formato das linhas do secret CAMILA:", forma)
        avisar("❌ Dados incompletos", "Corrija o secret CAMILA: " + "; ".join(prob))
        sys.exit(1)
    print("Dados ok:", {k: f"{len(ENV(k))} caracteres" for k in ("NOME", "SOBRENOME", "CPF", "EMAIL", "DDD", "TELEFONE")})
    feitos = set(json.loads(ESTADO.read_text())) if ESTADO.exists() else set()
    fim = time.time() + 60 * int(ENV("LOOP_MIN", "340"))
    passo = int(ENV("POLL_S", "15"))
    forms = {}  # slug -> url do formulário
    avisados = set()  # falhas já avisadas (não repetir push a cada volta)

    def tratar(slug, url):
        """Um imóvel: acha o formulário e envia. Roda em paralelo com os outros imóveis."""
        if slug not in forms:
            m = RE_FORM.search(abrir(url)[1])
            if not m:
                return None
            forms[slug] = m.group(1).replace("&amp;", "&")
            avisar(f"Imóvel na mira: {slug}", "Vou inscrever assim que o formulário abrir.", forms[slug])
        try:
            return enviar(slug, forms[slug])
        except Exception as e:
            # não desiste: formulário ainda fechado (403) costuma abrir depois; tenta de novo na próxima volta
            if slug not in avisados:
                avisados.add(slug)
                avisar(f"⚠️ Ainda não deu: {slug}", f"{e}. Sigo tentando; se abrir, preencha à mão (toque aqui).", forms[slug])
            return None

    pool = ThreadPoolExecutor(8)
    while time.time() < fim:
        espera = ritmo() or passo
        try:
            novos = {s: u for s, u in imoveis().items() if s not in feitos and s not in EXCLUIR and ALVOS.search(s)}
            # todos ao mesmo tempo: antes era um por vez e o 2º/3º imóvel perdia ~3s cada
            for slug, r in zip(novos, pool.map(lambda kv: tratar(*kv), novos.items())):
                if r is None:
                    continue
                if isinstance(r, float):
                    espera = min(espera, max(r, 0.5))  # acorda no segundo em que abre
                elif r == "fechado":
                    continue  # fechado agora pode reabrir; segue vigiando
                else:
                    feitos.add(slug)
                    if MODO == "enviar":  # simulação não grava, para o envio real acontecer depois
                        ESTADO.write_text(json.dumps(sorted(feitos)))
        except Exception as e:
            print("erro na volta:", e)
        time.sleep(espera)


if __name__ == "__main__":
    if sys.argv[1:] == ["--teste"]:
        os.environ.update(NOME="Ana", SOBRENOME="Silva", CPF="123.456.789-00", EMAIL="a@b.c", DDD="(61)", TELEFONE="9 9999-0000")
        qs = [{"id": i, "title": t} for i, t in enumerate(["PRIMEIRO NOME:", "CPF/PASSAPORTE: ", "E-MAIL: ", "ÚLTIMO SOBRENOME:", "TELEFONE VÁLIDO:", "DDD:"])]
        assert [a["answer1"] for a in respostas(qs)] == ["Ana", "12345678900", "a@b.c", "Silva", "999990000", "61"]
        pf = "https://forms.cloud.microsoft/formapi/api/T/users/U/light/runtimeForms('ABC')?$expand=questions($expand=choices)"
        assert re.sub(r"/light/runtimeForms\('([^']+)'\).*", r"/forms('\1')/responses", pf).endswith("/users/U/forms('ABC')/responses")
        assert ALVOS.search("sqn-214-bl-f-ap-203") and ALVOS.search("lake-side-bl-f-ap-205")
        assert cpf_ok("52998224725") and not cpf_ok("52998224724") and not cpf_ok("11111111111")
        exp = {"NOME": "Ana", "SOBRENOME": "Souza", "CPF": "529.982.247-25", "EMAIL": "ana@x.com", "DDD": "61", "TELEFONE": "998887777"}
        a = ler_bloco("Nome: Ana Maria Souza\nCPF: 529.982.247-25\nE-mail: ana@x.com\nTelefone: (61) 99888-7777")
        assert a == exp, a
        b = ler_bloco("Ana Maria Souza\n529.982.247-25\nana@x.com\n61 99888-7777")
        assert b == exp, b
        c = ler_bloco("Primeiro nome: Ana\nÚltimo sobrenome: Souza\nCPF: 529.982.247-25\nEmail: ana@x.com\nDDD: 61\nTelefone: 998887777")
        assert c == exp, c
        for tel in ("+55 61 99888-7777", "(61) 9 9888-7777", "61.99888.7777", "5561998887777"):
            d = ler_bloco(f"Ana Maria Souza\n529.982.247-25\nana@x.com\n{tel}")
            assert (d.get("DDD"), d.get("TELEFONE")) == ("61", "998887777"), (tel, d)
        e = ler_bloco("Nome → Ana\nSobrenome → Souza\nCPF → 52998224725\nEmail → ana@x.com\nDDD → 61\nTelefone → 998887777")
        assert e == {**exp, "CPF": "52998224725"}, e
        d = ler_bloco("Nome: Ana Souza\nCPF: 52998224725\nEmail: ana@x.com\nCelular: +55 (61) 99888-7777")
        assert (d["DDD"], d["TELEFONE"]) == ("61", "998887777"), d
        seg = datetime(2026, 12, 14, tzinfo=timezone.utc)  # segunda
        assert ritmo(seg.replace(hour=16)) == 3 and ritmo(seg.replace(hour=18, minute=59)) == 3  # 13h e 15h59 BRT
        assert ritmo(seg.replace(hour=17, minute=55)) == 1 and ritmo(seg.replace(hour=18, minute=14)) == 1  # 14h55 e 15h14
        assert ritmo(seg.replace(hour=18, minute=15)) == 3  # 15h15
        assert ritmo(seg.replace(hour=15, minute=59)) is None and ritmo(seg.replace(hour=19)) is None  # 12h59 e 16h BRT
        assert ritmo(seg.replace(day=15, hour=18)) is None  # terça
        print("ok")
    else:
        main()
