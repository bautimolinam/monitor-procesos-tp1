"""
Analizador 5/7 — vista Senales (intervalo default 10s).

Las 5 mascaras de /proc/<pid>/status son hexadecimales de 64 bits donde
el bit N representa la senal N+1 (no existe la senal 0).

  SigBlk = BLOQUEADAS. El proceso pidio no recibirlas ahora; quedan
           PENDIENTES y se entregan cuando las desbloquee.
  SigIgn = IGNORADAS. Se descartan al momento de entregarse. No se acumulan.
  SigCgt = CON HANDLER propio instalado (signal.signal / sigaction).
  SigPnd = pendientes de ESTE THREAD.
  ShdPnd = pendientes del PROCESO entero (shared, cualquier thread las toma).

Diferencia clave para el final: bloquear != ignorar. Una senal bloqueada
se entrega despues; una ignorada se pierde para siempre.

SIGKILL (9) y SIGSTOP (19) NUNCA pueden aparecer en SigBlk, SigIgn ni
SigCgt: el kernel prohibe bloquearlas, ignorarlas o capturarlas. Es lo que
garantiza que siempre se pueda matar un proceso.

POR QUE 10s: estas mascaras casi nunca cambian. Un proceso instala sus
handlers al arrancar y no los toca mas. Refrescar esto cada 2s seria
quemar CPU para releer datos identicos.
"""

import procfs

NO_BLOQUEABLES = {"SIGKILL", "SIGSTOP"}


def analizar(pids, medidor, verbose=False):
    procesos = {}

    for pid in pids:
        try:
            status = procfs.leer_status(pid)
        except (OSError, ValueError):
            continue

        sen = procfs.senales_de_status(status)

        # Chequeo de consistencia: si SIGKILL o SIGSTOP aparecieran aca,
        # nuestro decodificador de bits estaria mal.
        anomalia = None
        for grupo in ("bloqueadas", "ignoradas", "con_handler"):
            malas = NO_BLOQUEABLES.intersection(sen[grupo])
            if malas:
                anomalia = f"{sorted(malas)} en {grupo} (imposible)"

        procesos[pid] = {
            "pid": pid,
            "comm": procfs.leer_comm(pid),
            "bloqueadas": sen["bloqueadas"],
            "ignoradas": sen["ignoradas"],
            "con_handler": sen["con_handler"],
            "pendientes_hilo": sen["pendientes_hilo"],
            "pendientes_proceso": sen["pendientes_proceso"],
            "crudas": sen["_crudas"],
            "anomalia": anomalia,
        }

    return {"procesos": procesos, "total": len(procesos)}
