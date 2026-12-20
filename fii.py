"""Fundos imobiliários: valor patrimonial por cota, patrimônio, cotas, cotistas e rendimentos,
a partir do Informe Mensal Estruturado da CVM (dados abertos). Gera data/fii.json.

O ticker vem do código ISIN (BRxxxxCTFnnn → xxxx11). Roda depois do cvm.py, no mesmo workflow.
Uso: python fii.py data
"""
import datetime as dt
import json
import os
import re
import sys

import pandas as pd

from cvm import baixar, col, ler_do_zip, log, num

URL = "https://dados.cvm.gov.br/dados/FII/DOC/INF_MENSAL/DADOS/inf_mensal_fii_{ano}.zip"
CACHE = os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "fii_cache")


def ticker_de(isin):
    m = re.match(r"^BR([A-Z0-9]{4})CTF", str(isin or "").strip().upper())
    return m.group(1) + "11" if m else None


def carregar(anos):
    os.makedirs(CACHE, exist_ok=True)
    gs, cs = [], []
    for ano in anos:
        z = baixar(URL.format(ano=ano), os.path.join(CACHE, f"inf_mensal_fii_{ano}.zip"))
        if not z:
            continue
        log(f"FII {ano}")
        gs.append(ler_do_zip(z, r"geral"))
        cs.append(ler_do_zip(z, r"complemento"))
    g = pd.concat([x for x in gs if not x.empty], ignore_index=True) if any(not x.empty for x in gs) else pd.DataFrame()
    c = pd.concat([x for x in cs if not x.empty], ignore_index=True) if any(not x.empty for x in cs) else pd.DataFrame()
    return g, c


def montar(g, c):
    if g.empty or c.empty:
        return {}
    gc, gd = col(g, "CNPJ_Fundo_Classe", "CNPJ_Fundo", r"cnpj"), col(g, "Data_Referencia", r"data.*refer")
    gn = col(g, "Nome_Fundo_Classe", "Nome_Fundo", r"^nome")
    gi = col(g, "Codigo_ISIN", r"isin")
    gs = col(g, "Segmento_Atuacao", r"segmento", obrig=False)
    gm = col(g, "Mandato", r"mandato", obrig=False)
    cc, cd = col(c, "CNPJ_Fundo_Classe", "CNPJ_Fundo", r"cnpj"), col(c, "Data_Referencia", r"data.*refer")
    cv = col(c, "Valor_Patrimonial_Cotas", r"valor.*patrimonial.*cota")
    cp = col(c, "Patrimonio_Liquido", r"patrimonio.*liquido")
    cq = col(c, "Cotas_Emitidas", r"cotas.*emitidas")
    cy = col(c, "Percentual_Dividend_Yield_Mes", r"dividend.*yield", obrig=False)
    cn = col(c, "Total_Numero_Cotistas", r"numero.*cotistas", obrig=False)

    # cadastro mais recente de cada fundo (nome, ISIN, segmento)
    g = g.sort_values(gd)
    cad = {}
    for _, r in g.iterrows():
        cnpj = re.sub(r"\D", "", str(r[gc]))
        tk = ticker_de(r[gi])
        if not cnpj:
            continue
        info = cad.setdefault(cnpj, {})
        if tk:
            info["tk"] = tk
        info["nome"] = str(r[gn]).strip() or info.get("nome")
        if gs:
            info["seg"] = str(r[gs]).strip() or info.get("seg")
        if gm:
            info["mandato"] = str(r[gm]).strip() or info.get("mandato")

    # série mensal de cada fundo
    c = c.sort_values(cd)
    serie = {}
    for _, r in c.iterrows():
        cnpj = re.sub(r"\D", "", str(r[cc]))
        if not cnpj:
            continue
        serie.setdefault(cnpj, {})[str(r[cd])[:10]] = {
            "vpc": num(r[cv]), "pl": num(r[cp]), "cotas": num(r[cq]),
            "dy": num(r[cy]) if cy else None, "cotistas": num(r[cn]) if cn else None,
        }

    out = {}
    for cnpj, meses in serie.items():
        info = cad.get(cnpj) or {}
        tk = info.get("tk")
        if not tk:
            continue
        refs = sorted(meses)
        ult = meses[refs[-1]]
        if not ult.get("vpc") or ult["vpc"] <= 0:
            continue
        # o Percentual_Dividend_Yield_Mes da CVM é sobre o patrimônio (não sobre a cotação); pode vir em % ou em fração
        dys = [meses[k]["dy"] for k in refs[-12:] if meses[k].get("dy") is not None]
        dys = [d / 100 if abs(d) > 0.5 else d for d in dys]
        if tk in out and out[tk]["ref"] >= refs[-1]:
            continue
        out[tk] = {
            "nome": info.get("nome"), "seg": info.get("seg"), "mandato": info.get("mandato"), "cnpj": cnpj,
            "ref": refs[-1], "vpc": round(ult["vpc"], 4),
            "pl": round(ult["pl"] / 1e6, 2) if ult.get("pl") else None,
            "cotas": int(ult["cotas"]) if ult.get("cotas") else None,
            "cotistas": int(ult["cotistas"]) if ult.get("cotistas") else None,
            "dyVp12": round(sum(dys), 4) if len(dys) >= 6 else None,
            "vpcHist": [[k, round(meses[k]["vpc"], 4)] for k in refs[-24:] if meses[k].get("vpc")],
        }
    return out


def main(pasta):
    hoje = dt.date.today()
    g, c = carregar([hoje.year - 1, hoje.year])
    fundos = montar(g, c)
    if not fundos:
        log("fii: nenhum fundo gerado — confira as colunas do informe mensal")
        return
    with open(os.path.join(pasta, "fii.json"), "w", encoding="utf-8") as fh:
        json.dump({"gerado": hoje.isoformat(), "fonte": "CVM - Informe Mensal Estruturado de FII", "fundos": fundos}, fh, ensure_ascii=False, separators=(",", ":"))
    log(f"fii: {len(fundos)} fundos")
    if not fundos:
        log("fii: nenhum fundo gerado — confira as colunas do informe mensal")


if __name__ == "__main__":
    # nunca derruba o workflow: se algo falhar aqui, os dados das empresas continuam sendo salvos
    try:
        main(sys.argv[1] if len(sys.argv) > 1 else "data")
    except Exception as e:  # noqa: BLE001
        log(f"fii: falhou ({e}); mantendo o fii.json anterior")
