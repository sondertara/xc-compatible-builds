package openidea

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	sidecar "github.com/sondertara/xc-compatible-builds/shared/mygo-sidecar"
)

func TestPrepareBuildsWebBackendSpec(t *testing.T) {
	root := t.TempDir()
	exeDir := filepath.Join(root, "app", "bin")
	libexec := filepath.Join(root, "app", "libexec")
	dist := filepath.Join(root, "app", "share", "openidea", "dist")
	tools := filepath.Join(root, "app", "share", "openidea", "tools")
	for _, dir := range []string{exeDir, libexec, dist, filepath.Join(tools, "bin"), filepath.Join(tools, "js", "node_modules", ".bin"), filepath.Join(tools, "py", "bin")} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	backend := filepath.Join(libexec, "openidea-server")
	if err := os.WriteFile(backend, []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dist, "index.html"), []byte("<div id=root></div>"), 0o644); err != nil {
		t.Fatal(err)
	}
	project := filepath.Join(root, "project")
	if err := os.MkdirAll(project, 0o755); err != nil {
		t.Fatal(err)
	}

	t.Setenv("XDG_DATA_HOME", filepath.Join(root, "xdg"))
	adapter := NewAdapter(Options{DataDir: filepath.Join(root, "data"), Project: project})
	adapter.exeDirFn = func() (string, error) { return exeDir, nil }

	spec, err := adapter.Prepare(context.Background(), 18099)
	if err != nil {
		t.Fatalf("Prepare: %v", err)
	}
	if spec.BinaryPath != backend {
		t.Fatalf("BinaryPath = %q, want %q", spec.BinaryPath, backend)
	}
	joined := strings.Join(spec.Args, " ")
	for _, want := range []string{"--web", "--host 127.0.0.1", "--port 18099", "--web-dir " + dist, "--token ", "--project " + project} {
		if !strings.Contains(joined, want) {
			t.Errorf("args %q missing %q", joined, want)
		}
	}
	if adapter.token == "" {
		t.Fatal("ephemeral token not generated")
	}
	env := strings.Join(spec.Env, "\n")
	if !strings.Contains(env, "PATH=") || !strings.Contains(env, filepath.Join(tools, "bin")) {
		t.Errorf("env does not prepend tools/bin: %s", env)
	}
	if !strings.Contains(env, filepath.Join(tools, "js", "node_modules", ".bin")) {
		t.Errorf("env does not prepend JS node_modules/.bin: %s", env)
	}
	if spec.ReadyPath != "/api/health" {
		t.Errorf("ReadyPath = %q", spec.ReadyPath)
	}
}

func TestAuthenticateRedeemsTokenCookie(t *testing.T) {
	const token = "ephemeral-token-123"
	mux := http.NewServeMux()
	h := func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/api/health":
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"status":"ok"}`))
		case r.URL.Path == "/" && r.URL.Query().Get("token") == token:
			http.SetCookie(w, &http.Cookie{Name: authCookieName, Value: token, Path: "/", HttpOnly: true})
			w.Header().Set("Location", "/")
			w.WriteHeader(http.StatusFound)
		case r.URL.Path == "/":
			c, err := r.Cookie(authCookieName)
			if err != nil || c.Value != token {
				http.Error(w, "unauthorized", http.StatusUnauthorized)
				return
			}
			_, _ = w.Write([]byte(`<!doctype html><html><head><meta name="openidea-web" content="1"></head><body><div id="root"></div></body></html>`))
		default:
			http.NotFound(w, r)
		}
	}
	server := httptest.NewServer(http.HandlerFunc(h))
	defer server.Close()
	_ = mux

	adapter := NewAdapter(Options{})
	adapter.token = token
	cookies, err := adapter.Authenticate(context.Background(), server.Client(), server.URL)
	if err != nil {
		t.Fatalf("Authenticate: %v", err)
	}
	if len(cookies) != 1 || cookies[0].Name != authCookieName || cookies[0].Value != token {
		t.Fatalf("unexpected cookies: %+v", cookies)
	}

	adapter.token = "wrong-token"
	if _, err := adapter.Authenticate(context.Background(), server.Client(), server.URL); err == nil {
		t.Fatal("Authenticate with wrong token unexpectedly succeeded")
	}
}

func TestResolveProject(t *testing.T) {
	dir := t.TempDir()
	got, err := ResolveProject(dir)
	if err != nil || got != dir {
		t.Fatalf("ResolveProject(%q) = %q, %v", dir, got, err)
	}
	file := filepath.Join(dir, "file.txt")
	if err := os.WriteFile(file, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := ResolveProject(file); err == nil {
		t.Fatal("ResolveProject(file) unexpectedly succeeded")
	}
	if got, err := ResolveProject(""); err != nil || got != "" {
		t.Fatalf("ResolveProject(\"\") = %q, %v", got, err)
	}
}

func TestValidateUISmoke(t *testing.T) {
	adapter := NewAdapter(Options{})
	valid := sidecar.UISmokeReport{
		URL:          "http://com-openidea-desktop.localhost/",
		Pathname:     "/",
		ElementCount: 50,
	}
	if err := adapter.ValidateUISmoke(valid); err != nil {
		t.Fatalf("valid report rejected: %v", err)
	}
	login := valid
	login.PasswordInputCount = 1
	if err := adapter.ValidateUISmoke(login); err == nil {
		t.Fatal("login page report unexpectedly accepted")
	}
	otherOrigin := valid
	otherOrigin.URL = "http://127.0.0.1:1234/"
	if err := adapter.ValidateUISmoke(otherOrigin); err == nil {
		t.Fatal("loopback origin report unexpectedly accepted")
	}
	unmounted := valid
	unmounted.ElementCount = 2
	if err := adapter.ValidateUISmoke(unmounted); err == nil {
		t.Fatal("unmounted UI report unexpectedly accepted")
	}
}

func TestBuildPathWithToolsPrecedence(t *testing.T) {
	tools := t.TempDir()
	binDir := filepath.Join(tools, "bin")
	if err := os.MkdirAll(binDir, 0o755); err != nil {
		t.Fatal(err)
	}
	got := buildPathWithTools("/usr/bin:/bin", tools)
	parts := filepath.SplitList(got)
	if len(parts) < 2 || parts[0] != binDir || parts[len(parts)-1] != "/bin" {
		t.Fatalf("unexpected PATH: %q", got)
	}
	idempotent := buildPathWithTools(got, tools)
	if idempotent != got {
		t.Fatalf("PATH not deduplicated:\n %q\n %q", got, idempotent)
	}
}

func setupOpenIDEALayout(t *testing.T) (root, exeDir, dataDir, bundledDir string) {
	t.Helper()
	root = t.TempDir()
	appDir := filepath.Join(root, "app")
	exeDir = filepath.Join(appDir, "bin")
	libexec := filepath.Join(appDir, "libexec")
	dist := filepath.Join(appDir, "share", "openidea", "dist")
	bundledDir = filepath.Join(appDir, "share", "openidea", "plugins")
	for _, dir := range []string{exeDir, libexec, dist, bundledDir} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(libexec, "openidea-server"), []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dist, "index.html"), []byte("<div id=root></div>"), 0o644); err != nil {
		t.Fatal(err)
	}
	dataDir = filepath.Join(root, "data")
	t.Setenv("OPENIDEA_PLUGINS_DIR", "")
	t.Setenv("OPENIDEA_BUNDLED_PLUGINS_DIR", "")
	return root, exeDir, dataDir, bundledDir
}

func writeFakePlugin(t *testing.T, pluginsDir, id, version, body string) {
	t.Helper()
	dir := filepath.Join(pluginsDir, id, version)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "plugin.toml"), []byte(fmt.Sprintf("id = %q\nversion = %q\n", id, version)), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "marker.txt"), []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(pluginsDir, id, "active"), []byte(version), 0o644); err != nil {
		t.Fatal(err)
	}
}

func envValue(env []string, key string) string {
	prefix := key + "="
	for i := len(env) - 1; i >= 0; i-- {
		if strings.HasPrefix(env[i], prefix) {
			return strings.TrimPrefix(env[i], prefix)
		}
	}
	return ""
}

func TestPrepareSeedsBundledPluginsIntoDefaultDir(t *testing.T) {
	_, exeDir, dataDir, bundledDir := setupOpenIDEALayout(t)
	writeFakePlugin(t, bundledDir, "demo.one", "1.0.0", "bundled")
	writeFakePlugin(t, bundledDir, "site.two", "2.0.0", "bundled-two")
	// Pre-existing user install must never be overwritten.
	writeFakePlugin(t, filepath.Join(dataDir, "plugins"), "site.two", "9.9.9", "user-owned")

	adapter := NewAdapter(Options{DataDir: dataDir})
	adapter.exeDirFn = func() (string, error) { return exeDir, nil }
	spec, err := adapter.Prepare(context.Background(), 18100)
	if err != nil {
		t.Fatalf("Prepare: %v", err)
	}
	wantDir := filepath.Join(dataDir, "plugins")
	if got := envValue(spec.Env, "OPENIDEA_PLUGINS_DIR"); got != wantDir {
		t.Fatalf("OPENIDEA_PLUGINS_DIR = %q, want %q", got, wantDir)
	}
	if _, err := os.Stat(filepath.Join(wantDir, "demo.one", "1.0.0", "plugin.toml")); err != nil {
		t.Fatalf("bundled plugin was not seeded: %v", err)
	}
	if active, err := os.ReadFile(filepath.Join(wantDir, "demo.one", "active")); err != nil || string(active) != "1.0.0" {
		t.Fatalf("active pointer = %q, %v", active, err)
	}
	if marker, err := os.ReadFile(filepath.Join(wantDir, "site.two", "9.9.9", "marker.txt")); err != nil || string(marker) != "user-owned" {
		t.Fatalf("existing plugin overwritten: %q, %v", marker, err)
	}
	if _, err := os.Stat(filepath.Join(wantDir, "site.two", "2.0.0")); !os.IsNotExist(err) {
		t.Fatalf("bundled version of existing plugin should not be added, err=%v", err)
	}

	// A later Prepare must not overwrite user state seeded already.
	if err := os.WriteFile(filepath.Join(wantDir, "demo.one", "1.0.0", "marker.txt"), []byte("after-first-run"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := adapter.Prepare(context.Background(), 18101); err != nil {
		t.Fatalf("second Prepare: %v", err)
	}
	if marker, err := os.ReadFile(filepath.Join(wantDir, "demo.one", "1.0.0", "marker.txt")); err != nil || string(marker) != "after-first-run" {
		t.Fatalf("second Prepare overwrote seeded plugin state: %q, %v", marker, err)
	}
}

func TestPrepareRespectsExplicitPluginsDirWithoutSeeding(t *testing.T) {
	_, exeDir, dataDir, bundledDir := setupOpenIDEALayout(t)
	writeFakePlugin(t, bundledDir, "demo.one", "1.0.0", "bundled")
	custom := filepath.Join(t.TempDir(), "my-plugins")
	t.Setenv("OPENIDEA_PLUGINS_DIR", custom)

	adapter := NewAdapter(Options{DataDir: dataDir})
	adapter.exeDirFn = func() (string, error) { return exeDir, nil }
	spec, err := adapter.Prepare(context.Background(), 18102)
	if err != nil {
		t.Fatalf("Prepare: %v", err)
	}
	if got := envValue(spec.Env, "OPENIDEA_PLUGINS_DIR"); got != custom {
		t.Fatalf("OPENIDEA_PLUGINS_DIR = %q, want %q", got, custom)
	}
	if _, err := os.Stat(filepath.Join(custom, "demo.one")); !os.IsNotExist(err) {
		t.Fatalf("custom OPENIDEA_PLUGINS_DIR should not be seeded, err=%v", err)
	}
	if _, err := os.Stat(filepath.Join(dataDir, "plugins")); !os.IsNotExist(err) {
		t.Fatalf("default plugins dir should not be created when override is set, err=%v", err)
	}
}

func TestPrepareWithNoBundledPlugins(t *testing.T) {
	_, exeDir, dataDir, bundledDir := setupOpenIDEALayout(t)
	if err := os.RemoveAll(bundledDir); err != nil {
		t.Fatal(err)
	}
	adapter := NewAdapter(Options{DataDir: dataDir})
	adapter.exeDirFn = func() (string, error) { return exeDir, nil }
	spec, err := adapter.Prepare(context.Background(), 18103)
	if err != nil {
		t.Fatalf("Prepare: %v", err)
	}
	wantDir := filepath.Join(dataDir, "plugins")
	if got := envValue(spec.Env, "OPENIDEA_PLUGINS_DIR"); got != wantDir {
		t.Fatalf("OPENIDEA_PLUGINS_DIR = %q, want %q", got, wantDir)
	}
	if info, err := os.Stat(wantDir); err != nil || !info.IsDir() {
		t.Fatalf("default plugins dir not created: %v", err)
	}
}
