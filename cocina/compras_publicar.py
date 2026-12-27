"""
Compras municipales · publicación del modelo v2.

Lee datos/compras/v2/ordenes/AAAA-M.jsonl.gz (una orden por línea, con sus dimensiones) de los últimos 12 meses y escribe en
salida/compras/v2/:
  resumen.json            el país: totales, cada dimensión consolidada, cobertura del modelo y controles
  indice.json             una fila por comuna para el buscador y la tabla
  comunas/<CUT>.json      cada comuna: sus dimensiones consolidadas, serie mensual, contratos largos y órdenes principales
  ordenes/<CUT>.json.gz   cada comuna: todas sus órdenes con sus dimensiones (para ir al detalle)
Solo publica si los controles pasan; si no, escribe control.json con los errores.
"""
from __future__ import annotations

import collections
import gzip
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chilecompra as cc  # noqa: E402
import compras_modelo as cm  # noqa: E402

EXTERNAS = {"gore", "subdere", "mineduc", "minsal", "minvu", "otro_estado"}
DIMS = {  # dimensión -> (campo, catálogo de nombres)
    "fuente": ("fte", cm.FUENTES), "modalidad": ("mod", cc.NOMBRES_TIPO), "competencia": ("comp", cm.COMPETENCIAS),
    "horizonte": ("hz", cm.HORIZONTES), "naturaleza": ("nat", cm.NATURALEZAS), "comprador": ("org", {"municipalidad": "Municipalidad", "corporacion": "Corporación municipal"}),
}


def nuevo():
    return {"monto": 0.0, "anual": 0.0, "n": 0, "excl_monto": 0.0, "excl_n": 0,
            "funcion": collections.defaultdict(lambda: {"monto": 0.0, "anual": 0.0, "n": 0, "conf": collections.Counter(), "metodo": collections.Counter()}),
            "dims": {d: collections.defaultdict(lambda: [0.0, 0.0, 0]) for d in DIMS}, "marcas": collections.Counter(),
            "cuenta": collections.defaultdict(lambda: [0.0, 0]), "serie": collections.Counter(), "con_cuenta": 0.0, "con_fuente": 0.0,
            "fun_fte": collections.defaultdict(float), "causales": collections.Counter(),
            "prov": collections.defaultdict(lambda: {"nombre": "", "monto": 0.0, "n": 0}), "persona": 0.0}


def sumar(acc, o):
    for q in o["q"]:
        acc["marcas"][q] += 1
    if o["x"]:
        acc["excl_monto"] += o["m"]
        acc["excl_n"] += 1
        return
    m, ma = o["m"], o["ma"]
    acc["monto"] += m
    acc["anual"] += ma
    acc["n"] += 1
    acc["serie"][o["f"][:7]] += m
    for f, v, met, ev, conf in o["fun"]:
        a = acc["funcion"][f]
        a["monto"] += v
        a["anual"] += v * ma / m if m else 0
        a["n"] += 1
        a["conf"][conf or "sin"] += v
        a["metodo"][met or "sin"] += v
        acc["fun_fte"][(f, o["fte"])] += v * ma / m if m else 0
    for d, (campo, _) in DIMS.items():
        x = acc["dims"][d][o[campo]]
        x[0] += m
        x[1] += ma
        x[2] += 1
    for c in o["cta"][:1]:
        acc["cuenta"][c][0] += m
        acc["cuenta"][c][1] += 1
    if o["cta"]:
        acc["con_cuenta"] += m
    if o["fte"] not in ("no_informada",):
        acc["con_fuente"] += m
    if o["mod"] == "trato_directo" and o["causal"]:
        acc["causales"][o["causal"]] += m
    clave = o["rut"] or "persona"
    pv = acc["prov"][clave]
    pv["nombre"] = cc.PERSONA if clave == "persona" else (pv["nombre"] or o["p"])
    pv["monto"] += m
    pv["n"] += 1
    if clave == "persona":
        acc["persona"] += m


def pct(x, t):
    return round(100 * x / t, 1) if t else 0.0


def cerrar(acc, poblacion=None):
    t, ta = acc["monto"], acc["anual"]
    fun = []
    for f, a in sorted(acc["funcion"].items(), key=lambda x: -x[1]["anual"]):
        fun.append({"id": f, "nombre": cm.FUNCIONES.get(f, f), "tema": cm.TEMA.get(f), "monto": round(a["monto"]), "anual": round(a["anual"]),
                    "pct": pct(a["anual"], ta), "ordenes": a["n"], "confianza": {k: pct(v, a["monto"]) for k, v in a["conf"].items()},
                    "metodo": {k: pct(v, a["monto"]) for k, v in a["metodo"].most_common()}})
    dims = {}
    for d, (campo, nombres) in DIMS.items():
        dims[d] = [{"id": k, "nombre": nombres.get(k, k), "monto": round(v[0]), "anual": round(v[1]), "pct": pct(v[1], ta), "ordenes": v[2]}
                   for k, v in sorted(acc["dims"][d].items(), key=lambda x: -x[1][1])]
    externas = sum(v[1] for k, v in acc["dims"]["fuente"].items() if k in EXTERNAS)
    out = {"monto": round(t), "anual": round(ta), "ordenes": acc["n"], "excluidas": {"monto": round(acc["excl_monto"]), "ordenes": acc["excl_n"]},
           "pagan_otros_pct": pct(externas, ta), "funcion": fun, "dims": dims,
           "cuentas": [{"id": c, "nombre": cm.nombre_cuenta(c), "monto": round(v[0]), "ordenes": v[1]} for c, v in sorted(acc["cuenta"].items(), key=lambda x: -x[1][0])[:15]],
           "causales_trato_directo": [{"causal": k, "monto": round(v)} for k, v in acc["causales"].most_common(6)],
           "marcas": [{"id": k, "nombre": cm.MARCAS.get(k, k), "ordenes": v} for k, v in acc["marcas"].most_common()],
           "serie": {k: round(v) for k, v in sorted(acc["serie"].items(), key=lambda x: tuple(int(n) for n in x[0].split("-")))},
           "cobertura": {"cuenta_pct": pct(acc["con_cuenta"], t), "fuente_pct": pct(acc["con_fuente"], t),
                         "sin_determinar_pct": pct(acc["funcion"].get("sin_determinar", {"monto": 0})["monto"], t) if "sin_determinar" in acc["funcion"] else 0.0,
                         "funcion_alta_pct": pct(sum(a["conf"].get("alta", 0) for a in acc["funcion"].values()), t)},
           "proveedores": [{"nombre": v["nombre"], "persona": k == "persona", "monto": round(v["monto"]), "ordenes": v["n"], "pct": pct(v["monto"], t)}
                           for k, v in sorted(acc["prov"].items(), key=lambda x: -x[1]["monto"])[:10]],
           "persona_pct": pct(acc["persona"], t),
           "funcion_por_fuente": [{"funcion": f, "fuente": s, "anual": round(v)} for (f, s), v in sorted(acc["fun_fte"].items(), key=lambda x: -x[1]) if v > 0][:60]}
    if poblacion:
        out["poblacion"] = poblacion
        out["anual_por_habitante"] = round(ta / poblacion)
    return out


def compacta(o):
    """Orden para el detalle: solo lo que se muestra."""
    return {k: o[k] for k in ("c", "f", "u", "n", "p", "m", "ma", "mes", "hz", "fun", "cta", "fte", "fte_ev", "mod", "causal", "comp", "of", "lic", "nat", "prod", "est", "dias", "plan", "q", "x", "org")}


CAMBIO = {"CLP": 1, "CLF": 40000, "UTM": 70000, "USD": 930, "EUR": 1060}
REVISAR = 1_000_000_000


def revision(lista, gen, meses):
    """Órdenes de $1.000 millones o más, con chequeos automáticos para la revisión editorial (la decisión es de la dirección)."""
    lic = cm.cargar_lic() if os.path.isdir(cm.LIC2_DIR) else {}
    filas = []
    for cut, ords in lista.items():
        for o in ords:
            if o["m"] < REVISAR or o["x"]:
                continue
            razones, avisos = [], []
            l = lic.get(o["lic"] or "")
            est = (l or {}).get("e") or 0
            est_clp = est * CAMBIO.get((l or {}).get("em") or "CLP", 1) if est else 0
            ratio = round(o["m"] / est_clp, 2) if est_clp else None
            if o["comp"] in ("4_mas", "2_3"):
                razones.append(f"Licitación con {o['of']} ofertas")
            elif o["comp"] == "1":
                avisos.append("Una sola oferta en la licitación")
            elif o["comp"] == "sin_concurso":
                avisos.append("Sin concurso" + (f": {o['causal']}" if o["causal"] else ""))
            else:
                avisos.append("Sin dato de ofertas")
            if o["mes"] and o["mes"] > 12:
                razones.append(f"Contrato de {round(o['mes'])} meses: {round(o['ma'] / 1e6):,} millones al año".replace(",", "."))
            elif not o["mes"]:
                avisos.append("Sin plazo informado: no se sabe si es un contrato de varios años")
            if ratio is not None:
                if ratio > 1.5:
                    avisos.append(f"Monto {ratio:.1f} veces lo estimado en la licitación".replace(".", ","))
                elif ratio >= 0.5:
                    razones.append("Monto coherente con lo estimado en la licitación")
            f = o["fun"][0]
            if f[4] == "alta":
                razones.append("Para qué: evidencia fuerte")
            elif f[0] == "sin_determinar" or f[4] in ("baja", ""):
                avisos.append("Para qué: sin evidencia suficiente")
            if o["fte"] == "no_informada":
                avisos.append("No informa quién paga")
            elif o["fte"] in ("gore", "subdere", "mineduc", "minsal", "minvu", "otro_estado"):
                razones.append("La paga " + cm.FUENTES[o["fte"]])
            for q in o["q"]:
                if q in ("sin_aceptar", "duracion_distinta", "demora", "contradiccion", "moneda_corregida", "encabezado_corregido", "modificacion"):
                    avisos.append(cm.MARCAS[q])
            filas.append({"c": o["c"], "cut": cut, "comuna": cc.NOMBRE.get(cut, cut), "n": o["n"], "p": o["p"], "m": o["m"], "ma": o["ma"], "mes": o["mes"],
                          "f": o["f"], "mod": o["mod"], "causal": o["causal"], "comp": o["comp"], "of": o["of"], "lic": o["lic"], "fte": o["fte"],
                          "fun": f[0], "fun_ev": f[3], "fun_conf": f[4], "prod": o["prod"], "est": o["est"], "estimado": round(est_clp) if est_clp else None,
                          "ratio": ratio, "razones": razones, "avisos": avisos, "sugerencia": "mostrar" if not avisos else "revisar"})
    filas.sort(key=lambda x: -x["m"])
    largos = sum(1 for x in filas if x["mes"] and x["mes"] > 12)
    out = {"generado": gen, "periodo": meses, "umbral": REVISAR, "ordenes": len(filas), "monto": sum(x["m"] for x in filas), "anual": sum(x["ma"] for x in filas),
           "contratos_largos": largos, "sugeridas_mostrar": sum(1 for x in filas if x["sugerencia"] == "mostrar"), "filas": filas}
    json.dump(out, open(os.path.join(cm.SALIDA2, "revision.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


def main():
    meses = sorted(cc.ultimos_meses(12), key=lambda x: tuple(int(n) for n in x.split("-")))
    faltan = [m for m in meses if not os.path.exists(os.path.join(cm.ORD_DIR, f"{m}.jsonl.gz"))]
    pais, por_comuna, lista = nuevo(), collections.defaultdict(nuevo), collections.defaultdict(list)
    for mes in meses:
        p = os.path.join(cm.ORD_DIR, f"{mes}.jsonl.gz")
        if not os.path.exists(p):
            continue
        for line in gzip.open(p, "rt", encoding="utf-8"):
            o = json.loads(line)
            sumar(pais, o)
            sumar(por_comuna[o["cut"]], o)
            lista[o["cut"]].append(o)
    gen = datetime.now(timezone.utc).isoformat(timespec="seconds")
    errores = []
    if faltan:
        errores.append("faltan meses: " + ", ".join(faltan))
    if len(por_comuna) < 330:
        errores.append(f"solo {len(por_comuna)} comunas")
    res = cerrar(pais)
    if res["cobertura"]["sin_determinar_pct"] > 25:
        errores.append(f"sin determinar {res['cobertura']['sin_determinar_pct']} % (tope 25 %)")
    lic_meses = len(os.listdir(cm.LIC2_DIR)) if os.path.isdir(cm.LIC2_DIR) else 0
    if lic_meses < 40:
        errores.append(f"solo {lic_meses} meses de licitaciones en caché")
    import calendar
    ua, um = (int(x) for x in meses[-1].split("-"))
    fuentes = json.load(open(cm.FUENTES_JSON, encoding="utf-8")) if os.path.exists(cm.FUENTES_JSON) else {}
    carga = {"id": gen[:19].replace("-", "").replace(":", "").replace("T", "-"), "generado": gen, "metodo": cm.VERSION, "periodo": meses,
             "corte_datos": f"{ua}-{um:02d}-{calendar.monthrange(ua, um)[1]:02d}",
             "fuente_publicada": max((f.get("publicado") or "" for m, f in fuentes.items() if m in meses), default="") or None,
             "fuentes": {m: fuentes.get(m) for m in meses}, "ordenes": res["ordenes"], "monto": res["monto"], "anual": res["anual"],
             "comunas": len(por_comuna)}
    control = {"generado": gen, "version": cm.VERSION, "periodo": meses, "ok": not errores, "errores": errores, "meses_licitaciones": lic_meses,
               "cobertura": res["cobertura"], "excluidas": res["excluidas"], "carga": carga}
    os.makedirs(os.path.join(cm.SALIDA2, "comunas"), exist_ok=True)
    os.makedirs(os.path.join(cm.SALIDA2, "ordenes"), exist_ok=True)
    json.dump(control, open(os.path.join(cm.SALIDA2, "control.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if errores:
        print(json.dumps(control, ensure_ascii=False, indent=1))
        return 1
    hist_p = os.path.join(cm.SALIDA2, "cargas.json")
    hist = json.load(open(hist_p, encoding="utf-8")) if os.path.exists(hist_p) else {"cargas": []}
    hist["cargas"] = [c for c in hist["cargas"] if c["id"] != carga["id"]] + [{k: v for k, v in carga.items() if k != "fuentes"}]
    hist["cargas"] = hist["cargas"][-200:]
    json.dump(hist, open(hist_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    res.update({"generado": gen, "version": cm.VERSION, "periodo": meses, "unidad": "pesos, neto sin IVA", "comunas": len(por_comuna), "carga": carga,
                "fuente": {"organismo": "Dirección ChileCompra", "datos": "https://datos-abiertos.chilecompra.cl/descargas"}})
    json.dump(res, open(os.path.join(cm.SALIDA2, "resumen.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    indice = []
    tramo_de = {c["codigo"]: c.get("tramo") for c in cc.COMUNAS}
    cerrados = {cut: cerrar(acc, cc.POBLACION.get(cut)) for cut, acc in por_comuna.items()}
    por_tramo = collections.defaultdict(list)
    for cut, c in cerrados.items():
        if c.get("anual_por_habitante") and tramo_de.get(cut):
            por_tramo[tramo_de[cut]].append(c["anual_por_habitante"])
    import statistics
    mediana = {t: statistics.median(v) for t, v in por_tramo.items() if v}
    res["tramos_mediana"] = {t: round(v) for t, v in mediana.items()}
    # Rankings para Coddy: dónde se compra más en cada función y con cada fuente (monto al año)
    rk_f, rk_s = collections.defaultdict(list), collections.defaultdict(list)
    for cut, c in cerrados.items():
        for f in c["funcion"]:
            rk_f[f["id"]].append((f["anual"], cut))
        for d in c["dims"]["fuente"]:
            rk_s[d["id"]].append((d["anual"], cut))
    res["rankings"] = {"funcion": {k: [{"codigo": cut, "nombre": cc.NOMBRE.get(cut, cut), "anual": v} for v, cut in sorted(lst, reverse=True)[:5]] for k, lst in rk_f.items()},
                       "fuente": {k: [{"codigo": cut, "nombre": cc.NOMBRE.get(cut, cut), "anual": v} for v, cut in sorted(lst, reverse=True)[:5]] for k, lst in rk_s.items()}}
    json.dump(res, open(os.path.join(cm.SALIDA2, "resumen.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    for cut, acc in sorted(por_comuna.items()):
        c = cerrados[cut]
        t = tramo_de.get(cut)
        c["tramo"] = t
        c["mediana_tramo"] = round(mediana[t]) if t in mediana else None
        c["vs_mediana"] = round(c["anual_por_habitante"] / mediana[t], 2) if t in mediana and c.get("anual_por_habitante") else None
        ords = sorted(lista[cut], key=lambda o: -o["m"])
        largos = [compacta(o) for o in ords if o["mes"] and o["mes"] > 12 and not o["x"]][:15]
        c.update({"codigo": cut, "nombre": cc.NOMBRE.get(cut, cut), "generado": gen, "version": cm.VERSION, "periodo": meses,
                  "principales": [compacta(o) for o in ords[:25]], "contratos_largos": largos})
        json.dump(c, open(os.path.join(cm.SALIDA2, "comunas", f"{cut}.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        with gzip.open(os.path.join(cm.SALIDA2, "ordenes", f"{cut}.json.gz"), "wt", encoding="utf-8") as fh:
            json.dump({"codigo": cut, "generado": gen, "ordenes": [compacta(o) for o in ords]}, fh, ensure_ascii=False, separators=(",", ":"))
        top = next((f for f in c["funcion"] if f["id"] not in ("sin_determinar", "administracion")), None)
        td = next((d["pct"] for d in c["dims"]["modalidad"] if d["id"] == "trato_directo"), 0.0)
        indice.append({"codigo": cut, "nombre": cc.NOMBRE.get(cut, cut), "monto": c["monto"], "anual": c["anual"], "ordenes": c["ordenes"],
                       "anual_por_habitante": c.get("anual_por_habitante"), "vs_mediana": c["vs_mediana"], "tramo": c["tramo"], "funcion_principal": top["nombre"] if top else None,
                       "pagan_otros_pct": c["pagan_otros_pct"], "trato_directo_pct": td, "sin_determinar_pct": c["cobertura"]["sin_determinar_pct"]})
    json.dump({"generado": gen, "version": cm.VERSION, "periodo": meses, "comunas": indice}, open(os.path.join(cm.SALIDA2, "indice.json"), "w", encoding="utf-8"),
              ensure_ascii=False, separators=(",", ":"))
    revision(lista, gen, meses)
    print(json.dumps(control, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
