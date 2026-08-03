# Dudas y observaciones

Preguntas que quedaron abiertas durante el desarrollo del TP, y discrepancias
que encontré entre el enunciado y la documentación oficial.

---

## Discrepancias con el enunciado

### 1. Los campos de `stat` para SID y PGID

El enunciado dice:

> Sesión (SID) y grupo de procesos (PGID) → `/proc/<pid>/stat` campos 6-7

Según `man 5 proc`, la numeración real es:

| Campo | Nombre |
|---|---|
| 5 | `pgrp` — process group ID |
| 6 | `session` — session ID |
| 7 | `tty_nr` — terminal de control |

O sea que son los campos **5 y 6**, no 6 y 7. El código usa la numeración de
la man page. Se verificó comparando contra `ps -o pid,pgid,sid`.

**¿Es un error del enunciado, o hay alguna convención distinta que no conozco?**

---

## Dudas conceptuales

### 2. ¿Cómo distinguir el BSS del heap leyendo solo `maps`?

El enunciado pide mostrar los segmentos agrupados incluyendo `data`. El BSS
(globales no inicializadas) aparece como una región anónima `rw-p` pegada al
final del ejecutable, pero el kernel no la etiqueta.

¿Hay alguna forma confiable de identificarlo sin recurrir a
`/proc/<pid>/smaps` o a leer las cabeceras del ELF? Actualmente lo agrupo con
`data` / `anon` y lo documento como limitación.

### 3. `Manager` vs `Value`/`Array`: ¿cuál es la diferencia de costo real?

Entendí el criterio general (tipos simples → memoria compartida; estructuras
complejas → `Manager`) y por qué el `Manager` es más caro (proceso servidor +
socket + `pickle`). Pero no sé el orden de magnitud real de esa diferencia.

¿Vale la pena medirlo con `timeit` para el README, o es un detalle que no hace
a la nota?

### 4. ¿Qué pasa exactamente si se muere el proceso servidor del `Manager`?

Probé matar un analizador con `kill` y el resto sigue funcionando: esa
categoría del snapshot simplemente se congela y la TUI muestra que el dato es
viejo, que es el comportamiento que quería.

Pero el `Manager` levanta un proceso propio que yo nunca creé explícitamente.
Si ese muere, ¿qué error reciben los proxies? ¿Conviene detectarlo y relanzar
el `Manager`, o tratarlo como fallo fatal y cerrar todo? No encontré una
respuesta clara y no me animé a asumir una.

### 5. `set_wakeup_fd()` vs handler propio con `os.write()`

Implementé el self-pipe a mano porque es lo que hay que poder explicar. Python
trae `signal.set_wakeup_fd()` que hace lo mismo por dentro.

¿Hay alguna diferencia práctica de garantías entre las dos, o es puramente
estilística? En particular: ¿`set_wakeup_fd` maneja mejor el caso de que el
buffer del pipe se llene?

### 6. El feeder thread de `Queue` y `fork()`

Descubrí, mirando `/proc/<pid>/task/` en mi propio monitor, que cada proceso
que hace `put()` en una `Queue` tiene un thread extra que serializa y escribe
al pipe.

Ahora bien: sé que hacer `fork()` en un proceso que tiene threads es peligroso,
porque en el hijo solo sobrevive el hilo que llamó a `fork()` y los locks que
tuvieran los otros quedan tomados para siempre.

**¿Es por eso que `multiprocessing` recomienda crear todos los `Process` antes
de empezar a usar las `Queue`?** En mi `main()` los creo antes de que nadie
haga `put()`, pero fue por casualidad, no porque lo hubiera razonado.

### 7. ¿Se puede provocar un proceso en estado `D` a propósito?

Quería ver un proceso en *uninterruptible sleep* en mi propio monitor para
verificar que el coloreado en rojo funciona, pero en todas las corridas solo
aparecieron `R` y `S`.

Leí que un `dd` sobre un dispositivo lento puede generarlo, pero en WSL2 no lo
conseguí. ¿Hay alguna forma segura de provocar uno para demostrarlo?

### 8. Zombies: nunca vi uno tampoco

Mismo problema que el punto anterior. La vista Sistema detecta zombies leyendo
`State == 'Z'` y los muestra en rojo con su PPID, pero nunca apareció ninguno
en el sistema para poder demostrarlo.

Entiendo perfectamente cómo generarlos (un padre que hace `fork()` y no llama a
`wait()`), pero no lo escribí porque queda fuera del alcance del TP.

**¿Conviene agregar un script chico en `tests/` que genere un zombie a
propósito, sólo para poder demostrar la vista durante la corrección?** No sé si
eso suma o si se ve como relleno.

### 9. Sobre el `pid: host` y el PID 1

Al correr en Docker vi que mi `main.py` recibía un PID del host (29005) en vez
de ser el PID 1 del contenedor. Entendí que es porque `pid: "host"` hace que el
contenedor comparta el namespace de PIDs.

Lo que me quedó dando vueltas: **si mi proceso no es PID 1, ¿quién adoptaría a
mis hijos si yo muriera de golpe con `kill -9`?** ¿El `init` del host, o hay
algo intermedio del lado de Docker? Y en ese caso, ¿los cosecharía?

---

## Cosas que verifiqué y me sorprendieron

- **Los fd heredados.** Mi proceso Python tenía abiertos los fd 25 y 26
  apuntando a logs de `vscode-server`. Nunca los abrí: los heredó por `fork()`
  y sobrevivieron también al `exec()` porque no tenían `FD_CLOEXEC`.

- **`uptime` menor que `idle`.** En `/proc/uptime` el segundo número era casi
  8 veces el primero. Tardé en caer en que `idle` **suma todos los cores**:
  10907 s de uptime × 8 cores ≈ 87000 s, y la máquina estuvo casi siempre
  ociosa.

- **El `Manager` es un proceso más.** Lancé 3 hijos y `ps` mostró 4. El cuarto
  es el servidor del `Manager`, y tiene 4 threads propios.

- **`ls -l /proc/<pid>/fd/` se cuenta a sí mismo.** El smoke test reportó 4
  descriptores pero solo pudo leer 3: el cuarto era el que `os.listdir()` abrió
  para leer el directorio, y ya estaba cerrado cuando se hizo el `readlink()`.
  Una race condition en miniatura dentro de una sola función.

- **`SigIgn` de Python incluye `SIGPIPE`.** El intérprete la ignora a propósito
  para que escribir en un pipe cerrado dé un `BrokenPipeError` capturable en
  vez de matar el proceso en seco.

- **El PGID y el SID de un comando lanzado desde bash son distintos.** El SID
  es el del shell (la sesión atada al terminal); el PGID es un grupo nuevo que
  bash crea sólo para ese comando. Por eso `Ctrl+C` mata el comando y no la
  terminal.
