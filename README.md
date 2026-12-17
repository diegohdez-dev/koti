# Koti

**Koti** compara cotizaciones de proveedores con IA, dentro de Odoo. El comprador adjunta el PDF de cada proveedor a su solicitud de cotización (RFQ) y presiona **"Comparar con Koti"**. Koti lee los PDF, los cruza con el historial de compras de la empresa y recomienda un proveedor. Después llena la RFQ elegida para que una persona la revise y la confirme.

Koti nunca confirma, cancela ni envía nada: deja la decisión preparada.

Este repositorio es el **servicio** de Koti (la IA, la API, la cola de trabajos y la base de datos). El módulo de Odoo está en [koti-odoo](https://github.com/diegohdez-dev/koti-odoo) (módulo `koti_purchase`). Los dos solo comparten el contrato de los avisos firmados, documentado allá en `docs/CONTRATO.md`.

![Flujo del sistema](docs/img/flujo-sistema.png)

## Qué hace

- **Lee cotizaciones en PDF** (tablas, cartas, otras monedas) y las convierte en JSON validado: productos, cantidades, precios, impuestos, entrega, pago y vigencia. También revisa que las cuentas cuadren.
- **Detecta inyección de prompts**: un PDF con instrucciones dirigidas a la IA queda marcado, y el código no deja recomendarlo.
- **Usa el historial de Odoo**: cumplimiento de entregas calculado con SQL, más búsqueda semántica (RAG con pgvector) sobre las órdenes anteriores.
- **Compara con código y recomienda con un agente**:
  - el código empareja productos, convierte monedas con el tipo de cambio de Odoo y marca cotizaciones incompletas o copiadas;
  - un agente (LangGraph) consulta con herramientas de solo lectura y entrega una recomendación estructurada.
- **Trabaja desde Odoo**: cada PDF adjunto a una RFQ se lee solo, y el resultado aparece en la pestaña Koti. Los PDF que Odoo envía al proveedor no se toman como cotizaciones.
- **Es multiempresa**:
  - cada empresa conecta su Odoo desde Ajustes, sin intervención de nadie;
  - elige un modelo del catálogo y trae sus propias claves de IA (BYOK);
  - los datos de una empresa quedan aislados de las demás con Row-Level Security de PostgreSQL.
- **Es resistente**: reintentos, modelo de respaldo y otro proveedor de respaldo (Gemini → Groq). Registra el costo de cada llamada a la IA por empresa.
- **Se mide con evals**: respuestas correctas escritas por una persona para 15 PDF y 3 decisiones de compra.

## Tecnología

Python 3.14 · FastAPI · LangGraph · Pydantic · SQLAlchemy · PostgreSQL 18 + pgvector · Google Gemini (modelos y embeddings) · Groq · Odoo 19 (API JSON-2) · Docker

## Cómo funciona con Odoo

1. **El administrador conecta su Odoo:** Compras → Configuración → Ajustes → Koti → **Conectar con Koti**. Elige el modelo y pega sus claves de IA. El módulo crea el usuario "Koti", con permisos solo de Compras, y su API key. Koti llama de vuelta a ese Odoo para comprobar que la solicitud viene de ahí y revisa las claves con el proveedor de IA.
2. **El comprador crea una RFQ** y una alternativa por proveedor (pestaña *Alternativas*; requiere activar "Alternativas de compra" en los ajustes de Compras).
3. **Llegan los PDF:** el proveedor responde por correo, o el comprador los adjunta con el clip. Odoo avisa a Koti con un webhook firmado (HMAC-SHA256), y Koti deja la nota "Koti leyó…" en la RFQ.
4. **El comprador presiona "Comparar con Koti"**. Koti compara el grupo de alternativas, llena la RFQ recomendada y explica su decisión en la pestaña Koti.
5. **El comprador revisa y confirma** la orden en Odoo.

## Estructura

```
koti/
├── app/                 Código del servicio
│   ├── cli.py           Comandos de consola
│   ├── api.py           API HTTP: avisos de Odoo, catálogo y registro de empresas
│   ├── worker.py        Trabajador de la cola (lectura de PDF, comparación, sincronización)
│   ├── agent.py         Agente que recomienda (LangGraph)
│   ├── onboarding.py    Registro autónomo de empresas (prueba de control y BYOK)
│   ├── db.py            Modelos, migraciones y Row-Level Security
│   └── llm/             Capa de proveedores de IA (Gemini, Groq, reintentos y respaldo)
├── data/quotes/         15 cotizaciones de ejemplo en PDF (datos inventados)
├── evals/               Respuestas correctas, resultados y reportes de los evals
├── tests/               Pruebas automáticas
├── scripts/             Datos de ejemplo para Odoo y generación de la documentación
├── docs/                Guía del código y diagrama del flujo
├── PROJECT-PLAN.md      Cómo se construyó Koti, etapa por etapa
└── docker-compose.yml   PostgreSQL + pgvector
```

## Puesta en marcha (desarrollo)

Necesitas Docker, Python 3.14, un Odoo 19 con Compras (por ejemplo en Docker) y una clave de Google Gemini ([aistudio.google.com](https://aistudio.google.com)). La de Groq es opcional ([console.groq.com](https://console.groq.com)).

1. **Configuración:** copia `.env.example` a `.env` y llena tus valores. `.env` nunca se sube a git.
2. **Base de datos:**
   ```
   docker compose up -d
   ```
3. **Entorno de Python:**
   ```
   python -m venv .venv
   .venv/bin/pip install -r requirements.txt        (en Windows: .venv\Scripts\pip)
   ```
4. **Odoo de pruebas con datos de ejemplo**, en una base nueva (`ODOO_DB` en `.env`) con Compras e Inventario. Cambia `<contenedor-odoo>` por el nombre de tu contenedor:
   ```
   docker exec <contenedor-odoo> odoo -c /etc/odoo/odoo.conf -d koti_demo -i purchase,stock,purchase_requisition --stop-after-init --no-http
   docker exec -i <contenedor-odoo> odoo shell -c /etc/odoo/odoo.conf -d koti_demo --no-http < scripts/seed_odoo.py
   ```
5. **Instala el módulo [koti-odoo](https://github.com/diegohdez-dev/koti-odoo)** en esa base (ver su README).
6. **Levanta el servicio**, cada proceso en su terminal:
   ```
   python -m app.cli serve      API en http://127.0.0.1:8090
   python -m app.cli worker     trabajador de la cola
   ```
   En desarrollo, pon `KOTI_ALLOW_PRIVATE_ODOO=true` en `.env` para aceptar un Odoo en `localhost` o en Docker. En producción debe ser `false`: Koti exige https y rechaza redes privadas.
7. **En Odoo:** Compras → Configuración → Ajustes → Koti → **Conectar con Koti**.

## Uso desde la consola

La consola sirve para probar y administrar sin Odoo de por medio. Todos los comandos aceptan `--company <empresa>`.

| Comando | Qué hace |
|---|---|
| `extract data/quotes` | Lee los PDF y guarda las extracciones (`--json`, `--force`, `--no-save`) |
| `scan data/quotes` | Busca inyección de prompts, sin IA |
| `sync` | Copia el historial de compras de Odoo y genera los embeddings |
| `vendors` | Cumplimiento exacto de cada proveedor |
| `ask "¿Qué tan cumplido ha sido Insumos Brújula?"` | Pregunta con RAG sobre el historial |
| `compare SC-2026-014 --no-draft --show-comparison` | Compara las cotizaciones de una solicitud |
| `eval extraction --saved` · `eval recommendation --runs 3` · `eval report` | Evals |
| `costs` | Costo de la IA por operación, cotización y comparación |
| `company list` | Empresas conectadas, con sus cotizaciones y costo |
| `jobs` | Cola de trabajos |

Ejemplo: `python -m app.cli compare SC-2026-014 --no-draft`

## Pruebas

```
python -m pytest
```

No usan la red ni gastan cuota de IA. Las de multiempresa necesitan la base de datos en marcha. Las del módulo de Odoo están en su repositorio.

## Seguridad

- **Aislamiento entre empresas:**
  - todas las tablas con datos de una empresa tienen Row-Level Security;
  - la app se conecta con un rol sin privilegios (`koti_app`), así que un filtro olvidado en el código no expone datos de otra empresa.
- **Secretos:** las claves de Odoo y de IA se guardan cifradas (Fernet) con la llave maestra `KOTI_MASTER_KEY`.
- **Webhooks:** cada aviso va firmado con HMAC-SHA256 y lleva una marca de tiempo; los avisos de más de 5 minutos se rechazan.
- **Registro autónomo:**
  - prueba de control: Koti llama de vuelta a ese Odoo con la clave recibida;
  - límite de intentos por dirección;
  - protección SSRF.
- **Mínimo privilegio en Odoo:** el usuario Koti solo tiene "Compras / Usuario" y nunca confirma órdenes.
- **Inyección de prompts:** las cotizaciones marcadas no se pueden recomendar.
- **Datos:** en los planes gratuitos de algunos proveedores de IA, el proveedor puede usar los datos para mejorar sus productos. Para datos reales, usa un plan de pago.

## Cómo se construyó

Koti es un proyecto de aprendizaje, construido por etapas: extracción → historial y RAG → agente → evals → multiempresa → integración con Odoo. Cada etapa tiene su concepto, su diseño, su código, un ejercicio para romperlo y lo aprendido. Todo está en [PROJECT-PLAN.md](PROJECT-PLAN.md), y el recorrido del código en [docs/GUIA-DEL-CODIGO.md](docs/GUIA-DEL-CODIGO.md).

## Licencia

[MIT](LICENSE)
