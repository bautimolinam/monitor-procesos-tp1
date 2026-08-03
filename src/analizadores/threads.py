"""
Analizador 4/7 — vista Threads / LWPs (intervalo default 2s).

En Linux un thread ES un proceso (un Lightweight Process) que comparte el
espacio de memoria con sus hermanos. Por eso vive en /proc/<pid>/task/<tid>/
con exactamente los mismos archivos que un proceso: stat, status, comm.

  PID = identificador del PROCESO (el grupo de threads)
  TID = identificador de cada THREAD

El thread principal siempre tiene TID == PID. Un proceso monothread tiene
una sola entrada en task/.

El CPU% se mide POR THREAD, con la misma tecnica de delta de jiffies pero
usando (pid, tid) como clave del medidor.
"""

import procfs

# Leer status de cada thread de cada proceso es lo mas caro del TP.
# Acotamos los threads por proceso para que un navegador con 200 threads
# no nos coma el intervalo entero.
MAX_THREADS_NORMAL = 16
MAX_THREADS_VERBOSE = 64


def analizar(pids, medidor, verbose=False):
    tope = MAX_THREADS_VERBOSE if verbose else MAX_THREADS_NORMAL
    procesos = {}
    claves_vivas = []
    total_threads = 0

    for pid in pids:
        tids = procfs.listar_tids(pid)
        if not tids:
            continue
        total_threads += len(tids)

        hilos = []
        for tid in tids[:tope]:
            try:
                st = procfs.leer_stat(pid, tid=tid)
            except (OSError, ValueError):
                continue  # el thread termino mientras lo leiamos

            clave = (pid, tid)
            claves_vivas.append(clave)
            cpu = medidor.porcentaje(clave, st["jiffies_totales"])

            try:
                stt = procfs.leer_status(pid, tid=tid)
            except (OSError, ValueError):
                stt = {}

            hilos.append({
                "tid": tid,
                "principal": tid == pid,      # el thread principal
                "nombre": procfs.leer_comm(pid, tid=tid),
                "estado": st["estado"],
                "cpu": cpu,
                "procesador": st["processor"],
                # voluntary: el thread SE DURMIO solo (pidio I/O, espero un lock).
                # nonvoluntary: el SCHEDULER se lo saco porque se le acabo el
                #               quantum. Muchos involuntarios = CPU-bound.
                "ctx_vol": stt.get("voluntary_ctxt_switches", "0"),
                "ctx_invol": stt.get("nonvoluntary_ctxt_switches", "0"),
            })

        procesos[pid] = {
            "pid": pid,
            "comm": procfs.leer_comm(pid),
            "cantidad": len(tids),
            "mostrados": len(hilos),
            "hilos": hilos,
        }

    medidor.olvidar_muertos(claves_vivas)

    return {"procesos": procesos, "total": len(procesos),
            "threads_totales": total_threads}
