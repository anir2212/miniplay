package main

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"testing"
)

func TestSyntheticIPsAreDistinctBenchmarkAddresses(t *testing.T) {
	benchmark := netip.MustParsePrefix("198.18.0.0/15")
	seen := map[string]bool{}
	for i := 0; i < 70000; i++ {
		ip := syntheticIP(i)
		addr, err := netip.ParseAddr(ip)
		if err != nil || !benchmark.Contains(addr) || seen[ip] {
			t.Fatalf("index %d gave %q (err %v, duplicate %v)", i, ip, err, seen[ip])
		}
		seen[ip] = true
	}
}

func TestPercentileRoundsToNearestPosition(t *testing.T) {
	values := []float64{1, 2, 3, 4, 5, 6, 7, 8, 9, 10}
	if got := percentile(values, .5); got != 6 {
		t.Fatalf("p50 = %v", got)
	}
	if got := percentile(values, .99); got != 10 {
		t.Fatalf("p99 = %v", got)
	}
	if got := percentile(nil, .5); got != 0 {
		t.Fatalf("empty = %v", got)
	}
}

func TestWatchReportsHandshakeStatusWithoutSyntheticUser(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer server.Close()
	p := probe{base: server.URL}
	_, err := p.watch(context.Background(), "synthetic-user-1")
	if err == nil || !strings.Contains(err.Error(), "websocket HTTP 503") {
		t.Fatalf("expected handshake status, got %v", err)
	}
	if strings.Contains(err.Error(), "synthetic-user-1") {
		t.Fatalf("diagnostic leaked synthetic user: %v", err)
	}
}

func TestRecorderRetainsBoundedErrorDetails(t *testing.T) {
	r := newRecorder()
	for i := 0; i < 10; i++ {
		r.fail("live_connect", fmt.Errorf("error %d", i))
	}
	s := r.summaries()["live_connect"]
	if s.Errors != 10 || len(s.ErrorDetails) != 9 || s.ErrorDetails["other errors (sample limit reached)"] != 2 {
		t.Fatalf("unexpected error summary: %+v", s)
	}
}
