"""
Analizador 3/7 — vista File Descriptors (intervalo default 5s).

Cada entrada de /proc/<pid>/fd/ es un SYMLINK a lo que ese descriptor tiene
abierto. El tipo se infiere del destino: socket:[N], pipe:[N], /dev/pts/N...

POR QUE 5s: hay que hacer un readlink() por CADA descriptor de CADA proceso.
Un proceso con 500 fds son 500 syscalls. Ademas el listdir del directorio
ya requiere permisos: sin CAP_SYS_PTRACE, los procesos de otros usuarios
tiran PermissionError (por eso el docker-compose pide esa capability).

El limite de fds por proceso sube cuando el modo verbose esta activo
(toggle con SIGUSR2, dia 5).
"""

import procfs

LIMITE_NORMAL = 12
LIMITE_VERBOSE = 64


def analizar(pids, medidor, verbose=False):
    limite = LIMITE_VERBOSE if verbose else LIMITE_NORMAL
    procesos = {}

    for pid in pids:
        lista, total = procfs.leer_fds(pid, limite=limite)

        # total == 0 puede significar dos cosas distintas: el proceso no tiene
        # fds (imposible en la practica) o no tenemos permiso para verlos.
        # Lo distinguimos para no mentir en pantalla.
        conteo_por_tipo = {}
        for f in lista:
            conteo_por_tipo[f["tipo"]] = conteo_por_tipo.get(f["tipo"], 0) + 1

        procesos[pid] = {
            "pid": pid,
            "comm": procfs.leer_comm(pid),
            "total": total,
            "mostrados": len(lista),
            "accesible": total > 0 or len(lista) > 0,
            "lista": lista,
            "por_tipo": conteo_por_tipo,
        }

    return {"procesos": procesos, "total": len(procesos), "limite": limite}
