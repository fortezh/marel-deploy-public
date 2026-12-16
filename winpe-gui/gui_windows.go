//go:build windows

package main

import (
	"fmt"
	"syscall"
	"unsafe"
)

const (
	idOSCombo       = 1001
	idHostnameEdit  = 1002
	idTPMBypassChk  = 1003
	idAccountList   = 1010
	idAccNameEdit   = 1011
	idAccRoleCombo  = 1012
	idAccPassEdit   = 1013
	idAccReqChgChk  = 1014
	idAccAddBtn     = 1015
	idAccDelBtn     = 1016
	idPresetBase    = 1020
	idWingetChk     = 1030
	idDeployBtn     = 1040
	idCmdBtn        = 1041
	idRebootBtn     = 1042
	idAppChkBase    = 2000

	smokeTimerID = 1
)

type guiApp struct {
	cfg      AppConfig
	api      *APIClient
	catalog  CatalogResponse
	osItems  []OSItem
	accounts []Account

	screenW int32
	screenH int32
	winW    int32
	winH    int32

	hInst       uintptr
	mainHwnd    uintptr
	panelHwnd   uintptr
	fontRegular uintptr
	fontBold    uintptr
	fontSmall   uintptr

	osComboHwnd      uintptr
	hostnameHwnd     uintptr
	tpmBypassHwnd    uintptr
	accountListHwnd  uintptr
	accNameHwnd      uintptr
	accRoleComboHwnd uintptr
	accPassHwnd      uintptr
	accReqChgHwnd    uintptr
	accAddBtnHwnd    uintptr
	accDelBtnHwnd    uintptr
	wingetChkHwnd    uintptr
	deployBtnHwnd    uintptr
	statusFooterHwnd uintptr

	presetBtnHwnds   map[int]string
	presetBtnHandles []uintptr
	appCheckboxes    map[string]uintptr
	scrollPos      int32
	scrollMax      int32
	scrollPage     int32

	exitCode int
}

var activeGUI *guiApp

func clampInt32(val, minVal, maxVal int32) int32 {
	if val < minVal {
		return minVal
	}
	if val > maxVal {
		return maxVal
	}
	return val
}

func runGUI(cfg AppConfig) int {
	initCommonControls()

	api := NewAPIClient(cfg.ServerURL)
	var cat CatalogResponse
	var err error
	for {
		cat, err = api.FetchCatalog()
		if err == nil {
			break
		}
		if cfg.AutoSmoke {
			_ = api.SendEvent(cfg.MAC, "failed", "WinPE GUI catalog fetch failed: "+err.Error(), map[string]any{
				"platform": cfg.Platform,
			})
			return 2
		}
		choice := messageBox(
			0,
			fmt.Sprintf("Nepodarilo sa načítať katalóg zo servera %s:\n\n%v\n\nSkúsiť znova?", cfg.ServerURL, err),
			"MAREL Deploy Wizard — Chyba pripojenia",
			MB_RETRYCANCEL|MB_ICONERROR,
		)
		if choice != IDRETRY {
			return 10
		}
	}

	screenW := getSystemMetrics(SM_CXSCREEN)
	screenH := getSystemMetrics(SM_CYSCREEN)
	if screenW <= 0 {
		screenW = 1024
	}
	if screenH <= 0 {
		screenH = 768
	}
	winW := clampInt32(screenW-24, 776, 980)
	if screenW < 780 {
		winW = screenW - 10
	}
	winH := clampInt32(screenH-32, 560, 680)
	if screenH < 570 {
		winH = screenH - 12
	}

	app := &guiApp{
		cfg:            cfg,
		api:            api,
		catalog:        cat,
		osItems:        OrderedSelectableItems(cat),
		accounts:       []Account{{Username: "marel-admin", Role: "admin", Password: "", RequirePasswordChange: false}},
		screenW:        screenW,
		screenH:        screenH,
		winW:           winW,
		winH:           winH,
		hInst:          getModuleHandle(),
		presetBtnHwnds: make(map[int]string),
		appCheckboxes:  make(map[string]uintptr),
		exitCode:       10,
	}
	activeGUI = app

	app.fontRegular = createUIFont(-14, FW_NORMAL)
	app.fontBold = createUIFont(-15, FW_BOLD)
	app.fontSmall = createUIFont(-12, FW_NORMAL)
	defer func() {
		deleteObject(app.fontRegular)
		deleteObject(app.fontBold)
		deleteObject(app.fontSmall)
		ZeroAccountPasswords(app.accounts)
	}()

	mainClass := "MarelDeployWizardWnd"
	panelClass := "MarelAppsScrollPanel"

	wcMain := WNDCLASSEXW{
		CbSize:        uint32(unsafe.Sizeof(WNDCLASSEXW{})),
		LpfnWndProc:   syscall.NewCallback(mainWndProc),
		HInstance:     app.hInst,
		HCursor:       loadArrowCursor(),
		HbrBackground: uintptr(COLOR_BTNFACE + 1),
		LpszClassName: u16(mainClass),
	}
	if registerClassEx(&wcMain) == 0 {
		return 11
	}

	wcPanel := WNDCLASSEXW{
		CbSize:        uint32(unsafe.Sizeof(WNDCLASSEXW{})),
		LpfnWndProc:   syscall.NewCallback(panelWndProc),
		HInstance:     app.hInst,
		HCursor:       loadArrowCursor(),
		HbrBackground: uintptr(COLOR_WINDOW + 1),
		LpszClassName: u16(panelClass),
	}
	if registerClassEx(&wcPanel) == 0 {
		return 11
	}

	posX := (screenW - winW) / 2
	posY := (screenH - winH) / 2
	if posX < 0 {
		posX = 0
	}
	if posY < 0 {
		posY = 0
	}

	app.mainHwnd = createWindowEx(
		0,
		mainClass,
		"MAREL Deploy Wizard — Interaktívne nasadenie OS",
		WS_OVERLAPPED|WS_CAPTION|WS_SYSMENU|WS_MINIMIZEBOX|WS_CLIPCHILDREN,
		posX, posY, winW, winH,
		0, 0, app.hInst,
	)
	if app.mainHwnd == 0 {
		return 12
	}

	app.buildControls(panelClass)
	app.populateInitialData()

	procShowWindow.Call(app.mainHwnd, SW_SHOW)
	procUpdateWindow.Call(app.mainHwnd)

	eventDetails := map[string]any{
		"screen_width":  app.screenW,
		"screen_height": app.screenH,
		"window_width":  app.winW,
		"window_height": app.winH,
		"os_count":      len(app.osItems),
		"apps_count":    len(app.catalog.Apps),
		"platform":      app.cfg.Platform,
		"auto_smoke":    app.cfg.AutoSmoke,
	}
	if app.cfg.AutoSmoke {
		if err := app.api.SendEvent(app.cfg.MAC, "winpe_gui_ready", "WinPE GUI smoke window ready", eventDetails); err != nil {
			app.exitCode = 3
			return app.exitCode
		}
		setTimer(app.mainHwnd, smokeTimerID, 4000)
	} else {
		go func() {
			_ = app.api.SendEvent(app.cfg.MAC, "winpe_gui_ready", "WinPE GUI started interactively", eventDetails)
		}()
	}

	var msg MSG
	for {
		ret, _, _ := procGetMessageW.Call(uintptr(unsafe.Pointer(&msg)), 0, 0, 0)
		if int32(ret) <= 0 {
			break
		}
		dlgHandled, _, _ := procIsDialogMessageW.Call(app.mainHwnd, uintptr(unsafe.Pointer(&msg)))
		if dlgHandled == 0 {
			procTranslateMessage.Call(uintptr(unsafe.Pointer(&msg)))
			procDispatchMessageW.Call(uintptr(unsafe.Pointer(&msg)))
		}
	}

	return app.exitCode
}

func (a *guiApp) setFont(hwnd uintptr, font uintptr) {
	if hwnd != 0 && font != 0 {
		sendMsg(hwnd, WM_SETFONT, font, 1)
	}
}

func (a *guiApp) addLabel(parent uintptr, text string, x, y, w, h int32, font uintptr) uintptr {
	hwnd := createWindowEx(0, "STATIC", text, WS_CHILD|WS_VISIBLE|SS_LEFT, x, y, w, h, parent, 0, a.hInst)
	a.setFont(hwnd, font)
	return hwnd
}

func (a *guiApp) addGroup(parent uintptr, text string, x, y, w, h int32) uintptr {
	hwnd := createWindowEx(0, "BUTTON", text, WS_CHILD|WS_VISIBLE|BS_GROUPBOX, x, y, w, h, parent, 0, a.hInst)
	a.setFont(hwnd, a.fontBold)
	return hwnd
}

func (a *guiApp) addButton(parent uintptr, text string, id int, x, y, w, h int32, def bool) uintptr {
	style := uint32(WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON)
	if def {
		style = uint32(WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON)
	}
	hwnd := createWindowEx(0, "BUTTON", text, style, x, y, w, h, parent, uintptr(id), a.hInst)
	a.setFont(hwnd, a.fontRegular)
	return hwnd
}

func (a *guiApp) buildControls(panelClass string) {
	margin := int32(12)
	contentW := a.winW - 2*margin - 14 // account for window borders

	// 1. Top status bar
	topBarText := fmt.Sprintf(
		"MAREL Deploy Wizard  |  MAC: %s  |  Platforma: %s  |  Server: %s",
		a.cfg.MAC,
		FormatPlatformLabel(a.cfg.Platform),
		a.cfg.ServerURL,
	)
	a.addLabel(a.mainHwnd, topBarText, margin, 10, contentW, 22, a.fontBold)

	// 2. OS & System group
	osGroupY := int32(36)
	osGroupH := int32(84)
	a.addGroup(a.mainHwnd, "1. Výber OS & Systém", margin, osGroupY, contentW, osGroupH)

	osComboW := clampInt32(contentW*52/100, 260, 480)
	a.addLabel(a.mainHwnd, "Operačný systém:", margin+10, osGroupY+22, 130, 18, a.fontRegular)
	a.osComboHwnd = createWindowEx(
		0, "COMBOBOX", "",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|WS_VSCROLL|CBS_DROPDOWNLIST|CBS_HASSTRINGS,
		margin+10, osGroupY+42, osComboW, 220,
		a.mainHwnd, idOSCombo, a.hInst,
	)
	a.setFont(a.osComboHwnd, a.fontRegular)

	hostX := margin + 10 + osComboW + 12
	hostW := int32(165)
	a.addLabel(a.mainHwnd, "Názov PC (Hostname):", hostX, osGroupY+22, hostW, 18, a.fontRegular)
	a.hostnameHwnd = createWindowEx(
		WS_EX_CLIENTEDGE, "EDIT", DefaultHostnameFromMAC(a.cfg.MAC),
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|ES_AUTOHSCROLL,
		hostX, osGroupY+42, hostW, 24,
		a.mainHwnd, idHostnameEdit, a.hInst,
	)
	a.setFont(a.hostnameHwnd, a.fontRegular)

	tpmX := hostX + hostW + 12
	tpmW := contentW - (tpmX - margin) - 10
	a.tpmBypassHwnd = createWindowEx(
		0, "BUTTON", "Bypass TPM 2.0 / CPU / 4 GB RAM",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|BS_AUTOCHECKBOX,
		tpmX, osGroupY+42, tpmW, 24,
		a.mainHwnd, idTPMBypassChk, a.hInst,
	)
	a.setFont(a.tpmBypassHwnd, a.fontRegular)

	// 3. User accounts & 4. Applications side-by-side (or responsive columns)
	midY := osGroupY + osGroupH + 8
	footerH := int32(72)
	midH := a.winH - midY - footerH - 40
	if midH < 300 {
		midH = 300
	}

	leftW := clampInt32(contentW*45/100, 320, 430)
	rightX := margin + leftW + 10
	rightW := contentW - leftW - 10

	// Left Group: User Accounts
	a.addGroup(a.mainHwnd, "2. Používateľské účty", margin, midY, leftW, midH)
	innerLeftW := leftW - 20
	listH := clampInt32(midH-175, 85, 190)
	a.accountListHwnd = createWindowEx(
		WS_EX_CLIENTEDGE, "LISTBOX", "",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|WS_VSCROLL|LBS_NOTIFY|LBS_NOINTEGRALHEIGHT,
		margin+10, midY+24, innerLeftW, listH,
		a.mainHwnd, idAccountList, a.hInst,
	)
	a.setFont(a.accountListHwnd, a.fontRegular)

	formY := midY + 24 + listH + 8
	nameW := clampInt32(innerLeftW*58/100, 140, 240)
	roleX := margin + 10 + nameW + 8
	roleW := innerLeftW - nameW - 8

	a.addLabel(a.mainHwnd, "Meno účtu:", margin+10, formY, nameW, 18, a.fontSmall)
	a.addLabel(a.mainHwnd, "Rola:", roleX, formY, roleW, 18, a.fontSmall)

	a.accNameHwnd = createWindowEx(
		WS_EX_CLIENTEDGE, "EDIT", "",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|ES_AUTOHSCROLL,
		margin+10, formY+18, nameW, 24,
		a.mainHwnd, idAccNameEdit, a.hInst,
	)
	a.setFont(a.accNameHwnd, a.fontRegular)

	a.accRoleComboHwnd = createWindowEx(
		0, "COMBOBOX", "",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|CBS_DROPDOWNLIST|CBS_HASSTRINGS,
		roleX, formY+18, roleW, 110,
		a.mainHwnd, idAccRoleCombo, a.hInst,
	)
	a.setFont(a.accRoleComboHwnd, a.fontRegular)
	sendMsgStr(a.accRoleComboHwnd, CB_ADDSTRING, 0, "Admin")
	sendMsgStr(a.accRoleComboHwnd, CB_ADDSTRING, 0, "Bežný")
	sendMsg(a.accRoleComboHwnd, CB_SETCURSEL, 0, 0)

	passY := formY + 46
	a.addLabel(a.mainHwnd, "Heslo (voliteľné, len v RAM):", margin+10, passY, innerLeftW, 18, a.fontSmall)
	a.accPassHwnd = createWindowEx(
		WS_EX_CLIENTEDGE, "EDIT", "",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|ES_AUTOHSCROLL|ES_PASSWORD,
		margin+10, passY+18, innerLeftW, 24,
		a.mainHwnd, idAccPassEdit, a.hInst,
	)
	a.setFont(a.accPassHwnd, a.fontRegular)

	chkY := passY + 46
	a.accReqChgHwnd = createWindowEx(
		0, "BUTTON", "Zmeniť heslo pri 1. prihlásení",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|BS_AUTOCHECKBOX,
		margin+10, chkY, innerLeftW, 22,
		a.mainHwnd, idAccReqChgChk, a.hInst,
	)
	a.setFont(a.accReqChgHwnd, a.fontRegular)

	btnY := chkY + 26
	halfBtnW := (innerLeftW - 8) / 2
	a.accAddBtnHwnd = a.addButton(a.mainHwnd, "+ Pridať účet", idAccAddBtn, margin+10, btnY, halfBtnW, 28, false)
	a.accDelBtnHwnd = a.addButton(a.mainHwnd, "Odobrať účet", idAccDelBtn, margin+10+halfBtnW+8, btnY, halfBtnW, 28, false)

	// Right Group: Applications & Presets
	a.addGroup(a.mainHwnd, "3. Aplikácie & Presety", rightX, midY, rightW, midH)
	innerRightW := rightW - 20

	// Preset buttons row
	presetCount := len(a.catalog.Presets)
	if presetCount > 4 {
		presetCount = 4
	}
	if presetCount > 0 {
		btnGap := int32(6)
		pBtnW := (innerRightW - btnGap*int32(presetCount-1)) / int32(presetCount)
		for i := 0; i < presetCount; i++ {
			p := a.catalog.Presets[i]
			btnID := idPresetBase + i
			a.presetBtnHwnds[btnID] = p.ID
			pBtnHwnd := a.addButton(a.mainHwnd, p.Name, btnID, rightX+10+int32(i)*(pBtnW+btnGap), midY+24, pBtnW, 26, false)
			a.presetBtnHandles = append(a.presetBtnHandles, pBtnHwnd)
		}
	}

	// Scrollable panel for app checkboxes
	panelY := midY + 56
	panelH := midH - 92
	a.panelHwnd = createWindowEx(
		0, panelClass, "",
		WS_CHILD|WS_VISIBLE|WS_BORDER|WS_VSCROLL|WS_CLIPCHILDREN,
		rightX+10, panelY, innerRightW, panelH,
		a.mainHwnd, 0, a.hInst,
	)

	rowH := int32(24)
	for i, app := range a.catalog.Apps {
		label := fmt.Sprintf("%s %s", AppBadge(app), app.Name)
		chk := createWindowEx(
			0, "BUTTON", label,
			WS_CHILD|WS_VISIBLE|WS_TABSTOP|BS_AUTOCHECKBOX,
			8, 6+int32(i)*rowH, innerRightW-32, 22,
			a.panelHwnd, uintptr(idAppChkBase+i), a.hInst,
		)
		a.setFont(chk, a.fontRegular)
		a.appCheckboxes[app.ID] = chk
	}

	totalContentH := int32(len(a.catalog.Apps))*rowH + 12
	a.scrollPage = panelH
	if totalContentH > panelH {
		a.scrollMax = totalContentH - 1
	} else {
		a.scrollMax = 0
	}
	si := SCROLLINFO{
		CbSize: uint32(unsafe.Sizeof(SCROLLINFO{})),
		FMask:  SIF_RANGE | SIF_PAGE | SIF_POS,
		NMin:   0,
		NMax:   a.scrollMax,
		NPage:  uint32(panelH),
		NPos:   0,
	}
	procSetScrollInfo.Call(a.panelHwnd, SB_VERT, uintptr(unsafe.Pointer(&si)), 1)

	a.wingetChkHwnd = createWindowEx(
		0, "BUTTON", "Povoliť dotiahnutie chýbajúcich aplikácií cez WinGet (online)",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|BS_AUTOCHECKBOX,
		rightX+10, panelY+panelH+6, innerRightW, 22,
		a.mainHwnd, idWingetChk, a.hInst,
	)
	a.setFont(a.wingetChkHwnd, a.fontRegular)

	// 5. Bottom action bar
	actY := midY + midH + 10
	a.statusFooterHwnd = a.addLabel(
		a.mainHwnd,
		"Pozor: Spustenie inštalácie vymaže interný cieľový disk (Disk 0 / non-USB).",
		margin, actY, contentW, 18, a.fontSmall,
	)

	btnRowY := actY + 22
	deployBtnW := clampInt32(contentW*48/100, 250, 380)
	cmdBtnW := clampInt32(contentW*26/100, 150, 210)
	rebootBtnW := contentW - deployBtnW - cmdBtnW - 20

	a.deployBtnHwnd = a.addButton(a.mainHwnd, "Spustiť inštaláciu (Vymaže disk 0!)", idDeployBtn, margin, btnRowY, deployBtnW, 34, true)
	a.addButton(a.mainHwnd, "WinPE Konzola (CMD)", idCmdBtn, margin+deployBtnW+10, btnRowY, cmdBtnW, 34, false)
	a.addButton(a.mainHwnd, "Reštartovať PC", idRebootBtn, margin+deployBtnW+10+cmdBtnW+10, btnRowY, rebootBtnW, 34, false)
}

func (a *guiApp) populateInitialData() {
	defaultOSIdx := 0
	for i, osItem := range a.osItems {
		sendMsgStr(a.osComboHwnd, CB_ADDSTRING, 0, FormatOSComboLabel(osItem))
		if osItem.ID == "win11-ltsc-2024" {
			defaultOSIdx = i
		}
	}
	if len(a.osItems) > 0 {
		sendMsg(a.osComboHwnd, CB_SETCURSEL, uintptr(defaultOSIdx), 0)
		a.syncOSSelection()
	}
	a.refreshAccountsList()
	a.applyPreset("zaklad")
}

func (a *guiApp) syncOSSelection() {
	idx := int(int32(sendMsg(a.osComboHwnd, CB_GETCURSEL, 0, 0)))
	if idx < 0 || idx >= len(a.osItems) {
		return
	}
	osItem := a.osItems[idx]
	isWin := !IsBootItemFamily(osItem)

	enableWindow(a.hostnameHwnd, isWin)
	enableWindow(a.tpmBypassHwnd, isWin && osItem.SupportsTPMBypass)
	if !isWin || !osItem.SupportsTPMBypass {
		setChecked(a.tpmBypassHwnd, false)
	} else {
		setChecked(a.tpmBypassHwnd, osItem.DefaultTPMBypass)
	}

	enableWindow(a.accountListHwnd, isWin)
	enableWindow(a.accNameHwnd, isWin)
	enableWindow(a.accRoleComboHwnd, isWin)
	enableWindow(a.accPassHwnd, isWin)
	enableWindow(a.accReqChgHwnd, isWin)
	enableWindow(a.accAddBtnHwnd, isWin)
	enableWindow(a.accDelBtnHwnd, isWin)
	enableWindow(a.wingetChkHwnd, isWin)
	enableWindow(a.panelHwnd, isWin)
	for _, pBtn := range a.presetBtnHandles {
		enableWindow(pBtn, isWin)
	}
	for _, chk := range a.appCheckboxes {
		enableWindow(chk, isWin)
	}

	setWindowText(a.deployBtnHwnd, ActionButtonLabel(osItem))
	if isWin {
		setWindowText(a.statusFooterHwnd, "Pozor: Spustenie inštalácie vymaže interný cieľový disk (Disk 0 / non-USB).")
	} else {
		setWindowText(a.statusFooterHwnd, "Režim Live / IT Tool (1× PXE): Po potvrdení sa PC reštartuje a nabootuje zvolený nástroj bez zápisu na disk.")
	}
}

func (a *guiApp) refreshAccountsList() {
	sendMsg(a.accountListHwnd, LB_RESETCONTENT, 0, 0)
	for _, acc := range a.accounts {
		sendMsgStr(a.accountListHwnd, LB_ADDSTRING, 0, FormatAccountDisplay(acc))
	}
	if len(a.accounts) > 0 {
		sendMsg(a.accountListHwnd, LB_SETCURSEL, 0, 0)
	}
}

func (a *guiApp) handleAddAccount() {
	name := getWindowText(a.accNameHwnd)
	if err := ValidateUsername(name); err != nil {
		messageBox(a.mainHwnd, err.Error(), "Neplatný účet", MB_OK|MB_ICONWARNING)
		return
	}
	roleIdx := int(int32(sendMsg(a.accRoleComboHwnd, CB_GETCURSEL, 0, 0)))
	role := "admin"
	if roleIdx == 1 {
		role = "standard"
	}
	pw := getWindowText(a.accPassHwnd)
	reqChg := isChecked(a.accReqChgHwnd)

	candidate := append([]Account(nil), a.accounts...)
	candidate = append(candidate, Account{
		Username:              name,
		Role:                  role,
		Password:              pw,
		RequirePasswordChange: reqChg,
	})
	if err := ValidateAccounts(candidate); err != nil {
		messageBox(a.mainHwnd, err.Error(), "Chyba účtov", MB_OK|MB_ICONWARNING)
		return
	}
	a.accounts = candidate
	setWindowText(a.accNameHwnd, "")
	setWindowText(a.accPassHwnd, "")
	setChecked(a.accReqChgHwnd, false)
	a.refreshAccountsList()
}

func (a *guiApp) handleRemoveAccount() {
	sel := int(int32(sendMsg(a.accountListHwnd, LB_GETCURSEL, 0, 0)))
	if sel < 0 || sel >= len(a.accounts) {
		messageBox(a.mainHwnd, "Vyberte účet zo zoznamu na odstránenie.", "Účty", MB_OK|MB_ICONINFORMATION)
		return
	}
	if len(a.accounts) <= 1 {
		messageBox(a.mainHwnd, "Aspoň jeden účet musí zostať v konfigurácii.", "Účty", MB_OK|MB_ICONWARNING)
		return
	}
	candidate := make([]Account, 0, len(a.accounts)-1)
	for i, acc := range a.accounts {
		if i != sel {
			candidate = append(candidate, acc)
		}
	}
	if err := ValidateAccounts(candidate); err != nil {
		messageBox(a.mainHwnd, err.Error(), "Účty", MB_OK|MB_ICONWARNING)
		return
	}
	a.accounts[sel].Password = ""
	a.accounts = candidate
	a.refreshAccountsList()
}

func (a *guiApp) applyPreset(presetID string) {
	selected := ApplyPreset(a.catalog, presetID)
	for appID, chkHwnd := range a.appCheckboxes {
		setChecked(chkHwnd, selected[appID])
	}
}

func (a *guiApp) selectedApps() []string {
	out := make([]string, 0, len(a.catalog.Apps))
	for _, app := range a.catalog.Apps {
		if chk, ok := a.appCheckboxes[app.ID]; ok && isChecked(chk) {
			out = append(out, app.ID)
		}
	}
	return out
}

func (a *guiApp) handleDeploy() {
	osIdx := int(int32(sendMsg(a.osComboHwnd, CB_GETCURSEL, 0, 0)))
	if osIdx < 0 || osIdx >= len(a.osItems) {
		messageBox(a.mainHwnd, "Vyberte operačný systém.", "Chyba konfigurácie", MB_OK|MB_ICONWARNING)
		return
	}
	osItem := a.osItems[osIdx]
	hostname := getWindowText(a.hostnameHwnd)
	tpmBypass := isChecked(a.tpmBypassHwnd)
	winget := isChecked(a.wingetChkHwnd)
	apps := a.selectedApps()

	payload, err := BuildJobPayload(a.cfg.MAC, osItem, hostname, tpmBypass, a.accounts, apps, winget)
	if err != nil {
		messageBox(a.mainHwnd, err.Error(), "Chyba konfigurácie", MB_OK|MB_ICONWARNING)
		return
	}

	if IsBootItemFamily(osItem) {
		confirmMsg := fmt.Sprintf(
			"Pripravený sieťový štart (1× PXE, bez vymazania disku):\n\n"+
				"Položka: %s\nRežim: %s\n\n"+
				"Po potvrdení sa PC okamžite reštartuje (wpeutil reboot) a nabootuje vybraný systém/nástroj.\n\n"+
				"Pokračovať?",
			FormatOSComboLabel(osItem),
			payload.Mode,
		)
		res := messageBox(a.mainHwnd, confirmMsg, "Potvrdenie PXE bootu (Linux / IT Tool)", MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2)
		if res != IDYES {
			return
		}
		setWindowText(a.statusFooterHwnd, "Odosielam boot_item požiadavku na server MAREL Deploy...")
		if err := a.api.SubmitJob(payload); err != nil {
			setWindowText(a.statusFooterHwnd, "Chyba pri odosielaní jobu na server.")
			messageBox(a.mainHwnd, fmt.Sprintf("Nepodarilo sa odoslať job:\n%v", err), "Chyba API", MB_OK|MB_ICONERROR)
			return
		}
		a.exitCode = ExpectedSuccessExitCode(osItem)
		procDestroyWindow.Call(a.mainHwnd)
		procPostQuitMessage.Call(0)
		return
	}

	confirmMsg := fmt.Sprintf(
		"POZOR! Táto akcia VYMAŽE interný disk (Disk 0) a spustí čistú inštaláciu!\n\n"+
			"OS: %s\nNázov PC: %s\nPočet účtov: %d\nPočet aplikácií: %d\nTPM Bypass: %v\n\n"+
			"Naozaj chcete spustiť inštaláciu?",
		osItem.Name,
		payload.Hostname,
		len(payload.Accounts),
		len(payload.SelectedApps),
		payload.TPMBypass,
	)
	res := messageBox(a.mainHwnd, confirmMsg, "Potvrdenie deštruktívnej inštalácie", MB_YESNO|MB_ICONWARNING|MB_DEFBUTTON2)
	if res != IDYES {
		return
	}

	setWindowText(a.statusFooterHwnd, "Odosielam konfiguráciu na server MAREL Deploy...")
	if err := a.api.SubmitJob(payload); err != nil {
		setWindowText(a.statusFooterHwnd, "Chyba pri odosielaní jobu na server.")
		messageBox(a.mainHwnd, fmt.Sprintf("Nepodarilo sa odoslať job:\n%v", err), "Chyba API", MB_OK|MB_ICONERROR)
		return
	}
	ZeroAccountPasswords(a.accounts)
	ZeroAccountPasswords(payload.Accounts)
	a.exitCode = ExpectedSuccessExitCode(osItem)
	procDestroyWindow.Call(a.mainHwnd)
	procPostQuitMessage.Call(0)
}

func (a *guiApp) handleScroll(newPos int32) {
	if a.scrollMax <= 0 {
		return
	}
	maxScroll := a.scrollMax - a.scrollPage + 1
	if maxScroll < 0 {
		maxScroll = 0
	}
	newPos = clampInt32(newPos, 0, maxScroll)
	delta := newPos - a.scrollPos
	if delta == 0 {
		return
	}
	a.scrollPos = newPos
	si := SCROLLINFO{
		CbSize: uint32(unsafe.Sizeof(SCROLLINFO{})),
		FMask:  SIF_POS,
		NPos:   newPos,
	}
	procSetScrollInfo.Call(a.panelHwnd, SB_VERT, uintptr(unsafe.Pointer(&si)), 1)
	procScrollWindowEx.Call(
		a.panelHwnd,
		0,
		uintptr(-delta),
		0, 0, 0, 0,
		SW_SCROLLCHILDREN|SW_INVALIDATE|SW_ERASE,
	)
}

func mainWndProc(hwnd uintptr, msg uint32, wParam, lParam uintptr) uintptr {
	app := activeGUI
	if app == nil {
		return defWindowProc(hwnd, msg, wParam, lParam)
	}

	switch msg {
	case WM_CTLCOLORSTATIC, WM_CTLCOLORBTN:
		procSetBkMode.Call(wParam, TRANSPARENT)
		return getSysColorBrush(COLOR_BTNFACE)

	case WM_TIMER:
		if wParam == smokeTimerID && app.cfg.AutoSmoke {
			killTimer(hwnd, smokeTimerID)
			app.exitCode = 10
			procDestroyWindow.Call(hwnd)
			procPostQuitMessage.Call(0)
			return 0
		}

	case WM_COMMAND:
		ctrlID := int(uint16(wParam & 0xFFFF))
		notifyCode := int(uint16((wParam >> 16) & 0xFFFF))

		if ctrlID == idOSCombo && notifyCode == CBN_SELCHANGE {
			app.syncOSSelection()
			return 0
		}
		if notifyCode == BN_CLICKED {
			if presetID, ok := app.presetBtnHwnds[ctrlID]; ok {
				app.applyPreset(presetID)
				return 0
			}
			switch ctrlID {
			case idAccAddBtn:
				app.handleAddAccount()
				return 0
			case idAccDelBtn:
				app.handleRemoveAccount()
				return 0
			case idDeployBtn:
				app.handleDeploy()
				return 0
			case idCmdBtn:
				app.exitCode = 10
				procDestroyWindow.Call(hwnd)
				procPostQuitMessage.Call(0)
				return 0
			case idRebootBtn:
				res := messageBox(hwnd, "Naozaj reštartovať tento počítač?", "Reštart PC", MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2)
				if res == IDYES {
					app.exitCode = 20
					procDestroyWindow.Call(hwnd)
					procPostQuitMessage.Call(0)
				}
				return 0
			}
		}

	case WM_CLOSE:
		app.exitCode = 10
		procDestroyWindow.Call(hwnd)
		procPostQuitMessage.Call(0)
		return 0

	case WM_DESTROY:
		procPostQuitMessage.Call(0)
		return 0
	}
	return defWindowProc(hwnd, msg, wParam, lParam)
}

func panelWndProc(hwnd uintptr, msg uint32, wParam, lParam uintptr) uintptr {
	app := activeGUI
	if app == nil {
		return defWindowProc(hwnd, msg, wParam, lParam)
	}

	switch msg {
	case WM_CTLCOLORSTATIC, WM_CTLCOLORBTN:
		procSetBkMode.Call(wParam, TRANSPARENT)
		return getSysColorBrush(COLOR_WINDOW)

	case WM_VSCROLL:
		si := SCROLLINFO{
			CbSize: uint32(unsafe.Sizeof(SCROLLINFO{})),
			FMask:  SIF_ALL,
		}
		procGetScrollInfo.Call(hwnd, SB_VERT, uintptr(unsafe.Pointer(&si)))
		pos := si.NPos
		switch int32(uint16(wParam & 0xFFFF)) {
		case SB_LINEUP:
			pos -= 24
		case SB_LINEDOWN:
			pos += 24
		case SB_PAGEUP:
			pos -= int32(si.NPage)
		case SB_PAGEDOWN:
			pos += int32(si.NPage)
		case SB_THUMBTRACK, SB_THUMBPOSITION:
			pos = si.NTrackPos
		}
		app.handleScroll(pos)
		return 0

	case WM_MOUSEWHEEL:
		delta := int16(uint16((wParam >> 16) & 0xFFFF))
		steps := int32(delta) / 120
		if steps == 0 {
			if delta > 0 {
				steps = 1
			} else if delta < 0 {
				steps = -1
			}
		}
		app.handleScroll(app.scrollPos - steps*48)
		return 0
	}

	return defWindowProc(hwnd, msg, wParam, lParam)
}
