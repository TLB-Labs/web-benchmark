FROM golang:1.27.4-trixie
WORKDIR /prototype
COPY go.* ./
COPY main.go .
RUN GOMAXPROCS=2 go build -mod=readonly -o /usr/local/bin/probe .
