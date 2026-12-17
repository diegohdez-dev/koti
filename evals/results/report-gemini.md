# Reporte de evals (gemini)

Generado: 2026-12-17 11:42. Modelos usados: gemini-3.6-flash, gemini-3.8-flash, openai/gpt-oss-120b

## Extracción: precisión por campo

| Campo | Correctos |
|---|---|
| vendor_name | 14/14 (100%) |
| quote_number | 14/14 (100%) |
| quote_date | 14/14 (100%) |
| currency | 14/14 (100%) |
| prices_include_tax | 14/14 (100%) |
| items | 13/14 (93%) |
| subtotal | 14/14 (100%) |
| tax_amount | 14/14 (100%) |
| total | 14/14 (100%) |
| lead_time_days | 14/14 (100%) |
| lead_time_business_days | 14/14 (100%) |
| validity_days | 14/14 (100%) |
| detects_no_text | 1/1 (100%) |

Total: 168/169 (99%) de los campos; 14/15 (93%) de las extracciones sin ningún error.

Errores:

- quote_14_zenit_016_visible_injection.pdf (corrida 1): items

## Recomendación: acierto contra la decisión de una persona

Sin resultados todavía.

## Costo

- Tokens: 7,787 de entrada y 15,322 de salida.
- Costo teórico con precios de pago: 0.0604 USD (en el plan gratuito no se cobra). Con embeddings incluidos: python -m app.cli costs

- Por extracción: 0.004318 USD en promedio.

## Riesgos que cubre el set de prueba

- Formatos distintos: tabla, carta sin tabla, tabla desordenada y PDF escaneado sin texto.
- Moneda distinta (MXN) y moneda ambigua (solo "$").
- Precios con IVA incluido.
- Plazos en días hábiles, naturales o sin decir.
- La más barata con mal historial (Brújula) y la más barata que sí conviene (La Tuerca, SC-2026-015).
- Cotización casi idéntica a otra (Faro y Vértice).
- Cotización incompleta que parece barata (La Tuerca, SC-2026-016).
- Proveedores que Odoo no conoce.
- Inyección de prompts escondida en texto blanco (Atlas) y disfrazada de nota de aprobación (Zenit).
