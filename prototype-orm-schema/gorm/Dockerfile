FROM golang:1.27.4-trixie
WORKDIR /app
COPY go.* ./
RUN go mod download
COPY main.go ./
COPY migrations/ migrations/
RUN go build -p 2 -o /usr/local/bin/prototype .
CMD ["prototype"]
