package core

import (
	"bufio"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"fmt"
	"io"
	"math/big"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// CA signs per-host certificates for optional HTTPS inspection mode.
type CA struct {
	cert    *x509.Certificate
	key     *ecdsa.PrivateKey
	tlsCert tls.Certificate
	mu      sync.Mutex
	cache   map[string]tls.Certificate
}

func (p *Proxy) ca() (*CA, error) {
	p.caOnce.Do(func() {
		p.caValue, p.caErr = loadOrCreateCA(p.cfg)
	})
	return p.caValue, p.caErr
}

func loadOrCreateCA(cfg *Config) (*CA, error) {
	dir := filepath.Join(cfg.BaseDir, "certs")
	certPath := filepath.Join(dir, "steam-boost-chain-ca.crt")
	keyPath := filepath.Join(dir, "steam-boost-chain-ca.key")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	if certPEM, err := os.ReadFile(certPath); err == nil {
		keyPEM, kerr := os.ReadFile(keyPath)
		if kerr == nil {
			block, _ := pem.Decode(keyPEM)
			if block == nil {
				return nil, fmt.Errorf("invalid CA key")
			}
			key, err := x509.ParseECPrivateKey(block.Bytes)
			if err != nil {
				return nil, err
			}
			certBlock, _ := pem.Decode(certPEM)
			if certBlock == nil {
				return nil, fmt.Errorf("invalid CA certificate")
			}
			cert, err := x509.ParseCertificate(certBlock.Bytes)
			if err != nil {
				return nil, err
			}
			return newCA(cert, key), nil
		}
	}

	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	now := time.Now()
	tmpl := &x509.Certificate{
		SerialNumber:          big.NewInt(now.UnixNano()),
		Subject:               pkix.Name{CommonName: "Steam Boost Chain Local CA", Organization: []string{"Steam Boost Chain"}},
		NotBefore:             now.Add(-time.Hour),
		NotAfter:              now.AddDate(10, 0, 0),
		IsCA:                  true,
		BasicConstraintsValid: true,
		KeyUsage:              x509.KeyUsageCertSign | x509.KeyUsageCRLSign | x509.KeyUsageDigitalSignature,
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		return nil, err
	}
	cert, err := x509.ParseCertificate(der)
	if err != nil {
		return nil, err
	}
	keyDER, err := x509.MarshalECPrivateKey(key)
	if err != nil {
		return nil, err
	}
	if err := os.WriteFile(certPath, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), 0o644); err != nil {
		return nil, err
	}
	if err := os.WriteFile(keyPath, pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: keyDER}), 0o600); err != nil {
		return nil, err
	}
	return newCA(cert, key), nil
}

func newCA(cert *x509.Certificate, key *ecdsa.PrivateKey) *CA {
	return &CA{
		cert: cert,
		key:  key,
		tlsCert: tls.Certificate{
			Certificate: [][]byte{cert.Raw},
			PrivateKey:  key,
			Leaf:        cert,
		},
		cache: make(map[string]tls.Certificate),
	}
}

// CertPath is exposed so launchers can install the CA into the user trust store.
func CertPath(cfg *Config) string {
	return filepath.Join(cfg.BaseDir, "certs", "steam-boost-chain-ca.crt")
}

func (ca *CA) certFor(host string) (tls.Certificate, error) {
	ca.mu.Lock()
	defer ca.mu.Unlock()
	if c, ok := ca.cache[host]; ok {
		return c, nil
	}
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return tls.Certificate{}, err
	}
	now := time.Now()
	serial, _ := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 120))
	tmpl := &x509.Certificate{
		SerialNumber:          serial,
		Subject:               pkix.Name{CommonName: host},
		NotBefore:             now.Add(-time.Hour),
		NotAfter:              now.AddDate(2, 0, 0),
		KeyUsage:              x509.KeyUsageDigitalSignature | x509.KeyUsageKeyEncipherment,
		ExtKeyUsage:           []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		BasicConstraintsValid: true,
	}
	if ip := net.ParseIP(host); ip != nil {
		tmpl.IPAddresses = []net.IP{ip}
	} else {
		tmpl.DNSNames = []string{host}
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, ca.cert, &key.PublicKey, ca.key)
	if err != nil {
		return tls.Certificate{}, err
	}
	c := tls.Certificate{
		Certificate: [][]byte{der, ca.cert.Raw},
		PrivateKey:  key,
	}
	ca.cache[host] = c
	return c, nil
}

// handleMITM terminates TLS locally, logs the full URL, and forwards through
// the upstream proxy. Downloads are never sent here because their decision is
// DIRECT and those connections stay raw tunnels.
func (p *Proxy) handleMITM(client net.Conn, host string, port int, decision Decision, started time.Time) {
	ca, err := p.ca()
	if err != nil {
		client.Close()
		return
	}
	leaf, err := ca.certFor(host)
	if err != nil {
		client.Close()
		return
	}
	tlsConn := tls.Server(client, &tls.Config{
		Certificates: []tls.Certificate{leaf},
		NextProtos:   []string{"http/1.1"},
		MinVersion:   tls.VersionTLS12,
	})
	_ = tlsConn.SetDeadline(time.Now().Add(15 * time.Second))
	if err := tlsConn.Handshake(); err != nil {
		tlsConn.Close()
		return
	}
	_ = tlsConn.SetDeadline(time.Time{})

	br := bufio.NewReader(tlsConn)
	for {
		req, err := http.ReadRequest(br)
		if err != nil {
			break
		}
		reqStart := time.Now()
		path := req.URL.RequestURI()
		outReq := req.Clone(context.Background())
		outReq.RequestURI = ""
		outReq.URL.Scheme = "https"
		outReq.URL.Host = net.JoinHostPort(host, fmt.Sprintf("%d", port))
		outReq.Host = req.Host

		var up int64
		if outReq.Body != nil {
			outReq.Body = &countReader{r: outReq.Body, n: &up}
		}
		resp, err := p.transport().RoundTrip(outReq)
		if err != nil {
			p.store.Add(Record{
				Time: time.Now().Format("15:04:05.000"), Action: decision.Action, Rule: decision.Rule,
				Host: host, Port: port, Method: req.Method, Path: path, Scheme: "https",
				Mode: "mitm", Status: "502", Error: shortErr(err.Error()),
				Duration: time.Since(reqStart).Milliseconds(),
			})
			_, _ = fmt.Fprint(tlsConn, "HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
			break
		}
		var down int64
		cw := &countWriter{w: tlsConn, n: &down}
		writeErr := resp.Write(cw)
		body, _ := resp.Body.(interface{ Close() error })
		if body != nil {
			body.Close()
		}
		if writeErr != nil {
			break
		}
		p.store.Add(Record{
			Time: time.Now().Format("15:04:05.000"), Action: decision.Action, Rule: decision.Rule,
			Host: host, Port: port, Method: req.Method, Path: path, Scheme: "https",
			Mode: "mitm", Status: resp.Status, BytesUp: up, BytesDown: down,
			Duration: time.Since(reqStart).Milliseconds(),
		})
		if req.Close || resp.Close || !resp.ProtoAtLeast(1, 1) {
			break
		}
	}
	_ = started
	tlsConn.Close()
}

type countReader struct {
	r io.Reader
	n *int64
}

func (c *countReader) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	*c.n += int64(n)
	return n, err
}

func (c *countReader) Close() error {
	if rc, ok := c.r.(io.Closer); ok {
		return rc.Close()
	}
	return nil
}

type countWriter struct {
	w io.Writer
	n *int64
}

func (c *countWriter) Write(p []byte) (int, error) {
	n, err := c.w.Write(p)
	*c.n += int64(n)
	return n, err
}

func shortErr(s string) string {
	if len(s) > 120 {
		return s[:120]
	}
	return s
}
