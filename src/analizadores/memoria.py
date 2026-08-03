"""
Analizador 2/7 — vista Memoria (intervalo default 3s).

VmSize/VmRSS/VmData/VmStk/VmExe/VmLib/VmHWM/VmSwap salen de status.
Los page faults salen de stat. Los segmentos salen de maps.

POR QUE 3s Y NO 2s: leer /proc/<pid>/maps es CARO. Un proceso como el
servidor de VS Code tiene cientos de regiones mapeadas y hay que parsear
linea por linea. El costo escala con la cantidad de regiones, no con la
cantidad de procesos. Por eso este analizador respira mas lento que resumen.
"""

import procfs


def analizar(pids, medidor, verbose=False):
    procesos = {}

    for pid in pids:
        try:
            status = procfs.leer_status(pid)
            stat = procfs.leer_stat(pid)
        except (OSError, ValueError):
            continue

        # Un kernel thread no tiene espacio de usuario: kb_de_status devuelve
        # None y lo dejamos como None. 'no aplica' != 'cero'.
        procesos[pid] = {
            "pid": pid,
            "comm": stat["comm"],
            "vm_size": procfs.kb_de_status(status, "VmSize"),
            "vm_rss": procfs.kb_de_status(status, "VmRSS"),
            "vm_data": procfs.kb_de_status(status, "VmData"),
            "vm_stk": procfs.kb_de_status(status, "VmStk"),
            "vm_exe": procfs.kb_de_status(status, "VmExe"),
            "vm_lib": procfs.kb_de_status(status, "VmLib"),
            "vm_hwm": procfs.kb_de_status(status, "VmHWM"),
            "vm_swap": procfs.kb_de_status(status, "VmSwap"),
            # minflt: la pagina ya estaba en RAM, solo faltaba el mapeo.
            # majflt: hubo que ir al DISCO. Un majflt alto = el proceso
            #         esta swapeando o leyendo su ejecutable desde cero.
            "minflt": stat["minflt"],
            "majflt": stat["majflt"],
            "segmentos": procfs.leer_maps_agrupado(pid),
        }

    return {"procesos": procesos, "total": len(procesos)}
