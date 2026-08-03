"""
main.py — DIA 5: monitor completo con TUI y manejo de senales.

    recolector ──> TablaProcesos (Array + Value + Lock)
                          │  los 7 la leen
                          ▼
    resumen  memoria  fds  threads  senales  scheduling  sistema
       └────────┴──────┴──────┴────────┴─────────┴──────────┘
                          │  una sola Queue
                          ▼
                      agregador  (UNICO escritor)
                          │
                          ▼
                   Manager dict (snapshot)
                          │
                          ▼
         display (curses) + GestorSenales  —  proceso padre

ORDEN DE ARRANQUE (importante):
  1. se crean los objetos compartidos
  2. se lanzan los hijos con fork(); cada uno llama a preparar_hijo() y
     neutraliza las senales que solo debe manejar el padre
  3. RECIEN AHI el padre instala sus handlers
Si el padre instalara primero, fork() copiaria esa tabla de handlers a los
9 hijos y un solo SIGHUP dispararia 10 recargas de config.json.
"""

import multiprocessing as mp
import curses
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import configuracion                              # noqa: E402
import display                                    # noqa: E402
import senales_monitor                            # noqa: E402
from tabla_procesos import TablaProcesos          # noqa: E402
from recolector import bucle_recolector           # noqa: E402
from agregador import bucle_agregador             # noqa: E402
from analizadores.base import bucle_analizador    # noqa: E402
from analizadores import (resumen, memoria, fds, threads,   # noqa: E402
                          senales, scheduling, sistema)

ANALIZADORES = {
    "resumen": resumen,
    "memoria": memoria,
    "fds": fds,
    "threads": threads,
    "senales": senales,
    "scheduling": scheduling,
    "sistema": sistema,
}


def resolver_salida(config):
    """
    config.json trae /app/salida (la ruta dentro del contenedor). Fuera de
    Docker esa ruta no existe, asi que caemos a ./salida del repo.
    """
    candidata = config.get("directorio_salida", "./salida")
    try:
        os.makedirs(candidata, exist_ok=True)
        return os.path.abspath(candidata)
    except OSError:
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        alternativa = os.path.join(raiz, "salida")
        os.makedirs(alternativa, exist_ok=True)
        return alternativa


def main():
    mp.set_start_method("fork")

    config = configuracion.cargar()
    dir_salida = resolver_salida(config)

    gestor = mp.Manager()
    snapshot = gestor.dict()

    tabla = TablaProcesos()
    cola = mp.Queue(maxsize=256)
    evento_fin = mp.Event()

    intervalos = {
        nombre: mp.Value("d", float(config["intervalos"][nombre]))
        for nombre in ANALIZADORES
    }
    verbose = mp.Value("i", 1 if config.get("verbose") else 0)

    procesos = [
        mp.Process(target=bucle_recolector, args=(tabla, evento_fin, 1.0),
                   name="recolector"),
        mp.Process(target=bucle_agregador, args=(cola, snapshot, evento_fin),
                   name="agregador"),
    ]
    for nombre, modulo in ANALIZADORES.items():
        procesos.append(mp.Process(
            target=bucle_analizador,
            args=(nombre, modulo.analizar, tabla, intervalos[nombre],
                  cola, evento_fin, verbose),
            name=f"analizador-{nombre}"))

    for p in procesos:
        p.start()

    # --- Handlers DESPUES del fork (ver docstring de arriba) --------------
    gestor_senales = senales_monitor.GestorSenales(
        config, intervalos, verbose, snapshot, evento_fin, dir_salida)
    gestor_senales.instalar()

    print(f"Monitor arrancado.  pid={os.getpid()}  pgid={os.getpgid(0)}")
    print(f"Salida de dumps: {dir_salida}")
    print("\nProbá las señales desde otra terminal:")
    print(f"    kill -HUP  {os.getpid()}    # recarga config.json")
    print(f"    kill -USR1 {os.getpid()}    # vuelca snapshot a JSON")
    print(f"    kill -USR2 {os.getpid()}    # toggle verbose")
    print(f"    kill -TERM {os.getpid()}    # shutdown limpio")
    print("\nArrancando TUI en 3 segundos...")
    time.sleep(3.0)

    try:
        curses.wrapper(display.correr_tui, snapshot, intervalos, verbose,
                       evento_fin, config, os.getpid(), gestor_senales)
    except KeyboardInterrupt:
        pass
    finally:
        # curses.wrapper ya restauro la terminal antes de llegar aca.
        evento_fin.set()
        vivos = []
        for p in procesos:
            p.join(timeout=4.0)
            if p.is_alive():
                vivos.append(p.name)
                p.terminate()      # manda SIGTERM
                p.join(timeout=2.0)
                if p.is_alive():
                    p.kill()       # SIGKILL: ultimo recurso
                    p.join()
        gestor.shutdown()

        recibidas = gestor_senales.resumen_recibidas()
        print("\n--- cierre ---")
        if recibidas:
            print(f"Senales recibidas durante la sesion: {recibidas}")
        if vivos:
            print(f"No cerraron solos (les mandamos SIGTERM): {', '.join(vivos)}")
        print(f"Cosechados {len(procesos)} hijos con join(). No quedan zombies.")


if __name__ == "__main__":
    main()
