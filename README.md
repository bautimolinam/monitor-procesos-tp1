# Monitor de procesos y threads

TP1 de Computación II — Universidad de Mendoza — 2026.

Un monitor tipo `htop` que lee todo directo de `/proc`. Sin `psutil`, sin
parsear la salida de `ps`. Corre 10 procesos en paralelo y muestra 7 vistas
distintas del proceso que tengas seleccionado.

## Cómo se usa

```bash
docker compose run --rm --build monitor
```

Ojo: `docker compose up` compila y arranca bien, pero le mete el prefijo
`monitor_procesos | ` a cada línea y eso le rompe el dibujado a curses. Hay
que usar `run` para tener un TTY limpio.

Sin Docker también anda: `python3 src/main.py`. La diferencia es que como
usuario normal no podés leer los `fd` ni los `maps` de procesos de root, así
que la vista de FDs te dice "SIN PERMISO" para esos.

Teclas: `1`-`7` (o `r m f t s p g`) cambian de vista, las flechas navegan la
lista, `Enter` fija un proceso, `/` filtra por comando, `u` por usuario, `c`
cambia el orden, `+`/`-` ajustan el intervalo de la vista activa, `h` la
ayuda, `q` sale.

Señales, desde otra terminal:

```bash
PID=$(pgrep -f 'src/main.py' | head -1)
kill -HUP  $PID    # recarga config.json
kill -USR1 $PID    # dump del snapshot a salida/dump_<fecha>.json
kill -USR2 $PID    # toggle verbose
kill -TERM $PID    # cierre limpio
```

## Arquitectura

```
  recolector  ──>  TablaProcesos (Array + Value + Lock)
                          │
                          │  los 7 analizadores la leen cuando les toca
     ┌────────┬───────┬───┴────┬────────┬───────────┬─────────┐
  resumen  memoria  fds   threads  senales  scheduling  sistema
    2s        3s     5s      2s       10s       10s       2s
     └────────┴───────┴────────┴────────┴───────────┴─────────┘
                          │  una sola Queue
                          ▼
                     agregador       (el único que escribe el snapshot)
                          ▼
                  Manager dict
                          ▼
                  display curses + manejo de señales   (proceso padre)
```

Son 10 procesos míos más el servidor que levanta el `Manager` por su cuenta.
Se puede ver desde el propio monitor: `/` y escribir `main.py`.

Los archivos: `procfs.py` es el único que abre archivos de `/proc`,
`tabla_procesos.py` tiene la memoria compartida, `analizadores/base.py` es el
bucle que comparten los 7, `agregador.py` escribe el snapshot, `display.py`
es la TUI y `senales_monitor.py` los handlers.

## Decisiones que tomé

### El recolector no empuja trabajo, los analizadores lo van a buscar

Esta fue la primera decisión y terminó definiendo todo lo demás.

Lo obvio hubiera sido que el recolector mande la lista de procesos a 7 colas,
una por analizador. El problema es que los ritmos no coinciden: el recolector
produce cada 1 segundo y el analizador de señales consume cada 10. Esa cola
crece para siempre. En una hora tenés más de 3000 tandas encoladas de datos
viejos que nadie va a mirar nunca.

Así que lo di vuelta: el recolector publica la lista de PIDs en memoria
compartida y cada analizador la va a buscar cuando se despierta. Nada se
acumula porque nada se encola.

El costo es que los 7 abren `/proc` por separado en vez de reusar una sola
lectura. Lo acepté porque `/proc` no toca disco (el kernel genera esos
archivos en memoria) y a cambio me saqué de encima un problema entero.

Sin querer, esto me habilitó lo de abajo: al no gastar 7 colas, me quedó una
libre para el camino analizadores → agregador.

### Un solo proceso escribe el snapshot

Si los 7 analizadores escribieran el `Manager.dict` al mismo tiempo tendría
que sincronizarlos con un lock. En vez de eso, los 7 mandan lo suyo por una
sola `Queue` y el agregador es el único que escribe.

La `Queue` me serializa los pedidos gratis. Con un solo escritor no hay
sección crítica: la race condition no la protejo, directamente no existe.

Preferí esto antes que un lock porque un lock hay que acordarse de tomarlo
siempre, en todos lados, para siempre. "Solo este proceso escribe acá" no me
lo puedo olvidar.

### Array para los PIDs, Manager para el snapshot

No es lo mismo. `Value` y `Array` viven en memoria compartida de verdad
(`mmap` anónimo): los procesos leen y escriben directo. El `Manager` levanta
un proceso servidor aparte y cada acceso es una ida y vuelta por un socket con
`pickle` en el medio.

La lista de PIDs son enteros de tamaño fijo, así que va en un `Array('i')`.
Meterla en un `Manager` sería pagar serialización para mover números.

El snapshot es un diccionario anidado con listas adentro y tamaño variable.
`Value` y `Array` no pueden representar eso, así que ahí el costo del
`Manager` se justifica.

Los intervalos son un `Value('d')` cada uno, como pide el enunciado. Cuando
apretás `+` o `-` no hay mensaje ni cola ni pickle: el padre escribe un
`double` y el analizador lo lee de la misma página de memoria física.

### Dónde están las race conditions

Encontré tres situaciones y las resolví distinto cada una.

**La tabla de PIDs sí necesita lock.** Es un escritor (el recolector) y siete
lectores. El recolector escribe N enteros y después actualiza el contador; si
un analizador lee justo en el medio ve un contador que no corresponde a los
datos.

Acá me comí una trampa: `mp.Array()` ya trae un lock por defecto, y yo asumí
que con eso alcanzaba. No alcanza, porque ese lock protege cada acceso suelto,
no la operación completa. La sección crítica es "escribir todos los pids Y
después el contador", las dos cosas juntas. Por eso terminé pidiendo
`lock=False` y poniendo mi propio `Lock` alrededor de todo.

**El snapshot no necesita nada** por lo que expliqué arriba: un solo escritor.

**El estado del `MedidorCPU` tampoco.** Cada analizador guarda los jiffies de
la lectura anterior para sacar el delta. Ese diccionario vive en la memoria
privada de ese proceso: después del `fork()` cada uno tiene su propio espacio
de direcciones. No hay nada compartido, no hay nada que sincronizar. Si los
analizadores fueran threads, ese mismo diccionario sí necesitaría un lock.

### La trampa del Manager anidado

Esta me hizo perder tiempo. Un proxy de `Manager` devuelve **copias**, no
referencias. Entonces esto:

```python
snapshot["resumen"]["procesos"][123] = {...}
```

no propaga nada y tampoco falla. Muta una copia local que se descarta. No hay
error, los datos simplemente no aparecen. La solución es reasignar la clave
entera:

```python
snapshot[nombre] = {"datos": datos, "ts": ts}
```

### `/proc` es racy y no hay forma de evitarlo

Entre que hago `os.listdir('/proc')` y abro `/proc/1234/status` pasan
milisegundos, y en ese rato el 1234 se puede haber muerto. No hay manera de
"lockear" la tabla de procesos del kernel desde espacio de usuario.

Por eso `leer_proceso_basico()` devuelve `None` en vez de tirar excepción: que
un proceso desaparezca es el caso normal, no el raro. Corriendo el monitor vi
el conteo oscilar entre 40 y 45 procesos sin que se rompiera nada.

El caso más chico lo encontré en el smoke test: `leer_fds()` contó 4
descriptores pero solo pudo leer 3. El cuarto era el que `os.listdir()` abrió
para leer el directorio, y ya estaba cerrado cuando hice el `readlink()`. Una
race condition adentro de una sola función.

La consecuencia es que **el snapshot nunca es una foto atómica**. En una
corrida la vista de resumen decía 45 procesos y la de fds decía 41 al mismo
tiempo, porque cada analizador muestreó en un momento distinto. Por eso la TUI
muestra la edad de cada dato: si no, uno cree que está viendo tiempo real
cuando a veces mira algo de hace 2 segundos.

### Por qué esos intervalos

Los saqué midiendo. La TUI muestra cuánto tardó la última lectura de cada
analizador. Con ~45 procesos y ~126 threads:

| Vista | Tarda | Intervalo |
|---|---|---|
| sistema | 0.007 s | 2 s |
| resumen | 0.017 s | 2 s |
| scheduling | 0.020 s | 10 s |
| fds | 0.027 s | 5 s |
| senales | 0.030 s | 10 s |
| memoria | 0.035 s | 3 s |
| threads | 0.050 s | 2 s |

El criterio fue: intervalo corto si el dato cambia rápido y leerlo es barato,
largo si el dato es casi estático o leerlo es caro.

`senales` y `scheduling` van a 10 s no porque sean caros sino porque casi no
cambian. Un proceso instala sus handlers cuando arranca y no los toca más;
refrescar eso cada 2 segundos es quemar CPU releyendo lo mismo.

`threads` es el más caro porque abre `stat` y `status` por cada LWP: con 126
threads son unos 250 archivos por pasada. Igual lo dejé en 2 s porque es de lo
que más cambia.

### curses y no rich

Principalmente porque `curses` es stdlib y así el `requirements.txt` queda
vacío. Pero además ya resuelve tres cosas que necesitaba: teclado no
bloqueante, modo raw sin eco y `SIGWINCH`.

Lo del eco lo comprobé sin querer. Antes de tener la TUI, mientras el monitor
imprimía por `stdout`, toqué unas teclas y aparecieron escupidas en el medio
de la pantalla. Eso es lo que `curses` arregla poniendo la terminal en raw.

Y como `ncurses` ya instala su propio handler de `SIGWINCH` y hace que
`getch()` devuelva `KEY_RESIZE`, yo **no** le pongo handler propio a esa
señal: si lo hiciera le rompería el redimensionado.

Lo que sí me costó es que hay que recortar todo lo que escribís: si el usuario
achica la terminal, `addstr()` fuera de los bordes tira `curses.error`. Lo
resolví con un helper que recorta siempre.

### Los handlers se instalan después de crear los hijos

`fork()` copia la tabla de handlers del padre. Si yo instalaba mis handlers
antes de lanzar los procesos, los 9 hijos los heredaban y un solo `SIGHUP`
disparaba 10 recargas de `config.json`.

Así que el orden en `main()` es: crear los objetos compartidos, lanzar los
hijos, y recién ahí instalar los handlers. Además cada hijo llama a
`preparar_hijo()` y se pone en ignorar `SIGINT`, `SIGHUP`, `SIGUSR1` y
`SIGUSR2`, dejando `SIGTERM` por defecto para que `terminate()` siga
funcionando.

Lo de ignorar `SIGINT` no es opcional: `Ctrl+C` se manda al grupo de procesos
en foreground, no solo al padre. Sin eso los 10 procesos recibían la señal a
la vez.

Esto se puede verificar con el propio monitor, que es lo que más me gustó del
TP: filtrás por `main.py`, seleccionás el padre, apretás `5` y en `SigCgt`
están las 5 señales que instalé. Seleccionás un analizador y esas mismas
señales aparecen en `SigIgn`.

### El self-pipe

Un handler de señal corre en un punto cualquiera del programa. Puede caer en
el medio de un `malloc()` o con un lock tomado. Si desde ahí llamo a algo que
necesita ese mismo lock, el proceso queda colgado para siempre.

Por eso mi handler hace una sola cosa:

```python
def _handler(self, numero, _frame):
    try:
        os.write(self.fd_escritura, bytes([numero]))
    except BlockingIOError:
        pass
```

Escribe un byte en un pipe y se va. No imprime, no abre archivos, no toca el
`Manager`, no toma locks.

El bucle de la TUI lee ese pipe en cada vuelta y ahí sí hace el trabajo pesado:
releer `config.json`, escribir el JSON del dump, cambiar el verbose. Todo en
contexto normal.

Los dos extremos del pipe están en modo no bloqueante: el de escritura para
que el handler no se cuelgue nunca si el buffer se llenara, el de lectura para
poder vaciarlo sin frenar la TUI.

Python tiene `signal.set_wakeup_fd()` que hace lo mismo por dentro. Lo hice a
mano porque es lo que quería entender.

## Conceptos de la materia que aparecen en el código

| Concepto | Clase | Dónde |
|---|---|---|
| `/proc` y anatomía de un proceso | 3 | Todo `procfs.py`. El `comm` de `stat` lo parseo buscando el **último** `)`, porque el nombre del ejecutable puede tener espacios y paréntesis y ahí cualquier `split()` se rompe. |
| Estados R/S/D/T/Z | 3 | Los coloreo en la lista. `D` es sleep no interrumpible: ni `SIGKILL` lo saca, por eso a veces `kill -9` parece que no hace nada. |
| Memoria virtual y `maps` | 3 | `leer_maps_agrupado()` agrupa las regiones por permisos y por las etiquetas `[heap]` y `[stack]`. |
| PID, PPID, namespaces | 3-4 | Columna PPID. Acá me llevé una sorpresa: como el compose usa `pid: "host"`, el contenedor comparte el namespace del host y mi `main.py` **no** es el PID 1, recibe un PID del host (medí `pid=29005`). Sin esa opción sería PID 1 y heredaría el rol de init. Elegí `pid: host` porque si no el monitor solo ve 2 o 3 procesos. |
| `fork` / `exec` / `wait` | 4 | `Process.start()` hace `fork()`. El `join()` del `finally` **es** el `wait()`: sin eso me quedaban 10 zombies. |
| Zombies | 4 | La vista Sistema los busca con `State == 'Z'` y muestra el PPID del padre que no llamó a `wait()`. |
| Copy-on-Write | 4 | Es lo que hace que el diseño funcione: los hijos heredan la `TablaProcesos`, los `Value` y el `Event` ya construidos sin copiar memoria hasta que alguien escribe. |
| File descriptors | 5 | Vista FDs. Cada entrada de `/proc/<pid>/fd/` es un symlink. Los fd 0/1/2 apuntan al mismo `/dev/pts/N` porque la terminal conecta entrada y salida al mismo dispositivo. |
| Herencia de fds | 5 | Lo vi en vivo: mi proceso Python tenía los fd 25 y 26 apuntando a logs de `vscode-server`. Nunca los abrí, los heredó por `fork()` y sobrevivieron al `exec()` porque no tenían `FD_CLOEXEC`. |
| Pipes | 5 | El self-pipe. Y algo que descubrí mirando mi propio monitor: los procesos que hacen `put()` en una `Queue` tienen un thread extra que yo no creé. Es el feeder thread que serializa y escribe al pipe. O sea que una `Queue` es un pipe + un thread + pickle. |
| Máscaras de señales | 6 | `decodificar_mascara()`. Son hex de 64 bits donde el bit N es la señal N+1 (no existe la señal 0). Lo verifiqué a mano: `SigIgn = 0000000001001000` son los bits 12 y 24, o sea las señales 13 y 25, o sea `SIGPIPE` y `SIGXFSZ`. |
| Bloqueadas vs ignoradas vs con handler | 6 | Las 5 máscaras en la vista Señales. Una bloqueada queda pendiente y llega después; una ignorada se pierde para siempre. `SIGKILL` y `SIGSTOP` no pueden estar en ninguna de las tres, y tengo un chequeo que avisaría si aparecieran. |
| Async-signal-safe | 6 | El self-pipe de `senales_monitor.py`. |
| mmap y memoria compartida | 7 | `Value` y `Array` usan `mmap` anónimo compartido. Se ven desde mi propia vista de Memoria como regiones con permiso `s`. |
| `Process`, `Queue`, `Pipe`, `Manager` | 8-9 | Los cuatro, cada uno donde corresponde. |
| `Value` y `Array` | 9 | Intervalos, flag de verbose y tabla de PIDs. |
| fork vs spawn | 9 | `set_start_method("fork")` explícito. Con `spawn` los argumentos se pickean y mis `ctypes` con `lock=False` no sobrevivirían. |
| Threads como LWPs y el GIL | 10 | Vista Threads. `/proc/<pid>/task/<tid>/` tiene los mismos archivos que un proceso porque en Linux un thread **es** un proceso que comparte memoria. El TID igual al PID es el principal. |
| Context switches | 10 | Vista Scheduling. Voluntario = se durmió solo (I/O, lock). Involuntario = lo sacó el scheduler. Calculo el ratio y etiqueto el perfil. |
| Scheduler, nice, policies | 10-11 | Vista Scheduling. `SCHED_FIFO` no tiene quantum y puede colgar el sistema. |
| SID y PGID | 11 | Vista Scheduling. Lo vi corriendo un comando desde bash: el SID era el del shell (6871) y el PGID uno nuevo que bash creó solo para ese comando (10738). Por eso `Ctrl+C` mata el comando y no la terminal. |

## Por qué procesos y no threads

Leer `/proc` es I/O, así que la pregunta tiene sentido. Pero lo que hago
después no es I/O: parsear cientos de archivos, hacer `split()`, decodificar
máscaras hex y calcular deltas es bytecode de Python, o sea CPU. Con 7 threads
el GIL me serializa esa parte; con 7 procesos cada uno tiene su intérprete y su
GIL y aprovecho los 8 cores.

Aparte hay aislamiento: si un analizador explota por una `PermissionError` que
no contemplé, los otros 6 siguen. El bucle común además captura cualquier
excepción y la mete en el snapshot, así que un analizador roto se ve como un
error en pantalla en vez de tumbar todo.

Y hay una razón práctica: con threads compartís memoria gratis y `Queue`,
`Pipe`, `Manager` y `Value` no tienen ningún sentido, que es justamente lo que
hay que usar en este TP.

## Limitaciones

- **El BSS no lo puedo separar del data.** Aparece en `maps` como una región
  anónima `rw-p` pegada al ejecutable pero el kernel no la etiqueta, así que no
  hay forma confiable de distinguirla de otro `mmap` anónimo. La agrupo con
  `data`/`anon`.
- **El snapshot no es una foto atómica.** Vistas distintas pueden reportar
  cantidades distintas de procesos al mismo tiempo. Es inherente al diseño, lo
  mitigo mostrando la edad de cada dato.
- **Recorto a 16 threads y 12 fds por proceso** (64 en modo verbose). Un
  navegador con 200 threads no entra en pantalla y leerlos todos se comería el
  intervalo. Muestro la cantidad real al lado de la mostrada.
- **Permisos.** Sin `CAP_SYS_PTRACE` no puedo leer `fd` ni `maps` de procesos
  ajenos. Distingo "sin permiso" de "sin descriptores" en pantalla, porque
  fuera de Docker `/sbin/init` aparecía con 0 fds y eso es mentira.
- **Escalabilidad.** Con 45 procesos el analizador más caro tarda 0.050 s
  contra 2 s de intervalo. Extrapolando a 400 procesos serían ~0.6 s: entra,
  pero el margen baja de ×40 a ×3. La TUI avisa `SATURADO` si la lectura pasa
  el 80 % del intervalo. No lo probé con esa carga real.
- **`starttime` lo leo pero no lo muestro.** Está en jiffies desde el boot y
  habría que combinarlo con `btime` para pasarlo a fecha.
- **Si el kernel recicla un PID** el `MedidorCPU` se puede confundir. Detecto
  el delta negativo y devuelvo `None`, pero un PID reciclado con más jiffies
  que el anterior daría una lectura mala por un ciclo.
- **`docker compose up` no sirve para la TUI**, hay que usar `run`.
- **Nunca pude ver un proceso en `D` ni un zombie** para verificar el
  coloreado. La lógica está pero no la comprobé en vivo. Está en `dudas.md`.
- **En terminales de menos de ~100 columnas** el layout queda apretado.

## Cómo probarlo

```bash
# los parsers de /proc, sin multiprocessing de por medio
python3 tests/prueba_procfs.py
python3 tests/prueba_procfs.py 1

# que no queden zombies
python3 src/main.py &
sleep 10 && kill -TERM %1 && sleep 2
ps -eo pid,stat,comm | grep -w Z

# la arquitectura desde afuera
PID=$(pgrep -f 'src/main.py' | head -1)
ps -o pid,ppid,pgid,sid,stat,nlwp,comm --ppid $PID
```

El smoke test imprime, al lado de cada dato, el comando de `ps` o `cat` con el
que compararlo a mano.

## Capturas
![alt text](image.png) 
![alt text](image-1.png) 
![alt text](image-2.png)


## Lo que aprendí

Lo que más me sorprendió fue darme cuenta de que `multiprocessing.Queue` no es
una estructura mágica sino un pipe, un thread y pickle. Y no lo leí en la
documentación: lo vi en mi propio monitor. Cuando levanté los primeros tres
procesos y miré la vista de threads, el analizador tenía 2 threads y yo no
había creado ninguno. El segundo era el feeder thread. Ahí me cayó la ficha de
que todo `multiprocessing` está construido arriba de las primitivas del sistema
operativo que veníamos viendo, no al lado.

Lo que más me costó fue entender por qué un handler de señal no puede hacer el
trabajo directamente. Al principio pensé que era un tema de performance, que
tenía que ser corto para no demorar. Estaba equivocado: es un problema de
corrección. El handler te interrumpe en cualquier punto, incluso con un lock
tomado, y si desde ahí pedís ese mismo lock el proceso se cuelga para siempre.
Recién cuando lo entendí así le encontré sentido al self-pipe.

Y lo que más me sirvió fue equivocarme temprano con lo del `push` vs `pull`.
Parecía un detalle de implementación y resultó que definía toda la
arquitectura. Lo mejor es que tuvo una consecuencia que yo no había previsto:
al no gastar 7 colas me quedó una libre para el agregador, y eso me permitió
tener un solo escritor del snapshot. La race condition más peligrosa del
sistema no la resolví con un lock, se me fue sola como efecto secundario de una
decisión que había tomado por otro motivo.
