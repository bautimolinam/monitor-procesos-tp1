"""
Carga de config.json.

Se lee al arrancar y se vuelve a leer al recibir SIGHUP (dia 5). Por eso
esta aislado en su propia funcion: recargar es simplemente volver a llamarla.

Si el archivo no existe o esta roto, devolvemos los defaults en vez de
explotar. Un monitor que no arranca porque le falta un JSON es peor que
un monitor que arranca con valores por defecto y avisa.
"""

import json
import os

DEFAULTS = {
    "intervalos": {
        "resumen": 2.0, "memoria": 3.0, "fds": 5.0, "threads": 2.0,
        "senales": 10.0, "scheduling": 10.0, "sistema": 2.0,
    },
    "intervalos_minimos": {
        "resumen": 0.5, "memoria": 1.0, "fds": 2.0, "threads": 0.5,
        "senales": 5.0, "scheduling": 5.0, "sistema": 1.0,
    },
    "intervalo_maximo": 30.0,
    "paso_ajuste": 0.5,
    "filtros_default": {"comando": "", "usuario": ""},
    "orden_default": "cpu",
    "vista_default": "resumen",
    "verbose": False,
    "max_fds_por_proceso": 12,
    "max_fds_verbose": 64,
    "directorio_salida": "./salida",
}

CATEGORIAS = ["resumen", "memoria", "fds", "threads",
              "senales", "scheduling", "sistema"]


def ruta_config():
    aqui = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(aqui), "config.json")


def cargar(ruta=None):
    ruta = ruta or ruta_config()
    config = json.loads(json.dumps(DEFAULTS))   # copia profunda barata

    try:
        with open(ruta, "r", encoding="utf-8") as f:
            del_disco = json.load(f)
    except (OSError, ValueError) as e:
        config["_aviso"] = f"config.json no se pudo leer ({e}); usando defaults"
        return config

    for clave, valor in del_disco.items():
        if clave.startswith("_"):
            continue
        if isinstance(valor, dict) and isinstance(config.get(clave), dict):
            config[clave].update(valor)
        else:
            config[clave] = valor
    return config


def acotar(config, categoria, valor):
    """Deja el intervalo dentro de [minimo_de_la_vista, intervalo_maximo]."""
    minimo = config["intervalos_minimos"].get(categoria, 0.5)
    maximo = config.get("intervalo_maximo", 30.0)
    return max(minimo, min(maximo, valor))
