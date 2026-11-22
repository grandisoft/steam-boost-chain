package core

import "testing"

func TestSteamTrafficRouting(t *testing.T) {
	cfg := DefaultConfig()
	cfg.normalize()

	cases := []struct {
		host   string
		port   int
		action string
		rule   string
	}{
		{"store.steampowered.com", 443, "proxy", "steam-web-ui"},
		{"help.steampowered.com", 443, "proxy", "steam-web-ui"},
		{"steamcommunity.com", 443, "proxy", "steam-web-ui"},
		{"cdn.akamai.steamstatic.com", 443, "proxy", "steam-web-ui"},
		{"login.steampowered.com", 443, "proxy", "steam-web-ui"},
		{"a.steamcontent.com", 443, "direct", "steam-downloads-direct"},
		{"cdn.steamserver.net", 443, "direct", "steam-downloads-direct"},
		{"bol.cs.steampowered.com", 443, "direct", "steam-downloads-direct"},
		{"media.steampowered.com", 443, "direct", "steam-downloads-direct"},
		{"steamloopback.host", 80, "direct", "local-name"},
		{"192.168.1.5", 443, "direct", "private-ip"},
		{"unknown.example.com", 443, "direct", "default"},
	}
	for _, c := range cases {
		got := cfg.Decide(c.host, c.port, "")
		if got.Action != c.action || got.Rule != c.rule {
			t.Errorf("%s: got %s/%s, want %s/%s", c.host, got.Action, got.Rule, c.action, c.rule)
		}
	}
}

func TestWildcardMatchesApex(t *testing.T) {
	if !hostMatch("*.steamstatic.com", "steamstatic.com") {
		t.Error("wildcard should match apex domain")
	}
	if !hostMatch("*.steamstatic.com", "cdn.steamstatic.com") {
		t.Error("wildcard should match subdomain")
	}
	if hostMatch("*.steamstatic.com", "notsteamstatic.com") {
		t.Error("wildcard must not match lookalike domain")
	}
}

func TestWildcardInTheMiddle(t *testing.T) {
	cases := []struct {
		pattern string
		host    string
		want    bool
	}{
		{"aki-config-*.aki-game.net", "aki-config-aws.aki-game.net", true},
		{"aki-config-*.aki-game.net", "aki-config-huoshan.aki-game.net", true},
		{"aki-config-*.aki-game.net", "aki-config-qcloud.aki-game.net", true},
		{"cdn-*-hw-mc.aki-game.net", "cdn-huoshan-hw-mc.aki-game.net", true},
		{"cdn-*-hw-mc.aki-game2.net", "cdn-akamai-hw-mc.aki-game2.net", true},
		// 后缀不同、域名被拼在中间、多一层子域，都不该命中。
		{"aki-config-*.aki-game.net", "aki-config-aws.aki-game2.net", false},
		{"aki-config-*.aki-game.net", "aki-config-aws.aki-game.net.evil.com", false},
		{"aki-config-*.aki-game.net", "evil-aki-config-aws.aki-game.net.evil.com", false},
		{"aki-config-*.aki-game.net", "aki-config-.aki-game.net", false},
		{"cdn-*-hw-mc.aki-game.net", "cdn-huoshan-hw-mc.aki-game.net.evil.com", false},
	}
	for _, c := range cases {
		if got := hostMatch(c.pattern, c.host); got != c.want {
			t.Errorf("hostMatch(%q, %q) = %v, want %v", c.pattern, c.host, got, c.want)
		}
	}
}
