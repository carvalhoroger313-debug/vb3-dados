"""Conferência e correção dos dados gerados pelo cvm.py (roda depois dele, no mesmo workflow).

Corrige três falhas comuns da base aberta da CVM:
1. Quantidade de ações informada em milhares (o patrimônio por ação fica absurdo).
2. Lucro dos controladores dos últimos 12 meses inconsistente com o lucro total
   (acontece quando um trimestre traz a linha "atribuído aos controladores" e o outro não).
3. Composição de units não encontrada (ex.: KLBN11), usando uma tabela das units mais negociadas.

Cada correção fica registrada em "avisos" no arquivo da empresa, para o app e o site mostrarem.
Uso: python sanear.py data
"""
import json
import os
import sys

# units mais negociadas: ações por unit (ON + PN)
UNITS = {"KLBN11": 5, "SANB11": 2, "TAEE11": 3, "ALUP11": 3, "SAPR11": 5, "ENGI11": 5, "BPAC11": 3, "IGTI11": 3}
VPA_MAX = 2000  # R$ por ação; acima disso a quantidade quase certamente veio em milhares


def sanear_emp(e):
    avisos = list(e.get("avisos") or [])   # rodar de novo não repete nem perde correções
    u = e.get("u12") or {}
    pl = u.get("plCtrl") if u.get("plCtrl") is not None else u.get("pl")

    # 1) ações em milhares
    q = e.get("acoes")
    if q and pl and pl > 0 and pl * 1e6 / q > VPA_MAX and not e.get("acoesEscala"):
        e["acoes"] = int(q * 1000)
        e["acoesEscala"] = "mil"
        avisos.append("quantidade de ações informada em milhares: multiplicada por 1.000")

    # 2) lucro dos controladores dos últimos 12 meses
    llc, llt = u.get("lucroCtrl"), u.get("lucro")
    if llc is not None and llt is not None and llt > 0 and "lucroCtrlOriginal" not in u:
        # proporção histórica controladores/total (últimos anos com os dois valores)
        ratios = [a["lucroCtrl"] / a["lucro"] for a in (e.get("anos") or [])[-3:]
                  if a.get("lucro") and a.get("lucroCtrl") is not None and a["lucro"] > 0]
        ratio = sum(ratios) / len(ratios) if ratios else 1.0
        ratio = min(1.0, max(0.5, ratio))
        # só corrige quando o dos controladores vem muito MENOR (linha ausente num trimestre ou zerada);
        # maior que o total pode ser legítimo (minoritários com prejuízo)
        if llc < llt * 0.5:
            u["lucroCtrlOriginal"] = llc
            u["lucroCtrl"] = round(llt * ratio, 2)
            avisos.append(f"lucro dos controladores dos últimos 12 meses inconsistente ({llc:.2f}); "
                          f"recalculado como {ratio:.0%} do lucro total ({llt:.2f})")

    # 2b) anos com lucro dos controladores zerado e lucro total diferente de zero
    anos = e.get("anos") or []
    bons = [a["lucroCtrl"] / a["lucro"] for a in anos if a.get("lucro") and a.get("lucroCtrl") and a["lucro"] > 0]
    r_hist = min(1.0, max(0.5, sum(bons) / len(bons))) if bons else 1.0
    for a in anos:
        if a.get("lucroCtrl") == 0 and a.get("lucro") and "lucroCtrlOriginal" not in a:
            a["lucroCtrlOriginal"] = 0
            a["lucroCtrl"] = round(a["lucro"] * r_hist, 2)
            avisos.append(f"lucro dos controladores zerado em {a['ano']}: recalculado como {r_hist:.0%} do lucro total")

    # 3) composição de units
    units = e.get("units") or {}
    for tk in e.get("tickers") or []:
        if tk.endswith("11") and not units.get(tk) and tk in UNITS:
            units[tk] = UNITS[tk]
            avisos.append(f"composição da unit {tk} pela tabela: {UNITS[tk]} ações")
    e["units"] = units

    if avisos:
        e["avisos"] = avisos
    return e


def main(pasta):
    emp_dir = os.path.join(pasta, "emp")
    corrigidas = {}
    for nome in sorted(os.listdir(emp_dir)):
        if not nome.endswith(".json"):
            continue
        caminho = os.path.join(emp_dir, nome)
        with open(caminho, encoding="utf-8") as fh:
            e = json.load(fh)
        e = sanear_emp(e)
        with open(caminho, "w", encoding="utf-8") as fh:
            json.dump(e, fh, ensure_ascii=False, separators=(",", ":"))
        corrigidas[e["cd"]] = e

    # replica as correções no screen.json e no index.json
    sp = os.path.join(pasta, "screen.json")
    with open(sp, encoding="utf-8") as fh:
        screen = json.load(fh)
    for item in screen.get("lista", []):
        e = corrigidas.get(item.get("cd"))
        if not e:
            continue
        item["acoes"] = e.get("acoes")
        item["ll"] = (e.get("u12") or {}).get("lucroCtrl")
        if e.get("avisos"):
            item["avisos"] = len(e["avisos"])
    with open(sp, "w", encoding="utf-8") as fh:
        json.dump(screen, fh, ensure_ascii=False, separators=(",", ":"))

    ip = os.path.join(pasta, "index.json")
    with open(ip, encoding="utf-8") as fh:
        idx = json.load(fh)
    for cd, info in (idx.get("emp") or {}).items():
        if cd in corrigidas:
            info["u"] = corrigidas[cd].get("units") or {}
    with open(ip, "w", encoding="utf-8") as fh:
        json.dump(idx, fh, ensure_ascii=False, separators=(",", ":"))

    n = sum(1 for e in corrigidas.values() if e.get("avisos"))
    print(f"sanear: {len(corrigidas)} empresas conferidas, {n} com correções")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data")
