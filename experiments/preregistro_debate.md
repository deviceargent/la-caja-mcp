# Pre-registro: benchmark pareado de debate con/sin memoria compartida

**Fecha de registro:** 2026-08-24 (antes de la primera corrida real).
**Harness:** `experiments/bench_debate.py`. Extiende `interrupcion_etapas.py`
(mismo mecanismo de interrupción al medio del razonamiento) agregando los
dos brazos pareados y telemetría.

## Pregunta

¿La memoria asociativa de La Caja, expuesta por MCP como medio compartido,
mejora la calidad del contenido de un debate agente-agente (no solo su
mecánica protocolar, ya cubierta por los 31 tests y el harness de etapas)?

## Diseño

Esqueleto protocolar FIJO por sesión (la variable bajo estudio es el
contenido, no la selección de movimientos):

```
proponer(autor) -> manifestar(etapa1) -> interferir(critico)
-> responder(autor) -> condiciones(critico) -> aceptar(critico) => consensus
```

- **Brazo CON**: antes de cada generación textual se inyecta en el prompt
  `contexto_primado` de los términos del claim; cada texto emitido se
  ingiere en la caja (`procesar_consulta`) — memoria compartida que crece
  CON el debate.
- **Brazo SIN**: cero llamadas a memoria; mismos prompts sin bloque de primado.
- Mismo modelo, temperature 0.7, misma semilla de orden, n >= 20 sesiones
  por brazo. Modo `--llm eco` (agente determinista sin API) para validar
  plomería; los datos reales usan OpenRouter.

Claim/corpus: migración postgres (mismo dominio que `interrupcion_etapas`),
corpus semilla de co-ocurrencias realistas cargado al server efímero.

## Métricas (se reportan todas)

Primaria (objetiva):
- `overlap`: fracción de términos primados que reaparecen literalmente en
  objeción + defensa + condiciones. Hipótesis: overlap_CON - overlap_SIN
  >= 0.10, test de signo bilateral p < 0.05.

Secundarias:
- ok_protocolo: secuencia canónica completa sin rechazos de la máquina
  de estados.
- ok_replay: `reproducir_sesion` reconstruye consensus con n_eventos igual.
- overhead: tokens de prompt extra y latencia añadida por el primado.
- crecimiento del grafo durante la sesión (stats delta).

## Falsación

La hipótesis queda FALSA si overlap_CON <= overlap_SIN + 0.05 o si el
overhead de tokens duplica el costo del debate sin mejora medible.
Cualquier resultado se publica, incluido el negativo.
