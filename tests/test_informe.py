"""Pruebas del informe contra una API de hub falsa y contra la logica de umbrales."""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import informe_diario as informe  # noqa: E402

AHORA = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "respuesta_sistemas.json"
EMAIL = "informe@example.com"
PASSWORD = "contrasena-de-prueba"


def _marcar(item: dict, segundos: int) -> None:
    momento = AHORA - timedelta(seconds=segundos)
    item["updated"] = momento.strftime("%Y-%m-%d %H:%M:%S.000Z")
    info = item.setdefault("info", {})
    info["ls"] = int(momento.timestamp())


class HubFalso(BaseHTTPRequestHandler):
    """Responde como el API de PocketBase del hub, sin red externa."""

    def log_message(self, fmt: str, *args) -> None:
        return

    def _json(self, codigo: int, datos: dict) -> None:
        cuerpo = json.dumps(datos).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_POST(self) -> None:
        longitud = int(self.headers.get("Content-Length", "0"))
        cuerpo = self.rfile.read(longitud)
        self.server.peticiones.append(("POST", self.path, cuerpo))
        if self.path != "/api/collections/users/auth-with-password":
            self._json(404, {"message": "no"})
            return
        datos = json.loads(cuerpo.decode())
        if datos.get("identity") != EMAIL or datos.get("password") != PASSWORD:
            self._json(400, {"message": "Failed to authenticate."})
            return
        self._json(200, {"token": "token-de-prueba"})

    def do_GET(self) -> None:
        self.server.peticiones.append(("GET", self.path, b""))
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/collections/systems/records":
            self._json(404, {"message": "no"})
            return
        qs = urllib.parse.parse_qs(parsed.query)
        pagina = int((qs.get("page") or ["1"])[0])
        payload = self.server.paginas.get(pagina)
        if payload is None:
            self._json(404, {"message": "no"})
            return
        self._json(200, payload)


class Servidor(threading.Thread):
    def __init__(self, paginas: dict[int, dict]) -> None:
        super().__init__(daemon=True)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), HubFalso)
        self.httpd.paginas = paginas
        self.httpd.peticiones = []

    @property
    def url(self) -> str:
        host, puerto = self.httpd.server_address
        return f"http://{host}:{puerto}"

    def run(self) -> None:
        self.httpd.serve_forever()

    def cerrar(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _sistema(
    name: str = "minipc-01",
    status: str = "up",
    host: str = "192.0.2.11",
    segundos: int = 30,
    **info,
) -> dict:
    cuando = AHORA - timedelta(seconds=segundos)
    datos = {
        "h": name,
        "cpu": 10,
        "mp": 40,
        "dp": 50,
        "sv": [3, 0],
        "ls": int(cuando.timestamp()),
    }
    datos.update(info)
    return {
        "name": name,
        "host": host,
        "status": status,
        "updated": cuando.strftime("%Y-%m-%d %H:%M:%S.000Z"),
        "info": datos,
    }


def _config(**cambios) -> informe.Config:
    base = dict(
        url="http://192.0.2.10:8090",
        email=EMAIL,
        password=PASSWORD,
        umbrales=informe.Umbrales(),
        hosts_file=None,
        ping_timeout=2,
        telegram_token=None,
        telegram_chat=None,
        ca_file=None,
    )
    base.update(cambios)
    return informe.Config(**base)


class LogicaUmbrales(unittest.TestCase):
    def _texto(self, sistemas, **kwargs):
        texto, alertas = informe.formatear(
            sistemas,
            informe.Umbrales(),
            AHORA,
            "http://192.0.2.10:8090",
            **kwargs,
        )
        return texto, alertas

    def test_equipo_sano_no_alerta(self) -> None:
        texto, alertas = self._texto([_sistema()])
        self.assertEqual(alertas, 0)
        self.assertIn("minipc-01 (192.0.2.11): en línea.", texto)
        self.assertIn("Todo en orden.", texto)
        self.assertIn("Servicios systemd en orden.", texto)

    def test_disco_en_el_umbral_no_alerta_y_por_encima_si(self) -> None:
        _, exacto = self._texto([_sistema(dp=85)])
        _, encima = self._texto([_sistema(dp=85.1)])
        self.assertEqual(exacto, 0)
        self.assertEqual(encima, 1)

    def test_ram_en_el_umbral_no_alerta_y_por_encima_si(self) -> None:
        _, exacto = self._texto([_sistema(mp=90)])
        texto, encima = self._texto([_sistema(mp=90.1)])
        self.assertEqual(exacto, 0)
        self.assertEqual(encima, 1)
        self.assertIn("RAM 90.1% (umbral 90%).", texto)

    def test_disco_extra_en_efs(self) -> None:
        texto, alertas = self._texto([_sistema(dp=10, efs={"datos": 91, "raiz": {"dp": 12}})])
        self.assertEqual(alertas, 1)
        self.assertIn("Disco 91%", texto)

    def test_servicios_en_fallo(self) -> None:
        uno, n1 = self._texto([_sistema(sv=[4, 1])])
        varios, n2 = self._texto([_sistema(sv=[4, 2])])
        self.assertEqual(n1, 1)
        self.assertIn("1 servicio systemd en fallo.", uno)
        self.assertEqual(n2, 1)
        self.assertIn("2 servicios systemd en fallo.", varios)

    def test_sin_campo_sv_no_inventa_fallos(self) -> None:
        item = _sistema()
        del item["info"]["sv"]
        _, alertas = self._texto([item])
        self.assertEqual(alertas, 0)

    def test_down_no_repite_disco_viejo(self) -> None:
        texto, alertas = self._texto([_sistema(status="down", segundos=7200, dp=99, mp=99)])
        self.assertEqual(alertas, 1)
        self.assertIn("Sin conexión (estado down).", texto)
        self.assertNotIn("Disco 99% (umbral", texto)
        self.assertNotIn("RAM 99% (umbral", texto)

    def test_pending(self) -> None:
        texto, alertas = self._texto([_sistema(status="pending")])
        self.assertEqual(alertas, 1)
        self.assertIn("estado pending", texto)

    def test_pausa_no_alerta(self) -> None:
        texto, alertas = self._texto([_sistema(status="paused", mp=99)])
        self.assertEqual(alertas, 0)
        self.assertIn("en pausa", texto)
        self.assertIn("1 en pausa", texto)

    def test_quince_minutos_justos_sigue_fresco(self) -> None:
        _, justo = self._texto([_sistema(segundos=15 * 60)])
        texto, tarde = self._texto([_sistema(segundos=15 * 60 + 1, dp=99)])
        self.assertEqual(justo, 0)
        self.assertEqual(tarde, 1)
        self.assertIn("Sin datos recientes", texto)
        self.assertNotIn("Disco 99%", texto)

    def test_ls_manda_sobre_updated(self) -> None:
        fresco = _sistema(segundos=30)
        fresco["updated"] = "2020-01-01 00:00:00.000Z"
        _, alertas = self._texto([fresco])
        self.assertEqual(alertas, 0)

        viejo = _sistema(segundos=30)
        viejo["info"]["ls"] = int((AHORA - timedelta(hours=3)).timestamp())
        texto, alertas = self._texto([viejo])
        self.assertEqual(alertas, 1)
        self.assertIn("Sin datos recientes", texto)

    def test_ls_en_milisegundos_e_info_en_texto(self) -> None:
        item = _sistema(segundos=30)
        item["info"]["ls"] = int(item["info"]["ls"]) * 1000
        item["info"] = json.dumps(item["info"])
        _, alertas = self._texto([item])
        self.assertEqual(alertas, 0)

    def test_ping_y_equipo_fuera_del_hub(self) -> None:
        texto, alertas = self._texto(
            [_sistema()],
            pings={0: False},
            direcciones={0: "192.0.2.11"},
            sobrantes=[(informe.EquipoLista("minipc-09", "192.0.2.19", 9), False)],
        )
        self.assertEqual(alertas, 2)
        self.assertIn("No responde al ping (192.0.2.11).", texto)
        self.assertIn("no aparece en el hub", texto)

    def test_hub_vacio(self) -> None:
        texto, alertas = self._texto([])
        self.assertEqual(alertas, 0)
        self.assertIn("No hay sistemas en el hub.", texto)


class ApiFalsa(unittest.TestCase):
    def test_fixture_contra_servidor(self) -> None:
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        por_nombre = {item["name"]: item for item in payload["items"]}
        _marcar(por_nombre["minipc-01"], 20)
        _marcar(por_nombre["minipc-02"], 20)
        _marcar(por_nombre["minipc-03"], 7200)
        por_nombre["minipc-03"]["info"].pop("ls", None)
        _marcar(por_nombre["minipc-04"], 20)
        servidor = Servidor({1: payload})
        servidor.start()
        try:
            config = _config(url=servidor.url)
            codigo, texto = informe.ejecutar(config, informe.abrir_por_defecto(None), ahora=AHORA)
        finally:
            servidor.cerrar()

        self.assertEqual(codigo, informe.EXIT_ALERTAS)
        self.assertIn("minipc-01 (192.0.2.11): en línea.", texto)
        self.assertIn("Disco 91%", texto)
        self.assertIn("Sin conexión (estado down).", texto)
        self.assertIn("RAM 95%", texto)
        self.assertIn("2 servicios systemd en fallo.", texto)
        self.assertNotIn(PASSWORD, texto)
        self.assertIn("Alertas: 3", texto)

        gets = [path for metodo, path, _ in servidor.httpd.peticiones if metodo == "GET"]
        self.assertTrue(gets)
        consulta = urllib.parse.parse_qs(urllib.parse.urlparse(gets[0]).query)
        self.assertEqual(consulta["fields"], ["name,host,status,updated,info"])
        posts = [cuerpo for metodo, _, cuerpo in servidor.httpd.peticiones if metodo == "POST"]
        self.assertIn(EMAIL.encode(), posts[0])

    def test_paginacion(self) -> None:
        pagina1 = {
            "page": 1,
            "perPage": 200,
            "totalItems": 2,
            "totalPages": 2,
            "items": [_sistema(name="minipc-01")],
        }
        pagina2 = {
            "page": 2,
            "perPage": 200,
            "totalItems": 2,
            "totalPages": 2,
            "items": [_sistema(name="minipc-02", host="192.0.2.12", dp=96)],
        }
        servidor = Servidor({1: pagina1, 2: pagina2})
        servidor.start()
        try:
            codigo, texto = informe.ejecutar(
                _config(url=servidor.url),
                informe.abrir_por_defecto(None),
                ahora=AHORA,
            )
        finally:
            servidor.cerrar()
        self.assertEqual(codigo, informe.EXIT_ALERTAS)
        self.assertIn("minipc-01", texto)
        self.assertIn("minipc-02", texto)
        self.assertIn("Disco 96%", texto)

    def test_auth_fallida_no_filtra_la_contrasena(self) -> None:
        servidor = Servidor({1: {"items": [], "totalPages": 1}})
        servidor.start()
        try:
            codigo, texto = informe.ejecutar(
                _config(url=servidor.url, password="otra-contrasena"),
                informe.abrir_por_defecto(None),
                ahora=AHORA,
            )
        finally:
            servidor.cerrar()
        self.assertEqual(codigo, informe.EXIT_ERROR)
        self.assertIn("HTTP 400", texto)
        self.assertNotIn("otra-contrasena", texto)

    def test_telegram_y_fallo_sin_token_en_el_texto(self) -> None:
        sistemas = {
            "page": 1,
            "perPage": 200,
            "totalItems": 1,
            "totalPages": 1,
            "items": [_sistema()],
        }
        vistos: list[str] = []

        def urlopen(peticion, timeout=30):
            vistos.append(peticion.full_url)
            if "api.telegram.org" in peticion.full_url:
                raise urllib.error.HTTPError(
                    peticion.full_url,
                    401,
                    "no",
                    hdrs=None,
                    fp=io.BytesIO(b"{}"),
                )
            return urllib.request.urlopen(peticion, timeout=timeout)

        servidor = Servidor({1: sistemas})
        servidor.start()
        try:
            codigo, texto = informe.ejecutar(
                _config(
                    url=servidor.url,
                    telegram_token="token-de-prueba",
                    telegram_chat="1000",
                ),
                urlopen,
                ahora=AHORA,
            )
        finally:
            servidor.cerrar()
        self.assertEqual(codigo, informe.EXIT_ERROR)
        self.assertIn("Todo en orden.", texto)
        self.assertIn("No se pudo enviar el resumen a Telegram.", texto)
        self.assertNotIn("token-de-prueba", texto)
        self.assertTrue(any("api.telegram.org" in url for url in vistos))

    def test_telegram_ok_con_alerta(self) -> None:
        enviados: list[dict] = []

        class Respuesta:
            def __init__(self, datos: dict) -> None:
                self._datos = json.dumps(datos).encode()

            def read(self) -> bytes:
                return self._datos

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(peticion, timeout=30):
            if "auth-with-password" in peticion.full_url:
                cuerpo = json.loads(peticion.data.decode())
                self.assertEqual(cuerpo["identity"], EMAIL)
                self.assertNotIn("email", cuerpo)
                return Respuesta({"token": "token-de-prueba"})
            if "systems/records" in peticion.full_url:
                auth = peticion.get_header("Authorization")
                self.assertEqual(auth, "Bearer token-de-prueba")
                return Respuesta(
                    {
                        "page": 1,
                        "perPage": 200,
                        "totalItems": 1,
                        "totalPages": 1,
                        "items": [_sistema(mp=97)],
                    }
                )
            enviados.append(json.loads(peticion.data.decode()))
            return Respuesta({"ok": True})

        codigo, texto = informe.ejecutar(
            _config(telegram_token="token-de-prueba", telegram_chat="1000"),
            urlopen,
            ahora=AHORA,
        )
        self.assertEqual(codigo, informe.EXIT_ALERTAS)
        self.assertIn("RAM 97%", texto)
        self.assertIn("Resumen enviado a Telegram.", texto)
        self.assertEqual(enviados[0]["chat_id"], "1000")
        self.assertIn("RAM 97%", enviados[0]["text"])


class Entorno(unittest.TestCase):
    def test_env_file_no_pisa_el_entorno(self) -> None:
        ruta = Path(self.id().replace(".", "_") + ".env")
        ruta.write_text(
            "\n".join(
                [
                    "# comentario",
                    "export BESZEL_URL=http://198.51.100.10:8090",
                    "BESZEL_EMAIL=informe@example.com",
                    "BESZEL_PASSWORD='cambia-esto'",
                    "BESZEL_DISK_THRESHOLD=80",
                    "BESZEL_URL=http://198.51.100.20:8090",
                ]
            ),
            encoding="utf-8",
        )
        self.addCleanup(ruta.unlink, missing_ok=True)
        claves = [
            "BESZEL_URL",
            "BESZEL_EMAIL",
            "BESZEL_PASSWORD",
            "BESZEL_DISK_THRESHOLD",
            "BESZEL_RAM_THRESHOLD",
            "BESZEL_STALE_MINUTES",
            "BESZEL_HOSTS_FILE",
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "BESZEL_CA_FILE",
            "BESZEL_PING_TIMEOUT",
        ]
        limpio = {k: v for k, v in os.environ.items() if k not in claves}
        limpio["BESZEL_URL"] = "http://192.0.2.10:8090"
        with patch.dict(os.environ, limpio, clear=True):
            informe.cargar_env_file(str(ruta))
            config = informe.config_desde_entorno()
        self.assertEqual(config.url, "http://192.0.2.10:8090")
        self.assertEqual(config.email, EMAIL)
        self.assertEqual(config.password, "cambia-esto")
        self.assertEqual(config.umbrales.disco, 80)

    def test_hosts_y_main(self) -> None:
        reciente = _sistema()
        ahora_real = datetime.now(timezone.utc)
        reciente["info"]["ls"] = int(ahora_real.timestamp())
        reciente["updated"] = ahora_real.strftime("%Y-%m-%d %H:%M:%S.000Z")
        payload = {
            "page": 1,
            "perPage": 200,
            "totalItems": 1,
            "totalPages": 1,
            "items": [reciente],
        }
        servidor = Servidor({1: payload})
        servidor.start()
        hosts = Path("hosts-prueba.txt")
        hosts.write_text("minipc-01 192.0.2.11\n# comentario\n", encoding="utf-8")
        self.addCleanup(hosts.unlink, missing_ok=True)
        claves = [
            "BESZEL_URL",
            "BESZEL_EMAIL",
            "BESZEL_PASSWORD",
            "BESZEL_HOSTS_FILE",
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "BESZEL_DISK_THRESHOLD",
            "BESZEL_RAM_THRESHOLD",
            "BESZEL_STALE_MINUTES",
        ]
        limpio = {k: v for k, v in os.environ.items() if k not in claves}
        limpio.update(
            {
                "BESZEL_URL": servidor.url,
                "BESZEL_EMAIL": EMAIL,
                "BESZEL_PASSWORD": PASSWORD,
                "BESZEL_HOSTS_FILE": str(hosts),
            }
        )
        try:
            with patch.dict(os.environ, limpio, clear=True):
                with patch.object(informe, "ping_host", return_value=True):
                    salida = io.StringIO()
                    with patch("sys.stdout", salida):
                        codigo = informe.main([])
        finally:
            servidor.cerrar()
        self.assertEqual(codigo, 0)
        self.assertIn("en línea", salida.getvalue())
        self.assertNotIn(PASSWORD, salida.getvalue())


if __name__ == "__main__":
    unittest.main()
