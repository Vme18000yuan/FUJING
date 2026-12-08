package main

import (
	"fujing.local/platform/internal/edge"
	"fujing.local/platform/internal/service"
	"os"
)

func main() {
	h := edge.New(service.NewClient(os.Getenv("FUJING_EDGE_SOCKET")))
	service.Serve(h, h.Heartbeat)
}
