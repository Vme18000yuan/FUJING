// Package monitor implements single-site consistent monitoring reads.
package monitor

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"github.com/gin-gonic/gin"
	"net/http"
	"os"
	"strconv"
	"sync"
	"time"
)

type counts struct {
	Sessions  int `json:"sessions"`
	Suspected int `json:"suspected_agent_sessions"`
	Tokens    int `json:"honeytoken_sessions"`
}
type member struct {
	ID      string    `json:"session_id"`
	Created time.Time `json:"created_at"`
	Subject string    `json:"subject"`
	Hit     bool      `json:"has_token_hit"`
}
type snapshot struct {
	ID, Mode       string
	From, To, AsOf time.Time
	Rows           []member
}
type API struct {
	DB     *sql.DB
	key    []byte
	mu     sync.Mutex
	cached map[string]*snapshot
}

func New(db *sql.DB) *API {
	key := make([]byte, 32)
	if _, err := rand.Read(key); err != nil {
		panic(err)
	}
	return &API{DB: db, key: key, cached: make(map[string]*snapshot)}
}
func id() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic(err)
	}
	b[6] = b[6]&15 | 64
	b[8] = b[8]&63 | 128
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[:4], b[4:6], b[6:8], b[8:10], b[10:])
}
func problem(c *gin.Context, status int, code string) {
	c.JSON(status, gin.H{"code": code, "message": code, "request_id": id()})
}
func (s *API) Health(c *gin.Context) {
	var sensor string
	var stamp sql.NullFloat64
	if err := s.DB.QueryRowContext(c, "SELECT sensor_id,last_seen FROM edge_health WHERE slot=1").Scan(&sensor, &stamp); err != nil {
		problem(c, 503, "inventory_unavailable")
		return
	}
	now := time.Now().UTC()
	state := "unknown"
	var seen *time.Time
	if stamp.Valid {
		when := epoch(stamp.Float64)
		seen = &when
		state = "healthy"
		if now.Sub(when) > 15*time.Second {
			state = "stale"
		}
	}
	var pending, oldest any
	if os.Getenv("FUJING_SINK_ENABLED") == "1" {
		var n int
		var first sql.NullFloat64
		if s.DB.QueryRowContext(c, "SELECT count(*),min(queued) FROM pg_delivery WHERE delivered IS NULL").Scan(&n, &first) == nil {
			pending = n
			oldest = 0
			if first.Valid {
				oldest = max(0, int(now.Sub(epoch(first.Float64)).Seconds()))
			}
		}
	}
	c.JSON(200, gin.H{"as_of": now, "inventory_status": "available", "sensors": []any{gin.H{"sensor_id": sensor, "state": state, "last_heartbeat_at": seen}}, "queue_pending": pending, "oldest_pending_seconds": oldest})
}
func epoch(v float64) time.Time {
	whole := int64(v)
	return time.Unix(whole, int64((v-float64(whole))*1e9)).UTC()
}
func seconds(t time.Time) float64 { return float64(t.Unix()) + float64(t.Nanosecond())/1e9 }
func (s *API) acquire(c *gin.Context, from, to time.Time, mode string) *snapshot {
	now := time.Now().UTC()
	s.mu.Lock()
	defer s.mu.Unlock()
	if key := c.Query("snapshot_id"); key != "" {
		v := s.cached[key]
		if v == nil {
			problem(c, 404, "unknown_snapshot")
			return nil
		}
		if now.Sub(v.AsOf) >= 10*time.Minute {
			problem(c, 410, "snapshot_expired")
			return nil
		}
		if v.Mode != mode || from.Before(v.From) || to.After(v.To) {
			problem(c, 400, "snapshot_scope")
			return nil
		}
		return v
	}
	liveRows := 0
	for k, v := range s.cached {
		if now.Sub(v.AsOf) >= 10*time.Minute {
			v.Rows = nil
		}
		liveRows += len(v.Rows)
		if now.Sub(v.AsOf) >= 20*time.Minute {
			delete(s.cached, k)
		}
	}
	// Never evict a live snapshot underneath an in-flight drill-down.
	if len(s.cached) >= 256 {
		problem(c, 503, "snapshot_limit")
		return nil
	}
	rows, err := s.DB.QueryContext(c, `SELECT s.id,s.created,EXISTS(SELECT 1 FROM events e WHERE e.session_id=s.id AND e.kind='token_seen') FROM sessions s WHERE mode=? AND created>=? AND created<? ORDER BY created DESC,id DESC LIMIT 50001`, mode, seconds(from), seconds(to))
	if err != nil {
		problem(c, 503, "database_unavailable")
		return nil
	}
	defer rows.Close()
	v := &snapshot{ID: id(), Mode: mode, From: from, To: to, AsOf: now}
	for rows.Next() {
		var m member
		var at float64
		if rows.Scan(&m.ID, &at, &m.Hit) != nil {
			problem(c, 503, "read_failed")
			return nil
		}
		m.Created = epoch(at)
		m.Subject = "unknown"
		v.Rows = append(v.Rows, m)
	}
	if rows.Err() != nil {
		problem(c, 503, "read_failed")
		return nil
	}
	if len(v.Rows) > 50000 {
		problem(c, 400, "narrow_time_window")
		return nil
	}
	if liveRows+len(v.Rows) > 200000 {
		problem(c, 503, "snapshot_limit")
		return nil
	}
	s.cached[v.ID] = v
	return v
}
func bounds(c *gin.Context) (time.Time, time.Time, string, bool) {
	from, e1 := time.Parse(time.RFC3339Nano, c.Query("from"))
	to, e2 := time.Parse(time.RFC3339Nano, c.Query("to"))
	mode := c.DefaultQuery("mode", "wild")
	ok := e1 == nil && e2 == nil && from.Before(to) && to.Sub(from) <= 31*24*time.Hour && (mode == "wild" || mode == "lab_observation")
	if !ok {
		problem(c, 400, "invalid_window_or_mode")
	}
	return from.UTC(), to.UTC(), mode, ok
}
func (s *API) Overview(c *gin.Context) {
	from, to, mode, ok := bounds(c)
	if !ok {
		return
	}
	minutes, err := strconv.Atoi(c.DefaultQuery("bucket_minutes", "60"))
	if err != nil || (minutes != 5 && minutes != 60 && minutes != 1440) {
		problem(c, 400, "invalid_bucket")
		return
	}
	step := time.Duration(minutes) * time.Minute
	n := int((to.Sub(from) + step - 1) / step)
	if n > 744 {
		problem(c, 400, "too_many_buckets")
		return
	}
	snap := s.acquire(c, from, to, mode)
	if snap == nil {
		return
	}
	groups := make([]counts, n)
	total := counts{}
	for _, m := range snap.Rows {
		if m.Created.Before(from) || !m.Created.Before(to) {
			continue
		}
		g := &groups[int(m.Created.Sub(from)/step)]
		g.Sessions++
		total.Sessions++
		if m.Hit {
			g.Tokens++
			total.Tokens++
		}
	}
	buckets := make([]gin.H, 0, n)
	for i, g := range groups {
		a := from.Add(time.Duration(i) * step)
		b := a.Add(step)
		if b.After(to) {
			b = to
		}
		buckets = append(buckets, gin.H{"from": a, "to": b, "counts": g})
	}
	c.JSON(200, gin.H{"as_of": snap.AsOf, "snapshot_id": snap.ID, "coverage": "unknown", "totals": total, "buckets": buckets})
}
func (s *API) cursor(index int, scope string) string {
	v := strconv.Itoa(index)
	mac := hmac.New(sha256.New, s.key)
	fmt.Fprintf(mac, "%s/%s", scope, v)
	return base64.RawURLEncoding.EncodeToString([]byte(v + "." + hex.EncodeToString(mac.Sum(nil))))
}
func (s *API) List(c *gin.Context) {
	from, to, mode, ok := bounds(c)
	if !ok {
		return
	}
	metric := c.DefaultQuery("metric", "sessions")
	limit, err := strconv.Atoi(c.DefaultQuery("limit", "50"))
	if err != nil || limit < 1 || limit > 100 || (metric != "sessions" && metric != "suspected_agent_sessions" && metric != "honeytoken_sessions") {
		problem(c, 400, "invalid_list_filter")
		return
	}
	cursor := c.Query("cursor")
	if cursor != "" && c.Query("snapshot_id") == "" {
		problem(c, 400, "snapshot_required")
		return
	}
	v := s.acquire(c, from, to, mode)
	if v == nil {
		return
	}
	scope := fmt.Sprintf("%s/%s/%s/%s/%d", v.ID, from.Format(time.RFC3339Nano), to.Format(time.RFC3339Nano), metric, limit)
	start := 0
	if cursor != "" {
		raw, e := base64.RawURLEncoding.DecodeString(cursor)
		if e != nil || len(raw) > 90 {
			problem(c, 400, "invalid_cursor")
			return
		}
		if _, e = fmt.Sscanf(string(raw), "%d.", &start); e != nil || start < 0 || !hmac.Equal([]byte(cursor), []byte(s.cursor(start, scope))) {
			problem(c, 400, "invalid_cursor")
			return
		}
	}
	items := []member{}
	total := 0
	for _, m := range v.Rows {
		if m.Created.Before(from) || !m.Created.Before(to) || (metric == "honeytoken_sessions" && !m.Hit) || (metric == "suspected_agent_sessions" && m.Subject != "suspected_agent") {
			continue
		}
		if total >= start && len(items) < limit {
			items = append(items, m)
		}
		total++
	}
	var next any
	if start+len(items) < total {
		next = s.cursor(start+len(items), scope)
	}
	c.JSON(http.StatusOK, gin.H{"as_of": v.AsOf, "snapshot_id": v.ID, "total": total, "items": items, "next_cursor": next})
}
