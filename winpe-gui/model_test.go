package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func sampleCatalog() CatalogResponse {
	return CatalogResponse{
		OS: OSCatalog{
			Windows: []OSItem{
				{ID: "win11-24h2-pro-sk", Name: "Windows 11 Pro 24H2", Family: "windows", ProfileID: "cisty-zaklad", Available: false, SupportsTPMBypass: true},
				{ID: "win11-ltsc-2024", Name: "Windows 11 LTSC 2024", Family: "windows", ProfileID: "win11-ltsc-2024", Available: true, SupportsTPMBypass: true},
			},
			Linux: []OSItem{
				{ID: "linux-mint-cinnamon", Name: "Linux Mint 22.x Cinnamon (x64)", Family: "linux", Available: true},
				{ID: "ubuntu-2404-lts", Name: "Ubuntu 24.04 LTS Desktop (x64)", Family: "linux", Available: false},
			},
			Tools: []OSItem{
				{ID: "gparted-live", Name: "GParted Live x64 (Správa partícií)", Family: "tools", Available: true},
			},
		},
		Presets: []Preset{
			{ID: "cisty-os", Name: "Čistý OS", Apps: []string{}},
			{ID: "zaklad", Name: "Základ", Apps: []string{"7zip", "firefox"}},
		},
		Apps: []AppItem{
			{ID: "7zip", Name: "7-Zip", InstallSource: "local_cache", Cached: true, CacheStatus: "cached"},
			{ID: "ms-office-odt", Name: "MS Office", InstallSource: "odt", Cached: true, CacheStatus: "odt_ready"},
			{ID: "hwinfo64", Name: "HWiNFO64", InstallSource: "winget", Cached: false, CacheStatus: "winget_only"},
		},
	}
}

func TestCatalogParsingPresetsAndBadges(t *testing.T) {
	raw := `{
		"os": {"windows": [{"id": "win11-ltsc-2024", "name": "Win 11 LTSC", "profile_id": "win11-ltsc-2024", "available": true, "supports_tpm_bypass": true}]},
		"presets": [{"id": "zaklad", "name": "Základ", "apps": ["7zip", "firefox"]}],
		"apps": [
			{"id": "7zip", "name": "7-Zip", "install_source": "local_cache", "cached": true, "cache_status": "cached"},
			{"id": "ms-office-odt", "name": "Office", "install_source": "odt", "cached": true, "cache_status": "odt_ready"},
			{"id": "hwinfo64", "name": "HWiNFO64", "install_source": "winget", "cached": false, "cache_status": "winget_only"}
		]
	}`
	var cat CatalogResponse
	if err := json.Unmarshal([]byte(raw), &cat); err != nil {
		t.Fatalf("unmarshal failed: %v", err)
	}
	if len(cat.OS.Windows) != 1 || cat.OS.Windows[0].ID != "win11-ltsc-2024" {
		t.Fatalf("unexpected OS list: %+v", cat.OS.Windows)
	}
	if AppBadge(cat.Apps[0]) != "[Cache]" || AppBadge(cat.Apps[1]) != "[ODT]" || AppBadge(cat.Apps[2]) != "[WinGet]" {
		t.Fatalf("unexpected app badges")
	}
	sel := ApplyPreset(cat, "zaklad")
	if !sel["7zip"] || !sel["firefox"] || len(sel) != 2 {
		t.Fatalf("unexpected preset selection: %+v", sel)
	}
}

func TestOrderedWindowsOSPutsAvailableFirst(t *testing.T) {
	ordered := OrderedWindowsOS(sampleCatalog())
	if ordered[0].ID != "win11-ltsc-2024" {
		t.Fatalf("expected available OS first, got %s", ordered[0].ID)
	}
}

func TestValidationAndZeroLeakJobPayload(t *testing.T) {
	cat := sampleCatalog()
	osItem := cat.OS.Windows[1]
	secretAdmin := "SuperTajneAdminHeslo!2026"
	secretUser := "TajneUserHeslo#99"

	if err := ValidateHostname("INVALID HOST!"); err == nil {
		t.Fatal("expected error for invalid hostname")
	}
	if err := ValidateAccounts([]Account{{Username: "Jozo", Role: "standard"}}); err == nil {
		t.Fatal("expected error when no admin account present")
	}
	if err := ValidateUsername("Administrator"); err == nil {
		t.Fatal("expected error for reserved Administrator username")
	}

	accounts := []Account{
		{Username: "Servis", Role: "admin", Password: secretAdmin, RequirePasswordChange: false},
		{Username: "Uzivatel", Role: "standard", Password: secretUser, RequirePasswordChange: true},
	}

	payload, err := BuildJobPayload("BC:24:11:39:9E:01", osItem, "MAREL-TEST-399", true, accounts, []string{"7zip", "7zip", "hwinfo64"}, false)
	if err != nil {
		t.Fatalf("BuildJobPayload failed: %v", err)
	}
	if payload.MAC != "bc:24:11:39:9e:01" || payload.Mode != "deploy" || !payload.AutoBoot {
		t.Fatalf("unexpected payload metadata: %+v", payload)
	}
	if len(payload.SelectedApps) != 2 {
		t.Fatalf("expected deduplicated apps, got %+v", payload.SelectedApps)
	}

	summary := SanitizedJobSummary(payload)
	if strings.Contains(summary, secretAdmin) || strings.Contains(summary, secretUser) {
		t.Fatalf("password leaked into summary: %s", summary)
	}
	disp := FormatAccountDisplay(accounts[1])
	if strings.Contains(disp, secretUser) {
		t.Fatalf("password leaked into display string: %s", disp)
	}

	ZeroAccountPasswords(accounts)
	if accounts[0].Password != "" || accounts[1].Password != "" {
		t.Fatal("expected account passwords to be cleared")
	}
}

func TestAPIClientCatalogJobAndEvents(t *testing.T) {
	var seenJob JobPayload
	var seenEvent EventPayload

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/api/catalog":
			_ = json.NewEncoder(w).Encode(sampleCatalog())
		case r.Method == http.MethodPost && r.URL.Path == "/api/jobs":
			if err := json.NewDecoder(r.Body).Decode(&seenJob); err != nil {
				t.Fatalf("decode job: %v", err)
			}
			_, _ = w.Write([]byte(`{"ok":true}`))
		case r.Method == http.MethodPost && r.URL.Path == "/api/events/bc:24:11:39:9e:01":
			if err := json.NewDecoder(r.Body).Decode(&seenEvent); err != nil {
				t.Fatalf("decode event: %v", err)
			}
			_, _ = w.Write([]byte(`{"ok":true}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	client := NewAPIClient(srv.URL)
	cat, err := client.FetchCatalog()
	if err != nil || len(cat.Apps) != 3 {
		t.Fatalf("FetchCatalog error=%v apps=%d", err, len(cat.Apps))
	}

	payload, err := BuildJobPayload("BC:24:11:39:9E:01", cat.OS.Windows[1], "MAREL-TEST-399", true, []Account{
		{Username: "Servis", Role: "admin", Password: "Pw1"},
	}, []string{"7zip"}, false)
	if err != nil {
		t.Fatalf("BuildJobPayload error: %v", err)
	}
	if err := client.SubmitJob(payload); err != nil {
		t.Fatalf("SubmitJob error: %v", err)
	}
	if seenJob.Hostname != "MAREL-TEST-399" || seenJob.Mode != "deploy" {
		t.Fatalf("unexpected submitted job: %+v", seenJob)
	}

	if err := client.SendEvent("BC:24:11:39:9E:01", "winpe_gui_ready", "smoke ok", map[string]any{"platform": "efi"}); err != nil {
		t.Fatalf("SendEvent error: %v", err)
	}
	if seenEvent.State != "winpe_gui_ready" || seenEvent.Details["platform"] != "efi" {
		t.Fatalf("unexpected event: %+v", seenEvent)
	}
}

func TestOrderedSelectableItemsAndBootItemMode(t *testing.T) {
	cat := sampleCatalog()
	items := OrderedSelectableItems(cat)
	if len(items) != 3 {
		t.Fatalf("expected 3 available items across windows/linux/tools, got %d: %+v", len(items), items)
	}
	if FormatOSComboLabel(items[0]) != "[Windows] Windows 11 LTSC 2024" {
		t.Fatalf("unexpected Windows label: %s", FormatOSComboLabel(items[0]))
	}
	if FormatOSComboLabel(items[1]) != "[Linux] Linux Mint 22.x Cinnamon (x64)" {
		t.Fatalf("unexpected Linux label: %s", FormatOSComboLabel(items[1]))
	}
	if FormatOSComboLabel(items[2]) != "[IT Tool] GParted Live x64 (Správa partícií)" {
		t.Fatalf("unexpected Tool label: %s", FormatOSComboLabel(items[2]))
	}

	if ActionButtonLabel(items[0]) != "Spustiť inštaláciu (Vymaže disk 0!)" || ExpectedSuccessExitCode(items[0]) != 0 {
		t.Fatalf("unexpected Windows action button or exit code")
	}
	if ActionButtonLabel(items[1]) != "Nabootovať Live / Nástroj (Reštartuje PC)" || ExpectedSuccessExitCode(items[1]) != 20 {
		t.Fatalf("unexpected Linux action button or exit code")
	}
	if ExpectedSuccessExitCode(items[2]) != 20 {
		t.Fatalf("expected exit code 20 for IT tool")
	}

	// Linux / IT Tool must succeed without Windows hostname or accounts and emit mode="boot_item"
	payload, err := BuildJobPayload("BC:24:11:39:9E:01", items[2], "", false, nil, nil, false)
	if err != nil {
		t.Fatalf("BuildJobPayload for tool failed: %v", err)
	}
	if payload.Mode != "boot_item" || payload.OSID != "gparted-live" || payload.BootItemID != "gparted-live" || !payload.AutoBoot {
		t.Fatalf("unexpected boot_item payload: %+v", payload)
	}

	var seenJob JobPayload
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost && r.URL.Path == "/api/jobs" {
			if err := json.NewDecoder(r.Body).Decode(&seenJob); err != nil {
				t.Fatalf("decode boot_item job: %v", err)
			}
			_, _ = w.Write([]byte(`{"ok":true}`))
			return
		}
		w.WriteHeader(http.StatusNotFound)
	}))
	defer srv.Close()

	client := NewAPIClient(srv.URL)
	if err := client.SubmitJob(payload); err != nil {
		t.Fatalf("SubmitJob boot_item failed: %v", err)
	}
	if seenJob.Mode != "boot_item" || seenJob.BootItemID != "gparted-live" || !seenJob.AutoBoot {
		t.Fatalf("server received unexpected boot_item job: %+v", seenJob)
	}
}
