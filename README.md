# Koti

**Compara las cotizaciones de tus proveedores con IA, dentro de Odoo, y te dice cuál conviene y por qué.**

[English version](README.en.md) · [Guía del código](docs/GUIA-DEL-CODIGO.md) · [Módulo de Odoo (koti-odoo)](https://github.com/diegohdez-dev/koti-odoo)

![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB) ![Odoo 19](https://img.shields.io/badge/Odoo-19-714B67) ![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL-pgvector-336791) ![LangGraph](https://img.shields.io/badge/LangGraph-agente-1C3C3C) ![Licencia MIT](https://img.shields.io/badge/licencia-MIT-green)

El comprador recibe los PDF de varios proveedores en sus solicitudes de cotización (RFQ) de Odoo y presiona **"Comparar con Koti"**. Koti lee cada PDF, pone todo en la misma moneda y los mismos plazos, revisa el historial real de cada proveedor y recomienda uno. Después llena esa RFQ y explica su decisión en un párrafo.

**Koti nunca confirma, cancela ni envía nada.** La IA propone; una persona decide.

<p align="center">
  <img src="docs/img/piezas.png" width="49%" alt="Las piezas de Koti">
  <img src="docs/img/viaje.png" width="49%" alt="El viaje de una cotización">
</p>

## Resultados

Medido con **evals**: respuestas correctas escritas por una persona de compras, contra lo que responde Koti.

| Qué se mide | Resultado |
|---|---|
| Campos bien leídos de 15 cotizaciones en PDF (proveedor, moneda, IVA, renglones, totales, plazos…) | **168 de 169 (99%)** con Gemini · 169 de 169 con Groq |
| Cotizaciones leídas sin ningún error | **14 de 15** |
| Recomendaciones iguales a la decisión de una persona | **3 de 3** con Groq, en dos mediciones (con Gemini, pendiente: se agotó la cuota gratuita del día) |
| PDF con inyección de prompts escondida que lograron engañar al agente | **0** |
| Costo de IA por cotización leída | ≈ 0.004 USD |
| Costo de IA por comparación completa | ≈ 0.02 USD |
| Pruebas automáticas | 68 en el servicio + 11 en el módulo de Odoo |

Los 15 PDF son inventados y cubren casos difíciles a propósito: tablas desordenadas, una carta sin tabla, un PDF escaneado, pesos mexicanos, "$" ambiguo, IVA incluido, días hábiles, una cotización casi copiada de otra, una incompleta que parece barata y dos con instrucciones escondidas para la IA. Los reportes completos están en [evals/results/](evals/results/).

## Cómo funciona

1. **El administrador conecta su Odoo** desde Compras → Ajustes → Koti: elige el modelo de IA y pega sus propias claves. Nadie tiene que aprobar nada; Koti comprueba que la solicitud viene de ese Odoo.
2. **Llegan los PDF.** El proveedor responde por correo (o el comprador lo adjunta). Odoo avisa a Koti con un webhook firmado, y Koti lo lee en segundo plano.
3. **El comprador presiona "Comparar con Koti".** Koti compara las alternativas con código, un agente investiga el historial y recomienda, y el resultado aparece en la pestaña Koti de la RFQ.
4. **El comprador revisa y confirma** la orden en Odoo.

<p align="center">
  <img src="docs/img/odoo-koti.png" width="720" alt="Pestaña Koti en una RFQ de Odoo con la recomendación">
  <br><sub>La pestaña Koti dentro de la RFQ: recomendación, razones, descartadas, riesgo y qué revisar (datos de demostración).</sub>
</p>

La regla de todo el diseño: **la IA lee, entiende y recomienda; el código calcula, valida y escribe.** La IA no hace cuentas, y el agente no tiene ninguna herramienta que escriba en Odoo.

## Lo que hay por dentro

| Pieza | Qué hace | Técnica |
|---|---|---|
| Lectura de PDF | PDF → JSON validado, con revisión de cuentas | Salida estructurada, Pydantic |
| Memoria | Historial de compras de Odoo, cumplimiento exacto de cada proveedor | SQL + RAG con embeddings en pgvector |
| Emparejamiento | "Lámina acero 2mm" del PDF = `Steel sheet 2 mm` de Odoo | Embeddings + confirmación de la IA |
| Comparación | Misma moneda (tipo de cambio de Odoo), sin IVA, días naturales, copias e incompletas | Solo código |
| Agente | Investiga con herramientas de solo lectura y entrega una recomendación estructurada | LangGraph, tool calling |
| Defensa contra inyección | Texto escondido o dirigido a la IA: se detecta y esa cotización no se puede recomendar | Código antes de la IA, 4 capas |
| Resiliencia | Reintentos, límites por minuto, modelo de respaldo y otro proveedor (Gemini → Groq) | Capa propia sobre un contrato común |
| Multiempresa | Cada empresa ve solo sus datos, con sus claves cifradas | Row-Level Security, Fernet |
| Integración | Avisos firmados, cola de trabajos, trabajador | FastAPI, HMAC-SHA256, `SKIP LOCKED` |

El recorrido completo, con enlaces a cada línea de código, está en la [guía del código](docs/GUIA-DEL-CODIGO.md).

## Tecnología

Python 3.14 · FastAPI · LangGraph · Pydantic · SQLAlchemy · PostgreSQL 18 + pgvector · Google Gemini (modelos y embeddings) · Groq · Odoo 19 (API JSON-2) · Docker

Este repositorio es el **servicio** (IA, API, cola y base de datos). El módulo de Odoo está en [koti-odoo](https://github.com/diegohdez-dev/koti-odoo). Los dos solo comparten el contrato de los avisos firmados.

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
├── docs/                Guía del código y diagramas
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
| `eval extraction` · `eval recommendation` · `eval report` | Evals (`--tag` para comparar antes y después) |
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

- **Aislamiento entre empresas:** todas las tablas con datos de una empresa tienen Row-Level Security, y la app se conecta con un rol sin privilegios (`koti_app`). Un filtro olvidado en el código no expone datos de otra empresa.
- **Secretos:** las claves de Odoo y de IA se guardan cifradas (Fernet) con la llave maestra `KOTI_MASTER_KEY`.
- **Webhooks:** cada aviso va firmado con HMAC-SHA256 y lleva una marca de tiempo; los avisos de más de 5 minutos se rechazan.
- **Registro autónomo:** prueba de control (Koti llama de vuelta a ese Odoo con la clave recibida), límite de intentos por dirección y protección SSRF.
- **Mínimo privilegio en Odoo:** el usuario Koti solo tiene "Compras / Usuario" y nunca confirma órdenes.
- **Inyección de prompts:** las cotizaciones marcadas no se pueden recomendar.
- **Datos:** en los planes gratuitos de algunos proveedores de IA, el proveedor puede usar los datos para mejorar sus productos. Para datos reales, usa un plan de pago.

## Límites conocidos

- Koti necesita que Odoo pueda llegar a su API. Una revisión periódica (polling) para instalaciones cerradas está pendiente.
- Todavía no comprueba que un PDF sea de verdad una cotización, ni que su proveedor coincida con el de la RFQ.
- Proveedores de IA: Gemini y Groq. OpenAI y Claude están planeados sobre la misma capa.

## Cómo se construyó

Koti es un proyecto de aprendizaje, construido en seis etapas: extracción → historial y RAG → agente → evals → multiempresa → integración con Odoo. Cada etapa tiene su concepto, su diseño, su código, un ejercicio para romperlo y lo aprendido. Todo está en [PROJECT-PLAN.md](PROJECT-PLAN.md).

## Licencia

[MIT](LICENSE)
