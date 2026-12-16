package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

type APIClient struct {
	BaseURL string
	HTTP    *http.Client
}

func NewAPIClient(baseURL string) *APIClient {
	return &APIClient{
		BaseURL: strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		HTTP: &http.Client{
			Timeout: 15 * time.Second,
		},
	}
}

func (c *APIClient) FetchCatalog() (CatalogResponse, error) {
	var out CatalogResponse
	resp, err := c.HTTP.Get(c.BaseURL + "/api/catalog")
	if err != nil {
		return out, fmt.Errorf("GET /api/catalog failed: %w", err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 4*1024*1024))
	if err != nil {
		return out, fmt.Errorf("read /api/catalog failed: %w", err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return out, fmt.Errorf("GET /api/catalog HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	if err := json.Unmarshal(body, &out); err != nil {
		return out, fmt.Errorf("decode /api/catalog failed: %w", err)
	}
	return out, nil
}

func (c *APIClient) SubmitJob(payload JobPayload) error {
	raw, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	// Clear raw slice after HTTP call so plaintext passwords don't linger in heap.
	defer func() {
		for i := range raw {
			raw[i] = 0
		}
	}()

	req, err := http.NewRequest(http.MethodPost, c.BaseURL+"/api/jobs", bytes.NewReader(raw))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return fmt.Errorf("POST /api/jobs failed: %w", err)
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("POST /api/jobs HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	return nil
}

func (c *APIClient) SendEvent(mac, state, message string, details map[string]any) error {
	cleanMAC := strings.ToLower(strings.TrimSpace(mac))
	if cleanMAC == "" {
		return fmt.Errorf("MAC address required for event")
	}
	ev := EventPayload{
		State:   state,
		Message: message,
		Details: details,
	}
	raw, err := json.Marshal(ev)
	if err != nil {
		return err
	}
	req, err := http.NewRequest(http.MethodPost, c.BaseURL+"/api/events/"+cleanMAC, bytes.NewReader(raw))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return fmt.Errorf("POST /api/events/%s failed: %w", cleanMAC, err)
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 16*1024))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("POST /api/events HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	return nil
}
