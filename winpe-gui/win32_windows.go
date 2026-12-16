//go:build windows

package main

import (
	"syscall"
	"unsafe"
)

var (
	kernel32 = syscall.NewLazyDLL("kernel32.dll")
	user32   = syscall.NewLazyDLL("user32.dll")
	gdi32    = syscall.NewLazyDLL("gdi32.dll")
	comctl32 = syscall.NewLazyDLL("comctl32.dll")

	procGetModuleHandleW     = kernel32.NewProc("GetModuleHandleW")
	procRegisterClassExW     = user32.NewProc("RegisterClassExW")
	procCreateWindowExW      = user32.NewProc("CreateWindowExW")
	procDefWindowProcW       = user32.NewProc("DefWindowProcW")
	procShowWindow           = user32.NewProc("ShowWindow")
	procUpdateWindow         = user32.NewProc("UpdateWindow")
	procGetMessageW          = user32.NewProc("GetMessageW")
	procTranslateMessage     = user32.NewProc("TranslateMessage")
	procDispatchMessageW     = user32.NewProc("DispatchMessageW")
	procIsDialogMessageW     = user32.NewProc("IsDialogMessageW")
	procPostQuitMessage      = user32.NewProc("PostQuitMessage")
	procDestroyWindow        = user32.NewProc("DestroyWindow")
	procSendMessageW         = user32.NewProc("SendMessageW")
	procGetWindowTextLengthW = user32.NewProc("GetWindowTextLengthW")
	procGetWindowTextW       = user32.NewProc("GetWindowTextW")
	procSetWindowTextW       = user32.NewProc("SetWindowTextW")
	procMessageBoxW          = user32.NewProc("MessageBoxW")
	procGetSystemMetrics     = user32.NewProc("GetSystemMetrics")
	procSetTimer             = user32.NewProc("SetTimer")
	procKillTimer            = user32.NewProc("KillTimer")
	procLoadCursorW          = user32.NewProc("LoadCursorW")
	procGetSysColorBrush     = user32.NewProc("GetSysColorBrush")
	procSetScrollInfo        = user32.NewProc("SetScrollInfo")
	procGetScrollInfo        = user32.NewProc("GetScrollInfo")
	procScrollWindowEx       = user32.NewProc("ScrollWindowEx")
	procEnableWindow         = user32.NewProc("EnableWindow")

	procCreateFontW          = gdi32.NewProc("CreateFontW")
	procDeleteObject         = gdi32.NewProc("DeleteObject")
	procSetBkMode            = gdi32.NewProc("SetBkMode")
	procSetTextColor         = gdi32.NewProc("SetTextColor")
	procInitCommonControlsEx = comctl32.NewProc("InitCommonControlsEx")
)

const (
	WS_OVERLAPPED   = 0x00000000
	WS_CAPTION      = 0x00C00000
	WS_SYSMENU      = 0x00080000
	WS_MINIMIZEBOX  = 0x00020000
	WS_VISIBLE      = 0x10000000
	WS_CHILD        = 0x40000000
	WS_BORDER       = 0x00800000
	WS_VSCROLL      = 0x00200000
	WS_TABSTOP      = 0x00010000
	WS_GROUP        = 0x00020000
	WS_CLIPCHILDREN = 0x02000000
	WS_EX_CLIENTEDGE = 0x00000200

	BS_PUSHBUTTON    = 0x00000000
	BS_DEFPUSHBUTTON = 0x00000001
	BS_AUTOCHECKBOX  = 0x00000003
	BS_GROUPBOX      = 0x00000007

	ES_AUTOHSCROLL = 0x0080
	ES_PASSWORD    = 0x0020

	CBS_DROPDOWNLIST = 0x0003
	CBS_HASSTRINGS   = 0x0200

	LBS_NOTIFY            = 0x0001
	LBS_NOINTEGRALHEIGHT  = 0x0100

	SS_LEFT = 0x00000000

	WM_CREATE        = 0x0001
	WM_DESTROY       = 0x0002
	WM_CLOSE         = 0x0010
	WM_SETFONT       = 0x0030
	WM_COMMAND       = 0x0111
	WM_TIMER         = 0x0113
	WM_VSCROLL       = 0x0115
	WM_CTLCOLORBTN   = 0x0135
	WM_CTLCOLORSTATIC = 0x0138
	WM_MOUSEWHEEL    = 0x020A

	BN_CLICKED   = 0
	CBN_SELCHANGE = 1

	BM_GETCHECK = 0x00F0
	BM_SETCHECK = 0x00F1
	BST_UNCHECKED = 0
	BST_CHECKED   = 1

	CB_ADDSTRING = 0x0143
	CB_GETCURSEL = 0x0147
	CB_SETCURSEL = 0x014E

	LB_ADDSTRING    = 0x0180
	LB_DELETESTRING = 0x0182
	LB_RESETCONTENT = 0x0184
	LB_GETCURSEL    = 0x0188
	LB_SETCURSEL    = 0x0186

	SW_SHOW = 5

	SM_CXSCREEN = 0
	SM_CYSCREEN = 1

	IDC_ARROW      = 32512
	COLOR_WINDOW   = 5
	COLOR_BTNFACE  = 15
	TRANSPARENT    = 1

	MB_OK              = 0x00000000
	MB_RETRYCANCEL     = 0x00000005
	MB_YESNO           = 0x00000004
	MB_ICONERROR       = 0x00000010
	MB_ICONQUESTION    = 0x00000020
	MB_ICONWARNING     = 0x00000030
	MB_ICONINFORMATION = 0x00000040
	MB_DEFBUTTON2      = 0x00000100

	IDYES    = 6
	IDRETRY  = 4

	SB_VERT          = 1
	SIF_RANGE        = 0x0001
	SIF_PAGE         = 0x0002
	SIF_POS          = 0x0004
	SIF_TRACKPOS     = 0x0010
	SIF_ALL          = SIF_RANGE | SIF_PAGE | SIF_POS | SIF_TRACKPOS

	SB_LINEUP        = 0
	SB_LINEDOWN      = 1
	SB_PAGEUP        = 2
	SB_PAGEDOWN      = 3
	SB_THUMBPOSITION = 4
	SB_THUMBTRACK    = 5

	SW_SCROLLCHILDREN = 0x0001
	SW_INVALIDATE     = 0x0002
	SW_ERASE          = 0x0004

	ICC_STANDARD_CLASSES = 0x00004000
	ICC_WIN95_CLASSES    = 0x000000FF

	FW_NORMAL = 400
	FW_BOLD   = 700
	DEFAULT_CHARSET = 1
	CLEARTYPE_QUALITY = 5
)

type WNDCLASSEXW struct {
	CbSize        uint32
	Style         uint32
	LpfnWndProc   uintptr
	CbClsExtra    int32
	CbWndExtra    int32
	HInstance     uintptr
	HIcon         uintptr
	HCursor       uintptr
	HbrBackground uintptr
	LpszMenuName  *uint16
	LpszClassName *uint16
	HIconSm       uintptr
}

type POINT struct {
	X int32
	Y int32
}

type MSG struct {
	Hwnd    uintptr
	Message uint32
	WParam  uintptr
	LParam  uintptr
	Time    uint32
	Pt      POINT
}

type SCROLLINFO struct {
	CbSize    uint32
	FMask     uint32
	NMin      int32
	NMax      int32
	NPage     uint32
	NPos      int32
	NTrackPos int32
}

type INITCOMMONCONTROLSEX struct {
	DwSize uint32
	DwICC  uint32
}

func u16(s string) *uint16 {
	p, err := syscall.UTF16PtrFromString(s)
	if err != nil {
		p, _ = syscall.UTF16PtrFromString("")
	}
	return p
}

func initCommonControls() {
	icc := INITCOMMONCONTROLSEX{
		DwSize: uint32(unsafe.Sizeof(INITCOMMONCONTROLSEX{})),
		DwICC:  ICC_STANDARD_CLASSES | ICC_WIN95_CLASSES,
	}
	procInitCommonControlsEx.Call(uintptr(unsafe.Pointer(&icc)))
}

func getModuleHandle() uintptr {
	r, _, _ := procGetModuleHandleW.Call(0)
	return r
}

func getSystemMetrics(idx int32) int32 {
	r, _, _ := procGetSystemMetrics.Call(uintptr(idx))
	return int32(r)
}

func loadArrowCursor() uintptr {
	r, _, _ := procLoadCursorW.Call(0, uintptr(IDC_ARROW))
	return r
}

func getSysColorBrush(idx int32) uintptr {
	r, _, _ := procGetSysColorBrush.Call(uintptr(idx))
	return r
}

func registerClassEx(wc *WNDCLASSEXW) uint16 {
	r, _, _ := procRegisterClassExW.Call(uintptr(unsafe.Pointer(wc)))
	return uint16(r)
}

func createWindowEx(
	exStyle uint32,
	className, windowName string,
	style uint32,
	x, y, w, h int32,
	parent, menu, hInstance uintptr,
) uintptr {
	var titlePtr *uint16
	if windowName != "" {
		titlePtr = u16(windowName)
	}
	r, _, _ := procCreateWindowExW.Call(
		uintptr(exStyle),
		uintptr(unsafe.Pointer(u16(className))),
		uintptr(unsafe.Pointer(titlePtr)),
		uintptr(style),
		uintptr(x),
		uintptr(y),
		uintptr(w),
		uintptr(h),
		parent,
		menu,
		hInstance,
		0,
	)
	return r
}

func defWindowProc(hwnd uintptr, msg uint32, wParam, lParam uintptr) uintptr {
	r, _, _ := procDefWindowProcW.Call(hwnd, uintptr(msg), wParam, lParam)
	return r
}

func sendMsg(hwnd uintptr, msg uint32, wParam, lParam uintptr) uintptr {
	r, _, _ := procSendMessageW.Call(hwnd, uintptr(msg), wParam, lParam)
	return r
}

func sendMsgStr(hwnd uintptr, msg uint32, wParam uintptr, s string) uintptr {
	return sendMsg(hwnd, msg, wParam, uintptr(unsafe.Pointer(u16(s))))
}

func getWindowText(hwnd uintptr) string {
	n, _, _ := procGetWindowTextLengthW.Call(hwnd)
	if n == 0 {
		return ""
	}
	buf := make([]uint16, int(n)+2)
	procGetWindowTextW.Call(hwnd, uintptr(unsafe.Pointer(&buf[0])), uintptr(len(buf)))
	return syscall.UTF16ToString(buf)
}

func setWindowText(hwnd uintptr, text string) {
	procSetWindowTextW.Call(hwnd, uintptr(unsafe.Pointer(u16(text))))
}

func messageBox(hwnd uintptr, text, caption string, flags uint32) int32 {
	r, _, _ := procMessageBoxW.Call(
		hwnd,
		uintptr(unsafe.Pointer(u16(text))),
		uintptr(unsafe.Pointer(u16(caption))),
		uintptr(flags),
	)
	return int32(r)
}

func createUIFont(height int32, weight int32) uintptr {
	r, _, _ := procCreateFontW.Call(
		uintptr(height),
		0,
		0,
		0,
		uintptr(weight),
		0,
		0,
		0,
		uintptr(DEFAULT_CHARSET),
		0,
		0,
		uintptr(CLEARTYPE_QUALITY),
		0,
		uintptr(unsafe.Pointer(u16("Segoe UI"))),
	)
	return r
}

func deleteObject(h uintptr) {
	if h != 0 {
		procDeleteObject.Call(h)
	}
}

func setTimer(hwnd uintptr, id uintptr, elapseMs uint32) {
	procSetTimer.Call(hwnd, id, uintptr(elapseMs), 0)
}

func killTimer(hwnd uintptr, id uintptr) {
	procKillTimer.Call(hwnd, id)
}

func enableWindow(hwnd uintptr, enable bool) {
	v := uintptr(0)
	if enable {
		v = 1
	}
	procEnableWindow.Call(hwnd, v)
}

func isChecked(hwnd uintptr) bool {
	return sendMsg(hwnd, BM_GETCHECK, 0, 0) == BST_CHECKED
}

func setChecked(hwnd uintptr, checked bool) {
	state := uintptr(BST_UNCHECKED)
	if checked {
		state = BST_CHECKED
	}
	sendMsg(hwnd, BM_SETCHECK, state, 0)
}
