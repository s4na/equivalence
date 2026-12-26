FROM golang:1.26-alpine AS build
WORKDIR /repo/demo/go
COPY --from=probes go.mod /repo/src/equivalence/native/mysql/
COPY go.mod go.sum ./
RUN go mod download
COPY cmd/indexer ./cmd/indexer
COPY --from=probes trace.go /repo/src/equivalence/native/mysql/
COPY *.go ./
RUN --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 go build -trimpath -o /out/ . ./cmd/indexer

FROM alpine:3.23
COPY --from=build /out/ /usr/local/bin/
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["store"]
