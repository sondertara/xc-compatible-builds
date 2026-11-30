package ompweb

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	sidecar "github.com/sondertara/xc-compatible-builds/shared/mygo-sidecar"
	"golang.org/x/crypto/scrypt"
)

func TestHashPasswordScryptFormatAndVerify(t *testing.T) {
	pw := "ephemeral-test-password-123"
	hashed, err := HashPasswordScrypt(pw)
	if err != nil {
		t.Fatalf("HashPasswordScrypt failed: %v", err)
	}

	parts := strings.Split(hashed, "$")
	if len(parts) != 6 {
		t.Fatalf("expected 6 $-delimited fields, got %d (%q)", len(parts), hashed)
	}
	if parts[0] != "scrypt" || parts[1] != "15" || parts[2] != "8" || parts[3] != "1" {
		t.Fatalf("unexpected scrypt header: %v", parts[:4])
	}

	salt, err := base64.RawURLEncoding.DecodeString(parts[4])
	if err != nil || len(salt) != scryptSaltB {
		t.Fatalf("invalid salt (len=%d, err=%v)", len(salt), err)
	}
	digest, err := base64.RawURLEncoding.DecodeString(parts[5])
	if err != nil || len(digest) != scryptKeyLen {
		t.Fatalf("invalid digest (len=%d, err=%v)", len(digest), err)
	}

	recomputed, err := scrypt.Key([]byte(pw), salt, scryptN, scryptR, scryptP, scryptKeyLen)
	if err != nil {
		t.Fatalf("recompute scrypt failed: %v", err)
	}
	if string(recomputed) != string(digest) {
		t.Fatal("scrypt digest mismatch")
	}
}

func TestAuthenticateSuccess(t *testing.T) {
	const expectedToken = "v1.1800000000000.abcdef.sig"
	adapter := NewAdapter(Options{})
	adapter.password = "secret-pass"

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/web-auth/session":
			if r.Method != http.MethodPost {
				w.WriteHeader(http.StatusMethodNotAllowed)
				return
			}
			var body struct {
				Password string `json:"password"`
			}
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil || body.Password != "secret-pass" {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			http.SetCookie(w, &http.Cookie{
				Name:     "omp_web_session",
				Value:    expectedToken,
				Path:     "/",
				HttpOnly: true,
				SameSite: http.SameSiteLaxMode,
			})
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"ok":true}`))
		case "/api/manifest":
			c, err := r.Cookie("omp_web_session")
			if err != nil || c.Value != expectedToken {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			w.Header().Set("Content-Type", "application/manifest+json")
			_, _ = w.Write([]byte(`{"name":"ompweb","start_url":"/"}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	cookies, err := adapter.Authenticate(context.Background(), srv.Client(), srv.URL)
	if err != nil {
		t.Fatalf("Authenticate failed: %v", err)
	}
	if len(cookies) != 1 || cookies[0].Name != "omp_web_session" || cookies[0].Value != expectedToken {
		t.Fatalf("unexpected cookies: %+v", cookies)
	}
	if !cookies[0].HTTPOnly || cookies[0].Domain != "127.0.0.1" || cookies[0].Path != "/" {
		t.Fatalf("unexpected cookie attributes: %+v", cookies[0])
	}
}

func TestAuthenticateRejectsWrongPassword(t *testing.T) {
	adapter := NewAdapter(Options{})
	adapter.password = "wrong-pass"

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
	}))
	defer srv.Close()

	_, err := adapter.Authenticate(context.Background(), srv.Client(), srv.URL)
	if err == nil || !strings.Contains(err.Error(), "401") {
		t.Fatalf("expected HTTP 401 error, got: %v", err)
	}
}

func TestResolvePathsAndPrepareEnv(t *testing.T) {
	root := t.TempDir()
	binDir := filepath.Join(root, "OmpWeb", "bin")
	libexecDir := filepath.Join(root, "OmpWeb", "libexec", "ompweb")
	distDir := filepath.Join(libexecDir, "dist")

	for _, d := range []string{binDir, libexecDir, distDir} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}

	fakeBackend := filepath.Join(libexecDir, "ompweb")
	fakeRunner := filepath.Join(libexecDir, "ompweb-omp")
	for _, p := range []string{fakeBackend, fakeRunner} {
		if err := os.WriteFile(p, []byte("#!/bin/sh\nexit 0\n"), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(distDir, "index.html"), []byte("<!doctype html>"), 0o644); err != nil {
		t.Fatal(err)
	}

	t.Setenv("OMPWEB_DESKTOP_BACKEND_BIN", "")
	t.Setenv("OMP_WEB_OMP_BIN", "")
	t.Setenv("OMP_WEB_PACKAGE_DIR", "")
	t.Setenv("OMP_WEB_PASSWORD", "stale-plaintext")

	adapter := NewAdapter(Options{})
	adapter.exeDirFn = func() (string, error) { return binDir, nil }

	spec, err := adapter.Prepare(context.Background(), 43123)
	if err != nil {
		t.Fatalf("Prepare failed: %v", err)
	}
	if spec.BinaryPath != fakeBackend {
		t.Fatalf("BinaryPath = %q, want %q", spec.BinaryPath, fakeBackend)
	}
	if spec.ReadyPath != "/api/manifest" {
		t.Fatalf("ReadyPath = %q, want /api/manifest", spec.ReadyPath)
	}

	envMap := make(map[string]string)
	for _, entry := range spec.Env {
		k, v, ok := strings.Cut(entry, "=")
		if ok {
			envMap[k] = v
		}
	}
	if envMap["PORT"] != "43123" || envMap["OMP_WEB_PORT"] != "43123" {
		t.Fatalf("unexpected port env: PORT=%q OMP_WEB_PORT=%q", envMap["PORT"], envMap["OMP_WEB_PORT"])
	}
	if envMap["OMP_WEB_PACKAGE_DIR"] != libexecDir {
		t.Fatalf("OMP_WEB_PACKAGE_DIR = %q, want %q", envMap["OMP_WEB_PACKAGE_DIR"], libexecDir)
	}
	if envMap["OMP_WEB_OMP_BIN"] != fakeRunner {
		t.Fatalf("OMP_WEB_OMP_BIN = %q, want %q", envMap["OMP_WEB_OMP_BIN"], fakeRunner)
	}
	if !strings.HasPrefix(envMap["OMP_WEB_PASSWORD_HASH"], "scrypt$15$8$1$") {
		t.Fatalf("unexpected OMP_WEB_PASSWORD_HASH: %q", envMap["OMP_WEB_PASSWORD_HASH"])
	}
	if _, exists := envMap["OMP_WEB_PASSWORD"]; exists {
		t.Fatal("legacy OMP_WEB_PASSWORD should be unset")
	}
}

func TestValidateUISmoke(t *testing.T) {
	adapter := NewAdapter(Options{})

	valid := sidecar.UISmokeReport{
		URL:                "http://com-ompweb-desktop.localhost/",
		Pathname:           "/",
		ElementCount:       120,
		TextLength:         340,
		PasswordInputCount: 0,
	}
	if err := adapter.ValidateUISmoke(valid); err != nil {
		t.Fatalf("expected valid report to pass, got: %v", err)
	}

	cases := []struct {
		name   string
		mutate func(r *sidecar.UISmokeReport)
	}{
		{
			name:   "wrong origin",
			mutate: func(r *sidecar.UISmokeReport) { r.URL = "http://127.0.0.1:30177/" },
		},
		{
			name:   "login pathname",
			mutate: func(r *sidecar.UISmokeReport) { r.Pathname = "/login" },
		},
		{
			name:   "password input visible",
			mutate: func(r *sidecar.UISmokeReport) { r.PasswordInputCount = 1 },
		},
		{
			name: "static loading skeleton only",
			mutate: func(r *sidecar.UISmokeReport) {
				r.ElementCount = 16
				r.TextLength = 0
			},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			rep := valid
			tc.mutate(&rep)
			if err := adapter.ValidateUISmoke(rep); err == nil {
				t.Fatalf("expected ValidateUISmoke to reject %s", tc.name)
			}
		})
	}
}

func TestCleanupStopsMatchingDaemonAndSkipsMismatch(t *testing.T) {
	tmp := t.TempDir()
	logFile := filepath.Join(tmp, "actions.log")

	// Start a dummy sleep process to act as the detached daemon.
	daemonCmd := exec.Command("/bin/sleep", "30")
	if err := daemonCmd.Start(); err != nil {
		t.Fatalf("start dummy sleep daemon: %v", err)
	}
	t.Cleanup(func() {
		if daemonCmd.Process != nil {
			_ = daemonCmd.Process.Kill()
			_, _ = daemonCmd.Process.Wait()
		}
	})
	daemonPID := daemonCmd.Process.Pid

	// 1. Mismatch executable must NOT kill the process.
	fakeBackend := filepath.Join(tmp, "ompweb")
	script := fmt.Sprintf(`#!/bin/sh
if [ "$1" = "host" ] && [ "$2" = "status" ]; then
  printf '{"pid":%d,"executable":"/some/other/ompweb"}\n'
  exit 0
fi
if [ "$1" = "host" ] && [ "$2" = "logout" ]; then
  echo "logout:$4" >> %q
  exit 0
fi
exit 1
`, daemonPID, logFile)
	if err := os.WriteFile(fakeBackend, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}

	a := &Adapter{
		backendPath: fakeBackend,
		loopbackURL: "http://127.0.0.1:49999",
	}
	if err := a.Cleanup(context.Background()); err != nil {
		t.Fatalf("Cleanup (mismatch) returned error: %v", err)
	}
	if isPIDGoneOrZombie(daemonPID) {
		t.Fatal("Cleanup killed a process whose executable did not match backendPath")
	}

	// 2. Matching executable MUST stop the process and run logout.
	matchingScript := fmt.Sprintf(`#!/bin/sh
if [ "$1" = "host" ] && [ "$2" = "status" ]; then
  printf '{"pid":%d,"executable":%q}\n'
  exit 0
fi
if [ "$1" = "host" ] && [ "$2" = "logout" ]; then
  echo "logout:$4" >> %q
  exit 0
fi
exit 1
`, daemonPID, fakeBackend, logFile)
	if err := os.WriteFile(fakeBackend, []byte(matchingScript), 0o755); err != nil {
		t.Fatal(err)
	}

	if err := a.Cleanup(context.Background()); err != nil {
		t.Fatalf("Cleanup (match) returned error: %v", err)
	}
	_, _ = daemonCmd.Process.Wait()
	if !isPIDGoneOrZombie(daemonPID) {
		t.Fatalf("expected daemon pid %d to be stopped", daemonPID)
	}

	raw, err := os.ReadFile(logFile)
	if err != nil {
		t.Fatalf("read actions log: %v", err)
	}
	if !strings.Contains(string(raw), "logout:http://127.0.0.1:49999") {
		t.Fatalf("expected host logout call, got %q", string(raw))
	}
}

func TestCleanupEmptyBackendNoop(t *testing.T) {
	a := NewAdapter(Options{})
	if err := a.Cleanup(context.Background()); err != nil {
		t.Fatalf("expected nil error on empty backendPath, got: %v", err)
	}
}
