FROM golang:1.26-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY cmd/indexer ./cmd/indexer
RUN CGO_ENABLED=0 go build -trimpath -o /indexer ./cmd/indexer

FROM alpine:3.23
COPY --from=build /indexer /usr/local/bin/indexer
USER 65534:65534
ENTRYPOINT ["indexer"]
