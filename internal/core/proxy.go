package core

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"
)

// Proxy is the local HTTP/SOCKS gateway that observes and routes Steam traffic.
type Proxy struct {
	cfg   *Config
	store *Store

	mu       sync.RWMutex
	dialer   *Dialer
	trProxy  *http.Transport
	trDirect *http.Transport

	caOnce  sync.Once
	caValue *CA
	caErr   error

	server  *http.Server
	control *http.Server

	// 链式热点：把无线热点上的流量接到本代理。见 hotspot.go。
	hotspot *Hotspot
}

func NewProxy(cfg *Config, store *Store) *Proxy {
	p := &Proxy{cfg: cfg, store: store}
	p.rebuild()
	p.hotspot = NewHotspot(p)
	return p
}

func (p *Proxy) rebuild() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.dialer = NewDialer(p.cfg)
	p.trProxy = buildTransport(p.cfg, true)
	p.trDirect = buildTransport(p.cfg, false)
}

func (p *Proxy) transport() *http.Transport {
	p.mu.RLock()
	defer p.mu.RUnlock()
	return p.trProxy
}

func (p *Proxy) transportFor(action string) *http.Transport {
	p.mu.RLock()
	defer p.mu.RUnlock()
	if action == "proxy" {
		return p.trProxy
	}
	return p.trDirect
}

func buildTransport(cfg *Config, viaUpstream bool) *http.Transport {
	t := &http.Transport{
		DialContext:           raceDial,
		TLSClientConfig:       &tls.Config{MinVersion: tls.VersionTLS12},
		MaxIdleConns:          100,
		IdleConnTimeout:       90 * time.Second,
		ResponseHeaderTimeout: 90 * time.Second,
		ForceAttemptHTTP2:     false,
	}
	if viaUpstream {
		raw := cfg.UpstreamURL()
		if raw != "" {
			if u, err := url.Parse(raw); err == nil {
				switch strings.ToLower(u.Scheme) {
				case "http", "https":
					t.Proxy = http.ProxyURL(u)
				case "socks5", "socks5h":
					d := NewDialer(cfg)
					t.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
						return d.Dial(ctx, network, addr, true)
					}
				}
			}
		}
	}
	return t
}

// SetUpstream changes the upstream proxy at runtime (used by the dashboard).
func (p *Proxy) SetUpstream(s string) error {
	if err := p.cfg.SetUpstream(s); err != nil {
		return err
	}
	p.rebuild()
	return nil
}

func (p *Proxy) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method == http.MethodConnect {
		p.handleConnect(w, r)
		return
	}
	p.handlePlain(w, r)
}

func (p *Proxy) handlePlain(w http.ResponseWriter, r *http.Request) {
	started := time.Now()
	addr := r.URL.Host
	if addr == "" {
		addr = r.Host
	}
	host, port := HostPort(addr)
	if port == 0 {
		port = 80
	}
	decision := p.cfg.Decide(host, port, r.URL.Path)
	if decision.Action == "proxy" && p.cfg.UpstreamURL() == "" {
		decision = Decision{Action: "direct", Rule: "no-upstream"}
	}

	hj, ok := w.(http.Hijacker)
	if !ok {
		http.Error(w, "hijack unsupported", http.StatusInternalServerError)
		return
	}
	conn, _, err := hj.Hijack()
	if err != nil {
		return
	}
	defer conn.Close()

	rec := Record{
		Time: started.Format("15:04:05.000"), Action: decision.Action, Rule: decision.Rule,
		Host: host, Port: port, Method: r.Method, Path: r.URL.RequestURI(), Scheme: "http", Mode: "http",
	}
	finish := func(status, errStr string, up, down int64) {
		rec.Status, rec.Error, rec.BytesUp, rec.BytesDown = status, errStr, up, down
		rec.Duration = time.Since(started).Milliseconds()
		p.store.Add(rec)
	}

	if decision.Action == "block" {
		_, _ = io.WriteString(conn, "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
		finish("403", "", 0, 0)
		return
	}

	outReq := r.Clone(context.Background())
	outReq.RequestURI = ""
	outReq.Host = r.Host
	var up int64
	if outReq.Body != nil {
		outReq.Body = &countReader{r: outReq.Body, n: &up}
	}
	resp, err := p.transportFor(decision.Action).RoundTrip(outReq)
	if err != nil {
		_, _ = fmt.Fprint(conn, "HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
		finish("502", shortErr(err.Error()), up, 0)
		return
	}
	defer resp.Body.Close()
	resp.Close = true
	var down int64
	writeErr := resp.Write(&countWriter{w: conn, n: &down})
	if writeErr != nil {
		finish(resp.Status, shortErr(writeErr.Error()), up, down)
		return
	}
	finish(resp.Status, "", up, down)
}

func (p *Proxy) handleConnect(w http.ResponseWriter, r *http.Request) {
	started := time.Now()
	addr := r.Host
	if addr == "" {
		addr = r.URL.Host
	}
	if _, _, err := net.SplitHostPort(addr); err != nil {
		if strings.Count(addr, ":") >= 2 {
			addr = "[" + addr + "]:443"
		} else {
			addr = net.JoinHostPort(addr, "443")
		}
	}
	host, port := HostPort(addr)
	decision := p.cfg.Decide(host, port, "")
	if decision.Action == "proxy" && p.cfg.UpstreamURL() == "" {
		decision = Decision{Action: "direct", Rule: "no-upstream"}
	}

	hj, ok := w.(http.Hijacker)
	if !ok {
		http.Error(w, "hijack unsupported", http.StatusInternalServerError)
		return
	}
	client, _, err := hj.Hijack()
	if err != nil {
		return
	}
	defer client.Close()

	rec := Record{
		Time: started.Format("15:04:05.000"), Action: decision.Action, Rule: decision.Rule,
		Host: host, Port: port, Method: "CONNECT", Scheme: "https", Mode: "tunnel",
	}
	finish := func(status, errStr, mode string, up, down int64) {
		rec.Status, rec.Error, rec.Mode = status, errStr, mode
		rec.BytesUp, rec.BytesDown = up, down
		rec.Duration = time.Since(started).Milliseconds()
		p.store.Add(rec)
	}

	if decision.Action == "block" {
		_, _ = io.WriteString(client, "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
		finish("403", "", "tunnel", 0, 0)
		return
	}

	if p.shouldMITM(decision, host, port) {
		p.handleMITM(client, host, port, decision, started)
		return
	}

	viaProxy := decision.Action == "proxy"
	p.mu.RLock()
	dialer := p.dialer
	p.mu.RUnlock()
	upstream, err := dialer.Dial(context.Background(), "tcp", addr, viaProxy)
	if err != nil {
		_, _ = fmt.Fprint(client, "HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
		finish("502", shortErr(err.Error()), "tunnel", 0, 0)
		return
	}
	defer upstream.Close()
	if _, err := io.WriteString(client, "HTTP/1.1 200 Connection Established\r\n\r\n"); err != nil {
		finish("", shortErr(err.Error()), "tunnel", 0, 0)
		return
	}

	var bytesUp, bytesDown int64
	done := make(chan struct{}, 2)
	go func() {
		_, _ = io.Copy(&countWriter{w: upstream, n: &bytesUp}, client)
		done <- struct{}{}
	}()
	go func() {
		_, _ = io.Copy(&countWriter{w: client, n: &bytesDown}, upstream)
		done <- struct{}{}
	}()
	<-done
	upstream.Close()
	client.Close()
	<-done
	finish("200", "", "tunnel", bytesUp, bytesDown)
}

// Auto mode only terminates TLS when a path-scoped rule needs URL visibility;
// otherwise traffic stays as a raw tunnel and downloads are never inspected.
func (p *Proxy) shouldMITM(d Decision, host string, port int) bool {
	if d.Action != "proxy" {
		return false
	}
	switch p.cfg.GetMode() {
	case "mitm":
		return true
	case "tunnel":
		return false
	default:
		for _, r := range p.cfg.GetRules() {
			if len(r.Paths) > 0 && hostMatchesAny(r.Hosts, host) {
				return true
			}
		}
		return false
	}
}

func (p *Proxy) Start() error {
	p.server = &http.Server{
		Addr:              p.cfg.Listen,
		Handler:           p,
		ReadHeaderTimeout: 30 * time.Second,
		IdleTimeout:       2 * time.Minute,
		ErrorLog:          nil,
	}
	ln, err := net.Listen("tcp", p.cfg.Listen)
	if err != nil {
		return fmt.Errorf("listen %s: %w", p.cfg.Listen, err)
	}
	go func() {
		if err := p.server.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) {
			fmt.Fprintf(os.Stderr, "proxy server error: %v\n", err)
		}
	}()
	return p.startControl()
}

func (p *Proxy) Shutdown(ctx context.Context) {
	// 热点接管要先撤：它挂着 WinDivert 句柄和监听端口。系统热点本身不管，
	// 关掉程序不该把用户的设备踢下线。
	if p.hotspot != nil {
		_ = p.hotspot.Detach()
	}
	if p.control != nil {
		_ = p.control.Shutdown(ctx)
	}
	if p.server != nil {
		_ = p.server.Shutdown(ctx)
	}
	p.mu.RLock()
	defer p.mu.RUnlock()
	if p.trProxy != nil {
		p.trProxy.CloseIdleConnections()
	}
	if p.trDirect != nil {
		p.trDirect.CloseIdleConnections()
	}
}
