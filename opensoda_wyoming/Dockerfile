ARG BUILD_FROM=ghcr.io/home-assistant/base-debian:bookworm

# ---------- STAGE 1: budowa ----------
FROM ${BUILD_FROM} AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake git ninja-build \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/opensoda
RUN git clone --depth 1 https://github.com/AuroraWright/opensoda.git . \
    && mkdir -p third_party \
    && git clone --depth 1 --branch v2.18.0 https://github.com/tensorflow/tensorflow.git third_party/tensorflow \
    && git clone --depth 1 --branch v0.3.1 https://github.com/s-yata/marisa-trie.git third_party/marisa-trie \
    && cmake -S . -B build -G Ninja && ninja -C build soda_transcribe

# ---------- STAGE 2: runtime ----------
FROM ${BUILD_FROM}
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates jq python3 python3-venv \
    && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /opt/opensoda/build
COPY --from=build /opt/opensoda/build/soda_transcribe /opt/opensoda/build/soda_transcribe
RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
RUN pip install --no-cache-dir wyoming aiohttp
COPY wyoming_opensoda.py /usr/local/bin/wyoming_opensoda.py
COPY run.sh /run.sh
RUN chmod +x /run.sh /usr/local/bin/wyoming_opensoda.py
CMD ["/run.sh"]
