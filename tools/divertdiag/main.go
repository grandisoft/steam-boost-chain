//go:build windows

// divertdiag 是一个只读诊断工具：在指定网卡上打开 WinDivert 过滤器，
// 统计实际抓到的包，不改写、不重新注入。用来区分三种故障：
//   1. 一个包都没抓到 -> filter/ifIdx 不对，或客户端没产生流量
//   2. 抓到包但没有 SYN -> 方向位判断错了
//   3. 抓到 SYN -> 改写/重注入那一侧有问题
package main

import (
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"syscall"
	"time"
	"unsafe"
)

var out io.Writer = os.Stdout

type idxStat struct{ total, in, out, syn int64 }

func printf(format string, args ...any) {
	fmt.Fprintf(out, format, args...)
}

const (
	layerNetwork = 0
	flagOutbound = 1 << 17
	errNoData    = 995 // ERROR_NO_DATA：非阻塞 Recv 暂时没包
)

type windivertAddr struct {
	Timestamp int64
	Flags     uint32
	Reserved  uint32
	Data      [64]byte
}

func (a *windivertAddr) outbound() bool { return a.Flags&flagOutbound != 0 }
func (a *windivertAddr) ifIdx() uint32  { return *(*uint32)(unsafe.Pointer(&a.Data[0])) }

func describe(b []byte) string {
	if len(b) < 20 {
		return "short"
	}
	ihl := int(b[0]&0x0f) * 4
	if ihl < 20 || len(b) < ihl+20 || b[9] != 6 {
		return fmt.Sprintf("short/proto: proto=%d len=%d ihl=%d", b[9], len(b), ihl)
	}
	if b[9] == 17 && len(b) >= ihl+8 {
		u := b[ihl:]
		return fmt.Sprintf("UDP %s:%d -> %s:%d",
			net.IP(b[12:16]), binary.BigEndian.Uint16(u[0:2]),
			net.IP(b[16:20]), binary.BigEndian.Uint16(u[2:4]))
	}
	if b[9] != 6 {
		return fmt.Sprintf("proto=%d len=%d", b[9], len(b))
	}
	t := b[ihl:]
	flags := t[13]
	name := ""
	switch {
	case flags&0x02 != 0 && flags&0x10 == 0:
		name = "SYN"
	case flags&0x02 != 0 && flags&0x10 != 0:
		name = "SYN-ACK"
	case flags&0x04 != 0:
		name = "RST"
	case flags&0x01 != 0:
		name = "FIN"
	default:
		name = "ACK"
	}
	return fmt.Sprintf("%s:%d -> %s:%d %s",
		net.IP(b[12:16]), binary.BigEndian.Uint16(t[0:2]),
		net.IP(b[16:20]), binary.BigEndian.Uint16(t[2:4]), name)
}

func main() {
	// 提权启动时 ShellExecute 拿不到 stdout，第 4 个参数给一个日志文件。
	if len(os.Args) > 4 {
		if f, e := os.Create(os.Args[4]); e == nil {
			defer f.Close()
			os.Stdout = f
		}
	}
	if len(os.Args) < 4 {
		fmt.Println("用法: divertdiag <windivert目录> <ifIdx> <秒数>")
		return
	}
	dir := os.Args[1]
	filter := fmt.Sprintf("tcp and ip and (inbound or outbound) and ifIdx == %s", os.Args[2])
	seconds := 10
	fmt.Sscanf(os.Args[3], "%d", &seconds)
	if len(os.Args) > 5 && os.Args[5] != "" {
		filter = os.Args[5] // 诊断用：直接指定过滤器
	}

	dll := syscall.NewLazyDLL(filepath.Join(dir, "WinDivert.dll"))
	if err := dll.Load(); err != nil {
		fmt.Println("加载 DLL 失败:", err)
		return
	}
	open := dll.NewProc("WinDivertOpen")
	recv := dll.NewProc("WinDivertRecv")
	closeProc := dll.NewProc("WinDivertClose")
	cf, err := syscall.BytePtrFromString(filter)
	if err != nil {
		fmt.Println(err)
		return
	}
	// WINDIVERT_FLAG_NONBLOCKING：没包时立刻返回 ERROR_NO_DATA，
	// 否则 Recv 会一直阻塞，超时退出逻辑根本跑不到。
	h, _, callErr := open.Call(uintptr(unsafe.Pointer(cf)), layerNetwork, 2, 0)
	if h == 0 || h == ^uintptr(0) {
		fmt.Println("WinDivertOpen 失败:", callErr)
		return
	}
	defer closeProc.Call(h)
	fmt.Println("filter:", filter, "handle ok")

	buf := make([]byte, 65535)
	deadline := time.Now().Add(time.Duration(seconds) * time.Second)
	var total, in, out, syn int64
	byIdx := make(map[uint32]*idxStat)
	shown := 0
	for time.Now().Before(deadline) {
		var a windivertAddr
		var n uint32
		r, _, recverr := recv.Call(h,
			uintptr(unsafe.Pointer(&buf[0])), uintptr(len(buf)),
			uintptr(unsafe.Pointer(&n)), uintptr(unsafe.Pointer(&a)))
		if r == 0 {
			if recverr != syscall.Errno(errNoData) && recverr != syscall.Errno(122) {
				fmt.Println("recv 错误:", recverr)
			}
			time.Sleep(10 * time.Millisecond)
			continue
		}
		if n == 0 {
			continue
		}
		total++
		idx := a.ifIdx()
		st := byIdx[idx]
		if st == nil {
			st = &idxStat{}
			byIdx[idx] = st
		}
		st.total++
		if a.outbound() {
			out++
			st.out++
		} else {
			in++
			st.in++
		}
		pkt := buf[:n]
		d := describe(pkt)
		isSyn := false
		if len(pkt) >= 20 {
			ihl := int(pkt[0]&0x0f) * 4
			if ihl >= 20 && len(pkt) >= ihl+20 && pkt[ihl+13]&0x02 != 0 && pkt[ihl+13]&0x10 == 0 {
				syn++
				st.syn++
				isSyn = true
			}
		}
		// 热点网卡的包无论多少都打出来；其余接口只打前若干条。
		if isSyn || idx == 5 || shown < 12 {
			fmt.Printf("dir=%s ifIdx=%d %s\n", map[bool]string{true: "OUT", false: "IN"}[a.outbound()], idx, d)
			shown++
		}
	}
	fmt.Printf("RESULT total=%d inbound=%d outbound=%d syn=%d\n", total, in, out, syn)
	for i, st := range byIdx {
		fmt.Printf("IFACE ifIdx=%d total=%d in=%d out=%d syn=%d\n", i, st.total, st.in, st.out, st.syn)
	}
}
