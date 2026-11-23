package core

import (
	"bytes"
	"encoding/binary"
	"strings"
)

// 热点透明转发拿到的只有 IP 和端口，规则引擎却按域名匹配。这里从连接开头的
// 字节里把域名捞回来：HTTPS 看 TLS ClientHello 的 SNI，HTTP 看 Host 头。
// 两者都不命中（比如游戏自有协议、裸 TCP）就返回空域名，由调用方按 IP 决策。

// Sniffed 是一次协议嗅探的结果。
type Sniffed struct {
	Host  string // 域名；空表示没认出来
	Proto string // tls | http | ""（未知）
	ALPN  []string
}

// Sniff 识别连接开头的字节。b 至少要有 5 字节；不够就返回空结果，调用方
// 应当再多读一点。不会因为畸形数据 panic——热点上跑的是别人的流量。
func Sniff(b []byte) Sniffed {
	if len(b) >= 5 && b[0] == 0x16 && b[1] == 0x03 {
		return sniffTLS(b)
	}
	if looksLikeHTTP(b) {
		return sniffHTTP(b)
	}
	return Sniffed{}
}

// looksLikeHTTP 粗判明文 HTTP：方法名 + 空格。
func looksLikeHTTP(b []byte) bool {
	if len(b) < 4 {
		return false
	}
	head := b
	if i := bytes.IndexByte(head, ' '); i > 0 && i <= 8 {
		head = head[:i]
	} else {
		return false
	}
	for _, m := range [][]byte{
		[]byte("GET"), []byte("POST"), []byte("HEAD"), []byte("PUT"),
		[]byte("DELETE"), []byte("OPTIONS"), []byte("PATCH"), []byte("CONNECT"),
	} {
		if bytes.Equal(head, m) {
			return true
		}
	}
	return false
}

func sniffHTTP(b []byte) Sniffed {
	// Host 头大小写不敏感，但规范写法就是 Host；这里两种都找一遍。
	lower := bytes.ToLower(b)
	idx := bytes.Index(lower, []byte("\r\nhost:"))
	start := 0
	if idx >= 0 {
		start = idx + len("\r\nhost:")
	} else if bytes.HasPrefix(lower, []byte("host:")) {
		start = len("host:")
	} else {
		return Sniffed{Proto: "http"}
	}
	if idx < 0 {
		// 首行就是 Host:（极少见），跳过到行尾
	}
	end := bytes.IndexAny(b[start:], "\r\n")
	if end < 0 {
		end = len(b) - start
	}
	host := strings.TrimSpace(string(b[start : start+end]))
	host = strings.TrimSuffix(host, ":")
	return Sniffed{Host: normalizeHost(host), Proto: "http"}
}

// sniffTLS 解析 TLS 记录层里的握手：只认 ClientHello。
func sniffTLS(b []byte) Sniffed {
	// record: type(1) version(2) length(2) payload
	if len(b) < 5 {
		return Sniffed{}
	}
	recLen := int(binary.BigEndian.Uint16(b[3:5]))
	payload := b[5:]
	if recLen < len(payload) {
		payload = payload[:recLen]
	}
	// handshake: type(1)=0x01 length(3)
	if len(payload) < 4 || payload[0] != 0x01 {
		return Sniffed{}
	}
	hsLen := int(payload[1])<<16 | int(payload[2])<<8 | int(payload[3])
	hs := payload[4:]
	if hsLen < len(hs) {
		hs = hs[:hsLen]
	}

	// client_version(2) random(32)
	if len(hs) < 34 {
		return Sniffed{}
	}
	p := 34
	// session_id
	if len(hs) < p+1 {
		return Sniffed{}
	}
	sidLen := int(hs[p])
	p++
	if len(hs) < p+sidLen+2 {
		return Sniffed{}
	}
	p += sidLen
	// cipher_suites
	csLen := int(binary.BigEndian.Uint16(hs[p : p+2]))
	p += 2
	if len(hs) < p+csLen+1 {
		return Sniffed{}
	}
	p += csLen
	// compression_methods
	cmLen := int(hs[p])
	p++
	if len(hs) < p+cmLen {
		return Sniffed{}
	}
	p += cmLen
	if len(hs) < p+2 {
		// 没有扩展段：TLS 1.0 / 1.1 的老客户端，不可能是 SNI，但仍是 TLS。
		return Sniffed{Proto: "tls"}
	}
	extLen := int(binary.BigEndian.Uint16(hs[p : p+2]))
	p += 2
	ext := hs[p:]
	if extLen < len(ext) {
		ext = ext[:extLen]
	}

	out := Sniffed{Proto: "tls"}
	for len(ext) >= 4 {
		typ := binary.BigEndian.Uint16(ext[0:2])
		l := int(binary.BigEndian.Uint16(ext[2:4]))
		ext = ext[4:]
		if l > len(ext) {
			break
		}
		data := ext[:l]
		ext = ext[l:]
		switch typ {
		case 0x0000: // server_name
			if h := parseServerName(data); h != "" {
				out.Host = h
			}
		case 0x0010: // ALPN
			out.ALPN = parseALPN(data)
		}
	}
	return out
}

func parseServerName(data []byte) string {
	// list_len(2) + [ name_type(1) name_len(2) name ]
	if len(data) < 2 {
		return ""
	}
	listLen := int(binary.BigEndian.Uint16(data[0:2]))
	rest := data[2:]
	if listLen < len(rest) {
		rest = rest[:listLen]
	}
	for len(rest) >= 3 {
		typ := rest[0]
		l := int(binary.BigEndian.Uint16(rest[1:3]))
		rest = rest[3:]
		if l > len(rest) {
			return ""
		}
		name := rest[:l]
		rest = rest[l:]
		if typ == 0 {
			return normalizeHost(string(name))
		}
	}
	return ""
}

func parseALPN(data []byte) []string {
	if len(data) < 2 {
		return nil
	}
	listLen := int(binary.BigEndian.Uint16(data[0:2]))
	rest := data[2:]
	if listLen < len(rest) {
		rest = rest[:listLen]
	}
	var out []string
	for len(rest) >= 1 {
		l := int(rest[0])
		rest = rest[1:]
		if l > len(rest) || l == 0 {
			break
		}
		out = append(out, string(rest[:l]))
		rest = rest[l:]
	}
	return out
}
