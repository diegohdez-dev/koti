# Reporte de evals (guardadas)

Generado: 2026-12-14 14:39. Modelos usados: gemini-3.8-flash

## Extracción: precisión por campo

| Campo | Correctos |
|---|---|
| vendor_name | 7/7 (100%) |
| quote_number | 7/7 (100%) |
| quote_date | 7/7 (100%) |
| currency | 7/7 (100%) |
| prices_include_tax | 7/7 (100%) |
| items | 7/7 (100%) |
| subtotal | 7/7 (100%) |
| tax_amount | 7/7 (100%) |
| total | 7/7 (100%) |
| lead_time_days | 7/7 (100%) |
| lead_time_business_days | 7/7 (100%) |
| validity_days | 7/7 (100%) |

Total: 84/84 (100%) de los campos; 7/7 (100%) de las extracciones sin ningún error.

## Recomendación: acierto contra la decisión de una persona

Sin resultados todavía.

## Costo

- Tokens: 3,197 de entrada y 6,329 de salida.
- Costo teórico con precios de pago: 0.0261 USD (en el plan gratuito no se cobra; los embeddings no se cuentan).

- Por extracción: 0.003733 USD en promedio.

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
