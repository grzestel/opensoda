ARG BUILD_FROM=ghcr.io/home-assistant/base-debian:bookworm
FROM ${BUILD_FROM}

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    cmake \
    git \
    jq \
    ninja-build \
    python3 \
    python3-pip \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/opensoda
RUN git clone --depth 1 https://github.com/AuroraWright/opensoda.git . \
    && mkdir -p third_party \
    && git clone --depth 1 --branch v2.18.0 https://github.com/tensorflow/tensorflow.git third_party/tensorflow \
    && git clone --depth 1 --branch v0.3.1 https://github.com/s-yata/marisa-trie.git third_party/marisa-trie

RUN cmake -S . -B build -G Ninja \
    && ninja -C build soda_transcribe

RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
RUN pip install --no-cache-dir wyoming aiohttp

COPY wyoming_opensoda.py /usr/local/bin/wyoming_opensoda.py
COPY run.sh /run.sh
RUN chmod +x /run.sh /usr/local/bin/wyoming_opensoda.py

CMD ["/run.sh"]
