// A fast loopback responder for generator calibration. The inputs describe
// expected responses independently of what k6 checks.
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"
)

type response struct {
	Status      int               `json:"status"`
	Headers     map[string]string `json:"headers"`
	Body        string            `json:"body"`
	BodyFile    string            `json:"bodyFile"`
	DelayMicros int               `json:"delayMicros"`
	bytes       []byte
	HasSession  bool `json:"hasSession"`
}

func main() {
	config, err := os.ReadFile(os.Args[1])
	if err != nil {
		log.Fatal(err)
	}
	var responses []response
	if err := json.Unmarshal(config, &responses); err != nil {
		log.Fatal(err)
	}
	for i := range responses {
		r := &responses[i]
		r.bytes = []byte(r.Body)
		if r.BodyFile != "" {
			r.bytes, err = os.ReadFile(r.BodyFile)
			if err != nil {
				log.Fatal(err)
			}
		}
	}
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		log.Fatal(err)
	}
	fmt.Println(listener.Addr())
	server := &http.Server{
		ReadHeaderTimeout: 5 * time.Second,
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			index, err := strconv.Atoi(r.Header.Get("X-WB-Fixture-Slot"))
			if err != nil || index < 0 || index >= len(responses) {
				http.Error(w, "fixture index is invalid", http.StatusBadRequest)
				return
			}
			if _, err := io.Copy(io.Discard, r.Body); err != nil {
				http.Error(w, "incomplete request body", http.StatusBadRequest)
				return
			}
			response := responses[index]
			if response.DelayMicros > 0 {
				time.Sleep(time.Duration(response.DelayMicros) * time.Microsecond)
			}
			for key, value := range response.Headers {
				w.Header().Set(key, value)
			}
			body := response.bytes
			if response.HasSession {
				expires := time.Now().UTC().Add(24 * time.Hour).Format(time.RFC3339Nano)
				body = []byte(strings.Replace(response.Body, "<fixture-expiry>", expires, 1))
			}
			if response.Status != 204 {
				w.Header().Set("Content-Length", strconv.Itoa(len(body)))
			}
			w.WriteHeader(response.Status)
			_, _ = w.Write(body)
		}),
	}
	log.Fatal(server.Serve(listener))
}
