"""
senales_monitor.py — manejo de senales del monitor con el patron SELF-PIPE.

===========================================================================
EL PROBLEMA: ASYNC-SIGNAL-SAFE
===========================================================================
Un handler de senal NO se ejecuta cuando el programa quiere: el kernel
interrumpe el proceso en un punto ARBITRARIO. Puede caer en el medio de un
malloc(), de un printf(), o con un lock a medio tomar.

Consecuencias reales si el handler hace trabajo pesado:
  - Llama a malloc() mientras el codigo interrumpido estaba en malloc()
    -> corrompe el heap.
  - Toma un lock que el codigo interrumpido ya tiene -> DEADLOCK, y como
    el handler nunca termina, el proceso queda colgado para siempre.
  - Escribe por stdout mientras el codigo interrumpido escribia -> salida
    entrelazada y buffers corruptos.

POSIX define una lista corta de funciones ASYNC-SIGNAL-SAFE, las unicas que
se pueden llamar desde un handler. write() esta en la lista. malloc(),
printf(), y casi todo lo interesante, NO.

En Python el riesgo es menor (el interprete corre los handlers entre
bytecodes, no en cualquier instruccion maquina) pero NO desaparece: si el
handler toma un lock que el hilo principal ya tiene, o hace una llamada al
proxy del Manager (que es I/O por socket), se cuelga igual.

===========================================================================
LA SOLUCION: SELF-PIPE
===========================================================================
El handler hace UNA SOLA COSA: escribe un byte en un pipe.
  - os.write() es async-signal-safe.
  - No aloca memoria.
  - No toma ningun lock del interprete.
  - Es O(1) y no puede bloquear (el pipe esta en modo no bloqueante).

El bucle principal lee ese pipe cuando le viene bien y AHI SI hace el
trabajo pesado (releer config.json, escribir un JSON a disco, redibujar la
pantalla), en contexto normal, sin nada interrumpido a medias.

Asi el trabajo se hace de forma SINCRONA aunque la senal sea ASINCRONA.
Ese es todo el truco.

Python trae `signal.set_wakeup_fd(fd)` que hace esto mismo por dentro.
Aca lo escribimos a mano porque es lo que hay que poder explicar.

===========================================================================
SIGWINCH
===========================================================================
No le instalamos handler propio: ncurses ya instala el suyo y hace que
getch() devuelva KEY_RESIZE. Si lo pisaramos, romperiamos el redimensionado
de la TUI. El display ya maneja KEY_RESIZE.
"""

import json
import os
import queue
import signal
import time

import configuracion

# Senales que el monitor maneja. SIGKILL y SIGSTOP NO estan porque el kernel
# prohibe capturarlas: es lo que garantiza que un proceso siempre se pueda
# matar. Si intentaramos signal.signal(SIGKILL, ...) Python tira OSError.
SENALES_MANEJADAS = [
    signal.SIGINT,
    signal.SIGTERM,
    signal.SIGHUP,
    signal.SIGUSR1,
    signal.SIGUSR2,
]


def preparar_hijo():
    """
    Se llama al arrancar CADA proceso hijo.

    POR QUE HACE FALTA: fork() copia la tabla de handlers del padre. Si el
    padre ya instalo sus handlers antes de crear los hijos, los 9 hijos los
    heredan y los 9 intentarian recargar config.json al recibir un SIGHUP.

    Ademas Ctrl+C se manda al GRUPO de procesos en foreground, no solo al
    padre: sin esto, los 9 hijos reciben SIGINT al mismo tiempo.

    Politica:
      SIGINT/SIGHUP/SIGUSR1/SIGUSR2 -> ignoradas. Solo el padre decide.
      SIGTERM                       -> se deja la accion por defecto, para
                                       que Process.terminate() funcione.
    """
    for s in (signal.SIGINT, signal.SIGHUP, signal.SIGUSR1, signal.SIGUSR2):
        signal.signal(s, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)


class GestorSenales:
    """
    Expone get_nowait() a proposito: asi el display lo consume igual que a
    una Queue y no hubo que tocar display.py.
    """

    def __init__(self, config, intervalos, verbose, snapshot, evento_fin,
                 directorio_salida):
        self.config = config
        self.intervalos = intervalos
        self.verbose = verbose
        self.snapshot = snapshot
        self.evento_fin = evento_fin
        self.directorio_salida = directorio_salida
        self.recibidas = {}          # numero de senal -> cuantas veces
        self._mensajes = []

        # El self-pipe. read_fd lo lee el bucle principal; write_fd lo escribe
        # el handler. Los dos en NO BLOQUEANTE:
        #   - el escritor, para que el handler jamas se quede colgado si el
        #     buffer del pipe se lleno (64 KB: harian falta 65536 senales).
        #   - el lector, para poder vaciarlo sin bloquear el bucle de la TUI.
        self.fd_lectura, self.fd_escritura = os.pipe()
        os.set_blocking(self.fd_lectura, False)
        os.set_blocking(self.fd_escritura, False)

    # -- lo unico que corre en contexto de senal -------------------------
    def _handler(self, numero, _frame):
        """
        ESTE ES EL HANDLER. Mira lo que NO hace: no imprime, no abre
        archivos, no toca el Manager, no toma locks, no aloca memoria.
        Escribe un byte y se va.
        """
        try:
            os.write(self.fd_escritura, bytes([numero]))
        except BlockingIOError:
            # Pipe lleno. Se perdio el aviso, pero preferimos eso antes que
            # bloquear dentro de un handler.
            pass

    def instalar(self):
        for s in SENALES_MANEJADAS:
            signal.signal(s, self._handler)
        # Alternativa de la stdlib que hace lo mismo por dentro:
        #     signal.set_wakeup_fd(self.fd_escritura)
        # La dejamos comentada porque duplicaria los bytes con nuestro handler.

    # -- todo esto corre en contexto NORMAL ------------------------------
    def _leer_pipe(self):
        try:
            crudo = os.read(self.fd_lectura, 512)
        except BlockingIOError:
            return []
        except OSError:
            return []
        return list(crudo)

    def _procesar(self, numero):
        nombre = signal.Signals(numero).name
        self.recibidas[nombre] = self.recibidas.get(nombre, 0) + 1

        if numero in (signal.SIGINT, signal.SIGTERM):
            self._mensajes.append(f"{nombre} recibida — cerrando limpio...")
            self.evento_fin.set()

        elif numero == signal.SIGHUP:
            self._mensajes.append(self._recargar_config())

        elif numero == signal.SIGUSR1:
            self._mensajes.append(self._volcar_snapshot())

        elif numero == signal.SIGUSR2:
            self.verbose.value = 0 if self.verbose.value else 1
            estado = "ON" if self.verbose.value else "OFF"
            self._mensajes.append(
                f"SIGUSR2 — modo verbose {estado} "
                f"(mas fds y mas threads por proceso)")

    def _recargar_config(self):
        """
        SIGHUP = "relee tu configuracion". Es la convencion historica de los
        daemons de Unix (nginx, sshd, syslogd la usan igual). Se llama HUP
        por 'hang up': originalmente avisaba que se habia cortado la linea
        del modem.

        Los intervalos nuevos se escriben en los mismos Values que ya estan
        mapeados en memoria compartida, asi que los 7 analizadores los ven
        en su proxima vuelta SIN reiniciarse.
        """
        nueva = configuracion.cargar()
        if "_aviso" in nueva:
            return f"SIGHUP — {nueva['_aviso']}"

        cambios = []
        for nombre, valor in self.intervalos.items():
            propuesto = float(nueva["intervalos"].get(nombre, valor.value))
            acotado = configuracion.acotar(nueva, nombre, propuesto)
            if abs(acotado - valor.value) > 1e-9:
                cambios.append(f"{nombre} {valor.value:.1f}->{acotado:.1f}s")
                valor.value = acotado

        self.config.clear()
        self.config.update(nueva)

        if cambios:
            return "SIGHUP — config recargada: " + ", ".join(cambios)
        return "SIGHUP — config recargada (sin cambios de intervalo)"

    def _volcar_snapshot(self):
        """
        SIGUSR1 = dump del snapshot a JSON.

        Fijate donde pasa esto: NO en el handler. El handler solo escribio un
        byte. Abrir un archivo y serializar cientos de KB de JSON dentro de un
        handler seria justamente lo que no hay que hacer.
        """
        try:
            os.makedirs(self.directorio_salida, exist_ok=True)
        except OSError as e:
            return f"SIGUSR1 — no pude crear {self.directorio_salida}: {e}"

        datos = {"_generado": time.strftime("%Y-%m-%d %H:%M:%S"),
                 "_pid_monitor": os.getpid()}
        for clave in list(self.snapshot.keys()):
            datos[clave] = self.snapshot.get(clave)

        nombre = f"dump_{time.strftime('%Y%m%d_%H%M%S')}.json"
        ruta = os.path.join(self.directorio_salida, nombre)
        try:
            with open(ruta, "w", encoding="utf-8") as f:
                # default=str por si algo no es serializable; las claves int
                # (los PIDs) JSON las convierte a string sola.
                json.dump(datos, f, indent=2, default=str, ensure_ascii=False)
        except OSError as e:
            return f"SIGUSR1 — error al escribir el dump: {e}"

        kb = os.path.getsize(ruta) // 1024
        return f"SIGUSR1 — snapshot volcado a {ruta} ({kb} kB)"

    # -- interfaz que consume el display ---------------------------------
    def get_nowait(self):
        if not self._mensajes:
            for numero in self._leer_pipe():
                self._procesar(numero)
        if not self._mensajes:
            raise queue.Empty
        return self._mensajes.pop(0)

    def resumen_recibidas(self):
        if not self.recibidas:
            return ""
        return "  ".join(f"{k}x{v}" for k, v in sorted(self.recibidas.items()))
