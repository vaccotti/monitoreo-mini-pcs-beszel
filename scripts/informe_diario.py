#!/usr/bin/env python3
"""Informe diario de los sistemas de un hub Beszel.

Lee la coleccion PocketBase `systems` (https://beszel.dev/guide/rest-api).
En cada registro usa `status`, `updated` e `info`:

- info.cpu: CPU en porcentaje
- info.mp: RAM en porcentaje
- info.dp: disco raiz en porcentaje
- info.efs: porcentajes de otros discos
- info.sv: [servicios vistos, servicios en fallo]
- info.ls: unix de la ultima entrega del agente, si el hub lo guarda
- info.h: nombre de host que reporta el agente

Si no hay info.ls, la fecha de respaldo es `updated`. Ese campo tambien
cambia al editar el sistema en el hub.
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

EXIT_OK = 0
EXIT_ALERTAS = 1
EXIT_ERROR = 2

URL_TELEGRAM = "https://api.telegram.org/bot{token}/sendMessage"
AGENTE = "beszel-informe-diario"


class ErrorInforme(Exception):
    """Fallo de configuracion o del hub. El texto ya va en espanol."""


@dataclass
class Umbrales:
    disco: float = 85.0
    ram: float = 90.0
    minutos_sin_datos: int = 15


@dataclass
class Config:
    url: str
    email: str
    password: str
    umbrales: Umbrales
    hosts_file: str | None
    ping_timeout: int
    telegram_token: str | None
    telegram_chat: str | None
    ca_file: str | None


@dataclass
class EquipoLista:
    nombre: str
    direccion: str
    linea: int


@dataclass
class Resultado:
    titulo: str
    en_pausa: bool
    motivos: list[str]
    extra: str


UrlOpen = Callable[..., Any]
PingFn = Callable[[str], bool]


def cargar_env_file(ruta: str) -> None:
    """Carga KEY=VALOR. No pisa variables que ya existen en el entorno."""
    if not os.path.isfile(ruta):
        raise ErrorInforme(f"El archivo de entorno no existe: {ruta}")
    with open(ruta, encoding="utf-8") as archivo:
        for cruda in archivo:
            linea = cruda.strip()
            if not linea or linea.startswith("#"):
                continue
            if linea.startswith("export "):
                linea = linea[len("export ") :].strip()
            if "=" not in linea:
                continue
            clave, valor = linea.split("=", 1)
            clave = clave.strip()
            valor = valor.strip()
            if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "\"'":
                valor = valor[1:-1]
            if clave and clave not in os.environ:
                os.environ[clave] = valor


def _flotante(nombre: str, bruto: str, minimo: float, maximo: float) -> float:
    try:
        valor = float(bruto)
    except ValueError as exc:
        raise ErrorInforme(f"{nombre} tiene que ser un numero.") from exc
    if valor < minimo or valor > maximo:
        raise ErrorInforme(
            f"{nombre} tiene que estar entre {minimo:g} y {maximo:g}."
        )
    return valor


def _entero(nombre: str, bruto: str, minimo: int) -> int:
    try:
        valor = int(bruto)
    except ValueError as exc:
        raise ErrorInforme(f"{nombre} tiene que ser un entero.") from exc
    if valor < minimo:
        raise ErrorInforme(f"{nombre} tiene que ser {minimo} o mas.")
    return valor


def config_desde_entorno() -> Config:
    url = os.environ.get("BESZEL_URL", "").strip().rstrip("/")
    email = os.environ.get("BESZEL_EMAIL", "").strip()
    password = os.environ.get("BESZEL_PASSWORD", "")
    if not url or not email or not password:
        raise ErrorInforme("Falta BESZEL_URL, BESZEL_EMAIL o BESZEL_PASSWORD.")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ErrorInforme("BESZEL_URL tiene que empezar por http:// o https://.")

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if bool(token) != bool(chat):
        raise ErrorInforme(
            "Hay que definir TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID juntas, o ninguna."
        )

    ca_file = os.environ.get("BESZEL_CA_FILE", "").strip() or None
    if ca_file and not os.path.isfile(ca_file):
        raise ErrorInforme(f"No se encontró BESZEL_CA_FILE: {ca_file}")

    hosts = os.environ.get("BESZEL_HOSTS_FILE", "").strip() or None
    return Config(
        url=url,
        email=email,
        password=password,
        umbrales=Umbrales(
            disco=_flotante(
                "BESZEL_DISK_THRESHOLD",
                os.environ.get("BESZEL_DISK_THRESHOLD", "85"),
                0,
                100,
            ),
            ram=_flotante(
                "BESZEL_RAM_THRESHOLD",
                os.environ.get("BESZEL_RAM_THRESHOLD", "90"),
                0,
                100,
            ),
            minutos_sin_datos=_entero(
                "BESZEL_STALE_MINUTES",
                os.environ.get("BESZEL_STALE_MINUTES", "15"),
                1,
            ),
        ),
        hosts_file=hosts,
        ping_timeout=_entero(
            "BESZEL_PING_TIMEOUT",
            os.environ.get("BESZEL_PING_TIMEOUT", "2"),
            1,
        ),
        telegram_token=token or None,
        telegram_chat=chat or None,
        ca_file=ca_file,
    )


def info_de(sistema: dict[str, Any]) -> dict[str, Any]:
    info = sistema.get("info")
    if isinstance(info, str):
        try:
            info = json.loads(info)
        except json.JSONDecodeError:
            return {}
    if isinstance(info, dict):
        return info
    return {}


def _numero(valor: Any) -> float | None:
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    if isinstance(valor, str):
        try:
            return float(valor)
        except ValueError:
            return None
    return None


def parse_fecha(valor: str) -> datetime | None:
    texto = valor.strip()
    if not texto:
        return None
    if texto.endswith("Z"):
        texto = texto[:-1] + "+00:00"
    texto = texto.replace(" ", "T", 1)
    try:
        fecha = datetime.fromisoformat(texto)
    except ValueError:
        return None
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    return fecha.astimezone(timezone.utc)


def ultimo_dato(sistema: dict[str, Any], info: dict[str, Any]) -> datetime | None:
    marca = _numero(info.get("ls"))
    if marca is not None and marca > 0:
        if marca > 10_000_000_000:
            marca = marca / 1000.0
        return datetime.fromtimestamp(marca, tz=timezone.utc)
    updated = sistema.get("updated")
    if isinstance(updated, str):
        return parse_fecha(updated)
    return None


def _fmt_pct(valor: float) -> str:
    if abs(valor - round(valor)) < 0.05:
        return str(int(round(valor)))
    return f"{valor:.1f}"


def _fmt_hace(segundos: int) -> str:
    if segundos < 60:
        return "menos de 1 min"
    minutos = segundos // 60
    if minutos < 60:
        return f"{minutos} min"
    horas = minutos // 60
    if horas < 48:
        unidad = "hora" if horas == 1 else "horas"
        return f"{horas} {unidad}"
    dias = horas // 24
    unidad = "día" if dias == 1 else "días"
    return f"{dias} {unidad}"


def porcentaje_disco(info: dict[str, Any]) -> float | None:
    valores: list[float] = []
    raiz = _numero(info.get("dp"))
    if raiz is not None:
        valores.append(raiz)
    efs = info.get("efs")
    if isinstance(efs, dict):
        for bruto in efs.values():
            if isinstance(bruto, dict):
                for clave in ("dp", "percent", "usedPercent"):
                    if clave in bruto:
                        extra = _numero(bruto.get(clave))
                        if extra is not None:
                            valores.append(extra)
                        break
            else:
                extra = _numero(bruto)
                if extra is not None:
                    valores.append(extra)
    if not valores:
        return None
    return max(valores)


def servicios_en_fallo(info: dict[str, Any]) -> int | None:
    sv = info.get("sv")
    if not isinstance(sv, (list, tuple)) or len(sv) < 2:
        return None
    fallo = _numero(sv[1])
    if fallo is None:
        return None
    return int(fallo)


def texto_metricas(info: dict[str, Any]) -> str:
    partes: list[str] = []
    cpu = _numero(info.get("cpu"))
    ram = _numero(info.get("mp"))
    disco = porcentaje_disco(info)
    if cpu is not None:
        partes.append(f"CPU {_fmt_pct(cpu)}%")
    if ram is not None:
        partes.append(f"RAM {_fmt_pct(ram)}%")
    if disco is not None:
        partes.append(f"disco {_fmt_pct(disco)}%")
    return ", ".join(partes)


def texto_visto(cuando: datetime | None, ahora: datetime) -> str:
    if cuando is None:
        return "Sin fecha de último dato."
    segundos = int((ahora - cuando).total_seconds())
    if segundos < 0:
        segundos = 0
    return f"Visto hace {_fmt_hace(segundos)}."


def evaluar(
    sistema: dict[str, Any],
    umbrales: Umbrales,
    ahora: datetime,
    ping_ok: bool | None,
    direccion_ping: str | None,
) -> Resultado:
    info = info_de(sistema)
    nombre = str(sistema.get("name") or info.get("h") or sistema.get("host") or "sin nombre")
    host = str(sistema.get("host") or "").strip()
    titulo = f"{nombre} ({host})" if host and host != nombre else nombre
    estado = str(sistema.get("status") or "").strip().lower()
    cuando = ultimo_dato(sistema, info)
    visto = texto_visto(cuando, ahora)
    metricas = texto_metricas(info)

    if estado == "paused":
        extra = " ".join(parte for parte in (metricas, visto) if parte)
        return Resultado(titulo=titulo, en_pausa=True, motivos=[], extra=extra)

    motivos: list[str] = []
    fresco = True
    if estado == "pending":
        motivos.append("Aún no se ha conectado al hub (estado pending).")
        fresco = False
    elif estado == "down":
        motivos.append("Sin conexión (estado down).")
        fresco = False
    elif estado != "up":
        motivos.append(f"Estado desconocido ({estado or 'vacio'}).")
        fresco = False
    else:
        if cuando is None:
            motivos.append("Sin fecha de último dato.")
            fresco = False
        else:
            segundos = int((ahora - cuando).total_seconds())
            if segundos < 0:
                segundos = 0
            limite = umbrales.minutos_sin_datos * 60
            if segundos > limite:
                motivos.append(f"Sin datos recientes (hace {_fmt_hace(segundos)}).")
                fresco = False

    if ping_ok is False:
        destino = direccion_ping or host or nombre
        motivos.append(f"No responde al ping ({destino}).")

    if fresco:
        disco = porcentaje_disco(info)
        if disco is not None and disco > umbrales.disco:
            motivos.append(
                f"Disco {_fmt_pct(disco)}% (umbral {_fmt_pct(umbrales.disco)}%)."
            )
        ram = _numero(info.get("mp"))
        if ram is not None and ram > umbrales.ram:
            motivos.append(f"RAM {_fmt_pct(ram)}% (umbral {_fmt_pct(umbrales.ram)}%).")
        fallos = servicios_en_fallo(info)
        if fallos is not None and fallos > 0:
            if fallos == 1:
                motivos.append("1 servicio systemd en fallo.")
            else:
                motivos.append(f"{fallos} servicios systemd en fallo.")

    extras: list[str] = []
    if metricas:
        extras.append(metricas + ".")
    fallos = servicios_en_fallo(info)
    if fresco and fallos == 0:
        extras.append("Servicios systemd en orden.")
    extras.append(visto)
    return Resultado(
        titulo=titulo,
        en_pausa=False,
        motivos=motivos,
        extra=" ".join(extras),
    )


def coincide(sistema: dict[str, Any], equipo: EquipoLista) -> bool:
    info = info_de(sistema)
    candidatos = {
        str(sistema.get("name") or "").casefold(),
        str(sistema.get("host") or "").casefold(),
        str(info.get("h") or "").casefold(),
    }
    candidatos.discard("")
    return equipo.nombre.casefold() in candidatos or equipo.direccion.casefold() in candidatos


def leer_hosts(ruta: str) -> list[EquipoLista]:
    if not os.path.isfile(ruta):
        raise ErrorInforme(f"No se encontró el archivo de equipos: {ruta}")
    equipos: list[EquipoLista] = []
    with open(ruta, encoding="utf-8") as archivo:
        for numero, cruda in enumerate(archivo, start=1):
            linea = cruda.split("#", 1)[0].strip()
            if not linea:
                continue
            columnas = linea.split()
            if len(columnas) > 2:
                raise ErrorInforme(
                    f"Línea {numero} del archivo de equipos: se esperaban 1 o 2 columnas."
                )
            if len(columnas) == 1:
                equipos.append(EquipoLista(columnas[0], columnas[0], numero))
            else:
                equipos.append(EquipoLista(columnas[0], columnas[1], numero))
    return equipos


def formatear(
    sistemas: list[dict[str, Any]],
    umbrales: Umbrales,
    ahora: datetime,
    url: str,
    pings: dict[int, bool] | None = None,
    direcciones: dict[int, str] | None = None,
    sobrantes: list[tuple[EquipoLista, bool]] | None = None,
) -> tuple[str, int]:
    pings = pings or {}
    direcciones = direcciones or {}
    sobrantes = sobrantes or []
    ordenados = sorted(
        enumerate(sistemas),
        key=lambda par: str(par[1].get("name") or "").casefold(),
    )
    lineas = [
        "Informe Beszel",
        f"Fecha: {ahora.strftime('%Y-%m-%d %H:%M UTC')}",
        f"Hub: {url}",
        (
            "Umbrales: disco > "
            f"{_fmt_pct(umbrales.disco)}%, RAM > {_fmt_pct(umbrales.ram)}%, "
            f"sin datos desde hace más de {umbrales.minutos_sin_datos} min."
        ),
        "",
    ]
    alertas = 0
    pausa = 0
    if not sistemas and not sobrantes:
        lineas.append("No hay sistemas en el hub.")
        lineas.append("")
        lineas.append("Alertas: 0")
        lineas.append("Todo en orden.")
        return "\n".join(lineas), 0

    for indice, sistema in ordenados:
        resultado = evaluar(
            sistema,
            umbrales,
            ahora,
            pings.get(indice),
            direcciones.get(indice),
        )
        if resultado.en_pausa:
            pausa += 1
            lineas.append(
                f"{resultado.titulo}: en pausa. No entra en las alertas. {resultado.extra}".rstrip()
            )
            continue
        if resultado.motivos:
            alertas += 1
            detalle = " ".join(resultado.motivos)
            lineas.append(f"{resultado.titulo}: alerta. {detalle} {resultado.extra}".rstrip())
        else:
            lineas.append(f"{resultado.titulo}: en línea. {resultado.extra}".rstrip())

    for equipo, responde in sobrantes:
        alertas += 1
        ping = (
            "Responde al ping."
            if responde
            else f"No responde al ping ({equipo.direccion})."
        )
        lineas.append(
            f"{equipo.nombre} ({equipo.direccion}): alerta. "
            f"Está en la lista de equipos y no aparece en el hub. {ping}"
        )

    total = len(sistemas)
    resumen = f"Sistemas: {total}"
    if pausa:
        resumen += f" ({pausa} en pausa)"
    lineas.append("")
    lineas.append(resumen)
    lineas.append(f"Alertas: {alertas}")
    if alertas == 0:
        lineas.append("Todo en orden.")
    return "\n".join(lineas), alertas


def _leer_json(respuesta: Any) -> Any:
    try:
        crudo = respuesta.read()
    except Exception as exc:
        raise ErrorInforme("No se pudo leer la respuesta del hub.") from exc
    try:
        return json.loads(crudo.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErrorInforme("La respuesta del hub no es JSON válido.") from exc


def autenticar(config: Config, urlopen: UrlOpen) -> str:
    url = config.url + "/api/collections/users/auth-with-password"
    cuerpo = json.dumps({"identity": config.email, "password": config.password}).encode()
    peticion = urllib.request.Request(
        url,
        data=cuerpo,
        headers={"Content-Type": "application/json", "User-Agent": AGENTE},
        method="POST",
    )
    try:
        with urlopen(peticion, timeout=30) as respuesta:
            datos = _leer_json(respuesta)
    except urllib.error.HTTPError as exc:
        raise ErrorInforme(
            f"No se pudo entrar en el hub (HTTP {exc.code}). "
            "Revisa la URL, el correo y la contraseña."
        ) from exc
    except urllib.error.URLError as exc:
        raise ErrorInforme("No se pudo conectar con el hub.") from exc
    if not isinstance(datos, dict) or not datos.get("token"):
        raise ErrorInforme("La respuesta de acceso no incluye token.")
    return str(datos["token"])


def listar_sistemas(config: Config, token: str, urlopen: UrlOpen) -> list[dict[str, Any]]:
    sistemas: list[dict[str, Any]] = []
    pagina = 1
    while pagina <= 100:
        consulta = urllib.parse.urlencode(
            {
                "page": pagina,
                "perPage": 200,
                "sort": "name",
                "fields": "name,host,status,updated,info",
            }
        )
        url = f"{config.url}/api/collections/systems/records?{consulta}"
        peticion = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {token}", "User-Agent": AGENTE},
        )
        try:
            with urlopen(peticion, timeout=30) as respuesta:
                datos = _leer_json(respuesta)
        except urllib.error.HTTPError as exc:
            raise ErrorInforme(
                f"No se pudo leer la lista de sistemas (HTTP {exc.code})."
            ) from exc
        except urllib.error.URLError as exc:
            raise ErrorInforme("No se pudo conectar con el hub.") from exc
        if not isinstance(datos, dict) or not isinstance(datos.get("items"), list):
            raise ErrorInforme("La lista de sistemas no tiene el formato esperado.")
        sistemas.extend(item for item in datos["items"] if isinstance(item, dict))
        total = datos.get("totalPages") or 1
        try:
            total_paginas = int(total)
        except (TypeError, ValueError):
            total_paginas = 1
        if pagina >= total_paginas:
            break
        pagina += 1
    return sistemas


def ping_host(direccion: str, timeout: int) -> bool:
    if not direccion or any(caracter in direccion for caracter in " \t\n;|&$`'\"\\"):
        return False
    try:
        resultado = subprocess.run(
            ["ping", "-c", "1", "-W", str(timeout), direccion],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout + 2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return resultado.returncode == 0


def asociar_pings(
    sistemas: list[dict[str, Any]],
    equipos: list[EquipoLista],
    ping_fn: PingFn,
) -> tuple[dict[int, bool], dict[int, str], list[tuple[EquipoLista, bool]]]:
    libres = set(range(len(sistemas)))
    pings: dict[int, bool] = {}
    direcciones: dict[int, str] = {}
    sobrantes: list[tuple[EquipoLista, bool]] = []
    for equipo in equipos:
        encontrado = None
        for indice in libres:
            if coincide(sistemas[indice], equipo):
                encontrado = indice
                break
        if encontrado is None:
            sobrantes.append((equipo, ping_fn(equipo.direccion)))
            continue
        libres.remove(encontrado)
        direcciones[encontrado] = equipo.direccion
        pings[encontrado] = ping_fn(equipo.direccion)
    return pings, direcciones, sobrantes


def enviar_telegram(
    token: str,
    chat_id: str,
    texto: str,
    urlopen: UrlOpen,
    url: str | None = None,
) -> None:
    aviso = texto
    if len(aviso) > 3900:
        aviso = aviso[:3900] + "\n[mensaje recortado]"
    destino = url or URL_TELEGRAM.format(token=token)
    cuerpo = json.dumps({"chat_id": chat_id, "text": aviso}).encode()
    peticion = urllib.request.Request(
        destino,
        data=cuerpo,
        headers={"Content-Type": "application/json", "User-Agent": AGENTE},
        method="POST",
    )
    try:
        with urlopen(peticion, timeout=30) as respuesta:
            datos = _leer_json(respuesta)
    except Exception as exc:
        raise ErrorInforme("No se pudo enviar el resumen a Telegram.") from exc
    if not isinstance(datos, dict) or not datos.get("ok"):
        raise ErrorInforme("No se pudo enviar el resumen a Telegram.")


def ejecutar(
    config: Config,
    urlopen: UrlOpen,
    ping_fn: PingFn | None = None,
    ahora: datetime | None = None,
) -> tuple[int, str]:
    momento = ahora or datetime.now(timezone.utc)
    try:
        token = autenticar(config, urlopen)
        sistemas = listar_sistemas(config, token, urlopen)
        pings: dict[int, bool] = {}
        direcciones: dict[int, str] = {}
        sobrantes: list[tuple[EquipoLista, bool]] = []
        if config.hosts_file:
            equipos = leer_hosts(config.hosts_file)
            pinger = ping_fn or (lambda direccion: ping_host(direccion, config.ping_timeout))
            pings, direcciones, sobrantes = asociar_pings(sistemas, equipos, pinger)
        texto, alertas = formatear(
            sistemas,
            config.umbrales,
            momento,
            config.url,
            pings,
            direcciones,
            sobrantes,
        )
    except ErrorInforme as exc:
        return EXIT_ERROR, str(exc)

    if config.telegram_token and config.telegram_chat:
        try:
            enviar_telegram(config.telegram_token, config.telegram_chat, texto, urlopen)
        except ErrorInforme:
            texto += "\nNo se pudo enviar el resumen a Telegram."
            if alertas:
                return EXIT_ALERTAS, texto
            return EXIT_ERROR, texto
        texto += "\nResumen enviado a Telegram."
    if alertas:
        return EXIT_ALERTAS, texto
    return EXIT_OK, texto


def abrir_por_defecto(ca_file: str | None) -> UrlOpen:
    contexto = ssl.create_default_context(cafile=ca_file)

    def _abrir(peticion: urllib.request.Request, timeout: int = 30) -> Any:
        return urllib.request.urlopen(peticion, timeout=timeout, context=contexto)

    return _abrir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Informe diario de sistemas Beszel. Sale con 1 si hay alertas."
    )
    parser.add_argument(
        "--env-file",
        help="Archivo tipo .env. No pisa variables que ya estén en el entorno.",
    )
    args = parser.parse_args(argv)
    try:
        if args.env_file:
            cargar_env_file(args.env_file)
        config = config_desde_entorno()
    except ErrorInforme as exc:
        sys.stdout.write(str(exc) + "\n")
        return EXIT_ERROR
    codigo, texto = ejecutar(config, abrir_por_defecto(config.ca_file))
    sys.stdout.write(texto)
    if not texto.endswith("\n"):
        sys.stdout.write("\n")
    return codigo


if __name__ == "__main__":
    sys.exit(main())
