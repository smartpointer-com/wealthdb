package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// With no --temp-dir, each server takes a folder of its own, private to
// its account, and removes it when it ends; a named one is made and kept.
func TestSpillDir(t *testing.T) {
	t.Parallel()
	base := t.TempDir()
	one, removeOne, err := spillDir("", base)
	if err != nil {
		t.Fatal(err)
	}
	two, removeTwo, err := spillDir("", base)
	if err != nil {
		t.Fatal(err)
	}
	if one == two {
		t.Errorf("two servers share the spill directory %s", one)
	}
	for _, dir := range []string{one, two} {
		fi, err := os.Stat(dir)
		if err != nil || !fi.IsDir() {
			t.Fatalf("no spill directory %s: %v", dir, err)
		}
		if fi.Mode().Perm() != 0o700 {
			t.Errorf("%s has mode %o, want 700", dir, fi.Mode().Perm())
		}
		if filepath.Dir(dir) != base || !strings.HasPrefix(filepath.Base(dir), "wealthdb-mcp-") {
			t.Errorf("%s is not a wealthdb-mcp- folder in %s", dir, base)
		}
	}
	if err := os.WriteFile(filepath.Join(one, "spill.tmp"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	removeOne()
	if _, err := os.Stat(one); !os.IsNotExist(err) {
		t.Errorf("%s outlives its server: %v", one, err)
	}
	if _, err := os.Stat(two); err != nil {
		t.Errorf("removing one server's folder removed the other's: %v", err)
	}
	removeTwo()

	named := filepath.Join(base, "named", "spill")
	dir, removeNamed, err := spillDir(named, base)
	if err != nil || dir != named {
		t.Fatalf("spillDir(%q) = %q, %v", named, dir, err)
	}
	removeNamed()
	if _, err := os.Stat(named); err != nil {
		t.Errorf("the --temp-dir folder is removed: %v", err)
	}

	if _, _, err := spillDir("", filepath.Join(base, "missing")); err == nil {
		t.Error("a base that is not there gave a spill directory")
	}
}
