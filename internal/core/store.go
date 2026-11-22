package core

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Record is one observed request.
type Record struct {
	ID        uint64 `json:"id"`
	Time      string `json:"time"`
	Action    string `json:"action"`
	Rule      string `json:"rule"`
	Host      string `json:"host"`
	Port      int    `json:"port"`
	Method    string `json:"method"`
	Path      string `json:"path"`
	Scheme    string `json:"scheme"`
	Mode      string `json:"mode"`
	Status    string `json:"status"`
	BytesUp   int64  `json:"bytesUp"`
	BytesDown int64  `json:"bytesDown"`
	Duration  int64  `json:"durationMs"`
	Error     string `json:"error,omitempty"`
}

// Stats is a small aggregate for the dashboard.
type Stats struct {
	Total     int   `json:"total"`
	Proxied   int   `json:"proxied"`
	Direct    int   `json:"direct"`
	Blocked   int   `json:"blocked"`
	Errors    int   `json:"errors"`
	BytesUp   int64 `json:"bytesUp"`
	BytesDown int64 `json:"bytesDown"`
}

type Store struct {
	mu      sync.RWMutex
	events  []Record
	max     int
	nextID  uint64
	stats   Stats
	logFile string
	logMu   sync.Mutex
}

func NewStore(cfg *Config) *Store {
	s := &Store{max: cfg.Retention}
	if s.max <= 0 {
		s.max = 1000
	}
	if err := os.MkdirAll(cfg.LogDir, 0o755); err == nil {
		s.logFile = filepath.Join(cfg.LogDir, "access-"+time.Now().Format("2006-01-02")+".log")
	}
	return s
}

func (s *Store) Add(r Record) {
	r.ID = atomic.AddUint64(&s.nextID, 1)
	if r.Time == "" {
		r.Time = time.Now().Format("15:04:05.000")
	}
	s.mu.Lock()
	s.events = append(s.events, r)
	if len(s.events) > s.max {
		s.events = append([]Record(nil), s.events[len(s.events)-s.max:]...)
	}
	s.stats.Total++
	switch r.Action {
	case "proxy":
		s.stats.Proxied++
	case "direct":
		s.stats.Direct++
	case "block":
		s.stats.Blocked++
	}
	if r.Error != "" {
		s.stats.Errors++
	}
	s.stats.BytesUp += r.BytesUp
	s.stats.BytesDown += r.BytesDown
	s.mu.Unlock()

	s.writeLog(r)
}

func (s *Store) writeLog(r Record) {
	if s.logFile == "" {
		return
	}
	path := r.Path
	if len(path) > 90 {
		path = path[:87] + "..."
	}
	line := fmt.Sprintf("%s  %-6s  %s:%d  %-6s %-90s  %-8s  ↓%s ↑%s  %dms  rule=%s mode=%s",
		r.Time, strings.ToUpper(r.Action), r.Host, r.Port, r.Method, path,
		r.Status, humanBytes(r.BytesDown), humanBytes(r.BytesUp), r.Duration, r.Rule, r.Mode)
	if r.Error != "" {
		line += "  err=" + r.Error
	}
	s.logMu.Lock()
	defer s.logMu.Unlock()
	if f, err := os.OpenFile(s.logFile, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644); err == nil {
		_, _ = f.WriteString(line + "\n")
		f.Close()
	}
}

func humanBytes(n int64) string {
	if n < 1024 {
		return fmt.Sprintf("%dB", n)
	}
	if n < 1024*1024 {
		return fmt.Sprintf("%.1fK", float64(n)/1024)
	}
	return fmt.Sprintf("%.1fM", float64(n)/(1024*1024))
}

// Snapshot returns a copy of recent events and the aggregate stats.
func (s *Store) Snapshot() ([]Record, Stats) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := append([]Record(nil), s.events...)
	return out, s.stats
}

// Recent returns the last n events, newest first.
func (s *Store) Recent(n int) []Record {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if n > len(s.events) {
		n = len(s.events)
	}
	out := make([]Record, 0, n)
	for i := len(s.events) - 1; i >= len(s.events)-n; i-- {
		out = append(out, s.events[i])
	}
	return out
}
