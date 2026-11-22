package core

import (
	"net"
	"strconv"
	"strings"
)

// Decision is the result of applying the rule engine to one request.
type Decision struct {
	Action string // proxy | direct | block
	Rule   string
}

// Decide picks the first matching rule. Path is empty for raw CONNECT tunnels
// (HTTPS paths are only visible in MITM mode), so path-scoped rules are
// skipped when the path is unknown.
func (c *Config) Decide(host string, port int, path string) Decision {
	h := normalizeHost(host)

	if ip := net.ParseIP(h); ip != nil {
		if ip.IsLoopback() || ip.IsPrivate() || ip.IsLinkLocalUnicast() || ip.IsUnspecified() {
			return Decision{Action: "direct", Rule: "private-ip"}
		}
	}
	if h == "steamloopback.host" || strings.HasSuffix(h, ".localhost") || strings.HasSuffix(h, ".local") {
		return Decision{Action: "direct", Rule: "local-name"}
	}

	for _, r := range c.GetRules() {
		if !hostMatchesAny(r.Hosts, h) {
			continue
		}
		if len(r.Ports) > 0 && !containsInt(r.Ports, port) {
			continue
		}
		if len(r.Paths) > 0 {
			if path == "" {
				continue
			}
			matched := false
			for _, p := range r.Paths {
				if p == "*" || strings.HasPrefix(path, p) {
					matched = true
					break
				}
			}
			if !matched {
				continue
			}
		}
		return Decision{Action: r.Action, Rule: r.Name}
	}
	// Game accelerator: every request a game client makes before the login
	// succeeds is proxied while the game is switched on, while the patch CDN is
	// pinned to DIRECT. User rules above always win, and everything else keeps
	// the configured default (DIRECT by default).
	if d, ok := c.gameDecision(h); ok {
		return d
	}
	return Decision{Action: c.GetDefaultAction(), Rule: "default"}
}

func normalizeHost(h string) string {
	h = strings.ToLower(strings.TrimSpace(h))
	h = strings.TrimSuffix(h, ".")
	if len(h) > 2 && h[0] == '[' && h[len(h)-1] == ']' {
		h = h[1 : len(h)-1]
	}
	if i := strings.LastIndex(h, ":"); i >= 0 && strings.Count(h, ":") == 1 {
		h = h[:i] // strip port from host:port (IPv6 already unbracketed)
	}
	return h
}

func hostMatchesAny(patterns []string, host string) bool {
	for _, p := range patterns {
		if hostMatch(p, host) {
			return true
		}
	}
	return false
}

func hostMatch(pattern, host string) bool {
	p := strings.ToLower(strings.TrimSpace(strings.TrimSuffix(pattern, ".")))
	h := strings.ToLower(host)
	if p == "" || p == "*" {
		return true
	}
	// 纯后缀通配：*.example.com 匹配 example.com 本身与全部子域。
	if strings.HasPrefix(p, "*.") && !strings.Contains(p[2:], "*") {
		base := p[2:]
		return h == base || strings.HasSuffix(h, "."+base)
	}
	if !strings.Contains(p, "*") {
		return p == h
	}
	// 中间通配：aki-config-*.aki-game.net、cdn-*.hw-mc.aki-game2.net。
	// 这类域名是按 CDN 前缀+区域拼接出来的，逐个枚举既冗长又容易漏。
	return globMatch(p, h)
}

// globMatch 让 * 匹配一段非空字符。
//
// 域名通配里不存在"空段"的合法写法（aki-config-.aki-game.net 不是域名），
// 所以 * 至少吃掉一个字符，避免把拼接缺段的畸形主机名也算命中。
func globMatch(pattern, s string) bool {
	dp := make([][]bool, len(pattern)+1)
	for i := range dp {
		dp[i] = make([]bool, len(s)+1)
	}
	dp[0][0] = true
	for i := 1; i <= len(pattern); i++ {
		for j := 1; j <= len(s); j++ {
			switch pattern[i-1] {
			case '*':
				for k := 1; k <= j; k++ {
					if dp[i-1][j-k] {
						dp[i][j] = true
						break
					}
				}
			default:
				if pattern[i-1] == s[j-1] && dp[i-1][j-1] {
					dp[i][j] = true
				}
			}
		}
	}
	return dp[len(pattern)][len(s)]
}

func containsInt(list []int, v int) bool {
	for _, x := range list {
		if x == v {
			return true
		}
	}
	return false
}

// HostPort splits host:port safely for both IPv4 and IPv6.
func HostPort(addr string) (string, int) {
	host, portStr, err := net.SplitHostPort(addr)
	if err != nil {
		return normalizeHost(addr), 0
	}
	p, _ := strconv.Atoi(portStr)
	return normalizeHost(host), p
}
