[Ver todas las plataformas](/download)

La app de Skynet para Mac ejecuta Skynet en tu propio ordenador. En las ejecuciones locales, tu propia clave del proveedor paga las llamadas a los modelos y Skynet no cobra ninguna tarifa por los modelos. Un agente de código, como el proponente, puede ejecutarse en una CLI de programación con la sesión iniciada en tu Mac, y el plan de tu CLI lo paga. También puedes vincular la app a tu cuenta alojada de Skynet.

## Requisitos

- Un Mac con Apple silicon y macOS 26 o posterior. No hay versión para Intel.
- No necesitas Docker. La app incluye el entorno `container` de Apple. Ejecuta Postgres y el sandbox de cada trabajo, cada uno en su propia VM ligera de Linux. No necesitas una contraseña de administrador.
- Una conexión de red en el primer inicio. La app descarga un kernel de Linux y la imagen de Postgres.
- Una CLI de programación, con la sesión iniciada:
  - Claude Code (`claude`) 2.1.226 o posterior, o
  - Codex (`codex`) 0.160.0 o posterior.

> [!WARNING]
> Codex debe usar un inicio de sesión de ChatGPT. Un inicio de sesión con una clave de API no sirve. Un inicio de sesión guardado en el Llavero de macOS tampoco sirve.

### Configurar Codex

Codex debe guardar sus credenciales en un archivo. Sigue estos pasos antes del primer inicio:

1. Abre `~/.codex/config.toml` y añade esta línea:

```toml
cli_auth_credentials_store = "file"
```

2. Inicia sesión con tu cuenta de ChatGPT:

```bash
codex login
```

## Instalar la app

Las versiones tienen una firma ad hoc y no están notarizadas. macOS las bloquea hasta que quitas el atributo de cuarentena.

1. Abre el archivo `.dmg`.
2. Arrastra **Skynet** a **Aplicaciones**.
3. Ejecuta este comando en Terminal:

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. Abre Skynet desde **Aplicaciones**.

> [!NOTE]
> El primer inicio tarda varios minutos. La app descarga el kernel de Linux y la imagen de Postgres, carga la imagen del sandbox e instala paquetes de Python.

## Qué ocurre al iniciar

La app sigue estos pasos en orden:

1. Lee el `PATH` de tu shell de inicio de sesión, para encontrar tu CLI.
2. Comprueba macOS e inicia el entorno `container` de Apple incluido. Después comprueba tu CLI de programación.
3. Inicia una base de datos Postgres local en su propia VM de Linux.
4. Carga la imagen de sandbox incluida `skynet-local-sandbox`. Cada trabajo se ejecuta en su propia VM de Linux.
5. Actualiza el esquema de la base de datos.
6. Inicia la API local y la app web, y muestra la app web en la ventana.

### Comprobaciones iniciales

La app muestra una lista de comprobaciones: **Container runtime**, **Coding CLI**, **Signed in**, **Usage limit**, **Local services** y **Account**. Si una comprobación falla, la app muestra una pantalla que te indica qué hacer:

| Pantalla                         | Qué hacer                                                                         |
| -------------------------------- | --------------------------------------------------------------------------------- |
| **Update macOS**                 | Actualiza a macOS 26 o posterior.                                                 |
| **Start the container runtime**  | Comprueba tu conexión de red. El primer inicio descarga el kernel de Linux.       |
| **The sandbox image is missing** | Instala una versión completa de la app.                                           |
| **Install a coding CLI**         | Instala Claude Code o Codex.                                                      |
| **Update your coding CLI**       | Actualiza la CLI a la versión mínima indicada arriba.                             |
| **Sign in to your CLI**          | Inicia sesión en la CLI desde Terminal.                                           |
| **Usage limit reached**          | Espera a la hora de restablecimiento. Los trabajos nuevos pueden empezar después. |

Haz clic en **Check again** después de solucionar el problema. Haz clic en **Open logs** para ver los archivos de registro. En la pantalla **Usage limit reached**, puedes hacer clic en **Open Skynet anyway**.

## Trasladar tus datos desde Docker

Las versiones anteriores de la app guardaban la base de datos en Docker. En el primer inicio de una versión nueva, la app copia esos datos una vez. No cambia los datos en Docker.

- Si Docker está en marcha y tiene tu base de datos anterior, la app copia los datos a su nueva base de datos.
- Si Docker está detenido o no está instalado, la app muestra un aviso. Para copiar los datos, inicia Docker Desktop y haz clic en **Try again**. Para empezar con una base de datos vacía, haz clic en **Try again** y deja Docker detenido.
- Si la copia falla, corrige el problema y haz clic en **Try again**. O haz clic en **Start without old data**. Los datos anteriores se quedan en Docker.

Si empezaste con una base de datos vacía, un inicio posterior con Docker en marcha muestra la pantalla **Choose your database**:

- **Keep the current database** conserva la base de datos que usas ahora.
- **Replace with the earlier data** la reemplaza con los datos de Docker.

Antes de reemplazar, la app guarda una copia de seguridad de la base de datos actual en la carpeta `backups/` dentro de `~/Library/Application Support/Skynet`. Si el reemplazo falla, la app restaura la copia de seguridad. Si la app se detiene durante el reemplazo, el siguiente inicio restaura la copia de seguridad.

> [!NOTE]
> Después de la copia, puedes eliminar los datos anteriores con `docker volume rm skynet-local-pgdata`. Después puedes desinstalar Docker Desktop.

## Ejecuciones locales

En las ejecuciones locales, el modelo de optimización usa tu propia clave del proveedor. El menú de modelos muestra los modelos de las claves que guardaste y que están verificadas. La nota del presupuesto dice: «Tu clave del proveedor paga las llamadas al modelo. Un agente de código en tu plan de CLI usa ese plan. Skynet no cobra nada.» Sin ninguna clave verificada, el menú está vacío y la indicación dice: «Añade una clave del proveedor para elegir un modelo. Paga tu clave; Skynet no cobra nada.» Para añadir una clave, selecciona el botón de la llave junto a la indicación (**Gestionar claves**).

Los nombres de las CLI en la app son **Claude Code** y **Codex**.

> [!NOTE]
> La app quita las claves de API del entorno de los procesos que inicia. Así, la CLI usa tu suscripción y no una clave de API.

### Ejecutar el proponente en tu CLI

El ajuste **Ejecutar el proponente en mi CLI** controla dónde se ejecuta el agente proponente. Las opciones son **Motor del agente (predeterminado)** y **Desactivado (proponente aislado)**.

**Acceso del proponente** fija a qué puede acceder la CLI:

- **Solo el espacio de trabajo** es la opción predeterminada. Se apoya en el sandbox propio de cada CLI.
- **Acceso total** ejecuta la CLI con tus privilegios de usuario.

> [!WARNING]
> Con **Acceso total**, la CLI puede leer, cambiar y eliminar cualquier archivo al que tú puedas acceder, y conectarse a la red. El modo acceptEdits de Claude no aísla la red, ni siquiera con **Solo el espacio de trabajo**.

## Vincular tu cuenta de Skynet

Necesitas una cuenta de Skynet para usar la app. Al iniciar sesión, la app vincula este Mac a tu cuenta.

### Iniciar sesión en este Mac

1. Haz clic en **Get started**.
2. En el paso **Sign in to Skynet**, haz clic en **Continue with Google** o **Continue with GitHub**. Se abre tu navegador predeterminado. Inicia sesión allí y haz clic en **Continuar a la app de Mac**. El navegador te devuelve a la app.
3. O escribe tu dirección de correo electrónico y haz clic en **Continue with email**. Escribe el código que te envía Skynet y haz clic en **Verify code**. Si tu cuenta usa una app de autenticación, escribe también su código.

Si el inicio de sesión falla, la app muestra el error. Inténtalo de nuevo.

Una vez vinculado, el Mac puede:

- Ver tu nombre y tu correo electrónico.
- Ver tu saldo.
- Sincronizar tus ejecuciones con tu cuenta.
- Usar modelos alojados, que se pagan con tu saldo.
- Usar tus fuentes de datos conectadas.
- Buscar y navegar por la web a través de Skynet.

El vínculo usa un flujo de inicio de sesión seguro (OAuth con PKCE). La app guarda sus tokens cifrados en tu Mac. Cuando desvinculas el Mac, Skynet revoca los tokens.

### Límites del vínculo

| Límite                                | Valor                                         |
| ------------------------------------- | --------------------------------------------- |
| Macs vinculados por cuenta            | 10                                            |
| Duración del token de acceso          | 1 hora; después la app lo renueva             |
| Caducidad del vínculo por inactividad | 30 días sin uso                               |
| Antigüedad máxima del vínculo         | 365 días                                      |

Después de la caducidad por inactividad o de la antigüedad máxima, vuelve a vincular el Mac.

### Estado del vínculo

La app muestra uno de estos estados: **Modo local**, **Sesión iniciada en este ordenador**, **Inicia sesión para sincronizar** o **Sesión iniciada (sin conexión)**.

## Servicios y datos locales

Todos los servicios locales escuchan solo en `127.0.0.1`:

| Servicio | Rango de puertos |
| -------- | ---------------- |
| API      | 48100 a 48119    |
| App web  | 48120 a 48139    |

La app guarda sus datos en `~/Library/Application Support/Skynet`. La carpeta `logs/` contiene `desktop.log`, `api.log`, `frontend.log`, `migrate.log` y `sandbox-build.log`.

Cuando cierras la app, detiene la app web, la API, Postgres y todas las VM de sandbox de los trabajos.

### Restablecer la app

> [!WARNING]
> Estos comandos eliminan todos los datos locales, incluidas tus ejecuciones y tus conjuntos de datos locales.

Primero cierra la app. Después ejecuta:

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## Próximos pasos

- [Iniciar una ejecución con el asistente](/docs/guides/submit).
- Lee sobre la [facturación](/docs/concepts/billing) de los modelos alojados.
- Lee [Seguridad](/docs/security).
