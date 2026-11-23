package core

import (
	"encoding/binary"
	"net"
	"testing"
)

// buildTCPPacket 造一个 IPv4/TCP 包，校验和按标准算法填入。
func buildTCPPacket(src, dst string, sport, dport uint16, syn bool) []byte {
	payload := []byte("hello")
	tcp := make([]byte, 20+len(payload))
	binary.BigEndian.PutUint16(tcp[0:2], sport)
	binary.BigEndian.PutUint16(tcp[2:4], dport)
	binary.BigEndian.PutUint32(tcp[4:8], 1000)
	tcp[12] = 5 << 4 // data offset
	if syn {
		tcp[13] = 0x02
	}
	binary.BigEndian.PutUint16(tcp[14:16], 64240)
	copy(tcp[20:], payload)

	ip := make([]byte, 20)
	ip[0] = 0x45
	binary.BigEndian.PutUint16(ip[2:4], uint16(20+len(tcp)))
	binary.BigEndian.PutUint16(ip[4:6], 1234)
	ip[8] = 64
	ip[9] = ipProtoTCP
	copy(ip[12:16], net.ParseIP(src).To4())
	copy(ip[16:20], net.ParseIP(dst).To4())

	pkt := append(ip, tcp...)
	p, err := parseIPv4TCP(pkt)
	if err != nil {
		panic(err)
	}
	p.checksums() // 填入正确的 IP / TCP 校验和
	return pkt
}

func TestParseIPv4TCP(t *testing.T) {
	pkt := buildTCPPacket("192.168.137.20", "1.2.3.4", 51000, 443, true)
	p, err := parseIPv4TCP(pkt)
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if got := p.SrcIP().String(); got != "192.168.137.20" {
		t.Errorf("src = %s", got)
	}
	if got := p.DstIP().String(); got != "1.2.3.4" {
		t.Errorf("dst = %s", got)
	}
	if p.SrcPort() != 51000 || p.DstPort() != 443 {
		t.Errorf("ports = %d -> %d", p.SrcPort(), p.DstPort())
	}
	if !p.IsSYN() {
		t.Error("SYN not detected")
	}
}

// 改完地址后校验和必须仍然有效，否则对端会静默丢弃——现场表现就是"热点能连上但打不开网页"。
func TestRewriteKeepsChecksumsValid(t *testing.T) {
	pkt := buildTCPPacket("192.168.137.20", "1.2.3.4", 51000, 443, true)
	p, err := parseIPv4TCP(pkt)
	if err != nil {
		t.Fatal(err)
	}
	p.SetDst(net.ParseIP("192.168.137.1"), 18899)
	if p.DstIP().String() != "192.168.137.1" || p.DstPort() != 18899 {
		t.Errorf("rewrite failed: %s:%d", p.DstIP(), p.DstPort())
	}
	if sum := onesComplementSum(p.buf[:p.ihl]); sum != 0xffff {
		t.Errorf("ip checksum invalid: %#x", sum)
	}
	if !tcpChecksumValid(p) {
		t.Error("tcp checksum invalid after rewrite")
	}
}

func TestRewriteSourceBack(t *testing.T) {
	pkt := buildTCPPacket("192.168.137.1", "192.168.137.20", 18899, 51000, false)
	p, err := parseIPv4TCP(pkt)
	if err != nil {
		t.Fatal(err)
	}
	p.SetSrc(net.ParseIP("1.2.3.4"), 443)
	if got := p.SrcIP().String(); got != "1.2.3.4" {
		t.Errorf("src = %s", got)
	}
	if p.SrcPort() != 443 {
		t.Errorf("sport = %d", p.SrcPort())
	}
	if !tcpChecksumValid(p) || onesComplementSum(p.buf[:p.ihl]) != 0xffff {
		t.Error("checksum broken after rewriting source")
	}
}

func TestRejectFragmentsAndNonTCP(t *testing.T) {
	pkt := buildTCPPacket("10.0.0.1", "8.8.8.8", 1234, 80, true)

	frag := append([]byte(nil), pkt...)
	binary.BigEndian.PutUint16(frag[6:8], 0x2000) // MF
	if _, err := parseIPv4TCP(frag); err != errFragment {
		t.Errorf("fragment not rejected: %v", err)
	}

	udp := append([]byte(nil), pkt...)
	udp[9] = 17
	if _, err := parseIPv4TCP(udp); err != errNotIPv4TCP {
		t.Errorf("non-tcp not rejected: %v", err)
	}

	if _, err := parseIPv4TCP([]byte{0x45}); err != errShortPacket {
		t.Errorf("short packet not rejected: %v", err)
	}
}

func tcpChecksumValid(p *ipv4TCP) bool {
	t := p.tcp()
	var pseudo [12]byte
	copy(pseudo[0:4], p.buf[12:16])
	copy(pseudo[4:8], p.buf[16:20])
	pseudo[8] = 0
	pseudo[9] = ipProtoTCP
	binary.BigEndian.PutUint16(pseudo[10:12], uint16(len(t)))
	sum := onesComplementSum(pseudo[:]) + onesComplementSum(t)
	for sum>>16 != 0 {
		sum = (sum & 0xffff) + (sum >> 16)
	}
	return uint16(sum) == 0xffff
}
