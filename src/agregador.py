"""
Agregador: UNICO proceso que escribe el snapshot global.

Esta es la decision de diseno mas importante del TP. Si los 7 analizadores
escribieran el Manager dict en paralelo, habria que sincronizarlos con un
lock. Con un solo escritor, la Queue serializa los pedidos por nosotros y
la race condition NO EXISTE: se elimina por diseno, no se parchea.

LA TRAMPA DEL MANAGER ANIDADO:
un Manager dict devuelve COPIAS de sus valores, no referencias. Entonces:

    snapshot["resumen"]["procesos"][123] = {...}     # NO PROPAGA, y no falla

muta una copia local que se descarta enseguida. No tira ningun error:
simplemente los datos nunca aparecen. Por eso reasignamos la clave ENTERA:

    snapshot["resumen"] = {...}                      # esto si propaga
"""

import queue

from senales_monitor import preparar_hijo


def bucle_agregador(cola, snapshot, evento_fin):
    preparar_hijo()

    while not evento_fin.is_set():
        try:
            nombre, datos, ts = cola.get(timeout=0.5)
        except queue.Empty:
            continue  # timeout: volvemos a chequear evento_fin

        # Reasignacion COMPLETA de la clave (ver comentario de arriba).
        snapshot[nombre] = {"datos": datos, "ts": ts}
