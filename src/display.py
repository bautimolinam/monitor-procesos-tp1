"""
display.py — TUI con curses.

POR QUE CURSES Y NO RICH
  - curses es stdlib: cero dependencias que instalar en el contenedor.
  - Ya resuelve entrada de teclado NO BLOQUEANTE (nodelay/timeout), que es
    lo que necesitamos para no congelar el refresco mientras esperamos una
    tecla.
  - Pone la terminal en modo RAW y sin ECO: sin eso, lo que tecleas aparece
    escupido en el medio de la pantalla (se ve claramente en la version
    dia 2/3 de este monitor).
  - Maneja SIGWINCH: al redimensionar la terminal, getch() devuelve
    KEY_RESIZE y recalculamos el layout.
  - El costo es que el layout hay que hacerlo a mano. Aceptable.

POR QUE EL DISPLAY CORRE EN EL PROCESO PADRE
  La TUI necesita el terminal de control (stdin/stdout conectados al tty).
  El padre ya lo tiene. Ademas el padre es quien recibe las senales del
  usuario (Ctrl+C) y coordina el shutdown, asi que juntar TUI + manejo de
  senales en el mismo proceso evita tener que reenviar eventos entre
  procesos.

CACHE LOCAL DEL SNAPSHOT
  snapshot es un PROXY de Manager: cada lectura es una ida y vuelta por un
  socket Unix con pickle de por medio. Redibujar a 10 Hz leyendo las 7
  categorias serian 70 round-trips por segundo, y la mayoria devolveria lo
  mismo (los analizadores producen cada 2-10s).
  Solucion: copiamos el snapshot a un dict local cada 0.4s y redibujamos
  desde esa copia. El teclado sigue respondiendo a 10 Hz.
"""

import curses
import time

import configuracion

VISTAS = ["resumen", "memoria", "fds", "threads",
          "senales", "scheduling", "sistema"]

TITULOS = {
    "resumen": "RESUMEN",
    "memoria": "MEMORIA",
    "fds": "FILE DESCRIPTORS",
    "threads": "THREADS (LWPs)",
    "senales": "SENALES",
    "scheduling": "SCHEDULING",
    "sistema": "SISTEMA GLOBAL",
}

# Tecla -> vista. Numeros y letras, como pide el enunciado.
TECLAS_VISTA = {
    "1": "resumen", "r": "resumen",
    "2": "memoria", "m": "memoria",
    "3": "fds", "f": "fds",
    "4": "threads", "t": "threads",
    "5": "senales", "s": "senales",
    "6": "scheduling", "p": "scheduling",
    "7": "sistema", "g": "sistema",
}

ORDENES = ["cpu", "rss", "pid"]

# Pares de color
C_CABECERA = 1
C_SELECCION = 2
C_ALERTA = 3
C_TENUE = 4
C_OK = 5
C_PIN = 6


# =============================================================================
# Estado de la interfaz
# =============================================================================

class EstadoUI:
    def __init__(self, config):
        self.vista = config.get("vista_default", "resumen")
        self.indice = 0            # fila seleccionada dentro de la lista
        self.scroll = 0            # primera fila visible
        self.pin = None            # PID fijado con Enter
        self.filtro_comando = config["filtros_default"].get("comando", "")
        self.filtro_usuario = config["filtros_default"].get("usuario", "")
        self.orden = config.get("orden_default", "cpu")
        self.ayuda = False
        self.mensaje = ""
        self.mensaje_hasta = 0.0

    def avisar(self, texto, segundos=3.0):
        self.mensaje = texto
        self.mensaje_hasta = time.time() + segundos

    def aviso_vigente(self):
        return self.mensaje if time.time() < self.mensaje_hasta else ""


# =============================================================================
# Utilidades de dibujo
# =============================================================================

def escribir(win, y, x, texto, attr=0):
    """
    addstr() explota si te vas del borde de la ventana. Como el usuario puede
    achicar la terminal en cualquier momento, recortamos siempre.
    """
    alto, ancho = win.getmaxyx()
    if y < 0 or y >= alto or x >= ancho:
        return
    espacio = ancho - x - 1
    if espacio <= 0:
        return
    try:
        win.addstr(y, x, texto[:espacio], attr)
    except curses.error:
        pass


def barra(porcentaje, ancho=20):
    if porcentaje is None:
        return "[" + "?" * ancho + "]"
    p = max(0.0, min(100.0, porcentaje))
    lleno = int(p / 100.0 * ancho)
    return "[" + "|" * lleno + " " * (ancho - lleno) + "]"


def mb(kb):
    if kb is None:
        return "  n/a"
    return f"{kb / 1024:.1f}"


def fmt_cpu(v):
    return "  -- " if v is None else f"{v:5.1f}"


# =============================================================================
# Cache local del snapshot
# =============================================================================

class CacheSnapshot:
    def __init__(self, periodo=0.4):
        self.periodo = periodo
        self.datos = {}
        self._ultimo = 0.0

    def refrescar(self, snapshot, forzar=False):
        ahora = time.monotonic()
        if not forzar and (ahora - self._ultimo) < self.periodo:
            return
        self._ultimo = ahora
        for nombre in VISTAS:
            entrada = snapshot.get(nombre)
            if entrada is not None:
                self.datos[nombre] = entrada

    def obtener(self, nombre):
        return self.datos.get(nombre)

    def procesos_resumen(self):
        e = self.datos.get("resumen")
        if not e or "_error" in e["datos"]:
            return []
        return list(e["datos"]["procesos"].values())


# =============================================================================
# Filtrado y orden
# =============================================================================

def filtrar_y_ordenar(procesos, estado):
    fc = estado.filtro_comando.lower()
    fu = estado.filtro_usuario.lower()

    salida = []
    for p in procesos:
        if fc and fc not in p["comando"].lower() and fc not in p["comm"].lower():
            continue
        if fu and fu not in p["usuario"].lower():
            continue
        salida.append(p)

    if estado.orden == "cpu":
        salida.sort(key=lambda p: p["cpu"] if p["cpu"] is not None else -1.0,
                    reverse=True)
    elif estado.orden == "rss":
        salida.sort(key=lambda p: p["rss_kb"], reverse=True)
    else:
        salida.sort(key=lambda p: p["pid"])
    return salida


# =============================================================================
# Cabecera
# =============================================================================

def dibujar_cabecera(win, cache, estado, intervalos, verbose):
    alto, ancho = win.getmaxyx()
    win.erase()

    ent = cache.obtener("sistema")
    izq = " MONITOR DE PROCESOS Y THREADS "
    escribir(win, 0, 0, izq.ljust(ancho - 1), curses.color_pair(C_CABECERA) | curses.A_BOLD)

    if ent and "_error" not in ent["datos"]:
        s = ent["datos"]
        cpu = s["cpu"]
        uso = cpu["uso"] if cpu else None
        m = s["memoria"]
        c = s["carga"]
        linea = (f" CPU {barra(uso, 16)} {fmt_cpu(uso)}%  ({s['cores']}c)"
                 f"   MEM {barra(m['porcentaje'], 16)} {m['porcentaje']:5.1f}%"
                 f"   load {c.get('load1', 0):.2f} {c.get('load5', 0):.2f} {c.get('load15', 0):.2f}")
        escribir(win, 1, 0, linea)
        z = len(s["zombies"])
        estados = " ".join(f"{k}:{v}" for k, v in sorted(s["por_estado"].items()))
        linea2 = (f" proc {s['procesos_totales']}  thr {s['threads_totales']}"
                  f"  [{estados}]  up {s['uptime_s'] / 3600:.1f}h")
        escribir(win, 2, 0, linea2)
        if z:
            escribir(win, 2, min(len(linea2) + 2, ancho - 20),
                     f"ZOMBIES: {z}", curses.color_pair(C_ALERTA) | curses.A_BOLD)
    else:
        escribir(win, 1, 0, " esperando datos del analizador de sistema...")

    # Barra de pestanas de vistas
    x = 1
    for i, v in enumerate(VISTAS, start=1):
        etiqueta = f" {i}:{TITULOS[v].split()[0].lower()} "
        attr = curses.A_REVERSE | curses.A_BOLD if v == estado.vista else curses.A_NORMAL
        escribir(win, 3, x, etiqueta, attr)
        x += len(etiqueta) + 1

    intervalo = intervalos[estado.vista].value
    sufijo = f"int {intervalo:.1f}s  orden:{estado.orden}"
    if verbose.value:
        sufijo += "  VERBOSE"
    escribir(win, 3, max(x + 2, ancho - len(sufijo) - 2), sufijo,
             curses.color_pair(C_TENUE))
    win.noutrefresh()


# =============================================================================
# Lista de procesos (parte superior, siempre visible)
# =============================================================================

def dibujar_lista(win, lista, estado):
    alto, ancho = win.getmaxyx()
    win.erase()
    win.box()

    edad_txt = ""
    escribir(win, 0, 2, f" PROCESOS ({len(lista)}) {edad_txt}",
             curses.A_BOLD)

    encabezado = (f"{'PID':>7} {'PPID':>7} {'USUARIO':<9} {'S':^3} {'CPU%':>6} "
                  f"{'RSS(MB)':>9} {'THR':>4}  COMANDO")
    escribir(win, 1, 2, encabezado, curses.A_BOLD | curses.color_pair(C_CABECERA))

    filas = alto - 3          # menos borde superior, encabezado y borde inferior
    if filas < 1:
        win.noutrefresh()
        return

    # Ajuste del scroll para que la seleccion siempre quede visible
    if estado.indice < estado.scroll:
        estado.scroll = estado.indice
    elif estado.indice >= estado.scroll + filas:
        estado.scroll = estado.indice - filas + 1
    estado.scroll = max(0, min(estado.scroll, max(0, len(lista) - filas)))

    for i in range(filas):
        idx = estado.scroll + i
        if idx >= len(lista):
            break
        p = lista[idx]
        attr = curses.A_NORMAL
        if idx == estado.indice:
            attr = curses.color_pair(C_SELECCION) | curses.A_BOLD
        elif p["pid"] == estado.pin:
            attr = curses.color_pair(C_PIN)
        elif p["estado"] == "Z":
            attr = curses.color_pair(C_ALERTA)
        elif p["estado"] == "D":
            attr = curses.color_pair(C_ALERTA)

        marca = "*" if p["pid"] == estado.pin else " "
        linea = (f"{p['pid']:>7} {p['ppid']:>7} {p['usuario'][:9]:<9} "
                 f"{p['estado']:^3} {fmt_cpu(p['cpu']):>6} "
                 f"{p['rss_kb'] / 1024:>9.1f} {p['threads']:>4} {marca} "
                 f"{p['comando']}")
        escribir(win, 2 + i, 1, linea.ljust(ancho - 3), attr)

    win.noutrefresh()


# =============================================================================
# Paneles de detalle (uno por vista)
# =============================================================================

def panel_resumen(win, cache, pid, y):
    e = cache.obtener("resumen")
    if not e:
        return y
    p = e["datos"]["procesos"].get(pid)
    if not p:
        escribir(win, y, 2, "El proceso ya no existe en la ultima tanda.")
        return y + 1
    escribir(win, y, 2, f"PID {p['pid']}   PPID {p['ppid']}   usuario {p['usuario']}"
                        f"   nice {p['nice']}")
    escribir(win, y + 1, 2, f"Estado: {p['estado']} — {p['estado_desc']}")
    escribir(win, y + 2, 2, f"CPU {fmt_cpu(p['cpu'])}%   RSS {mb(p['rss_kb'])} MB"
                            f"   VSZ {mb(p['vsz_kb'])} MB   threads {p['threads']}")
    escribir(win, y + 3, 2, f"Comando: {p['comando']}")
    escribir(win, y + 5, 2,
             "R=corriendo  S=sleep interrumpible  D=sleep NO interrumpible (I/O)"
             "  T=detenido  Z=zombie", curses.color_pair(C_TENUE))
    return y + 6


def panel_memoria(win, cache, pid, y):
    e = cache.obtener("memoria")
    if not e:
        escribir(win, y, 2, "sin datos todavia")
        return y + 1
    p = e["datos"]["procesos"].get(pid)
    if not p:
        escribir(win, y, 2, "El proceso no esta en la ultima tanda de memoria.")
        return y + 1

    escribir(win, y, 2, f"{p['comm']}  (pid {pid})", curses.A_BOLD)
    escribir(win, y + 1, 2,
             f"VmSize {mb(p['vm_size']):>9} MB    VmRSS  {mb(p['vm_rss']):>9} MB"
             f"    VmHWM {mb(p['vm_hwm']):>9} MB  (pico historico de RSS)")
    escribir(win, y + 2, 2,
             f"VmData {mb(p['vm_data']):>9} MB    VmStk  {mb(p['vm_stk']):>9} MB"
             f"    VmExe {mb(p['vm_exe']):>9} MB   VmLib {mb(p['vm_lib'])} MB")
    escribir(win, y + 3, 2,
             f"VmSwap {mb(p['vm_swap']):>9} MB    page faults: "
             f"minor {p['minflt']}  major {p['majflt']}"
             f"   (minor = sin tocar disco / major = fue al disco)")

    escribir(win, y + 5, 2, "SEGMENTOS (/proc/<pid>/maps agrupado)", curses.A_BOLD)
    fila = y + 6
    descripcion = {
        "text": "codigo ejecutable",
        "rodata": "solo lectura (constantes)",
        "data": "datos inicializados + BSS",
        "heap": "[heap] — malloc/brk",
        "stack": "[stack] — crece hacia abajo",
        "shared": "MEMORIA COMPARTIDA (mmap con 's')",
        "anon": "mmap anonimo",
        "kernel": "[vdso]/[vvar] — mapeadas por el kernel",
    }
    for nombre, d in sorted(p["segmentos"].items(), key=lambda x: -x[1]["kb"]):
        escribir(win, fila, 4,
                 f"{nombre:<8} {d['kb']:>9} kB  ({d['regiones']:>3} regiones)   "
                 f"{descripcion.get(nombre, '')}")
        fila += 1
    return fila


def panel_fds(win, cache, pid, y):
    e = cache.obtener("fds")
    if not e:
        escribir(win, y, 2, "sin datos todavia")
        return y + 1
    p = e["datos"]["procesos"].get(pid)
    if not p:
        escribir(win, y, 2, "El proceso no esta en la ultima tanda de fds.")
        return y + 1

    if not p["accesible"]:
        escribir(win, y, 2,
                 "SIN PERMISO para leer /proc/%d/fd/ — el proceso es de otro "
                 "usuario." % pid, curses.color_pair(C_ALERTA))
        escribir(win, y + 1, 2,
                 "En Docker esto se resuelve con cap_add: SYS_PTRACE.",
                 curses.color_pair(C_TENUE))
        return y + 2

    tipos = "  ".join(f"{k}:{v}" for k, v in sorted(p["por_tipo"].items()))
    escribir(win, y, 2, f"{p['comm']}  —  {p['total']} descriptores abiertos "
                        f"(mostrando {p['mostrados']})", curses.A_BOLD)
    escribir(win, y + 1, 2, f"por tipo:  {tipos}")
    escribir(win, y + 2, 2, f"{'FD':>5} {'TIPO':<14} DESTINO", curses.A_BOLD)

    fila = y + 3
    for f in p["lista"]:
        etiqueta = f" ({f['estandar']})" if f["estandar"] else ""
        attr = curses.color_pair(C_OK) if f["estandar"] else curses.A_NORMAL
        escribir(win, fila, 4,
                 f"{f['fd']:>3}{etiqueta:<9} {f['tipo']:<14} {f['destino']}", attr)
        fila += 1
    escribir(win, fila + 1, 2,
             "Los fd 0/1/2 son stdin/stdout/stderr. 'pipe:[N]' y 'socket:[N]' "
             "son inodos sinteticos del kernel.", curses.color_pair(C_TENUE))
    return fila + 2


def panel_threads(win, cache, pid, y):
    e = cache.obtener("threads")
    if not e:
        escribir(win, y, 2, "sin datos todavia")
        return y + 1
    p = e["datos"]["procesos"].get(pid)
    if not p:
        escribir(win, y, 2, "El proceso no esta en la ultima tanda de threads.")
        return y + 1

    escribir(win, y, 2, f"{p['comm']}  —  {p['cantidad']} threads "
                        f"(mostrando {p['mostrados']})   "
                        f"total en el sistema: {e['datos']['threads_totales']}",
             curses.A_BOLD)
    escribir(win, y + 1, 2, f"{'TID':>8} {'S':^3} {'CPU%':>6} {'CPU#':>5} "
                            f"{'CTX-VOL':>9} {'CTX-INV':>9}  NOMBRE", curses.A_BOLD)
    fila = y + 2
    for h in p["hilos"]:
        attr = curses.color_pair(C_OK) | curses.A_BOLD if h["principal"] else curses.A_NORMAL
        marca = "<- principal (TID == PID)" if h["principal"] else ""
        escribir(win, fila, 4,
                 f"{h['tid']:>8} {h['estado']:^3} {fmt_cpu(h['cpu']):>6} "
                 f"{h['procesador']:>5} {h['ctx_vol']:>9} {h['ctx_invol']:>9}  "
                 f"{h['nombre']:<16} {marca}", attr)
        fila += 1
    escribir(win, fila + 1, 2,
             "En Linux un thread ES un proceso (LWP) que comparte memoria. "
             "Vive en /proc/<pid>/task/<tid>/", curses.color_pair(C_TENUE))
    escribir(win, fila + 2, 2,
             "CTX-VOL: se durmio solo (I/O, lock).   "
             "CTX-INV: lo desalojo el scheduler (CPU-bound).",
             curses.color_pair(C_TENUE))
    return fila + 3


def panel_senales(win, cache, pid, y):
    e = cache.obtener("senales")
    if not e:
        escribir(win, y, 2, "sin datos todavia")
        return y + 1
    p = e["datos"]["procesos"].get(pid)
    if not p:
        escribir(win, y, 2, "El proceso no esta en la ultima tanda de senales.")
        return y + 1

    escribir(win, y, 2, f"{p['comm']}  (pid {pid})", curses.A_BOLD)
    grupos = [
        ("BLOQUEADAS  (SigBlk)", "bloqueadas", "quedan pendientes hasta que las desbloquee"),
        ("IGNORADAS   (SigIgn)", "ignoradas", "se descartan al entregarse, no se acumulan"),
        ("CON HANDLER (SigCgt)", "con_handler", "el proceso instalo su propia funcion"),
        ("PEND. HILO  (SigPnd)", "pendientes_hilo", "esperando entrega a este thread"),
        ("PEND. PROC  (ShdPnd)", "pendientes_proceso", "esperando entrega al proceso"),
    ]
    fila = y + 1
    for titulo, clave, nota in grupos:
        nombres = p[clave]
        texto = ", ".join(nombres) if nombres else "-"
        escribir(win, fila, 2, f"{titulo}: {texto}")
        escribir(win, fila + 1, 4, nota, curses.color_pair(C_TENUE))
        fila += 2

    fila += 1
    crudas = "  ".join(f"{k}={v}" for k, v in p["crudas"].items())
    escribir(win, fila, 2, crudas, curses.color_pair(C_TENUE))
    escribir(win, fila + 1, 2,
             "Mascaras de 64 bits: el bit N corresponde a la senal N+1 "
             "(no existe la senal 0).", curses.color_pair(C_TENUE))
    escribir(win, fila + 2, 2,
             "SIGKILL(9) y SIGSTOP(19) nunca pueden estar bloqueadas, "
             "ignoradas ni capturadas.", curses.color_pair(C_TENUE))
    if p["anomalia"]:
        escribir(win, fila + 3, 2, f"ANOMALIA: {p['anomalia']}",
                 curses.color_pair(C_ALERTA) | curses.A_BOLD)
    return fila + 4


def panel_scheduling(win, cache, pid, y):
    e = cache.obtener("scheduling")
    if not e:
        escribir(win, y, 2, "sin datos todavia")
        return y + 1
    p = e["datos"]["procesos"].get(pid)
    if not p:
        escribir(win, y, 2, "El proceso no esta en la ultima tanda de scheduling.")
        return y + 1

    escribir(win, y, 2, f"{p['comm']}  (pid {pid})", curses.A_BOLD)
    escribir(win, y + 1, 2,
             f"policy {p['policy']:<14} nice {p['nice']:>4}   priority {p['priority']:>4}"
             f"   rt_priority {p['rt_priority']}")
    escribir(win, y + 2, 2,
             f"afinidad de CPU: {p['afinidad']}      ultimo core usado: {p['procesador']}")
    escribir(win, y + 3, 2,
             f"utime {p['utime_s']:.2f}s (usuario)    stime {p['stime_s']:.2f}s (kernel)")
    escribir(win, y + 4, 2,
             f"SID {p['sid']}  (sesion, atada al terminal)      "
             f"PGID {p['pgid']}  (grupo: a quien le llega el Ctrl+C)")

    escribir(win, y + 6, 2, "CONTEXT SWITCHES", curses.A_BOLD)
    escribir(win, y + 7, 4, f"voluntarios    {p['ctx_vol']:>12}   "
                            f"(se durmio solo: I/O, lock, sleep)")
    escribir(win, y + 8, 4, f"involuntarios  {p['ctx_invol']:>12}   "
                            f"(lo desalojo el scheduler: se acabo el quantum)")
    if p["ratio_invol"] is not None:
        ratio = p["ratio_invol"]
        veredicto = "CPU-bound" if ratio > 0.5 else "I/O-bound"
        escribir(win, y + 9, 4,
                 f"ratio involuntarios {ratio * 100:5.1f}%  ->  perfil {veredicto}",
                 curses.A_BOLD)
    escribir(win, y + 11, 2,
             "SCHED_OTHER=CFS normal   SCHED_FIFO=tiempo real sin quantum   "
             "SCHED_RR=tiempo real con quantum", curses.color_pair(C_TENUE))
    return y + 12


def panel_sistema(win, cache, pid, y):
    e = cache.obtener("sistema")
    if not e or "_error" in e["datos"]:
        escribir(win, y, 2, "sin datos todavia")
        return y + 1
    s = e["datos"]
    alto, ancho = win.getmaxyx()

    cpu = s["cpu"]
    if cpu:
        escribir(win, y, 2,
                 f"CPU global  user {cpu['user']:5.1f}%  system {cpu['system']:5.1f}%"
                 f"  idle {cpu['idle']:5.1f}%  iowait {cpu['iowait']:5.1f}%"
                 f"  steal {cpu['steal']:5.1f}%")
    fila = y + 1
    for nombre, datos in sorted(s["cpu_por_core"].items()):
        if datos is None or fila >= alto - 2:
            continue
        escribir(win, fila, 4,
                 f"{nombre:<6} {barra(datos['uso'], 24)} {datos['uso']:5.1f}%")
        fila += 1

    m = s["memoria"]
    fila += 1
    escribir(win, fila, 2, "MEMORIA", curses.A_BOLD)
    escribir(win, fila + 1, 4,
             f"total {m['total_kb'] / 1024:8.0f} MB   usada {m['usada_kb'] / 1024:8.0f} MB"
             f"   libre {m['libre_kb'] / 1024:8.0f} MB")
    escribir(win, fila + 2, 4,
             f"buffers {m['buffers_kb'] / 1024:6.0f} MB   cached {m['cached_kb'] / 1024:6.0f} MB"
             f"   swap {m['swap_usada_kb'] / 1024:.0f}/{m['swap_total_kb'] / 1024:.0f} MB")

    c = s["carga"]
    fila += 4
    escribir(win, fila, 2,
             f"LOAD AVG  {c.get('load1', 0):.2f}  {c.get('load5', 0):.2f}  "
             f"{c.get('load15', 0):.2f}    "
             f"({c.get('entidades_ejecutando', 0)}/{c.get('entidades_total', 0)} "
             f"entidades, ultimo pid {c.get('ultimo_pid', 0)})")
    escribir(win, fila + 1, 4,
             "OJO: el load average cuenta procesos en R **y en D**. "
             "No es porcentaje de CPU.", curses.color_pair(C_TENUE))

    estados = "   ".join(f"{k}={v}" for k, v in sorted(s["por_estado"].items()))
    escribir(win, fila + 3, 2,
             f"PROCESOS {s['procesos_totales']}   THREADS {s['threads_totales']}"
             f"    {estados}")
    attr = curses.color_pair(C_ALERTA) | curses.A_BOLD if s["zombies"] else curses.A_NORMAL
    escribir(win, fila + 4, 2, f"ZOMBIES: {len(s['zombies'])}", attr)
    for i, z in enumerate(s["zombies"][:3]):
        escribir(win, fila + 5 + i, 4,
                 f"pid {z['pid']} {z['comm']} — su padre (ppid {z['ppid']}) "
                 f"no llamo a wait()", curses.color_pair(C_ALERTA))

    fila += 5 + min(3, len(s["zombies"]))
    escribir(win, fila + 1, 2,
             f"uptime {s['uptime_s'] / 3600:.2f} h    boot {s['boot_texto']}    "
             f"{s['procesos_creados_desde_boot']} procesos creados desde el boot")
    escribir(win, fila + 2, 2,
             f"context switches globales: {s['ctx_switches_globales']}    "
             f"running {s['procs_running']}  blocked {s['procs_blocked']}")

    top = "   ".join(f"{t['comm']}({fmt_cpu(t['cpu']).strip()}%)"
                     for t in s["top_cpu"])
    escribir(win, fila + 4, 2, f"TOP CPU:  {top}")
    top = "   ".join(f"{t['comm']}({t['rss_kb'] / 1024:.0f}MB)" for t in s["top_mem"])
    escribir(win, fila + 5, 2, f"TOP MEM:  {top}")
    return fila + 6


PANELES = {
    "resumen": panel_resumen,
    "memoria": panel_memoria,
    "fds": panel_fds,
    "threads": panel_threads,
    "senales": panel_senales,
    "scheduling": panel_scheduling,
    "sistema": panel_sistema,
}


def dibujar_detalle(win, cache, estado, pid, intervalos):
    win.erase()
    win.box()

    ent = cache.obtener(estado.vista)
    edad = f"  dato de hace {time.time() - ent['ts']:.1f}s" if ent else "  (sin datos)"
    dur = ""
    if ent and "_duracion" in ent["datos"]:
        dur = f"  lectura {ent['datos']['_duracion'] * 1000:.0f} ms"
    titulo = (f" {TITULOS[estado.vista]}"
              f"{'  —  pid ' + str(pid) if pid and estado.vista != 'sistema' else ''}"
              f"{edad}{dur} ")
    escribir(win, 0, 2, titulo, curses.A_BOLD | curses.color_pair(C_CABECERA))

    if estado.vista != "sistema" and pid is None:
        escribir(win, 2, 2, "No hay proceso seleccionado.")
        win.noutrefresh()
        return

    PANELES[estado.vista](win, cache, pid, 2)
    win.noutrefresh()


# =============================================================================
# Pie y ayuda
# =============================================================================

TEXTO_AYUDA = [
    "AYUDA — teclas",
    "",
    "  1..7            cambiar de vista",
    "  r m f t s p g   idem por letra (resumen/memoria/fds/threads/senales/",
    "                  scheduling/global)",
    "  flechas ↑ ↓     navegar la lista de procesos",
    "  PgUp PgDn       saltar de a una pantalla",
    "  Home End        ir al principio / al final",
    "  Enter           PIN del proceso seleccionado (lo sigue aunque cambie",
    "                  el orden de la lista)",
    "  /               filtrar por nombre de comando",
    "  u               filtrar por usuario",
    "  c               cambiar el orden: cpu -> rss -> pid",
    "  + / -           ajustar el intervalo del analizador de la VISTA ACTIVA",
    "  h o ?           esta ayuda",
    "  q               salir limpiamente",
    "",
    "SENALES que acepta el monitor (mandalas desde otra terminal):",
    "",
    "  kill -INT  <pid>   shutdown limpio (igual que Ctrl+C)",
    "  kill -TERM <pid>   idem",
    "  kill -HUP  <pid>   recarga config.json en caliente",
    "  kill -USR1 <pid>   vuelca el snapshot a salida/dump_<timestamp>.json",
    "  kill -USR2 <pid>   toggle modo verbose (mas fds y mas threads)",
    "",
    "  (pulsa cualquier tecla para volver)",
]


def dibujar_ayuda(win):
    win.erase()
    win.box()
    for i, linea in enumerate(TEXTO_AYUDA):
        attr = curses.A_BOLD if i == 0 or linea.endswith(":") else curses.A_NORMAL
        escribir(win, 1 + i, 3, linea, attr)
    win.noutrefresh()


def dibujar_pie(win, estado, pid_padre):
    alto, ancho = win.getmaxyx()
    win.erase()
    aviso = estado.aviso_vigente()
    if aviso:
        escribir(win, 0, 0, (" " + aviso).ljust(ancho - 1),
                 curses.color_pair(C_ALERTA) | curses.A_BOLD)
    else:
        filtros = []
        if estado.filtro_comando:
            filtros.append(f"cmd~'{estado.filtro_comando}'")
        if estado.filtro_usuario:
            filtros.append(f"user~'{estado.filtro_usuario}'")
        if estado.pin:
            filtros.append(f"PIN {estado.pin}")
        txt = ("  ".join(filtros) + "   ") if filtros else ""
        base = (f" {txt}1-7 vista  ↑↓ navegar  Enter pin  / cmd  u user  "
                f"c orden  +/- intervalo  h ayuda  q salir   [pid {pid_padre}]")
        escribir(win, 0, 0, base.ljust(ancho - 1), curses.color_pair(C_CABECERA))
    win.noutrefresh()


def pedir_texto(stdscr, prompt, inicial=""):
    """
    Mini editor de una linea al pie de la pantalla.
    Volvemos a modo eco temporalmente para que el usuario vea lo que escribe.
    """
    alto, ancho = stdscr.getmaxyx()
    buffer = list(inicial)
    curses.curs_set(1)
    stdscr.nodelay(False)
    try:
        while True:
            linea = (prompt + "".join(buffer)).ljust(ancho - 1)
            try:
                stdscr.addstr(alto - 1, 0, linea[:ancho - 1], curses.A_REVERSE)
                stdscr.move(alto - 1, min(len(prompt) + len(buffer), ancho - 2))
            except curses.error:
                pass
            stdscr.refresh()
            c = stdscr.getch()
            if c in (10, 13, curses.KEY_ENTER):
                return "".join(buffer)
            if c == 27:                      # ESC: cancelar
                return inicial
            if c in (curses.KEY_BACKSPACE, 127, 8):
                if buffer:
                    buffer.pop()
                continue
            if 32 <= c < 127:
                buffer.append(chr(c))
    finally:
        curses.curs_set(0)
        stdscr.nodelay(True)


# =============================================================================
# Bucle principal de la TUI
# =============================================================================

def correr_tui(stdscr, snapshot, intervalos, verbose, evento_fin,
               config, pid_padre, buzon):
    curses.curs_set(0)
    curses.use_default_colors()
    stdscr.nodelay(True)
    stdscr.timeout(100)          # getch() espera 100 ms como maximo
    stdscr.keypad(True)          # traduce las flechas a KEY_UP/KEY_DOWN

    curses.init_pair(C_CABECERA, curses.COLOR_CYAN, -1)
    curses.init_pair(C_SELECCION, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(C_ALERTA, curses.COLOR_RED, -1)
    curses.init_pair(C_TENUE, curses.COLOR_YELLOW, -1)
    curses.init_pair(C_OK, curses.COLOR_GREEN, -1)
    curses.init_pair(C_PIN, curses.COLOR_MAGENTA, -1)

    estado = EstadoUI(config)
    cache = CacheSnapshot(periodo=0.4)
    lista = []

    while not evento_fin.is_set():
        # --- mensajes que dejan los handlers de senales (dia 5) -----------
        if buzon is not None:
            while True:
                try:
                    estado.avisar(buzon.get_nowait())
                except Exception:
                    break

        cache.refrescar(snapshot)
        lista = filtrar_y_ordenar(cache.procesos_resumen(), estado)

        # Si hay PIN, la seleccion sigue a ese PID aunque cambie el orden.
        if estado.pin is not None:
            for i, p in enumerate(lista):
                if p["pid"] == estado.pin:
                    estado.indice = i
                    break
        estado.indice = max(0, min(estado.indice, max(0, len(lista) - 1)))
        pid_sel = lista[estado.indice]["pid"] if lista else None

        # --- dibujado -----------------------------------------------------
        alto, ancho = stdscr.getmaxyx()
        stdscr.erase()
        stdscr.noutrefresh()

        if estado.ayuda:
            ventana_ayuda = curses.newwin(alto - 1, ancho, 0, 0)
            dibujar_ayuda(ventana_ayuda)
        else:
            alto_cab = 4
            alto_resto = alto - alto_cab - 1
            alto_lista = max(6, int(alto_resto * 0.45))
            alto_detalle = alto_resto - alto_lista
            if alto_detalle < 5:
                alto_lista = max(4, alto_resto - 5)
                alto_detalle = alto_resto - alto_lista

            dibujar_cabecera(curses.newwin(alto_cab, ancho, 0, 0),
                             cache, estado, intervalos, verbose)
            dibujar_lista(curses.newwin(alto_lista, ancho, alto_cab, 0),
                          lista, estado)
            dibujar_detalle(curses.newwin(alto_detalle, ancho,
                                          alto_cab + alto_lista, 0),
                            cache, estado, pid_sel, intervalos)

        dibujar_pie(curses.newwin(1, ancho, alto - 1, 0), estado, pid_padre)
        curses.doupdate()

        # --- teclado ------------------------------------------------------
        c = stdscr.getch()
        if c == -1:
            continue

        if estado.ayuda:
            estado.ayuda = False
            continue

        if c == curses.KEY_RESIZE:
            # Llega cuando el kernel manda SIGWINCH. Solo hay que redibujar:
            # getmaxyx() ya devuelve el tamano nuevo en la proxima vuelta.
            continue

        try:
            tecla = chr(c)
        except ValueError:
            tecla = ""

        if tecla in ("q", "Q"):
            break
        elif tecla in ("h", "H", "?"):
            estado.ayuda = True
        elif tecla in TECLAS_VISTA:
            estado.vista = TECLAS_VISTA[tecla]
            estado.avisar(f"vista: {TITULOS[estado.vista]}", 1.5)
        elif c == curses.KEY_UP:
            estado.indice = max(0, estado.indice - 1)
            estado.pin = None
        elif c == curses.KEY_DOWN:
            estado.indice = min(len(lista) - 1, estado.indice + 1)
            estado.pin = None
        elif c == curses.KEY_PPAGE:
            estado.indice = max(0, estado.indice - 10)
            estado.pin = None
        elif c == curses.KEY_NPAGE:
            estado.indice = min(len(lista) - 1, estado.indice + 10)
            estado.pin = None
        elif c == curses.KEY_HOME:
            estado.indice = 0
            estado.pin = None
        elif c == curses.KEY_END:
            estado.indice = max(0, len(lista) - 1)
            estado.pin = None
        elif c in (10, 13, curses.KEY_ENTER):
            if estado.pin is not None:
                estado.pin = None
                estado.avisar("PIN quitado", 2)
            elif pid_sel is not None:
                estado.pin = pid_sel
                estado.avisar(f"PIN en pid {pid_sel}: la seleccion lo sigue "
                              f"aunque cambie el orden", 3)
        elif tecla == "/":
            estado.filtro_comando = pedir_texto(
                stdscr, "filtrar comando (ESC cancela): ", estado.filtro_comando)
            estado.indice = 0
        elif tecla == "u":
            estado.filtro_usuario = pedir_texto(
                stdscr, "filtrar usuario (ESC cancela): ", estado.filtro_usuario)
            estado.indice = 0
        elif tecla == "c":
            estado.orden = ORDENES[(ORDENES.index(estado.orden) + 1) % len(ORDENES)]
            estado.avisar(f"orden: {estado.orden}", 2)
        elif tecla in ("+", "="):
            v = intervalos[estado.vista]
            nuevo = configuracion.acotar(config, estado.vista,
                                         v.value + config["paso_ajuste"])
            v.value = nuevo
            estado.avisar(f"{estado.vista}: intervalo {nuevo:.1f}s", 2)
        elif tecla == "-":
            v = intervalos[estado.vista]
            nuevo = configuracion.acotar(config, estado.vista,
                                         v.value - config["paso_ajuste"])
            v.value = nuevo
            minimo = config["intervalos_minimos"][estado.vista]
            extra = "  (minimo de esta vista)" if nuevo <= minimo else ""
            estado.avisar(f"{estado.vista}: intervalo {nuevo:.1f}s{extra}", 2)
