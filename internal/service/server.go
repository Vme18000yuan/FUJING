// Package service owns inherited listeners and the private Unix transport.
package service

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"
)

func Transport(socket string) *http.Transport {
	return &http.Transport{MaxIdleConnsPerHost: 16, IdleConnTimeout: 30 * time.Second, DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "unix", socket)
	}}
}

type Client struct{ HTTP *http.Client }

func NewClient(socket string) Client {
	return Client{&http.Client{Transport: Transport(socket), Timeout: 10 * time.Second}}
}

type Error struct {
	Status  int
	Message string
}

func (e *Error) Error() string { return e.Message }
func (c Client) Call(ctx context.Context, operation string, payload, result any) error {
	data, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, "POST", "http://localhost/"+operation, bytes.NewReader(data))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	res, err := c.HTTP.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return &Error{res.StatusCode, http.StatusText(res.StatusCode)}
	}
	if result != nil {
		return json.NewDecoder(res.Body).Decode(result)
	}
	_, err = io.Copy(io.Discard, res.Body)
	return err
}
func Serve(handler http.Handler, onStart func(context.Context)) {
	fd, err := strconv.Atoi(os.Getenv("FUJING_LISTEN_FD"))
	if err != nil {
		panic("missing listener FD")
	}
	file := os.NewFile(uintptr(fd), "fujing-listener")
	listener, err := net.FileListener(file)
	file.Close()
	if err != nil {
		panic(err)
	}
	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer cancel()
	// The supervisor is the sole writer. EOF also detects an ungraceful parent exit.
	go func() { io.Copy(io.Discard, os.Stdin); cancel() }()
	server := http.Server{Handler: handler, ReadHeaderTimeout: 4 * time.Second, ReadTimeout: 8 * time.Second, WriteTimeout: 30 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 32 << 10}
	stopped := make(chan struct{})
	go func() {
		<-ctx.Done()
		deadline, done := context.WithTimeout(context.Background(), 4*time.Second)
		defer done()
		server.Shutdown(deadline)
		close(stopped)
	}()
	if onStart != nil {
		go onStart(ctx)
	}
	if err = server.Serve(listener); err != http.ErrServerClosed {
		panic(fmt.Errorf("serve: %w", err))
	}
	<-stopped
}
