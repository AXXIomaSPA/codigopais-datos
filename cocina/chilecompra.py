"""
Cocina de datos de Código País · Compras públicas de los municipios (ChileCompra / Mercado Público).

Fuente: datos abiertos de la Dirección ChileCompra, órdenes de compra emitidas en www.mercadopublico.cl.
Descarga mensual sin clave: https://transparenciachc.blob.core.windows.net/oc-da/AAAA-M.zip
(un CSV en latin-1, separado por ";", con una fila por ÍTEM de cada orden).

IMPORTANTE:
  - Son ÓRDENES DE COMPRA: compromisos de compra, no pagos. Un contrato de varios años puede emitirse en una sola orden.
  - Se publica el monto NETO (sin IVA) en pesos, sumando el valor de cada ítem. No se usa el total del encabezado de
    la orden porque a veces viene mal digitado (ej.: un seguro de $472.739 con encabezado de $23.000 millones).
  - Los proveedores que son personas naturales (RUT bajo 50 millones) o empresas individuales registradas con un nombre de
    persona (sin "Ltda.", "S.A.", "SpA", "EIRL" u otra marca de empresa) se muestran como "Persona natural o empresa individual".
  - Cada compra se asigna a un tema vecinal con la tabla pública metodo/voz-vecinal/equivalencias.json
    (unidad compradora → palabras del nombre → categoría del producto → funcionamiento general → sin clasificar).
  - Las órdenes de $1.000 millones o más se listan para revisión editorial con su enlace oficial.

Uso:
  python cocina/chilecompra.py                    # procesa los últimos 12 meses completos (y rehace los 2 más recientes)
  python cocina/chilecompra.py --meses 2026-9     # solo esos meses
  python cocina/chilecompra.py --zip ruta.zip --mes 2026-9   # usa un zip ya descargado (pruebas)

Solo biblioteca estándar. Publica en salida/compras/ si pasan los controles.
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
import tempfile
import time
import unicodedata
import urllib.request
import zipfile
from datetime import date, datetime, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MESES_DIR = os.path.join(RAIZ, "datos", "compras", "meses")
SALIDA = os.path.join(RAIZ, "salida", "compras")
EQUIV = os.path.join(RAIZ, "metodo", "voz-vecinal", "equivalencias.json")
TEMAS_JSON = os.path.join(RAIZ, "metodo", "voz-vecinal", "temas.json")
INDICE_MUNI = os.path.join(RAIZ, "salida", "municipios", "indice.json")
URL = "https://transparenciachc.blob.core.windows.net/oc-da/{}.zip"
# Licitaciones: su nombre y descripción ayudan a clasificar las órdenes que solo dicen "ORDEN DE COMPRA DESDE 2699-23-LR25".
LIC_URL = "https://transparenciachc.blob.core.windows.net/lic-da/{}.zip"
LIC_DIR = os.path.join(RAIZ, "datos", "compras", "licitaciones")   # caché (no va al repositorio; en GitHub vive en actions/cache)
LIC_DESDE = (2023, 1)
UA = {"User-Agent": "CodigoPais-cocina/1.0 (+https://codigopais.cl)"}
UMBRAL_REVISION = 1_000_000_000
ESTADOS_FUERA = {"Cancelacion solicitada", "Cancelada", "Eliminada", "Guardada"}

csv.field_size_limit(10 ** 8)


# ---------- Utilidades ----------

def sin_tildes(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", (t or "").upper()) if unicodedata.category(c) != "Mn")


def norm(t: str) -> str:
    t = sin_tildes(t).replace("Ñ", "N")
    t = re.sub(r"[^A-Z0-9 ]+", " ", t)
    for a, b in ((r"\bSN\b", "SAN"), (r"\bSTA\b", "SANTA"), (r"\bSTO\b", "SANTO"), (r"\bPTO\b", "PUERTO"), (r"\bGRAL\b", "GENERAL")):
        t = re.sub(a, b, t)
    return " " + re.sub(r"\s+", " ", t).strip() + " "


def num(x: str) -> float:
    try:
        return float((x or "0").replace(",", "."))
    except ValueError:
        return 0.0


MARCAS_EMPRESA = re.compile(r"\b(LTDA|LIMITADA|S ?A|SPA|S ?P ?A|EIRL|E ?I ?R ?L|CIA|COMPANIA|SOCIEDAD|CORPORACION|FUNDACION|ASOCIACION|COOPERATIVA|"
                            r"UNIVERSIDAD|MUNICIPALIDAD|SERVICIO|SERVICIOS|INSTITUTO|HOSPITAL|CLINICA|BANCO|COMERCIAL|CONSTRUCTORA|CONSTRUCCIONES|"
                            r"INGENIERIA|INVERSIONES|EMPRESA|EMPRESAS|TRANSPORTES|DISTRIBUIDORA|IMPORTADORA|GRUPO|CENTRO|LABORATORIO|SEGUROS|ASESORIAS|"
                            r"INDUSTRIAL|AGRICOLA|COMUNICACIONES|CHILE|SOLUCIONES|TECNOLOGIA|SISTEMAS|PRODUCCIONES|EDITORIAL|ARQUITECTURA)\b")


def es_persona_natural(rut: str, nombre: str = "") -> bool:
    """Persona natural (RUT bajo 50 millones) o empresa individual registrada con un nombre de persona, sin marca de empresa."""
    cuerpo = re.sub(r"[^0-9]", "", (rut or "").split("-")[0])
    if cuerpo and int(cuerpo) < 50_000_000:
        return True
    n = re.sub(r"[^A-Z ]", " ", sin_tildes(nombre).replace("Ñ", "N"))
    n = re.sub(r"\b(E ?I ?R ?L|EMPRESA INDIVIDUAL DE RESPONSABILIDAD LIMITADA)\b", " ", n)   # las EIRL suelen llevar el nombre de su dueño
    palabras = n.split()
    if len(palabras) == 1:
        return palabras[0] in NOMBRES_PILA
    return 2 <= len(palabras) <= 5 and not MARCAS_EMPRESA.search(" ".join(palabras))


# Nombres de pila frecuentes en Chile: una empresa registrada solo con el nombre de su dueño se trata como persona.
NOMBRES_PILA = set("""ABIMAEL ADOLFO ADRIAN ADRIANA AGUSTIN AGUSTINA ALBERTO ALEJANDRA ALEJANDRO ALEXIS ALFONSO ALFREDO ALICIA ALONSO ALVARO AMANDA AMELIA ANA ANDREA ANDRES
ANGEL ANGELA ANGELICA ANTONELLA ANTONIA ANTONIO ARIEL ARMANDO ARTURO AURORA BARBARA BASTIAN BEATRIZ BELEN BENJAMIN BERNARDO BLANCA BORIS BRAULIO BRUNO CAMILA CAMILO
CARLA CARLOS CARMEN CAROLINA CATALINA CECILIA CESAR CLAUDIA CLAUDIO CONSTANZA CRISTIAN CRISTINA CRISTOBAL DANIEL DANIELA DARIO DAVID DIANA DIEGO DOMINGO EDUARDO ELENA
ELIANA ELISA EMILIA EMILIO ENRIQUE ERIKA ERNESTO ESTEBAN EUGENIO EVA FABIAN FELIPE FERNANDA FERNANDO FRANCISCA FRANCISCO GABRIEL GABRIELA GASTON GERARDO GERMAN GLORIA
GONZALO GUILLERMO GUSTAVO HECTOR HERNAN HUGO IGNACIO IGNACIA IRENE ISABEL IVAN JAIME JAVIER JAVIERA JESSICA JORGE JOSE JOSEFA JUAN JUANA JULIA JULIO KAREN KATHERINE
LAURA LEONARDO LEONOR LORENA LUCAS LUCIA LUIS LUISA MACARENA MANUEL MANUELA MARCELA MARCELO MARCO MARCOS MARGARITA MARIA MARIANA MARIO MARTA MARTIN MARTINA MATIAS
MAURICIO MAXIMILIANO MIGUEL MILENA MONICA NATALIA NELSON NIBALDO NICOLAS NICOLE NORMA OLGA OMAR ORLANDO OSCAR PABLO PAMELA PAOLA PATRICIA PATRICIO PAULA PAULINA PEDRO
RAFAEL RAMON RAQUEL RAUL RENATO RICARDO ROBERTO RODRIGO ROSA ROSALIA ROXANA RUBEN SABRINA SANDRA SANTIAGO SARA SEBASTIAN SERGIO SILVIA SOFIA SONIA SUSANA TAMARA TERESA
TOMAS VALENTINA VALERIA VERONICA VICENTE VICTOR VICTORIA VIVIANA WALDO XIMENA YASNA YOLANDA ABEL ABRAHAM ALAN ALDO ALEX ALEXANDER AMALIA ANAIS ANDRE ANIBAL ARNALDO BAYRON BRAYAN BRENDA BRIAN CARINA CLARA DAGOBERTO DANILO DAYANA DENISSE
EDGAR EDISON EDWIN EFRAIN ELIAS ELIZABETH ELSA ELVIS EMA ERIC ESTER FABIOLA FAUSTO FEDERICO FIDEL FLOR FRESIA GABINO GENARO GILBERTO GISELA GRACIELA HAROLDO
HELEN HILDA HORACIO IGOR INES INGRID ISAAC ISAIAS ISMAEL IVETTE JACQUELINE JANET JEANETTE JENNIFER JOAQUIN JOEL JOHANNA JONATHAN JORDAN JULIAN KEVIN LEANDRO
LEONEL LIDIA LILIANA LORETO LUZ MAGDALENA MARCIA MARGOT MARISOL MAURO MAX MELISSA MILED MIRIAM MOISES NANCY NATALY NOEMI OLIVIA ORIANA OSVALDO PRISCILA
REINALDO RENE RIGOBERTO ROBINSON RODOLFO ROLANDO ROMINA RONALD ROSIO ROCIO SAMUEL SAUL SEGUNDO SOLEDAD TANIA TEODORO URIEL VANESSA WALTER WILLIAM WILSON
JOCELYN JOSELYN YOSELIN CAROLA CAROL KARINA KARLA MARIELA YESENIA YANINA MARLENE MARLEN EVELYN EVELIN CINTHIA CYNTHIA NATALIE NADIA NAYADET JIMENA PIA
CONSUELO PILAR GINA GINETTE CATHERINE KATHERYN STEPHANIE ESTEFANIA YESICA LISSETTE LISETTE MARITZA MIRTA NELLY SILVANA VIVIAN YAZMIN YASMIN ZULEMA ROSARIO
AMPARO MERCEDES DOLORES ELBA NIDIA HERMINIA IRMA JUDITH BERTA DORIS EDITH ESTELA GLADYS GRISELDA LUCILA MAGALY MIRNA MYRIAM NORA OFELIA VILMA YOHANA DANAE
FRANCHESCA FRANCESCA GERALDINE JAEL JANINA JOHANA KATALINA KIMBERLY MAITE MAYTE MIREYA NICOL PAZ SCARLETT SCARLET TATIANA YAMILETH YARELA YANET YANETH
ALEXI ANGELO AQUILES BALTAZAR CHRISTIAN CRISTOFER CHRISTOPHER DARWIN DENIS DENNIS EDGARDO ELADIO ELISEO EMERSON ERWIN FRANCO FREDDY GERSON GIOVANNI HERIBERTO
HUMBERTO JAIRO JEAN JEFFERSON JOHN JOHNNY JONATAN JOSUE JUVENAL LUCIANO MARIANO MAXIMO MILTON NESTOR NORBERTO OCTAVIO PASCUAL RAIMUNDO ROMAN SALVADOR SIMON
ULISES VALENTIN WLADIMIR YERKO YONATHAN
YANINA YESENIA YOHANA ZOILA ALBA ARACELI CINTHIA DORIS EDITH ELBA EVELYN FRANCO GIOVANNI HEIDI IRIS JANINA KARINA LISETTE MARIBEL MIRTA NORA RUTH SILVANA""".split())

PERSONA = "Persona natural o empresa individual"


# ---------- Clasificación por tema (misma lógica que metodo/voz-vecinal/probar_equivalencias.py) ----------

EQ = json.load(open(EQUIV, encoding="utf-8"))
TEMAS = list(EQ["temas"])
NOMBRES_TEMA = {t["id"]: t["nombre"] for t in json.load(open(TEMAS_JSON, encoding="utf-8"))["temas"]}
NOMBRES_TEMA.update({"(funcionamiento general)": "Funcionamiento del municipio", "(sin clasificar)": "Sin clasificar"})


def _calza(rg, row, uni, nom):
    if "unidad" in rg and not any(sin_tildes(u) in uni for u in rg["unidad"]):
        return False
    if "excepto_unidad" in rg and any(sin_tildes(u) in uni for u in rg["excepto_unidad"]):
        return False
    if "n1" in rg:
        n1 = rg["n1"] if isinstance(rg["n1"], list) else [rg["n1"]]
        if row["RubroN1"].strip() not in n1:
            return False
    if "n2" in rg and row["RubroN2"].strip() not in rg["n2"]:
        return False
    if "n3" in rg and row["RubroN3"].strip() not in rg["n3"]:
        return False
    if "palabras" in rg and not any(sin_tildes(p) in nom for p in rg["palabras"]):
        return False
    return True


_COMUNAS_RE = None


def sin_comunas(t: str) -> str:
    global _COMUNAS_RE
    if _COMUNAS_RE is None:
        nombres = sorted({sin_tildes(n) for n in NOMBRE.values() if len(n) >= 5}, key=len, reverse=True)
        _COMUNAS_RE = re.compile(r"\b(" + "|".join(re.escape(n) for n in nombres) + r")\b")
    return _COMUNAS_RE.sub(" ", sin_tildes(t))


def clasificar(row, extra: str = "") -> str:
    """extra: texto adicional (descripción de la orden y de su licitación) para las órdenes que quedaron sin clasificar."""
    uni = " " + sin_tildes(row["UnidadCompra"]) + " "
    nom = " " + sin_tildes(row["Nombre"] + " " + row["NombreroductoGenerico"] + " " + extra) + " "
    for paso in ("unidad", "palabras", "categoria"):
        for t in TEMAS:
            for rg in EQ["temas"][t]["chilecompra"]["reglas"]:
                tipo = "unidad" if "unidad" in rg else "palabras" if "palabras" in rg else "categoria"
                if tipo == paso and _calza(rg, row, uni, nom):
                    return t
    if any(_calza(rg, row, uni, nom) for rg in EQ["funcionamiento_general"]):
        return "(funcionamiento general)"
    return "(sin clasificar)"


def tipo_compra(row) -> str:
    t, p = row["Tipo"].strip(), row["ProcedenciaOC"].strip().lower()
    if t == "AG":
        return "compra_agil"
    if t == "CM":
        return "convenio_marco"
    if t == "TD":
        return "trato_directo"
    if t == "SE" and "licitación pública" in p:
        return "licitacion_publica"
    if t == "SE" and "licitación privada" in p:
        return "licitacion_privada"
    return "otros"


NOMBRES_TIPO = {"licitacion_publica": "Licitación pública", "licitacion_privada": "Licitación privada", "compra_agil": "Compra ágil",
                "convenio_marco": "Convenio marco", "trato_directo": "Trato directo", "otros": "Otras"}


# ---------- Comunas: qué municipalidad o corporación corresponde a cada comuna ----------

COMUNAS = json.load(open(INDICE_MUNI, encoding="utf-8"))["comunas"]
POR_NOMBRE = sorted(((norm(c["nombre"]), c["codigo"]) for c in COMUNAS), key=lambda x: -len(x[0]))
NOMBRE = {c["codigo"]: c["nombre"] for c in COMUNAS}
POBLACION = {c["codigo"]: c["poblacion"] for c in COMUNAS}
_cache_org: dict = {}


# Nombres con que se registran algunos compradores y que no coinciden con el nombre oficial de la comuna.
ALIAS = {" COYHAIQUE ": "11101", " AYSEN ": "11201", " PAIHUANO ": "04105", " TIL TIL ": "13303", " MONTEPATRIA ": "04303",
         " TORRES DEL PAIN ": "12402", " CORP MUNICIPAL DE DESARROLLO SOCIAL DE A ": "02101"}


def comuna_de(organismo: str, ciudad: str):
    k = (organismo, ciudad)
    if k in _cache_org:
        return _cache_org[k]
    o = norm(organismo)
    cod = next((c for n, c in ALIAS.items() if n in o), None) or next((c for n, c in POR_NOMBRE if n in o), None)
    if not cod:
        ci = norm(ciudad)
        cod = next((c for n, c in POR_NOMBRE if n == ci), None)
    _cache_org[k] = cod
    return cod


# ---------- Un mes ----------

def descargar(mes: str, url: str = URL, prefijo: str = "oc") -> str:
    destino = os.path.join(tempfile.gettempdir(), f"{prefijo}-{mes}.zip")
    if os.path.exists(destino) and zipfile.is_zipfile(destino):
        return destino
    parcial = destino + ".parcial"
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url.format(mes), headers=UA), timeout=600) as r, open(parcial, "wb") as f:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
            if not zipfile.is_zipfile(parcial):
                raise RuntimeError("el archivo descargado no es un zip completo")
            os.replace(parcial, destino)
            return destino
        except Exception as e:  # noqa: BLE001
            print(f"  descarga {mes} falló ({e}); reintento", flush=True)
            time.sleep(10 * (i + 1))
    raise RuntimeError(f"No se pudo descargar {mes}")


def extraer_licitaciones(mes: str) -> dict:
    """Nombre y descripción (200 caracteres) de cada licitación municipal publicada ese mes."""
    zp = descargar(mes, LIC_URL, "lic")
    z = zipfile.ZipFile(zp)
    f = io.TextIOWrapper(z.open(z.infolist()[0]), encoding="latin-1", newline="")
    out = {}
    for row in csv.DictReader(f, delimiter=";"):
        cod = (row.get("CodigoExterno") or "").strip()
        if cod and cod not in out and (row.get("sector") or "").strip() == "Municipalidades":
            out[cod] = [(row.get("Nombre") or "").strip(), (row.get("Descripcion") or "").strip()[:200]]
    os.remove(zp)
    return out


def licitaciones(hasta: str) -> dict:
    """Junta las licitaciones municipales desde LIC_DESDE hasta el mes dado. Los 3 meses más recientes se vuelven a leer."""
    os.makedirs(LIC_DIR, exist_ok=True)
    a, m = LIC_DESDE
    ha, hm = (int(x) for x in hasta.split("-"))
    meses = []
    while (a, m) <= (ha, hm):
        meses.append(f"{a}-{m}")
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)
    todo: dict = {}
    for i, mes in enumerate(meses):
        ruta = os.path.join(LIC_DIR, f"{mes}.json.gz")
        if os.path.exists(ruta) and i < len(meses) - 3:
            todo.update(json.load(gzip.open(ruta, "rt", encoding="utf-8")))
            continue
        try:
            d = extraer_licitaciones(mes)
        except Exception as e:  # noqa: BLE001  (un mes que falta no detiene la cocina: esas órdenes quedan sin clasificar)
            print(f"  licitaciones {mes}: {e}", flush=True)
            continue
        with gzip.open(ruta, "wt", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False, separators=(",", ":"))
        print(f"  licitaciones {mes}: {len(d):,}", flush=True)
        todo.update(d)
    return todo


def procesar_mes(zip_path: str, mes: str, lic: dict | None = None) -> dict:
    z = zipfile.ZipFile(zip_path)
    f = io.TextIOWrapper(z.open(z.infolist()[0]), encoding="latin-1", newline="")
    ordenes: dict = {}
    tasas = collections.defaultdict(list)   # tipo de cambio de cada orden en moneda extranjera, para sacar la mediana del mes
    for row in csv.DictReader(f, delimiter=";"):
        if row["Estado"].strip() in ESTADOS_FUERA:
            continue
        cod = row["Codigo"]
        o = ordenes.get(cod)
        if o is None:
            total_oc, total_clp = num(row["MontoTotalOC"]), num(row["MontoTotalOC_PesosChilenos"])
            moneda = row["TipoMonedaOC"].strip()
            if moneda != "CLP" and total_oc > 0 and total_clp > 0:
                tasas[moneda].append(total_clp / total_oc)
            cambio = 1.0
            o = ordenes[cod] = {
                "sector": row["sector"].strip(), "org": row["OrganismoPublico"].strip(), "ciudad": row["CiudadUnidadCompra"].strip(),
                "region": row["RegionUnidadCompra"].strip(), "unidad": row["UnidadCompra"].strip(), "tipo": tipo_compra(row),
                "causal": row["ProcedenciaOC"].strip() if row["Tipo"].strip() == "TD" else "", "link": row["Link"].strip(),
                "nombre": re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+|\b\d{1,2}\.?\d{3}\.?\d{3}-?[\dkK]\b", "***", row["Nombre"].strip())[:160], "fecha": row["FechaEnvio"][:10],
                "rut_prov": row["RutSucursal"].strip(), "prov": row["NombreProveedor"].strip(),
                "moneda": moneda, "neto_oc": num(row["TotalNetoOC"]), "bruto_encabezado": total_clp, "items": 0.0, "temas": collections.Counter(),
                "ext": [], "u_ext": 0.0,
            }
        linea = num(row["totalLineaNeto"])
        if linea <= 0:
            continue
        tema = clasificar(row) if o["sector"] == "Municipalidades" else None
        if tema == "(sin clasificar)":
            # Texto extra, del más preciso al más amplio: nombre de la licitación, descripción de la orden, descripción de
            # la licitación. Los nombres de comuna no cuentan ("Calle Larga" no es una calle).
            ln, ld = (lic or {}).get(row["CodigoLicitacion"].strip(), ("", ""))
            for extra in (ln, row["EspecificacionComprador"], ld):
                if extra.strip():
                    tema = clasificar(row, sin_comunas(extra))
                    if tema != "(sin clasificar)":
                        break
        mi = row["monedaItem"].strip() or o["moneda"]
        # Orden en pesos con un producto marcado en UF o UTM a más de 100.000 la unidad (más de $4.000 millones cada uno):
        # es el número en pesos con la moneda mal marcada (Cerro Navia: un seguro de "1.515.784 UF"). Se lee como pesos.
        # Por debajo de ese precio la UF es creíble (Lo Barnechea: una obra de 25.887 UF).
        if mi in ("CLF", "UTM") and o["moneda"] == "CLP" and num(row["precioNeto"]) > 100_000:
            mi = "CLP"
            o["pesos_como_uf"] = True
        if mi == "CLP":
            o["items"] += linea
            if tema:
                o["temas"][tema] += linea
        else:
            o["ext"].append((mi, linea, tema))
            if mi in ("CLF", "UTM"):
                o["u_ext"] += linea

    # Moneda extranjera (UF, dólares, euros, UTM): se usa la mediana del mes, no la tasa de cada orden,
    # porque a veces viene mal convertida en la fuente (ej.: 13,77 UF informadas como $23.000 millones).
    mediana_tasa = {m: statistics.median(v) for m, v in tasas.items() if v}
    sin_cambio = 0
    for o in ordenes.values():
        o["neto_encabezado"] = o["neto_oc"] * (1.0 if o["moneda"] == "CLP" else mediana_tasa.get(o["moneda"], 0))
        for mi, linea, tema in o["ext"]:
            t = mediana_tasa.get(mi)
            if not t:
                sin_cambio += 1
                continue
            o["items"] += linea * t
            if tema:
                o["temas"][tema] += linea * t
        o["ext"] = None

    nac = collections.Counter()
    corregidas = []
    dudosas = []
    comunas: dict = {}
    sin_comuna = collections.Counter()
    nueva = lambda: {"monto": 0.0, "ordenes": 0, "temas": collections.Counter(), "tipos": collections.Counter(), "causales": collections.Counter(),
                     "prov": {}, "persona_natural": 0.0, "grandes": [], "dudosas": [], "organismos": collections.Counter()}
    for cod_oc, o in ordenes.items():
        m = o["items"]
        if m <= 0:
            continue
        # Se suma por producto: el encabezado a veces viene inflado (Lonquimay: $23.000 millones por un seguro de $472.739).
        enc = max(o["neto_encabezado"], o["bruto_encabezado"] / 1.19)
        if enc > 50_000_000 and enc > 3 * m:
            corregidas.append({"codigo": cod_oc, "encabezado": round(enc), "items": round(m), "organismo": o["org"], "link": o["link"]})
        if o.get("pesos_como_uf"):
            corregidas.append({"codigo": cod_oc, "moneda_corregida": True, "encabezado": round(enc), "items": round(m), "organismo": o["org"], "link": o["link"]})
        # Monto dudoso en la fuente: un millón de UF o UTM o más en una sola orden ($40.000 millones o más), con
        # encabezado y productos de acuerdo. Casi siempre son pesos escritos en el campo de UF (La Reina: un seguro
        # de 3.586.152 UF). Queda fuera de los totales y se muestra aparte, con su enlace, hasta revisarla.
        unidades = max(o["neto_oc"] if o["moneda"] in ("CLF", "UTM") else 0.0, o["u_ext"])
        if unidades >= 1_000_000 and m >= 10_000_000_000:
            persona = es_persona_natural(o["rut_prov"], o["prov"])
            d = {"codigo": cod_oc, "link": o["link"], "nombre": o["nombre"], "proveedor": PERSONA if persona else o["prov"], "organismo": o["org"],
                 "moneda": "UF" if o["moneda"] == "CLF" or (o["moneda"] == "CLP" and o["u_ext"]) else o["moneda"], "unidades": round(unidades),
                 "monto_convertido": round(m), "fecha": o["fecha"], "sector": o["sector"]}
            dudosas.append(d)
            cc = comuna_de(o["org"], o["ciudad"]) if o["sector"] == "Municipalidades" else None
            if cc:
                comunas.setdefault(cc, nueva())["dudosas"].append(d)
            continue
        nac[o["sector"] or "NA"] += m
        if o["sector"] != "Municipalidades":
            continue
        cc = comuna_de(o["org"], o["ciudad"])
        if not cc:
            sin_comuna[o["org"]] += m
            continue
        c = comunas.setdefault(cc, nueva())
        c["monto"] += m
        c["ordenes"] += 1
        c["temas"].update(o["temas"])
        c["tipos"][o["tipo"]] += m
        c["organismos"][o["org"]] += m
        if o["causal"]:
            c["causales"][o["causal"]] += m
        persona = es_persona_natural(o["rut_prov"], o["prov"])
        if persona:
            c["persona_natural"] += m
        clave = "persona_natural" if persona else re.sub(r"[^0-9Kk]", "", o["rut_prov"]) or o["prov"]
        p = c["prov"].setdefault(clave, {"nombre": PERSONA if persona else o["prov"], "monto": 0.0, "ordenes": 0})
        p["monto"] += m
        p["ordenes"] += 1
        if m >= 100_000_000:
            tema = o["temas"].most_common(1)[0][0] if o["temas"] else "(sin clasificar)"
            c["grandes"].append({"codigo": cod_oc, "link": o["link"], "nombre": o["nombre"], "proveedor": PERSONA if persona else o["prov"],
                                 "monto": round(m), "fecha": o["fecha"], "tipo": o["tipo"], "tema": tema, "unidad": o["unidad"][:80],
                                 "revisar": m >= UMBRAL_REVISION})
    for c in comunas.values():
        c["prov"] = sorted(c["prov"].values(), key=lambda p: -p["monto"])[:25]
        c["grandes"] = sorted(c["grandes"], key=lambda g: -g["monto"])[:25]
        for k in ("temas", "tipos", "causales", "organismos"):
            c[k] = dict(c[k])
    return {"mes": mes, "generado": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ordenes": len(ordenes),
            "tipos_de_cambio": {m: round(v, 2) for m, v in mediana_tasa.items()},
            "sin_tipo_de_cambio": sin_cambio, "nacional": {k: round(v) for k, v in nac.items()},
            "encabezados_corregidos": sorted(corregidas, key=lambda x: -x["encabezado"])[:50], "n_encabezados_corregidos": len(corregidas),
            "montos_dudosos": dudosas,
            "sin_comuna": {k: round(v) for k, v in sin_comuna.most_common(40)}, "comunas": comunas}


# ---------- Publicación (últimos 12 meses disponibles) ----------

def sumar(meses: list[dict]) -> dict:
    out: dict = {}
    for d in meses:
        for cc, c in d["comunas"].items():
            a = out.setdefault(cc, {"monto": 0.0, "ordenes": 0, "temas": collections.Counter(), "tipos": collections.Counter(), "causales": collections.Counter(),
                                    "prov": {}, "persona_natural": 0.0, "grandes": [], "dudosas": [], "serie": {}, "organismos": collections.Counter()})
            a["monto"] += c["monto"]
            a["ordenes"] += c["ordenes"]
            a["persona_natural"] += c["persona_natural"]
            for k in ("temas", "tipos", "causales", "organismos"):
                a[k].update(c[k])
            for p in c["prov"]:
                if p["nombre"] != PERSONA and es_persona_natural("", p["nombre"]):
                    a["persona_natural"] += p["monto"]
                    p = dict(p, nombre=PERSONA)
                q = a["prov"].setdefault(p["nombre"] if p["nombre"] == PERSONA else p["nombre"].upper(), {"nombre": p["nombre"], "monto": 0.0, "ordenes": 0})
                q["monto"] += p["monto"]
                q["ordenes"] += p["ordenes"]
            a["grandes"].extend(dict(g, proveedor=PERSONA) if es_persona_natural("", g["proveedor"]) else g for g in c["grandes"])
            a["dudosas"].extend(c.get("dudosas", []))
            a["serie"][d["mes"]] = round(c["monto"])
    return out


def pct(x, t):
    return round(100 * x / t, 1) if t else 0.0


def publicar(meses: list[dict]) -> dict:
    meses = sorted(meses, key=lambda d: tuple(int(x) for x in d["mes"].split("-")))
    periodo = [d["mes"] for d in meses]
    tot = sumar(meses)
    por_hab = {cc: c["monto"] / POBLACION[cc] for cc, c in tot.items() if POBLACION.get(cc)}
    tramos: dict = collections.defaultdict(list)
    tramo_de = {c["codigo"]: c["tramo"] for c in COMUNAS}
    for cc, v in por_hab.items():
        tramos[tramo_de[cc]].append(v)
    mediana = {t: statistics.median(v) for t, v in tramos.items() if v}
    fichas = {}
    indice = []
    for cc, c in sorted(tot.items()):
        m = c["monto"]
        temas = [{"id": k, "nombre": NOMBRES_TEMA.get(k, k), "monto": round(v), "pct": pct(v, m)} for k, v in sorted(c["temas"].items(), key=lambda x: -x[1])]
        tipos = [{"id": k, "nombre": NOMBRES_TIPO[k], "monto": round(v), "pct": pct(v, m)} for k, v in sorted(c["tipos"].items(), key=lambda x: -x[1])]
        ficha = {
            "codigo": cc, "nombre": NOMBRE[cc], "periodo": periodo, "unidad": "pesos, neto sin IVA",
            "monto": round(m), "ordenes": c["ordenes"], "por_habitante": round(por_hab.get(cc, 0)),
            "tramo": tramo_de.get(cc), "mediana_tramo": round(mediana.get(tramo_de.get(cc), 0)),
            "vs_mediana": round(por_hab.get(cc, 0) / mediana[tramo_de[cc]], 2) if mediana.get(tramo_de.get(cc)) else None,
            "temas": temas, "tipos": tipos,
            "trato_directo_causales": [{"causal": k, "monto": round(v)} for k, v in sorted(c["causales"].items(), key=lambda x: -x[1])[:6]],
            "persona_natural_pct": pct(c["persona_natural"], m),
            "proveedores": [{"nombre": p["nombre"], "monto": round(p["monto"]), "ordenes": p["ordenes"], "pct": pct(p["monto"], m)} for p in sorted(c["prov"].values(), key=lambda p: -p["monto"])[:10]],
            "ordenes_grandes": sorted(c["grandes"], key=lambda g: -g["monto"])[:20],
            "ordenes_dudosas": c["dudosas"],   # fuera de los totales: monto dudoso en la fuente   # 20: el sitio oculta las que esperan revisión editorial y muestra 10
            "serie": c["serie"], "compradores": [{"organismo": k, "monto": round(v)} for k, v in sorted(c["organismos"].items(), key=lambda x: -x[1])],
        }
        fichas[cc] = ficha
        top = temas[0] if temas and not temas[0]["id"].startswith("(") else next((t for t in temas if not t["id"].startswith("(")), None)
        indice.append({"codigo": cc, "nombre": NOMBRE[cc], "monto": round(m), "ordenes": c["ordenes"], "por_habitante": round(por_hab.get(cc, 0)),
                       "vs_mediana": ficha["vs_mediana"], "tema_principal": top["nombre"] if top else None,
                       "trato_directo_pct": pct(c["tipos"].get("trato_directo", 0), m), "compra_agil_pct": pct(c["tipos"].get("compra_agil", 0), m)})
    nacional = collections.Counter()
    for d in meses:
        nacional.update(d["nacional"])
    resumen = {"generado": datetime.now(timezone.utc).isoformat(timespec="seconds"), "periodo": periodo, "unidad": "pesos, neto sin IVA",
               "definicion": "Órdenes de compra emitidas en Mercado Público (compromisos, no pagos). Monto neto sin IVA, sumando el valor de cada ítem.",
               "fuente": {"organismo": "Dirección ChileCompra", "datos": "https://transparenciachc.blob.core.windows.net/oc-da/", "portal": "https://www.mercadopublico.cl"},
               "nacional_por_sector": {k: round(v) for k, v in nacional.most_common()}, "municipal_total": round(sum(c["monto"] for c in tot.values())),
               "comunas_con_compras": len(tot), "tramos_mediana": {k: round(v) for k, v in mediana.items()},
               "municipal_ordenes": sum(c["ordenes"] for c in tot.values()),
               "municipal_temas": [{"id": k, "nombre": NOMBRES_TEMA.get(k, k), "monto": round(v), "pct": pct(v, sum(t["monto"] for t in tot.values()))}
                                   for k, v in sum((c["temas"] for c in tot.values()), collections.Counter()).most_common()],
               "municipal_tipos": [{"id": k, "nombre": NOMBRES_TIPO[k], "monto": round(v), "pct": pct(v, sum(t["monto"] for t in tot.values()))}
                                   for k, v in sum((c["tipos"] for c in tot.values()), collections.Counter()).most_common()]}
    revisar = [dict(g, comuna=NOMBRE[cc]) for cc, c in tot.items() for g in c["grandes"] if g["revisar"]]
    control = {"generado": resumen["generado"], "periodo": periodo,
               "encabezados_corregidos": sum(d["n_encabezados_corregidos"] for d in meses),
               "ejemplos_encabezados": [e for d in meses for e in d["encabezados_corregidos"]][:20],
               "ordenes_sin_tipo_de_cambio": sum(d["sin_tipo_de_cambio"] for d in meses),
               "organismos_sin_comuna": dict(sum((collections.Counter(d["sin_comuna"]) for d in meses), collections.Counter()).most_common(40)),
               "ordenes_para_revision": sorted(revisar, key=lambda g: -g["monto"])[:60],
               "montos_dudosos": sorted([x for d in meses for x in d.get("montos_dudosos", [])], key=lambda x: -x["monto_convertido"])}
    resumen["montos_dudosos"] = {"ordenes": len(control["montos_dudosos"]), "municipales": sum(1 for x in control["montos_dudosos"] if x["sector"] == "Municipalidades")}
    sin_c = sum(control["organismos_sin_comuna"].values())
    errores = []
    if len(tot) < 330:
        errores.append(f"solo {len(tot)} comunas con compras (se esperan 330 o más)")
    if sin_c > 0.03 * (resumen["municipal_total"] + sin_c):
        errores.append(f"compras municipales sin comuna: {pct(sin_c, resumen['municipal_total'] + sin_c)} %")
    for d in meses:
        t = sum(d["nacional"].values())
        if not (3e11 <= t <= 4e12):
            errores.append(f"total del mes {d['mes']} fuera de rango: {t:,.0f}")
    control["ok"] = not errores
    control["errores"] = errores
    os.makedirs(os.path.join(SALIDA, "comunas"), exist_ok=True)
    if errores:
        with open(os.path.join(SALIDA, "control.json"), "w", encoding="utf-8") as fh:
            json.dump(control, fh, ensure_ascii=False, indent=1)
        return control
    for cc, ficha in fichas.items():
        with open(os.path.join(SALIDA, "comunas", f"{cc}.json"), "w", encoding="utf-8") as fh:
            json.dump(ficha, fh, ensure_ascii=False, separators=(",", ":"))
    for nombre, obj in (("indice.json", {"generado": resumen["generado"], "periodo": periodo, "comunas": indice}), ("resumen.json", resumen), ("control.json", control)):
        with open(os.path.join(SALIDA, nombre), "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1 if nombre != "indice.json" else None, separators=None if nombre != "indice.json" else (",", ":"))
    return control


def ultimos_meses(n: int = 12) -> list[str]:
    hoy = date.today()
    a, m = hoy.year, hoy.month - 1
    out = []
    for _ in range(n):
        if m == 0:
            a, m = a - 1, 12
        out.append(f"{a}-{m}")
        m -= 1
    return out


def main():
    args = sys.argv[1:]
    os.makedirs(MESES_DIR, exist_ok=True)
    if "--zip" in args:
        mes = args[args.index("--mes") + 1]
        datos = [procesar_mes(args[args.index("--zip") + 1], mes)]
        json.dump(datos[0], open(os.path.join(MESES_DIR, f"{mes}.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    else:
        meses = args[args.index("--meses") + 1:] if "--meses" in args else ultimos_meses(12)
        recientes = set() if "--solo-publicar" in args else set(ultimos_meses(2))
        datos = []
        lic = None
        for mes in meses:
            ruta = os.path.join(MESES_DIR, f"{mes}.json")
            if os.path.exists(ruta) and mes not in recientes:
                datos.append(json.load(open(ruta, encoding="utf-8")))
                continue
            if lic is None:
                print("Licitaciones municipales…", flush=True)
                lic = licitaciones(max(meses, key=lambda x: tuple(int(n) for n in x.split("-"))))
                print(f"  {len(lic):,} licitaciones", flush=True)
            print(f"Procesando {mes}…", flush=True)
            t0 = time.time()
            zp = descargar(mes)
            d = procesar_mes(zp, mes, lic)
            os.remove(zp)
            json.dump(d, open(ruta, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
            print(f"  {d['ordenes']:,} órdenes en {time.time() - t0:.0f} s", flush=True)
            datos.append(d)
    control = publicar(datos)
    print(json.dumps({k: control[k] for k in ("ok", "errores", "encabezados_corregidos", "ordenes_sin_tipo_de_cambio")}, ensure_ascii=False))
    print("Organismos sin comuna:", list(control["organismos_sin_comuna"].items())[:10])
    sys.exit(0 if control["ok"] else 1)


if __name__ == "__main__":
    main()
