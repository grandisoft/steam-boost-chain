package core

import (
	"encoding/binary"
	"errors"
	"net"
)

// 这里只做一件事：把 IPv4 + TCP 包拆开、改地址/端口、重算校验和。
// 热点 NAT 的全部转发逻辑都落在这一层，所以它被刻意写成纯字节操作——
// 不依赖驱动，可以在任何平台上跑单元测试。

const (
	ipProtoTCP = 6
	ipHdrMin   = 20
	tcpHdrMin  = 20
)

var (
	errShortPacket = errors.New("packet too short")
	errNotIPv4TCP  = errors.New("not an ipv4/tcp packet")
	errFragment    = errors.New("ip fragment")
)

// ipv4TCP 指向原始包内的一段 IPv4 报文（首部 + TCP 段），改写是原地进行的。
type ipv4TCP struct {
	buf      []byte
	ihl      int // IPv4 首部长度（含选项）
	totalLen int
}

// parseIPv4TCP 校验并定位各层。分片包直接拒绝：热点上真正跑的 TCP 基本不会
// 分片（MSS 会协商），而处理分片需要的重组逻辑比重写整个 NAT 还麻烦。
func parseIPv4TCP(buf []byte) (*ipv4TCP, error) {
	if len(buf) < ipHdrMin {
		return nil, errShortPacket
	}
	if buf[0]>>4 != 4 {
		return nil, errNotIPv4TCP
	}
	ihl := int(buf[0]&0x0f) * 4
	if ihl < ipHdrMin || len(buf) < ihl {
		return nil, errShortPacket
	}
	if buf[9] != ipProtoTCP {
		return nil, errNotIPv4TCP
	}
	total := int(binary.BigEndian.Uint16(buf[2:4]))
	if total < ihl+tcpHdrMin || total > len(buf) {
		return nil, errShortPacket
	}
	// flags/fragment offset：MF 位或非零片偏移都说明这是分片
	flagsFrag := binary.BigEndian.Uint16(buf[6:8])
	if flagsFrag&0x2000 != 0 || flagsFrag&0x1fff != 0 {
		return nil, errFragment
	}
	return &ipv4TCP{buf: buf[:total], ihl: ihl, totalLen: total}, nil
}

func (p *ipv4TCP) tcp() []byte { return p.buf[p.ihl:] }

func (p *ipv4TCP) SrcIP() net.IP   { return net.IP(p.buf[12:16]) }
func (p *ipv4TCP) DstIP() net.IP   { return net.IP(p.buf[16:20]) }
func (p *ipv4TCP) SrcPort() uint16 { return binary.BigEndian.Uint16(p.tcp()[0:2]) }
func (p *ipv4TCP) DstPort() uint16 { return binary.BigEndian.Uint16(p.tcp()[2:4]) }

// SYN && !ACK：新连接的第一个包。
func (p *ipv4TCP) IsSYN() bool {
	flags := p.tcp()[13]
	return flags&0x02 != 0 && flags&0x10 == 0
}

func (p *ipv4TCP) IsRST() bool { return p.tcp()[13]&0x04 != 0 }
func (p *ipv4TCP) IsFIN() bool { return p.tcp()[13]&0x01 != 0 }

// SetDst 改目标地址与端口（入站方向：把客户端发往真实服务器的包导向本机）。
func (p *ipv4TCP) SetDst(ip net.IP, port uint16) {
	copy(p.buf[16:20], ip.To4())
	binary.BigEndian.PutUint16(p.tcp()[2:4], port)
	p.checksums()
}

// SetSrc 改源地址与端口（出站方向：让回包看起来来自真实服务器）。
func (p *ipv4TCP) SetSrc(ip net.IP, port uint16) {
	copy(p.buf[12:16], ip.To4())
	binary.BigEndian.PutUint16(p.tcp()[0:2], port)
	p.checksums()
}

// checksums 重算 IP 头与 TCP 校验和。TCP 校验和依赖伪首部里的地址，
// 所以改地址必须连带重算，否则对端会直接丢掉这些包。
func (p *ipv4TCP) checksums() {
	// IP 头
	p.buf[10], p.buf[11] = 0, 0
	sum := onesComplementSum(p.buf[:p.ihl])
	binary.BigEndian.PutUint16(p.buf[10:12], ^uint16(sum))

	// TCP：先把校验和字段清零，再对伪首部 + TCP 段求和
	t := p.tcp()
	t[16], t[17] = 0, 0
	var pseudo [12]byte
	copy(pseudo[0:4], p.buf[12:16])
	copy(pseudo[4:8], p.buf[16:20])
	pseudo[8] = 0
	pseudo[9] = ipProtoTCP
	binary.BigEndian.PutUint16(pseudo[10:12], uint16(len(t)))
	sum = onesComplementSum(pseudo[:])
	sum += onesComplementSum(t)
	for sum>>16 != 0 {
		sum = (sum & 0xffff) + (sum >> 16)
	}
	binary.BigEndian.PutUint16(t[16:18], ^uint16(sum))
}

func onesComplementSum(b []byte) uint32 {
	var sum uint32
	for i := 0; i+1 < len(b); i += 2 {
		sum += uint32(binary.BigEndian.Uint16(b[i : i+2]))
	}
	if len(b)%2 == 1 {
		sum += uint32(b[len(b)-1]) << 8
	}
	for sum>>16 != 0 {
		sum = (sum & 0xffff) + (sum >> 16)
	}
	return sum
}
