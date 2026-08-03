"""
Molde comun de los 7 analizadores.

Cada analizador es un PROCESO que:
  1. duerme su intervalo (leido de un Value que el display puede cambiar)
  2. se despierta y pide la lista de PIDs a la tabla compartida
  3. lee /proc y arma su porcion del snapshot
  4. manda el resultado por la Queue al agregador

Su MedidorCPU vive en memoria PRIVADA de este proceso. Despues del fork()
cada uno tiene su propio espacio de direcciones: no hay recurso compartido
y por lo tanto no hay seccion critica que proteger.
"""

import queue
import time

import procfs
from senales_monitor import preparar_hijo


def bucle_analizador(nombre, funcion_analisis, tabla, intervalo,
                     cola, evento_fin, verbose):
    preparar_hijo()

    medidor = procfs.MedidorCPU()

    while not evento_fin.is_set():
        inicio = time.monotonic()

        pids, _generacion = tabla.leer()

        try:
            # verbose es un Value compartido: lo togglea SIGUSR2 en el padre
            # y los 7 analizadores lo ven sin reiniciarse.
            datos = funcion_analisis(pids, medidor, bool(verbose.value))
        except Exception as e:
            datos = {"_error": repr(e)}

        datos["_duracion"] = time.monotonic() - inicio

        try:
            cola.put((nombre, datos, time.time()), timeout=1.0)
        except queue.Full:
            pass

        # Tajadas de 0.1s releyendo intervalo.value: un cambio con +/- tiene
        # efecto YA, no recien cuando termine el intervalo anterior.
        while not evento_fin.is_set():
            transcurrido = time.monotonic() - inicio
            restante = intervalo.value - transcurrido
            if restante <= 0:
                break
            evento_fin.wait(min(0.1, restante))
