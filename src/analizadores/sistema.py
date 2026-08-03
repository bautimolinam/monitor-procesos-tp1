"""
Analizador 7/7 — vista Sistema global (intervalo default 2s).

Es el unico que NO produce un dict por proceso: produce agregados.

EL ESTADO PREVIO DE /proc/stat:
para sacar el % de CPU global hay que restar dos lecturas consecutivas,
igual que con los procesos. Guardamos la lectura anterior en una variable
de modulo. Eso funciona porque este analizador ES UN PROCESO: el modulo se
carga una vez y la variable vive en SU memoria privada, aislada del resto.
Con threads esto seria un recurso compartido y necesitaria un lock.
"""

import time

import procfs

_cpu_previo = {}      # memoria privada de este proceso


def analizar(pids, medidor, verbose=False):
    global _cpu_previo

    glob = procfs.leer_stat_global()
    mem = procfs.leer_meminfo()
    carga = procfs.leer_loadavg()
    arriba = procfs.leer_uptime()

    # --- CPU global y por core, por delta ---
    cpus = {}
    for nombre, actual in glob["cpus"].items():
        cpus[nombre] = procfs.porcentaje_cpu_global(actual, _cpu_previo.get(nombre))
    _cpu_previo = glob["cpus"]

    # --- Conteo por estado, zombies y threads totales ---
    por_estado = {}
    zombies = []
    threads_totales = 0
    consumo = []

    for pid in pids:
        try:
            st = procfs.leer_stat(pid)
        except (OSError, ValueError):
            continue
        por_estado[st["estado"]] = por_estado.get(st["estado"], 0) + 1
        threads_totales += st["num_threads"]
        if st["estado"] == "Z":
            # Un zombie es un proceso que TERMINO pero cuyo padre todavia no
            # llamo a wait(). No consume CPU ni memoria: solo ocupa una
            # entrada en la tabla de procesos para guardar su codigo de salida.
            zombies.append({"pid": pid, "comm": st["comm"], "ppid": st["ppid"]})

        cpu = medidor.porcentaje(pid, st["jiffies_totales"])
        consumo.append({
            "pid": pid, "comm": st["comm"],
            "cpu": cpu, "rss_kb": st["rss_paginas"] * procfs.TAM_PAGINA // 1024,
        })

    medidor.olvidar_muertos([c["pid"] for c in consumo])

    top_cpu = sorted(consumo, key=lambda x: x["cpu"] if x["cpu"] is not None else -1,
                     reverse=True)[:3]
    top_mem = sorted(consumo, key=lambda x: x["rss_kb"], reverse=True)[:3]

    mem_total = mem.get("MemTotal", 0)
    mem_disp = mem.get("MemAvailable", 0)
    swap_total = mem.get("SwapTotal", 0)
    swap_libre = mem.get("SwapFree", 0)

    return {
        "cpu": cpus.get("cpu"),
        "cpu_por_core": {k: v for k, v in cpus.items() if k != "cpu"},
        "cores": len(cpus) - 1,
        "memoria": {
            "total_kb": mem_total,
            "disponible_kb": mem_disp,
            "usada_kb": mem_total - mem_disp,
            "libre_kb": mem.get("MemFree", 0),
            "buffers_kb": mem.get("Buffers", 0),
            "cached_kb": mem.get("Cached", 0),
            "swap_total_kb": swap_total,
            "swap_usada_kb": swap_total - swap_libre,
            "porcentaje": (100.0 * (mem_total - mem_disp) / mem_total) if mem_total else 0.0,
        },
        # OJO: en Linux el load average NO es "uso de CPU". Cuenta procesos
        # en R y tambien en D (bloqueados en I/O no interrumpible). Una
        # maquina con el disco saturado puede tener load 20 y CPU al 5%.
        "carga": carga,
        "uptime_s": arriba["uptime"],
        "boot_epoch": glob["btime"],
        "boot_texto": time.strftime("%Y-%m-%d %H:%M:%S",
                                    time.localtime(glob["btime"])) if glob["btime"] else "?",
        "procesos_totales": len(pids),
        "por_estado": por_estado,
        "threads_totales": threads_totales,
        "zombies": zombies,
        "procesos_creados_desde_boot": glob["procesos_creados"],
        "ctx_switches_globales": glob["ctxt"],
        "procs_running": glob["procs_running"],
        "procs_blocked": glob["procs_blocked"],
        "top_cpu": top_cpu,
        "top_mem": top_mem,
    }
