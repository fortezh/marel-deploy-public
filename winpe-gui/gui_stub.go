//go:build !windows

package main

import "fmt"

func runGUI(cfg AppConfig) int {
	fmt.Printf("marel-gui stub on non-Windows (%s)\n", cfg.ServerURL)
	return 10
}
