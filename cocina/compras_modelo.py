"""
Compras municipales · modelo de datos v2 (Código País).

Aplica el modelo de codigo-pais/modelo-datos-compras/MODELO-DATOS-COMPRAS.md a TODAS las órdenes de compra municipales:
cada orden con sus dimensiones (función con evidencia y confianza, cuenta presupuestaria, quién paga, horizonte, competencia,
modalidad, naturaleza, ejecución y marcas de calidad). No reemplaza a chilecompra.py: corre aparte y escribe en
datos/compras/v2/ y salida/compras/v2/.

Uso:
  python cocina/compras_modelo.py licitaciones DIR_ZIPS      # extrae licitaciones municipales de lic-AAAA-M.zip (caché)
  python cocina/compras_modelo.py ordenes DIR_ZIPS [MES...]  # procesa oc-AAAA-M.zip y guarda las órdenes con sus dimensiones
  python cocina/compras_modelo.py publicar                   # arma resúmenes por comuna y del país (últimos 12 meses)
  python cocina/compras_modelo.py actualizar                 # flujo semanal: baja lo que falta, procesa y publica

Reglas (el código calcula; nada se publica sin pasar los controles):
- La función de cada línea sale de la evidencia más fuerte, en este orden: cuenta presupuestaria específica › departamento
  comprador › reglas del método común (palabras y categoría) › nombre y descripción de la licitación › cuenta general ›
  código de producto › "sin determinar". Cada línea guarda el método, la evidencia y la confianza.
- La cuenta solo se lee del campo Financiamiento, con formatos válidos; nunca se confunde con un código de licitación.
- Los montos usan las mismas correcciones que chilecompra.py (suma por producto, moneda mal marcada, montos dudosos).
"""
from __future__ import annotations

import collections
import csv
import gzip
import io
import json
import os
import re
import statistics
import sys
import zipfile
from datetime import date, datetime, timezone
from multiprocessing import Pool

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chilecompra as cc  # noqa: E402

V2 = os.path.join(cc.RAIZ, "datos", "compras", "v2")
LIC2_DIR = os.path.join(V2, "licitaciones")          # caché: no va al repositorio
ORD_DIR = os.path.join(V2, "ordenes")                # una línea JSON por orden, por mes
SALIDA2 = os.path.join(cc.RAIZ, "salida", "compras", "v2")
VERSION = "2026.10.1"

# ---------------------------------------------------------------- Funciones municipales
FUNCIONES = {
    "aseo": "Aseo y basura", "areas_verdes": "Áreas verdes", "alumbrado": "Alumbrado", "salud": "Salud", "educacion": "Educación",
    "seguridad": "Seguridad", "vialidad": "Calles y tránsito", "transporte": "Transporte", "agua": "Agua", "vivienda": "Vivienda y barrio",
    "social": "Apoyo social", "cultura_deporte": "Cultura y deporte", "animales": "Animales", "infraestructura": "Edificios y obras",
    "flota": "Vehículos municipales", "administracion": "Administración", "sin_determinar": "Sin determinar",
}
# Tema ciudadano (Voz vecinal) de cada función
TEMA = {"aseo": "basura", "areas_verdes": "areas_verdes", "alumbrado": "alumbrado", "salud": "salud", "educacion": "educacion",
        "seguridad": "seguridad", "vialidad": "calles", "transporte": "transporte", "agua": "agua", "vivienda": "vivienda",
        "social": "apoyo_social", "cultura_deporte": "cultura_deporte", "animales": "animales"}
DE_TEMA = {"basura": "aseo", "calles": "vialidad", "apoyo_social": "social"}

# Clasificador presupuestario (D.S. 854/2004): solo cuentas que dicen para qué. Verificar nombres contra la versión vigente.
# Cuentas que dicen el SERVICIO (para qué): pesan casi como el departamento comprador.
CUENTA_FUNCION = {
    "22.08.001": "aseo", "22.08.002": "seguridad", "22.08.003": "areas_verdes", "22.08.004": "alumbrado", "22.08.005": "vialidad",
    "22.08.006": "vialidad", "22.08.008": "educacion", "22.08.011": "cultura_deporte", "22.04.004": "salud", "22.04.005": "salud",
}
# Cuentas que dicen QUÉ se compró (computadores, seguros, combustible): solo deciden si nada más lo hace.
# Un computador del Departamento de Salud se imputa a "equipos informáticos", pero sirve a salud.
CUENTA_OBJETO = {
    "22.04.011": "flota", "22.03": "flota", "29.03": "flota", "22.10": "administracion", "22.07": "administracion", "22.08.007": "administracion",
    "22.08.009": "administracion", "22.08.010": "administracion", "29.06": "administracion", "29.07": "administracion",
}
_FLOTA = re.compile(r"VEHICUL|CAMIONETA|FURGON|NEUMATIC|LUBRICANT|COMBUSTIBLE|PETROLEO|GASOLINA|BENCINA|DIESEL|PARQUE AUTOMOTRIZ|CAMBIO DE ACEITE|REPUESTOS? (PARA|DE) (CAMION|VEHIC|CAMIONETA)")
CUENTA_GENERAL = {"31.02": "infraestructura", "31": "infraestructura"}
CUENTA_NOMBRE = {
    "21": "Gastos en personal", "22": "Bienes y servicios de consumo", "22.01": "Alimentos y bebidas", "22.02": "Textiles, vestuario y calzado",
    "22.03": "Combustibles y lubricantes", "22.04": "Materiales de uso o consumo", "22.04.004": "Productos farmacéuticos",
    "22.04.005": "Materiales y útiles quirúrgicos", "22.04.011": "Repuestos y accesorios para vehículos", "22.05": "Servicios básicos",
    "22.06": "Mantenimiento y reparaciones", "22.07": "Publicidad y difusión", "22.08": "Servicios generales", "22.08.001": "Servicios de aseo",
    "22.08.002": "Servicios de vigilancia", "22.08.003": "Mantención de jardines", "22.08.004": "Mantención de alumbrado público",
    "22.08.005": "Mantención de semáforos", "22.08.006": "Mantención de señalización de tránsito", "22.08.007": "Pasajes, fletes y bodegajes",
    "22.08.008": "Salas cuna y jardines infantiles", "22.08.009": "Servicios de pago y cobranza", "22.08.010": "Servicios de suscripción",
    "22.08.011": "Producción y desarrollo de eventos", "22.08.999": "Otros servicios generales", "22.09": "Arriendos",
    "22.10": "Servicios financieros y de seguros", "22.11": "Servicios técnicos y profesionales", "22.12": "Otros gastos en bienes y servicios",
    "24": "Transferencias corrientes", "29": "Adquisición de activos no financieros", "29.03": "Vehículos", "29.04": "Mobiliario y otros",
    "29.05": "Máquinas y equipos", "29.06": "Equipos informáticos", "29.07": "Programas informáticos", "31": "Iniciativas de inversión",
    "31.02": "Proyectos de inversión", "31.02.002": "Consultorías", "31.02.004": "Obras civiles", "31.02.005": "Equipamiento", "33": "Transferencias de capital",
}
SUBTITULOS = {"21", "22", "23", "24", "25", "26", "29", "31", "32", "33", "34", "35"}
_RE_LIC = re.compile(r"\b\d{2,7}-\d{1,5}-[A-Z0-9]{2}\d{2}\b")
_RE_215 = re.compile(r"(?<!\d)215[\.\-\s]?(\d{2})[\.\-\s]?(\d{2})(?:[\.\-\s]?(\d{3}))?")
_RE_SEP = re.compile(r"(?<![\d.\-])(\d{2})[\.\-](\d{2})(?:[\.\-](\d{3}))?(?![\d])")


def cuentas_de(fin: str) -> list[str]:
    """Cuentas presupuestarias del campo Financiamiento. Estricto: 215… o NN.NN(.NNN) con separadores; sin códigos de licitación."""
    t = _RE_LIC.sub(" ", (fin or "").upper())
    out = []
    for m in _RE_215.finditer(t):
        st, it, asg = m.group(1), m.group(2), m.group(3)
        if st in SUBTITULOS and it != "00":
            out.append(st + "." + it + ("." + asg if asg else ""))
    if not out:
        d = t.strip()
        if re.fullmatch(r"\d{4,10}", d) and d[:2] in SUBTITULOS and d[2:4] != "00":   # "3102004" = 31.02.004
            out.append(d[:2] + "." + d[2:4] + ("." + d[4:7] if len(d) >= 7 else ""))
    if not out:
        solo_codigo = re.fullmatch(r"[\s\d\.\-/]+", t or "x") is not None
        tiene_rotulo = re.search(r"CUENTA|CTA|ITEM|SUBT|IMPUT|PRESUP", t) is not None
        if solo_codigo or tiene_rotulo:
            for m in _RE_SEP.finditer(t):
                st, it, asg = m.group(1), m.group(2), m.group(3)
                if st in SUBTITULOS and it != "00":
                    out.append(st + "." + it + ("." + asg if asg else ""))
    return list(dict.fromkeys(out))


def funcion_de_cuenta(cts: list[str], tabla: dict) -> str | None:
    for c in cts:
        for k in (c, c[:5], c[:2]):
            if k in tabla:
                return tabla[k]
    return None


def nombre_cuenta(c: str) -> str:
    return CUENTA_NOMBRE.get(c) or CUENTA_NOMBRE.get(c[:5]) or CUENTA_NOMBRE.get(c[:2]) or "Cuenta " + c


# ---------------------------------------------------------------- Quién paga
FUENTES = {"gore": "Gobierno Regional", "subdere": "SUBDERE", "mineduc": "Ministerio de Educación", "minsal": "Salud (aportes del Estado)",
           "minvu": "Vivienda (MINVU, SERVIU)", "otro_estado": "Otros organismos del Estado", "municipal": "Municipal",
           "municipal_cuenta": "Presupuesto municipal (por la cuenta)", "no_informada": "No informada"}
_FUENTE_RE = [
    ("gore", r"GOBIERNO REGIONAL|\bGORE\b|F\.?\s?N\.?\s?D\.?\s?R|\bFRIL\b|CIRCULAR 33|C\.?33"),
    ("subdere", r"SUBDERE|\bPMU\b|\bPMB\b|SUBSECRETARIA DE DESARROLLO REGIONAL|\bFIE\b|PROGRAMA MEJORAMIENTO URBANO|PROGRAMA MEJORAMIENTO DE BARRIOS"),
    ("mineduc", r"MINEDUC|\bFAEP\b|\bSEP\b|LEY SEP|PROYECTO DE URGENCIA|\bJUNJI\b|\bPIE\b|MOVAMONOS|FONDO DE APOYO A LA EDUCACION|MANTENIMIENTO ESCOLAR"),
    ("minsal", r"PER ?CAPITA|\bAPS\b|MINSAL|SERVICIO DE SALUD|\bPRAPS\b|CONVENIO.{0,30}SALUD"),
    ("minvu", r"MINVU|SERVIU|QUIERO MI BARRIO|PAVIMENTOS? PARTICIPATIVOS?"),
    ("otro_estado", r"MINISTERIO|\bSENDA\b|MEJOR NI[NÑ]EZ|\bFOSIS\b|\bIND\b|SENADIS|SERNAMEG|CONVENIO"),
    ("municipal", r"MUNICIPAL|FONDOS PROPIOS|INGRESOS PROPIOS|PRESUPUESTO|\bPPTO\b|\bFONDOS? PROPIO"),
]


def fuente_de(fin: str, fin_lic: str, tiene_cuenta: bool) -> tuple[str, str]:
    for texto, origen in ((fin, "orden"), (fin_lic, "licitación")):
        t = cc.sin_tildes(texto or "")
        for k, rx in _FUENTE_RE:
            if re.search(rx, t):
                return k, f"{origen}: «{(texto or '').strip()[:70]}»"
    if tiene_cuenta:
        return "municipal_cuenta", f"orden imputada a una cuenta del presupuesto municipal"
    return "no_informada", ""


# ---------------------------------------------------------------- Licitaciones (caché)
def extraer_lic(zip_path: str) -> tuple[str, dict]:
    mes = re.search(r"(\d{4}-\d{1,2})", os.path.basename(zip_path)).group(1)
    z = zipfile.ZipFile(zip_path)
    f = io.TextIOWrapper(z.open(z.infolist()[0]), encoding="latin-1", newline="")
    out: dict = {}
    for row in csv.DictReader(f, delimiter=";"):
        if (row.get("sector") or "").strip() != "Municipalidades":
            continue
        cod = (row.get("CodigoExterno") or "").strip()
        if not cod:
            continue
        l = out.get(cod)
        if l is None:
            l = out[cod] = {"n": (row.get("Nombre") or "").strip()[:200], "d": (row.get("Descripcion") or "").strip()[:200],
                            "f": (row.get("FuenteFinanciamiento") or "").strip()[:120], "t": (row.get("Tipo") or "").strip(),
                            "o": int(cc.num(row.get("NumeroOferentes"))), "dv": cc.num(row.get("TiempoDuracionContrato")),
                            "du": (row.get("UnidadTiempoDuracionContrato") or "").strip(), "e": cc.num(row.get("MontoEstimado")),
                            "em": (row.get("CodigoMoneda") or "").strip(), "s": (row.get("Estado") or "").strip(), "fp": (row.get("FechaPublicacion") or "")[:10],
                            "oa": 0, "or": 0, "sel": 0}
        if (row.get("Estado Oferta") or "").strip() == "Aceptada":
            l["oa"] += 1
        else:
            l["or"] += 1
        if (row.get("Oferta seleccionada") or "").strip() == "Seleccionada":
            l["sel"] += 1
    os.makedirs(LIC2_DIR, exist_ok=True)
    with gzip.open(os.path.join(LIC2_DIR, f"{mes}.json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    return mes, len(out)


def cargar_lic() -> dict:
    todo: dict = {}
    for f in sorted(os.listdir(LIC2_DIR), key=lambda x: tuple(int(n) for n in x[:-8].split("-"))):
        todo.update(json.load(gzip.open(os.path.join(LIC2_DIR, f), "rt", encoding="utf-8")))
    return todo


# ---------------------------------------------------------------- Clasificación con método
def clasificar_con_paso(row, extra: str = "") -> tuple[str, str]:
    uni = " " + cc.sin_tildes(row["UnidadCompra"]) + " "
    nom = " " + cc.sin_tildes(row["Nombre"] + " " + row["NombreroductoGenerico"] + " " + extra) + " "
    for paso in ("unidad", "palabras", "categoria"):
        for t in cc.TEMAS:
            for rg in cc.EQ["temas"][t]["chilecompra"]["reglas"]:
                tipo = "unidad" if "unidad" in rg else "palabras" if "palabras" in rg else "categoria"
                if tipo == paso and cc._calza(rg, row, uni, nom):
                    return t, paso
    if any(cc._calza(rg, row, uni, nom) for rg in cc.EQ["funcionamiento_general"]):
        return "(funcionamiento general)", "categoria"
    return "(sin clasificar)", ""


def funcion_linea(row, cts: list[str], lic: dict | None) -> tuple[str, str, str, str]:
    """(función, método, evidencia, confianza) de una línea. Orden: departamento › cuenta de servicio › nombre › flota ›
    categoría del producto › licitación › cuenta de objeto › cuenta general › producto › sin determinar."""
    f = funcion_de_cuenta(cts, CUENTA_FUNCION)
    tema, paso = clasificar_con_paso(row)
    f_reglas = DE_TEMA.get(tema, tema) if not tema.startswith("(") else None
    if f_reglas and paso == "unidad":
        ev = f"departamento «{row['UnidadCompra'].strip()[:60]}»"
        if f and f != f_reglas:
            c = next(c for c in cts if funcion_de_cuenta([c], CUENTA_FUNCION) == f)
            ev += f" (la cuenta {c} dice {FUNCIONES[f].lower()})"
        return f_reglas, "departamento", ev, "alta"
    if f:
        c = next(c for c in cts if funcion_de_cuenta([c], CUENTA_FUNCION) == f)
        ev = f"cuenta {c} · {nombre_cuenta(c)}"
        if f_reglas and f_reglas != f and paso == "palabras":
            ev += f" (el texto sugería {FUNCIONES.get(f_reglas, f_reglas).lower()})"
        return f, "cuenta", ev, "alta"
    if f_reglas and paso == "palabras":
        return f_reglas, "texto", f"nombre de la orden o del producto: «{(row['Nombre'].strip() or row['NombreroductoGenerico'].strip())[:70]}»", "media"
    if _FLOTA.search(cc.sin_tildes(row["Nombre"] + " " + row["NombreroductoGenerico"])):
        return "flota", "texto", f"vehículos: «{(row['NombreroductoGenerico'].strip() or row['Nombre'].strip())[:70]}»", "media"
    if f_reglas:
        return f_reglas, "producto", f"categoría del producto: «{row['RubroN3'].strip() or row['NombreroductoGenerico'].strip()}»"[:120], "alta"
    if tema == "(sin clasificar)" and lic is not None:
        l = lic.get(row["CodigoLicitacion"].strip())
        for extra, met, conf in (((l or {}).get("n", ""), "licitacion", "media"), (row["EspecificacionComprador"], "texto", "media"), ((l or {}).get("d", ""), "licitacion", "baja")):
            if extra and extra.strip():
                t2, p2 = clasificar_con_paso(row, cc.sin_comunas(extra))
                if not t2.startswith("("):
                    return DE_TEMA.get(t2, t2), met, ("nombre de la licitación" if met == "licitacion" else "descripción") + f": «{extra.strip()[:80]}»", conf
    fo = funcion_de_cuenta(cts, CUENTA_OBJETO)
    if fo:
        c = next(c for c in cts if funcion_de_cuenta([c], CUENTA_OBJETO) == fo)
        return fo, "cuenta", f"cuenta {c} · {nombre_cuenta(c)}", "alta"
    seg = (row["codigoProductoONU"] or "")[:2]
    if tema == "(funcionamiento general)":
        if seg in ("25", "15") or "VEHICULO" in cc.sin_tildes(row["RubroN1"]):
            return "flota", "producto", f"producto: «{row['NombreroductoGenerico'].strip()[:60]}»", "media"
        return "administracion", "producto", f"producto: «{row['NombreroductoGenerico'].strip()[:60]}»", "media"
    fg = funcion_de_cuenta(cts, CUENTA_GENERAL)
    if fg:
        c = cts[0]
        return fg, "cuenta", f"cuenta {c} · {nombre_cuenta(c)}", "media"
    if seg == "72":
        return "infraestructura", "producto", "obra sin más detalle en la fuente", "baja"
    return "sin_determinar", "", "", ""


# ---------------------------------------------------------------- Otras dimensiones
_SERVICIO = {"70", "71", "72", "73", "76", "77", "78", "80", "81", "82", "83", "84", "85", "86", "90", "91", "92", "93", "94"}


def naturaleza_de(row, oc_tipo_impuesto: str, nombre: str) -> str:
    if "HONORARIO" in cc.sin_tildes(oc_tipo_impuesto):
        return "honorarios"
    seg = (row["codigoProductoONU"] or "0")[:2]
    if seg == "72":
        return "obra"
    if seg == "84":
        return "seguro"
    if "ARRIENDO" in cc.sin_tildes(nombre) or "ARRENDAMIENTO" in cc.sin_tildes(nombre):
        return "arriendo"
    if seg in _SERVICIO:
        return "servicio"
    return "bien"


NATURALEZAS = {"bien": "Bienes", "servicio": "Servicios", "obra": "Obras", "seguro": "Seguros y servicios financieros", "arriendo": "Arriendos", "honorarios": "Honorarios"}
_MODIF = re.compile(r"AUMENTO DE CONTRATO|MODIFICACION DE CONTRATO|AMPLIACION DE CONTRATO|ANEXO DE CONTRATO|AUMENTO DE OBRA|OBRAS? EXTRAORDINARIA|AUMENTO DEL? CONTRATO")


def competencia_de(tipo: str, l: dict | None) -> str:
    if tipo == "compra_agil":
        return "compra_agil"
    if tipo == "convenio_marco":
        return "convenio_marco"
    if tipo == "trato_directo":
        return "sin_concurso"
    if not l:
        return "sin_dato" if tipo.startswith("licitacion") else "sin_concurso"
    o = l.get("o") or 0
    return "sin_dato" if o <= 0 else ("1" if o == 1 else ("2_3" if o <= 3 else "4_mas"))


COMPETENCIAS = {"4_mas": "4 o más ofertas", "2_3": "2 o 3 ofertas", "1": "Una sola oferta", "compra_agil": "Compra ágil (cotizaciones)",
                "convenio_marco": "Convenio marco (precios ya licitados)", "sin_concurso": "Sin concurso", "sin_dato": "Licitación sin dato de ofertas"}


def horizonte_grupo(meses: float | None) -> str:
    if not meses:
        return "sin_plazo"
    return "menos_1" if meses < 12 else ("1_3" if meses <= 36 else "mas_3")


HORIZONTES = {"sin_plazo": "Sin plazo informado", "menos_1": "Menos de un año", "1_3": "Entre 1 y 3 años", "mas_3": "Más de 3 años"}
MARCAS = {"moneda_corregida": "Moneda mal marcada en la fuente (corregida)", "monto_dudoso": "Monto dudoso: fuera de los totales",
          "encabezado_corregido": "Total de la orden mal digitado (se suman las líneas)", "sin_codigo_producto": "Sin código de producto",
          "demora": "Más de 6 meses entre crearla y enviarla", "sin_aceptar": "Aún no aceptada por el proveedor",
          "duracion_distinta": "Duración distinta en la orden y en su licitación", "contradiccion": "La cuenta y el texto apuntan a funciones distintas",
          "modificacion": "Modificación o aumento de un contrato", "persona": "Proveedor persona natural (sin nombre)"}


# ---------------------------------------------------------------- Un mes de órdenes
def procesar_mes(args) -> tuple[str, dict]:
    zip_path, lic_path = args
    mes = re.search(r"(\d{4}-\d{1,2})", os.path.basename(zip_path)).group(1)
    lic = json.load(gzip.open(lic_path, "rt", encoding="utf-8")) if lic_path else {}
    z = zipfile.ZipFile(zip_path)
    f = io.TextIOWrapper(z.open(z.infolist()[0]), encoding="latin-1", newline="")
    ords: dict = {}
    tasas = collections.defaultdict(list)
    for row in csv.DictReader(f, delimiter=";"):
        moneda = row["TipoMonedaOC"].strip()
        tot, totc = cc.num(row["MontoTotalOC"]), cc.num(row["MontoTotalOC_PesosChilenos"])
        if moneda != "CLP" and tot > 0 and totc > 0:
            tasas[moneda].append(totc / tot)
        if row["sector"].strip() != "Municipalidades" or row["Estado"].strip() in cc.ESTADOS_FUERA:
            continue
        cod = row["Codigo"]
        o = ords.get(cod)
        if o is None:
            fin = row["Financiamiento"].strip()
            cts = cuentas_de(fin)
            o = ords[cod] = {"row": {k: row[k] for k in ("Codigo", "Nombre", "OrganismoPublico", "CodigoOrganismoPublico", "CiudadUnidadCompra", "UnidadCompra",
                                                         "Tipo", "ProcedenciaOC", "Estado", "FechaCreacion", "FechaEnvio", "Link", "RutSucursal", "NombreProveedor",
                                                         "TipoImpuesto", "CodigoLicitacion", "CodigoProyectoPlanAnualCompras", "Descripcion/Obervaciones")},
                             "fin": fin, "cts": cts, "moneda": moneda, "neto_oc": cc.num(row["TotalNetoOC"]), "bruto": totc, "lineas": [], "u_ext": 0.0,
                             "pesos_uf": False, "meses_linea": 0.0, "sin_onu": False}
        linea = cc.num(row["totalLineaNeto"])
        if linea <= 0:
            continue
        mi = row["monedaItem"].strip() or o["moneda"]
        if mi in ("CLF", "UTM") and o["moneda"] == "CLP" and cc.num(row["precioNeto"]) > 100_000:
            mi = "CLP"
            o["pesos_uf"] = True
        if mi in ("CLF", "UTM"):
            o["u_ext"] += linea
        fun = funcion_linea(row, o["cts"], lic)
        nat = naturaleza_de(row, row["TipoImpuesto"], row["Nombre"])
        if cc.sin_tildes(row["UnidadMedida"]).strip() in ("MES", "MESES"):
            o["meses_linea"] = max(o["meses_linea"], cc.num(row["cantidad"]))
        if (row["codigoProductoONU"] or "0").strip() in ("0", "", "NA"):
            o["sin_onu"] = True
        o["lineas"].append((mi, linea, fun, nat, (row["codigoProductoONU"] or "").strip(), row["NombreroductoGenerico"].strip()[:80]))
    med = {m: statistics.median(v) for m, v in tasas.items() if v}
    out = []
    for cod, o in ords.items():
        r = o["row"]
        cut = cc.comuna_de(r["OrganismoPublico"], r["CiudadUnidadCompra"])
        if not cut:
            continue
        monto = 0.0
        por_fun: dict = {}
        por_nat = collections.Counter()
        prods = collections.Counter()
        for mi, linea, fun, nat, onu, pg in o["lineas"]:
            v = linea if mi == "CLP" else linea * med.get(mi, 0)
            monto += v
            k = fun[0]
            rango = {"alta": 3, "media": 2, "baja": 1, "": 0}
            if k not in por_fun:
                por_fun[k] = [k, 0.0, fun[1], fun[2], fun[3]]
            elif rango[fun[3]] > rango[por_fun[k][4]]:
                por_fun[k][2:5] = [fun[1], fun[2], fun[3]]
            por_fun[k][1] += v
            por_nat[nat] += v
            prods[pg] += v
        if monto <= 0:
            continue
        marcas = []
        neto_enc = o["neto_oc"] * (1.0 if o["moneda"] == "CLP" else med.get(o["moneda"], 0))
        enc = max(neto_enc, o["bruto"] / 1.19)
        if enc > 50_000_000 and enc > 3 * monto:
            marcas.append("encabezado_corregido")
        if o["pesos_uf"]:
            marcas.append("moneda_corregida")
        unidades = max(o["neto_oc"] if o["moneda"] in ("CLF", "UTM") else 0.0, o["u_ext"])
        excluida = unidades >= 1_000_000 and monto >= 10_000_000_000
        if excluida:
            marcas.append("monto_dudoso")
        tipo = cc.tipo_compra(r)
        lc = r["CodigoLicitacion"].strip()
        lc = lc if lc and lc != "NA" else ""
        if not lc:
            m = _RE_LIC.search(r["Nombre"].upper())
            lc = m.group(0) if m else ""
        l = lic.get(lc) if lc else None
        meses = o["meses_linea"] or None
        if l and l.get("dv"):
            ml = l["dv"] if l.get("du") == "4" else (l["dv"] / 30 if l.get("du") == "2" else None)
            if ml and ml > 0:
                if meses and abs(meses - ml) / ml > 0.2:
                    marcas.append("duracion_distinta")
                meses = meses or ml
        meses = min(meses, 120) if meses else None
        anual = monto / (meses / 12) if meses and meses > 12 else monto
        fte, fte_ev = fuente_de(o["fin"], (l or {}).get("f", ""), bool(o["cts"]))
        texto = cc.sin_tildes(r["Nombre"] + " " + r["Descripcion/Obervaciones"][:300])
        if _MODIF.search(texto):
            marcas.append("modificacion")
        if o["sin_onu"]:
            marcas.append("sin_codigo_producto")
        try:
            dias = (date.fromisoformat(r["FechaEnvio"][:10]) - date.fromisoformat(r["FechaCreacion"][:10])).days
        except ValueError:
            dias = None
        if dias and dias > 180:
            marcas.append("demora")
        if r["Estado"].strip() == "Enviada a proveedor":
            marcas.append("sin_aceptar")
        if any("sugería" in v[3] or "la cuenta" in v[3] for v in por_fun.values()):
            marcas.append("contradiccion")
        persona = cc.es_persona_natural(r["RutSucursal"], r["NombreProveedor"])
        if persona:
            marcas.append("persona")
        funs = sorted(([k, round(v[1]), v[2], v[3], v[4]] for k, v in por_fun.items()), key=lambda x: -x[1])
        org = cc.norm(r["OrganismoPublico"])
        out.append({
            "c": cod, "f": r["FechaEnvio"][:10], "cut": cut, "org": "corporacion" if "CORPORACION" in org or "CORP " in org else "municipalidad",
            "u": r["UnidadCompra"].strip()[:80], "n": re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+|\b\d{1,2}\.?\d{3}\.?\d{3}-?[\dkK]\b|\+?56\s?9?\s?\d{4}\s?\d{4}", "***", r["Nombre"].strip())[:160],
            "p": cc.PERSONA if persona else r["NombreProveedor"].strip()[:100], "rut": "" if persona else re.sub(r"[^0-9Kk-]", "", r["RutSucursal"]),
            "m": round(monto), "ma": round(anual), "mes": round(meses, 1) if meses else None, "hz": horizonte_grupo(meses),
            "fun": funs, "cta": o["cts"][:3], "fte": fte, "fte_ev": fte_ev, "mod": tipo, "causal": r["ProcedenciaOC"].strip() if tipo == "trato_directo" else "",
            "comp": competencia_de(tipo, l), "of": (l or {}).get("o"), "lic": lc or None,
            "nat": por_nat.most_common(1)[0][0], "prod": prods.most_common(1)[0][0], "est": r["Estado"].strip(), "dias": dias,
            "plan": r["CodigoProyectoPlanAnualCompras"].strip() not in ("", "NA"), "q": marcas, "x": excluida,
            "link": "https://www.mercadopublico.cl/PurchaseOrder/Modules/PO/DetailsPurchaseOrder.aspx?codigoOC=" + cod,
        })
    os.makedirs(ORD_DIR, exist_ok=True)
    with gzip.open(os.path.join(ORD_DIR, f"{mes}.jsonl.gz"), "wt", encoding="utf-8") as fh:
        for x in out:
            fh.write(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n")
    return mes, {"ordenes": len(out), "tasas": {k: round(v, 2) for k, v in med.items()}}


# ---------------------------------------------------------------- Fechas de la fuente
FUENTES_JSON = os.path.join(V2, "fuentes.json")   # por mes: cuándo publicó ChileCompra el archivo y cuándo lo procesamos


def fuente_meta(mes: str, url: str = cc.URL) -> dict:
    import urllib.request
    from email.utils import parsedate_to_datetime
    try:
        req = urllib.request.Request(url.format(mes), method="HEAD", headers=cc.UA)
        with urllib.request.urlopen(req, timeout=60) as r:
            lm = r.headers.get("Last-Modified")
            return {"publicado": parsedate_to_datetime(lm).astimezone(timezone.utc).isoformat(timespec="seconds") if lm else None,
                    "bytes": int(r.headers.get("Content-Length") or 0)}
    except Exception as e:  # noqa: BLE001
        return {"publicado": None, "error": str(e)[:120]}


def anotar_fuente(mes: str) -> None:
    d = json.load(open(FUENTES_JSON, encoding="utf-8")) if os.path.exists(FUENTES_JSON) else {}
    d[mes] = dict(fuente_meta(mes), procesado=datetime.now(timezone.utc).isoformat(timespec="seconds"), archivo=cc.URL.format(mes))
    os.makedirs(V2, exist_ok=True)
    json.dump(d, open(FUENTES_JSON, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- Flujo semanal
def actualizar() -> int:
    """Baja de ChileCompra solo lo necesario: licitaciones desde 2023 (relee los 3 meses más recientes) y órdenes de los
    últimos 12 meses (rehace los 2 más recientes, que ChileCompra sigue completando). Después publica."""
    import compras_publicar
    meses = sorted(cc.ultimos_meses(12), key=lambda x: tuple(int(n) for n in x.split("-")))
    ultimo = meses[-1]
    a, m = cc.LIC_DESDE
    ua, um = (int(x) for x in ultimo.split("-"))
    lic_meses = []
    while (a, m) <= (ua, um):
        lic_meses.append(f"{a}-{m}")
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)
    os.makedirs(LIC2_DIR, exist_ok=True)
    for i, mes in enumerate(lic_meses):
        if os.path.exists(os.path.join(LIC2_DIR, f"{mes}.json.gz")) and i < len(lic_meses) - 3:
            continue
        try:
            zp = cc.descargar(mes, cc.LIC_URL, "lic")
            print("  licitaciones", *extraer_lic(zp), flush=True)
            os.remove(zp)
        except Exception as e:  # noqa: BLE001  (un mes que falta lo detecta el control de publicar)
            print(f"  licitaciones {mes}: {e}", flush=True)
    recientes = set(meses[-2:])
    pendientes = [mes for mes in meses if mes in recientes or not os.path.exists(os.path.join(ORD_DIR, f"{mes}.jsonl.gz"))]
    if pendientes:
        tmp = os.path.join(V2, "_lic_todas.json.gz")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(cargar_lic(), fh, ensure_ascii=False, separators=(",", ":"))
        for mes in pendientes:
            zp = cc.descargar(mes)
            print("  órdenes", *procesar_mes((zp, tmp)), flush=True)
            anotar_fuente(mes)
            os.remove(zp)
        os.remove(tmp)
    return compras_publicar.main()


# ---------------------------------------------------------------- Main
def main():
    a = sys.argv[1:]
    if a and a[0] == "licitaciones":
        d = a[1]
        zips = sorted(os.path.join(d, z) for z in os.listdir(d) if z.startswith("lic-") and z.endswith(".zip"))
        with Pool(4) as p:
            for mes, n in p.imap_unordered(extraer_lic, zips):
                print(f"  licitaciones {mes}: {n:,}", flush=True)
    elif a and a[0] == "ordenes":
        d = a[1]
        meses = a[2:] or [re.search(r"oc-(\d{4}-\d{1,2})", z).group(1) for z in sorted(os.listdir(d)) if z.startswith("oc-") and z.endswith(".zip")]
        # Todas las licitaciones en un solo archivo temporal para que cada proceso lo lea una vez
        lic = cargar_lic()
        tmp = os.path.join(V2, "_lic_todas.json.gz")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(lic, fh, ensure_ascii=False, separators=(",", ":"))
        print(f"{len(lic):,} licitaciones municipales en caché", flush=True)
        with Pool(4) as p:
            for mes, info in p.imap_unordered(procesar_mes, [(os.path.join(d, f"oc-{m}.zip"), tmp) for m in meses]):
                print(f"  {mes}: {info['ordenes']:,} órdenes · tipos de cambio {info['tasas']}", flush=True)
        os.remove(tmp)
    elif a and a[0] == "publicar":
        import compras_publicar
        sys.exit(compras_publicar.main())
    elif a and a[0] == "actualizar":
        sys.exit(actualizar())
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
