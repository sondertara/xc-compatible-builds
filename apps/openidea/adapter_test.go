package openidea

import (
	"context"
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

	adapter := NewAdapter(Options{Project: project})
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
