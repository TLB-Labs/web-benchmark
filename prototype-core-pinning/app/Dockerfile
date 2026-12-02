FROM golang:1.27 AS b
WORKDIR /s
COPY main.go .
RUN go mod init proto && go get github.com/jackc/pgx/v5@v5.13.0 && go mod tidy && CGO_ENABLED=0 go build -o /app .
FROM scratch
COPY --from=b /app /app
CMD ["/app"]
