FROM node:22-slim AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.13-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends g++ make \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY pyproject.toml README.md CMakeLists.txt ./
COPY native/ native/
COPY python/ python/
COPY --from=web /src/python/kinemabench/static/ python/kinemabench/static/
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --groups dialout bench \
    && mkdir /data && chown bench /data
COPY --from=build /install /usr/local
USER bench
VOLUME /data
EXPOSE 8460
ENTRYPOINT ["kinemabench"]
CMD ["serve", "--host", "0.0.0.0", "--data", "/data", "--device", "sim:serial"]
