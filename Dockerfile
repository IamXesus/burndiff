FROM node:24-bookworm-slim AS frontend
WORKDIR /build/ui
COPY ui/package.json ui/pnpm-lock.yaml ./
RUN corepack enable && pnpm install --frozen-lockfile
COPY ui/ ./
RUN pnpm build

FROM python:3.12-slim AS package
WORKDIR /build
COPY pyproject.toml README.md ./
COPY src/ src/
COPY --from=frontend /build/src/burndiff/web/static/ src/burndiff/web/static/
RUN pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.12-slim
RUN --mount=type=bind,from=package,source=/wheels,target=/wheels \
    pip install --no-cache-dir --no-index --find-links=/wheels burndiff
RUN useradd --uid 10001 --user-group --create-home burndiff \
    && install -d -o burndiff -g burndiff /data

ENV BURNDIFF_DB_PATH=/data/burndiff.db
USER burndiff
VOLUME ["/data"]
EXPOSE 8787 8788
ENTRYPOINT ["burndiff"]
CMD ["ui", "--host", "0.0.0.0", "--no-open"]
