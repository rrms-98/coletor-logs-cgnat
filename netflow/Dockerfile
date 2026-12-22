# nfdump compilado do código-fonte: o pacote do Debian 13 (1.7.5) descarta o horário do evento NAT
# enviado pelo A10 (flowStartMilliseconds, IE 152) – corrigido no nfdump 1.7.6+.
# NÃO atualizar para 1.7.9/1.7.10: nelas, se o coletor reinicia no meio da hora, o arquivo da hora é
# SUBSTITUÍDO (rename sobre o existente) em vez de receber o restante anexado – perda de registros.
# Correção aplicada na compilação (sed em flowsource.c): NextFlowSource() guarda a posição em variável static
# usada por duas threads ao mesmo tempo; com vários -n, um exportador podia ser pulado na parada ou na virada
# e o arquivo da hora ficava como nfcapd.current.* sem finalizar (fora das consultas).
ARG NFDUMP_VERSION=1.7.8
ARG NFDUMP_SHA256=d9b881f7e3ecde281c1116e8330ae612d0e5adcd0e952f401b2045c6446a1232

FROM debian:trixie-slim AS build
ARG NFDUMP_VERSION
ARG NFDUMP_SHA256
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl build-essential autoconf automake libtool \
      pkg-config flex bison libbz2-dev liblz4-dev libzstd-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN curl -fsSL -o nfdump.tar.gz "https://github.com/phaag/nfdump/archive/refs/tags/v${NFDUMP_VERSION}.tar.gz" \
 && echo "${NFDUMP_SHA256}  nfdump.tar.gz" | sha256sum -c - \
 && tar xzf nfdump.tar.gz --strip-components=1 \
 && sed -i 's/^    static source_array_t \*source_array = NULL;/    static _Thread_local source_array_t *source_array = NULL;/' src/collector/flowsource.c \
 && grep -q '^    static _Thread_local source_array_t \*source_array = NULL;' src/collector/flowsource.c \
 && ./autogen.sh \
 && ./configure --prefix=/usr/local \
 && make -j"$(nproc)" \
 && make install-strip

FROM debian:trixie-slim

ARG NETFLOW_UID=10055

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 tzdata procps libbz2-1.0 liblz4-1 libzstd1 zlib1g \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd -g ${NETFLOW_UID} netflow \
 && useradd -u ${NETFLOW_UID} -g netflow -M -d /data -s /usr/sbin/nologin netflow \
 && mkdir -p /data /config /app

COPY --from=build /usr/local/ /usr/local/
RUN ldconfig && nfdump -V

COPY scripts/entrypoint.py scripts/healthcheck.py /app/

USER netflow
WORKDIR /data
STOPSIGNAL SIGTERM
ENTRYPOINT ["python3", "/app/entrypoint.py"]
