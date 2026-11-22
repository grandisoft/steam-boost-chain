package core

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/base64"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// Dialer routes TCP connections through the configured upstream proxy or
// directly, according to the caller's decision.
type Dialer struct {
	cfg *Config
}

func NewDialer(cfg *Config) *Dialer { return &Dialer{cfg: cfg} }

const (
	// raceDialMax 是一次拨号最多同时尝试的地址数。
	raceDialMax = 4
	// raceDialTimeout 是单个地址的建连超时。
	raceDialTimeout = 8 * time.Second
)

// raceDial 对域名解析出的多个地址并发建连，取最先成功的那个。
//
// 游戏厂商的 CDN 域名经常同时返回国内与海外节点（例如 aki-config-huoshan
// 同时给出 156.227.x 与 71.18.1.x）。net.Dialer 对同一地址族的多个 IP 是
// 串行尝试的，一旦先撞上远端的那个，客户端就要干等好几秒——它等不到响应
// 就换下一个域名，于是整体表现为"卡在更新检测"。并发建连把这段等待压到
// 最快的那个节点上。
func raceDial(ctx context.Context, network, addr string) (net.Conn, error) {
	host, port, err := net.SplitHostPort(addr)
	if err != nil || net.ParseIP(host) != nil {
		nd := &net.Dialer{Timeout: raceDialTimeout, KeepAlive: 30 * time.Second}
		return nd.DialContext(ctx, network, addr)
	}
	ips, err := net.DefaultResolver.LookupIPAddr(ctx, host)
	if err != nil || len(ips) < 2 {
		nd := &net.Dialer{Timeout: raceDialTimeout, KeepAlive: 30 * time.Second}
		return nd.DialContext(ctx, network, addr)
	}

	ctx, cancel := context.WithCancel(ctx)
	defer cancel()

	n := len(ips)
	if n > raceDialMax {
		n = raceDialMax
	}
	type result struct {
		conn net.Conn
		err  error
	}
	ch := make(chan result, n)
	for _, ipa := range ips[:n] {
		go func(ip string) {
			nd := &net.Dialer{Timeout: raceDialTimeout, KeepAlive: 30 * time.Second}
			conn, err := nd.DialContext(ctx, network, net.JoinHostPort(ip, port))
			ch <- result{conn: conn, err: err}
		}(ipa.IP.String())
	}

	var lastErr error
	for i := 0; i < n; i++ {
		r := <-ch
		if r.err == nil {
			return r.conn, nil
		}
		lastErr = r.err
	}
	if lastErr == nil {
		lastErr = fmt.Errorf("no usable address for %s", host)
	}
	return nil, lastErr
}

// Dial connects to addr. When viaProxy is true the configured upstream is used.
func (d *Dialer) Dial(ctx context.Context, network, addr string, viaProxy bool) (net.Conn, error) {
	raw := d.cfg.UpstreamURL()
	if !viaProxy || raw == "" {
		return raceDial(ctx, network, addr)
	}
	u, err := url.Parse(raw)
	if err != nil {
		return nil, err
	}
	switch strings.ToLower(u.Scheme) {
	case "http", "https":
		return d.dialHTTPProxy(ctx, u, addr)
	case "socks5", "socks5h":
		return d.dialSOCKS5(ctx, u, addr)
	default:
		return nil, fmt.Errorf("unsupported upstream scheme %q", u.Scheme)
	}
}

func (d *Dialer) dialHTTPProxy(ctx context.Context, u *url.URL, addr string) (net.Conn, error) {
	proxyAddr := u.Host
	if !strings.Contains(proxyAddr, ":") {
		port := "80"
		if strings.EqualFold(u.Scheme, "https") {
			port = "443"
		}
		proxyAddr = net.JoinHostPort(proxyAddr, port)
	}
	nd := &net.Dialer{Timeout: 20 * time.Second}
	conn, err := nd.DialContext(ctx, "tcp", proxyAddr)
	if err != nil {
		return nil, fmt.Errorf("dial upstream %s: %w", proxyAddr, err)
	}
	if strings.EqualFold(u.Scheme, "https") {
		tconn := tls.Client(conn, &tls.Config{ServerName: u.Hostname()})
		if err := tconn.HandshakeContext(ctx); err != nil {
			conn.Close()
			return nil, fmt.Errorf("TLS to upstream: %w", err)
		}
		conn = tconn
	}

	var sb strings.Builder
	fmt.Fprintf(&sb, "CONNECT %s HTTP/1.1\r\nHost: %s\r\n", addr, addr)
	if u.User != nil {
		pass, _ := u.User.Password()
		cred := u.User.Username() + ":" + pass
		fmt.Fprintf(&sb, "Proxy-Authorization: Basic %s\r\n", base64.StdEncoding.EncodeToString([]byte(cred)))
	}
	sb.WriteString("Proxy-Connection: Keep-Alive\r\n\r\n")
	if _, err := io.WriteString(conn, sb.String()); err != nil {
		conn.Close()
		return nil, err
	}

	br := bufio.NewReader(conn)
	resp, err := http.ReadResponse(br, &http.Request{Method: "CONNECT"})
	if err != nil {
		conn.Close()
		return nil, fmt.Errorf("upstream CONNECT response: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		conn.Close()
		return nil, fmt.Errorf("upstream CONNECT rejected: %s", resp.Status)
	}
	return conn, nil
}

func (d *Dialer) dialSOCKS5(ctx context.Context, u *url.URL, addr string) (net.Conn, error) {
	proxyAddr := u.Host
	if !strings.Contains(proxyAddr, ":") {
		proxyAddr = net.JoinHostPort(proxyAddr, "1080")
	}
	nd := &net.Dialer{Timeout: 20 * time.Second}
	conn, err := nd.DialContext(ctx, "tcp", proxyAddr)
	if err != nil {
		return nil, fmt.Errorf("dial socks5 %s: %w", proxyAddr, err)
	}
	deadline, _ := ctx.Deadline()
	if deadline.IsZero() {
		deadline = time.Now().Add(20 * time.Second)
	}
	_ = conn.SetDeadline(deadline)
	defer conn.SetDeadline(time.Time{})

	// Greeting with optional username/password auth.
	var user, pass string
	if u.User != nil {
		user = u.User.Username()
		pass, _ = u.User.Password()
	}
	greeting := []byte{5, 1, 0}
	if user != "" {
		greeting[1] = 2
		greeting = append(greeting, 0)
	}
	if _, err := conn.Write(greeting); err != nil {
		conn.Close()
		return nil, err
	}
	reply := make([]byte, 2)
	if _, err := io.ReadFull(conn, reply); err != nil {
		conn.Close()
		return nil, err
	}
	if reply[1] == 0x02 && user != "" {
		auth := []byte{1, byte(len(user))}
		auth = append(auth, []byte(user)...)
		auth = append(auth, byte(len(pass)))
		auth = append(auth, []byte(pass)...)
		if _, err := conn.Write(auth); err != nil {
			conn.Close()
			return nil, err
		}
		ar := make([]byte, 2)
		if _, err := io.ReadFull(conn, ar); err != nil || ar[1] != 0 {
			conn.Close()
			return nil, fmt.Errorf("socks5 auth failed")
		}
	} else if reply[1] != 0 {
		conn.Close()
		return nil, fmt.Errorf("socks5 method rejected: 0x%02x", reply[1])
	}

	host, portStr, err := net.SplitHostPort(addr)
	if err != nil {
		conn.Close()
		return nil, err
	}
	port := 0
	for _, c := range portStr {
		port = port*10 + int(c-'0')
	}
	req := []byte{5, 1, 0}
	if ip := net.ParseIP(host); ip != nil && ip.To4() != nil {
		req = append(req, 1)
		req = append(req, ip.To4()...)
	} else if ip := net.ParseIP(host); ip != nil {
		req = append(req, 4)
		req = append(req, ip.To16()...)
	} else {
		if len(host) > 255 {
			conn.Close()
			return nil, fmt.Errorf("hostname too long")
		}
		req = append(req, 3, byte(len(host)))
		req = append(req, []byte(host)...)
	}
	req = append(req, byte(port>>8), byte(port))
	if _, err := conn.Write(req); err != nil {
		conn.Close()
		return nil, err
	}
	head := make([]byte, 4)
	if _, err := io.ReadFull(conn, head); err != nil {
		conn.Close()
		return nil, err
	}
	if head[1] != 0 {
		conn.Close()
		return nil, fmt.Errorf("socks5 connect failed: 0x%02x", head[1])
	}
	switch head[3] {
	case 1:
		io.ReadFull(conn, make([]byte, 4))
	case 4:
		io.ReadFull(conn, make([]byte, 16))
	case 3:
		ln := make([]byte, 1)
		io.ReadFull(conn, ln)
		io.ReadFull(conn, make([]byte, int(ln[0])))
	}
	io.ReadFull(conn, make([]byte, 2))
	return conn, nil
}
