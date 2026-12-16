package main

import (
	"crypto/sha256"
	"encoding/hex"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
)

type AppConfig struct {
	ServerURL        string
	MAC              string
	Platform         string
	AutoSmoke        bool
	VerifySelfSHA256 string
}

func verifyExecutableSHA256(expectedHex string) error {
	expected := strings.ToLower(strings.TrimSpace(expectedHex))
	if expected == "" {
		return nil
	}
	exePath, err := os.Executable()
	if err != nil {
		return err
	}
	fh, err := os.Open(exePath)
	if err != nil {
		return err
	}
	defer fh.Close()
	h := sha256.New()
	if _, err := io.Copy(h, fh); err != nil {
		return err
	}
	actual := hex.EncodeToString(h.Sum(nil))
	if actual != expected {
		return fmt.Errorf("SHA-256 mismatch: expected %s got %s", expected, actual)
	}
	return nil
}

func main() {
	server := flag.String("server", strings.TrimSpace(os.Getenv("MAREL_SERVER_URL")), "MAREL Deploy backend URL (required, e.g. http://<server-ip>:8085)")
	mac := flag.String("mac", "", "Client MAC address")
	platform := flag.String("platform", "efi", "Firmware platform (efi or bios)")
	autoSmoke := flag.Bool("auto-smoke", false, "Run non-destructive WinPE GUI smoke test and exit 10")
	verifySHA := flag.String("verify-self-sha256", "", "Optional expected SHA-256 hex digest of this binary")
	flag.Parse()

	if strings.TrimSpace(*server) == "" {
		fmt.Fprintln(os.Stderr, "Error: --server URL (or MAREL_SERVER_URL) is required")
		os.Exit(2)
	}

	if err := verifyExecutableSHA256(*verifySHA); err != nil {
		fmt.Fprintf(os.Stderr, "Integrity error: %v\n", err)
		os.Exit(99)
	}

	cfg := AppConfig{
		ServerURL:        strings.TrimSpace(*server),
		MAC:              strings.ToLower(strings.TrimSpace(*mac)),
		Platform:         strings.ToLower(strings.TrimSpace(*platform)),
		AutoSmoke:        *autoSmoke,
		VerifySelfSHA256: strings.TrimSpace(*verifySHA),
	}

	os.Exit(runGUI(cfg))
}
