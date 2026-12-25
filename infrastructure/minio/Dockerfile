# Disposable CI and local development only. Production uses external storage.
FROM golang:1.25-bookworm AS build
# Upstream RELEASE.2025-10-15T17-29-55Z. Keep module verification enabled.
RUN CGO_ENABLED=0 go install -p 2 -trimpath -ldflags="-s -w" github.com/minio/minio@9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a \
    && go clean -cache -modcache

FROM alpine:3.22
COPY --from=build /go/bin/minio /usr/local/bin/minio
VOLUME ["/data"]
ENTRYPOINT ["/usr/local/bin/minio"]
