# Few-shot frente a reentrenar un modelo (fine-tuning)

Las dos son formas de enseñarle a un modelo a hacer bien una tarea concreta, como extraer cotizaciones. Se diferencian en **dónde se pone el conocimiento**.

| | Few-shot | Fine-tuning (reentrenar) |
|---|---|---|
| Qué es | Poner ejemplos resueltos **dentro del prompt**, en cada llamada | Entrenar un modelo con cientos o miles de ejemplos; el conocimiento queda **en sus pesos** |
| Dónde vive aquí | `EXTRACTION_EXAMPLES` en [app/prompts.py](../app/prompts.py) | No lo hacemos |
| Cuántos ejemplos | 2 a 5 | Cientos como mínimo, con la respuesta correcta revisada por una persona |
| Costo de arranque | Cero: escribir los ejemplos | Preparar los datos, pagar el entrenamiento y volver a medir |
| Costo por llamada | **Sube**: los ejemplos se mandan cada vez (aquí unos 520 tokens más por cotización) | Baja: el prompt puede ser corto, y a veces sirve un modelo más pequeño y barato |
| Cambiar de opinión | Editar el texto y volver a correr los evals | Volver a entrenar |
| Cambiar de proveedor | Los ejemplos sirven con cualquier modelo | El modelo entrenado queda atado a ese proveedor |
| Cuándo conviene | Pocos casos difíciles, reglas que cambian, volumen bajo o medio | Volumen muy alto, formato muy estable y un prompt largo que ya no alcanza |

## Cómo se prueba en este proyecto

Por defecto la extracción **no** usa ejemplos (`EXTRACTION_FEW_SHOT=false` en `.env`). Para medir si ayudan se corre el mismo eval con otra etiqueta y se comparan los dos reportes:

```
.venv\Scripts\python -m app.cli eval extraction --tag base
.venv\Scripts\python -m app.cli eval extraction --few-shot --tag few-shot
.venv\Scripts\python -m app.cli eval report --tag base
.venv\Scripts\python -m app.cli eval report --tag few-shot
```

Lo que hay que mirar:

- **Precisión por campo.** ¿Sube en los campos difíciles (moneda ambigua, días hábiles, IVA incluido)? Sin ejemplos ya salió 84/84 en las 7 extracciones guardadas, así que puede que no haya nada que mejorar.
- **Costo.** Cada extracción manda unos 520 tokens más. Si la precisión no sube, los ejemplos solo cuestan.

## Dos trampas

1. **No sacar los ejemplos del set de prueba.** Si un ejemplo fuera la cotización de Vértice, el eval de Vértice saldría perfecto por memoria y no por comprensión. Por eso los ejemplos son de proveedores inventados que no están en `data/quotes`; una prueba automática lo vigila (`tests/test_evals.py`).
2. **No decidir con una sola corrida.** El modelo no responde siempre igual. Con un set pequeño, una diferencia de un campo puede ser suerte: hay que correr más de una vez antes de concluir.

## Conclusión para este proyecto

Con unas cuantas cotizaciones al día, el fine-tuning no compensa: cuesta más prepararlo que lo que ahorraría, y ataría el sistema a un proveedor. Lo razonable es reglas claras en el prompt, validación por código y, si los evals muestran un campo que falla seguido, un ejemplo few-shot para ese caso. El fine-tuning se reconsideraría con miles de cotizaciones al mes y formatos estables.
