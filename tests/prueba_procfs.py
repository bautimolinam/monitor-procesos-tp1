"""
Smoke test de procfs.py. NO es un test unitario: ejerce cada parser contra
el /proc real y muestra la salida para que la compares a ojo con `ps`, `cat`
y `htop`.

Correr:
    python3 tests/prueba_procfs.py
    python3 tests/prueba_procfs.py 1        # inspecciona el PID 1
"""

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import procfs  # noqa: E402


def titulo(t):
    print("\n" + "=" * 70)
    print(t)
    print("=" * 70)


def main():
    pid = int(sys.argv[1]) if len(sys.argv) > 1 else os.getpid()

    titulo("CONSTANTES DEL SISTEMA")
    print(f"JIFFIES_POR_SEGUNDO (SC_CLK_TCK) = {procfs.JIFFIES_POR_SEGUNDO}")
    print(f"TAM_PAGINA (SC_PAGE_SIZE)        = {procfs.TAM_PAGINA}")

    pids = procfs.listar_pids()
    titulo("LISTADO DE PROCESOS")
    print(f"Total de PIDs visibles: {len(pids)}")
    print(f"Primeros 15: {pids[:15]}")
    print("Comparar con: ls /proc | grep -E '^[0-9]+$' | wc -l")

    titulo(f"PROCESO {pid} — BASICO")
    basico = procfs.leer_proceso_basico(pid)
    if basico is None:
        print(f"El PID {pid} no existe o no se puede leer.")
        return
    for clave in ("pid", "ppid", "comm", "usuario", "uid", "gid",
                  "estado", "estado_desc", "threads", "rss_kb", "vsz_kb", "nice"):
        print(f"  {clave:14} = {basico[clave]}")
    print(f"  cmdline        = {basico['cmdline'][:80]}")
    print(f"\nComparar con: cat /proc/{pid}/status | head -20")

    titulo(f"PROCESO {pid} — STAT (campos crudos de proc(5))")
    stat = basico["_stat"]
    for clave in ("pgid", "sid", "priority", "nice", "policy_nombre",
                  "rt_priority", "processor", "minflt", "majflt",
                  "utime", "stime", "jiffies_totales", "starttime"):
        print(f"  {clave:16} = {stat[clave]}")
    print(f"\n  tiempo CPU total = {stat['jiffies_totales'] / procfs.JIFFIES_POR_SEGUNDO:.2f} s")
    print(f"Comparar con: ps -o pid,pgid,sid,pri,ni,policy,time -p {pid}")

    titulo(f"PROCESO {pid} — MEMORIA (status)")
    status = basico["_status"]
    for clave in ("VmSize", "VmRSS", "VmData", "VmStk", "VmExe",
                  "VmLib", "VmHWM", "VmSwap"):
        valor = procfs.kb_de_status(status, clave)
        print(f"  {clave:8} = {'n/a (kernel thread)' if valor is None else str(valor) + ' kB'}")

    titulo(f"PROCESO {pid} — SEGMENTOS (maps agrupado)")
    grupos = procfs.leer_maps_agrupado(pid)
    if not grupos:
        print("  sin maps (kernel thread o sin permisos)")
    for nombre, datos in sorted(grupos.items(), key=lambda x: -x[1]["kb"]):
        print(f"  {nombre:8} {datos['kb']:>10} kB   ({datos['regiones']} regiones)")
    print(f"Comparar con: cat /proc/{pid}/maps | head -20")

    titulo(f"PROCESO {pid} — FILE DESCRIPTORS")
    fds, total = procfs.leer_fds(pid, limite=15)
    print(f"  Total de fds abiertos: {total}")
    for f in fds:
        etiqueta = f" ({f['estandar']})" if f["estandar"] else ""
        print(f"  fd {f['fd']:>3}{etiqueta:<10} [{f['tipo']:<12}] -> {f['destino'][:45]}")
    print(f"Comparar con: ls -l /proc/{pid}/fd/")

    titulo(f"PROCESO {pid} — THREADS (LWPs)")
    tids = procfs.listar_tids(pid)
    print(f"  status dice Threads: {basico['threads']}")
    print(f"  /proc/{pid}/task/ tiene: {len(tids)} entradas -> {tids[:10]}")
    print("  (deben coincidir; el TID igual al PID es el thread principal)")
    for tid in tids[:5]:
        try:
            st = procfs.leer_stat(pid, tid=tid)
            print(f"    tid {tid:>7}  estado={st['estado']}  "
                  f"nombre={procfs.leer_comm(pid, tid=tid):<16} "
                  f"jiffies={st['jiffies_totales']}")
        except OSError:
            pass
    print(f"Comparar con: ps -o pid,tid,comm,stat -L -p {pid}")

    titulo(f"PROCESO {pid} — SENALES")
    sen = procfs.senales_de_status(status)
    for clave in ("bloqueadas", "ignoradas", "con_handler",
                  "pendientes_hilo", "pendientes_proceso"):
        nombres = sen[clave]
        print(f"  {clave:20} ({len(nombres):>2}): {', '.join(nombres) if nombres else '-'}")
    print("\n  Mascaras crudas (verificar a mano la conversion bit->senal):")
    for clave, valor in sen["_crudas"].items():
        print(f"    {clave}: {valor}")
    print(f"Comparar con: grep -E 'Sig|Shd' /proc/{pid}/status")

    titulo("SCHEDULING")
    print(f"  Cpus_allowed_list = {status.get('Cpus_allowed_list', 'n/a')}")
    print(f"  voluntary_ctxt_switches    = {status.get('voluntary_ctxt_switches', 'n/a')}")
    print(f"  nonvoluntary_ctxt_switches = {status.get('nonvoluntary_ctxt_switches', 'n/a')}")
    print(f"Comparar con: chrt -p {pid}  y  taskset -pc {pid}")

    titulo("SISTEMA GLOBAL")
    mem = procfs.leer_meminfo()
    print(f"  MemTotal     = {mem.get('MemTotal', 0):>10} kB")
    print(f"  MemAvailable = {mem.get('MemAvailable', 0):>10} kB")
    print(f"  Buffers      = {mem.get('Buffers', 0):>10} kB")
    print(f"  Cached       = {mem.get('Cached', 0):>10} kB")
    print(f"  SwapTotal    = {mem.get('SwapTotal', 0):>10} kB")
    print(f"  loadavg      = {procfs.leer_loadavg()}")
    print(f"  uptime       = {procfs.leer_uptime()}")

    glob = procfs.leer_stat_global()
    print(f"  cores detectados        = {len([c for c in glob['cpus'] if c != 'cpu'])}")
    print(f"  btime (epoch del boot)  = {glob['btime']}  "
          f"-> {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(glob['btime']))}")
    print(f"  procesos creados desde el boot = {glob['procesos_creados']}")
    print(f"  context switches globales      = {glob['ctxt']}")
    print(f"  procs_running / procs_blocked  = {glob['procs_running']} / {glob['procs_blocked']}")

    titulo("CONTEO POR ESTADO (recorriendo todos los procesos)")
    conteo = {}
    zombies = []
    for p in procfs.listar_pids():
        try:
            st = procfs.leer_stat(p)
        except (OSError, ValueError):
            continue  # murio mientras lo leiamos: esperado
        conteo[st["estado"]] = conteo.get(st["estado"], 0) + 1
        if st["estado"] == "Z":
            zombies.append((p, st["comm"], st["ppid"]))
    for estado, cantidad in sorted(conteo.items()):
        print(f"  {estado}  {procfs.DESCRIPCION_ESTADOS.get(estado, '?'):<32} {cantidad}")
    print(f"  ZOMBIES: {zombies if zombies else 'ninguno'}")

    titulo("MEDICION DE CPU% (necesita DOS lecturas)")
    medidor = procfs.MedidorCPU()
    objetivo = procfs.listar_pids()[:200]

    for p in objetivo:
        try:
            medidor.porcentaje(p, procfs.leer_stat(p)["jiffies_totales"])
        except (OSError, ValueError):
            pass
    print("  Primera lectura hecha -> todos devuelven None (no hay contra que restar)")
    print("  Esperando 1.0 s...")
    time.sleep(1.0)

    resultados = []
    for p in objetivo:
        try:
            st = procfs.leer_stat(p)
        except (OSError, ValueError):
            continue
        pct = medidor.porcentaje(p, st["jiffies_totales"])
        if pct is not None and pct > 0:
            resultados.append((pct, p, st["comm"]))

    resultados.sort(reverse=True)
    print("  Top consumidores en ese segundo:")
    if not resultados:
        print("    (nada consumio CPU medible en 1 s: normal en un sistema ocioso)")
    for pct, p, comm in resultados[:8]:
        print(f"    {pct:6.2f}%  pid={p:<8} {comm}")

    print("\nOK — todos los parsers corrieron sin excepciones.\n")


if __name__ == "__main__":
    main()
