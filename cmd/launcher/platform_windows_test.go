//go:build windows

package main

import "testing"

func TestRegSubKeyStripsHivePrefix(t *testing.T) {
	cases := map[string]string{
		`HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings`: `Software\Microsoft\Windows\CurrentVersion\Internet Settings`,
		`HKLM\SOFTWARE\Valve\Steam`:                                        `SOFTWARE\Valve\Steam`,
		`HKEY_CURRENT_USER\Software\Valve\Steam`:                           `Software\Valve\Steam`,
		`Software\Valve\Steam`:                                             `Software\Valve\Steam`,
		`HKCU/Software/Valve/Steam`:                                        `Software\Valve\Steam`,
	}
	for in, want := range cases {
		if got := regSubKey(in); got != want {
			t.Errorf("regSubKey(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestRegistryReadWriteRoundTrip(t *testing.T) {
	const path = `HKCU\Software\SteamBoostChainTest`
	const name = "Probe"
	if err := regWriteString(path, name, "hello"); err != nil {
		t.Fatal(err)
	}
	defer regDelete(path, name)

	v, ok := regRead(path, name)
	if !ok || v.str != "hello" {
		t.Fatalf("regRead = %q, %v; want hello, true", v.str, ok)
	}
	if err := regWriteDword(path, "Number", 7); err != nil {
		t.Fatal(err)
	}
	defer regDelete(path, "Number")
	n, ok := regRead(path, "Number")
	if !ok || n.dword != 7 {
		t.Fatalf("dword read = %d, %v; want 7, true", n.dword, ok)
	}
}
