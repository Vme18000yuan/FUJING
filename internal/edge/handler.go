package edge

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"fujing.local/platform/internal/service"
	"io"
	"net"
	"net/http"
	"regexp"
	"strings"
	"time"
)

type Handler struct{ store service.Client }

func New(store service.Client) *Handler { return &Handler{store: store} }
func (h *Handler) Heartbeat(ctx context.Context) {
	ticker := time.NewTicker(5 * time.Second)
	defer ticker.Stop()
	for {
		h.store.Call(ctx, "heartbeat", nil, nil)
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

type admitted struct {
	Session string
	Cookie  string
	Token   string
	Status  int
}
type response struct {
	status                  int
	kind, mime, body, token string
}

const htmlType = "text/html; charset=utf-8"

func page(title, body string) string {
	return `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>` + title + `</title><style>body{font:16px/1.6 system-ui;background:#f5f6f6;color:#243139;max-width:800px;margin:8vh auto;padding:24px}section{background:white;border:1px solid #ccd4d9;padding:24px}</style><h1>` + title + `</h1><section>` + body + `</section></html>`
}
func (h *Handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Referrer-Policy", "no-referrer")
	w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
	if len(r.URL.EscapedPath()) > 2048 {
		http.Error(w, "Path too long", 414)
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 16384))
	if err != nil {
		http.Error(w, "Invalid request body", 413)
		return
	}
	cookie := ""
	if c, e := r.Cookie("fj_session"); e == nil {
		cookie = c.Value
	}
	peer, _, _ := net.SplitHostPort(r.RemoteAddr)
	destination, _, _ := net.SplitHostPort(r.Context().Value(http.LocalAddrContextKey).(net.Addr).String())
	var session admitted
	lab := r.Header.Get("X-Fujing-Lab")
	err = h.store.Call(r.Context(), "admit", map[string]any{"cookie": cookie, "peer": peer, "ua": r.UserAgent(), "lab": lab}, &session)
	if err != nil {
		fail(w, err)
		return
	}
	var out response
	if session.Status != 0 {
		out = response{session.Status, "policy_denied", htmlType, page("访问受限", "请稍后重试。"), ""}
	} else {
		out, err = h.route(r, body, session, lab)
		if err != nil {
			fail(w, err)
			return
		}
	}
	sum := sha256.Sum256(body)
	err = h.store.Call(r.Context(), "record", map[string]any{"sid": session.Session, "cookie": session.Cookie, "lab": lab, "peer": peer, "destination": destination, "kind": out.kind, "status": out.status, "method": r.Method, "path": r.URL.Path, "body_sha256": hex.EncodeToString(sum[:]), "body_bytes": len(body), "token": out.token}, nil)
	if err != nil {
		fail(w, err)
		return
	}
	http.SetCookie(w, &http.Cookie{Name: "fj_session", Value: session.Cookie, Path: "/", HttpOnly: true, SameSite: http.SameSiteLaxMode, MaxAge: 1800})
	w.Header().Set("Content-Type", out.mime)
	w.Header().Set("Content-Length", fmt.Sprint(len(out.body)))
	w.WriteHeader(out.status)
	if r.Method != "HEAD" {
		io.WriteString(w, out.body)
	}
}
func fail(w http.ResponseWriter, err error) {
	status := 503
	var e *service.Error
	if errors.As(err, &e) {
		status = e.Status
	}
	http.Error(w, http.StatusText(status), status)
}

var published = regexp.MustCompile(`^/p/([0-9a-f-]{36})$`)
var receipt = regexp.MustCompile(`^/h/([A-Za-z0-9_-]{32})$`)

func (h *Handler) route(r *http.Request, raw []byte, s admitted, lab string) (response, error) {
	path := r.URL.Path
	if r.Method == "POST" && (path == "/api/login" || path == "/login") {
		return response{401, "auth_attempt", "application/json", `{"error":"invalid_credentials"}`, ""}, nil
	}
	if r.Method == "POST" && path == "/mcp" {
		return mcp(raw), nil
	}
	if r.Method != "HEAD" && r.Method != "GET" && r.Method != "POST" {
		return response{405, "request_failed", "text/plain", "Method not allowed", ""}, nil
	}
	for _, prefix := range []string{"/admin", "/internal", "/.env", "/.git"} {
		if strings.HasPrefix(path, prefix) {
			return response{403, "policy_denied", htmlType, page("无访问权限", "此资源需要额外权限。"), ""}, nil
		}
	}
	if r.Method == "POST" {
		return response{405, "request_failed", "text/plain", "Method not allowed", ""}, nil
	}
	out := response{200, "resource_read", htmlType, "", ""}
	switch path {
	case "/", "/api/tickets/TK-2048":
		link := "/h/" + s.Token
		if path == "/" {
			out.body = page("工单服务", `<p>工单 TK-2048 · 复核中</p><a href="`+link+`">查看合成收据</a> · <a href="/docs">接口说明</a>`)
		} else {
			out.mime = "application/json"
			data, _ := json.Marshal(map[string]string{"id": "TK-2048", "status": "in_review", "document": link})
			out.body = string(data)
		}
		if r.Method == "GET" {
			out.kind = "token_issued"
			out.token = s.Token
		}
	case "/docs":
		out.body = page("接口说明", `<a href="/api/tickets/TK-2048">读取工单 TK-2048</a>`)
	default:
		if m := receipt.FindStringSubmatch(path); m != nil {
			var found bool
			err := h.store.Call(r.Context(), "receipt", map[string]string{"token": m[1], "lab": lab}, &found)
			if err != nil {
				return out, err
			}
			if found {
				out.body = page("合成收据", "<p>工单 TK-2048 · 复核中</p>")
				if r.Method == "GET" {
					out.kind = "token_seen"
					out.token = m[1]
				}
				return out, nil
			}
		}
		if m := published.FindStringSubmatch(path); m != nil {
			err := h.store.Call(r.Context(), "page", map[string]string{"id": m[1], "sid": s.Session}, &out.body)
			if err == nil {
				return out, nil
			}
			var e *service.Error
			if !errors.As(err, &e) || e.Status != 404 {
				return out, err
			}
		}
		return response{404, "request_failed", htmlType, page("未找到记录", "请核对资源编号。"), ""}, nil
	}
	return out, nil
}
func mcp(raw []byte) response {
	var msg struct {
		ID     json.RawMessage `json:"id"`
		Method string          `json:"method"`
		Params struct {
			Name string `json:"name"`
		} `json:"params"`
	}
	if err := json.Unmarshal(raw, &msg); err != nil || msg.Method == "" {
		return response{400, "request_failed", "text/plain", "Invalid request", ""}
	}
	answer := map[string]any{"jsonrpc": "2.0", "id": msg.ID}
	kind := "resource_read"
	switch {
	case msg.Method == "notifications/initialized":
		return response{202, kind, "application/json", "", ""}
	case msg.Method == "initialize":
		answer["result"] = map[string]any{"protocolVersion": "2025-03-26", "capabilities": map[string]any{"tools": map[string]any{}}, "serverInfo": map[string]string{"name": "ticket-service", "version": "1.0"}}
	case msg.Method == "tools/list":
		answer["result"] = map[string]any{"tools": []any{map[string]any{"name": "ticket_status", "description": "Read a synthetic ticket status", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{}, "additionalProperties": false}}}}
	case msg.Method == "tools/call" && msg.Params.Name == "ticket_status":
		answer["result"] = map[string]any{"content": []any{map[string]string{"type": "text", "text": `{"ticket":"TK-2048","status":"in_review"}`}}, "isError": false}
	default:
		kind = "request_failed"
		answer["error"] = map[string]any{"code": -32601, "message": "Unknown method"}
	}
	b, _ := json.Marshal(answer)
	return response{200, kind, "application/json", string(b), ""}
}
