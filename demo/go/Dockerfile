FROM golang:1.26-alpine AS build
WORKDIR /repo/demo/go
COPY --from=probes go.mod /repo/src/equivalence/native/mysql/
COPY go.mod go.sum ./
RUN go mod download
COPY cmd/indexer ./cmd/indexer
RUN CGO_ENABLED=0 go build -trimpath -o /indexer ./cmd/indexer
COPY --from=probes trace.go /repo/src/equivalence/native/mysql/
COPY *.go ./
RUN CGO_ENABLED=0 go build -trimpath -o /store .

FROM alpine:3.23
COPY --from=build /store /usr/local/bin/store
COPY --from=build /indexer /usr/local/bin/indexer
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["store"]
