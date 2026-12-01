package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The setup's Collect action runs a collect command on the computer: the
// native engine only, `wealthdb-collect` for the default config and
// `wealthdb -c <config> collect` for a setup of its own, with the
// terminal's streams; a command that fails, or is not on the PATH, is an
// error.
func TestHostCollect(t *testing.T) {
	if hostCollect(engineContainer, "", nil, nil, nil) != nil || hostCollect("", "", nil, nil, nil) != nil {
		t.Error("an engine that is not the native one has a Collect action")
	}

	bin := t.TempDir()
	stub := "#!/bin/sh\necho \"${0##*/} $*\"\nread line && echo \"read $line\"\nexit ${STUB_RC:-0}\n"
	for _, name := range []string{"wealthdb-collect", "wealthdb"} {
		if err := os.WriteFile(filepath.Join(bin, name), []byte(stub), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("PATH", bin)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(t.TempDir(), "config"))

	var out bytes.Buffer
	run := hostCollect(engineNative, "", strings.NewReader("typed\n"), &out, &out)
	if err := run([]string{"plaid", "setup", "--item", "chase"}); err != nil {
		t.Fatal(err)
	}
	if got := out.String(); got != "wealthdb-collect plaid setup --item chase\nread typed\n" {
		t.Errorf("default config: %q", got)
	}

	own := filepath.Join(t.TempDir(), "my setup", "wealthdb.cfg")
	out.Reset()
	if err := hostCollect(engineNative, own, strings.NewReader(""), &out, &out)([]string{"plaid", "setup"}); err != nil {
		t.Fatal(err)
	}
	if got := out.String(); got != "wealthdb -c "+own+" collect plaid setup\n" {
		t.Errorf("a setup of its own: %q", got)
	}

	t.Setenv("STUB_RC", "3")
	if err := run([]string{"plaid", "setup"}); err == nil || !strings.Contains(err.Error(), "exit status 3") {
		t.Errorf("a command that fails: %v", err)
	}
	t.Setenv("PATH", t.TempDir())
	if err := run([]string{"plaid"}); err == nil || err.Error() != "wealthdb-collect is not on the PATH" {
		t.Errorf("no collect program: %v", err)
	}
}
