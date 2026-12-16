package main

import (
	"errors"
	"fmt"
	"regexp"
	"strings"
)

var (
	hostnameRegex = regexp.MustCompile(`^[A-Za-z0-9-]{1,15}$`)
	usernameRegex = regexp.MustCompile(`^[A-Za-z0-9._ -]{1,20}$`)
	reservedUsers = map[string]bool{
		"administrator":      true,
		"guest":              true,
		"defaultaccount":     true,
		"wdagutilityaccount": true,
	}
)

type OSItem struct {
	ID                string `json:"id"`
	Order             int    `json:"order"`
	Name              string `json:"name"`
	Family            string `json:"family"`
	ProfileID         string `json:"profile_id"`
	WimPath           string `json:"wim_path"`
	WimIndex          int    `json:"wim_index"`
	Locale            string `json:"locale"`
	SupportsTPMBypass bool   `json:"supports_tpm_bypass"`
	DefaultTPMBypass  bool   `json:"default_tpm_bypass"`
	Available         bool   `json:"available"`
}

type OSCatalog struct {
	Windows []OSItem `json:"windows"`
	Linux   []OSItem `json:"linux"`
	Tools   []OSItem `json:"tools"`
}

type Category struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

type Preset struct {
	ID          string   `json:"id"`
	Name        string   `json:"name"`
	Description string   `json:"description"`
	Apps        []string `json:"apps"`
}

type AppItem struct {
	ID            string   `json:"id"`
	Name          string   `json:"name"`
	Category      string   `json:"category"`
	DefaultPresets []string `json:"default_presets"`
	InstallSource string   `json:"install_source"`
	InstallerType string   `json:"installer_type"`
	WingetID      string   `json:"winget_id"`
	VMOnly        bool     `json:"vm_only"`
	Cached        bool     `json:"cached"`
	CacheStatus   string   `json:"cache_status"`
}

type CatalogResponse struct {
	OS         OSCatalog  `json:"os"`
	Categories []Category `json:"categories"`
	Presets    []Preset   `json:"presets"`
	Apps       []AppItem  `json:"apps"`
}

type Account struct {
	Username              string `json:"username"`
	Role                  string `json:"role"`
	Password              string `json:"password"`
	RequirePasswordChange bool   `json:"require_password_change"`
}

type JobPayload struct {
	MAC               string    `json:"mac"`
	OSID              string    `json:"os_id"`
	BootItemID        string    `json:"boot_item_id,omitempty"`
	Profile           string    `json:"profile,omitempty"`
	TPMBypass         bool      `json:"tpm_bypass"`
	Hostname          string    `json:"hostname"`
	Accounts          []Account `json:"accounts"`
	SelectedApps      []string  `json:"selected_apps"`
	AllowOnlineWinget bool      `json:"allow_online_winget"`
	Mode              string    `json:"mode"`
	AutoBoot          bool      `json:"auto_boot"`
	Notes             string    `json:"notes"`
}

type EventPayload struct {
	State   string         `json:"state"`
	Message string         `json:"message"`
	Details map[string]any `json:"details,omitempty"`
}

func DefaultHostnameFromMAC(mac string) string {
	clean := strings.ToUpper(strings.ReplaceAll(strings.ReplaceAll(strings.TrimSpace(mac), ":", ""), "-", ""))
	if len(clean) >= 6 {
		return "PC-" + clean[len(clean)-6:]
	}
	return "MAREL-PC"
}

func FormatPlatformLabel(platform string) string {
	switch strings.ToLower(strings.TrimSpace(platform)) {
	case "efi", "uefi":
		return "UEFI / GPT"
	case "bios", "pcbios", "legacy":
		return "BIOS / MBR"
	default:
		return "Neznáma"
	}
}

func ValidateHostname(s string) error {
	trimmed := strings.TrimSpace(s)
	if trimmed == "" {
		return errors.New("Názov PC (Hostname) nesmie byť prázdny.")
	}
	if !hostnameRegex.MatchString(trimmed) {
		return errors.New("Názov PC môže obsahovať iba 1-15 ASCII znakov (písmená, číslice, pomlčka).")
	}
	return nil
}

func ValidateUsername(s string) error {
	trimmed := strings.TrimSpace(s)
	if !usernameRegex.MatchString(trimmed) {
		return errors.New("Meno účtu musí mať 1-20 znakov (písmená, číslice, medzera, '.', '_', '-').")
	}
	if reservedUsers[strings.ToLower(trimmed)] {
		return fmt.Errorf("Používateľské meno '%s' je rezervované systémom Windows.", trimmed)
	}
	return nil
}

func ValidateAccounts(accounts []Account) error {
	if len(accounts) == 0 {
		return errors.New("Musí byť pridaný aspoň jeden používateľský účet.")
	}
	seen := make(map[string]bool, len(accounts))
	hasAdmin := false
	for _, acc := range accounts {
		if err := ValidateUsername(acc.Username); err != nil {
			return err
		}
		low := strings.ToLower(strings.TrimSpace(acc.Username))
		if seen[low] {
			return fmt.Errorf("Duplicitné používateľské meno: %s", acc.Username)
		}
		seen[low] = true
		if acc.Role == "admin" {
			hasAdmin = true
		} else if acc.Role != "standard" {
			return fmt.Errorf("Neplatná rola pre účet %s: %s", acc.Username, acc.Role)
		}
	}
	if !hasAdmin {
		return errors.New("Aspoň jeden účet musí mať rolu Admin.")
	}
	return nil
}

func AppBadge(app AppItem) string {
	if app.InstallSource == "odt" || app.CacheStatus == "odt_ready" || app.CacheStatus == "odt_config_only" {
		return "[ODT]"
	}
	if app.Cached || app.CacheStatus == "cached" {
		return "[Cache]"
	}
	return "[WinGet]"
}

func OrderedWindowsOS(cat CatalogResponse) []OSItem {
	avail := make([]OSItem, 0, len(cat.OS.Windows))
	unavail := make([]OSItem, 0, len(cat.OS.Windows))
	for _, item := range cat.OS.Windows {
		if item.Available {
			avail = append(avail, item)
		} else {
			unavail = append(unavail, item)
		}
	}
	return append(avail, unavail...)
}

func OrderedSelectableItems(cat CatalogResponse) []OSItem {
	out := make([]OSItem, 0, len(cat.OS.Windows)+len(cat.OS.Linux)+len(cat.OS.Tools))
	appendAvail := func(items []OSItem, fallbackFamily string) {
		for _, item := range items {
			if !item.Available {
				continue
			}
			if strings.TrimSpace(item.Family) == "" {
				item.Family = fallbackFamily
			}
			out = append(out, item)
		}
	}
	appendAvail(cat.OS.Windows, "windows")
	appendAvail(cat.OS.Linux, "linux")
	appendAvail(cat.OS.Tools, "tools")
	return out
}

func IsBootItemFamily(item OSItem) bool {
	fam := strings.ToLower(strings.TrimSpace(item.Family))
	return fam == "linux" || fam == "tools"
}

func FormatOSComboLabel(item OSItem) string {
	switch strings.ToLower(strings.TrimSpace(item.Family)) {
	case "linux":
		return fmt.Sprintf("[Linux] %s", item.Name)
	case "tools":
		return fmt.Sprintf("[IT Tool] %s", item.Name)
	default:
		return fmt.Sprintf("[Windows] %s", item.Name)
	}
}

func ActionButtonLabel(item OSItem) string {
	if IsBootItemFamily(item) {
		return "Nabootovať Live / Nástroj (Reštartuje PC)"
	}
	return "Spustiť inštaláciu (Vymaže disk 0!)"
}

func ExpectedSuccessExitCode(item OSItem) int {
	if IsBootItemFamily(item) {
		return 20
	}
	return 0
}

func ApplyPreset(cat CatalogResponse, presetID string) map[string]bool {
	selected := make(map[string]bool)
	for _, p := range cat.Presets {
		if p.ID == presetID {
			for _, appID := range p.Apps {
				selected[appID] = true
			}
			return selected
		}
	}
	return selected
}

func BuildJobPayload(
	mac string,
	osItem OSItem,
	hostname string,
	tpmBypass bool,
	accounts []Account,
	selectedApps []string,
	allowOnlineWinget bool,
) (JobPayload, error) {
	if strings.TrimSpace(osItem.ID) == "" {
		return JobPayload{}, errors.New("Nie je vybraný žiadny operačný systém.")
	}
	if !osItem.Available {
		return JobPayload{}, fmt.Errorf("Vybraný OS (%s) zatiaľ nie je dostupný na serveri.", osItem.Name)
	}

	cleanMAC := strings.ToLower(strings.TrimSpace(mac))
	if IsBootItemFamily(osItem) {
		if cleanMAC == "" {
			return JobPayload{}, errors.New("Chýba MAC adresa klienta.")
		}
		return JobPayload{
			MAC:               cleanMAC,
			OSID:              osItem.ID,
			BootItemID:        osItem.ID,
			TPMBypass:         false,
			Hostname:          "",
			Accounts:          []Account{},
			SelectedApps:      []string{},
			AllowOnlineWinget: false,
			Mode:              "boot_item",
			AutoBoot:          true,
			Notes:             "Submitted boot_item via WinPE GUI",
		}, nil
	}

	if err := ValidateHostname(hostname); err != nil {
		return JobPayload{}, err
	}
	if err := ValidateAccounts(accounts); err != nil {
		return JobPayload{}, err
	}

	cleanAccounts := make([]Account, 0, len(accounts))
	for _, acc := range accounts {
		cleanAccounts = append(cleanAccounts, Account{
			Username:              strings.TrimSpace(acc.Username),
			Role:                  acc.Role,
			Password:              acc.Password,
			RequirePasswordChange: acc.RequirePasswordChange,
		})
	}

	seenApps := make(map[string]bool, len(selectedApps))
	cleanApps := make([]string, 0, len(selectedApps))
	for _, appID := range selectedApps {
		id := strings.TrimSpace(appID)
		if id != "" && !seenApps[id] {
			seenApps[id] = true
			cleanApps = append(cleanApps, id)
		}
	}

	return JobPayload{
		MAC:               cleanMAC,
		OSID:              osItem.ID,
		Profile:           osItem.ProfileID,
		TPMBypass:         tpmBypass,
		Hostname:          strings.TrimSpace(hostname),
		Accounts:          cleanAccounts,
		SelectedApps:      cleanApps,
		AllowOnlineWinget: allowOnlineWinget,
		Mode:              "deploy",
		AutoBoot:          true,
		Notes:             "Submitted via WinPE GUI",
	}, nil
}

func ZeroAccountPasswords(accounts []Account) {
	for i := range accounts {
		accounts[i].Password = ""
	}
}

func FormatAccountDisplay(acc Account) string {
	roleLabel := "Bežný"
	if acc.Role == "admin" {
		roleLabel = "Admin"
	}
	pwLabel := "bez hesla"
	if acc.Password != "" {
		pwLabel = "heslo nastavené"
	}
	if acc.RequirePasswordChange {
		return fmt.Sprintf("%s [%s] (%s, zmena pri 1. prihl.)", acc.Username, roleLabel, pwLabel)
	}
	return fmt.Sprintf("%s [%s] (%s)", acc.Username, roleLabel, pwLabel)
}

func SanitizedJobSummary(p JobPayload) string {
	accNames := make([]string, 0, len(p.Accounts))
	for _, acc := range p.Accounts {
		accNames = append(accNames, fmt.Sprintf("%s(%s)", acc.Username, acc.Role))
	}
	return fmt.Sprintf(
		"mac=%s os=%s host=%s tpm_bypass=%v accounts=[%s] apps=%d winget=%v",
		p.MAC,
		p.OSID,
		p.Hostname,
		p.TPMBypass,
		strings.Join(accNames, ","),
		len(p.SelectedApps),
		p.AllowOnlineWinget,
	)
}
