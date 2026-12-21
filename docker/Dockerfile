FROM python:3.11-slim

WORKDIR /opt/autosage

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Build pinned Linux CPU-only llama-server (no GPU offloading, no Windows .exe)
RUN git clone --depth 1 https://github.com/ggml-org/llama.cpp /tmp/llama.cpp \
    && cmake -S /tmp/llama.cpp -B /tmp/llama.cpp/build -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=OFF \
    && cmake --build /tmp/llama.cpp/build --target llama-server -j"$(nproc)" \
    && cp /tmp/llama.cpp/build/bin/llama-server /usr/local/bin/llama-server \
    && rm -rf /tmp/llama.cpp

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config/ config/
COPY data/kb/ data/kb/
COPY data/runtime/ data/runtime/
COPY src/ src/
COPY benchmarks/ benchmarks/

ENV AUTOSAGE_HOST=127.0.0.1
EXPOSE 8000

CMD ["python", "-m", "src.main", "--mode", "replay", "--host", "127.0.0.1", "--port", "8000"]
