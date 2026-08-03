"""
Tabla de PIDs vivos compartida entre el recolector (1 escritor) y los
analizadores (7 lectores).

POR QUE Array Y NO Manager: la lista de PIDs son enteros de tamano fijo.
Un Manager levanta un PROCESO SERVIDOR aparte y cada acceso es una ida y
vuelta por un socket, con serializacion incluida. Un Array vive en memoria
compartida (mmap anonimo): los lectores lo leen directo.
Regla del TP: Value/Array para tipos simples, Manager para estructuras
complejas y anidadas.

AQUI ESTA LA RACE CONDITION REAL DEL TP.
El recolector escribe N pids y despues actualiza el contador. Si un
analizador lee justo en el medio, ve un contador que no corresponde a los
datos: una lista inconsistente (pids de mas, o pids viejos mezclados).

Ojo con la trampa: mp.Array(...) por defecto YA trae un lock, pero ese lock
protege CADA ACCESO INDIVIDUAL, no la operacion compuesta "escribir todos
los pids Y DESPUES el contador". Por eso pedimos lock=False y ponemos
NUESTRO lock alrededor de la operacion entera. La seccion critica es la
secuencia completa, no cada asignacion suelta.
"""

import multiprocessing as mp

MAX_PROCESOS = 8192


class TablaProcesos:
    def __init__(self):
        self._lock = mp.Lock()
        # lock=False -> ctypes crudo, sin el lock automatico que no nos sirve.
        self._pids = mp.Array("i", MAX_PROCESOS, lock=False)
        self._cantidad = mp.Value("i", 0, lock=False)
        self._generacion = mp.Value("i", 0, lock=False)

    def publicar(self, pids):
        """Solo el recolector llama a esto."""
        recorte = pids[:MAX_PROCESOS]
        with self._lock:                      # <-- seccion critica
            for i, pid in enumerate(recorte):
                self._pids[i] = pid
            self._cantidad.value = len(recorte)
            self._generacion.value += 1
        return len(recorte)

    def leer(self):
        """Los analizadores llaman a esto. Devuelve (lista_pids, generacion)."""
        with self._lock:                      # <-- misma seccion critica
            n = self._cantidad.value
            return list(self._pids[:n]), self._generacion.value
