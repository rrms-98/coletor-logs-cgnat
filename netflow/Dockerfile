FROM debian:trixie-slim

ARG NETFLOW_UID=10055

RUN apt-get update \
 && apt-get install -y --no-install-recommends nfdump python3 tzdata procps \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd -g ${NETFLOW_UID} netflow \
 && useradd -u ${NETFLOW_UID} -g netflow -M -d /data -s /usr/sbin/nologin netflow \
 && mkdir -p /data /config /app

COPY scripts/entrypoint.py scripts/healthcheck.py /app/

USER netflow
WORKDIR /data
STOPSIGNAL SIGTERM
ENTRYPOINT ["python3", "/app/entrypoint.py"]
