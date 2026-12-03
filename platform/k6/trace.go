// Package wbtrace records native constant-arrival executor observations.
package wbtrace

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"time"
)

const (
	headerBytes = 64
	recordBytes = 64
)

type Trace struct {
	data        []byte
	start       time.Time
	usage       syscall.Rusage
	path        string
	stop        chan struct{}
	done        chan error
	inFlight    atomic.Int32
	maxInFlight atomic.Int32
}

type Slot struct {
	trace    *Trace
	ordinal  int
	inFlight bool
}

type slotContextKey struct{}

func WithSlot(ctx context.Context, slot *Slot) context.Context {
	return context.WithValue(ctx, slotContextKey{}, slot)
}

func CurrentSlot(ctx context.Context) *Slot {
	s, _ := ctx.Value(slotContextKey{}).(*Slot)
	return s
}

func Open(dir, phase string, count, rate, unit int64) (*Trace, error) {
	f, err := os.OpenFile(filepath.Join(dir, phase+".wbslots"), os.O_CREATE|os.O_EXCL|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	size := headerBytes + int(count)*recordBytes
	if err := f.Truncate(int64(size)); err != nil {
		return nil, err
	}
	data, err := syscall.Mmap(int(f.Fd()), 0, size, syscall.PROT_READ|syscall.PROT_WRITE, syscall.MAP_SHARED)
	if err != nil {
		return nil, err
	}
	copy(data, "WBSLOTS1")
	put(data, 8, count)
	put(data, 16, rate)
	put(data, 24, unit)
	return &Trace{data: data, path: filepath.Join(dir, phase+".resources.json")}, nil
}

func put(b []byte, offset int, n int64) {
	binary.LittleEndian.PutUint64(b[offset:], uint64(n))
}

func cpuNS(r syscall.Rusage) int64 {
	return r.Utime.Nano() + r.Stime.Nano()
}

func (t *Trace) Start(start time.Time) {
	t.start = start
	_ = syscall.Getrusage(syscall.RUSAGE_SELF, &t.usage)
	put(t.data, 32, start.UnixNano())
	t.stop, t.done = make(chan struct{}), make(chan error)
	go t.sample()

}

func (t *Trace) sample() {
	type sample struct {
		ElapsedNS int64 `json:"elapsedNS"`
		CPUNS     int64 `json:"cpuNS"`
	}
	stats := struct {
		Cgroup  map[string]string `json:"cgroup"`
		Samples []sample          `json:"samples"`
	}{Cgroup: map[string]string{}, Samples: []sample{{}}}
	for _, name := range []string{"cpuset.cpus.effective", "cpu.max", "memory.max", "memory.swap.max"} {
		raw, err := os.ReadFile(filepath.Join("/sys/fs/cgroup", name))
		if err == nil {
			stats.Cgroup[name] = strings.TrimSpace(string(raw))
		}
	}
	add := func() {
		var usage syscall.Rusage
		if syscall.Getrusage(syscall.RUSAGE_SELF, &usage) == nil {
			stats.Samples = append(stats.Samples, sample{time.Since(t.start).Nanoseconds(), cpuNS(usage) - cpuNS(t.usage)})
		}
	}
	ticker := time.NewTicker(30 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ticker.C:
			add()
		case <-t.stop:
			add()
			body, err := json.Marshal(stats)
			if err == nil {
				err = os.WriteFile(t.path, body, 0600)
			}
			t.done <- err
			return
		}
	}
}

func (t *Trace) Close() error {
	var usage syscall.Rusage
	if err := syscall.Getrusage(syscall.RUSAGE_SELF, &usage); err != nil {
		return err
	}
	elapsed := time.Since(t.start)
	if !t.start.IsZero() {
		put(t.data, 40, elapsed.Nanoseconds())
		put(t.data, 48, cpuNS(usage)-cpuNS(t.usage))
		put(t.data, 56, int64(t.maxInFlight.Load()))
	}
	unmap := syscall.Munmap(t.data)
	if t.stop != nil {
		close(t.stop)
		if err := <-t.done; err != nil {
			return err
		}
	}
	return unmap
}

func (t *Trace) record(ordinal int) []byte {
	return t.data[headerBytes+ordinal*recordBytes : headerBytes+(ordinal+1)*recordBytes]
}

// Drop reason 1 is VU exhaustion. Reason 2 is a missed dispatch deadline.
func (t *Trace) Drop(ordinal int, reason byte) {
	b := t.record(ordinal)
	put(b, 0, time.Since(t.start).Nanoseconds())
	b[62] = reason
}

func (s *Slot) Dispatch(trace *Trace, ordinal int, running uint64) {
	s.trace, s.ordinal = trace, ordinal
	b := s.trace.record(ordinal)
	put(b, 0, time.Since(trace.start).Nanoseconds())
	binary.LittleEndian.PutUint16(b[60:], uint16(running))
	b[62] = 3
}

func (s *Slot) Complete() {
	if s.inFlight {
		s.trace.inFlight.Add(-1)
		s.inFlight = false
	}
	put(s.trace.record(s.ordinal), 24, time.Since(s.trace.start).Nanoseconds())
}

// Ordinal returns the scheduled ordinal, independent of earlier drops.
func (s *Slot) Ordinal() int {
	return s.ordinal
}

func (s *Slot) Send() {
	s.inFlight = true
	current := s.trace.inFlight.Add(1)
	for prior := s.trace.maxInFlight.Load(); current > prior; prior = s.trace.maxInFlight.Load() {
		if s.trace.maxInFlight.CompareAndSwap(prior, current) {
			break
		}
	}
	put(s.trace.record(s.ordinal), 8, time.Since(s.trace.start).Nanoseconds())
}

func (s *Slot) Receive() {
	if s.inFlight {
		s.trace.inFlight.Add(-1)
		s.inFlight = false
	}
	put(s.trace.record(s.ordinal), 16, time.Since(s.trace.start).Nanoseconds())
}

// Observe accepts only typed fields. No response bodies, headers or secrets reach disk.
func (s *Slot) Observe(status, errorCode, problem, flags, sent, received int, id, version int64) error {
	if status < 0 || status > 599 || errorCode < 0 || errorCode > 65535 ||
		problem < 0 || problem > 255 || flags < 0 || flags > 255 ||
		sent < 0 || received < 0 || id < 0 || version < 0 || version > 2147483647 {
		return fmt.Errorf("invalid workload observation")
	}
	b := s.trace.record(s.ordinal)
	put(b, 32, id)
	binary.LittleEndian.PutUint32(b[40:], uint32(version))
	binary.LittleEndian.PutUint32(b[44:], uint32(sent))
	binary.LittleEndian.PutUint32(b[48:], uint32(received))
	binary.LittleEndian.PutUint16(b[52:], uint16(status))
	binary.LittleEndian.PutUint16(b[54:], uint16(errorCode))
	b[56], b[57], b[58] = byte(problem), byte(flags), 1
	return nil
}
