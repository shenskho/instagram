# worker image: Node (job runner) + Python engine + ffmpeg + local image generator. Big models live in storage/models, not here.

# stable-diffusion.cpp command line (CPU). The source comes from PyPI (stable-diffusion-cpp-python bundles it).
FROM node:22-bookworm AS sdcpp
ARG SDCPP_PY_VERSION=0.4.7
RUN apt-get update && apt-get install -y --no-install-recommends cmake python3 ca-certificates && rm -rf /var/lib/apt/lists/*
COPY docker/fetch_sdist.py /tmp/fetch_sdist.py
RUN python3 /tmp/fetch_sdist.py stable-diffusion-cpp-python "${SDCPP_PY_VERSION}" /tmp/sd \
 && tar -xzf /tmp/sd/stable_diffusion_cpp_python-*.tar.gz -C /tmp/sd \
 && cd /tmp/sd/stable_diffusion_cpp_python-*/vendor/stable-diffusion.cpp \
 && cmake -B build -DCMAKE_BUILD_TYPE=Release -DSD_BUILD_EXAMPLES=ON -DSD_WEBP=OFF -DSD_WEBM=OFF \
      -DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON \
 && cmake --build build --config Release -j "$(nproc)" --target sd-cli \
 && cp build/bin/sd-cli /usr/local/bin/sd-cli && rm -rf /tmp/sd

FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv ffmpeg libraqm0 libfribidi0 libgomp1 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /app
COPY packages/engine /app/packages/engine
RUN pip install --no-cache-dir "/app/packages/engine[stt]" resvg-py \
 && bash /app/packages/engine/scripts/fetch_assets.sh /opt/autoedit-assets \
 && rm -rf /root/.npm
ENV AUTOEDIT_ASSETS=/opt/autoedit-assets
COPY --from=sdcpp /usr/local/bin/sd-cli /usr/local/bin/sd-cli
COPY package.json package-lock.json ./
COPY packages/shared/package.json packages/shared/
COPY packages/db/package.json packages/db/
COPY packages/director/package.json packages/director/
COPY apps/api/package.json apps/api/
COPY apps/worker/package.json apps/worker/
COPY apps/web/package.json apps/web/
RUN npm ci --no-audit --no-fund --workspace @autoreel/worker --include-workspace-root && rm -rf /root/.npm
COPY tsconfig.base.json ./
COPY packages/shared packages/shared
COPY packages/db packages/db
COPY packages/director packages/director
COPY apps/worker apps/worker
CMD ["npm", "run", "start", "-w", "@autoreel/worker"]
