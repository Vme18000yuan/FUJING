package main

import (
	"database/sql"
	"fujing.local/platform/internal/ingest"
	"fujing.local/platform/internal/monitor"
	"fujing.local/platform/internal/service"
	"github.com/gin-gonic/gin"
	_ "github.com/mattn/go-sqlite3"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
)

func main() {
	db, err := sql.Open("sqlite3", (&url.URL{Scheme: "file", Path: os.Getenv("FUJING_READ_DB"), RawQuery: "mode=ro&_busy_timeout=5000"}).String())
	if err != nil {
		panic(err)
	}
	defer db.Close()
	if err = db.Ping(); err != nil {
		panic(err)
	}
	proxy := &httputil.ReverseProxy{Transport: service.Transport(os.Getenv("FUJING_APP_SOCKET")), Rewrite: func(p *httputil.ProxyRequest) {
		p.Out.URL.Scheme = "http"
		p.Out.URL.Host = "localhost"
		p.Out.Host = p.In.Host
	}}
	gin.SetMode(gin.ReleaseMode)
	router := gin.New()
	router.RedirectTrailingSlash = false
	router.Use(func(c *gin.Context) {
		host := c.Request.Host
		if h, _, e := net.SplitHostPort(host); e == nil {
			host = h
		}
		if host != "127.0.0.1" && host != "localhost" {
			c.AbortWithStatus(403)
			return
		}
		c.Header("Cache-Control", "no-store")
		c.Header("X-Content-Type-Options", "nosniff")
		c.Next()
	})
	m := monitor.New(db)
	router.POST("/ingest/v1/observations", ingest.Handler(os.Getenv("FUJING_INGEST_TOKEN"), service.NewClient(os.Getenv("FUJING_EDGE_SOCKET"))))
	router.GET("/api/v1/monitoring/overview", m.Overview)
	router.GET("/api/v1/monitoring/health", m.Health)
	router.GET("/api/v1/sessions", func(c *gin.Context) {
		q := c.Request.URL.Query()
		if q.Has("from") || q.Has("to") || q.Has("snapshot_id") || q.Has("cursor") || q.Has("metric") {
			m.List(c)
			return
		}
		proxy.ServeHTTP(c.Writer, c.Request)
	})
	router.NoRoute(func(c *gin.Context) { proxy.ServeHTTP(c.Writer, c.Request) })
	service.Serve(http.Handler(router), nil)
}
