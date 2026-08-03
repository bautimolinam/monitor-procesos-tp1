"""
Analizador 1/7 — vista Resumen (intervalo default 2s).
Estado, CPU%, RSS, cantidad de threads y comando de cada proceso.

Es el mas barato de los 7: solo stat + status + cmdline por proceso.
Por eso puede permitirse el intervalo mas corto.
"""

import procfs


def analizar(pids, medidor, verbose=False):
    procesos = {}

    for pid in pids:
        info = procfs.leer_proceso_basico(pid)
        if info is None:
            continue  # murio entre el listado y la lectura: caso esperado

        cpu = medidor.porcentaje(pid, info["jiffies_totales"])

        # Mandamos SOLO lo que la vista necesita. Los sub-dicts _stat y _status
        # pesan y viajan serializados por la Queue en cada tanda: incluirlos
        # seria pagar el pickle de 60 campos por proceso al pedo.
        procesos[pid] = {
            "pid": pid,
            "ppid": info["ppid"],
            "usuario": info["usuario"],
            "estado": info["estado"],
            "estado_desc": info["estado_desc"],
            "cpu": cpu,
            "rss_kb": info["rss_kb"],
            "vsz_kb": info["vsz_kb"],
            "threads": info["threads"],
            "nice": info["nice"],
            "comando": info["cmdline"] or info["comm"],
            "comm": info["comm"],
        }

    # Sin esto, el historial de jiffies crece para siempre con cada proceso
    # que muere: fuga de memoria lenta en un monitor que corre horas.
    medidor.olvidar_muertos(procesos.keys())

    return {"procesos": procesos, "total": len(procesos)}
