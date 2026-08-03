FROM python:3.11-slim

# procps trae ps/top: NO los usamos en el codigo (esta prohibido por el
# enunciado), pero sirven para comparar a mano nuestra salida contra la del
# sistema durante el desarrollo y la defensa.
RUN apt-get update && apt-get install -y --no-install-recommends \
        procps \
    && rm -rf /var/lib/apt/lists/*

# TERM le dice a curses que tipo de terminal tiene enfrente. Sin esto, curses
# no sabe que secuencias de escape emitir y la TUI sale rota.
ENV TERM=xterm-256color
# PYTHONUNBUFFERED: sin esto stdout queda bufferizado cuando no es un tty y
# los mensajes de arranque no aparecen hasta que el proceso termina.
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.json .
COPY src/ ./src/

# OJO CON EL PID 1:
# El docker-compose.yml usa `pid: "host"`, asi que el contenedor COMPARTE el
# namespace de PIDs del host. Consecuencia: este proceso NO es el PID 1,
# recibe un PID del host (se comprobo: pid=29005).
# Sin `pid: host` el contenedor tendria su propio namespace, este proceso
# seria el PID 1 y heredaria la responsabilidad de init de cosechar
# huerfanos. Se eligio `pid: host` porque sin eso el monitor solo veria 2 o 3
# procesos y no habria nada que monitorear.
# En cualquiera de los dos casos hacemos join() de todos los hijos en el
# bloque finally, asi que no quedan zombies.
CMD ["python", "-u", "src/main.py"]
