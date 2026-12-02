package config

import (
	"strings"
	"testing"
)

func TestLoadParsesContainersBlock(t *testing.T) {
	path := writeConfig(t, `{
        "gold_db": "/tmp/x", "default_currency": "USD",
        "silver_sources": [],
        "containers": {"engine": "existing", "idle_minutes": 0}
    }`)
	c, err := Load(path)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if got := c.Containers.EffectiveEngine(); got != ContainerEngineExisting {
		t.Errorf("engine = %q, want %q", got, ContainerEngineExisting)
	}
	if got := c.Containers.EffectiveIdleMinutes(); got != 0 {
		t.Errorf("idle minutes = %d, want the 0 the block names, which never stops the engine", got)
	}
}

// TestContainersDefaults pins what an omitted field means: an engine of
// wealthdb's own, stopped after ten idle minutes. A nil block reads the
// same way.
func TestContainersDefaults(t *testing.T) {
	for _, k := range []*ContainersConfig{nil, {}} {
		if got := k.EffectiveEngine(); got != ContainerEngineOwn {
			t.Errorf("%+v: engine = %q, want %q", k, got, ContainerEngineOwn)
		}
		if got := k.EffectiveIdleMinutes(); got != DefaultEngineIdleMinutes {
			t.Errorf("%+v: idle minutes = %d, want %d", k, got, DefaultEngineIdleMinutes)
		}
	}
}

func TestValidateContainers(t *testing.T) {
	minutes := func(n int) *int { return &n }
	cases := []struct {
		name string
		k    ContainersConfig
		want string // substring of the error; "" means valid
	}{
		{"defaults", ContainersConfig{}, ""},
		{"own named", ContainersConfig{Engine: "own", IdleMinutes: minutes(30)}, ""},
		{"existing", ContainersConfig{Engine: "existing"}, ""},
		{"never stops", ContainersConfig{IdleMinutes: minutes(0)}, ""},
		{"unknown engine", ContainersConfig{Engine: "docker"}, "not an engine"},
		{"negative minutes", ContainersConfig{IdleMinutes: minutes(-1)}, "containers.idle_minutes"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			k := tc.k
			c := &Config{GoldDB: "/x", DefaultCurrency: "USD", Containers: &k}
			err := c.Validate()
			switch {
			case tc.want == "" && err != nil:
				t.Errorf("Validate: %v, want valid", err)
			case tc.want != "" && (err == nil || !strings.Contains(err.Error(), tc.want)):
				t.Errorf("Validate: %v, want an error naming %q", err, tc.want)
			}
		})
	}
}
