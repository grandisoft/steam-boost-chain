package core

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"time"
)

const dashboardHTML = `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Steam Boost Chain · 流量监视</title>
<style>
:root{--bg:#0f1115;--panel:#171a21;--panel2:#1e222b;--line:#2a2f3a;--fg:#e6e8ee;--muted:#8b93a5;--proxy:#ff6b6b;--direct:#4ec9a0;--block:#f5a623;--accent:#66b2ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.5 -apple-system,"Segoe UI",system-ui,"Microsoft YaHei",sans-serif}
header{display:flex;align-items:center;gap:14px;padding:16px 22px;border-bottom:1px solid var(--line);background:var(--panel)}
h1{font-size:16px;margin:0;font-weight:650;letter-spacing:.3px}.dot{width:8px;height:8px;border-radius:50%;background:var(--direct);box-shadow:0 0 10px var(--direct)}
.sub{color:var(--muted);font-size:12px;margin-left:auto}
.wrap{padding:18px 22px;max-width:1500px;margin:0 auto}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin-bottom:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card .k{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.6px}.card .v{font-size:22px;font-weight:650;margin-top:4px;font-variant-numeric:tabular-nums}
.card.proxy .v{color:var(--proxy)}.card.direct .v{color:var(--direct)}.card.block .v{color:var(--block)}
.bar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:14px}
input{background:var(--panel2);border:1px solid var(--line);color:var(--fg);border-radius:7px;padding:8px 10px;font:inherit;min-width:320px;flex:1}
input:focus{outline:none;border-color:var(--accent)}
button{background:var(--panel2);border:1px solid var(--line);color:var(--fg);border-radius:7px;padding:8px 13px;cursor:pointer;font:inherit}
button:hover{border-color:var(--accent)}button.on{background:#24344a;border-color:var(--accent);color:#cfe6ff}
.note{color:var(--muted);font-size:11px;margin-left:auto}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th{text-align:left;color:var(--muted);font-weight:500;font-size:11px;text-transform:uppercase;letter-spacing:.5px;padding:10px 12px;border-bottom:1px solid var(--line);background:var(--panel2)}
td{padding:9px 12px;border-bottom:1px solid #20242d;white-space:nowrap;font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:none}tr:hover td{background:#1b1f27}
.tag{display:inline-block;padding:2px 8px;border-radius:5px;font-size:11px;font-weight:600;letter-spacing:.3px}
.tag.proxy{background:rgba(255,107,107,.14);color:var(--proxy)}.tag.direct{background:rgba(78,201,160,.13);color:var(--direct)}.tag.block{background:rgba(245,166,35,.14);color:var(--block)}
.host{font-weight:600}.path{color:var(--muted);max-width:520px;overflow:hidden;text-overflow:ellipsis;display:inline-block;vertical-align:bottom}
.rule{color:#7f9bbd}.dim{color:var(--muted)}
.empty{padding:40px;text-align:center;color:var(--muted)}
footer{padding:12px 22px;color:var(--muted);font-size:11px;border-top:1px solid var(--line)}
</style></head><body>
<header><span class="dot"></span><h1>Steam Boost Chain 流量监视</h1><span class="sub" id="meta"></span></header>
<div class="wrap">
 <div class="cards">
  <div class="card"><div class="k">总请求</div><div class="v" id="s-total">0</div></div>
  <div class="card proxy"><div class="k">走代理（网页）</div><div class="v" id="s-proxy">0</div></div>
  <div class="card direct"><div class="k">直连（下载/本地）</div><div class="v" id="s-direct">0</div></div>
  <div class="card block"><div class="k">已拦截</div><div class="v" id="s-block">0</div></div>
  <div class="card"><div class="k">下行 / 上行</div><div class="v" id="s-bytes">0 / 0</div></div>
 </div>
 <div class="bar">
  <input id="upstream" placeholder="留空 = 直连">
  <button id="apply">应用代理</button>
  <button data-f="all" class="on">全部</button><button data-f="proxy">代理</button><button data-f="direct">直连</button><button data-f="block">拦截</button>
  <span class="note" id="hint">下载域名与未知域名保持直连</span>
 </div>
 <table><thead><tr><th>时间</th><th>走向</th><th>目标</th><th>请求</th><th>状态</th><th>流量</th><th>耗时</th><th>规则</th><th>模式</th></tr></thead><tbody id="rows"><tr><td colspan="9" class="empty">等待 Steam 请求…</td></tr></tbody></table>
</div>
<footer>本地监听 <span id="listen"></span> · 每 1 秒自动刷新 · 修改代理后请重启 Steam 客户端以重建连接</footer>
<script>
let filter='all';
const $=id=>document.getElementById(id);
function fmt(n){if(n<1024)return n+'B';if(n<1048576)return (n/1024).toFixed(1)+'K';return (n/1048576).toFixed(1)+'M'}
function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function load(){
 try{
  const r=await fetch('/api/events',{cache:'no-store'});const d=await r.json();
  $('s-total').textContent=d.stats.total;$('s-proxy').textContent=d.stats.proxied;
  $('s-direct').textContent=d.stats.direct;$('s-block').textContent=d.stats.blocked;
  $('s-bytes').textContent=fmt(d.stats.bytesDown)+' / '+fmt(d.stats.bytesUp);
  $('meta').textContent='上游：'+(d.config.upstream||'直连')+' · 模式：'+d.config.mode;
  $('listen').textContent=d.config.listen;
  if(document.activeElement!==$('upstream'))$('upstream').value=d.config.upstream||'';
  const ev=d.events.filter(e=>filter==='all'||e.action===filter);
  $('rows').innerHTML=ev.length?ev.map(e=>
   '<tr><td class="dim">'+esc(e.time)+'</td><td><span class="tag '+e.action+'">'+e.action.toUpperCase()+'</span></td>'+
   '<td class="host">'+esc(e.host)+(e.port?':'+e.port:'')+'</td>'+
   '<td><span class="dim">'+esc(e.method)+'</span> <span class="path" title="'+esc(e.path)+'">'+esc(e.path)+'</span></td>'+
   '<td>'+esc(e.status)+'</td><td>↓'+fmt(e.bytesDown)+' ↑'+fmt(e.bytesUp)+'</td>'+
   '<td class="dim">'+e.durationMs+'ms</td><td class="rule">'+esc(e.rule)+'</td><td class="dim">'+esc(e.mode)+'</td></tr>'
  ).join(''):'<tr><td colspan="9" class="empty">暂无匹配记录</td></tr>';
 }catch(e){}
}
document.querySelectorAll('[data-f]').forEach(b=>b.onclick=()=>{
 filter=b.dataset.f;document.querySelectorAll('[data-f]').forEach(x=>x.classList.toggle('on',x===b));load();
});
$('apply').onclick=async()=>{
 const v=$('upstream').value.trim();
 const r=await fetch('/api/upstream',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({upstream:v})});
 const d=await r.json();$('hint').textContent=d.ok?'代理已更新：'+(v||'直连'):'失败：'+d.error;load();
};
load();setInterval(load,1000);
</script></body></html>`

func (p *Proxy) startControl() error {
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = fmt.Fprint(w, dashboardHTML)
	})
	mux.HandleFunc("/api/events", func(w http.ResponseWriter, r *http.Request) {
		recent := p.store.Recent(150)
		_, stats := p.store.Snapshot()
		writeJSON(w, map[string]interface{}{
			"events": recent,
			"stats":  stats,
			"config": map[string]string{
				"listen":        p.cfg.Listen,
				"upstream":      p.cfg.UpstreamURL(),
				"mode":          p.cfg.GetMode(),
				"defaultAction": p.cfg.GetDefaultAction(),
			},
		})
	})
	mux.HandleFunc("/api/health", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]string{"status": "ok"})
	})
	mux.HandleFunc("/api/upstream", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "POST required", http.StatusMethodNotAllowed)
			return
		}
		var body struct {
			Upstream string `json:"upstream"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			writeJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
			return
		}
		err := p.SetUpstream(body.Upstream)
		if err != nil {
			writeJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
			return
		}
		_ = p.cfg.Save()
		writeJSON(w, map[string]interface{}{"ok": true, "upstream": body.Upstream})
	})
	mux.HandleFunc("/api/config", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			writeJSON(w, map[string]interface{}{"ok": true, "config": p.cfg.Public()})
		case http.MethodPut:
			var patch ConfigPatch
			if err := json.NewDecoder(r.Body).Decode(&patch); err != nil {
				writeJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			if err := p.cfg.ApplyPatch(patch); err != nil {
				writeJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
				return
			}
			p.rebuild()
			writeJSON(w, map[string]interface{}{"ok": true, "config": p.cfg.Public()})
		default:
			http.Error(w, "GET or PUT required", http.StatusMethodNotAllowed)
		}
	})
	// 链式热点：状态、启停与模式切换。
	mux.HandleFunc("/api/hotspot", p.hotspot.HandleHotspot)
	// 插件目录是清单的真实来源：用户往里丢/改文件后，界面点「重新扫描」走这里。
	mux.HandleFunc("/api/plugins/rescan", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "POST required", http.StatusMethodNotAllowed)
			return
		}
		if err := p.cfg.ReloadPlugins(); err != nil {
			writeJSON(w, map[string]interface{}{"ok": false, "error": err.Error()})
			return
		}
		p.rebuild()
		writeJSON(w, map[string]interface{}{
			"ok":         true,
			"games":      p.cfg.GetGames(),
			"config":     p.cfg.Public(),
			"pluginsDir": PluginsDir(p.cfg.BaseDir),
		})
	})

	ln, err := net.Listen("tcp", p.cfg.ControlListen)
	if err != nil {
		return fmt.Errorf("listen control %s: %w", p.cfg.ControlListen, err)
	}
	p.control = &http.Server{Handler: mux, ReadHeaderTimeout: 10 * time.Second}
	go func() {
		_ = p.control.Serve(ln)
	}()
	return nil
}

func writeJSON(w http.ResponseWriter, v interface{}) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	_ = json.NewEncoder(w).Encode(v)
}

// WaitHealthy polls the control endpoint until the core is ready.
func WaitHealthy(ctx context.Context, controlAddr string) error {
	client := &http.Client{Timeout: 500 * time.Millisecond}
	url := "http://" + controlAddr + "/api/health"
	ticker := time.NewTicker(150 * time.Millisecond)
	defer ticker.Stop()
	for {
		resp, err := client.Get(url)
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == 200 {
				return nil
			}
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("core did not become ready: %w", ctx.Err())
		case <-ticker.C:
		}
	}
}
