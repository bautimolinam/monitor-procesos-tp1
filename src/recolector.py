"""
Recolector: unico proceso que decide QUE procesos existen.

No empuja trabajo a nadie. Publica la lista de PIDs vivos en memoria
compartida y los analizadores la consultan cuando les toca.

POR QUE ASI Y NO CON 7 QUEUES: si el recolector empujara a su propio ritmo,
el analizador de senales (que consume cada 10s) acumularia tandas sin parar
mientras el recolector mete una cada 2s. Esa cola crece para siempre. Con
este esquema cada analizador TIRA de los datos cuando los necesita.
"""

import procfs
from senales_monitor import preparar_hijo


def bucle_recolector(tabla, evento_fin, intervalo=1.0):
    preparar_hijo()

    while not evento_fin.is_set():
        tabla.publicar(procfs.listar_pids())
        # wait() en vez de sleep(): se despierta al instante si hay que cerrar.
        evento_fin.wait(intervalo)
