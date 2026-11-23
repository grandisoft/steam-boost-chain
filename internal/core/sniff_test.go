package core

import (
	"bytes"
	"encoding/binary"
	"testing"
)

// buildClientHello 拼一个最小可用的 TLS ClientHello，只带 SNI 与可选 ALPN。
func buildClientHello(sni string, alpn ...string) []byte {
	var exts []byte
	if sni != "" {
		name := []byte(sni)
		var sn []byte
		sn = append(sn, 0, byte(len(name)>>8), byte(len(name))) // name_type=0 + length
		sn = append(sn, name...)
		ext := make([]byte, 4, 4+2+len(sn))
		binary.BigEndian.PutUint16(ext[0:2], 0x0000) // server_name
		binary.BigEndian.PutUint16(ext[2:4], uint16(2+len(sn)))
		ext = append(ext, byte((2+len(sn))>>8), byte(2+len(sn)))
		ext = append(ext, sn...)
		exts = append(exts, ext...)
	}
	if len(alpn) > 0 {
		var list []byte
		for _, p := range alpn {
			list = append(list, byte(len(p)))
			list = append(list, p...)
		}
		bodyLen := 2 + len(list)
		ext := []byte{0x00, 0x10, byte(bodyLen >> 8), byte(bodyLen), byte(len(list) >> 8), byte(len(list))}
		ext = append(ext, list...)
		exts = append(exts, ext...)
	}

	var hs []byte
	hs = append(hs, 0x03, 0x03)          // client_version TLS1.2
	hs = append(hs, make([]byte, 32)...) // random
	hs = append(hs, 0x00)                // session_id len
	hs = append(hs, 0x00, 0x02, 0x13, 0x01)
	hs = append(hs, 0x01, 0x00) // compression
	// 真实 ClientHello 总会写扩展长度字段，哪怕内容是 0 字节。
	hs = append(hs, byte(len(exts)>>8), byte(len(exts)))
	hs = append(hs, exts...)

	body := make([]byte, 4)
	body[0] = 0x01 // ClientHello
	hlen := len(hs)
	body[1], body[2], body[3] = byte(hlen>>16), byte(hlen>>8), byte(hlen)
	body = append(body, hs...)

	rec := make([]byte, 5)
	rec[0], rec[1], rec[2] = 0x16, 0x03, 0x01
	binary.BigEndian.PutUint16(rec[3:5], uint16(len(body)))
	return append(rec, body...)
}

func TestSniffTLS(t *testing.T) {
	got := Sniff(buildClientHello("Store.SteamPowered.com", "h2", "http/1.1"))
	if got.Proto != "tls" {
		t.Fatalf("proto = %q", got.Proto)
	}
	if got.Host != "store.steampowered.com" {
		t.Errorf("host = %q, want normalized lowercase", got.Host)
	}
	if len(got.ALPN) != 2 || got.ALPN[0] != "h2" {
		t.Errorf("alpn = %v", got.ALPN)
	}
}

func TestSniffTLSWithoutSNI(t *testing.T) {
	got := Sniff(buildClientHello(""))
	if got.Proto != "tls" || got.Host != "" {
		t.Errorf("got %+v, want tls with empty host", got)
	}
}

func TestSniffHTTP(t *testing.T) {
	req := []byte("GET /v1/catalog HTTP/1.1\r\nHost: api.steampowered.com:443\r\nUser-Agent: x\r\n\r\n")
	got := Sniff(req)
	if got.Proto != "http" {
		t.Fatalf("proto = %q", got.Proto)
	}
	if got.Host != "api.steampowered.com" {
		t.Errorf("host = %q, want port stripped", got.Host)
	}
}

func TestSniffUnknown(t *testing.T) {
	if got := Sniff([]byte{0x01, 0x02, 0x03, 0x04, 0x05}); got.Proto != "" || got.Host != "" {
		t.Errorf("got %+v, want empty", got)
	}
}

// 热点上跑的是别人的流量，畸形包不能让核心崩掉。
func TestSniffTruncatedDoesNotPanic(t *testing.T) {
	full := buildClientHello("example.com")
	for i := 0; i < len(full); i++ {
		_ = Sniff(full[:i])
	}
	// 记录层声明长度远大于实际内容
	bad := []byte{0x16, 0x03, 0x01, 0x7f, 0xff, 0x01, 0xff, 0xff, 0xff}
	_ = Sniff(bad)
}

func TestSniffHTTPHostCaseInsensitive(t *testing.T) {
	req := []byte("POST /x HTTP/1.1\r\nhost: SteamCommunity.com\r\n\r\n")
	if got := Sniff(req); got.Host != "steamcommunity.com" {
		t.Errorf("host = %q", got.Host)
	}
	if !bytes.HasPrefix(req, []byte("POST")) {
		t.Fatal("fixture changed")
	}
}
