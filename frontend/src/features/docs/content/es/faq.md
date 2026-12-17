Esta página responde preguntas frecuentes sobre Skynet. Cada respuesta enlaza a la página con todos los detalles.

## General

### ¿Qué es Skynet?

Skynet es una plataforma que optimiza repositorios con tus propios datos y tu evaluador. Subes un conjunto de datos, describes la tarea e inicias una ejecución. La ejecución prueba versiones nuevas y las puntúa con datos reservados. Para empezar, lee el [Inicio rápido](/docs/quickstart).

### ¿Qué puede optimizar Skynet?

Skynet es Optimize Anything: cada ejecución optimiza un repositorio. Usa un repositorio de GitHub, GitLab o Bitbucket que ya tengas, o deja que Skynet cree uno nuevo a partir de tu tarea y tus datos. El código puede usar cualquier biblioteca.

Todos los motores trabajan con repositorios: GEPA, Best-of-N, AutoResearch y ShinkaEvolve.

**Auto** es el valor predeterminado. Explora con varios motores y después continúa con GEPA desde la mejor versión. Lee [Cómo funciona la optimización](/docs/concepts/optimization) y [Motores](/docs/concepts/engines).

### ¿Qué idiomas admite la interfaz?

La interfaz está disponible en 24 idiomas. El hebreo es el idioma base, y el diseño admite texto de derecha a izquierda. La documentación en hebreo está en [/docs/he](/docs/he).

### ¿Skynet es de código abierto?

Sí. El código usa la licencia AGPL-3.0. Si ofreces como servicio una versión modificada de Skynet, la licencia te obliga a compartir tus cambios.

## Datos

### ¿Qué tipos de archivo puedo subir?

Puedes subir archivos CSV, JSON, `.xlsx` y `.xls`. En los archivos de Excel, Skynet solo lee la primera hoja. Consulta [Preparar un conjunto de datos](/docs/guides/datasets).

### Mis datos no tienen etiquetas. ¿Qué puedo hacer?

Pide al agente que etiquete el conjunto de datos. El agente crea una vista de etiquetado para él. Allí etiquetas las filas tú mismo, o dejas que un modelo de IA sugiera etiquetas mientras las revisas. Consulta el [panel del agente](/docs/guides/agent-panel).

### ¿Quién puede ver mis ejecuciones y mis conjuntos de datos?

> [!WARNING]
> Las ejecuciones nuevas son públicas por defecto (**Pública**). Una ejecución pública aparece en la búsqueda pública, y cualquiera puede consultar sus resultados.

Pon **Visibilidad** en **Privada** al enviar una ejecución para mantenerla fuera de la búsqueda pública. Los conjuntos de datos nuevos tienen acceso **Restringido**: solo tú y las personas que invites pueden abrirlos. Consulta [Compartir](/docs/guides/sharing) y [Seguridad](/docs/security).

### ¿Los proveedores de modelos entrenan con mis prompts?

Por defecto, no. La opción predeterminada de **Privacidad de datos de los modelos** es **Sin entrenamiento**. Solo envía prompts a proveedores que no entrenan con ellos y no los conservan. Este ajuste se aplica a las llamadas que Skynet cobra a tu saldo. Las llamadas BYOK mediante OpenRouter siguen los ajustes de privacidad de tu cuenta de OpenRouter. Las llamadas BYOK directas siguen la política de datos del proveedor. Consulta [Seguridad](/docs/security).

## Facturación

### ¿Cómo cobra Skynet las ejecuciones?

Skynet usa un saldo prepago. Se mide el uso de modelos gestionados y su margen, así como el uso del sandbox. Se cobra una tarifa por la recarga. Antes de que empiece el trabajo de pago, Skynet reserva margen en tu monedero y en el presupuesto de la ejecución. Consulta [Facturación](/docs/concepts/billing).

### ¿Puedo usar mi propia clave de un proveedor de modelos?

Sí. Con tu propia clave (BYOK), tu proveedor factura los tokens del modelo a tu clave. Skynet no cobra ninguna tarifa por el modelo. El presupuesto de la ejecución solo cubre el uso del entorno aislado. Skynet cifra tu clave y no vuelve a mostrarla nunca. Consulta [Facturación](/docs/concepts/billing) y [Seguridad](/docs/security).

### ¿Puedo usar Skynet sin pagar por las llamadas al modelo?

No del todo. En las ejecuciones locales de la [app para Mac](/docs/guides/mac-app), Skynet no cobra ninguna tarifa por los modelos, pero tu propia clave del proveedor paga a tu proveedor las llamadas al modelo. Un agente de código, como el proponente, puede ejecutarse en Claude Code o Codex, con la sesión iniciada en tu Mac. En ese caso, tu plan de la CLI paga ese agente. Si vinculas el Mac a tu cuenta alojada, los modelos alojados se pagan con tu saldo.

## Herramientas e integraciones

### ¿Puedo controlar Skynet desde mi propio cliente de IA?

Sí. Skynet tiene un servidor MCP en `https://mcp.skynetml.com/mcp`. Inicias sesión con OAuth. El servidor tiene estas herramientas: `check_run`, `start_run`, `get_run`, `list_runs` y `stop_run`. Consulta [MCP](/docs/mcp).

### ¿Hay una API?

Sí. Genera un token de API en Ajustes y envíalo como `Authorization: Bearer <token>`. Cada usuario tiene un solo token válido a la vez. Consulta [API](/docs/api).

### ¿Puede el panel del agente eliminar mis ejecuciones?

Solo si lo permites. En el modo predeterminado **Preguntar**, el agente pregunta antes de cada acción. En el modo **Automático**, sigue preguntando antes de las acciones destructivas, como eliminar o enviar. Consulta [Panel del agente](/docs/guides/agent-panel).
