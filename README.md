# Monitoreo de mini PCs con Beszel

Guía y archivos de ejemplo para vigilar varios mini PCs Linux (y, si quieres, un PC Windows) en la red de casa con [Beszel](https://beszel.dev).

Un hub recoge los datos. Cada equipo corre un agente. Un informe diario lee la API del hub y avisa si algo se sale de lo normal.

Los ejemplos usan direcciones de documentación ([RFC 5737](https://www.rfc-editor.org/rfc/rfc5737), `192.0.2.x` y `198.51.100.x`), nombres como `minipc-01` y correos `@example.com`. Copia los ejemplos a archivos locales y pon ahí tus datos. Esos archivos locales están en `.gitignore`.

## Qué es Beszel

Beszel es un monitor ligero: un **hub** con interfaz web y un **agente** pequeño en cada máquina. El hub guarda CPU, RAM, disco, contenedores y, con el agente en systemd, el estado de los servicios. Los avisos salen por correo o por [Shoutrrr](https://beszel.dev/guide/notifications) (Telegram y otros).

El hub está hecho sobre PocketBase. La misma base sirve la web y el API que usa el informe de este repositorio. La forma de los datos puede cambiar en versiones menores; Beszel lo avisa en la [guía del API](https://beszel.dev/guide/rest-api).

Documentación usada al escribir esta guía:

- [Primeros pasos](https://beszel.dev/guide/getting-started)
- [Instalar el hub](https://beszel.dev/guide/hub-installation)
- [Instalar el agente](https://beszel.dev/guide/agent-installation)
- [Variables de entorno](https://beszel.dev/guide/environment-variables)
- [Seguridad](https://beszel.dev/guide/security)
- [Servicios systemd](https://beszel.dev/guide/systemd)
- [Avisos](https://beszel.dev/guide/notifications) y [Telegram](https://beszel.dev/guide/notifications/telegram)
- [Problemas frecuentes](https://beszel.dev/guide/common-issues)

## Arquitectura

```mermaid
flowchart LR
  subgraph casa [LAN de casa]
    hub["Hub Beszel :8090"]
    m1["minipc-01 agente"]
    m2["minipc-02 agente"]
    mn["minipc-07 agente"]
    win["PC Windows agente opcional"]
  end
  navegador[Navegador]
  informe[Informe diario]
  aviso[Correo o Telegram]

  m1 -->|WebSocket saliente o SSH 45876| hub
  m2 --> hub
  mn --> hub
  win --> hub
  navegador -->|solo desde la LAN| hub
  informe -->|API PocketBase| hub
  hub --> aviso
```

Hay dos formas de unir hub y agente. Conviene la primera en casa:

1. **WebSocket.** El agente abre la conexión hacia el hub (`HUB_URL` + `TOKEN` + `KEY`). El mini PC solo necesita salir a la red. El puerto `45876` puede quedar cerrado.
2. **SSH.** El hub entra al agente por el puerto `45876` (variable `LISTEN`, por defecto `45876`). Hace falta que el hub llegue a ese puerto. La clave del agente solo acepta la clave pública del hub.

Si todos los agentes usan WebSocket y algunos mini PCs están apagados a menudo, en el hub puedes poner `DISABLE_SSH=true`. Así el hub espera a que el agente vuelva a conectar, en lugar de intentar entrar por SSH una y otra vez. Los agentes necesitan `HUB_URL` y `TOKEN`.

## Requisitos

- Un equipo siempre encendido para el hub: un PC de escritorio o un servidor pequeño, con Docker o con el binario.
- Mini PCs con Linux y systemd (Debian o Ubuntu en los ejemplos).
- Python 3.9 o más nuevo en el equipo que lanza el informe. Solo usa la biblioteca estándar.
- Opcional: Tailscale, un PC Windows, `shellcheck` y `ruff` si quieres las mismas comprobaciones que CI.

## 1. Instalar el hub

El hub escucha en el puerto **8090**.

### Docker Compose

```bash
cp docker-compose.example.yml docker-compose.yml
cp .env.example .env
```

Edita `.env`. `APP_URL` es la dirección que escribes en el navegador y la que Beszel pone en los enlaces de los avisos. En el ejemplo es `http://192.0.2.10:8090`.

`BESZEL_PUBLISH` decide dónde se publica el puerto en el equipo del hub. El valor de ejemplo, `127.0.0.1:8090`, solo acepta conexiones locales. Para abrirlo en la LAN, usa la IP del hub:

```text
BESZEL_PUBLISH=192.0.2.10:8090
```

`BESZEL_PUBLISH=8090` lo publica en todas las interfaces de ese equipo. Sigue haciendo falta no reenviar el puerto en el router.

```bash
docker compose up -d
```

Abre `http://192.0.2.10:8090` y crea el usuario administrador. Beszel crea a la vez un usuario del hub y un superusuario de PocketBase, en colecciones distintas. Cambiar la contraseña de uno deja el otro igual. El panel de PocketBase está en `/_/`.

Las variables del hub también aceptan el prefijo `BESZEL_HUB_` (`BESZEL_HUB_APP_URL`). Los ejemplos usan el nombre corto, igual que la documentación oficial.

Para crear el primer usuario desde el entorno, en una instalación nueva, puedes definir `USER_EMAIL` y `USER_PASSWORD`. Déjalos solo en `.env`.

### Binario

En Linux o FreeBSD, el script oficial instala el binario y un servicio systemd:

```bash
curl -sL https://get.beszel.dev/hub -o /tmp/install-hub.sh
chmod +x /tmp/install-hub.sh
/tmp/install-hub.sh
```

El puerto por defecto del script es `8090` (`-p` para otro). Arranque manual, atado a la IP de la LAN:

```bash
./beszel serve --http "192.0.2.10:8090"
```

La documentación oficial muestra el servicio escuchando en todas las interfaces. En casa, limítalo a la IP de la LAN o a localhost.

### Agente en el mismo equipo que el hub

Si el hub también debe vigilarse a sí mismo, el perfil `agente` de `docker-compose.example.yml` usa un socket Unix. `localhost` entre contenedores no llega al agente.

1. En el hub, añade un sistema y copia `KEY` y `TOKEN` a `.env`.
2. Arranca con `docker compose --profile agente up -d`.
3. En el diálogo del sistema, como host/IP pon `/beszel_socket/beszel.sock`.

En los mini PCs el camino recomendado es el binario con systemd, no este perfil.

## 2. Añadir sistemas

En el hub, **Add system**. Desde la versión 0.12.0 también puedes crear un token universal en `/settings/tokens` y dejar que cada agente se registre solo, con el nombre de la máquina (`SYSTEM_NAME` lo cambia; si no está, usa el hostname).

Para unos siete mini PCs el token universal evita repetir el alta a mano. `SYNC_SYSTEM_NAMES=true` en el hub actualiza el nombre visible con el hostname que manda el agente. El agente lee el hostname al arrancar: reinícialo si lo cambias.

Anota, para cada equipo:

| Dato | Dónde sale | Para qué sirve |
| --- | --- | --- |
| `KEY` | clave pública del hub, en el diálogo de alta | el agente comprueba que habla con tu hub |
| `TOKEN` | diálogo de alta o `/settings/tokens` | el agente se registra por WebSocket |
| `HUB_URL` | la URL del hub, por ejemplo `http://192.0.2.10:8090` | a dónde conecta el agente |
| Puerto | `45876` salvo que lo cambies | solo hace falta abrirlo en modo SSH |

`KEY` y `TOKEN` son secretos. Van en `.env` o en archivos con permisos `600`, nunca en git.

## 3. Agente en cada mini PC Linux

El script oficial (hace falta root para crear el usuario `beszel` y el servicio; el proceso del agente no corre como root):

```bash
curl -sL https://get.beszel.dev -o /tmp/install-agent.sh
chmod +x /tmp/install-agent.sh
/tmp/install-agent.sh \
  -k "ssh-ed25519 AAAA...clave-publica-del-hub" \
  -t "token-del-hub" \
  -url "http://192.0.2.10:8090" \
  -p 45876
```

`-k`, `-t` y `-url` se pueden omitir y el script los pregunta. `--auto-update` activa o desactiva la actualización diaria. Lo más simple es copiar el comando que muestra el propio hub al añadir el sistema: ya trae la clave y el token.

El servicio queda habilitado y arranca con el equipo. Compruébalo:

```bash
systemctl status beszel-agent
```

La variable actual del puerto es `LISTEN` (por defecto `45876`). Archivos de servicio antiguos usan `PORT`. Si están las dos, el agente usa `LISTEN`.

Las variables del agente también aceptan el prefijo `BESZEL_AGENT_`.

### Secretos fuera de la unidad de systemd

`systemctl show` enseña las variables `Environment=`. Para no dejar `KEY` y `TOKEN` ahí, el agente lee `KEY_FILE` y `TOKEN_FILE`:

```bash
sudo install -d -o beszel -g beszel -m 750 /etc/beszel
sudo install -o beszel -g beszel -m 600 /dev/null /etc/beszel/agent.key
sudo install -o beszel -g beszel -m 600 /dev/null /etc/beszel/agent.token
```

Escribe la clave pública en `agent.key` y el token en `agent.token`. Unidad de ejemplo, alineada con la [guía del agente](https://beszel.dev/guide/agent-installation):

```ini
[Unit]
Description=Beszel Agent Service
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/beszel-agent
Environment="LISTEN=45876"
Environment="KEY_FILE=/etc/beszel/agent.key"
Environment="TOKEN_FILE=/etc/beszel/agent.token"
Environment="HUB_URL=http://192.0.2.10:8090"
User=beszel
Restart=on-failure
RestartSec=5
StateDirectory=beszel-agent

[Install]
WantedBy=multi-user.target
```

Ajusta `ExecStart` a la ruta real (`which beszel-agent` después del script). Luego:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now beszel-agent.service
```

El script de instalación ya deja el servicio habilitado. Esta unidad es para quien quiera mover los secretos a archivos. Para leer el journal de los servicios vigilados, el script añade `SupplementaryGroups=systemd-journal`. Si creas la unidad a mano y quieres esos logs:

```bash
sudo systemctl edit beszel-agent
```

```ini
[Service]
SupplementaryGroups=systemd-journal
```

### Agente en Docker, en el mini PC

Sirve si en ese equipo ya usas Docker y te basta con CPU, RAM, disco y contenedores. El binario ve mejor los sensores y los servicios systemd.

```yaml
services:
  beszel-agent:
    image: henrygd/beszel-agent
    container_name: beszel-agent
    restart: unless-stopped
    network_mode: host
    volumes:
      - ./beszel_agent_data:/var/lib/beszel-agent
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - /var/run/dbus/system_bus_socket:/var/run/dbus/system_bus_socket:ro
    environment:
      LISTEN: "45876"
      KEY: "<clave-publica-del-hub>"
      TOKEN: "<token>"
      HUB_URL: "http://192.0.2.10:8090"
```

`network_mode: host` hace falta para las estadísticas de red y publica el puerto de `LISTEN` en el equipo. El socket de D-Bus es el que permite ver systemd desde el contenedor. En Docker sin root ese socket no suele estar disponible: en ese caso usa el binario. La imagen oficial no trae `journalctl`, así que los logs de servicios solo salen con el agente binario.

`SKIP_SYSTEMD=true` apaga del todo esa recogida. `SERVICE_PATTERNS` (desde 0.18.5) limita qué unidades se vigilan, por ejemplo `beszel*,docker*`.

## 4. Agente en Windows (opcional)

El agente existe en WinGet y Scoop. Este script usa Scoop si está instalado y, si no, WinGet. También instala NSSM para dejar un servicio que arranca con Windows:

```powershell
& iwr -useb https://get.beszel.dev -OutFile "$env:TEMP\install-agent.ps1"
& Powershell -ExecutionPolicy Bypass -File "$env:TEMP\install-agent.ps1" `
  -Key "ssh-ed25519 AAAA...clave-publica-del-hub" `
  -Token "token-del-hub" `
  -Url "http://192.0.2.10:8090" `
  -Port 45876
```

`-ConfigureFirewall` añade una regla de entrada. En modo WebSocket no hace falta. Los logs quedan en `C:\ProgramData\beszel-agent\logs`. Para cambiar variables: `nssm edit beszel-agent` y después `nssm restart beszel-agent`.

Windows no tiene systemd. El informe solo marcará servicios en fallo cuando el agente mande el campo `info.sv`, que es el caso de Linux.

## 5. Tailscale en lugar de abrir puertos

Tailscale (u otra VPN de capa 3) deja el hub alcanzable sin reenviar puertos en el router.

1. Instala Tailscale en el hub y en cada mini PC, con tu propia cuenta.
2. En cada agente, `HUB_URL` apunta al hub por su nombre MagicDNS, por ejemplo `http://hub.ejemplo.ts.net:8090`. `hub.ejemplo.ts.net` es un nombre de muestra, no una red real.
3. Usa WebSocket (`HUB_URL`, `TOKEN` y `KEY`). El agente sale hacia el hub. El puerto `45876` puede seguir cerrado en el mini PC.
4. El modo SSH, si lo usas, necesita que el hub llegue al `45876` a través de la tailnet. Limita ese puerto al hub.

La interfaz web del hub sigue siendo para ti. Entra por la tailnet o por la LAN. El apartado de endurecimiento explica cómo dejar el puerto 8090 fuera de Internet.

## 6. Avisos dentro de Beszel

Beszel avisa al momento. El informe de este repositorio es el resumen del día. Conviene tener los dos.

1. Un administrador configura el servidor SMTP en los ajustes del hub (el enlace de SMTP). Sin SMTP no sale el correo. El panel de PocketBase (`/_/`) también guarda esa configuración. Beszel puede usar `sendmail` si el sistema ya lo tiene.
2. En **Ajustes > Notificaciones** (Settings > Notifications) añade el destino:
   - un correo, por ejemplo `avisos@example.com`
   - o una URL de Shoutrrr
3. En la tabla de sistemas, el icono de la campana, activa las alertas. También se pueden aplicar a varios equipos a la vez.

Para esta guía, estas cuatro cubren el mismo criterio que el informe. El nombre interno es el que guarda el API. En la interfaz se ve traducido:

| Alerta en Beszel | Nombre interno | Umbral de ejemplo |
| --- | --- | --- |
| Status | `Status` | el equipo pasa a down. Puedes pedir varios minutos seguidos, para que un corte breve de Wi-Fi no avise |
| Disk usage | `Disk` | 85 %. Salta si cualquier disco pasa del umbral |
| Memory usage | `Memory` | 90 % |
| Failed services | `SystemdFailed` | sin umbral. Avisa cuando un servicio vigilado queda en `failed` |

El agente refresca systemd más o menos cada 10 minutos, así que un servicio caído puede tardar eso en verse. Reiniciar el agente fuerza una lectura. `SERVICE_PATTERNS` decide qué unidades entran. La alerta de servicios no elige una unidad suelta: vale para todas las que el patrón deja pasar.

Telegram por Shoutrrr, en **Ajustes > Notificaciones** (el token y el chat son los tuyos):

```text
telegram://<token-del-bot>@telegram?chats=<id-del-chat>
```

Detalle del formato: [Telegram en la documentación de Beszel](https://beszel.dev/guide/notifications/telegram). Otras URLs (ntfy, Discord, webhook genérico) están en la [lista de avisos](https://beszel.dev/guide/notifications).

`APP_URL` tiene que ser la dirección real del hub. Es el enlace que viaja en el aviso.

## 7. Informe diario

`scripts/informe_diario.py` entra en el hub como un usuario normal:

`POST /api/collections/users/auth-with-password` con `identity` y `password`, y después `GET /api/collections/systems/records`.

De cada sistema lee `status`, `host`, `name`, `updated` y el JSON `info`:

| Campo | Significado |
| --- | --- |
| `status` | `up`, `down`, `pending` o `paused` |
| `info.cpu` | CPU, en porcentaje |
| `info.mp` | RAM, en porcentaje |
| `info.dp` | disco raíz, en porcentaje |
| `info.efs` | otros discos. El informe usa el porcentaje más alto |
| `info.sv` | `[servicios vistos, servicios en fallo]` |
| `info.ls` | instante de la última entrega del agente, si esa versión del hub lo guarda |
| `info.h` | hostname que reporta el agente |

Si no hay `info.ls`, la fecha de respaldo es `updated`. Ese campo también cambia al renombrar o pausar el sistema, así que un cambio manual puede parecer un dato reciente.

El informe marca alerta cuando:

- el estado es `down`, `pending` o uno que no reconoce
- el estado es `up` pero el último dato tiene más de `BESZEL_STALE_MINUTES` (15 por defecto)
- el ping falla, si pasas una lista de equipos
- con datos frescos y estado `up`: disco por encima del 85 %, RAM por encima del 90 %, o `info.sv` con servicios en fallo

Un 85 % de disco o un 90 % de RAM se quedan dentro del límite. El aviso es al pasar de ahí. Un equipo `paused` se menciona y no cuenta como alerta. Si el equipo está caído o los datos son viejos, el disco o la RAM antiguos se muestran como último dato y no generan otra alerta.

Códigos de salida: `0` todo en orden, `1` hay alertas, `2` falló la configuración, el acceso al hub o el envío a Telegram cuando no había alertas. Si hay alertas y Telegram falla, el código sigue siendo `1` y el texto lo dice.

```bash
cp .env.example .env
# edita BESZEL_URL, BESZEL_EMAIL y BESZEL_PASSWORD
python3 scripts/informe_diario.py --env-file .env
```

`--env-file` no pisa variables que ya existan en el entorno. El archivo solo admite comentarios en su propia línea.

Lista de ping opcional:

```bash
cp scripts/hosts.example scripts/hosts.local
```

`scripts/hosts.local` no se versiona. Formato: `nombre direccion`. El nombre se casa con `name`, `host` o `info.h` del hub. Una línea que no está en el hub también es alerta.

```cron
15 8 * * * cd /opt/monitoreo && python3 scripts/informe_diario.py --env-file .env
```

Ese cron va en el equipo que llega al hub, a menudo el mismo del hub, no en cada mini PC.

Telegram del informe (aparte del Shoutrrr de Beszel). Hacen falta las dos variables:

```text
TELEGRAM_BOT_TOKEN=cambia-esto
TELEGRAM_CHAT_ID=cambia-esto
```

El script llama a `https://api.telegram.org/bot<token>/sendMessage`. Si el envío falla, el texto del informe no incluye el token.

Otras variables: `BESZEL_DISK_THRESHOLD`, `BESZEL_RAM_THRESHOLD`, `BESZEL_STALE_MINUTES`, `BESZEL_PING_TIMEOUT` (segundos, por defecto 2), `BESZEL_CA_FILE` (CA en PEM si el hub usa HTTPS con una CA propia).

Un corte de ICMP en el cortafuegos hace fallar el ping aunque Beszel vea el equipo en línea. En ese caso deja `BESZEL_HOSTS_FILE` sin definir.

## 8. Mini PCs: que sigan despiertos y arranquen solos

Estas cuatro cosas salen de equipos que se caían de la lista sin estar rotos.

**Wi-Fi flojo.** El agente pierde el hub, el estado pasa a `down` o el informe dice "sin datos recientes" mientras la máquina sigue encendida. Si se repite, un cable de red es más estable. Mientras tanto, `journalctl -u beszel-agent -e` en el mini PC y la página de logs del hub (`/_/#/logs`).

**Corte de luz.** Al volver la corriente el mini PC tiene que encenderse solo. En la BIOS activa la recuperación de corriente. El nombre cambia según el fabricante: "Restore on AC Power Loss", "AC Power Recovery" o "After Power Loss", con el valor de encender. El servicio del agente tiene que estar habilitado (`systemctl enable beszel-agent`) para arrancar con el sistema, sin que nadie abra una sesión.

**Servicios rotos tras el apagón.** En el mini PC:

```bash
./scripts/servicios-fallidos.sh
```

Sale con código 1 si `systemctl` tiene unidades en `failed`. También vale `systemctl --failed`.

**Suspensión.** Un equipo dormido se ve igual que uno apagado. En Debian o Ubuntu, como root:

```bash
sudo ./scripts/desactivar-suspension.sh
```

Enmascara `sleep.target`, `suspend.target`, `hibernate.target` y `hybrid-sleep.target`, y deja en `/etc/systemd/logind.conf.d/sin-suspension.conf` las teclas y la tapa sin acción de suspensión. Ese archivo de logind se aplica al reiniciar. Reiniciar `systemd-logind` en caliente cierra las sesiones abiertas, así que el script no lo hace.

## 9. Endurecer el acceso

Deja el hub en la LAN o en Tailscale. El puerto 8090 es la web y también el WebSocket de los agentes (`/api/beszel/agent-connect`). Quien llegue a ese puerto llega al login.

- Publica el puerto solo en localhost o en la IP de la LAN (`BESZEL_PUBLISH`).
- En el router, no crees un reenvío del 8090 ni del 45876 hacia Internet.
- Con `ufw` y la política de entrada en deny, permite el hub solo desde la red de casa. Ejemplo con la red de documentación:

```bash
sudo ufw allow from 192.0.2.0/24 to any port 8090 proto tcp
```

- En cada mini PC, con WebSocket, puedes dejar el 45876 sin regla de entrada. Con SSH, ábrelo solo desde el hub:

```bash
sudo ufw allow from 192.0.2.10 to any port 45876 proto tcp
```

- Si el hub está en Docker y usas modo SSH, una política `iptables -P FORWARD DROP` en el anfitrión corta la conexión sin un error claro. En casa, WebSocket evita ese caso.
- En una red que no controlas, usa WebSocket y un `HUB_URL` con HTTPS. En modo SSH el hub no comprueba la clave de host del agente: alguien en medio podría mandar métricas falsas.
- Archivos de clave y token en modo `600`, dueño `beszel`.
- El token de registro queda atado a la máquina (huella del agente). Reinstalar o clonar el disco puede exigir registrar el sistema de nuevo.

Copia de seguridad del hub: en la interfaz, `/#/settings/backups`, o parando el hub y copiando el directorio `beszel_data`.

## 10. Si un equipo sale como caído

1. Mira el estado en el hub: `pending` significa que el agente nunca llegó a registrarse. Revisa `KEY`, `TOKEN`, `HUB_URL` y que desde el mini PC responda `curl -I http://192.0.2.10:8090`.
2. `down` con WebSocket: el agente no mantiene la conexión. `journalctl -u beszel-agent -e` y los logs del hub.
3. Un proxy delante del hub tiene que dejar pasar WebSocket en `/api/beszel/agent-connect`.
4. Comprueba suspensión, Wi-Fi y el encendido tras un corte, en el apartado 8.
5. `systemctl --failed` por si un servicio necesario quedó roto.
6. La lista larga de causas está en [Common issues](https://beszel.dev/guide/common-issues).

## Comprobar este repositorio

```bash
shellcheck scripts/*.sh
python3 -m pip install ruff
ruff check scripts tests
python3 -m unittest discover -s tests -v
```

Las pruebas levantan un hub HTTP falso en `127.0.0.1` y le sirven una respuesta con la forma de `systems`. No llaman a un hub real ni a Telegram.

## Licencia

MIT. Ver [LICENSE](LICENSE).
