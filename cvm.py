#!/usr/bin/env python3
"""
Robô de dados da CVM para o Valuation B3.

Baixa os dados abertos da CVM (DFP anual, ITR trimestral, FCA e cadastro), calcula
os fundamentos de cada companhia e grava arquivos JSON em data/:

  data/index.json        ticker -> código CVM, nome, setor, units
  data/screen.json       indicadores dos últimos 12 meses de todas as empresas (para rankings)
  data/emp/<cd>.json     histórico anual (até 12 anos) + últimos 12 meses de uma empresa
  data/status.json       data da execução, arquivos usados e contagens

Valores monetários em R$ milhões. Ações em unidades.
Uso:  python scripts/cvm.py [--anos 12] [--cache .cache] [--saida data] [--local PASTA]
      --local lê os zips de uma pasta (testes), sem baixar nada.
"""
import argparse, datetime as dt, io, json, math, os, re, sys, time, unicodedata, zipfile
from collections import defaultdict

import pandas as pd
import requests

BASE = "https://dados.cvm.gov.br/dados/CIA_ABERTA"
URLS = {
    "cad": BASE + "/CAD/DADOS/cad_cia_aberta.csv",
    "dfp": BASE + "/DOC/DFP/DADOS/dfp_cia_aberta_{ano}.zip",
    "itr": BASE + "/DOC/ITR/DADOS/itr_cia_aberta_{ano}.zip",
    "fca": BASE + "/DOC/FCA/DADOS/fca_cia_aberta_{ano}.zip",
}
UA = {"User-Agent": "valuation-b3-dados/1.0 (+github actions)"}


# ---------------- utilidades ----------------
def log(*a):
    print(*a, flush=True)


def sem_acento(s):
    s = unicodedata.normalize("NFKD", str(s))
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def baixar(url, destino, tentativas=4):
    """Baixa com cache: se o arquivo já existe e tem menos de 20 h, reaproveita."""
    if os.path.exists(destino) and time.time() - os.path.getmtime(destino) < 20 * 3600 and os.path.getsize(destino) > 0:
        return destino
    for i in range(tentativas):
        try:
            r = requests.get(url, headers=UA, timeout=120)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            tmp = destino + ".tmp"
            with open(tmp, "wb") as f:
                f.write(r.content)
            os.replace(tmp, destino)
            return destino
        except Exception as e:  # noqa: BLE001
            log(f"  falha ao baixar {url} ({e}); tentativa {i + 1}/{tentativas}")
            time.sleep(5 * (i + 1))
    raise RuntimeError("não consegui baixar " + url)


def decodificar(b):
    for enc in ("utf-8", "latin-1"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("latin-1", errors="replace")


def ler_csv_bytes(b):
    return pd.read_csv(io.StringIO(decodificar(b)), sep=";", dtype=str, keep_default_na=False)


def ler_do_zip(caminho_zip, padrao):
    """Lê do zip todos os CSVs cujo nome casa com o regex `padrao` e concatena."""
    if not caminho_zip:
        return pd.DataFrame()
    dfs = []
    with zipfile.ZipFile(caminho_zip) as z:
        for nome in z.namelist():
            if re.search(padrao, nome, re.I):
                df = ler_csv_bytes(z.read(nome))
                df["_arq"] = nome
                dfs.append(df)
    return pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()


def col(df, *candidatos, obrig=True):
    """Acha uma coluna pelo nome, ignorando maiúsculas e acentos; aceita regex."""
    mapa = {sem_acento(c): c for c in df.columns}
    for cand in candidatos:
        k = sem_acento(cand)
        if k in mapa:
            return mapa[k]
    for cand in candidatos:
        rx = re.compile(cand, re.I)
        for c in df.columns:
            if rx.search(sem_acento(c)):
                return c
    if obrig:
        raise KeyError(f"coluna {candidatos} não encontrada em {list(df.columns)[:30]}")
    return None


def num(v):
    if v is None:
        return None
    s = str(v).strip()
    if s == "":
        return None
    try:
        x = float(s.replace(",", ".")) if s.count(",") == 1 and "." not in s else float(s)
    except ValueError:
        try:
            x = float(s.replace(".", "").replace(",", "."))
        except ValueError:
            return None
    return x if math.isfinite(x) else None


def r2(x, nd=2):
    return None if x is None or not math.isfinite(x) else round(x, nd)


# ---------------- demonstrações ----------------
DEMOS = ["DRE", "BPA", "BPP", "DFC_MI"]


def carregar_demos(caminho_zip, tipo):
    """Retorna dict demo -> DataFrame normalizado (consolidado com reserva no individual)."""
    out = {}
    if not caminho_zip:
        return out
    for d in DEMOS:
        dfs = []
        for esc in ("con", "ind"):
            df = ler_do_zip(caminho_zip, rf"{tipo}_cia_aberta_{d}_{esc}_\d{{4}}\.csv$")
            if df.empty:
                continue
            df["_esc"] = esc
            dfs.append(df)
        if not dfs:
            continue
        df = pd.concat(dfs, ignore_index=True)
        c = {k: col(df, k, obrig=False) for k in ["CD_CVM", "DT_REFER", "VERSAO", "ORDEM_EXERC", "DT_INI_EXERC", "DT_FIM_EXERC",
                                                   "CD_CONTA", "DS_CONTA", "VL_CONTA", "ESCALA_MOEDA", "DENOM_CIA", "CNPJ_CIA"]}
        n = pd.DataFrame({
            "cd": df[c["CD_CVM"]].astype(str).str.lstrip("0"),
            "cnpj": df[c["CNPJ_CIA"]] if c["CNPJ_CIA"] else "",
            "nome": df[c["DENOM_CIA"]] if c["DENOM_CIA"] else "",
            "ref": df[c["DT_REFER"]],
            "ver": pd.to_numeric(df[c["VERSAO"]], errors="coerce").fillna(0),
            "ordem": df[c["ORDEM_EXERC"]].map(sem_acento),
            "ini": df[c["DT_INI_EXERC"]] if c["DT_INI_EXERC"] else "",
            "fim": df[c["DT_FIM_EXERC"]] if c["DT_FIM_EXERC"] else df[c["DT_REFER"]],
            "conta": df[c["CD_CONTA"]].astype(str).str.strip(),
            "ds": df[c["DS_CONTA"]].map(sem_acento),
            "vl": pd.to_numeric(df[c["VL_CONTA"]].str.replace(",", ".", regex=False), errors="coerce"),
            "escala": df[c["ESCALA_MOEDA"]].map(sem_acento) if c["ESCALA_MOEDA"] else "mil",
            "esc": df["_esc"],
        })
        # tudo em R$ milhões
        fator = n["escala"].map(lambda e: 1e-6 if e.startswith("unid") else 1e-3)
        n["vl"] = n["vl"] * fator
        # só a última versão de cada documento
        n = n[n["ver"] == n.groupby(["cd", "ref"])["ver"].transform("max")]
        # consolidado quando existir; senão individual
        tem_con = n[n["esc"] == "con"].groupby(["cd", "ref"]).size()
        chave = list(zip(n["cd"], n["ref"]))
        usar_con = pd.Series([k in tem_con.index for k in chave], index=n.index)
        n = n[(usar_con & (n["esc"] == "con")) | (~usar_con & (n["esc"] == "ind"))]
        out[d] = n
    return out


def periodo_ultimo(df):
    return df[df["ordem"].str.startswith("ult")]


def periodo_penultimo(df):
    return df[df["ordem"].str.startswith("pen")]


def acumulado(df):
    """Para DRE/DFC trimestrais: fica com a linha acumulada no ano (início mais antigo)."""
    if df.empty or (df["ini"] == "").all():
        return df
    mn = df.groupby(["cd", "ref", "ordem"])["ini"].transform("min")
    return df[df["ini"] == mn]


def valor(conta_df, codigo):
    v = conta_df.get(codigo)
    return None if v is None or pd.isna(v) else float(v)


def achar_por_ds(linhas, prefixo, rx, nivel=None):
    """Soma das linhas sob `prefixo` cujo DS_CONTA casa com rx (opcionalmente só um nível)."""
    tot, achou = 0.0, False
    for conta, ds, vl in linhas:
        if not conta.startswith(prefixo + ".") or pd.isna(vl):
            continue
        if nivel is not None and conta.count(".") != nivel:
            continue
        if re.search(rx, ds):
            tot += vl
            achou = True
    return tot if achou else None


RX_CAPEX = r"(imobiliz|intangiv|ativos? biolog|propriedades? para investimento|adicoes ao|aquisicao de ativo|capex|investimentos? em ativo fixo)"
RX_NAO_CAPEX = r"(venda|alienac|baixa|recebiment|aplicac|resgate|controlad|coligad|participac|combinac|aquisicao de (empresa|controle|subsidi|investida))"
RX_DIV = r"(dividend|juros sobre (o )?capital)"
RX_DA = r"(deprecia|amortiza|exaust)"


def capex(linhas):
    tot, achou = 0.0, False
    for conta, ds, vl in linhas:
        if not conta.startswith("6.02.") or pd.isna(vl) or conta.count(".") != 2:
            continue
        if re.search(RX_CAPEX, ds) and not re.search(RX_NAO_CAPEX, ds) and vl < 0:
            tot += vl
            achou = True
    return tot if achou else None


def nivel2(linhas, prefixo, rx):
    """Primeira conta de nível 2 (ex.: 2.03) sob `prefixo` cujo DS casa com rx."""
    for conta, ds, vl in sorted(linhas, key=lambda x: [int(p) if p.isdigit() else 0 for p in x[0].split(".")]):
        if conta.startswith(prefixo + ".") and conta.count(".") == 1 and re.search(rx, ds) and not pd.isna(vl):
            return float(vl)
    return None


def primeiro(*vs):
    for v in vs:
        if v is not None:
            return v
    return None


def agrupar(df):
    """(cd, ref) -> lista de (conta, ds, valor)."""
    out = {}
    if df is None or df.empty:
        return out
    for k, g in df.groupby(["cd", "ref"], sort=False):
        out[k] = list(zip(g["conta"], g["ds"], g["vl"]))
    return out


def extrair(dre, bpa, bpp, dfc, financeiro):
    """Calcula os números de um período a partir das linhas (conta, ds, valor)."""
    d = {c: v for c, _, v in dre}
    a = {c: v for c, _, v in bpa}
    p = {c: v for c, _, v in bpp}
    f = {c: v for c, _, v in dfc}
    lucro = primeiro(nivel2(dre, "3", r"(lucro|prejuizo).*(consolidado|liquido).*(periodo|exercicio)"), valor(d, "3.11"), valor(d, "3.09"))
    lucro_ctrl = achar_por_ds(dre, "3.11", r"controladora", nivel=2)
    if lucro_ctrl is None:
        lucro_ctrl = achar_por_ds(dre, "3.09", r"controladora", nivel=2)
    if lucro_ctrl is None:
        lucro_ctrl = lucro
    pl = primeiro(nivel2(bpp, "2", r"^patrimonio liquido"), valor(p, "2.03"))
    nao_ctrl = None
    for conta, ds, vl in bpp:
        if conta.count(".") == 2 and re.search(r"nao controlador", ds) and not pd.isna(vl):
            nao_ctrl = vl
    out = {
        "receita": valor(d, "3.01"),
        "lucro": lucro,
        "lucroCtrl": lucro_ctrl,
        "pl": pl,
        "plCtrl": (pl - nao_ctrl) if (pl is not None and nao_ctrl is not None) else pl,
        "ativo": valor(a, "1"),
    }
    if not financeiro:
        ebit = valor(d, "3.05")
        da = achar_por_ds(dfc, "6.01.01", RX_DA, nivel=3)
        fco = valor(f, "6.01")
        cx = capex(dfc)
        caixa = (valor(a, "1.01.01") or 0) + (valor(a, "1.01.02") or 0) if valor(a, "1.01.01") is not None else None
        divida = None
        if valor(p, "2.01.04") is not None or valor(p, "2.02.01") is not None:
            divida = (valor(p, "2.01.04") or 0) + (valor(p, "2.02.01") or 0)
        div_pagos = achar_por_ds(dfc, "6.03", RX_DIV, nivel=2)
        out.update({
            "lucroBruto": valor(d, "3.03"),
            "ebit": ebit,
            "da": abs(da) if da is not None else None,
            "ebitda": (ebit + abs(da)) if (ebit is not None and da is not None) else None,
            "fco": fco,
            "capex": cx,
            "fcl": (fco + cx) if (fco is not None and cx is not None) else None,
            "divPagos": abs(div_pagos) if div_pagos is not None else None,
            "caixa": caixa,
            "divida": divida,
            "divLiq": (divida - caixa) if (divida is not None and caixa is not None) else None,
            "ativoCirc": valor(a, "1.01"),
            "passivoCirc": valor(p, "2.01"),
        })
    return out


FLUXO = ["receita", "lucro", "lucroCtrl", "lucroBruto", "ebit", "da", "ebitda", "fco", "capex", "fcl", "divPagos"]


def linhas_de(df):
    return list(zip(df["conta"], df["ds"], df["vl"]))


# ---------------- programa principal ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--anos", type=int, default=12)
    ap.add_argument("--cache", default=".cache")
    ap.add_argument("--saida", default="data")
    ap.add_argument("--local", default=None, help="pasta com os zips/csv (testes, sem rede)")
    ap.add_argument("--hoje", default=None, help="AAAA-MM-DD (testes)")
    args = ap.parse_args()
    hoje = dt.date.fromisoformat(args.hoje) if args.hoje else dt.date.today()
    os.makedirs(args.cache, exist_ok=True)
    os.makedirs(os.path.join(args.saida, "emp"), exist_ok=True)

    def arquivo(tipo, ano=None):
        url = URLS[tipo].format(ano=ano)
        nome = url.rsplit("/", 1)[1]
        if args.local:
            p = os.path.join(args.local, nome)
            return p if os.path.exists(p) else None
        return baixar(url, os.path.join(args.cache, nome))

    usados = []
    # 1) cadastro: setor e situação
    cad_path = arquivo("cad")
    if not cad_path:
        raise RuntimeError("cadastro da CVM indisponível")
    usados.append(os.path.basename(cad_path))
    with open(cad_path, "rb") as fh:
        cad = ler_csv_bytes(fh.read())
    c_cd, c_sit, c_set = col(cad, "CD_CVM"), col(cad, "SIT"), col(cad, "SETOR_ATIV", obrig=False)
    c_nome = col(cad, "DENOM_COMERC", "DENOM_SOCIAL")
    c_cnpj = col(cad, "CNPJ_CIA")
    cad = cad.assign(cd=cad[c_cd].astype(str).str.lstrip("0"))
    cad_ativo = cad[cad[c_sit].map(sem_acento).str.startswith("ativo")]
    setor = dict(zip(cad["cd"], cad[c_set] if c_set else ""))
    nome_cad = dict(zip(cad["cd"], cad[c_nome]))
    cnpj2cd = {re.sub(r"\D", "", k): v for k, v in zip(cad[c_cnpj], cad["cd"])}

    def eh_financeiro(cd):
        s = sem_acento(setor.get(cd, ""))
        return bool(re.search(r"(banco|intermediacao financ|seguradora|seguros|arrendamento mercantil|financ.*servicos financ)", s))

    # 2) tickers (FCA: valores mobiliários negociados)
    tickers, units = {}, {}
    for ano in (hoje.year, hoje.year - 1):
        fca = arquivo("fca", ano)
        if not fca:
            continue
        usados.append(os.path.basename(fca))
        vm = ler_do_zip(fca, r"fca_cia_aberta_valor_mobiliario_\d{4}\.csv$")
        if vm.empty:
            continue
        c_cod = col(vm, "Codigo_Negociacao", r"codigo.*negocia")
        c_cnpj_vm = col(vm, "CNPJ_Companhia", r"cnpj")
        c_vm = col(vm, "Valor_Mobiliario", obrig=False)
        c_fim = col(vm, "Data_Fim_Negociacao", r"fim.*negocia", obrig=False)
        c_comp = col(vm, "Composicao_BDR_Unit", r"composicao", obrig=False)
        c_ver = col(vm, "Versao", obrig=False)
        if c_ver:
            vm = vm.assign(_v=pd.to_numeric(vm[c_ver], errors="coerce").fillna(0))
            vm = vm[vm["_v"] == vm.groupby(c_cnpj_vm)["_v"].transform("max")]
        for _, r in vm.iterrows():
            tk = str(r[c_cod]).strip().upper()
            if not re.fullmatch(r"[A-Z]{4}\d{1,2}", tk):
                continue
            if c_fim and str(r[c_fim]).strip():
                continue
            cd = cnpj2cd.get(re.sub(r"\D", "", str(r[c_cnpj_vm])))
            if not cd or tk in tickers:
                continue
            tickers[tk] = cd
            tipo = sem_acento(r[c_vm]) if c_vm else ""
            if tk.endswith("11") and ("unit" in tipo or tipo == ""):
                fator = None
                if c_comp:
                    nums = [int(x) for x in re.findall(r"(\d+)\s*(?:acao|acoes|on|pn|ordinaria|preferencial)", sem_acento(r[c_comp]))]
                    if nums:
                        fator = sum(nums)
                units[tk] = fator
    log(f"tickers: {len(tickers)} (units: {len(units)})")

    # 3) demonstrações anuais (DFP) e trimestrais (ITR)
    anuais = defaultdict(dict)       # cd -> ano -> dados
    refs_anuais = defaultdict(dict)  # cd -> ano -> data de referência
    acoes = {}                       # cd -> (ref, ações em circulação)
    nomes = {}

    def ler_acoes(zip_path, tipo):
        cc = ler_do_zip(zip_path, rf"{tipo}_cia_aberta_composicao_capital_\d{{4}}\.csv$")
        if cc.empty:
            return
        c_ref = col(cc, "DT_REFER")
        c_cnpjc = col(cc, "CNPJ_CIA", obrig=False)
        c_cdc = col(cc, "CD_CVM", obrig=False)
        c_tot = col(cc, "QT_ACAO_TOTAL_CAP_INTEGR", r"total.*cap.*integr")
        c_tes = col(cc, "QT_ACAO_TOTAL_TESOURO", r"total.*tesour", obrig=False)
        c_verc = col(cc, "VERSAO", obrig=False)
        if c_verc:
            cc = cc.assign(_v=pd.to_numeric(cc[c_verc], errors="coerce").fillna(0))
            chave = c_cdc or c_cnpjc
            cc = cc[cc["_v"] == cc.groupby([chave, c_ref])["_v"].transform("max")]
        for _, r in cc.iterrows():
            cd = str(r[c_cdc]).lstrip("0") if c_cdc else cnpj2cd.get(re.sub(r"\D", "", str(r[c_cnpjc])))
            tot = num(r[c_tot])
            if not cd or not tot:
                continue
            tes = num(r[c_tes]) if c_tes else 0
            q = tot - (tes or 0)
            ref = str(r[c_ref])
            if q > 0 and (cd not in acoes or ref >= acoes[cd][0]):
                acoes[cd] = (ref, q)

    for ano in range(hoje.year - args.anos, hoje.year + 1):
        z = arquivo("dfp", ano)
        if not z:
            continue
        usados.append(os.path.basename(z))
        log(f"DFP {ano}")
        dem = carregar_demos(z, "dfp")
        ler_acoes(z, "dfp")
        if "DRE" not in dem:
            continue
        ult = {k: periodo_ultimo(v) for k, v in dem.items()}
        grp = {k: agrupar(v) for k, v in ult.items()}
        for (cd, ref), g in ult["DRE"].groupby(["cd", "ref"]):
            nomes[cd] = g["nome"].iloc[0] or nomes.get(cd)
            sel = lambda k: grp.get(k, {}).get((cd, ref), [])
            dados = extrair(sel("DRE"), sel("BPA"), sel("BPP"), sel("DFC_MI"), eh_financeiro(cd))
            a = int(ref[:4])
            if a not in anuais[cd] or ref >= refs_anuais[cd][a]:
                anuais[cd][a] = dados
                refs_anuais[cd][a] = ref

    # ITR: últimos 12 meses = último ano fechado + acumulado do ano atual − acumulado do mesmo período do ano anterior
    ttm = {}
    for ano in (hoje.year - 1, hoje.year):
        z = arquivo("itr", ano)
        if not z:
            continue
        usados.append(os.path.basename(z))
        log(f"ITR {ano}")
        dem = carregar_demos(z, "itr")
        ler_acoes(z, "itr")
        if "DRE" not in dem:
            continue
        ult = {k: periodo_ultimo(v) for k, v in dem.items()}
        pen = {k: periodo_penultimo(v) for k, v in dem.items() if k in ("DRE", "DFC_MI")}
        dre_u, dre_p = acumulado(ult["DRE"]), acumulado(pen["DRE"])
        dfc_u = acumulado(ult["DFC_MI"]) if "DFC_MI" in ult else pd.DataFrame(columns=ult["DRE"].columns)
        dfc_p = acumulado(pen["DFC_MI"]) if "DFC_MI" in pen else pd.DataFrame(columns=ult["DRE"].columns)
        G = {"dre_u": agrupar(dre_u), "dre_p": agrupar(dre_p), "dfc_u": agrupar(dfc_u), "dfc_p": agrupar(dfc_p),
             "bpa": agrupar(ult.get("BPA")), "bpp": agrupar(ult.get("BPP"))}
        for (cd, ref), g in dre_u.groupby(["cd", "ref"]):
            if cd in ttm and ttm[cd]["ref"] >= ref:
                continue
            fin = eh_financeiro(cd)
            sel = lambda k: G[k].get((cd, ref), [])
            atual = extrair(sel("dre_u"), sel("bpa"), sel("bpp"), sel("dfc_u"), fin)
            ant = extrair(sel("dre_p"), sel("bpa"), sel("bpp"), sel("dfc_p"), fin)
            ttm[cd] = {"ref": ref, "ytd": atual, "ytdAnt": ant}
            nomes[cd] = g["nome"].iloc[0] or nomes.get(cd)

    # 4) monta os arquivos
    hoje_s = hoje.isoformat()
    idx_emp, screen, n_emp = {}, [], 0
    cds = set(anuais) | set(ttm)
    ativos = set(cad_ativo["cd"])
    por_cd_tickers = defaultdict(list)
    for tk, cd in tickers.items():
        por_cd_tickers[cd].append(tk)
    for cd in sorted(cds, key=lambda x: int(x) if x.isdigit() else 0):
        if not por_cd_tickers.get(cd):
            continue  # só empresas com ação negociada
        if cd not in ativos:
            continue
        fin = eh_financeiro(cd)
        anos = sorted(anuais.get(cd, {}).items())
        serie = []
        for a, dados in anos:
            item = {"ano": a, "ref": refs_anuais[cd][a]}
            item.update({k: r2(v) for k, v in dados.items()})
            serie.append(item)
        ult_ano = anos[-1] if anos else None
        # últimos 12 meses
        u12 = None
        t = ttm.get(cd)
        if ult_ano:
            ref_fy = refs_anuais[cd][ult_ano[0]]
            base = dict(ult_ano[1])
            u12 = {"ref": ref_fy, "tipo": "anual"}
            u12.update({k: r2(v) for k, v in base.items()})
            if t and t["ref"] > ref_fy:
                fy_fim = dt.date.fromisoformat(ref_fy)
                ref_t = dt.date.fromisoformat(t["ref"])
                # só soma se o trimestre é do exercício seguinte ao último anual
                if (ref_t - fy_fim).days < 366:
                    novo = {"ref": t["ref"], "tipo": "12m"}
                    for k in set(base) | set(t["ytd"]):
                        if k in FLUXO:
                            b, y, ya = base.get(k), t["ytd"].get(k), t["ytdAnt"].get(k)
                            novo[k] = r2(b + y - ya) if None not in (b, y, ya) else None
                        else:
                            v = t["ytd"].get(k)
                            novo[k] = r2(v if v is not None else base.get(k))
                    u12 = novo
        elif t:
            u12 = {"ref": t["ref"], "tipo": "acumulado"}
            u12.update({k: r2(v) for k, v in t["ytd"].items()})
        if u12 is None:
            continue

        def cagr(k, n=5):
            vals = {s["ano"]: s.get(k) for s in serie}
            if not serie:
                return None
            fim = serie[-1]["ano"]
            v1, v0 = vals.get(fim), vals.get(fim - n)
            if v1 is None or v0 is None or v1 <= 0 or v0 <= 0:
                return None
            return r2((v1 / v0) ** (1 / n) - 1, 4)

        def media(k, n):
            vs = [s.get(k) for s in serie[-n:] if s.get(k) is not None]
            return r2(sum(vs) / len(vs)) if len(vs) == n else None

        q = acoes.get(cd)
        emp = {
            "cd": cd, "nome": nome_cad.get(cd) or nomes.get(cd), "setor": setor.get(cd, ""), "fin": fin,
            "tickers": sorted(por_cd_tickers[cd]), "units": {k: units[k] for k in por_cd_tickers[cd] if k in units},
            "acoes": int(q[1]) if q else None, "acoesRef": q[0] if q else None,
            "u12": u12, "anos": serie,
            "cagrReceita5": cagr("receita"), "cagrLucro5": cagr("lucro"),
            "fclMedia3": media("fcl", 3), "fclMedia5": media("fcl", 5),
            "gerado": hoje_s,
        }
        with open(os.path.join(args.saida, "emp", f"{cd}.json"), "w", encoding="utf-8") as fh:
            json.dump(emp, fh, ensure_ascii=False, separators=(",", ":"))
        n_emp += 1
        idx_emp[cd] = {"n": emp["nome"], "s": emp["setor"], "f": fin, "t": emp["tickers"], "u": emp["units"]}
        m = u12
        screen.append({
            "cd": cd, "t": emp["tickers"], "n": emp["nome"], "s": emp["setor"], "f": fin, "ref": m.get("ref"),
            "acoes": emp["acoes"], "rec": m.get("receita"), "ll": m.get("lucroCtrl"), "pl": m.get("plCtrl"),
            "ebit": m.get("ebit"), "ebitda": m.get("ebitda"), "fcl": m.get("fcl"), "dl": m.get("divLiq"),
            "div": m.get("divPagos"), "ac": m.get("ativoCirc"), "pc": m.get("passivoCirc"),
            "cr5": emp["cagrReceita5"], "cl5": emp["cagrLucro5"], "fcl5": emp["fclMedia5"],
            "nAnos": len(serie),
        })
    tick_idx = {tk: cd for tk, cd in sorted(tickers.items()) if cd in idx_emp}
    with open(os.path.join(args.saida, "index.json"), "w", encoding="utf-8") as fh:
        json.dump({"gerado": hoje_s, "fonte": "CVM - dados abertos", "tickers": tick_idx, "emp": idx_emp}, fh, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(args.saida, "screen.json"), "w", encoding="utf-8") as fh:
        json.dump({"gerado": hoje_s, "lista": screen}, fh, ensure_ascii=False, separators=(",", ":"))
    status = {"gerado": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "empresas": n_emp, "tickers": len(tick_idx), "arquivos": sorted(set(usados))}
    with open(os.path.join(args.saida, "status.json"), "w", encoding="utf-8") as fh:
        json.dump(status, fh, ensure_ascii=False, indent=1)
    log(f"pronto: {n_emp} empresas, {len(tick_idx)} tickers")
    if n_emp == 0:
        sys.exit("nenhuma empresa gerada: algo deu errado na leitura")


if __name__ == "__main__":
    main()
