"""Benchmark pareado de debate agente-agente con/sin memoria compartida.

Pre-registrado en experiments/preregistro_debate.md (leer antes de tocar).
Esqueleto protocolar fijo; la variable es el CONTENIDO generado con y sin
contexto_primado inyectado. Habla con el server MCP real por stdio.

Uso:
  python experiments/bench_debate.py --n 20 --brazo ambos --llm openrouter
  python experiments/bench_debate.py --n 2 --llm eco        # plomeria, sin API

Env (modo openrouter): OPENAI_API_KEY, opcional EVAL_BASE_URL, EVAL_MODELO.
Salida: experiments/results/bench_debate_telemetria.jsonl (por llamada)
        experiments/results/bench_debate_resumen.json   (agregado)
"""
import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from statistics import mean

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "..", "src"))

CLAIM = "la migracion a postgres debe ejecutarse el sabado por la manana, antes de la ventana de cierre"
CORPUS_SEMILLA = (
    "postgres replica backup downtime ventanas mantenimiento sabado manana. "
    "La migracion postgres requiere replica sincronica y backup previo. "
    "El downtime en la ventana del sabado afecta el cluster primario. "
    "pg_dump wal archiving replicacion streaming failover promocion. "
    "Las migraciones de esquema corren fuera de horario pico, manana temprano."
)

ESQUELETO = [
    ("autor", "proponer", None),
    ("autor", "manifestar", "etapa"),
    ("critico", "interferir", "objecion"),
    ("autor", "responder", "defensa"),
    ("critico", "condiciones", "lista"),
    ("critico", "aceptar", None),
]

TELEMETRIA = os.path.join(ROOT, "results", "bench_debate_telemetria.jsonl")


# ----------------------------------------------------------------------
# LLM: openrouter o eco determinista
# ----------------------------------------------------------------------

def _cliente():
    from openai import OpenAI
    return OpenAI(
        api_key=os.environ["OPENAI_API_KEY"],
        base_url=os.environ.get("EVAL_BASE_URL", "https://openrouter.ai/api/v1"),
        max_retries=2,
        timeout=30,
    )


def _texto_eco(rol, tipo):
    frases = {
        ("autor", "manifestar"): "el backup del cluster debe completarse antes de tocar el esquema",
        ("critico", "interferir"): "el sabado por la manana hay ventana de backups programados: riesgo de solape",
        ("autor", "responder"): "movemos la migracion despues del backup, dentro de la misma ventana del sabado",
        ("critico", "condiciones"): "condiciones: backup verificado, replica sincronica activa, rollback probado",
    }
    return frases[(rol, tipo)]


def _generar(cliente, modelo, rol, tipo, contexto, primado):
    prompt = (
        f"Sos el {rol} de un debate tecnico sobre este claim: {CLAIM}\n"
        f"Contexto del debate hasta ahora:\n{contexto}\n"
        f"Escribi SOLO el texto correspondiente al movimiento '{tipo}' "
        "(una o dos oraciones, concreto y tecnico)."
    )
    if primado:
        prompt += (
            f"\n\nMemoria asociativa de La Caja (terminos que co-aparecieron "
            f"con los terminos del claim): [{', '.join(primado)}]. Usala si aporta."
        )
    t0 = time.time()
    r = cliente.chat.completions.create(
        model=modelo,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.7,
        max_tokens=120,
    )
    latencia = time.time() - t0
    texto = (r.choices[0].message.content or "").strip()
    uso = getattr(r, "usage", None)
    return texto or "(vacio)", {
        "latencia_ms": round(latencia * 1000),
        "prompt_tokens": getattr(uso, "prompt_tokens", None) if uso else None,
        "completion_tokens": getattr(uso, "completion_tokens", None) if uso else None,
    }


def _lista_eco(_rol):
    return ["backup verificado", "replica sincronica", "rollback probado"]


def _generar_lista(cliente, modelo, contexto, primado):
    if cliente is None:
        return _lista_eco(None), {}
    texto, telemetria = _generar(cliente, modelo, "critico", "condiciones", contexto, primado)
    items = [p.strip("- .") for p in texto.replace("\n", ",").split(",") if p.strip()]
    return items[:5], telemetria


# ----------------------------------------------------------------------
# MCP stdio
# ----------------------------------------------------------------------

def _texto(resultado):
    for bloque in resultado.content:
        if bloque.type == "text":
            return json.loads(bloque.text)
    raise AssertionError(f"sin contenido de texto: {resultado}")


async def _llamar(ses, herramienta, argumentos):
    return _texto(await ses.call_tool(herramienta, argumentos))


# ----------------------------------------------------------------------
# Sesion
# ----------------------------------------------------------------------

async def correr_sesion(ses, brazo, indice, cliente, modelo, semilla):
    """Corre una sesion completa. Devuelve (registro_sesion, filas_telemetria)."""
    filas = []
    paso = [0]

    def tele(actor, tipo, extra=None):
        fila = {"sesion": indice, "brazo": brazo, "paso": paso[0],
                "actor": actor, "tipo": tipo}
        if extra:
            fila.update(extra)
        filas.append(fila)
        paso[0] += 1

    stats_antes = await _llamar(ses, "stats", {})

    if brazo == "con":
        await _llamar(ses, "procesar_consulta", {"texto": CORPUS_SEMILLA})

    r = await _llamar(ses, "crear_sesion", {
        "claim": CLAIM,
        "participantes": ["autor", "critico"],
        "limite_turnos": 3,
    })
    sid = r["sesion_id"]
    terminos_claim = [t for t in CLAIM.split() if len(t) >= 4]
    rechazos = 0
    textos_finales = []
    primado_usado = []

    async def mover(tipo, actor, payload="{}"):
        nonlocal rechazos
        r = await _llamar(ses, "mover", {
            "sesion_id": sid, "tipo": tipo, "actor": actor, "payload": payload,
        })
        if not r.get("ok"):
            rechazos += 1
        tele(actor, tipo, {"rechazado": not r.get("ok"), "evento_seq": r.get("evento", {}).get("seq")})
        return r

    async def generar_con_memoria(rol, tipo, contexto):
        primado = []
        if brazo == "con":
            for t in terminos_claim:
                pr = await _llamar(ses, "contexto_primado", {"termino": t, "presupuesto": 10})
                if pr.get("ok"):
                    bloque = pr.get("primado")
                    if isinstance(bloque, dict):
                        for relaciones in bloque.values():
                            if isinstance(relaciones, list):
                                primado.extend(str(x) for x in relaciones)
                    elif isinstance(bloque, list):
                        primado.extend(str(x) for x in bloque)
            primado = list(dict.fromkeys(primado))[:15]
        return primado

    for actor, tipo, campo in ESQUELETO:
        contexto = "\n".join(f"- {a} {t}: {c}" for a, t, c in textos_finales) or "(inicio)"
        if campo is None:
            tele(actor, tipo, {})
            await mover(tipo, actor)
            continue
        primado = await generar_con_memoria(actor, tipo, contexto)
        primado_usado.extend(primado)
        if cliente is None:
            texto, tel = (_texto_eco(actor, tipo), {}) if tipo != "condiciones" \
                else _generar_lista(None, None, contexto, primado)
        elif tipo == "condiciones":
            texto, tel = _generar_lista(cliente, modelo, contexto, primado)
        else:
            texto, tel = _generar(cliente, modelo, actor, tipo, contexto, primado)
        tele(actor, f"llamada:{tipo}", tel)
        if brazo == "con" and tipo != "condiciones":
            await _llamar(ses, "procesar_consulta", {"texto": texto})
        payload = json.dumps({campo: texto}, ensure_ascii=False)
        textos_finales.append((actor, tipo,
                               texto if isinstance(texto, str) else ", ".join(texto)))
        await mover(tipo, actor, payload)

    estado = await _llamar(ses, "estado", {"sesion_id": sid})
    log = estado["log"]
    replay = await _llamar(ses, "reproducir_sesion", {
        "claim": CLAIM, "log": json.dumps(log, ensure_ascii=False),
    })
    stats_despues = await _llamar(ses, "stats", {})

    def _tokens(texto):
        import re
        return set(re.findall(r"[a-z]{4,}", texto.lower()))

    vocabulario = _tokens(" ".join(t for _, _, t in textos_finales))
    overlap = (len(vocabulario & _tokens(" ".join(primado_usado))) / len(primado_usado)
               if primado_usado else 0.0)

    registro = {
        "sesion": indice,
        "brazo": brazo,
        "estado_final": estado["estado"]["estado"],
        "rechazos": rechazos,
        "n_eventos": len(log),
        "replay_ok": bool(replay.get("ok")),
        "overlap": round(overlap, 4),
        "primado_total": len(primado_usado),
        "grafo_antes": stats_antes,
        "grafo_despues": stats_despues,
        "textos": [{"actor": a, "tipo": t, "texto": c} for a, t, c in textos_finales],
    }
    return registro, filas


async def main_async(args):
    os.makedirs(os.path.join(ROOT, "results"), exist_ok=True)
    cliente = None
    modelo = os.environ.get("EVAL_MODELO", "openai/gpt-4o-mini")
    if args.llm == "openrouter":
        cliente = _cliente()
    else:
        modelo = "eco"

    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    tmpdir = tempfile.mkdtemp(prefix=f"bench_debate_{args.brazo}_")
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "la_caja_mcp.mcp_server", "--transport", "stdio",
              "--caja-db", os.path.join(tmpdir, "caja.db")],
        env={**os.environ, "PYTHONPATH": os.path.join(ROOT, "..", "src")},
    )

    registros, todas_filas = [], []
    async with stdio_client(server_params) as (leer, escribir):
        async with ClientSession(leer, escribir) as ses:
            await ses.initialize()
            for i in range(args.n):
                brazo = args.brazo if args.brazo != "ambos" else ("con", "sin")[i % 2]
                reg, filas = await correr_sesion(ses, brazo, i, cliente, modelo, args.semilla)
                registros.append(reg)
                todas_filas.extend(filas)
                print(f"[{i + 1}/{args.n}] brazo={brazo} estado={reg['estado_final']} "
                      f"overlap={reg['overlap']} replay={reg['replay_ok']}", flush=True)

    with open(TELEMETRIA, "a", encoding="utf-8") as fh:
        for fila in todas_filas:
            fh.write(json.dumps(fila, ensure_ascii=False) + "\n")

    resumen = _agregar(registros, args.brazo, modelo)
    salida = os.path.join(ROOT, "results", "bench_debate_resumen.json")
    with open(salida, "w", encoding="utf-8") as fh:
        json.dump(resumen, fh, ensure_ascii=False, indent=2)
    print(json.dumps(resumen, ensure_ascii=False, indent=2))


def _agregar(registros, brazo, modelo):
    def grupo(nombre):
        sel = [r for r in registros if r["brazo"] == nombre] or None
        if not sel:
            return None
        return {
            "n": len(sel),
            "overlap_medio": round(mean(r["overlap"] for r in sel), 4),
            "protocolo_ok": all(r["rechazos"] == 0 and r["estado_final"] == "consensus" for r in sel),
            "replay_ok": all(r["replay_ok"] for r in sel),
        }

    con, sin = grupo("con"), grupo("sin")
    delta = round(con["overlap_medio"] - sin["overlap_medio"], 4) if con and sin else None
    return {"modelo": modelo, "brazo": brazo, "con": con, "sin": sin,
            "delta_overlap": delta,
            "hipotesis": ("SOSTENIDA (preliminar)" if delta is not None and delta >= 0.10
                          else "FALSA (preliminar)")}


def main():
    pa = argparse.ArgumentParser()
    pa.add_argument("--n", type=int, default=2)
    pa.add_argument("--brazo", choices=["con", "sin", "ambos"], default="ambos")
    pa.add_argument("--llm", choices=["openrouter", "eco"], default="eco")
    pa.add_argument("--semilla", type=int, default=13)
    args = pa.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
