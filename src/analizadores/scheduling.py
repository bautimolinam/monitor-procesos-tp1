"""
Analizador 6/7 — vista Scheduling (intervalo default 10s).

  nice     : -20 (mas prioridad) .. +19 (menos). Solo root puede bajarlo.
  priority : lo que el kernel calcula. Para SCHED_OTHER es 20 + nice.
             Para tiempo real se muestra como negativo.
  policy   : SCHED_OTHER  -> el scheduler normal (CFS). Reparte por peso.
             SCHED_FIFO   -> tiempo real. Corre hasta que se bloquea o cede.
                             NO tiene quantum: puede colgar el sistema.
             SCHED_RR     -> igual que FIFO pero con quantum (round robin).
             SCHED_BATCH  -> para procesos no interactivos.
             SCHED_IDLE   -> corre solo si no hay nada mas que hacer.
  affinity : en que cores puede correr (Cpus_allowed_list).

CONTEXT SWITCHES, la pregunta que anticipa el enunciado:
  voluntary    -> el proceso SE DURMIO solo: pidio I/O, espero un lock, hizo
                  sleep(). Cedio la CPU porque no tenia nada que hacer.
  nonvoluntary -> el SCHEDULER se lo saco a la fuerza: se le acabo el quantum
                  o llego algo de mas prioridad.
  Un proceso CPU-bound tiene MUCHOS involuntarios (nunca cede solo, siempre
  lo desalojan). Un proceso I/O-bound tiene muchos voluntarios.

POR QUE 10s: nice, policy y affinity son practicamente estaticos.
"""

import procfs


def analizar(pids, medidor, verbose=False):
    procesos = {}

    for pid in pids:
        try:
            stat = procfs.leer_stat(pid)
            status = procfs.leer_status(pid)
        except (OSError, ValueError):
            continue

        vol = procfs._a_int(status.get("voluntary_ctxt_switches", "0"))
        invol = procfs._a_int(status.get("nonvoluntary_ctxt_switches", "0"))
        total_cs = vol + invol

        procesos[pid] = {
            "pid": pid,
            "comm": stat["comm"],
            "nice": stat["nice"],
            "priority": stat["priority"],
            "policy": stat["policy_nombre"],
            "rt_priority": stat["rt_priority"],
            "afinidad": status.get("Cpus_allowed_list", "?"),
            "procesador": stat["processor"],
            "ctx_vol": vol,
            "ctx_invol": invol,
            # Proporcion de desalojos forzados: cerca de 1 => CPU-bound.
            "ratio_invol": (invol / total_cs) if total_cs else None,
            "utime_s": stat["utime"] / procfs.JIFFIES_POR_SEGUNDO,
            "stime_s": stat["stime"] / procfs.JIFFIES_POR_SEGUNDO,
            # SID = sesion (atada al terminal). PGID = grupo de procesos
            # (a quien le llega el Ctrl+C). Ver man 5 proc: son los campos
            # 5 y 6 de stat, NO el 6 y 7 como dice el enunciado.
            "sid": stat["sid"],
            "pgid": stat["pgid"],
        }

    return {"procesos": procesos, "total": len(procesos)}
