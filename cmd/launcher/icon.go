package main

import _ "embed"

//go:embed icon.png
var appIconPNG []byte

// Sponsor QR codes shown on the GUI "关于" page. The originals are
// re-rendered bilevel PNGs (41 modules + quiet zone), so they scale with
// nearest-neighbour and stay scannable on any screen.

//go:embed assets/sponsor/alipay.png
var sponsorAlipayPNG []byte

//go:embed assets/sponsor/wechat.png
var sponsorWechatPNG []byte
