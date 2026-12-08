package main

import (
	"context"
	"database/sql"
	"fujing.local/platform/internal/sink"
	_ "github.com/jackc/pgx/v5/stdlib"
	_ "github.com/mattn/go-sqlite3"
	"io"
	"log"
	"net/url"
	"os"
	"os/signal"
	"syscall"
	"time"
)

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer cancel()
	go func() { io.Copy(io.Discard, os.Stdin); cancel() }()
	local, err := sql.Open("sqlite3", (&url.URL{Scheme: "file", Path: os.Getenv("FUJING_READ_DB"), RawQuery: "mode=rw&_busy_timeout=5000"}).String())
	if err != nil {
		panic("cannot open spool")
	}
	defer local.Close()
	pg, err := sql.Open("pgx", os.Getenv("FUJING_PG_SINK_DSN"))
	if err != nil {
		panic("invalid PostgreSQL configuration")
	}
	defer pg.Close()
	var sensor string
	if err = local.QueryRow("SELECT sensor_id FROM edge_health WHERE slot=1").Scan(&sensor); err != nil {
		panic(err)
	}
	w := sink.Worker{Local: local, Postgres: pg, Tenant: os.Getenv("FUJING_PG_NAMESPACE"), Sensor: sensor}
	for ctx.Err() == nil {
		attempt, done := context.WithTimeout(ctx, 8*time.Second)
		sent, err := w.Once(attempt)
		done()
		if err == nil && sent {
			continue
		}
		delay := time.Second
		if err != nil && ctx.Err() == nil {
			log.Print("PostgreSQL projection pending; retrying in 5s")
			delay = 5 * time.Second
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
	}
}
