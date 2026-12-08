// Package ingest validates normalized observations from the single configured local sensor.
package ingest

import (
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fujing.local/platform/internal/service"
	"github.com/gin-gonic/gin"
	"io"
	"net/http"
	"net/netip"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"
)

type Observation struct {
	EventID   string  `json:"event_id"`
	SessionID string  `json:"session_id"`
	Seq       int     `json:"seq"`
	Observed  string  `json:"observed_at"`
	Protocol  string  `json:"protocol"`
	Kind      string  `json:"kind"`
	Token     *string `json:"token_ref,omitempty"`
	Peer      *string `json:"peer_ip,omitempty"`
	Dest      *string `json:"destination_ip,omitempty"`
	TLS       *string `json:"tls_fingerprint,omitempty"`
	Resource  *string `json:"resource_class,omitempty"`
}

var uuid = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)

func in(val string, values ...string) bool {
	for _, v := range values {
		if v == val {
			return true
		}
	}
	return false
}
func (o *Observation) valid() bool {
	_, err := time.Parse(time.RFC3339Nano, o.Observed)
	if err != nil || o.Seq < 1 || o.Seq > 2147483647 || !uuid.MatchString(o.EventID) || !uuid.MatchString(o.SessionID) {
		return false
	}
	if !in(o.Protocol, "http", "ssh", "mcp") || !in(o.Kind, "resource_read", "auth_attempt", "request_failed", "token_issued", "token_seen", "policy_denied", "session_end") {
		return false
	}
	if (o.Token != nil) != in(o.Kind, "token_issued", "token_seen") || o.Token != nil && !uuid.MatchString(*o.Token) {
		return false
	}
	for _, p := range []*string{o.Peer, o.Dest} {
		if p != nil {
			ip, e := netip.ParseAddr(*p)
			if e != nil || ip.Zone() != "" {
				return false
			}
			*p = ip.Unmap().String()
		}
	}
	if o.TLS != nil && (len(*o.TLS) == 0 || utf8.RuneCountInString(*o.TLS) > 128) {
		return false
	}
	return o.Resource == nil || in(*o.Resource, "ticket", "document", "login", "tool_catalog", "other")
}
func Handler(secret string, store service.Client) gin.HandlerFunc {
	return func(c *gin.Context) {
		if secret == "" {
			c.JSON(503, gin.H{"error": "local sensor not configured"})
			return
		}
		if subtle.ConstantTimeCompare([]byte(c.GetHeader("Authorization")), []byte("Bearer "+secret)) != 1 {
			c.AbortWithStatus(401)
			return
		}
		dec := json.NewDecoder(http.MaxBytesReader(c.Writer, c.Request.Body, 16384))
		dec.DisallowUnknownFields()
		var o Observation
		var extra any
		if dec.Decode(&o) != nil || dec.Decode(&extra) != io.EOF || !o.valid() {
			c.AbortWithStatus(400)
			return
		}
		o.SessionID = strings.ToLower(o.SessionID)
		o.EventID = strings.ToLower(o.EventID)
		if o.Token != nil {
			*o.Token = strings.ToLower(*o.Token)
		}
		var reply struct {
			ID       string `json:"event_id"`
			Replayed bool   `json:"replayed"`
		}
		if err := store.Call(c.Request.Context(), "import-event", o, &reply); err != nil {
			status := 503
			var e *service.Error
			if errors.As(err, &e) {
				status = e.Status
			}
			c.JSON(status, gin.H{"error": http.StatusText(status)})
			return
		}
		code := 201
		if reply.Replayed {
			code = 200
		}
		c.JSON(code, reply)
	}
}
