"""
procfs.py — Capa unica de acceso a /proc.

Regla de diseno: NINGUN otro modulo del proyecto abre un archivo de /proc.
Todos pasan por aca. Motivos:

  1. /proc es intrinsecamente "racy": entre que listamos /proc y abrimos
     /proc/1234/status, el proceso 1234 puede haber muerto. Centralizar el
     acceso nos permite tener UN solo lugar donde se maneja ese error.
  2. Los 7 analizadores son procesos independientes; si cada uno parseara
     a su manera, tendriamos 7 formas distintas de estar mal.
  3. Es la parte testeable sin multiprocessing: se puede probar sola.

Referencia normativa: man 5 proc (`man proc`).
"""

import os
import pwd
import signal
import time

RUTA_PROC = "/proc"

# Cuantos "jiffies" (ticks de reloj del kernel) entran en un segundo.
# El kernel cuenta el tiempo de CPU en jiffies, NO en segundos. Para pasar a
# segundos hay que dividir por este valor. Tipicamente 100, pero se consulta
# en runtime porque depende de como se compilo el kernel (CONFIG_HZ).
JIFFIES_POR_SEGUNDO = os.sysconf("SC_CLK_TCK")

# Tamano de pagina en bytes (tipicamente 4096). El campo rss de /proc/<pid>/stat
# viene en PAGINAS, no en bytes.
TAM_PAGINA = os.sysconf("SC_PAGE_SIZE")

# Todos los errores que /proc nos puede tirar en la cara son subclases de OSError:
#   FileNotFoundError  -> el proceso murio entre el listdir y el open
#   ProcessLookupError -> idem, por otra via
#   PermissionError    -> el proceso es de otro usuario y no tenemos CAP_SYS_PTRACE
#   OSError(ESRCH)     -> caso raro leyendo /proc/<pid>/task
ERRORES_PROC = OSError

# Politicas de scheduling: valor numerico del campo 41 de stat -> nombre.
# Definidas en <linux/sched.h>.
POLITICAS_SCHED = {
    0: "SCHED_OTHER",
    1: "SCHED_FIFO",
    2: "SCHED_RR",
    3: "SCHED_BATCH",
    4: "SCHED_ISO",
    5: "SCHED_IDLE",
    6: "SCHED_DEADLINE",
}

DESCRIPCION_ESTADOS = {
    "R": "Running/runnable",
    "S": "Sleep interrumpible",
    "D": "Sleep NO interrumpible (I/O)",
    "T": "Detenido (SIGSTOP/SIGTSTP)",
    "t": "Detenido por debugger",
    "Z": "Zombie",
    "X": "Muerto",
    "I": "Idle (kernel thread)",
}


# ==============================================================================
# Utilidades internas
# ==============================================================================

def _ruta(pid, *partes, tid=None):
    """
    Construye /proc/<pid>/... o /proc/<pid>/task/<tid>/...

    Por que un helper: los archivos de un THREAD viven bajo task/<tid>/ y tienen
    exactamente el mismo formato que los del proceso. Con esto, todos los
    parsers de abajo sirven para proceso Y para thread sin duplicar codigo.
    Esto es literalmente el reflejo de que en Linux un thread ES un proceso
    (un LWP) que comparte memoria con sus hermanos.
    """
    if tid is None:
        return os.path.join(RUTA_PROC, str(pid), *partes)
    return os.path.join(RUTA_PROC, str(pid), "task", str(tid), *partes)


def _leer_texto(ruta):
    """
    Lee un archivo de /proc completo.

    errors="replace" porque cmdline y comm pueden traer bytes que no son UTF-8
    valido (un proceso puede llamarse con cualquier basura). Si no lo pusieramos,
    un solo proceso mal nombrado tumbaria al analizador entero.
    """
    with open(ruta, "r", errors="replace") as f:
        return f.read()


def _a_int(texto, default=0):
    try:
        return int(texto)
    except (TypeError, ValueError):
        return default


_cache_usuarios = {}


def usuario_de_uid(uid):
    """
    Traduce UID numerico a nombre. Cachea porque /etc/passwd no cambia
    y esto se llama una vez por proceso en cada refresco.
    """
    uid = int(uid)
    if uid not in _cache_usuarios:
        try:
            _cache_usuarios[uid] = pwd.getpwuid(uid).pw_name
        except KeyError:
            # UID que existe en el host pero no en /etc/passwd del contenedor.
            _cache_usuarios[uid] = str(uid)
    return _cache_usuarios[uid]


# ==============================================================================
# Listado de procesos y threads
# ==============================================================================

def listar_pids():
    """
    Todo lo que en /proc es un directorio con nombre numerico es un proceso.
    El resto (/proc/meminfo, /proc/stat, /proc/self, ...) son archivos del
    kernel o symlinks, y los descartamos con isdigit().
    """
    try:
        return sorted(int(n) for n in os.listdir(RUTA_PROC) if n.isdigit())
    except ERRORES_PROC:
        return []


def listar_tids(pid):
    """
    Los threads (LWPs) de un proceso viven en /proc/<pid>/task/<tid>/.
    Ojo: el proceso principal aparece ahi tambien, con tid == pid.
    Por eso un proceso monothread tiene exactamente una entrada.
    """
    try:
        return sorted(int(n) for n in os.listdir(_ruta(pid, "task")) if n.isdigit())
    except ERRORES_PROC:
        return []


# ==============================================================================
# /proc/<pid>/stat
# ==============================================================================

def leer_stat(pid, tid=None):
    """
    Parsea /proc/<pid>/stat (o el de un thread).

    EL PROBLEMA DEL CAMPO 2: el nombre del ejecutable (comm) viene entre
    parentesis y PUEDE CONTENER ESPACIOS Y PARENTESIS. Un proceso que se
    llame "mi (mal) programa" rompe cualquier .split() ingenuo.

    Solucion: buscamos el PRIMER '(' y el ULTIMO ')' con rindex(). Todo lo
    del medio es comm; lo de despues se puede splitear tranquilo porque ya
    son solo numeros.

    Devolvemos un dict con nombres, no una lista de 52 posiciones, porque
    en el resto del codigo `datos["nice"]` es defendible y `campos[18]` no.
    """
    crudo = _leer_texto(_ruta(pid, "stat", tid=tid)).strip()

    ini = crudo.index("(")
    fin = crudo.rindex(")")

    comm = crudo[ini + 1:fin]
    # campos[0] == campo 1 de proc(5). Mantenemos el indice 1-based del manual
    # para poder cotejar contra `man proc` sin restar mentalmente.
    campos = [crudo[:ini].strip(), comm] + crudo[fin + 2:].split()

    def c(n, default=0):
        """Campo n en numeracion de proc(5) (1-based), como entero."""
        if n - 1 >= len(campos):
            return default
        return _a_int(campos[n - 1], default)

    utime = c(14)
    stime = c(15)

    return {
        "pid": c(1),
        "comm": comm,
        "estado": campos[2] if len(campos) > 2 else "?",   # campo 3
        "ppid": c(4),
        "pgid": c(5),      # OJO: el enunciado dice "campos 6-7" para PGID/SID.
        "sid": c(6),       # Segun man 5 proc son 5 (pgrp) y 6 (session).
        "tty_nr": c(7),
        "tpgid": c(8),
        "minflt": c(10),   # page faults menores: resueltos sin tocar disco
        "cminflt": c(11),
        "majflt": c(12),   # page faults mayores: hubo que ir al disco
        "cmajflt": c(13),
        "utime": utime,    # jiffies en modo usuario
        "stime": stime,    # jiffies en modo kernel
        "cutime": c(16),
        "cstime": c(17),
        "jiffies_totales": utime + stime,
        "priority": c(18),
        "nice": c(19),
        "num_threads": c(20),
        "starttime": c(22),          # jiffies desde el boot
        "vsize": c(23),              # bytes de memoria virtual
        "rss_paginas": c(24),        # PAGINAS residentes, no bytes
        "rss_bytes": c(24) * TAM_PAGINA,
        "processor": c(39),          # ultimo core en el que corrio
        "rt_priority": c(40),
        "policy": c(41),
        "policy_nombre": POLITICAS_SCHED.get(c(41), f"DESCONOCIDA({c(41)})"),
        "delayacct_blkio": c(42),
    }


# ==============================================================================
# /proc/<pid>/status
# ==============================================================================

def leer_status(pid, tid=None):
    """
    /proc/<pid>/status es texto legible, una linea por campo:
        Name:   bash
        State:  S (sleeping)
        Threads:        1
        SigBlk: 0000000000010000

    Devolvemos un dict crudo clave -> string. La interpretacion (pasar a int,
    decodificar mascaras) queda para quien lo use, porque cada analizador
    necesita cosas distintas y no queremos convertir 60 campos al pedo.
    """
    datos = {}
    for linea in _leer_texto(_ruta(pid, "status", tid=tid)).splitlines():
        if ":" not in linea:
            continue
        clave, valor = linea.split(":", 1)
        datos[clave.strip()] = valor.strip()
    return datos


def kb_de_status(status, clave):
    """
    Los campos VmXxx vienen como '12345 kB'. Devolvemos el numero en kB.
    Un proceso KERNEL (kthread) no tiene espacio de memoria de usuario, asi
    que directamente NO tiene campos VmSize/VmRSS. Por eso el default None:
    'no aplica' es distinto de 'cero'.
    """
    valor = status.get(clave)
    if not valor:
        return None
    return _a_int(valor.split()[0], 0)


def uid_gid_de_status(status):
    """
    Uid y Gid traen CUATRO valores: real, efectivo, saved-set y filesystem.
    Nos quedamos con el real (el primero) para mostrar el dueno.
    La diferencia entre real y efectivo es lo que hace que funcione setuid:
    `passwd` corre con tu UID real pero UID efectivo 0.
    """
    uid_txt = status.get("Uid", "0 0 0 0").split()
    gid_txt = status.get("Gid", "0 0 0 0").split()
    uid = _a_int(uid_txt[0]) if uid_txt else 0
    gid = _a_int(gid_txt[0]) if gid_txt else 0
    return uid, gid


# ==============================================================================
# /proc/<pid>/cmdline y comm
# ==============================================================================

def leer_cmdline(pid):
    """
    cmdline trae los argv separados por bytes NUL ('\\0'), no por espacios.
    Razon: un argumento puede contener espacios, el NUL no puede aparecer
    dentro de un argumento (es el terminador de strings en C).

    Si viene vacio es un THREAD DEL KERNEL (kthreadd, ksoftirqd, kworker...).
    Esos procesos no tienen espacio de usuario ni linea de comandos. Por
    convencion (la misma que usa ps) los mostramos entre corchetes.
    """
    try:
        crudo = _leer_texto(_ruta(pid, "cmdline"))
    except ERRORES_PROC:
        return ""

    partes = [p for p in crudo.split("\0") if p]
    if partes:
        return " ".join(partes)

    try:
        return "[" + _leer_texto(_ruta(pid, "comm")).strip() + "]"
    except ERRORES_PROC:
        return ""


def leer_comm(pid, tid=None):
    """Nombre corto (max 15 chars + NUL, limite del kernel: TASK_COMM_LEN=16)."""
    try:
        return _leer_texto(_ruta(pid, "comm", tid=tid)).strip()
    except ERRORES_PROC:
        return ""


# ==============================================================================
# /proc/<pid>/maps  ->  segmentos de memoria virtual
# ==============================================================================

def leer_maps_agrupado(pid):
    """
    Cada linea de maps es una region del espacio de direcciones virtual:

        55d3f8a00000-55d3f8a21000 r-xp 00000000 08:01 1234  /usr/bin/bash
        [--- rango ---]           [perm] [off] [dev] [ino] [ruta]

    Agrupamos por lo que significa cada region, que es lo que pide el TP:

      text    -> ejecutable (bit x) con archivo detras: el CODIGO
      rodata  -> solo lectura con archivo: constantes, strings literales
      data    -> escribible con archivo: variables globales inicializadas.
                 (El BSS -no inicializadas- aparece pegado al data como una
                  region anonima rw-p sin nombre justo despues del ejecutable;
                  el kernel no lo etiqueta, por eso no se puede separar de
                  forma 100% confiable leyendo maps. Lo documentamos como
                  limitacion conocida.)
      heap    -> [heap], crece con brk()/malloc()
      stack   -> [stack], crece hacia abajo
      shared  -> permiso 's' en vez de 'p': memoria COMPARTIDA entre procesos.
                 Aca es donde van a aparecer nuestros propios segmentos de
                 multiprocessing (Value/Array usan mmap anonimo compartido).
      anon    -> rw-p sin archivo: mmap anonimo, arenas de malloc grandes
      kernel  -> [vdso], [vvar], [vsyscall]: paginas que el kernel mapea en
                 todos los procesos para acelerar syscalls como gettimeofday()

    Devolvemos kB totales y cantidad de regiones por grupo.
    """
    grupos = {}

    def sumar(nombre, kb):
        g = grupos.setdefault(nombre, {"kb": 0, "regiones": 0})
        g["kb"] += kb
        g["regiones"] += 1

    try:
        contenido = _leer_texto(_ruta(pid, "maps"))
    except ERRORES_PROC:
        return grupos

    for linea in contenido.splitlines():
        partes = linea.split(maxsplit=5)
        if len(partes) < 2:
            continue

        rango, permisos = partes[0], partes[1]
        ruta = partes[5].strip() if len(partes) >= 6 else ""

        try:
            inicio, fin = rango.split("-")
            kb = (int(fin, 16) - int(inicio, 16)) // 1024
        except ValueError:
            continue

        if ruta in ("[heap]",):
            sumar("heap", kb)
        elif ruta in ("[stack]",) or ruta.startswith("[stack:"):
            sumar("stack", kb)
        elif ruta in ("[vdso]", "[vvar]", "[vsyscall]", "[vectors]"):
            sumar("kernel", kb)
        elif len(permisos) >= 4 and permisos[3] == "s":
            sumar("shared", kb)
        elif ruta and not ruta.startswith("["):
            if "x" in permisos:
                sumar("text", kb)
            elif "w" in permisos:
                sumar("data", kb)
            else:
                sumar("rodata", kb)
        else:
            sumar("anon", kb)

    return grupos


# ==============================================================================
# /proc/<pid>/fd  ->  file descriptors
# ==============================================================================

def tipo_de_fd(destino):
    """
    /proc/<pid>/fd/<n> es un SYMLINK a lo que sea que el fd tenga abierto.
    El kernel usa prefijos sinteticos para las cosas que no son archivos.
    """
    if destino.startswith("socket:"):
        return "socket"
    if destino.startswith("pipe:"):
        return "pipe"
    if destino.startswith("anon_inode:"):
        # epoll, eventfd, timerfd, signalfd, inotify...
        return "anon_inode"
    if destino.startswith("/dev/pts/") or destino in ("/dev/tty", "/dev/console"):
        return "tty"
    if destino.startswith("/memfd:"):
        return "memfd"
    if destino.startswith("/dev/"):
        return "device"
    if destino.endswith(" (deleted)"):
        return "file(borrado)"
    return "file"


NOMBRES_FD_ESTANDAR = {0: "stdin", 1: "stdout", 2: "stderr"}


def leer_fds(pid, limite=None):
    """
    Lista los fds abiertos. Requiere permiso: si el proceso es de otro
    usuario y no tenemos CAP_SYS_PTRACE, listdir tira PermissionError.
    Por eso el contenedor pide SYS_PTRACE en el docker-compose.

    `limite` existe porque hay procesos con miles de fds abiertos (un
    servidor web, systemd). Leerlos todos en cada refresco es caro y no
    entra en pantalla. El modo verbose (SIGUSR2) sube este limite.
    """
    base = _ruta(pid, "fd")
    salida = []
    try:
        nombres = sorted(os.listdir(base), key=lambda x: _a_int(x, 0))
    except ERRORES_PROC:
        # PermissionError si es de otro usuario, FileNotFoundError si murio.
        return salida, 0

    total = len(nombres)
    if limite is not None:
        nombres = nombres[:limite]

    for nombre in nombres:
        try:
            destino = os.readlink(os.path.join(base, nombre))
        except ERRORES_PROC:
            # El fd se cerro entre el listdir y el readlink. Normal.
            continue
        numero = _a_int(nombre, -1)
        salida.append({
            "fd": numero,
            "destino": destino,
            "tipo": tipo_de_fd(destino),
            "estandar": NOMBRES_FD_ESTANDAR.get(numero),
        })

    return salida, total


# ==============================================================================
# Senales: decodificacion de mascaras
# ==============================================================================

def decodificar_mascara(hexadecimal):
    """
    SigBlk/SigIgn/SigCgt/SigPnd/ShdPnd vienen como 16 digitos hex = 64 bits.
    Cada bit representa una senal. La regla que se olvida siempre:

        el bit N (contando desde 0) corresponde a la senal N+1

    Es decir, SIGHUP es la senal 1 y vive en el bit 0. Motivo: no existe la
    senal 0 (kill -0 es "probar si el proceso existe", no manda nada).

    Ejemplo real: SigCgt 0000000180014a03
      -> bit 0 prendido  -> senal 1  -> SIGHUP
      -> bit 1 prendido  -> senal 2  -> SIGINT
      ...

    signal.Signals(n).name nos da el nombre canonico. Las senales de tiempo
    real (SIGRTMIN..SIGRTMAX, 34-64) no estan en el enum, por eso el fallback.
    """
    try:
        valor = int(hexadecimal, 16)
    except (TypeError, ValueError):
        return []

    nombres = []
    for bit in range(64):
        if valor & (1 << bit):
            numero = bit + 1
            try:
                nombres.append(signal.Signals(numero).name)
            except ValueError:
                nombres.append(f"SIGRT{numero - 34}" if numero >= 34 else f"SIG{numero}")
    return nombres


def senales_de_status(status):
    """Devuelve las 5 mascaras que pide el TP, ya decodificadas a nombres."""
    return {
        "bloqueadas": decodificar_mascara(status.get("SigBlk", "0")),
        "ignoradas": decodificar_mascara(status.get("SigIgn", "0")),
        "con_handler": decodificar_mascara(status.get("SigCgt", "0")),
        "pendientes_hilo": decodificar_mascara(status.get("SigPnd", "0")),
        "pendientes_proceso": decodificar_mascara(status.get("ShdPnd", "0")),
        "_crudas": {
            "SigBlk": status.get("SigBlk", ""),
            "SigIgn": status.get("SigIgn", ""),
            "SigCgt": status.get("SigCgt", ""),
            "SigPnd": status.get("SigPnd", ""),
            "ShdPnd": status.get("ShdPnd", ""),
        },
    }


# ==============================================================================
# Estadisticas globales del sistema
# ==============================================================================

def leer_meminfo():
    """/proc/meminfo: 'MemTotal:  16316872 kB'. Todo en kB."""
    datos = {}
    try:
        contenido = _leer_texto(os.path.join(RUTA_PROC, "meminfo"))
    except ERRORES_PROC:
        return datos
    for linea in contenido.splitlines():
        if ":" not in linea:
            continue
        clave, valor = linea.split(":", 1)
        datos[clave.strip()] = _a_int(valor.split()[0] if valor.split() else "0")
    return datos


def leer_loadavg():
    """
    /proc/loadavg: '0.52 0.58 0.59 2/1234 56789'

    Los tres primeros son el promedio de carga a 1, 5 y 15 minutos.
    IMPORTANTE (pregunta clasica): en Linux el load average NO es "uso de CPU".
    Cuenta procesos en estado R **y tambien en estado D** (bloqueados en I/O
    no interrumpible). Por eso una maquina con el disco saturado puede tener
    load 20 con la CPU al 5%.

    El cuarto campo es 'corriendo/total' y el quinto el ultimo PID asignado.
    """
    try:
        partes = _leer_texto(os.path.join(RUTA_PROC, "loadavg")).split()
    except ERRORES_PROC:
        return {}
    if len(partes) < 5:
        return {}
    ejecutando, total = (partes[3].split("/") + ["0", "0"])[:2]
    return {
        "load1": float(partes[0]),
        "load5": float(partes[1]),
        "load15": float(partes[2]),
        "entidades_ejecutando": _a_int(ejecutando),
        "entidades_total": _a_int(total),
        "ultimo_pid": _a_int(partes[4]),
    }


def leer_stat_global():
    """
    /proc/stat, linea 'cpu': jiffies acumulados DESDE EL BOOT por modo.
    Como son acumulados, un porcentaje instantaneo requiere DOS lecturas
    y dividir el delta de cada modo por el delta del total.

        cpu  user nice system idle iowait irq softirq steal guest guest_nice
    """
    resultado = {"cpus": {}, "btime": 0, "procesos_creados": 0,
                 "ctxt": 0, "procs_running": 0, "procs_blocked": 0}
    try:
        contenido = _leer_texto(os.path.join(RUTA_PROC, "stat"))
    except ERRORES_PROC:
        return resultado

    campos_cpu = ["user", "nice", "system", "idle", "iowait",
                  "irq", "softirq", "steal", "guest", "guest_nice"]

    for linea in contenido.splitlines():
        partes = linea.split()
        if not partes:
            continue
        if partes[0].startswith("cpu"):
            valores = [_a_int(v) for v in partes[1:]]
            d = dict(zip(campos_cpu, valores + [0] * len(campos_cpu)))
            d["total"] = sum(valores)
            resultado["cpus"][partes[0]] = d
        elif partes[0] == "btime":
            resultado["btime"] = _a_int(partes[1])          # epoch del boot
        elif partes[0] == "processes":
            resultado["procesos_creados"] = _a_int(partes[1])
        elif partes[0] == "ctxt":
            resultado["ctxt"] = _a_int(partes[1])
        elif partes[0] == "procs_running":
            resultado["procs_running"] = _a_int(partes[1])
        elif partes[0] == "procs_blocked":
            resultado["procs_blocked"] = _a_int(partes[1])
    return resultado


def leer_uptime():
    """/proc/uptime: 'segundos_desde_boot segundos_idle_sumando_todos_los_cores'"""
    try:
        partes = _leer_texto(os.path.join(RUTA_PROC, "uptime")).split()
        return {"uptime": float(partes[0]), "idle": float(partes[1])}
    except (ERRORES_PROC, IndexError, ValueError):
        return {"uptime": 0.0, "idle": 0.0}


# ==============================================================================
# Calculo de CPU% por delta de jiffies
# ==============================================================================

class MedidorCPU:
    """
    El kernel NO expone "CPU%". Expone jiffies acumulados desde que el proceso
    arranco. El porcentaje es una derivada que calculamos nosotros:

        cpu% = (delta_jiffies / JIFFIES_POR_SEGUNDO) / delta_segundos * 100

    Corolario importante: LA PRIMERA LECTURA NUNCA PUEDE DAR UN PORCENTAJE
    (no hay contra que restar). Por eso devolvemos None y la TUI muestra '--'
    en el primer refresco. Esto no es un bug, es la naturaleza de la medicion.

    Cada analizador tiene su PROPIA instancia porque cada uno tiene su propio
    intervalo. El estado previo vive en la memoria privada de ese proceso;
    no hace falta compartirlo y por lo tanto no hay race condition posible aca.

    Nota: un proceso multithread puede dar mas de 100% (usa varios cores).
    Es correcto y es lo que hace htop en modo no-normalizado.
    """

    def __init__(self):
        self._previo = {}   # clave -> (jiffies, momento_monotonic)

    def porcentaje(self, clave, jiffies_totales, ahora=None):
        ahora = time.monotonic() if ahora is None else ahora
        anterior = self._previo.get(clave)
        self._previo[clave] = (jiffies_totales, ahora)

        if anterior is None:
            return None

        delta_jiffies = jiffies_totales - anterior[0]
        delta_tiempo = ahora - anterior[1]

        if delta_tiempo <= 0 or delta_jiffies < 0:
            # delta negativo = el PID se reciclo y ahora es otro proceso.
            return None

        segundos_cpu = delta_jiffies / JIFFIES_POR_SEGUNDO
        return 100.0 * segundos_cpu / delta_tiempo

    def olvidar_muertos(self, claves_vivas):
        """
        Sin esto, el diccionario crece para siempre a medida que mueren
        procesos: una fuga de memoria lenta pero segura en un monitor que
        corre horas. Responde a la pregunta "¿tu monitor escala?".
        """
        vivas = set(claves_vivas)
        for clave in list(self._previo):
            if clave not in vivas:
                del self._previo[clave]


def porcentaje_cpu_global(actual, previo):
    """
    Igual que arriba pero para /proc/stat: el uso global se calcula como
    la fraccion de jiffies que NO fueron idle sobre el total del intervalo.
    """
    if not previo or not actual:
        return None
    delta_total = actual["total"] - previo["total"]
    if delta_total <= 0:
        return None
    salida = {}
    for modo in ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"):
        salida[modo] = 100.0 * (actual.get(modo, 0) - previo.get(modo, 0)) / delta_total
    salida["uso"] = 100.0 - salida["idle"] - salida["iowait"]
    return salida


# ==============================================================================
# Lectura compuesta: todo lo basico de un proceso de una pasada
# ==============================================================================

def leer_proceso_basico(pid):
    """
    Junta stat + status + cmdline en un solo dict.

    Devuelve None si el proceso desaparecio. Esto pasa CONSTANTEMENTE y es
    esperado: en el tiempo que tardamos en recorrer 400 PIDs, varios mueren.
    Que devuelva None (y no que explote) es el manejo de la race condition
    intrinseca de /proc.
    """
    try:
        stat = leer_stat(pid)
        status = leer_status(pid)
    except (ERRORES_PROC, ValueError):
        return None

    uid, gid = uid_gid_de_status(status)

    return {
        "pid": pid,
        "ppid": stat["ppid"],
        "comm": stat["comm"],
        "cmdline": leer_cmdline(pid),
        "estado": stat["estado"],
        "estado_desc": DESCRIPCION_ESTADOS.get(stat["estado"], "?"),
        "uid": uid,
        "gid": gid,
        "usuario": usuario_de_uid(uid),
        "threads": _a_int(status.get("Threads", "1"), 1),
        "jiffies_totales": stat["jiffies_totales"],
        "rss_kb": kb_de_status(status, "VmRSS") or 0,
        "vsz_kb": kb_de_status(status, "VmSize") or 0,
        "nice": stat["nice"],
        "_stat": stat,
        "_status": status,
    }
