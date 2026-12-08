// Package sink projects committed single-site observations into the PostgreSQL event contract.
package sink

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"fmt"
	"time"
)

type Worker struct {
	Local, Postgres *sql.DB
	Tenant, Sensor  string
}
type entry struct {
	ID, Session, Kind, Doc string
	Seq                    int
	At                     float64
}

func (w Worker) Once(ctx context.Context) (bool, error) {
	var e entry
	err := w.Local.QueryRowContext(ctx, `SELECT e.id,e.session_id,e.seq,e.at,e.kind,e.document FROM pg_delivery d JOIN events e ON e.id=d.event_id WHERE d.delivered IS NULL ORDER BY d.rowid LIMIT 1`).Scan(&e.ID, &e.Session, &e.Seq, &e.At, &e.Kind, &e.Doc)
	if err == sql.ErrNoRows {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	var doc struct {
		Peer, Protocol string
		Observed       string `json:"observed_at"`
		Source         string `json:"source"`
		TLS            string `json:"tls_fingerprint"`
		Destination    string `json:"destination_ip"`
		Token          string `json:"token_ref"`
	}
	if err = json.Unmarshal([]byte(e.Doc), &doc); err != nil {
		return false, err
	}
	at := time.Unix(0, int64(e.At*1e9)).UTC()
	if doc.Observed != "" {
		at, err = time.Parse(time.RFC3339Nano, doc.Observed)
		if err != nil {
			return false, err
		}
	}
	body := map[string]any{"event_id": e.ID, "session_id": e.Session, "seq": e.Seq, "observed_at": at.Format(time.RFC3339Nano), "kind": e.Kind, "protocol": doc.Protocol, "peer_ip": doc.Peer, "destination_ip": doc.Destination}
	if doc.Peer == "" {
		delete(body, "peer_ip")
	}
	if doc.Destination == "" {
		delete(body, "destination_ip")
	}
	if doc.TLS != "" {
		body["tls_fingerprint"] = doc.TLS
	}
	var token any
	if doc.Token != "" {
		sum := sha256.Sum256([]byte(w.Tenant + "/" + doc.Token))
		sum[6] = sum[6]&15 | 128
		sum[8] = sum[8]&63 | 128
		token = fmt.Sprintf("%x-%x-%x-%x-%x", sum[:4], sum[4:6], sum[6:8], sum[8:10], sum[10:16])
		if doc.Source == "local_sensor" {
			token = doc.Token
		}
		body["token_ref"] = token
	}
	raw, err := json.Marshal(body)
	if err != nil {
		return false, err
	}
	hash := sha256.Sum256(raw)
	tx, err := w.Postgres.BeginTx(ctx, nil)
	if err != nil {
		return false, err
	}
	defer tx.Rollback()
	_, err = tx.ExecContext(ctx, `INSERT INTO core.session(tenant_id,session_id,sensor_id,mode,created_at) VALUES($1,$2,$3,'wild',$4) ON CONFLICT DO NOTHING`, w.Tenant, e.Session, w.Sensor, at)
	if err != nil {
		return false, err
	}
	var owned bool
	err = tx.QueryRowContext(ctx, `SELECT sensor_id=$3 AND mode='wild' FROM core.session WHERE tenant_id=$1 AND session_id=$2 FOR UPDATE`, w.Tenant, e.Session, w.Sensor).Scan(&owned)
	if err != nil {
		return false, err
	}
	if !owned {
		return false, fmt.Errorf("sensor ownership conflict")
	}
	_, err = tx.ExecContext(ctx, `INSERT INTO core.event(tenant_id,event_id,session_id,seq,observed_at,commit_no,kind,token_ref,body,request_hash)
 SELECT $1,$2,$3,$4,$5,COALESCE(MAX(commit_no),0)+1,$6,$7,$8,$9 FROM core.event WHERE tenant_id=$1 AND session_id=$3
 ON CONFLICT (tenant_id,event_id) DO NOTHING`, w.Tenant, e.ID, e.Session, e.Seq, at, e.Kind, token, string(raw), hash[:])
	if err != nil {
		return false, err
	}
	var same bool
	err = tx.QueryRowContext(ctx, "SELECT request_hash=$3 FROM core.event WHERE tenant_id=$1 AND event_id=$2", w.Tenant, e.ID, hash[:]).Scan(&same)
	if err != nil {
		return false, err
	}
	if !same {
		return false, fmt.Errorf("event identity conflict")
	}
	if err = tx.Commit(); err != nil {
		return false, err
	}
	_, err = w.Local.ExecContext(ctx, "UPDATE pg_delivery SET delivered=? WHERE event_id=?", time.Now().Unix(), e.ID)
	return true, err
}
